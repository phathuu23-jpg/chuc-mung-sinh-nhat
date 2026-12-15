from datetime import datetime, timezone
import os
import secrets
from flask import Flask, jsonify, render_template
from flask_login import LoginManager
from sqlalchemy import text
from models import (
    db,
    User,
    Movie,
    Episode,
    WatchHistory,
    Rating,
    slugify,
    remove_accents,
)
from storage import (
    init_storage,
    is_cloudinary_ready,
    upload_file_to_cloudinary,
)


def _normalize_database_url(raw_url: str) -> str:
    """Chuẩn hóa DATABASE_URL cho SQLAlchemy và fallback SQLite nếu chưa cấu hình."""
    url = (raw_url or "").strip()
    if not url:
        return "sqlite:///app.db"
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url


def _resolve_secret_key() -> str:
    """Lấy SECRET_KEY từ môi trường; nếu thiếu thì sinh tạm cho tiến trình hiện tại."""
    env_key = (os.getenv("SECRET_KEY") or "").strip()
    if env_key:
        return env_key
    return secrets.token_hex(32)


def _check_database_connection() -> tuple[bool, str | None]:
    """Kiểm tra kết nối thực tế tới database bằng truy vấn SELECT 1."""
    try:
        db.session.execute(text("SELECT 1"))
        return True, None
    except Exception as exc:
        db.session.rollback()
        return False, str(exc)


app = Flask(__name__)
app = Flask(__name__)
app.json.ensure_ascii = False
app.config["SECRET_KEY"] = _resolve_secret_key()
app.config["SQLALCHEMY_DATABASE_URI"] = _normalize_database_url(
    os.getenv("DATABASE_URL", "")
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
}

db.init_app(app)
init_storage(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"


@login_manager.user_loader
def load_user(user_id: str):
    if not user_id or not str(user_id).isdigit():
        return None
    return db.session.get(User, int(user_id))


with app.app_context():
    db.create_all()


@app.route("/health")
def health():
    db_ok, db_error = _check_database_connection()
    cloudinary_ready = is_cloudinary_ready()
    is_healthy = db_ok
    status_code = 200 if is_healthy else 503

    return (
        jsonify(
            {
                "status": "ok" if is_healthy else "degraded",
                "db_ok": db_ok,
                "db_error": db_error,
                "cloudinary_ready": cloudinary_ready,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ),
        status_code,
    )


@app.route("/")
def index():
    movies = (
        Movie.query.filter_by(publish_status="published")
        .order_by(Movie.published_at.desc(), Movie.id.desc())
        .limit(20)
        .all()
    )
    try:
        return render_template("index.html", movies=movies)
    except Exception:
        return jsonify(
            {
                "message": "Dịch vụ chuc-mung-sinh-nhat đang chạy",
                "movies_count": len(movies),
            }
        )


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
