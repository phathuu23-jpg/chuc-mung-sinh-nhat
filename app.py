import os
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


class Movie(db.Model):
    __tablename__ = "movies"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    genre = db.Column(db.String(100), nullable=True, default="Tổng hợp")
    description = db.Column(db.Text, nullable=True, default="")
    video_url = db.Column(db.String(1000), nullable=False)
    poster_url = db.Column(db.String(1000), nullable=True, default="")
    views = db.Column(db.Integer, nullable=False, default=0)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    display_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)


with app.app_context():
    db.create_all()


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


def _build_home_context():
    selected_genre = (request.args.get("genre") or "").strip()
    section = (request.args.get("section") or "all").strip().lower()
    search_q = (request.args.get("q") or "").strip()

    all_movies = Movie.query.order_by(Movie.id.desc()).all()

    genre_set = []
    seen_genres = set()
    for m in all_movies:
        g = (m.genre or "").strip()
        if g and g.lower() not in seen_genres:
            seen_genres.add(g.lower())
            genre_set.append(g)

    hot_movies = sorted(all_movies, key=lambda m: (m.views or 0, m.id), reverse=True)[:8]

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
        ]

    if section == "hot":
        filtered = sorted(filtered, key=lambda m: (m.views or 0, m.id), reverse=True)
    elif section == "new":
        filtered = sorted(filtered, key=lambda m: m.id, reverse=True)

    return {
        "movies": filtered,
        "hot_movies": hot_movies,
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


@app.route("/watch/<int:movie_id>")
def watch(movie_id: int):
    movie = Movie.query.get_or_404(movie_id)
    movie.views = (movie.views or 0) + 1
    db.session.commit()

    related_movies = (
        Movie.query.filter(Movie.id != movie.id)
        .order_by(Movie.views.desc(), Movie.id.desc())
        .limit(8)
        .all()
    )
    return render_template("watch.html", movie=movie, related_movies=related_movies)


@app.route("/register", methods=["GET", "POST"])
def register():
    error = None
    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        display_name = (request.form.get("display_name") or "").strip() or username
        password = request.form.get("password") or ""

        if len(username) < 3:
            error = "Tên đăng nhập phải có ít nhất 3 ký tự."
        elif len(password) < 6:
            error = "Mật khẩu phải có ít nhất 6 ký tự."
        elif User.query.filter_by(username=username).first():
            error = "Tên đăng nhập này đã tồn tại."
        else:
            new_user = User(
                username=username,
                display_name=display_name,
                password_hash=generate_password_hash(password),
            )
            db.session.add(new_user)
            db.session.commit()
            session["user_id"] = new_user.id
            session["user_name"] = new_user.display_name
            return redirect(url_for("index"))

    return render_template("user_auth.html", mode="register", error=error)


@app.route("/user-login", methods=["GET", "POST"])
def user_login():
    error = None
    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        password = request.form.get("password") or ""
        user = User.query.filter_by(username=username).first()
        if user and check_password_hash(user.password_hash, password):
            session["user_id"] = user.id
            session["user_name"] = user.display_name
            return redirect(url_for("index"))
        error = "Tên đăng nhập hoặc mật khẩu khách hàng không đúng."

    return render_template("user_auth.html", mode="login", error=error)


@app.route("/user-logout")
def user_logout():
    session.pop("user_id", None)
    session.pop("user_name", None)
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

        password_ok = False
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


@app.route("/admin", methods=["GET", "POST"])
def admin():
    if not _is_admin():
        return redirect(url_for("login"))

    error = None
    success = None
    hf_items = []
    hf_repo = (request.form.get("hf_repo") or request.args.get("hf_repo") or "").strip()
    refined_ai_prompt = ""

    if request.method == "POST":
        action = (request.form.get("action") or "").strip()

        if action == "create_movie":
            title = (request.form.get("title") or "").strip()
            genre = (request.form.get("genre") or "Tổng hợp").strip() or "Tổng hợp"
            description = (request.form.get("description") or "").strip()
            video_url = (request.form.get("video_url") or "").strip()
            poster_url = (request.form.get("poster_url") or "").strip()

            video_file = request.files.get("video_file")
            poster_file = request.files.get("poster_file")

            try:
                if video_file and video_file.filename:
                    video_url = upload_file_to_cloudinary(video_file, resource_type="video")
                if poster_file and poster_file.filename:
                    poster_url = upload_file_to_cloudinary(poster_file, resource_type="image")

                if not title:
                    raise ValueError("Vui lòng nhập tên phim.")
                if not _is_valid_media_url(video_url):
                    raise ValueError(
                        "Vui lòng nhập link video hợp lệ (http/https) hoặc tải file video."
                    )
                if poster_url and not _is_valid_media_url(poster_url):
                    raise ValueError("Link ảnh poster không hợp lệ.")

                new_movie = Movie(
                    title=title,
                    genre=genre,
                    description=description,
                    video_url=video_url,
                    poster_url=poster_url,
                    views=0,
                )
                db.session.add(new_movie)
                db.session.commit()
                success = f"Đã đăng phim '{title}' thành công!"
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
                    raise ValueError("Vui lòng nhập đầy đủ Tên phim/clip AI và Prompt mô tả.")

                ai_result = generate_video_with_ai(prompt=prompt, title=title)
                refined_ai_prompt = ai_result.get("refined_prompt", "")
                video_url = (ai_result.get("video_url") or "").strip()
                poster_url = (ai_result.get("poster_url") or "").strip()

                if not _is_valid_media_url(video_url):
                    raise RuntimeError("Không nhận được đường dẫn video hợp lệ từ AI.")

                final_desc = description or f"{prompt} | Prompt tối ưu: {refined_ai_prompt}"
                new_movie = Movie(
                    title=title,
                    genre=genre,
                    description=final_desc,
                    video_url=video_url,
                    poster_url=poster_url,
                    views=0,
                )
                db.session.add(new_movie)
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
            genre = (request.form.get("genre") or "Hugging Face AI").strip() or "Hugging Face AI"
            description = (request.form.get("description") or "").strip()
            video_url = (request.form.get("video_url") or "").strip()
            poster_url = (request.form.get("poster_url") or "").strip()

            try:
                if not title or not _is_valid_media_url(video_url):
                    raise ValueError("Thiếu tên phim hoặc link video hợp lệ khi nhập từ Hugging Face.")
                new_movie = Movie(
                    title=title,
                    genre=genre,
                    description=description,
                    video_url=video_url,
                    poster_url=poster_url,
                    views=0,
                )
                db.session.add(new_movie)
                db.session.commit()
                success = f"Đã thêm phim '{title}' vào kho phim!"
            except Exception as exc:
                db.session.rollback()
                error = str(exc)

    movies = Movie.query.order_by(Movie.id.desc()).all()
    return render_template(
        "admin.html",
        movies=movies,
        error=error,
        success=success,
        hf_items=hf_items,
        hf_repo=hf_repo,
        recommended_repos=RECOMMENDED_HF_REPOS,
        refined_ai_prompt=refined_ai_prompt,
        is_cloud_ready=is_cloudinary_ready(),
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
