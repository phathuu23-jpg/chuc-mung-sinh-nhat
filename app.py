import os
import re
import json
import time
import hmac
import secrets
import logging
from datetime import timedelta
from functools import wraps
from urllib.parse import urlparse, parse_qs
from flask import (
    Flask, request, redirect, url_for,
    session, abort, g, render_template_string, jsonify, flash
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename
import markupsafe
from google import genai

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("xemphim_pro")

IS_PROD = bool(os.environ.get("RENDER")) or os.environ.get("APP_ENV") == "production"

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
UPLOAD_ROOT = os.path.join(BASE_DIR, "static", "uploads")
VIDEO_UPLOAD_DIR = os.path.join(UPLOAD_ROOT, "videos")
POSTER_UPLOAD_DIR = os.path.join(UPLOAD_ROOT, "posters")
os.makedirs(VIDEO_UPLOAD_DIR, exist_ok=True)
os.makedirs(POSTER_UPLOAD_DIR, exist_ok=True)

ALLOWED_VIDEO_EXTS = {"mp4", "webm", "ogg", "mov", "m4v"}
ALLOWED_IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif"}

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

_secret = os.environ.get("SECRET_KEY")
if not _secret:
    if IS_PROD:
        raise RuntimeError("Thieu SECRET_KEY tren Render.")
    _secret = secrets.token_hex(32)
app.secret_key = _secret

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=IS_PROD,
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    MAX_CONTENT_LENGTH=250 * 1024 * 1024,
)

db_url = os.environ.get("DATABASE_URL")
if db_url:
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)
    app.config["SQLALCHEMY_DATABASE_URI"] = db_url
else:
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(BASE_DIR, "xemphim.db")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

_ENV_MODEL = os.environ.get("GEMINI_MODEL", "").strip()
AI_MODEL_CANDIDATES = [
    m for m in [
        _ENV_MODEL,
        "gemini-2.5-flash",
        "gemini-2.0-flash",
        "gemini-flash-latest",
    ] if m
]

_AI_CACHE = {}
_AI_CACHE_TTL = 180
_ACTIVE_VIEWERS = {}
_ACTIVE_WINDOW_SEC = 300

GENRES = [
    "Tất cả",
    "Hành động",
    "Tình cảm",
    "Kinh dị",
    "Hoạt hình & Gia đình",
    "Khoa học viễn tưởng",
]

db = SQLAlchemy(app)


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    role = db.Column(db.String(20), default="admin")


class Movie(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    genre = db.Column(db.String(100), default="Hành động")
    year = db.Column(db.Integer, default=2025)
    duration = db.Column(db.String(40), default="110 phút")
    poster_url = db.Column(db.Text, default="")
    video_url = db.Column(db.Text, nullable=False)
    description = db.Column(db.Text, nullable=False)
    likes = db.Column(db.Integer, default=0)
    views = db.Column(db.Integer, default=0)


class MovieComment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    movie_id = db.Column(db.Integer, db.ForeignKey("movie.id"), nullable=False)
    author = db.Column(db.String(80), default="Khán giả")
    content = db.Column(db.Text, nullable=False)


class SavedNote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    movie_id = db.Column(db.Integer, db.ForeignKey("movie.id"), nullable=True)
    reader_name = db.Column(db.String(80), default="Người xem")
    note_text = db.Column(db.Text, nullable=False)


def track_active_viewer(movie_id=0):
    sid = session.get("_viewer_sid")
    if not sid:
        sid = secrets.token_hex(12)
        session["_viewer_sid"] = sid
    now = time.time()
    _ACTIVE_VIEWERS[sid] = {"ts": now, "movie_id": movie_id}
    expired = [k for k, v in _ACTIVE_VIEWERS.items() if (now - v["ts"]) > _ACTIVE_WINDOW_SEC]
    for k in expired:
        _ACTIVE_VIEWERS.pop(k, None)
    if movie_id:
        count = sum(1 for v in _ACTIVE_VIEWERS.values() if v.get("movie_id") == movie_id)
        return max(1, count)
    return max(1, len(_ACTIVE_VIEWERS))


def _allowed_ext(filename, allowed_set):
    if not filename or "." not in filename:
        return ""
    ext = filename.rsplit(".", 1)[1].lower().strip()
    return ext if ext in allowed_set else ""


def _save_uploaded_media(file_storage, folder_path, url_prefix, allowed_set):
    if not file_storage or not getattr(file_storage, "filename", ""):
        return "", None
    ext = _allowed_ext(file_storage.filename, allowed_set)
    if not ext:
        return "", f"Định dạng file không hỗ trợ ({file_storage.filename}). Chỉ nhận: {', '.join(sorted(allowed_set))}."
    clean_stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", secure_filename(file_storage.filename).rsplit(".", 1)[0]).strip("-")[:40] or "media"
    unique_name = f"{clean_stem}-{secrets.token_hex(6)}.{ext}"
    full_path = os.path.join(folder_path, unique_name)
    file_storage.save(full_path)
    return f"{url_prefix}/{unique_name}", None


def _remove_local_upload_if_owned(media_url):
    u = (media_url or "").strip()
    if not u.startswith("/static/uploads/"):
        return
    rel = u[len("/static/uploads/"):].lstrip("/")
    target = os.path.abspath(os.path.join(UPLOAD_ROOT, rel))
    root_abs = os.path.abspath(UPLOAD_ROOT)
    if target.startswith(root_abs + os.sep) and os.path.isfile(target):
        try:
            os.remove(target)
        except Exception as e:
            log.warning("Failed to delete upload %s: %s", target, e)


def to_embed_url(raw_url):
    u = (raw_url or "").strip()
    if not u:
        return "", "none"
    if u.startswith("/static/"):
        return u, "video"
    try:
        parsed = urlparse(u)
        host = (parsed.netloc or "").lower()
        if "youtube.com" in host:
            if "/embed/" in parsed.path:
                return u, "iframe"
            vid = (parse_qs(parsed.query).get("v") or [""])[0]
            if vid:
                return f"https://www.youtube.com/embed/{vid}", "iframe"
        if "youtu.be" in host:
            vid = parsed.path.strip("/").split("/")[0]
            if vid:
                return f"https://www.youtube.com/embed/{vid}", "iframe"
        if "vimeo.com" in host:
            vid = parsed.path.strip("/").split("/")[0]
            if vid.isdigit():
                return f"https://player.vimeo.com/video/{vid}", "iframe"
    except Exception:
        pass
    if u.lower().endswith((".mp4", ".webm", ".ogg", ".mov", ".m4v", ".m3u8")):
        return u, "video"
    return u, "iframe"


@app.template_filter("nl2br")
def nl2br_filter(s):
    if not s:
        return ""
    return markupsafe.Markup(str(markupsafe.escape(s)).replace("\n", "<br>\n"))


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(32)
    return session["_csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def csrf_protect():
    if request.path in ("/api/ai-recommend", "/api/ai-chat"):
        return
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        exp = session.get("_csrf")
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRFToken")
        if not exp or not sent or not hmac.compare_digest(exp, sent):
            abort(400)


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return resp


def get_current_user():
    if "current_user" not in g:
        uid = session.get("user_id")
        try:
            g.current_user = User.query.get(uid) if uid else None
        except Exception:
            db.session.rollback()
            g.current_user = None
    return g.current_user


def admin_required(view):
    @wraps(view)
    def wrapped(*a, **k):
        u = get_current_user()
        if not u or u.role != "admin":
            return redirect(url_for("login") + "?next=" + request.path)
        return view(*a, **k)
    return wrapped


def _extract_json_object(text_val):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text_val or "").strip(), flags=re.MULTILINE).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", cleaned)
        if m:
            return json.loads(m.group(0))
        raise


def generate_ai_text(prompt):
    if not ai_client:
        raise RuntimeError("Chưa cấu hình GEMINI_API_KEY.")
    last_err = None
    for model_name in AI_MODEL_CANDIDATES:
        try:
            resp = ai_client.models.generate_content(model=model_name, contents=prompt)
            txt = (resp.text or "").strip()
            if txt:
                return txt
        except Exception as e:
            last_err = e
            log.warning("Gemini model %s failed: %s", model_name, e)
            continue
    raise last_err or RuntimeError("Không gọi được Gemini AI.")


def serialize_movie(m):
    cmt_count = MovieComment.query.filter_by(movie_id=m.id).count()
    return {
        "id": m.id,
        "title": m.title,
        "genre": m.genre,
        "year": m.year or 2025,
        "duration": m.duration or "110 phút",
        "poster_url": m.poster_url or "",
        "video_url": m.video_url or "",
        "description": m.description,
        "likes": m.likes or 0,
        "views": m.views or 0,
        "comments": cmt_count,
    }


def ai_filter_movies(query_text, movies):
    if not ai_client or not query_text or not movies:
        return None, ""
    cache_key = f"{query_text.lower().strip()}|{[m.id for m in movies[:60]]}"
    now = time.time()
    cached = _AI_CACHE.get(cache_key)
    if cached and (now - cached["ts"]) < _AI_CACHE_TTL:
        return cached["ids"], cached["reason"]

    items = [
        {
            "id": m.id,
            "title": m.title,
            "genre": m.genre,
            "year": m.year,
            "description": (m.description or "")[:140],
        }
        for m in movies[:60]
    ]
    prompt = (
        f"Bạn là trợ lý gợi ý phim cho khán giả.\n"
        f'Nhu cầu người xem: "{query_text}"\n\n'
        f"Danh sách phim trên web (JSON):\n{json.dumps(items, ensure_ascii=False)}\n\n"
        f'Chỉ trả về JSON hợp lệ:\n'
        f'{{"ids": [1, 2], "reason": "1 câu ngắn gọn giải thích bằng tiếng Việt"}}'
    )
    try:
        raw = generate_ai_text(prompt)
        data = _extract_json_object(raw)
        ids = [int(i) for i in (data.get("ids") or []) if isinstance(i, (int, str)) and str(i).isdigit()]
        reason = str(data.get("reason") or "").strip()
        _AI_CACHE[cache_key] = {"ids": ids, "reason": reason, "ts": now}
        return ids, reason
    except Exception as e:
        log.warning("AI movie filter error: %s", e)
        return None, ""


HOME_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>CineAI — Rạp Phim Trực Tuyến</title>
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
  <style>
    *{box-sizing:border-box;margin:0;padding:0;font-family:'Segoe UI',Tahoma,Geneva,Verdana,sans-serif}
    body{background:#090d16;color:#f8fafc;padding-bottom:84px}
    .topbar{background:rgba(15,23,42,0.92);backdrop-filter:blur(12px);border-bottom:1px solid #1e293b;padding:14px 0;position:sticky;top:0;z-index:100}
    .topbar-inner{max-width:1180px;margin:0 auto;padding:0 18px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
    .brand{font-size:21px;font-weight:900;color:#fff;text-decoration:none;display:flex;align-items:center;gap:9px}
    .brand i{color:#f43f5e}
    .nav-links{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
    .nav-links a{color:#cbd5e1;text-decoration:none;font-size:13px;font-weight:700;padding:8px 14px;border-radius:999px;background:#1e293b;transition:0.18s}
    .nav-links a:hover,.nav-links a.active{background:#f43f5e;color:#fff}
    .user-chip{font-size:12.5px;font-weight:700;padding:7px 12px;border-radius:999px;background:rgba(16,185,129,0.16);border:1px solid #10b981;color:#a7f3d0;display:inline-flex;align-items:center;gap:6px}
    .guest-chip{font-size:12.5px;font-weight:700;padding:7px 12px;border-radius:999px;background:#1e293b;color:#94a3b8;display:inline-flex;align-items:center;gap:6px}
    .container{max-width:1180px;margin:22px auto;padding:0 18px}

    .hero{background:linear-gradient(135deg,#1e1b4b 0%,#2a102b 55%,#0f172a 100%);border:1px solid #334155;border-radius:20px;padding:24px;margin-bottom:20px;display:flex;justify-content:space-between;align-items:center;gap:18px;flex-wrap:wrap}
    .hero h1{font-size:25px;color:#fff;margin-bottom:7px}
    .hero p{font-size:14px;color:#cbd5e1;line-height:1.55;max-width:680px}
    .hero-stats{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
    .stat-pill{background:rgba(9,13,22,0.75);border:1px solid #334155;color:#e2e8f0;padding:8px 13px;border-radius:12px;font-size:12.5px;font-weight:700}

    .search-panel{background:#111827;border:1px solid #1f2937;border-radius:18px;padding:16px;margin-bottom:20px}
    .search-row{display:flex;gap:10px;flex-wrap:wrap}
    .search-row input{flex:1;min-width:210px;background:#090d16;color:#fff;border:1px solid #334155;border-radius:12px;padding:10px 14px;font-size:14.5px;outline:none}
    .search-row input:focus{border-color:#f43f5e}
    .btn{border:none;border-radius:12px;padding:0 18px;height:42px;font-weight:700;font-size:13.5px;cursor:pointer;display:inline-flex;align-items:center;gap:7px;text-decoration:none}
    .btn-primary{background:#f43f5e;color:#fff}
    .btn-ai{background:linear-gradient(135deg,#6366f1,#8b5cf6);color:#fff}
    .btn-light{background:#1e293b;color:#e2e8f0}

    .quick-chips{display:flex;gap:7px;flex-wrap:wrap;margin-top:11px;align-items:center;font-size:12px;color:#94a3b8}
    .chip{background:#1e293b;border:1px solid #334155;border-radius:999px;padding:4px 12px;font-size:12px;font-weight:600;color:#e2e8f0;cursor:pointer}
    .chip:hover{border-color:#f43f5e;color:#fda4af}

    .ai-reason{margin-top:12px;background:#1e1b4b;border:1px solid #4338ca;color:#e0e7ff;padding:10px 14px;border-radius:11px;font-size:13px;display:none;align-items:center;gap:8px}
    .ai-reason.show{display:flex}

    .genres{display:flex;gap:8px;overflow-x:auto;margin-top:13px;padding-top:13px;border-top:1px solid #1f2937}
    .genre-pill{text-decoration:none;color:#cbd5e1;background:#1e293b;border:1px solid #334155;padding:6px 14px;border-radius:999px;font-size:12.5px;font-weight:600;white-space:nowrap}
    .genre-pill.active,.genre-pill:hover{background:#f43f5e;color:#fff;border-color:#f43f5e}

    .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(255px,1fr));gap:18px}
    .card{background:#111827;border:1px solid #1f2937;border-radius:16px;overflow:hidden;display:flex;flex-direction:column;transition:0.2s}
    .card:hover{transform:translateY(-4px);border-color:#f43f5e}
    .poster-wrap{position:relative;width:100%;height:175px;background:#1e293b;overflow:hidden}
    .poster{width:100%;height:100%;object-fit:cover;display:block}
    .poster-placeholder{width:100%;height:100%;display:flex;align-items:center;justify-content:center;color:#64748b;font-size:36px}
    .views-tag{position:absolute;top:10px;right:10px;background:rgba(9,13,22,0.82);color:#f8fafc;padding:4px 9px;border-radius:999px;font-size:11px;font-weight:700}
    .card-body{padding:15px;display:flex;flex-direction:column;gap:8px;flex:1}
    .meta{display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:11.5px;color:#94a3b8}
    .badge-genre{background:rgba(244,63,94,0.18);color:#fda4af;padding:3px 9px;border-radius:999px;font-weight:700}
    .card-title{font-size:16.5px;font-weight:800;color:#fff;text-decoration:none;line-height:1.35}
    .card-title:hover{color:#fda4af}
    .card-desc{font-size:13px;color:#cbd5e1;line-height:1.48;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
    .card-actions{margin-top:auto;padding-top:10px;display:flex;gap:8px;align-items:center;justify-content:space-between}
    .watch-btn{background:#f43f5e;color:#fff;text-decoration:none;padding:8px 13px;border-radius:10px;font-size:12.5px;font-weight:700;display:inline-flex;align-items:center;gap:6px}
    .like-btn{background:#1e293b;color:#e2e8f0;border:1px solid #334155;padding:8px 11px;border-radius:10px;font-size:12.5px;font-weight:700;cursor:pointer;display:inline-flex;align-items:center;gap:5px}

    .ai-fab{position:fixed;bottom:22px;right:22px;width:56px;height:56px;border-radius:50%;background:linear-gradient(135deg,#f43f5e,#6366f1);color:#fff;border:none;font-size:22px;box-shadow:0 8px 24px rgba(0,0,0,0.45);cursor:pointer;z-index:1000}
    .ai-panel{position:fixed;bottom:88px;right:22px;width:360px;max-width:calc(100vw - 32px);background:#111827;border-radius:16px;box-shadow:0 12px 32px rgba(0,0,0,0.55);border:1px solid #334155;overflow:hidden;z-index:1000;display:none;flex-direction:column}
    .ai-panel.open{display:flex}
    .ai-head{background:linear-gradient(135deg,#6366f1,#f43f5e);color:#fff;padding:12px 14px;font-weight:700;font-size:14px;display:flex;justify-content:space-between;align-items:center}
    .ai-msgs{padding:12px;height:250px;overflow-y:auto;display:flex;flex-direction:column;gap:8px;background:#090d16;font-size:13px}
    .msg{padding:9px 12px;border-radius:12px;max-width:86%;line-height:1.45;white-space:pre-line}
    .msg.bot{background:#1e293b;color:#e2e8f0;align-self:flex-start}
    .msg.bot a{color:#93c5fd;font-weight:700}
    .msg.user{background:#f43f5e;color:#fff;align-self:flex-end}
    .ai-form{display:flex;gap:6px;padding:8px;border-top:1px solid #1f2937;background:#111827}
    .ai-form input{flex:1;background:#090d16;color:#fff;border:1px solid #334155;border-radius:8px;padding:8px 10px;font-size:13px;outline:none}
    .ai-form button{background:#6366f1;color:#fff;border:none;border-radius:8px;padding:0 12px;cursor:pointer;font-weight:700}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <a href="/" class="brand"><i class="fa-solid fa-film"></i> CINEAI</a>
      <div class="nav-links">
        <a href="/" class="active">Kho phim</a>
        <a href="/admin"><i class="fa-solid fa-cloud-arrow-up"></i> Đăng phim &amp; Quản trị</a>
        {% if current_user %}
          <span class="user-chip"><i class="fa-solid fa-user-check"></i> {{ current_user.username }}</span>
          <a href="/logout">Đăng xuất</a>
        {% else %}
          <span class="guest-chip"><i class="fa-regular fa-user"></i> Khách xem</span>
          <a href="/login">Đăng nhập</a>
        {% endif %}
      </div>
    </div>
  </header>

  <div class="container">
    <section class="hero">
      <div>
        <h1>Xem Phim Mượt Mà — Gợi Ý Thông Minh</h1>
        <p>Tìm nhanh theo thể loại hoặc tâm trạng, lưu ghi chú/bình luận dễ dàng và đăng tải phim trực tiếp.</p>
      </div>
      <div class="hero-stats">
        <span class="stat-pill"><i class="fa-solid fa-users"></i> {{ active_viewers }} người đang xem</span>
        <a href="/admin" class="btn btn-primary"><i class="fa-solid fa-plus"></i> Đăng video mới</a>
      </div>
    </section>

    <section class="search-panel">
      <form class="search-row" method="GET" action="/">
        <input type="text" id="qInput" name="q" value="{{ q or '' }}" placeholder="Tìm tên phim, thể loại hoặc tâm trạng (VD: phim hành động kịch tính)...">
        <button type="submit" class="btn btn-primary"><i class="fa-solid fa-magnifying-glass"></i> Tìm nhanh</button>
        <button type="button" class="btn btn-ai" id="btnAIRec" onclick="runAIRec()"><i class="fa-solid fa-wand-magic-sparkles"></i> AI gợi ý</button>
        {% if q or active_genre %}
        <a href="/" class="btn btn-light">Đặt lại</a>
        {% endif %}
      </form>

      <div class="quick-chips">
        <span>Gợi ý nhanh:</span>
        <button type="button" class="chip" onclick="quickRec('phim hành động kịch tính giải trí')">Hành động kịch tính</button>
        <button type="button" class="chip" onclick="quickRec('phim hoạt hình nhẹ nhàng cho gia đình')">Hoạt hình gia đình</button>
        <button type="button" class="chip" onclick="quickRec('phim tình cảm lãng mạn')">Tình cảm</button>
      </div>

      <div id="aiReasonBox" class="ai-reason {% if ai_reason %}show{% endif %}">
        <i class="fa-solid fa-robot"></i>
        <span id="aiReasonText">{{ ai_reason or '' }}</span>
      </div>

      <div class="genres">
        {% for g_name in genres %}
        <a href="{% if g_name == 'Tất cả' %}/{% else %}/?genre={{ g_name|urlencode }}{% endif %}"
           class="genre-pill {% if (not active_genre and g_name == 'Tất cả') or active_genre == g_name %}active{% endif %}">{{ g_name }}</a>
        {% endfor %}
      </div>
    </section>

    <div class="grid" id="moviesGrid">
      {% for m in movies %}
      <div class="card">
        <div class="poster-wrap">
          {% if m.poster_url %}
          <img src="{{ m.poster_url }}" alt="{{ m.title }}" class="poster">
          {% else %}
          <div class="poster-placeholder"><i class="fa-solid fa-clapperboard"></i></div>
          {% endif %}
          <span class="views-tag"><i class="fa-regular fa-eye"></i> {{ m.views }}</span>
        </div>
        <div class="card-body">
          <div class="meta">
            <span class="badge-genre">{{ m.genre }}</span>
            <span>{{ m.year }} • {{ m.duration }}</span>
          </div>
          <a href="/movie/{{ m.id }}" class="card-title">{{ m.title }}</a>
          <p class="card-desc">{{ m.description }}</p>
          <div class="card-actions">
            <a href="/movie/{{ m.id }}" class="watch-btn"><i class="fa-solid fa-play"></i> Xem phim</a>
            <button type="button" class="like-btn" onclick="likeMovie({{ m.id }}, this)">
              <i class="fa-regular fa-heart"></i> <span>{{ m.likes }}</span>
            </button>
          </div>
        </div>
      </div>
      {% endfor %}
    </div>
  </div>

  <button type="button" class="ai-fab" title="Trợ lý AI gợi ý phim" onclick="toggleChat()"><i class="fa-solid fa-robot"></i></button>

  <div class="ai-panel" id="aiPanel">
    <div class="ai-head">
      <span><i class="fa-solid fa-wand-magic-sparkles"></i> Trợ lý Gợi Ý Phim</span>
      <button type="button" onclick="toggleChat()" style="background:none;border:none;color:#fff;font-size:16px;cursor:pointer;">✕</button>
    </div>
    <div class="ai-msgs" id="aiMsgs">
      <div class="msg bot">Chào bạn! Bạn đang muốn xem phim thể loại gì hay hợp tâm trạng nào?</div>
    </div>
    <form class="ai-form" onsubmit="sendChat(event)">
      <input type="text" id="aiInput" placeholder="Hỏi AI gợi ý phim..." required>
      <button type="submit"><i class="fa-solid fa-paper-plane"></i></button>
    </form>
  </div>

  <script>
    const csrfToken = "{{ csrf_token() }}";
    const chatHistory = [];

    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, c => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }[c]));
    }

    function renderMovies(list) {
      const grid = document.getElementById("moviesGrid");
      if (!list || !list.length) {
        grid.innerHTML = '<div style="grid-column:1/-1;background:#111827;padding:28px;border-radius:14px;text-align:center;">Chưa tìm thấy phim phù hợp. Thử từ khóa khác nhé!</div>';
        return;
      }
      grid.innerHTML = list.map(m => `
        <div class="card">
          <div class="poster-wrap">
            ${m.poster_url
              ? `<img src="${esc(m.poster_url)}" alt="${esc(m.title)}" class="poster">`
              : `<div class="poster-placeholder"><i class="fa-solid fa-clapperboard"></i></div>`}
            <span class="views-tag"><i class="fa-regular fa-eye"></i> ${esc(m.views || 0)}</span>
          </div>
          <div class="card-body">
            <div class="meta">
              <span class="badge-genre">${esc(m.genre)}</span>
              <span>${esc(m.year)} • ${esc(m.duration)}</span>
            </div>
            <a href="/movie/${m.id}" class="card-title">${esc(m.title)}</a>
            <p class="card-desc">${esc(m.description)}</p>
            <div class="card-actions">
              <a href="/movie/${m.id}" class="watch-btn"><i class="fa-solid fa-play"></i> Xem phim</a>
              <button type="button" class="like-btn" onclick="likeMovie(${m.id}, this)">
                <i class="fa-regular fa-heart"></i> <span>${m.likes || 0}</span>
              </button>
            </div>
          </div>
        </div>
      `).join("");
    }

    async function likeMovie(id, btn) {
      const res = await fetch(`/api/like/${id}`, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRFToken": csrfToken}
      });
      const j = await res.json();
      if (j.ok) {
        const sp = btn.querySelector("span");
        if (sp) sp.textContent = j.likes;
      }
    }

    function quickRec(q) {
      document.getElementById("qInput").value = q;
      runAIRec();
    }

    async function runAIRec() {
      const q = document.getElementById("qInput").value.trim();
      if (!q) return;
      const btn = document.getElementById("btnAIRec");
      const old = btn.innerHTML;
      btn.disabled = true;
      btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Đang lọc...';
      try {
        const res = await fetch("/api/ai-recommend", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({q})
        });
        const j = await res.json();
        if (j.ok) {
          if (j.reason) {
            document.getElementById("aiReasonText").textContent = j.reason;
            document.getElementById("aiReasonBox").classList.add("show");
          }
          renderMovies(j.movies || []);
        }
      } finally {
        btn.disabled = false;
        btn.innerHTML = old;
      }
    }

    function toggleChat() {
      document.getElementById("aiPanel").classList.toggle("open");
    }

    async function sendChat(e) {
      e.preventDefault();
      const inp = document.getElementById("aiInput");
      const box = document.getElementById("aiMsgs");
      const msg = inp.value.trim();
      if (!msg) return;
      const uDiv = document.createElement("div");
      uDiv.className = "msg user";
      uDiv.textContent = msg;
      box.appendChild(uDiv);
      inp.value = "";
      box.scrollTop = box.scrollHeight;

      const bDiv = document.createElement("div");
      bDiv.className = "msg bot";
      bDiv.textContent = "Đang tìm phim hợp ý...";
      box.appendChild(bDiv);
      box.scrollTop = box.scrollHeight;

      try {
        const res = await fetch("/api/ai-chat", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({message: msg, history: chatHistory})
        });
        const j = await res.json();
        const reply = j.reply || "Không có phản hồi.";
        bDiv.innerHTML = esc(reply).replace(/(\/movie\/\d+)/g, '<a href="$1">$1</a>');
        chatHistory.push({role: "user", text: msg}, {role: "assistant", text: reply});
      } catch (err) {
        bDiv.textContent = "Lỗi kết nối máy chủ.";
      }
      box.scrollTop = box.scrollHeight;
    }
  </script>
</body>
</html>
"""

DETAIL_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{{ movie.title }} | CineAI</title>
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
  <style>
    *{box-sizing:border-box;margin:0;padding:0;font-family:'Segoe UI',sans-serif}
    body{background:#090d16;color:#f8fafc;padding:20px}
    .wrap{max-width:920px;margin:0 auto;background:#111827;border:1px solid #1f2937;border-radius:18px;padding:24px}
    .top-bar{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
    a{color:#fda4af;text-decoration:none;font-weight:700;font-size:13.5px}
    .badge-user{font-size:12px;font-weight:700;padding:5px 11px;border-radius:999px;background:#1e293b;color:#a7f3d0;border:1px solid #334155}
    h1{margin-top:14px;font-size:24px;color:#fff}
    .meta{display:flex;gap:10px;flex-wrap:wrap;color:#94a3b8;font-size:13px;margin:10px 0 16px;align-items:center}
    .pill{background:rgba(244,63,94,0.18);color:#fda4af;padding:3px 10px;border-radius:999px;font-weight:700}
    .player{margin:14px 0 18px;background:#000;border-radius:14px;overflow:hidden;border:1px solid #1e293b}
    .player iframe,.player video{width:100%;height:460px;border:none;display:block}
    @media (max-width:640px){.player iframe,.player video{height:240px}}
    .action-row{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:16px}
    .btn{background:#f43f5e;color:#fff;border:none;padding:10px 16px;border-radius:10px;font-weight:700;font-size:13.5px;cursor:pointer;display:inline-flex;align-items:center;gap:6px}
    .btn-dark{background:#1e293b;color:#e2e8f0;border:1px solid #334155}
    .desc{line-height:1.65;color:#e2e8f0;margin-bottom:20px;background:#090d16;padding:16px;border-radius:12px;border:1px solid #1e293b}
    .alert{padding:11px 14px;border-radius:10px;margin-bottom:14px;font-size:13.5px;font-weight:600}
    .alert.ok{background:rgba(16,185,129,0.16);border:1px solid #10b981;color:#a7f3d0}
    .alert.err{background:rgba(239,68,68,0.16);border:1px solid #ef4444;color:#fecaca}
    .two-col{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px;margin-top:12px}
    .box-card{background:#090d16;border:1px solid #1e293b;border-radius:14px;padding:15px}
    input,textarea{width:100%;padding:10px 12px;border:1px solid #334155;background:#111827;color:#fff;border-radius:10px;margin-bottom:10px;font-family:inherit;font-size:14px}
    .cmt{border-bottom:1px solid #1f2937;padding:10px 0;font-size:13.5px}
    .toast{position:fixed;bottom:22px;left:22px;background:#1e293b;color:#fff;border:1px solid #475569;padding:10px 15px;border-radius:10px;font-size:13px;font-weight:600;opacity:0;transform:translateY(8px);transition:0.2s;pointer-events:none;z-index:1001}
    .toast.show{opacity:1;transform:translateY(0)}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top-bar">
      <a href="/"><i class="fa-solid fa-arrow-left"></i> Quay lại kho phim</a>
      <div style="display:flex;gap:10px;align-items:center;">
        <span class="badge-user"><i class="fa-regular fa-user"></i> {{ current_user.username if current_user else 'Khách xem' }}</span>
        <a href="/admin">Quản trị phim</a>
      </div>
    </div>

    <h1>{{ movie.title }}</h1>
    <div class="meta">
      <span class="pill">{{ movie.genre }}</span>
      <span><i class="fa-regular fa-calendar"></i> {{ movie.year }}</span>
      <span><i class="fa-regular fa-clock"></i> {{ movie.duration }}</span>
      <span><i class="fa-regular fa-eye"></i> {{ movie.views }} lượt xem</span>
      <span><i class="fa-solid fa-users"></i> {{ active_viewers }} đang xem</span>
    </div>

    {% with messages = get_flashed_messages(with_categories=true) %}
      {% if messages %}
        {% for cat, msg in messages %}
          <div class="alert {{ 'ok' if cat == 'success' else 'err' }}">{{ msg }}</div>
        {% endfor %}
      {% endif %}
    {% endwith %}

    <div class="player">
      {% if player_kind == 'video' %}
      <video controls playsinline preload="metadata" {% if movie.poster_url %}poster="{{ movie.poster_url }}"{% endif %} src="{{ embed_url }}"></video>
      {% elif embed_url %}
      <iframe src="{{ embed_url }}" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowfullscreen></iframe>
      {% else %}
      <div style="padding:52px;text-align:center;color:#94a3b8;">Chưa có nguồn phát cho phim này.</div>
      {% endif %}
    </div>

    <div class="action-row">
      <button type="button" class="btn" onclick="likeDetail()">
        <i class="fa-regular fa-heart"></i> Yêu thích (<span id="detailLikes">{{ movie.likes or 0 }}</span>)
      </button>
      <button type="button" class="btn btn-dark" onclick="copyShareLink()">
        <i class="fa-solid fa-share-nodes"></i> Copy link xem phim
      </button>
    </div>

    <div class="desc">{{ movie.description|nl2br }}</div>

    <div class="two-col">
      <div class="box-card">
        <h3>Bình luận khán giả ({{ comments|length }})</h3>
        <form method="post" style="margin-top:10px;">
          <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
          <input type="hidden" name="form_type" value="comment">
          <input type="text" name="author" value="{{ current_user.username if current_user else '' }}" placeholder="Tên của bạn hiển thị khi xem">
          <textarea name="content" rows="3" placeholder="Viết cảm nhận của bạn về bộ phim..." required></textarea>
          <button type="submit" class="btn">Gửi &amp; lưu bình luận</button>
        </form>
        {% for c in comments %}
        <div class="cmt">
          <strong>{{ c.author }}</strong>: <span>{{ c.content }}</span>
        </div>
        {% else %}
        <div class="cmt" style="color:#94a3b8;">Chưa có bình luận nào.</div>
        {% endfor %}
      </div>

      <div class="box-card">
        <h3>Lưu chữ / Ghi chú phim ({{ notes|length }})</h3>
        <form method="post" style="margin-top:10px;">
          <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
          <input type="hidden" name="form_type" value="note">
          <input type="text" name="reader_name" value="{{ current_user.username if current_user else '' }}" placeholder="Tên người lưu ghi chú">
          <textarea name="note_text" rows="3" placeholder="Lưu đoạn trích, mốc thời gian hoặc ghi chú chữ..." required></textarea>
          <button type="submit" class="btn btn-dark">Lưu ghi chú chữ</button>
        </form>
        {% for n in notes %}
        <div class="cmt">
          <strong>{{ n.reader_name }}</strong>: <span>{{ n.note_text }}</span>
        </div>
        {% else %}
        <div class="cmt" style="color:#94a3b8;">Chưa có ghi chú chữ nào được lưu.</div>
        {% endfor %}
      </div>
    </div>
  </div>

  <div class="toast" id="toast">Đã sao chép link!</div>

  <script>
    const movieId = {{ movie.id }};
    const csrfToken = "{{ csrf_token() }}";

    function showToast(msg) {
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.classList.add("show");
      setTimeout(() => el.classList.remove("show"), 2000);
    }

    async function likeDetail() {
      const res = await fetch(`/api/like/${movieId}`, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRFToken": csrfToken}
      });
      const j = await res.json();
      if (j.ok) {
        document.getElementById("detailLikes").textContent = j.likes;
        showToast("Đã thả tim cho phim!");
      }
    }

    async function copyShareLink() {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(window.location.href);
      }
      showToast("Đã copy link xem phim!");
    }
  </script>
</body>
</html>
"""

ADMIN_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Đăng Video &amp; Quản Trị | CineAI</title>
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
  <style>
    *{box-sizing:border-box;margin:0;padding:0;font-family:'Segoe UI',sans-serif}
    body{background:#090d16;color:#f8fafc;padding:20px}
    .wrap{max-width:940px;margin:0 auto;background:#111827;border:1px solid #1f2937;border-radius:18px;padding:24px}
    .top-bar{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px}
    a{color:#fda4af;text-decoration:none;font-weight:700;font-size:13.5px}
    .user-badge{font-size:12.5px;font-weight:700;padding:6px 12px;border-radius:999px;background:rgba(16,185,129,0.16);border:1px solid #10b981;color:#a7f3d0}
    .alert{padding:12px 14px;border-radius:11px;margin-bottom:14px;font-size:13.5px;font-weight:600}
    .alert.ok{background:rgba(16,185,129,0.16);border:1px solid #10b981;color:#a7f3d0}
    .alert.err{background:rgba(239,68,68,0.16);border:1px solid #ef4444;color:#fecaca}
    .storage-note{background:rgba(99,102,241,0.12);border:1px solid #4338ca;color:#e0e7ff;padding:11px 14px;border-radius:12px;font-size:13px;margin-bottom:16px;line-height:1.5}
    .panel-box{background:#090d16;border:1px solid #1e293b;border-radius:14px;padding:16px;margin-bottom:18px}
    .panel-title{font-size:15px;font-weight:800;margin-bottom:10px;color:#fff;display:flex;align-items:center;gap:8px}
    label{display:block;font-size:12.5px;color:#cbd5e1;margin-bottom:5px;font-weight:600}
    input,select,textarea{width:100%;padding:10px 12px;border:1px solid #334155;background:#111827;color:#fff;border-radius:10px;margin-bottom:12px;font-family:inherit;font-size:14px}
    input[type="file"]{padding:8px;background:#0f172a}
    .row-2{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
    .btn{background:#f43f5e;color:#fff;border:none;padding:10px 18px;border-radius:10px;font-weight:700;font-size:13.5px;cursor:pointer;display:inline-flex;align-items:center;gap:7px}
    .btn-ai{background:linear-gradient(135deg,#6366f1,#8b5cf6);color:#fff;border:none;padding:9px 15px;border-radius:10px;font-weight:700;font-size:13px;cursor:pointer;display:inline-flex;align-items:center;gap:6px}
    .item{border:1px solid #1e293b;border-radius:12px;padding:13px;margin-top:12px;background:#090d16;display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}
    .item-meta{font-size:12px;color:#94a3b8;margin-top:4px}
    .cmt-item{border-bottom:1px solid #1e293b;padding:9px 0;display:flex;justify-content:space-between;align-items:center;gap:10px;font-size:13.5px}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top-bar">
      <h2><i class="fa-solid fa-clapperboard"></i> Đăng Video &amp; Quản Trị Phim</h2>
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
        <span class="user-badge"><i class="fa-solid fa-user-check"></i> {{ current_user.username }}</span>
        <a href="/">Xem trang chủ</a> &nbsp;|&nbsp;
        <a href="/logout">Đăng xuất</a>
      </div>
    </div>

    <div class="storage-note">
      <strong>Lưu ý lưu trữ:</strong> Dữ liệu phim, bình luận và ghi chú chữ được lưu vào database (PostgreSQL nếu có <code>DATABASE_URL</code>). Với file video/poster tải trực tiếp lên Render không gắn Disk, file có thể bị xóa khi restart/redeploy — ưu tiên dùng link video ngoài (YouTube/MP4/CDN) hoặc gắn Persistent Disk nếu muốn giữ file lâu dài.
    </div>

    {% with messages = get_flashed_messages(with_categories=true) %}
      {% if messages %}
        {% for cat, msg in messages %}
          <div class="alert {{ 'ok' if cat == 'success' else 'err' }}">{{ msg }}</div>
        {% endfor %}
      {% endif %}
    {% endwith %}

    <div class="panel-box">
      <div class="panel-title"><i class="fa-solid fa-wand-magic-sparkles"></i> AI Điền Nhanh Thông Tin Phim</div>
      <input type="text" id="aiTitleHint" placeholder="Nhập tên phim hoặc chủ đề (VD: Chiến Binh Thành Phố Ngầm)...">
      <button type="button" class="btn-ai" onclick="fillMovieAI()"><i class="fa-solid fa-sparkles"></i> AI tự điền thể loại, năm &amp; mô tả</button>
    </div>

    <form method="post" enctype="multipart/form-data" class="panel-box">
      <div class="panel-title"><i class="fa-solid fa-cloud-arrow-up"></i> Đăng Phim / Video Mới (Lưu Dữ Liệu)</div>
      <input type="hidden" name="csrf_token" id="csrfToken" value="{{ csrf_token() }}">
      <input type="hidden" name="action" value="create">

      <label for="fTitle">Tên phim *</label>
      <input type="text" name="title" id="fTitle" placeholder="Nhập tên phim..." required>

      <div class="row-2">
        <div>
          <label for="fGenre">Thể loại</label>
          <select name="genre" id="fGenre">
            {% for g_name in genres if g_name != 'Tất cả' %}
            <option value="{{ g_name }}">{{ g_name }}</option>
            {% endfor %}
          </select>
        </div>
        <div>
          <label for="fYear">Năm phát hành</label>
          <input type="number" name="year" id="fYear" value="2025" min="1900" max="2100">
        </div>
        <div>
          <label for="fDuration">Thời lượng</label>
          <input type="text" name="duration" id="fDuration" value="110 phút" placeholder="VD: 110 phút">
        </div>
      </div>

      <div class="row-2">
        <div>
          <label for="videoFile">Tải file video từ máy (MP4, WebM, MOV, M4V)</label>
          <input type="file" name="video_file" id="videoFile" accept=".mp4,.webm,.ogg,.mov,.m4v,video/*">
        </div>
        <div>
          <label for="fVideo">Hoặc dán link video (YouTube, Vimeo, .mp4, .m3u8)</label>
          <input type="url" name="video_url" id="fVideo" placeholder="https://www.youtube.com/watch?v=... hoặc https://.../video.mp4">
        </div>
      </div>

      <div class="row-2">
        <div>
          <label for="posterFile">Tải ảnh poster từ máy (JPG, PNG, WebP)</label>
          <input type="file" name="poster_file" id="posterFile" accept=".jpg,.jpeg,.png,.webp,.gif,image/*">
        </div>
        <div>
          <label for="fPoster">Hoặc dán link ảnh poster</label>
          <input type="url" name="poster_url" id="fPoster" placeholder="https://.../poster.jpg">
        </div>
      </div>

      <label for="fDesc">Mô tả / Tóm tắt nội dung phim *</label>
      <textarea name="description" id="fDesc" rows="4" placeholder="Nhập tóm tắt nội dung phim..." required></textarea>

      <button type="submit" class="btn"><i class="fa-solid fa-floppy-disk"></i> Đăng &amp; Lưu Phim</button>
    </form>

    <div class="panel-box">
      <div class="panel-title"><i class="fa-solid fa-list"></i> Danh Sách Phim Đã Lưu ({{ movies|length }})</div>
      {% for m in movies %}
      <div class="item">
        <div>
          <strong>#{{ m.id }} — <a href="/movie/{{ m.id }}">{{ m.title }}</a></strong>
          <div class="item-meta">{{ m.genre }} • {{ m.year }} • {{ m.duration }} • {{ m.views }} lượt xem • {{ m.likes }} tim</div>
          <div class="item-meta">Nguồn phát: <code>{{ m.video_url }}</code></div>
          <p style="margin-top:6px;font-size:13.5px;color:#cbd5e1;">{{ m.description }}</p>
        </div>
        <form method="post" onsubmit="return confirm('Xóa phim #{{ m.id }} này?');">
          <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
          <input type="hidden" name="action" value="delete">
          <input type="hidden" name="movie_id" value="{{ m.id }}">
          <button type="submit" class="btn" style="background:#ef4444;padding:7px 13px;font-size:12.5px;"><i class="fa-solid fa-trash"></i> Xóa</button>
        </form>
      </div>
      {% endfor %}
    </div>

    <div class="panel-box">
      <div class="panel-title"><i class="fa-regular fa-comments"></i> Bình Luận Gần Đây ({{ recent_comments|length }})</div>
      {% for c in recent_comments %}
      <div class="cmt-item">
        <div>
          <strong>{{ c.author }}</strong> (Phim #{{ c.movie_id }}): <span>{{ c.content }}</span>
        </div>
        <form method="post" style="margin:0;">
          <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
          <input type="hidden" name="action" value="delete_comment">
          <input type="hidden" name="comment_id" value="{{ c.id }}">
          <button type="submit" class="btn" style="background:#dc2626;padding:5px 10px;font-size:12px;">Xóa</button>
        </form>
      </div>
      {% else %}
      <div style="color:#94a3b8;font-size:13.5px;">Chưa có bình luận nào.</div>
      {% endfor %}
    </div>

    <div class="panel-box">
      <div class="panel-title"><i class="fa-regular fa-bookmark"></i> Ghi Chú Chữ Đã Lưu ({{ recent_notes|length }})</div>
      {% for n in recent_notes %}
      <div class="cmt-item">
        <div>
          <strong>{{ n.reader_name }}</strong> (Phim #{{ n.movie_id or 'Chung' }}): <span>{{ n.note_text }}</span>
        </div>
        <form method="post" style="margin:0;">
          <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
          <input type="hidden" name="action" value="delete_note">
          <input type="hidden" name="note_id" value="{{ n.id }}">
          <button type="submit" class="btn" style="background:#dc2626;padding:5px 10px;font-size:12px;">Xóa</button>
        </form>
      </div>
      {% else %}
      <div style="color:#94a3b8;font-size:13.5px;">Chưa có ghi chú chữ nào.</div>
      {% endfor %}
    </div>
  </div>

  <script>
    async function fillMovieAI() {
      const hint = document.getElementById("aiTitleHint").value.trim() || document.getElementById("fTitle").value.trim();
      if (!hint) return alert("Nhập tên phim hoặc ý tưởng trước!");
      const res = await fetch("/api/ai-generate-movie", {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRFToken": document.getElementById("csrfToken").value},
        body: JSON.stringify({hint})
      });
      const j = await res.json();
      if (j.ok && j.data) {
        if (j.data.title) document.getElementById("fTitle").value = j.data.title;
        if (j.data.genre) document.getElementById("fGenre").value = j.data.genre;
        if (j.data.year) document.getElementById("fYear").value = j.data.year;
        if (j.data.duration) document.getElementById("fDuration").value = j.data.duration;
        if (j.data.description) document.getElementById("fDesc").value = j.data.description;
      } else {
        alert(j.error || "Lỗi AI");
      }
    }
  </script>
</body>
</html>
"""


@app.route("/")
def index():
    q = (request.args.get("q") or "").strip()
    genre = (request.args.get("genre") or "").strip()
    active_viewers = track_active_viewer(0)

    base = Movie.query
    if genre and genre != "Tất cả":
        base = base.filter(Movie.genre == genre)

    ai_reason = ""
    rows = []

    if q and ai_client and len(q.split()) >= 2:
        candidates = base.order_by(Movie.views.desc(), Movie.id.desc()).limit(60).all()
        matched_ids, ai_reason = ai_filter_movies(q, candidates)
        if matched_ids:
            m_map = {m.id: m for m in candidates}
            rows = [m_map[i] for i in matched_ids if i in m_map]

    if not rows:
        query = base
        if q:
            like_q = f"%{q}%"
            query = query.filter(
                db.or_(
                    Movie.title.ilike(like_q),
                    Movie.description.ilike(like_q),
                    Movie.genre.ilike(like_q),
                )
            )
        rows = query.order_by(Movie.views.desc(), Movie.id.desc()).limit(40).all()

    return render_template_string(
        HOME_TEMPLATE,
        movies=[serialize_movie(m) for m in rows],
        q=q,
        active_genre=genre,
        ai_reason=ai_reason,
        genres=GENRES,
        current_user=get_current_user(),
        active_viewers=active_viewers,
    )


@app.route("/movie/<int:movie_id>", methods=["GET", "POST"])
def movie_detail(movie_id):
    movie = Movie.query.get_or_404(movie_id)
    if request.method == "POST":
        form_type = request.form.get("form_type") or "comment"
        if form_type == "note":
            reader = (request.form.get("reader_name") or "").strip() or (get_current_user().username if get_current_user() else "Người xem")
            note_txt = (request.form.get("note_text") or "").strip()
            if note_txt:
                last_n = SavedNote.query.filter_by(movie_id=movie.id).order_by(SavedNote.id.desc()).first()
                if last_n and last_n.note_text == note_txt[:1000]:
                    flash("Ghi chú này đã được lưu trước đó.", "error")
                else:
                    db.session.add(SavedNote(movie_id=movie.id, reader_name=reader[:80], note_text=note_txt[:1000]))
                    db.session.commit()
                    flash("Đã lưu ghi chú chữ thành công!", "success")
        else:
            author = (request.form.get("author") or "").strip() or (get_current_user().username if get_current_user() else "Khán giả")
            content = (request.form.get("content") or "").strip()
            if content:
                last_c = MovieComment.query.filter_by(movie_id=movie.id).order_by(MovieComment.id.desc()).first()
                if last_c and last_c.content == content[:1000]:
                    flash("Bình luận này vừa được gửi rồi.", "error")
                else:
                    db.session.add(MovieComment(movie_id=movie.id, author=author[:80], content=content[:1000]))
                    db.session.commit()
                    flash("Đã gửi & lưu bình luận!", "success")
        return redirect(url_for("movie_detail", movie_id=movie.id))

    movie.views = (movie.views or 0) + 1
    db.session.commit()
    active_viewers = track_active_viewer(movie.id)
    embed_url, player_kind = to_embed_url(movie.video_url)
    comments = MovieComment.query.filter_by(movie_id=movie.id).order_by(MovieComment.id.desc()).limit(50).all()
    notes = SavedNote.query.filter_by(movie_id=movie.id).order_by(SavedNote.id.desc()).limit(50).all()
    return render_template_string(
        DETAIL_TEMPLATE,
        movie=movie,
        embed_url=embed_url,
        player_kind=player_kind,
        comments=comments,
        notes=notes,
        current_user=get_current_user(),
        active_viewers=active_viewers,
    )


@app.route("/api/like/<int:movie_id>", methods=["POST"])
def api_like(movie_id):
    movie = Movie.query.get_or_404(movie_id)
    movie.likes = (movie.likes or 0) + 1
    db.session.commit()
    return jsonify({"ok": True, "likes": movie.likes})


@app.route("/api/ai-recommend", methods=["POST"])
def api_ai_recommend():
    data = request.get_json(silent=True) or {}
    q = (data.get("q") or "").strip()
    if not q:
        return jsonify({"ok": False, "error": "Vui lòng nhập nhu cầu xem phim."}), 400
    if not ai_client:
        return jsonify({"ok": False, "error": "Chưa cấu hình GEMINI_API_KEY."}), 503

    candidates = Movie.query.order_by(Movie.views.desc(), Movie.id.desc()).limit(60).all()
    matched_ids, reason = ai_filter_movies(q, candidates)
    m_map = {m.id: m for m in candidates}
    if matched_ids:
        movies = [serialize_movie(m_map[i]) for i in matched_ids if i in m_map]
        return jsonify({"ok": True, "reason": reason or f'Gợi ý theo nhu cầu: "{q}"', "movies": movies})

    like_q = f"%{q}%"
    fb = Movie.query.filter(
        db.or_(Movie.title.ilike(like_q), Movie.description.ilike(like_q))
    ).limit(20).all()
    return jsonify({"ok": True, "reason": reason or f'Phim liên quan "{q}"', "movies": [serialize_movie(m) for m in fb]})


@app.route("/api/ai-chat", methods=["POST"])
def api_ai_chat():
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    history = data.get("history") or []
    if not message:
        return jsonify({"ok": False, "reply": "Bạn muốn xem phim thể loại gì?"})
    if not ai_client:
        return jsonify({"ok": False, "reply": "Chưa cấu hình GEMINI_API_KEY trên hệ thống."})

    movies = Movie.query.order_by(Movie.views.desc(), Movie.id.desc()).limit(25).all()
    catalog_txt = "\n".join([f"- [ID {m.id}] {m.title} ({m.genre}, {m.year}): {m.description[:85]}" for m in movies])
    hist_txt = "\n".join([
        f"{'Khách' if h.get('role') == 'user' else 'AI'}: {str(h.get('text') or '')[:180]}"
        for h in history[-6:]
    ])

    prompt = (
        f"Bạn là trợ lý gợi ý phim thân thiện.\n"
        f"Danh sách phim có sẵn:\n{catalog_txt}\n\n"
        f"Hội thoại gần đây:\n{hist_txt if hist_txt else '(Chưa có)'}\n\n"
        f'Người xem hỏi: "{message}"\n\n'
        f"Trả lời ngắn gọn bằng tiếng Việt, gợi ý phim phù hợp kèm đường dẫn /movie/<ID> nếu có trong danh sách."
    )
    try:
        reply = generate_ai_text(prompt)
        return jsonify({"ok": True, "reply": reply})
    except Exception as e:
        log.warning("AI movie chat error: %s", e)
        return jsonify({"ok": False, "reply": "AI đang bận, bạn thử lại sau ít giây nhé!"})


@app.route("/api/ai-generate-movie", methods=["POST"])
@admin_required
def api_ai_generate_movie():
    if not ai_client:
        return jsonify({"ok": False, "error": "Chưa cấu hình GEMINI_API_KEY"}), 503
    data = request.get_json(silent=True) or {}
    hint = (data.get("hint") or "").strip()
    if not hint:
        return jsonify({"ok": False, "error": "Nhập tên phim trước"}), 400

    prompt = (
        f'Tạo thông tin giới thiệu cho phim: "{hint}".\n'
        f"Chỉ trả về JSON hợp lệ:\n"
        f'{{"title": "tên phim", "genre": "Hành động hoặc Tình cảm hoặc Kinh dị hoặc Hoạt hình & Gia đình hoặc Khoa học viễn tưởng", "year": 2025, "duration": "115 phút", "description": "tóm tắt hấp dẫn 2-3 câu"}}'
    )
    try:
        raw = generate_ai_text(prompt)
        parsed = _extract_json_object(raw)
        return jsonify({"ok": True, "data": parsed})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/login", methods=["GET", "POST"])
def login():
    next_url = request.args.get("next") or url_for("admin")
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        user = User.query.filter_by(username=username).first()
        if user and user.password and check_password_hash(user.password, password):
            session.permanent = True
            session["user_id"] = user.id
            return redirect(next_url if next_url.startswith("/") else url_for("admin"))
        return render_template_string("<h3>Sai thông tin đăng nhập</h3><a href='/login'>Thử lại</a>"), 401
    return render_template_string("""
    <form method="post" style="max-width:340px;margin:60px auto;font-family:sans-serif;">
      <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
      <h2>Đăng nhập Quản trị</h2>
      <input type="text" name="username" placeholder="Username" required style="width:100%;padding:8px;margin-bottom:8px;"><br>
      <input type="password" name="password" placeholder="Password" required style="width:100%;padding:8px;margin-bottom:8px;"><br>
      <button type="submit" style="padding:8px 16px;">Đăng nhập</button>
    </form>
    """)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
    if request.method == "POST":
        action = request.form.get("action") or "create"

        if action == "delete":
            mid = request.form.get("movie_id", type=int)
            obj = Movie.query.get(mid)
            if obj:
                _remove_local_upload_if_owned(obj.video_url)
                _remove_local_upload_if_owned(obj.poster_url)
                MovieComment.query.filter_by(movie_id=obj.id).delete()
                SavedNote.query.filter_by(movie_id=obj.id).delete()
                db.session.delete(obj)
                db.session.commit()
                flash(f"Đã xóa phim #{mid}.", "success")
            return redirect(url_for("admin"))

        if action == "delete_comment":
            cid = request.form.get("comment_id", type=int)
            cmt = MovieComment.query.get(cid)
            if cmt:
                db.session.delete(cmt)
                db.session.commit()
                flash("Đã xóa bình luận.", "success")
            return redirect(url_for("admin"))

        if action == "delete_note":
            nid = request.form.get("note_id", type=int)
            note_obj = SavedNote.query.get(nid)
            if note_obj:
                db.session.delete(note_obj)
                db.session.commit()
                flash("Đã xóa ghi chú chữ.", "success")
            return redirect(url_for("admin"))

        title = (request.form.get("title") or "").strip()
        description = (request.form.get("description") or "").strip()
        raw_video_url = (request.form.get("video_url") or "").strip()
        raw_poster_url = (request.form.get("poster_url") or "").strip()

        saved_video_url, video_err = _save_uploaded_media(
            request.files.get("video_file"), VIDEO_UPLOAD_DIR, "/static/uploads/videos", ALLOWED_VIDEO_EXTS
        )
        saved_poster_url, poster_err = _save_uploaded_media(
            request.files.get("poster_file"), POSTER_UPLOAD_DIR, "/static/uploads/posters", ALLOWED_IMAGE_EXTS
        )

        if video_err:
            _remove_local_upload_if_owned(saved_poster_url)
            flash(video_err, "error")
            return redirect(url_for("admin"))
        if poster_err:
            _remove_local_upload_if_owned(saved_video_url)
            flash(poster_err, "error")
            return redirect(url_for("admin"))

        final_video_url = saved_video_url or raw_video_url
        final_poster_url = saved_poster_url or raw_poster_url

        if not title or not description or not final_video_url:
            _remove_local_upload_if_owned(saved_video_url)
            _remove_local_upload_if_owned(saved_poster_url)
            flash("Vui lòng nhập đủ Tên phim, Mô tả và tải file video hoặc dán link video.", "error")
            return redirect(url_for("admin"))

        yr = request.form.get("year", type=int) or 2025
        try:
            m = Movie(
                title=title[:200],
                genre=(request.form.get("genre") or "Hành động").strip(),
                year=yr,
                duration=(request.form.get("duration") or "110 phút").strip()[:40],
                poster_url=final_poster_url,
                video_url=final_video_url,
                description=description,
            )
            db.session.add(m)
            db.session.commit()
            flash(f"Đã lưu phim #{m.id} — '{m.title}' thành công!", "success")
        except Exception as e:
            db.session.rollback()
            _remove_local_upload_if_owned(saved_video_url)
            _remove_local_upload_if_owned(saved_poster_url)
            log.exception("Failed saving movie: %s", e)
            flash("Lưu phim thất bại do lỗi cơ sở dữ liệu.", "error")

        return redirect(url_for("admin"))

    rows = Movie.query.order_by(Movie.id.desc()).limit(100).all()
    recent_comments = MovieComment.query.order_by(MovieComment.id.desc()).limit(30).all()
    recent_notes = SavedNote.query.order_by(SavedNote.id.desc()).limit(30).all()
    return render_template_string(
        ADMIN_TEMPLATE,
        movies=[serialize_movie(m) for m in rows],
        recent_comments=recent_comments,
        recent_notes=recent_notes,
        genres=GENRES,
        current_user=get_current_user(),
    )


def ensure_user_schema():
    inspector = inspect(db.engine)
    if "user" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("user")}
        if "password" not in cols:
            db.session.execute(text('ALTER TABLE "user" ADD COLUMN password VARCHAR(200)'))
            db.session.commit()
        if "role" not in cols:
            db.session.execute(text('ALTER TABLE "user" ADD COLUMN role VARCHAR(20) DEFAULT \'admin\''))
            db.session.commit()


def seed_default_data():
    admin_user = os.environ.get("ADMIN_USERNAME", "admin")
    admin_pass = os.environ.get("ADMIN_PASSWORD")
    if admin_pass:
        existing = User.query.filter_by(username=admin_user).first()
        hashed = generate_password_hash(admin_pass)
        if existing:
            existing.password = hashed
            existing.role = "admin"
        else:
            db.session.add(User(username=admin_user, password=hashed, role="admin"))

    if Movie.query.count() == 0:
        samples = [
            Movie(
                title="Chuyến Tàu Tốc Hành Đêm",
                genre="Hành động",
                year=2025,
                duration="118 phút",
                video_url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
                description="Một chuyến tàu đêm xuyên qua vùng núi bất ngờ gặp sự cố hệ thống và chuỗi thử thách sinh tử, buộc các hành khách phải hợp lực để tìm lối thoát.",
                views=120,
                likes=24,
            ),
            Movie(
                title="Khu Vườn Mùa Hạ",
                genre="Tình cảm",
                year=2024,
                duration="104 phút",
                video_url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
                description="Câu chuyện nhẹ nhàng về hai người trẻ tình cờ gặp lại nhau tại một thị trấn ven biển vào mùa hè, cùng chữa lành những nuối tiếc cũ.",
                views=95,
                likes=31,
            ),
            Movie(
                title="Biệt Đội Thỏ Thông Minh",
                genre="Hoạt hình & Gia đình",
                year=2025,
                duration="92 phút",
                video_url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
                description="Bộ phim hoạt hình vui nhộn theo chân nhóm bạn nhỏ khám phá khu rừng bí mật đầy những phát minh kỳ thú và bài học về tình bạn.",
                views=150,
                likes=40,
            ),
        ]
        db.session.add_all(samples)
    db.session.commit()


with app.app_context():
    try:
        db.create_all()
        ensure_user_schema()
        seed_default_data()
    except Exception as e:
        db.session.rollback()
        log.warning("DB init/seed warning: %s", e)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=not IS_PROD)
