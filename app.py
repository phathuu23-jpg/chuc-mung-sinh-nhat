from datetime import datetime, timezone
import os
from flask import Flask, jsonify, render_template, request
from flask_login import LoginManager
from models import db, User, Movie, Episode, WatchHistory, Rating, slugify, remove_accents
from storage import init_storage, is_cloudinary_ready, upload_file_to_cloudinary


def _normalize_database_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        return "sqlite:///app.db"
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url


app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "dev-secret-key-change-in-prod")
app.config["SQLALCHEMY_DATABASE_URI"] = _normalize_database_url(os.getenv("DATABASE_URL", ""))
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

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
    return jsonify({
        "status": "ok",
        "cloudinary_ready": is_cloudinary_ready(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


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
        return jsonify({
            "message": "chuc-mung-sinh-nhat service is running",
            "movies_count": len(movies),
        })


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
