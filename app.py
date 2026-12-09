import os
import re
import json
import time
import hmac
import secrets
import logging
from datetime import timedelta
from functools import wraps
from flask import (
    Flask, request, redirect, url_for,
    session, abort, g, render_template_string, jsonify
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
import markupsafe
from google import genai

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("tangtuongtac")

IS_PROD = bool(os.environ.get("RENDER")) or os.environ.get("APP_ENV") == "production"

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
)

db_url = os.environ.get("DATABASE_URL")
if db_url:
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)
    app.config["SQLALCHEMY_DATABASE_URI"] = db_url
else:
    basedir = os.path.abspath(os.path.dirname(__file__))
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(basedir, "tangtuongtac.db")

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

CATEGORIES = [
    "Tất cả",
    "Sinh nhật & Kỷ niệm",
    "Kéo tương tác & Minigame",
    "Thả thính & Vui nhộn",
    "Tri ân & Gắn kết",
]

db = SQLAlchemy(app)


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    role = db.Column(db.String(20), default="admin")


class InteractivePost(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    category = db.Column(db.String(100), default="Sinh nhật & Kỷ niệm")
    tag = db.Column(db.String(60), default="Hot")
    content = db.Column(db.Text, nullable=False)
    cta_prompt = db.Column(db.String(200), default="Bình luận tên người bạn muốn gửi lời chúc này nhé!")
    likes = db.Column(db.Integer, default=0)
    shares = db.Column(db.Integer, default=0)


class GuestWish(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("interactive_post.id"), nullable=False)
    sender_name = db.Column(db.String(80), default="Khách")
    message = db.Column(db.Text, nullable=False)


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
    if request.path in ("/api/ai-search", "/api/ai-chat"):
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


def serialize_post(p):
    wish_count = GuestWish.query.filter_by(post_id=p.id).count()
    return {
        "id": p.id,
        "title": p.title,
        "category": p.category,
        "tag": p.tag,
        "content": p.content,
        "cta_prompt": p.cta_prompt,
        "likes": p.likes or 0,
        "shares": p.shares or 0,
        "wishes": wish_count,
    }


def ai_smart_filter_posts(query_text, posts):
    if not ai_client or not query_text or not posts:
        return None, ""
    cache_key = f"{query_text.lower().strip()}|{[p.id for p in posts[:60]]}"
    now = time.time()
    cached = _AI_CACHE.get(cache_key)
    if cached and (now - cached["ts"]) < _AI_CACHE_TTL:
        return cached["ids"], cached["reason"]

    items = [
        {
            "id": p.id,
            "title": p.title,
            "category": p.category,
            "tag": p.tag,
            "content": (p.content or "")[:140],
        }
        for p in posts[:60]
    ]
    prompt = (
        f"Bạn là trợ lý lọc nội dung tương tác cho người dùng.\n"
        f'Nhu cầu người dùng: "{query_text}"\n\n'
        f"Danh sách mẫu tương tác (JSON):\n{json.dumps(items, ensure_ascii=False)}\n\n"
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
        log.warning("AI filter error: %s", e)
        return None, ""


HOME_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Không Gian Tương Tác &amp; Chúc Mừng AI</title>
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
  <style>
    *{box-sizing:border-box;margin:0;padding:0;font-family:'Segoe UI',Tahoma,Geneva,Verdana,sans-serif}
    body{background:#f5f7fb;color:#1f2937;padding-bottom:84px}
    .topbar{background:linear-gradient(135deg,#ec4899,#8b5cf6);color:#fff;padding:14px 0;position:sticky;top:0;z-index:100;box-shadow:0 4px 16px rgba(139,92,246,0.2)}
    .topbar-inner{max-width:1120px;margin:0 auto;padding:0 18px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
    .brand{font-size:20px;font-weight:900;color:#fff;text-decoration:none;display:flex;align-items:center;gap:8px}
    .nav-links{display:flex;gap:8px;align-items:center}
    .nav-links a{color:#fff;text-decoration:none;font-size:13px;font-weight:700;padding:7px 14px;border-radius:999px;background:rgba(255,255,255,0.18)}
    .nav-links a:hover,.nav-links a.active{background:#fff;color:#7c3aed}
    .container{max-width:1120px;margin:20px auto;padding:0 18px}

    .hero{background:linear-gradient(135deg,#fdf2f8,#eef2ff);border:1px solid #e9d5ff;border-radius:18px;padding:22px;margin-bottom:18px;display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap}
    .hero h1{font-size:23px;color:#311042;margin-bottom:6px}
    .hero p{font-size:14px;color:#4b5563;line-height:1.5}
    .hero-badge{background:#7c3aed;color:#fff;padding:10px 16px;border-radius:14px;font-weight:800;font-size:13px;text-align:center}

    .search-panel{background:#fff;border-radius:16px;padding:16px;box-shadow:0 2px 12px rgba(0,0,0,0.04);margin-bottom:18px}
    .search-row{display:flex;gap:10px;flex-wrap:wrap}
    .search-row input{flex:1;min-width:210px;border:2px solid #e5e7eb;border-radius:12px;padding:10px 14px;font-size:14.5px;outline:none}
    .search-row input:focus{border-color:#8b5cf6}
    .btn{border:none;border-radius:12px;padding:0 18px;height:42px;font-weight:700;font-size:13.5px;cursor:pointer;display:inline-flex;align-items:center;gap:6px;text-decoration:none}
    .btn-primary{background:#ec4899;color:#fff}
    .btn-ai{background:linear-gradient(135deg,#6366f1,#8b5cf6);color:#fff}
    .btn-light{background:#f3f4f6;color:#374151}

    .quick-chips{display:flex;gap:7px;flex-wrap:wrap;margin-top:10px;align-items:center;font-size:12px;color:#6b7280}
    .chip{background:#f9fafb;border:1px solid #e5e7eb;border-radius:999px;padding:4px 11px;font-size:12px;font-weight:600;color:#374151;cursor:pointer}
    .chip:hover{border-color:#8b5cf6;color:#6d28d9;background:#f5f3ff}

    .ai-reason{margin-top:12px;background:#f5f3ff;border:1px solid #ddd6fe;color:#4c1d95;padding:10px 14px;border-radius:10px;font-size:13px;display:none;align-items:center;gap:8px}
    .ai-reason.show{display:flex}

    .cats{display:flex;gap:8px;overflow-x:auto;margin-top:12px;padding-top:12px;border-top:1px solid #f1f5f9}
    .cat-pill{text-decoration:none;color:#4b5563;background:#f8fafc;border:1px solid #e2e8f0;padding:6px 14px;border-radius:999px;font-size:12.5px;font-weight:600;white-space:nowrap}
    .cat-pill.active,.cat-pill:hover{background:#fdf2f8;color:#db2777;border-color:#f9a8d4}

    .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:16px}
    .card{background:#fff;border:1px solid #e5e7eb;border-radius:14px;padding:16px;display:flex;flex-direction:column;gap:10px;box-shadow:0 2px 8px rgba(0,0,0,0.03);transition:0.2s}
    .card:hover{transform:translateY(-2px);box-shadow:0 8px 20px rgba(0,0,0,0.07)}
    .card-top{display:flex;justify-content:space-between;align-items:center;gap:8px}
    .badge-cat{font-size:11px;font-weight:700;color:#7c3aed;background:#f3e8ff;padding:3px 9px;border-radius:999px}
    .badge-tag{font-size:11px;font-weight:700;color:#db2777;background:#fce7f3;padding:3px 9px;border-radius:999px}
    .card-title{font-size:16px;font-weight:800;color:#111827;text-decoration:none}
    .card-title:hover{color:#7c3aed}
    .card-body-text{font-size:13.5px;color:#374151;line-height:1.5;background:#fafafa;padding:10px;border-radius:10px;border:1px dashed #e5e7eb}
    .card-cta{font-size:12px;color:#6b7280;font-style:italic}
    .card-actions{margin-top:auto;display:flex;gap:8px;flex-wrap:wrap}
    .act-btn{border:1px solid #e5e7eb;background:#fff;color:#374151;border-radius:9px;padding:7px 11px;font-size:12.5px;font-weight:700;cursor:pointer;display:inline-flex;align-items:center;gap:5px;text-decoration:none}
    .act-btn:hover{border-color:#8b5cf6;color:#6d28d9}
    .act-btn.liked{background:#fdf2f8;border-color:#f472b6;color:#db2777}

    .ai-fab{position:fixed;bottom:22px;right:22px;width:56px;height:56px;border-radius:50%;background:linear-gradient(135deg,#ec4899,#6366f1);color:#fff;border:none;font-size:22px;box-shadow:0 8px 24px rgba(0,0,0,0.2);cursor:pointer;z-index:1000}
    .ai-panel{position:fixed;bottom:88px;right:22px;width:360px;max-width:calc(100vw - 32px);background:#fff;border-radius:16px;box-shadow:0 12px 32px rgba(0,0,0,0.18);border:1px solid #e5e7eb;overflow:hidden;z-index:1000;display:none;flex-direction:column}
    .ai-panel.open{display:flex}
    .ai-head{background:linear-gradient(135deg,#6366f1,#ec4899);color:#fff;padding:12px 14px;font-weight:700;font-size:14px;display:flex;justify-content:space-between;align-items:center}
    .ai-msgs{padding:12px;height:250px;overflow-y:auto;display:flex;flex-direction:column;gap:8px;background:#f9fafb;font-size:13px}
    .msg{padding:9px 12px;border-radius:12px;max-width:86%;line-height:1.45;white-space:pre-line}
    .msg.bot{background:#eef2ff;color:#1e1b4b;align-self:flex-start}
    .msg.bot a{color:#4f46e5;font-weight:700}
    .msg.user{background:#ec4899;color:#fff;align-self:flex-end}
    .ai-form{display:flex;gap:6px;padding:8px;border-top:1px solid #eee;background:#fff}
    .ai-form input{flex:1;border:1px solid #ddd;border-radius:8px;padding:8px 10px;font-size:13px;outline:none}
    .ai-form button{background:#6366f1;color:#fff;border:none;border-radius:8px;padding:0 12px;cursor:pointer;font-weight:700}

    .toast{position:fixed;bottom:22px;left:22px;background:#111827;color:#fff;padding:10px 15px;border-radius:10px;font-size:13px;font-weight:600;opacity:0;transform:translateY(8px);transition:0.2s;pointer-events:none;z-index:1001}
    .toast.show{opacity:1;transform:translateY(0)}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <a href="/" class="brand"><i class="fa-solid fa-sparkles"></i> TƯƠNG TÁC &amp; CHÚC MỪNG</a>
      <div class="nav-links">
        <a href="/" class="active">Khám phá</a>
        <a href="/admin">Quản trị AI</a>
      </div>
    </div>
  </header>

  <div class="container">
    <section class="hero">
      <div>
        <h1>Tạo Lời Chúc &amp; Nội Dung Kéo Tương Tác Thông Minh</h1>
        <p>Tìm nhanh theo tâm trạng, gửi lời nhắn tương tác, copy lời dẫn 1 chạm hoặc nhờ Trợ lý AI viết lời chúc riêng cho bạn.</p>
      </div>
      <div class="hero-badge"><i class="fa-solid fa-robot"></i> AI TƯƠNG TÁC SẴN SÀNG</div>
    </section>

    <section class="search-panel">
      <form class="search-row" method="GET" action="/" id="searchForm">
        <input type="text" id="qInput" name="q" value="{{ q or '' }}" placeholder="Tìm lời chúc sinh nhật, câu hỏi kéo tương tác, tâm trạng...">
        <button type="submit" class="btn btn-primary"><i class="fa-solid fa-magnifying-glass"></i> Tìm nhanh</button>
        <button type="button" class="btn btn-ai" id="btnAISearch" onclick="runAISearch()"><i class="fa-solid fa-wand-magic-sparkles"></i> Tìm bằng AI</button>
        {% if q or active_cat %}
        <a href="/" class="btn btn-light">Đặt lại</a>
        {% endif %}
      </form>

      <div class="quick-chips">
        <span>Gợi ý:</span>
        <button type="button" class="chip" onclick="quickSearch('lời chúc sinh nhật ấm áp ý nghĩa')">Lời chúc sinh nhật</button>
        <button type="button" class="chip" onclick="quickSearch('câu hỏi kéo bình luận tương tác')">Kéo tương tác</button>
        <button type="button" class="chip" onclick="quickSearch('lời nhắn vui nhộn hài hước')">Vui nhộn</button>
      </div>

      <div id="aiReasonBox" class="ai-reason {% if ai_reason %}show{% endif %}">
        <i class="fa-solid fa-robot"></i>
        <span id="aiReasonText">{{ ai_reason or '' }}</span>
      </div>

      <div class="cats">
        {% for c in categories %}
        <a href="{% if c == 'Tất cả' %}/{% else %}/?cat={{ c|urlencode }}{% endif %}"
           class="cat-pill {% if (not active_cat and c == 'Tất cả') or active_cat == c %}active{% endif %}">{{ c }}</a>
        {% endfor %}
      </div>
    </section>

    <div class="grid" id="postsGrid">
      {% for p in posts %}
      <div class="card" data-id="{{ p.id }}" data-text="{{ p.content }}">
        <div class="card-top">
          <span class="badge-cat">{{ p.category }}</span>
          <span class="badge-tag">#{{ p.tag }}</span>
        </div>
        <a href="/item/{{ p.id }}" class="card-title">{{ p.title }}</a>
        <div class="card-body-text">{{ p.content|nl2br }}</div>
        <div class="card-cta">{{ p.cta_prompt }}</div>
        <div class="card-actions">
          <button type="button" class="act-btn" onclick="reactPost({{ p.id }}, 'like', this)">
            <i class="fa-regular fa-heart"></i> <span class="like-num">{{ p.likes }}</span>
          </button>
          <button type="button" class="act-btn" onclick="copyPost({{ p.id }}, this)">
            <i class="fa-regular fa-copy"></i> Copy
          </button>
          <a href="/item/{{ p.id }}" class="act-btn">
            <i class="fa-regular fa-comment-dots"></i> Gửi lời nhắn ({{ p.wishes }})
          </a>
        </div>
      </div>
      {% endfor %}
    </div>
  </div>

  <button type="button" class="ai-fab" title="Trợ lý AI Tương Tác" onclick="toggleChat()"><i class="fa-solid fa-robot"></i></button>

  <div class="ai-panel" id="aiPanel">
    <div class="ai-head">
      <span><i class="fa-solid fa-wand-magic-sparkles"></i> Trợ lý AI Tương Tác</span>
      <button type="button" onclick="toggleChat()" style="background:none;border:none;color:#fff;font-size:16px;cursor:pointer;">✕</button>
    </div>
    <div class="ai-msgs" id="aiMsgs">
      <div class="msg bot">Chào bạn! Mình có thể viết lời chúc sinh nhật, gợi ý câu hỏi kéo tương tác hoặc tìm mẫu phù hợp cho bạn.</div>
    </div>
    <form class="ai-form" onsubmit="sendChat(event)">
      <input type="text" id="aiInput" placeholder="Nhờ AI viết lời chúc hoặc gợi ý..." required>
      <button type="submit"><i class="fa-solid fa-paper-plane"></i></button>
    </form>
  </div>

  <div class="toast" id="toast">Đã sao chép!</div>

  <script>
    const csrfToken = "{{ csrf_token() }}";
    const chatHistory = [];

    function showToast(m) {
      const el = document.getElementById("toast");
      el.textContent = m;
      el.classList.add("show");
      setTimeout(() => el.classList.remove("show"), 2000);
    }

    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, c => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }[c]));
    }

    function renderPosts(list) {
      const grid = document.getElementById("postsGrid");
      if (!list || !list.length) {
        grid.innerHTML = '<div style="grid-column:1/-1;background:#fff;padding:28px;border-radius:14px;text-align:center;">Chưa có mẫu phù hợp. Thử từ khóa khác hoặc hỏi Trợ lý AI nhé!</div>';
        return;
      }
      grid.innerHTML = list.map(p => `
        <div class="card" data-id="${p.id}" data-text="${esc(p.content)}">
          <div class="card-top">
            <span class="badge-cat">${esc(p.category)}</span>
            <span class="badge-tag">#${esc(p.tag)}</span>
          </div>
          <a href="/item/${p.id}" class="card-title">${esc(p.title)}</a>
          <div class="card-body-text">${esc(p.content).replace(/\\n/g, "<br>")}</div>
          <div class="card-cta">${esc(p.cta_prompt)}</div>
          <div class="card-actions">
            <button type="button" class="act-btn" onclick="reactPost(${p.id}, 'like', this)">
              <i class="fa-regular fa-heart"></i> <span class="like-num">${p.likes || 0}</span>
            </button>
            <button type="button" class="act-btn" onclick="copyPost(${p.id}, this)">
              <i class="fa-regular fa-copy"></i> Copy
            </button>
            <a href="/item/${p.id}" class="act-btn">
              <i class="fa-regular fa-comment-dots"></i> Gửi lời nhắn (${p.wishes || 0})
            </a>
          </div>
        </div>
      `).join("");
    }

    async function reactPost(id, action, btn) {
      const res = await fetch(`/api/interact/${id}`, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRFToken": csrfToken},
        body: JSON.stringify({action})
      });
      const j = await res.json();
      if (j.ok) {
        btn.classList.add("liked");
        const numEl = btn.querySelector(".like-num");
        if (numEl) numEl.textContent = j.likes;
        showToast("Đã thả tim tương tác!");
      }
    }

    async function copyPost(id, btn) {
      const card = btn.closest(".card");
      const text = card ? card.dataset.text : "";
      if (text) await navigator.clipboard.writeText(text);
      fetch(`/api/interact/${id}`, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRFToken": csrfToken},
        body: JSON.stringify({action: "share"})
      });
      showToast("Đã sao chép nội dung!");
    }

    function quickSearch(q) {
      document.getElementById("qInput").value = q;
      runAISearch();
    }

    async function runAISearch() {
      const q = document.getElementById("qInput").value.trim();
      if (!q) return showToast("Nhập nội dung cần tìm nhé!");
      const btn = document.getElementById("btnAISearch");
      const old = btn.innerHTML;
      btn.disabled = true;
      btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Đang lọc...';
      try {
        const res = await fetch("/api/ai-search", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({q})
        });
        const j = await res.json();
        if (!j.ok) return showToast(j.error || "AI chưa phản hồi");
        if (j.reason) {
          document.getElementById("aiReasonText").textContent = j.reason;
          document.getElementById("aiReasonBox").classList.add("show");
        }
        renderPosts(j.posts || []);
      } catch (e) {
        showToast("Lỗi kết nối AI");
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
      bDiv.textContent = "Đang suy nghĩ...";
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
        bDiv.innerHTML = esc(reply).replace(/(\/item\/\d+)/g, '<a href="$1">$1</a>');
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

DETAIL_TEMPLATE = """
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{{ post.title }} | Tương Tác</title>
  <style>
    body{font-family:'Segoe UI',sans-serif;background:#f5f7fb;margin:0;padding:20px;color:#1f2937}
    .wrap{max-width:720px;margin:0 auto;background:#fff;border-radius:16px;padding:22px;box-shadow:0 4px 18px rgba(0,0,0,0.06)}
    .box{background:#fdf4ff;border:1px solid #f5d0fe;border-radius:12px;padding:16px;margin:14px 0;font-size:15px;line-height:1.6}
    input,textarea{width:100%;padding:10px;border:1px solid #d1d5db;border-radius:10px;margin-bottom:10px;font-family:inherit}
    button{background:#7c3aed;color:#fff;border:none;padding:10px 18px;border-radius:10px;font-weight:700;cursor:pointer}
    .wish{border-bottom:1px solid #f1f5f9;padding:10px 0}
  </style>
</head>
<body>
  <div class="wrap">
    <a href="/">← Quay lại danh sách</a>
    <h1 style="margin-top:12px;">{{ post.title }}</h1>
    <div class="box">{{ post.content|nl2br }}</div>
    <p style="color:#6b7280;font-size:13px;">{{ post.cta_prompt }}</p>
    <hr style="margin:18px 0;border:none;border-top:1px solid #eee;">
    <h3>Gửi lời nhắn / bình luận tương tác ({{ wishes|length }})</h3>
    <form method="post">
      <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
      <input type="text" name="sender_name" placeholder="Tên của bạn (tùy chọn)">
      <textarea name="message" rows="3" placeholder="Viết lời chúc hoặc bình luận của bạn..." required></textarea>
      <button type="submit">Gửi tương tác</button>
    </form>
    {% for w in wishes %}
    <div class="wish">
      <strong>{{ w.sender_name }}</strong>: <span>{{ w.message }}</span>
    </div>
    {% endfor %}
  </div>
</body>
</html>
"""

ADMIN_TEMPLATE = """
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Quản Trị Nội Dung Tương Tác AI</title>
  <style>
    body{font-family:'Segoe UI',sans-serif;background:#f5f7fb;margin:0;padding:20px;color:#1f2937}
    .wrap{max-width:860px;margin:0 auto;background:#fff;border-radius:16px;padding:22px;box-shadow:0 4px 18px rgba(0,0,0,0.06)}
    input,select,textarea{width:100%;padding:10px;border:1px solid #d1d5db;border-radius:10px;margin-bottom:10px;font-family:inherit}
    .btn{background:#7c3aed;color:#fff;border:none;padding:9px 16px;border-radius:10px;font-weight:700;cursor:pointer}
    .btn-ai{background:#ec4899;color:#fff;border:none;padding:8px 14px;border-radius:10px;font-weight:700;cursor:pointer;margin-bottom:12px}
    .item{border:1px solid #e5e7eb;border-radius:12px;padding:12px;margin-top:12px}
  </style>
</head>
<body>
  <div class="wrap">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <h2>Quản Trị Nội Dung Tương Tác</h2>
      <div><a href="/">Trang chủ</a> | <a href="/logout">Đăng xuất</a></div>
    </div>
    <hr style="margin:12px 0;border:none;border-top:1px solid #eee;">
    <input type="text" id="aiTopic" placeholder="Nhập chủ đề để AI viết mẫu nhanh (VD: chúc sinh nhật bạn thân hài hước, câu hỏi kéo tương tác cuối tuần)...">
    <button type="button" class="btn-ai" onclick="genPostAI()">✨ AI tạo mẫu tương tác</button>

    <form method="post" id="postForm">
      <input type="hidden" name="csrf_token" id="csrfToken" value="{{ csrf_token() }}">
      <input type="hidden" name="action" value="create">
      <input type="text" name="title" id="fTitle" placeholder="Tiêu đề mẫu" required>
      <select name="category" id="fCat">
        {% for c in categories if c != 'Tất cả' %}
        <option value="{{ c }}">{{ c }}</option>
        {% endfor %}
      </select>
      <input type="text" name="tag" id="fTag" placeholder="Nhãn (VD: SinhNhật, Hot, Viral)" value="Hot">
      <textarea name="content" id="fContent" rows="4" placeholder="Nội dung lời chúc / bài đăng tương tác" required></textarea>
      <input type="text" name="cta_prompt" id="fCta" placeholder="Câu kêu gọi tương tác (VD: Tag người bạn muốn gửi lời chúc này nhé!)" value="Tag người bạn muốn gửi lời chúc này nhé!">
      <button type="submit" class="btn">Lưu mẫu</button>
    </form>

    <h3 style="margin-top:24px;">Danh sách mẫu ({{ posts|length }})</h3>
    {% for p in posts %}
    <div class="item">
      <strong>#{{ p.id }} - {{ p.title }}</strong> ({{ p.category }}) • ❤️ {{ p.likes }} • 💬 {{ p.wishes }}
      <p style="margin:6px 0;font-size:13.5px;color:#374151;">{{ p.content }}</p>
      <form method="post" style="display:inline;">
        <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
        <input type="hidden" name="action" value="delete">
        <input type="hidden" name="post_id" value="{{ p.id }}">
        <button type="submit" style="background:#ef4444;padding:6px 12px;font-size:12px;">Xóa</button>
      </form>
    </div>
    {% endfor %}
  </div>
  <script>
    async function genPostAI() {
      const topic = document.getElementById("aiTopic").value.trim() || document.getElementById("fTitle").value.trim();
      if (!topic) return alert("Nhập chủ đề trước!");
      const res = await fetch("/api/ai-generate-post", {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRFToken": document.getElementById("csrfToken").value},
        body: JSON.stringify({topic})
      });
      const j = await res.json();
      if (j.ok && j.data) {
        if (j.data.title) document.getElementById("fTitle").value = j.data.title;
        if (j.data.category) document.getElementById("fCat").value = j.data.category;
        if (j.data.tag) document.getElementById("fTag").value = j.data.tag;
        if (j.data.content) document.getElementById("fContent").value = j.data.content;
        if (j.data.cta_prompt) document.getElementById("fCta").value = j.data.cta_prompt;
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
    cat = (request.args.get("cat") or "").strip()

    base = InteractivePost.query
    if cat and cat != "Tất cả":
        base = base.filter(InteractivePost.category == cat)

    ai_reason = ""
    rows = []

    if q and ai_client and len(q.split()) >= 2:
        candidates = base.order_by(InteractivePost.likes.desc(), InteractivePost.id.desc()).limit(60).all()
        matched_ids, ai_reason = ai_smart_filter_posts(q, candidates)
        if matched_ids:
            m = {p.id: p for p in candidates}
            rows = [m[i] for i in matched_ids if i in m]

    if not rows:
        query = base
        if q:
            like_q = f"%{q}%"
            query = query.filter(
                db.or_(
                    InteractivePost.title.ilike(like_q),
                    InteractivePost.content.ilike(like_q),
                    InteractivePost.tag.ilike(like_q),
                )
            )
        rows = query.order_by(InteractivePost.likes.desc(), InteractivePost.id.desc()).limit(40).all()

    posts_data = [serialize_post(p) for p in rows]
    return render_template_string(
        HOME_TEMPLATE,
        posts=posts_data,
        q=q,
        active_cat=cat,
        ai_reason=ai_reason,
        categories=CATEGORIES,
    )


@app.route("/item/<int:post_id>", methods=["GET", "POST"])
def item_detail(post_id):
    post = InteractivePost.query.get_or_404(post_id)
    if request.method == "POST":
        sender = (request.form.get("sender_name") or "").strip() or "Khách"
        msg = (request.form.get("message") or "").strip()
        if msg:
            db.session.add(GuestWish(post_id=post.id, sender_name=sender[:80], message=msg[:1000]))
            post.likes = (post.likes or 0) + 1
            db.session.commit()
        return redirect(url_for("item_detail", post_id=post.id))

    wishes = GuestWish.query.filter_by(post_id=post.id).order_by(GuestWish.id.desc()).limit(50).all()
    return render_template_string(DETAIL_TEMPLATE, post=post, wishes=wishes)


@app.route("/api/interact/<int:post_id>", methods=["POST"])
def api_interact(post_id):
    post = InteractivePost.query.get_or_404(post_id)
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    if action == "share":
        post.shares = (post.shares or 0) + 1
    else:
        post.likes = (post.likes or 0) + 1
    db.session.commit()
    return jsonify({"ok": True, "likes": post.likes, "shares": post.shares})


@app.route("/api/ai-search", methods=["POST"])
def api_ai_search():
    data = request.get_json(silent=True) or {}
    q = (data.get("q") or "").strip()
    if not q:
        return jsonify({"ok": False, "error": "Vui lòng nhập nội dung cần tìm."}), 400
    if not ai_client:
        return jsonify({"ok": False, "error": "Chưa cấu hình GEMINI_API_KEY."}), 503

    candidates = InteractivePost.query.order_by(InteractivePost.likes.desc(), InteractivePost.id.desc()).limit(60).all()
    matched_ids, reason = ai_smart_filter_posts(q, candidates)
    m = {p.id: p for p in candidates}
    if matched_ids:
        posts = [serialize_post(m[i]) for i in matched_ids if i in m]
        return jsonify({"ok": True, "reason": reason or f'Gợi ý theo nhu cầu: "{q}"', "posts": posts})

    like_q = f"%{q}%"
    fb = InteractivePost.query.filter(
        db.or_(InteractivePost.title.ilike(like_q), InteractivePost.content.ilike(like_q))
    ).limit(20).all()
    return jsonify({"ok": True, "reason": reason or f'Kết quả liên quan "{q}"', "posts": [serialize_post(p) for p in fb]})


@app.route("/api/ai-chat", methods=["POST"])
def api_ai_chat():
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    history = data.get("history") or []
    if not message:
        return jsonify({"ok": False, "reply": "Bạn muốn viết lời chúc hay tạo tương tác gì?"})
    if not ai_client:
        return jsonify({"ok": False, "reply": "Chưa cấu hình GEMINI_API_KEY trên hệ thống."})

    sample_posts = InteractivePost.query.order_by(InteractivePost.likes.desc(), InteractivePost.id.desc()).limit(20).all()
    catalog_txt = "\n".join([f"- [ID {p.id}] {p.title} ({p.category}): {p.content[:90]}" for p in sample_posts])
    hist_txt = "\n".join([
        f"{'Khách' if h.get('role') == 'user' else 'AI'}: {str(h.get('text') or '')[:180]}"
        for h in history[-6:]
    ])

    prompt = (
        f"Bạn là trợ lý sáng tạo nội dung chúc mừng & kéo tương tác thân thiện.\n"
        f"Các mẫu hiện có:\n{catalog_txt}\n\n"
        f"Hội thoại gần đây:\n{hist_txt if hist_txt else '(Chưa có)'}\n\n"
        f'Khách yêu cầu: "{message}"\n\n'
        f"Hãy trả lời ngắn gọn, hấp dẫn bằng tiếng Việt, gợi ý mẫu /item/<ID> nếu phù hợp hoặc viết trực tiếp nội dung để khách dùng ngay."
    )
    try:
        reply = generate_ai_text(prompt)
        return jsonify({"ok": True, "reply": reply})
    except Exception as e:
        log.warning("AI chat error: %s", e)
        return jsonify({"ok": False, "reply": "AI đang bận, bạn thử lại sau ít giây nhé!"})


@app.route("/api/ai-generate-post", methods=["POST"])
@admin_required
def api_ai_generate_post():
    if not ai_client:
        return jsonify({"ok": False, "error": "Chưa cấu hình GEMINI_API_KEY"}), 503
    data = request.get_json(silent=True) or {}
    topic = (data.get("topic") or "").strip()
    if not topic:
        return jsonify({"ok": False, "error": "Nhập chủ đề trước"}), 400

    prompt = (
        f'Tạo 1 mẫu nội dung tương tác/chúc mừng cho chủ đề: "{topic}".\n'
        f"Chỉ trả về JSON hợp lệ:\n"
        f'{{"title": "tiêu đề ngắn gọn", "category": "Sinh nhật & Kỷ niệm hoặc Kéo tương tác & Minigame hoặc Thả thính & Vui nhộn hoặc Tri ân & Gắn kết", "tag": "1 từ khóa ngắn", "content": "nội dung hấp dẫn, tự nhiên", "cta_prompt": "1 câu kêu gọi bình luận/tag bạn bè"}}'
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
            pid = request.form.get("post_id", type=int)
            obj = InteractivePost.query.get(pid)
            if obj:
                GuestWish.query.filter_by(post_id=obj.id).delete()
                db.session.delete(obj)
                db.session.commit()
            return redirect(url_for("admin"))

        title = (request.form.get("title") or "").strip()
        content = (request.form.get("content") or "").strip()
        if title and content:
            post = InteractivePost(
                title=title[:200],
                category=(request.form.get("category") or "Sinh nhật & Kỷ niệm").strip(),
                tag=(request.form.get("tag") or "Hot").strip()[:60],
                content=content,
                cta_prompt=(request.form.get("cta_prompt") or "Bình luận cảm nghĩ của bạn nhé!").strip()[:200],
            )
            db.session.add(post)
            db.session.commit()
        return redirect(url_for("admin"))

    rows = InteractivePost.query.order_by(InteractivePost.id.desc()).limit(100).all()
    posts_data = [serialize_post(p) for p in rows]
    return render_template_string(ADMIN_TEMPLATE, posts=posts_data, categories=CATEGORIES)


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
            db.session.add(User(
                username=admin_user,
                password=hashed,
                role="admin",
            ))
    if InteractivePost.query.count() == 0:
        samples = [
            InteractivePost(
                title="Chúc Mừng Sinh Nhật Ấm Áp & Rực Rỡ",
                category="Sinh nhật & Kỷ niệm",
                tag="SinhNhật",
                content="Chúc bạn tuổi mới luôn rạng rỡ, sức khỏe dồi dào, mọi dự định đều thuận lợi và lúc nào cũng có thật nhiều niềm vui bên người thương!",
                cta_prompt="Tag ngay người bạn sắp sinh nhật hoặc để lại 1 lời chúc cho họ nhé!",
                likes=12,
            ),
            InteractivePost(
                title="Minigame Nhỏ Kéo Tương Tác Cuối Tuần",
                category="Kéo tương tác & Minigame",
                tag="TươngTác",
                content="Nếu hôm nay được tặng một món quà bất ngờ, bạn muốn nhận món gì nhất: một chuyến đi chơi, một bữa ăn ngon hay một ngày nghỉ ngơi trọn vẹn?",
                cta_prompt="Bình luận lựa chọn của bạn và tag 1 người bạn cùng chơi nhé!",
                likes=18,
            ),
            InteractivePost(
                title="Lời Nhắn Vui Nhộn Cho Hội Bạn Thân",
                category="Thả thính & Vui nhộn",
                tag="VuiNhộn",
                content="Chúc bạn tuổi mới bớt deadline, tăng ví tiền, ăn hoài không mập và gặp ai cũng được khen là xinh/đẹp trai hơn hôm qua!",
                cta_prompt="Gửi ngay cho đứa bạn thân nhất của bạn để bắt đầu chuỗi tương tác!",
                likes=9,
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
