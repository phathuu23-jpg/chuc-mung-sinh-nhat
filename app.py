import os
import re
from functools import wraps
from urllib.parse import parse_qs, urlparse

from flask import Flask, render_template, request, redirect, url_for, session
from flask_sqlalchemy import SQLAlchemy

from ai_video import generate_and_store_video, list_videos_with_descriptions
from storage import IS_CLOUD_READY, upload_media_to_cloud

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "doi-chuoi-bi-mat-khac-di-nhe")

db_url = os.environ.get("DATABASE_URL", "sqlite:///movies.db")
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = db_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)

ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASS = os.environ.get("ADMIN_PASS", "Phatloc03@")


class Movie(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    genre = db.Column(db.String(100), default="")
    description = db.Column(db.Text, default="")
    video_url = db.Column(db.Text, default="")
    poster_url = db.Column(db.Text, default="")


with app.app_context():
    db.create_all()


def auth_context() -> dict:
    is_admin = bool(session.get("is_admin"))
    is_logged_in = bool(session.get("is_logged_in") or is_admin)
    return {
        "is_admin": is_admin,
        "is_logged_in": is_logged_in,
        "is_cloud_ready": IS_CLOUD_READY,
    }


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)

    return wrapper


def to_embed_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        return ""
    if "youtube.com/embed/" in url or "youtube-nocookie.com/embed/" in url:
        return url

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()

    if host in ("youtu.be", "www.youtu.be"):
        video_id = parsed.path.lstrip("/").split("/")[0]
        return f"https://www.youtube.com/embed/{video_id}" if video_id else url

    if host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        if parsed.path == "/watch":
            video_id = parse_qs(parsed.query).get("v", [""])[0]
            if video_id:
                return f"https://www.youtube.com/embed/{video_id}"
        for prefix in ("/shorts/", "/live/", "/v/"):
            if parsed.path.startswith(prefix):
                video_id = parsed.path[len(prefix) :].split("/")[0]
                if video_id:
                    return f"https://www.youtube.com/embed/{video_id}"

    match = re.search(r"(?:v=|/)([0-9A-Za-z_-]{11})(?:[?&/]|$)", url)
    if match and ("youtube" in host or "youtu.be" in host):
        return f"https://www.youtube.com/embed/{match.group(1)}"

    return url


def resolve_poster_url(movie) -> str:
    poster = (getattr(movie, "poster_url", "") or "").strip()
    if poster:
        return poster

    embed = to_embed_url(getattr(movie, "video_url", "") or "")
    match = re.search(r"/embed/([0-9A-Za-z_-]{11})", embed)
    if match:
        return f"https://img.youtube.com/vi/{match.group(1)}/hqdefault.jpg"

    return "https://images.unsplash.com/photo-1489599849927-2ee91cede3ba?auto=format&fit=crop&w=1200&q=80"


@app.route("/")
def index():
    q = request.args.get("q", "").strip()
    query = Movie.query
    if q:
        pattern = f"%{q}%"
        query = query.filter(
            db.or_(
                Movie.title.ilike(pattern),
                Movie.genre.ilike(pattern),
                Movie.description.ilike(pattern),
            )
        )
    movies = query.order_by(Movie.id.desc()).all()
    for m in movies:
        m.poster_url = resolve_poster_url(m)
    return render_template("index.html", movies=movies, q=q, **auth_context())


@app.route("/watch/<int:movie_id>")
def watch(movie_id: int):
    movie = Movie.query.get_or_404(movie_id)
    movie.poster_url = resolve_poster_url(movie)
    related_movies = (
        Movie.query.filter(Movie.id != movie.id)
        .order_by(Movie.id.desc())
        .limit(6)
        .all()
    )
    for rm in related_movies:
        rm.poster_url = resolve_poster_url(rm)
    return render_template(
        "watch.html",
        movie=movie,
        embed_url=to_embed_url(movie.video_url),
        related_movies=related_movies,
        **auth_context(),
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        if username == ADMIN_USER and password == ADMIN_PASS:
            session.permanent = True
            session["is_logged_in"] = True
            session["is_admin"] = True
            session["username"] = username
            return redirect(url_for("admin_panel"))
        error = "Sai tài khoản hoặc mật khẩu quản trị."
    return render_template("login.html", error=error, **auth_context())


@app.route("/logout")
def logout():
    session.pop("is_logged_in", None)
    session.pop("is_admin", None)
    session.pop("username", None)
    return redirect(url_for("index"))


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin_panel():
    error = None
    success = None
    hf_items = []
    hf_repo = ""

    if request.method == "POST":
        action = (request.form.get("action") or "create_movie").strip()

        if action == "generate_ai":
            title = request.form.get("title", "").strip()
            genre = request.form.get("genre", "").strip() or "AI Video"
            prompt = request.form.get("prompt", "").strip()
            description = request.form.get("description", "").strip() or prompt

            if not title:
                error = "Vui lòng nhập tên phim / clip AI."
            elif not prompt:
                error = "Vui lòng nhập prompt mô tả video AI."
            else:
                ai_video_url, ai_err = generate_and_store_video(prompt)
                if ai_err:
                    error = ai_err
                elif ai_video_url:
                    new_movie = Movie(
                        title=title,
                        genre=genre,
                        description=description,
                        video_url=ai_video_url,
                        poster_url="",
                    )
                    db.session.add(new_movie)
                    db.session.commit()
                    success = f'Đã tạo video AI và đăng phim "{title}" thành công.'
                else:
                    error = "Không nhận được đường dẫn video AI."

        elif action == "fetch_hf":
            hf_repo = request.form.get("hf_repo", "").strip()
            if not hf_repo:
                error = "Vui lòng nhập Repo ID dataset trên Hugging Face."
            else:
                try:
                    hf_items = list_videos_with_descriptions(hf_repo, limit=15)
                    if not hf_items:
                        error = "Không tìm thấy file video phù hợp trong dataset này."
                except Exception as exc:
                    error = f"Lỗi lấy danh sách video từ Hugging Face: {exc}"

        elif action == "import_hf":
            title = request.form.get("title", "").strip()
            genre = request.form.get("genre", "").strip() or "Hugging Face AI"
            description = request.form.get("description", "").strip()
            video_url = request.form.get("video_url", "").strip()

            if not title or not video_url:
                error = "Thiếu tên phim hoặc link video từ Hugging Face."
            else:
                new_movie = Movie(
                    title=title,
                    genre=genre,
                    description=description,
                    video_url=video_url,
                    poster_url="",
                )
                db.session.add(new_movie)
                db.session.commit()
                success = f'Đã thêm phim "{title}" từ Hugging Face vào danh sách.'

        else:
            title = request.form.get("title", "").strip()
            genre = request.form.get("genre", "").strip()
            description = request.form.get("description", "").strip()
            video_url = request.form.get("video_url", "").strip()
            poster_url = request.form.get("poster_url", "").strip()
            video_file = request.files.get("video_file")
            poster_file = request.files.get("poster_file")

            if not title:
                error = "Vui lòng nhập tên phim."
            else:
                final_video_url = video_url
                final_poster_url = poster_url

                if video_file and video_file.filename:
                    cloud_video_url, video_err = upload_media_to_cloud(
                        video_file, folder_name="cineai/videos", resource_type="video"
                    )
                    if video_err:
                        error = video_err
                    elif cloud_video_url:
                        final_video_url = cloud_video_url

                if not error and poster_file and poster_file.filename:
                    cloud_poster_url, poster_err = upload_media_to_cloud(
                        poster_file, folder_name="cineai/posters", resource_type="image"
                    )
                    if poster_err:
                        error = poster_err
                    elif cloud_poster_url:
                        final_poster_url = cloud_poster_url

                if not error and not final_video_url:
                    error = "Vui lòng dán link video hoặc tải file video lên Cloudinary."

                if not error:
                    new_movie = Movie(
                        title=title,
                        genre=genre,
                        description=description,
                        video_url=final_video_url,
                        poster_url=final_poster_url,
                    )
                    db.session.add(new_movie)
                    db.session.commit()
                    success = f'Đã đăng phim "{title}" thành công.'

    movies = Movie.query.order_by(Movie.id.desc()).all()
    for m in movies:
        m.poster_url = resolve_poster_url(m)

    return render_template(
        "admin.html",
        movies=movies,
        hf_items=hf_items,
        hf_repo=hf_repo,
        error=error,
        success=success,
        **auth_context(),
    )


@app.route("/admin/delete/<int:movie_id>", methods=["POST"])
@admin_required
def delete_movie(movie_id: int):
    movie = Movie.query.get_or_404(movie_id)
    db.session.delete(movie)
    db.session.commit()
    return redirect(url_for("admin_panel"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
