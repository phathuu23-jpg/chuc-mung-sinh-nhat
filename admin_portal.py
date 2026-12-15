import base64
from datetime import datetime, timedelta, timezone
import functools
import hashlib
import hmac
import json
import os
import re
import struct
import time
import unicodedata
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_user, logout_user

from storage import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    db,
    upload_media_to_cloudinary,
)
from models import AuditLog, Episode, LoginAttempt, Movie, User

try:
    import pyotp  # type: ignore
except ImportError:
    pyotp = None

ADMIN_PREFIX = "/" + (os.getenv("ADMIN_PORTAL_PREFIX") or "staff-gate-9x").strip("/")
MAX_FAILED_ATTEMPTS = int(os.getenv("ADMIN_MAX_FAILED_ATTEMPTS") or "5")
LOCKOUT_MINUTES = int(os.getenv("ADMIN_LOCKOUT_MINUTES") or "15")

admin_bp = Blueprint("admin_bp", __name__, url_prefix=ADMIN_PREFIX)


# --- Tiện ích chuỗi, slug & thời gian ---
def _remove_accents(text: str) -> str:
    if not text:
        return ""
    text = text.replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn").lower().strip()


def generate_unique_slug(title: str, exclude_movie_id: Optional[int] = None) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", _remove_accents(title or "")).strip("-")
    if not base:
        base = "phim-moi"

    slug = base
    counter = 2
    while True:
        q = Movie.query.filter(Movie.slug == slug)
        if exclude_movie_id is not None:
            q = q.filter(Movie.id != exclude_movie_id)
        if not q.first():
            return slug
        slug = f"{base}-{counter}"
        counter += 1


def _parse_schedule_dt(raw_dt: str) -> Optional[datetime]:
    val = (raw_dt or "").strip()
    if not val:
        return None
    try:
        # Hỗ trợ định dạng ISO hoặc YYYY-MM-DDTHH:MM từ input datetime-local
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            # Mặc định múi giờ Việt Nam (+07:00) nếu form không gửi tzinfo
            vn_tz = timezone(timedelta(hours=7))
            dt = dt.replace(tzinfo=vn_tz)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _client_ip() -> str:
    xff = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return xff or (request.remote_addr or "0.0.0.0")


def _record_audit(action: str, target_type: str = "", target_id: str = "", detail: str = "") -> None:
    actor_id = getattr(current_user, "id", None) if getattr(current_user, "is_authenticated", False) else None
    actor_role = getattr(current_user, "role", "guest") if getattr(current_user, "is_authenticated", False) else "guest"
    log = AuditLog(
        actor_id=actor_id,
        actor_role=actor_role,
        action=action,
        target_type=target_type,
        target_id=str(target_id or ""),
        detail=detail[:500],
        ip_address=_client_ip(),
    )
    db.session.add(log)


# --- TOTP 2FA helpers ---
def generate_totp_secret() -> str:
    if pyotp:
        return pyotp.random_base32()
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")


def build_otpauth_uri(username: str, secret: str, issuer: str = "CineAI Admin") -> str:
    if pyotp:
        return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=issuer)
    label = quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}"


def verify_totp_code(secret: str, code: str) -> bool:
    clean_code = re.sub(r"\s+", "", code or "")
    if not secret or not re.fullmatch(r"\d{6}", clean_code):
        return False
    if pyotp:
        return bool(pyotp.TOTP(secret).verify(clean_code, valid_window=1))

    # Dự phòng chuẩn RFC 6238 nếu môi trường chưa cài pyotp
    try:
        padded = secret + "=" * ((8 - len(secret) % 8) % 8)
        key = base64.b32decode(padded.upper(), casefold=True)
        counter = int(time.time()) // 30
        for drift in (-1, 0, 1):
            msg = struct.pack(">Q", counter + drift)
            digest = hmac.new(key, msg, hashlib.sha1).digest()
            offset = digest[-1] & 0x0F
            token = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
            if f"{token:06d}" == clean_code:
                return True
    except Exception:
        return False
    return False


# --- Giới hạn đăng nhập sai (Rate limit & Lockout) ---
def _is_login_locked(identifier: str, ip_address: str) -> Tuple[bool, int]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=LOCKOUT_MINUTES)
    recent_failed = (
        LoginAttempt.query.filter(
            LoginAttempt.success.is_(False),
            LoginAttempt.created_at >= cutoff,
        )
        .filter(
            (LoginAttempt.ip_address == ip_address)
            | (LoginAttempt.identifier == identifier.lower().strip())
        )
        .order_by(LoginAttempt.created_at.desc())
        .all()
    )
    if len(recent_failed) >= MAX_FAILED_ATTEMPTS:
        oldest_in_window = recent_failed[MAX_FAILED_ATTEMPTS - 1].created_at
        if oldest_in_window.tzinfo is None:
            oldest_in_window = oldest_in_window.replace(tzinfo=timezone.utc)
        unlock_at = oldest_in_window + timedelta(minutes=LOCKOUT_MINUTES)
        remaining_sec = max(1, int((unlock_at - datetime.now(timezone.utc)).total_seconds()))
        return True, remaining_sec
    return False, 0


def _log_login_attempt(identifier: str, ip_address: str, success: bool, reason: str = "") -> None:
    attempt = LoginAttempt(
        identifier=(identifier or "").lower().strip()[:160],
        ip_address=ip_address,
        user_agent=(request.headers.get("User-Agent") or "")[:255],
        success=success,
        reason=reason[:120],
    )
    db.session.add(attempt)
    db.session.commit()


# --- Decorators phân quyền ---
def staff_required(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if not getattr(current_user, "is_authenticated", False):
            return redirect(url_for("admin_bp.portal_login", next=request.path))
        if not getattr(current_user, "is_active", True):
            logout_user()
            flash("Tài khoản của bạn đã bị khóa.", "error")
            return redirect(url_for("admin_bp.portal_login"))
        if not getattr(current_user, "is_staff", False):
            abort(403)
        return fn(*args, **kwargs)

    return wrapper


def admin_only_required(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if not getattr(current_user, "is_authenticated", False):
            return redirect(url_for("admin_bp.portal_login", next=request.path))
        if not getattr(current_user, "is_admin", False):
            abort(403)
        return fn(*args, **kwargs)

    return wrapper


# --- Đăng nhập quản trị + Giới hạn sai + 2FA ---
@admin_bp.route("/login", methods=["GET", "POST"])
def portal_login():
    if getattr(current_user, "is_authenticated", False) and getattr(current_user, "is_staff", False):
        return redirect(url_for("admin_bp.dashboard"))

    ip_addr = _client_ip()
    if request.method == "POST":
        identifier = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        totp_code = (request.form.get("totp_code") or "").strip()

        locked, wait_sec = _is_login_locked(identifier, ip_addr)
        if locked:
            _log_login_attempt(identifier, ip_addr, False, "locked_too_many_attempts")
            mins = (wait_sec + 59) // 60
            flash(f"Đã vượt quá {MAX_FAILED_ATTEMPTS} lần đăng nhập sai. Vui lòng thử lại sau ~{mins} phút.", "error")
            return render_template("admin_login.html", locked=True, wait_sec=wait_sec), 429

        user = User.query.filter(
            (User.username.ilike(identifier)) | (User.email.ilike(identifier))
        ).first()

        if not user or not user.check_password(password):
            _log_login_attempt(identifier, ip_addr, False, "invalid_credentials")
            flash("Sai tên đăng nhập/email hoặc mật khẩu.", "error")
            return render_template("admin_login.html", locked=False), 401

        if not user.is_active:
            _log_login_attempt(identifier, ip_addr, False, "account_disabled")
            flash("Tài khoản đã bị khóa.", "error")
            return render_template("admin_login.html", locked=False), 403

        if user.role not in ("admin", "editor"):
            _log_login_attempt(identifier, ip_addr, False, "insufficient_role")
            flash("Tài khoản này không có quyền truy cập khu vực quản trị.", "error")
            return render_template("admin_login.html", locked=False), 403

        # Kiểm tra 2FA nếu đã bật cho tài khoản
        if user.is_2fa_enabled:
            if not totp_code:
                session["pending_2fa_user_id"] = user.id
                flash("Vui lòng nhập mã xác thực 2FA (6 số) từ ứng dụng Authenticator.", "info")
                return render_template("admin_login.html", require_2fa=True, identifier=identifier)

            if not verify_totp_code(user.totp_secret or "", totp_code):
                _log_login_attempt(identifier, ip_addr, False, "invalid_2fa")
                flash("Mã xác thực 2FA không đúng hoặc đã hết hạn.", "error")
                return render_template("admin_login.html", require_2fa=True, identifier=identifier), 401

        session.pop("pending_2fa_user_id", None)
        login_user(user)
        _log_login_attempt(identifier, ip_addr, True, "ok")
        _record_audit("portal_login_success", "user", user.id, f"Đăng nhập quản trị ({user.role})")
        db.session.commit()

        next_url = request.args.get("next") or ""
        if not next_url.startswith(ADMIN_PREFIX):
            next_url = url_for("admin_bp.dashboard")
        return redirect(next_url)

    return render_template("admin_login.html", require_2fa=False, locked=False)


@admin_bp.post("/logout")
@staff_required
def portal_logout():
    _record_audit("portal_logout", "user", current_user.id, "Đăng xuất quản trị")
    db.session.commit()
    logout_user()
    return redirect(url_for("admin_bp.portal_login"))


# --- Thiết lập / Bật / Tắt 2FA ---
@admin_bp.route("/security/2fa", methods=["GET", "POST"])
@staff_required
def security_2fa():
    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if action == "setup":
            secret = generate_totp_secret()
            session["setup_2fa_secret"] = secret
            uri = build_otpauth_uri(current_user.username, secret)
            return render_template("admin_2fa.html", secret=secret, otpauth_uri=uri)

        if action == "enable":
            secret = session.get("setup_2fa_secret") or current_user.totp_secret or ""
            code = request.form.get("totp_code") or ""
            if not verify_totp_code(secret, code):
                flash("Mã 2FA xác nhận chưa chính xác.", "error")
                uri = build_otpauth_uri(current_user.username, secret)
                return render_template("admin_2fa.html", secret=secret, otpauth_uri=uri)

            current_user.totp_secret = secret
            current_user.is_2fa_enabled = True
            session.pop("setup_2fa_secret", None)
            _record_audit("enable_2fa", "user", current_user.id, "Đã bật xác thực 2FA")
            db.session.commit()
            flash("Đã bật 2FA thành công.", "success")
            return redirect(url_for("admin_bp.security_2fa"))

        if action == "disable":
            password = request.form.get("password") or ""
            if not current_user.check_password(password):
                flash("Mật khẩu không đúng, không thể tắt 2FA.", "error")
                return redirect(url_for("admin_bp.security_2fa"))
            current_user.is_2fa_enabled = False
            current_user.totp_secret = None
            _record_audit("disable_2fa", "user", current_user.id, "Đã tắt xác thực 2FA")
            db.session.commit()
            flash("Đã tắt 2FA.", "success")
            return redirect(url_for("admin_bp.security_2fa"))

    uri = build_otpauth_uri(current_user.username, current_user.totp_secret) if current_user.totp_secret else ""
    return render_template("admin_2fa.html", secret=current_user.totp_secret, otpauth_uri=uri)


# --- Dashboard & Log ---
@admin_bp.get("/")
@staff_required
def dashboard():
    now_utc = datetime.now(timezone.utc)
    total_movies = Movie.query.count()
    published_count = Movie.query.filter(
        Movie.publish_status == "published",
        (Movie.published_at.is_(None)) | (Movie.published_at <= now_utc),
    ).count()
    draft_or_scheduled_count = total_movies - published_count
    hot_movies = Movie.query.order_by(Movie.views_count.desc()).limit(10).all()
    recent_logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(25).all()
    recent_logins = LoginAttempt.query.order_by(LoginAttempt.created_at.desc()).limit(25).all()

    return render_template(
        "admin.html",
        total_movies=total_movies,
        published_count=published_count,
        draft_or_scheduled_count=draft_or_scheduled_count,
        hot_movies=hot_movies,
        recent_logs=recent_logs,
        recent_logins=recent_logins,
    )


# --- Quản lý Phim (Thêm / Sửa / Nháp / Hẹn giờ / Tự tạo slug / Upload hoặc Link) ---
@admin_bp.route("/movies", methods=["GET", "POST"])
@staff_required
def manage_movies():
    if request.method == "POST":
        title_vi = (request.form.get("title_vi") or "").strip()
        if not title_vi:
            flash("Vui lòng nhập tên phim tiếng Việt.", "error")
            return redirect(url_for("admin_bp.manage_movies"))

        title_en = (request.form.get("title_en") or "").strip()
        custom_slug = (request.form.get("slug") or "").strip()
        slug = generate_unique_slug(custom_slug or title_vi)

        publish_status = (request.form.get("publish_status") or "published").strip()
        if publish_status not in ("draft", "scheduled", "published"):
            publish_status = "draft"

        scheduled_dt = _parse_schedule_dt(request.form.get("published_at") or "")
        if publish_status == "scheduled" and not scheduled_dt:
            flash("Trạng thái Hẹn giờ yêu cầu thời điểm xuất bản hợp lệ.", "error")
            return redirect(url_for("admin_bp.manage_movies"))

        published_at = scheduled_dt if publish_status == "scheduled" else datetime.now(timezone.utc)

        poster_url = (request.form.get("poster_url") or "").strip()
        poster_public_id = ""
        poster_file = request.files.get("poster_file")
        if poster_file and poster_file.filename:
            uploaded = upload_media_to_cloudinary(
                poster_file,
                resource_type="image",
                folder="cineai/posters",
                allowed_extensions=IMAGE_EXTENSIONS,
                max_size_bytes=10 * 1024 * 1024,
                public_id_prefix=slug,
            )
            poster_url = uploaded["url"]
            poster_public_id = uploaded["public_id"]

        movie = Movie(
            title_vi=title_vi,
            title_en=title_en,
            slug=slug,
            description=(request.form.get("description") or "").strip(),
            poster_url=poster_url,
            poster_public_id=poster_public_id,
            category=(request.form.get("category") or "tong-hop-review").strip(),
            release_year=int(request.form.get("release_year") or datetime.now(timezone.utc).year),
            country=(request.form.get("country") or "Việt Nam").strip(),
            status=(request.form.get("status") or "ongoing").strip(),
            publish_status=publish_status,
            published_at=published_at,
        )
        movie.rebuild_search_text()
        db.session.add(movie)
        db.session.flush()

        # Tùy chọn thêm ngay tập đầu tiên (bằng link nhập hoặc upload video)
        ep_num_raw = (request.form.get("initial_episode_number") or "").strip()
        video_url = (request.form.get("initial_video_url") or "").strip()
        video_public_id = ""
        video_file = request.files.get("initial_video_file")

        if video_file and video_file.filename:
            uploaded_vid = upload_media_to_cloudinary(
                video_file,
                resource_type="video",
                folder="cineai/videos",
                allowed_extensions=VIDEO_EXTENSIONS,
                max_size_bytes=180 * 1024 * 1024,
                public_id_prefix=f"{slug}_ep_{ep_num_raw or '1'}",
            )
            video_url = uploaded_vid["url"]
            video_public_id = uploaded_vid["public_id"]

        if video_url:
            ep_number = float(ep_num_raw) if ep_num_raw else 1.0
            ep = Episode(
                movie_id=movie.id,
                episode_number=ep_number,
                title=(request.form.get("initial_episode_title") or "").strip(),
                video_url=video_url,
                video_public_id=video_public_id,
                thumbnail_url=poster_url,
            )
            db.session.add(ep)

        _record_audit("create_movie", "movie", movie.id, f"Tạo phim '{movie.title_vi}' ({publish_status})")
        db.session.commit()
        flash(f"Đã lưu phim '{movie.title_vi}' (slug: {movie.slug}, trạng thái: {publish_status}).", "success")
        return redirect(url_for("admin_bp.manage_movies"))

    movies = Movie.query.order_by(Movie.id.desc()).all()
    return render_template("admin_movies.html", movies=movies)


@admin_bp.post("/movies/<int:movie_id>/edit")
@staff_required
def edit_movie(movie_id: int):
    movie = Movie.query.get_or_404(movie_id)

    if "title_vi" in request.form and (request.form.get("title_vi") or "").strip():
        movie.title_vi = request.form.get("title_vi").strip()
    if "title_en" in request.form:
        movie.title_en = (request.form.get("title_en") or "").strip()
    if "description" in request.form:
        movie.description = (request.form.get("description") or "").strip()
    if "category" in request.form and (request.form.get("category") or "").strip():
        movie.category = request.form.get("category").strip()
    if "country" in request.form and (request.form.get("country") or "").strip():
        movie.country = request.form.get("country").strip()
    if "status" in request.form and request.form.get("status") in ("ongoing", "completed"):
        movie.status = request.form.get("status")
    if "release_year" in request.form and (request.form.get("release_year") or "").isdigit():
        movie.release_year = int(request.form.get("release_year"))

    if (request.form.get("regenerate_slug") or "").lower() in ("1", "true", "on"):
        movie.slug = generate_unique_slug(request.form.get("slug") or movie.title_vi, exclude_movie_id=movie.id)
    elif (request.form.get("slug") or "").strip():
        movie.slug = generate_unique_slug(request.form.get("slug").strip(), exclude_movie_id=movie.id)

    new_pub_status = (request.form.get("publish_status") or movie.publish_status).strip()
    if new_pub_status in ("draft", "scheduled", "published"):
        movie.publish_status = new_pub_status
        sched = _parse_schedule_dt(request.form.get("published_at") or "")
        if new_pub_status == "scheduled" and sched:
            movie.published_at = sched
        elif new_pub_status == "published" and (not movie.published_at or movie.published_at > datetime.now(timezone.utc)):
            movie.published_at = datetime.now(timezone.utc)

    poster_url_input = (request.form.get("poster_url") or "").strip()
    if poster_url_input:
        movie.poster_url = poster_url_input

    poster_file = request.files.get("poster_file")
    if poster_file and poster_file.filename:
        uploaded = upload_media_to_cloudinary(
            poster_file,
            resource_type="image",
            folder="cineai/posters",
            allowed_extensions=IMAGE_EXTENSIONS,
            max_size_bytes=10 * 1024 * 1024,
            public_id_prefix=movie.slug,
        )
        movie.poster_url = uploaded["url"]
        movie.poster_public_id = uploaded["public_id"]

    movie.rebuild_search_text()
    _record_audit("update_movie", "movie", movie.id, f"Cập nhật phim '{movie.title_vi}' ({movie.publish_status})")
    db.session.commit()
    flash(f"Đã cập nhật phim '{movie.title_vi}'.", "success")
    return redirect(url_for("admin_bp.manage_movies"))


@admin_bp.post("/movies/bulk")
@staff_required
def bulk_movies():
    """Xóa hàng loạt hoặc đổi trạng thái xuất bản hàng loạt (draft / scheduled / published)."""
    raw_ids = request.form.getlist("movie_ids")
    if not raw_ids and request.form.get("movie_ids_json"):
        try:
            raw_ids = json.loads(request.form.get("movie_ids_json"))
        except Exception:
            raw_ids = []

    movie_ids = []
    for x in raw_ids:
        try:
            movie_ids.append(int(x))
        except (TypeError, ValueError):
            pass

    if not movie_ids:
        flash("Chưa chọn phim nào để thao tác hàng loạt.", "error")
        return redirect(url_for("admin_bp.manage_movies"))

    bulk_action = (request.form.get("bulk_action") or "").strip()
    targets = Movie.query.filter(Movie.id.in_(movie_ids)).all()

    if bulk_action == "delete":
        for m in targets:
            db.session.delete(m)
        _record_audit("bulk_delete_movies", "movie", ",".join(map(str, movie_ids)), f"Xóa {len(targets)} phim")
        db.session.commit()
        flash(f"Đã xóa {len(targets)} phim.", "success")
    elif bulk_action in ("draft", "published"):
        now_utc = datetime.now(timezone.utc)
        for m in targets:
            m.publish_status = bulk_action
            if bulk_action == "published":
                m.published_at = now_utc
        _record_audit("bulk_status_movies", "movie", ",".join(map(str, movie_ids)), f"Chuyển {len(targets)} phim sang {bulk_action}")
        db.session.commit()
        flash(f"Đã cập nhật {len(targets)} phim sang trạng thái '{bulk_action}'.", "success")
    else:
        flash("Hành động hàng loạt không hợp lệ.", "error")

    return redirect(url_for("admin_bp.manage_movies"))


# --- Thêm tập mới vào phim ---
@admin_bp.post("/movies/<int:movie_id>/episodes")
@staff_required
def add_episode(movie_id: int):
    movie = Movie.query.get_or_404(movie_id)
    ep_num = float(request.form.get("episode_number") or 1)
    title = (request.form.get("title") or "").strip()
    video_url = (request.form.get("video_url") or "").strip()
    subtitle_url = (request.form.get("subtitle_url") or "").strip()
    video_public_id = ""

    video_file = request.files.get("video_file")
    if video_file and video_file.filename:
        uploaded = upload_media_to_cloudinary(
            video_file,
            resource_type="video",
            folder="cineai/videos",
            allowed_extensions=VIDEO_EXTENSIONS,
            max_size_bytes=180 * 1024 * 1024,
            public_id_prefix=f"{movie.slug}_ep_{ep_num}",
        )
        video_url = uploaded["url"]
        video_public_id = uploaded["public_id"]

    if not video_url:
        flash("Cần nhập link video hoặc tải file video lên.", "error")
        return redirect(url_for("admin_bp.manage_movies"))

    ep = Episode(
        movie_id=movie.id,
        episode_number=ep_num,
        title=title,
        video_url=video_url,
        video_public_id=video_public_id,
        thumbnail_url=movie.poster_url,
        subtitle_url=subtitle_url,
    )
    db.session.add(ep)
    _record_audit("add_episode", "movie", movie.id, f"Thêm tập {ep_num} cho '{movie.title_vi}'")
    db.session.commit()
    flash(f"Đã thêm tập {ep_num} cho phim '{movie.title_vi}'.", "success")
    return redirect(url_for("admin_bp.manage_movies"))


# --- Quản lý User & Phân quyền (chỉ admin cấp cao nhất) ---
@admin_bp.route("/users", methods=["GET", "POST"])
@admin_only_required
def manage_users():
    if request.method == "POST":
        try:
            target_user_id = int(request.form.get("user_id") or 0)
        except (TypeError, ValueError):
            target_user_id = 0

        user = User.query.get_or_404(target_user_id)
        action = (request.form.get("action") or "").strip()

        if action == "set_role":
            new_role = (request.form.get("role") or "user").strip()
            if new_role in ("user", "editor", "admin"):
                user.role = new_role
                _record_audit("set_user_role", "user", user.id, f"Đổi quyền {user.username} -> {new_role}")
                db.session.commit()
                flash(f"Đã cập nhật quyền của {user.username} thành {new_role}.", "success")

        elif action == "toggle_active":
            if user.id == current_user.id:
                flash("Không thể tự khóa tài khoản đang đăng nhập.", "error")
            else:
                user.is_active = not bool(user.is_active)
                state_label = "mở khóa" if user.is_active else "khóa"
                _record_audit("toggle_user_active", "user", user.id, f"Đã {state_label} {user.username}")
                db.session.commit()
                flash(f"Đã {state_label} tài khoản {user.username}.", "success")

        return redirect(url_for("admin_bp.manage_users"))

    users = User.query.order_by(User.id.desc()).all()
    return render_template("admin_users.html", users=users)
