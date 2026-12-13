from datetime import datetime
import os
import re
from urllib.parse import urlparse

from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import inspect, text
from werkzeug.security import check_password_hash, generate_password_hash

from ai_video import (
    RECOMMENDED_HF_REPOS,
    generate_video_with_ai,
    list_videos_with_descriptions,
)
from storage import db, init_storage, is_cloudinary_ready, upload_file_to_cloudinary

app = Flask(__name__)

app.config["SECRET_KEY"] = (os.getenv("SECRET_KEY") or "cineai-secret-key-2026").strip()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.getenv("FLASK_ENV", "").strip().lower() == "production"
    or bool((os.getenv("RENDER") or "").strip())
)

database_url = (os.getenv("DATABASE_URL") or "sqlite:///cineai.db").strip()
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

init_storage(app)


@app.route("/ads.txt")
def ads_txt():
    content = "google.com, pub-6351562966547292, DIRECT, f08c47fec0942fa0\n"
    return content, 200, {"Content-Type": "text/plain; charset=utf-8"}


class Movie(db.Model):
    __tablename__ = "movies"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    slug = db.Column(db.String(220), unique=True, nullable=True)
    genre = db.Column(db.String(100), nullable=True, default="Tổng hợp")
    description = db.Column(db.Text, nullable=True, default="")
    video_url = db.Column(db.String(1000), nullable=False)
    poster_url = db.Column(db.String(1000), nullable=True, default="")
    banner_url = db.Column(db.String(1000), nullable=True, default="")
    current_ep = db.Column(db.Integer, nullable=False, default=1)
    total_ep = db.Column(db.Integer, nullable=False, default=0)
    is_completed = db.Column(db.Boolean, nullable=False, default=False)
    audio_tags = db.Column(db.String(120), nullable=False, default="Vietsub")
    release_year = db.Column(db.Integer, nullable=False, default=2026)
    rating = db.Column(db.Integer, nullable=False, default=5)
    is_recommended = db.Column(db.Boolean, nullable=False, default=False)
    rank_order = db.Column(db.Integer, nullable=False, default=999)
    views = db.Column(db.Integer, nullable=False, default=0)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    episodes = db.relationship(
        "Episode",
        backref="movie",
        cascade="all, delete-orphan",
        order_by="Episode.ep_number.asc()",
    )

    @property
    def badge_text(self) -> str:
        ep_num = self.current_ep or 1
        if self.is_completed:
            total = self.total_ep or ep_num
            ep_part = f"Hoàn Tất ({total}/{total})"
        else:
            ep_part = f"Tập {ep_num}"
        audio = (self.audio_tags or "").strip()
        return f"{ep_part} {audio}".strip()


class Episode(db.Model):
    __tablename__ = "episodes"

    id = db.Column(db.Integer, primary_key=True)
    movie_id = db.Column(db.Integer, db.ForeignKey("movies.id"), nullable=False)
    ep_number = db.Column(db.Integer, nullable=False)
    title = db.Column(db.String(150), nullable=True, default="")
    stream_url = db.Column(db.String(1000), nullable=False)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    display_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)


def _slugify(text_value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text_value or "").strip().lower()).strip("-")
    return slug or f"phim-{int(datetime.utcnow().timestamp())}"


def _ensure_movie_slugs_and_columns() -> None:
    db.create_all()
    try:
        inspector = inspect(db.engine)
        if not inspector.has_table("movies"):
            return

        existing_cols = {col["name"] for col in inspector.get_columns("movies")}
        dialect = db.engine.dialect.name
        bool_default = "FALSE" if dialect == "postgresql" else "0"

        alter_statements = {
            "slug": "ALTER TABLE movies ADD COLUMN slug VARCHAR(220)",
            "banner_url": "ALTER TABLE movies ADD COLUMN banner_url VARCHAR(1000) DEFAULT ''",
            "current_ep": "ALTER TABLE movies ADD COLUMN current_ep INTEGER NOT NULL DEFAULT 1",
            "total_ep": "ALTER TABLE movies ADD COLUMN total_ep INTEGER NOT NULL DEFAULT 0",
            "is_completed": f"ALTER TABLE movies ADD COLUMN is_completed BOOLEAN NOT NULL DEFAULT {bool_default}",
            "audio_tags": "ALTER TABLE movies ADD COLUMN audio_tags VARCHAR(120) NOT NULL DEFAULT 'Vietsub'",
            "release_year": "ALTER TABLE movies ADD COLUMN release_year INTEGER NOT NULL DEFAULT 2026",
            "rating": "ALTER TABLE movies ADD COLUMN rating INTEGER NOT NULL DEFAULT 5",
            "is_recommended": f"ALTER TABLE movies ADD COLUMN is_recommended BOOLEAN NOT NULL DEFAULT {bool_default}",
            "rank_order": "ALTER TABLE movies ADD COLUMN rank_order INTEGER NOT NULL DEFAULT 999",
            "updated_at": "ALTER TABLE movies ADD COLUMN updated_at TIMESTAMP",
        }

        with db.engine.begin() as conn:
            for col_name, ddl in alter_statements.items():
                if col_name not in existing_cols:
                    conn.execute(text(ddl))

        changed = False
        for m in Movie.query.all():
            if not m.slug:
                base = _slugify(m.title)
                candidate = base
                idx = 2
                while Movie.query.filter(Movie.slug == candidate, Movie.id != m.id).first():
                    candidate = f"{base}-{idx}"
                    idx += 1
                m.slug = candidate
                changed = True
            if not m.updated_at:
                m.updated_at = datetime.utcnow()
                changed = True
        if changed:
            db.session.commit()
    except Exception:
        db.session.rollback()
        raise


with app.app_context():
    _ensure_movie_slugs_and_columns()


def _get_admin_credentials():
    admin_user = (os.getenv("ADMIN_USERNAME") or "adminphat").strip()
    admin_pass = (os.getenv("ADMIN_PASSWORD") or "Phatloc03@").strip()
    admin_hash = (os.getenv("ADMIN_PASSWORD_HASH") or "").strip()
    return admin_user, admin_pass, admin_hash


def _is_admin() -> bool:
    return bool(session.get("is_admin"))


def _current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    return User.query.get(uid)


@app.context_processor
def inject_auth_context():
    u = _current_user()
    return {
        "is_admin": _is_admin(),
        "current_user": u,
        "user_name": u.display_name if u else session.get("user_name"),
    }


def _is_valid_media_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _extract_youtube_id(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    if "youtu.be" in host:
        return parsed.path.lstrip("/").split("/")[0]
    if "youtube.com" in host:
        if parsed.path == "/watch":
            params = dict(
                pair.split("=", 1) for pair in parsed.query.split("&") if "=" in pair
            )
            return params.get("v", "")
        if parsed.path.startswith("/embed/") or parsed.path.startswith("/shorts/"):
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2:
                return parts[1]
    return ""


app.jinja_env.globals["extract_youtube_id"] = _extract_youtube_id


def _normalize_username(raw_value: str) -> str:
    return re.sub(r"\s+", "", (raw_value or "").strip().lower())


def _set_customer_session(user: User) -> None:
    session.clear()
    session.permanent = True
    session["user_id"] = user.id
    session["user_name"] = (user.display_name or user.username or "").strip()
    session["user_role"] = "customer"


def _build_audio_tags(form) -> str:
    selected = [t.strip() for t in form.getlist("audio_tags") if t.strip()]
    custom = (form.get("audio_custom") or "").strip()
    if custom and custom not in selected:
        selected.append(custom)
    if selected:
        return " + ".join(selected)
    existing = (form.get("audio_tags_text") or "").strip()
    return existing or "Vietsub"


def _sync_episodes_from_form(movie: Movie, form) -> None:
    if movie.video_url and not movie.episodes:
        db.session.add(
            Episode(
                movie_id=movie.id,
                ep_number=max(1, movie.current_ep or 1),
                title=f"Tập {max(1, movie.current_ep or 1)}",
                stream_url=movie.video_url,
            )
        )

    new_ep_num = form.get("new_ep_number", type=int)
    new_ep_url = (form.get("new_ep_url") or "").strip()
    new_ep_title = (form.get("new_ep_title") or "").strip()
    if new_ep_num and _is_valid_media_url(new_ep_url):
        ep_item = Episode.query.filter_by(movie_id=movie.id, ep_number=new_ep_num).first()
        if ep_item:
            ep_item.stream_url = new_ep_url
            ep_item.title = new_ep_title or f"Tập {new_ep_num}"
        else:
            db.session.add(
                Episode(
                    movie_id=movie.id,
                    ep_number=new_ep_num,
                    title=new_ep_title or f"Tập {new_ep_num}",
                    stream_url=new_ep_url,
                )
            )
        movie.current_ep = max(movie.current_ep or 1, new_ep_num)
        movie.video_url = new_ep_url

    bulk_lines = (form.get("bulk_episodes") or "").strip().splitlines()
    for line in bulk_lines:
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 2 and parts[0].isdigit() and _is_valid_media_url(parts[-1]):
            ep_n = int(parts[0])
            ep_t = parts[1] if len(parts) >= 3 and parts[1] else f"Tập {ep_n}"
            ep_u = parts[-1]
            ep_obj = Episode.query.filter_by(movie_id=movie.id, ep_number=ep_n).first()
            if ep_obj:
                ep_obj.title = ep_t
                ep_obj.stream_url = ep_u
            else:
                db.session.add(
                    Episode(
                        movie_id=movie.id,
                        ep_number=ep_n,
                        title=ep_t,
                        stream_url=ep_u,
                    )
                )
            if ep_n >= (movie.current_ep or 1):
                movie.current_ep = ep_n
                movie.video_url = ep_u


def _build_home_context():
    selected_genre = (request.args.get("genre") or "").strip()
    section = (request.args.get("section") or "all").strip().lower()
    search_q = (request.args.get("q") or "").strip()

    all_movies = Movie.query.order_by(Movie.updated_at.desc(), Movie.id.desc()).all()

    genre_set = []
    seen_genres = set()
    for m in all_movies:
        g = (m.genre or "").strip()
        if g and g.lower() not in seen_genres:
            seen_genres.add(g.lower())
            genre_set.append(g)

    recommended_movies = [m for m in all_movies if m.is_recommended][:12]
    if not recommended_movies:
        recommended_movies = sorted(
            all_movies, key=lambda m: (m.views or 0, m.id), reverse=True
        )[:8]

    ranked_movies = sorted(
        all_movies,
        key=lambda m: (
            m.rank_order if (m.rank_order or 999) < 999 else 999999,
            -(m.rating or 5),
            -(m.views or 0),
            -m.id,
        ),
    )[:8]

    filtered = list(all_movies)
    if selected_genre and selected_genre.lower() != "all":
        filtered = [
            m for m in filtered if (m.genre or "").strip().lower() == selected_genre.lower()
        ]

    if search_q:
        ql = search_q.lower()
        filtered = [
            m
            for m in filtered
            if ql in (m.title or "").lower()
            or ql in (m.genre or "").lower()
            or ql in (m.description or "").lower()
            or ql in (m.audio_tags or "").lower()
        ]

    if section == "hot":
        filtered = sorted(filtered, key=lambda m: (m.views or 0, m.id), reverse=True)
    elif section == "new":
        filtered = sorted(
            filtered, key=lambda m: (m.updated_at or datetime.min, m.id), reverse=True
        )

    return {
        "movies": filtered,
        "latest_movies": filtered[:16],
        "recommended_movies": recommended_movies,
        "hot_movies": recommended_movies,
        "ranked_movies": ranked_movies,
        "genres": genre_set,
        "selected_genre": selected_genre,
        "section": section,
        "search_q": search_q,
    }


@app.route("/")
def index():
    ctx = _build_home_context()
    return render_template("index.html", **ctx)


@app.route("/ai-studio")
def ai_studio():
    if not _is_admin():
        return redirect(url_for("login"))
    ctx = _build_home_context()
    return render_template("ai_studio.html", **ctx)


@app.route("/watch/<slug>")
def watch_slug(slug: str):
    movie = Movie.query.filter_by(slug=slug).first()
    if not movie and slug.isdigit():
        movie = Movie.query.get_or_404(int(slug))
    if not movie:
        return redirect(url_for("index"))

    movie.views = (movie.views or 0) + 1
    db.session.commit()

    requested_ep = request.args.get("ep", type=int)
    active_episode = None
    if movie.episodes:
        if requested_ep:
            active_episode = next(
                (e for e in movie.episodes if e.ep_number == requested_ep), None
            )
        if not active_episode:
            active_episode = movie.episodes[-1]

    related_movies = (
        Movie.query.filter(Movie.id != movie.id)
        .order_by(Movie.is_recommended.desc(), Movie.updated_at.desc(), Movie.id.desc())
        .limit(8)
        .all()
    )
    return render_template(
        "watch.html",
        movie=movie,
        active_episode=active_episode,
        related_movies=related_movies,
    )


@app.route("/watch/<int:movie_id>")
def watch(movie_id: int):
    movie = Movie.query.get_or_404(movie_id)
    if movie.slug:
        ep = request.args.get("ep")
        target = url_for("watch_slug", slug=movie.slug)
        if ep:
            target = f"{target}?ep={ep}"
        return redirect(target)

    movie.views = (movie.views or 0) + 1
    db.session.commit()
    related_movies = (
        Movie.query.filter(Movie.id != movie.id)
        .order_by(Movie.views.desc(), Movie.id.desc())
        .limit(8)
        .all()
    )
    return render_template(
        "watch.html",
        movie=movie,
        active_episode=movie.episodes[-1] if movie.episodes else None,
        related_movies=related_movies,
    )


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = _normalize_username(request.form.get("username"))
        display_name = (
            " ".join((request.form.get("display_name") or "").strip().split()) or username
        )
        password = request.form.get("password") or ""

        error = None
        if not username or len(username) < 3:
            error = "Tên đăng nhập phải có ít nhất 3 ký tự."
        elif not re.fullmatch(r"[a-z0-9_.-]+", username):
            error = "Tên đăng nhập chỉ dùng chữ cái không dấu, số và ký tự _ . -"
        elif len(password) < 6:
            error = "Mật khẩu phải có ít nhất 6 ký tự."
        elif User.query.filter_by(username=username).first() is not None:
            error = "Tên đăng nhập này đã tồn tại."

        if error:
            return render_template(
                "user_auth.html",
                mode="register",
                error=error,
                username=username,
                display_name=display_name,
            )

        try:
            new_user = User(
                username=username,
                display_name=display_name,
                password_hash=generate_password_hash(password),
            )
            db.session.add(new_user)
            db.session.commit()
            _set_customer_session(new_user)
            return redirect(url_for("index"))
        except Exception as exc:
            db.session.rollback()
            return render_template(
                "user_auth.html",
                mode="register",
                error=f"Không thể tạo tài khoản lúc này: {exc}",
                username=username,
                display_name=display_name,
            )

    return render_template(
        "user_auth.html", mode="register", error=None, username="", display_name=""
    )


@app.route("/user-login", methods=["GET", "POST"])
def user_login():
    if request.method == "POST":
        username = _normalize_username(request.form.get("username"))
        password = request.form.get("password") or ""

        if not username or not password:
            return render_template(
                "user_auth.html",
                mode="login",
                error="Vui lòng nhập đầy đủ tên đăng nhập và mật khẩu.",
                username=username,
            )

        user = User.query.filter_by(username=username).first()
        is_valid = False
        if user and getattr(user, "password_hash", None):
            try:
                is_valid = check_password_hash(user.password_hash, password)
            except Exception:
                is_valid = False

        if is_valid:
            _set_customer_session(user)
            return redirect(url_for("index"))

        return render_template(
            "user_auth.html",
            mode="login",
            error="Tên đăng nhập hoặc mật khẩu khách hàng không đúng.",
            username=username,
        )

    return render_template("user_auth.html", mode="login", error=None, username="")


@app.route("/user-logout")
def user_logout():
    session.pop("user_id", None)
    session.pop("user_name", None)
    session.pop("user_role", None)
    return redirect(url_for("index"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if _is_admin():
        return redirect(url_for("admin"))
    error = None
    submitted_user = ""
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        submitted_user = username
        admin_user, admin_pass, admin_hash = _get_admin_credentials()
        if admin_hash:
            try:
                password_ok = check_password_hash(admin_hash, password)
            except Exception:
                password_ok = False
        else:
            password_ok = password == admin_pass

        if username == admin_user and password_ok:
            session.clear()
            session.permanent = True
            session["is_admin"] = True
            session["admin_user"] = username
            return redirect(url_for("admin"))
        error = "Tên đăng nhập hoặc mật khẩu quản trị không đúng."
    return render_template("login.html", error=error, username=submitted_user)


@app.route("/logout")
def logout():
    session.pop("is_admin", None)
    session.pop("admin_user", None)
    return redirect(url_for("index"))


def _render_admin_page(
    error=None,
    success=None,
    hf_items=None,
    hf_repo="",
    refined_ai_prompt="",
    editing_movie=None,
):
    movies = Movie.query.order_by(Movie.updated_at.desc(), Movie.id.desc()).all()
    return render_template(
        "admin_movies.html",
        movies=movies,
        editing_movie=editing_movie,
        error=error,
        success=success,
        hf_items=hf_items or [],
        hf_repo=hf_repo,
        recommended_repos=RECOMMENDED_HF_REPOS,
        refined_ai_prompt=refined_ai_prompt,
        is_cloud_ready=is_cloudinary_ready(),
    )


@app.route("/admin", methods=["GET", "POST"])
@app.route("/admin/movies", methods=["GET", "POST"])
def admin():
    if not _is_admin():
        return redirect(url_for("login"))

    error = None
    success = None
    hf_items = []
    hf_repo = (request.form.get("hf_repo") or request.args.get("hf_repo") or "").strip()
    refined_ai_prompt = ""
    edit_id = request.args.get("edit", type=int)
    editing_movie = Movie.query.get(edit_id) if edit_id else None

    if request.method == "POST":
        action = (request.form.get("action") or "save_movie").strip()
        movie_id = request.form.get("movie_id", type=int)

        if action == "quick_inc":
            movie = Movie.query.get_or_404(movie_id)
            movie.current_ep = (movie.current_ep or 0) + 1
            if movie.total_ep and movie.current_ep >= movie.total_ep:
                movie.current_ep = movie.total_ep
                movie.is_completed = True
            movie.updated_at = datetime.utcnow()
            db.session.commit()
            flash(f"Đã cập nhật {movie.title} -> {movie.badge_text}", "success")
            return redirect(url_for("admin"))

        if action == "quick_set_ep":
            movie = Movie.query.get_or_404(movie_id)
            ep_val = max(1, request.form.get("current_ep", type=int) or 1)
            movie.current_ep = ep_val
            if request.form.get("mark_completed") == "1":
                movie.is_completed = True
                movie.total_ep = max(movie.total_ep or 0, ep_val)
            movie.updated_at = datetime.utcnow()
            db.session.commit()
            flash(f"Đã lưu tiến độ {movie.title}: {movie.badge_text}", "success")
            return redirect(url_for("admin"))

        if action == "delete_movie":
            movie = Movie.query.get_or_404(movie_id)
            title = movie.title
            db.session.delete(movie)
            db.session.commit()
            flash(f"Đã xóa phim '{title}'.", "info")
            return redirect(url_for("admin"))

        if action in ("save_movie", "create_movie"):
            title = (request.form.get("title") or "").strip()
            genre = (request.form.get("genre") or "Tổng hợp").strip() or "Tổng hợp"
            description = (request.form.get("description") or "").strip()
            video_url = (request.form.get("video_url") or "").strip()
            poster_url = (request.form.get("poster_url") or "").strip()
            banner_url = (request.form.get("banner_url") or "").strip()
            video_file = request.files.get("video_file")
            poster_file = request.files.get("poster_file")

            try:
                if video_file and video_file.filename:
                    video_url = upload_file_to_cloudinary(
                        video_file, resource_type="video"
                    )
                if poster_file and poster_file.filename:
                    poster_url = upload_file_to_cloudinary(
                        poster_file, resource_type="image"
                    )
                if not title:
                    raise ValueError("Vui lòng nhập tên phim.")

                movie = Movie.query.get(movie_id) if movie_id else Movie()
                new_ep_url = (request.form.get("new_ep_url") or "").strip()
                has_bulk = bool((request.form.get("bulk_episodes") or "").strip())

                chosen_video = (
                    video_url
                    or (new_ep_url if _is_valid_media_url(new_ep_url) else "")
                    or (movie.video_url if movie.id else "")
                )
                if not chosen_video and not has_bulk:
                    raise ValueError(
                        "Vui lòng nhập link video hợp lệ (http/https), tải file video hoặc thêm tập."
                    )
                if chosen_video and not _is_valid_media_url(chosen_video):
                    raise ValueError("Link video không hợp lệ (cần bắt đầu bằng http/https).")
                if poster_url and not _is_valid_media_url(poster_url):
                    raise ValueError("Link ảnh poster không hợp lệ.")
                if banner_url and not _is_valid_media_url(banner_url):
                    raise ValueError("Link ảnh banner không hợp lệ.")

                movie.title = title
                if not movie.slug:
                    base_slug = _slugify(request.form.get("slug") or title)
                    exists = Movie.query.filter_by(slug=base_slug).first()
                    movie.slug = (
                        f"{base_slug}-{int(datetime.utcnow().timestamp())}"
                        if exists
                        else base_slug
                    )
                movie.genre = genre
                movie.description = description
                if chosen_video:
                    movie.video_url = chosen_video
                movie.poster_url = poster_url or movie.poster_url or ""
                movie.banner_url = banner_url or movie.poster_url or ""
                movie.current_ep = max(1, request.form.get("current_ep", type=int) or 1)
                movie.total_ep = max(0, request.form.get("total_ep", type=int) or 0)
                movie.is_completed = request.form.get("is_completed") == "on"
                movie.audio_tags = _build_audio_tags(request.form)
                movie.release_year = request.form.get("release_year", type=int) or 2026
                movie.rating = min(5, max(1, request.form.get("rating", type=int) or 5))
                movie.is_recommended = request.form.get("is_recommended") == "on"
                movie.rank_order = request.form.get("rank_order", type=int) or 999
                movie.updated_at = datetime.utcnow()

                if not movie.id:
                    db.session.add(movie)
                db.session.flush()
                _sync_episodes_from_form(movie, request.form)
                db.session.commit()
                success = f"Đã lưu phim '{title}' ({movie.badge_text}) thành công!"
                editing_movie = None
            except Exception as exc:
                db.session.rollback()
                error = str(exc)

        elif action == "generate_ai":
            title = (request.form.get("title") or "").strip()
            genre = (request.form.get("genre") or "AI Video").strip() or "AI Video"
            description = (request.form.get("description") or "").strip()
            prompt = (request.form.get("prompt") or "").strip()
            try:
                if not title or not prompt:
                    raise ValueError(
                        "Vui lòng nhập đầy đủ Tên phim/clip AI và Prompt mô tả."
                    )
                ai_result = generate_video_with_ai(prompt=prompt, title=title)
                refined_ai_prompt = ai_result.get("refined_prompt", "")
                video_url = (ai_result.get("video_url") or "").strip()
                poster_url = (ai_result.get("poster_url") or "").strip()
                if not _is_valid_media_url(video_url):
                    raise RuntimeError("Không nhận được đường dẫn video hợp lệ từ AI.")
                final_desc = (
                    description or f"{prompt} | Prompt tối ưu: {refined_ai_prompt}"
                )
                slug = _slugify(title)
                if Movie.query.filter_by(slug=slug).first():
                    slug = f"{slug}-{int(datetime.utcnow().timestamp())}"
                new_movie = Movie(
                    title=title,
                    slug=slug,
                    genre=genre,
                    description=final_desc,
                    video_url=video_url,
                    poster_url=poster_url,
                    banner_url=poster_url,
                    updated_at=datetime.utcnow(),
                )
                db.session.add(new_movie)
                db.session.flush()
                db.session.add(
                    Episode(
                        movie_id=new_movie.id,
                        ep_number=1,
                        title="Tập 1",
                        stream_url=video_url,
                    )
                )
                db.session.commit()
                success = f"Đã tạo video AI và lưu phim '{title}' vào kho!"
            except Exception as exc:
                db.session.rollback()
                error = str(exc)

        elif action == "fetch_hf":
            try:
                hf_items = list_videos_with_descriptions(hf_repo, limit=24)
                success = (
                    f"Đã lấy {len(hf_items)} video từ dataset '{hf_repo}'. "
                    "Chọn từng mục bên dưới để thêm nhanh vào kho."
                )
            except Exception as exc:
                error = str(exc)

        elif action == "import_hf":
            title = (request.form.get("title") or "").strip()
            genre = (
                request.form.get("genre") or "Hugging Face AI"
            ).strip() or "Hugging Face AI"
            description = (request.form.get("description") or "").strip()
            video_url = (request.form.get("video_url") or "").strip()
            poster_url = (request.form.get("poster_url") or "").strip()
            try:
                if not title or not _is_valid_media_url(video_url):
                    raise ValueError(
                        "Thiếu tên phim hoặc link video hợp lệ khi nhập từ Hugging Face."
                    )
                slug = _slugify(title)
                if Movie.query.filter_by(slug=slug).first():
                    slug = f"{slug}-{int(datetime.utcnow().timestamp())}"
                new_movie = Movie(
                    title=title,
                    slug=slug,
                    genre=genre,
                    description=description,
                    video_url=video_url,
                    poster_url=poster_url,
                    banner_url=poster_url,
                    updated_at=datetime.utcnow(),
                )
                db.session.add(new_movie)
                db.session.flush()
                db.session.add(
                    Episode(
                        movie_id=new_movie.id,
                        ep_number=1,
                        title="Tập 1",
                        stream_url=video_url,
                    )
                )
                db.session.commit()
                success = f"Đã thêm phim '{title}' vào kho phim!"
            except Exception as exc:
                db.session.rollback()
                error = str(exc)

    return _render_admin_page(
        error=error,
        success=success,
        hf_items=hf_items,
        hf_repo=hf_repo,
        refined_ai_prompt=refined_ai_prompt,
        editing_movie=editing_movie,
    )


@app.route("/delete/<int:movie_id>", methods=["POST"])
def delete_movie(movie_id: int):
    if not _is_admin():
        return redirect(url_for("login"))
    movie = Movie.query.get_or_404(movie_id)
    title = movie.title
    db.session.delete(movie)
    db.session.commit()
    flash(f"Đã xóa phim '{title}'.", "info")
    return redirect(url_for("admin"))


@app.route("/health")
def health():
    return {"status": "ok"}, 200


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
