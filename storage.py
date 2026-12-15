from datetime import datetime, timezone
import re
import unicodedata
from storage import db


def remove_accents(text: str) -> str:
    if not text:
        return ""
    text = text.replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn").lower()


def slugify_vi(text: str) -> str:
    clean = remove_accents(text or "")
    clean = re.sub(r"[^a-z0-9]+", "-", clean).strip("-")
    return clean or "phim-moi"


class Movie(db.Model):
    __tablename__ = "movies"

    id = db.Column(db.Integer, primary_key=True)
    title_vi = db.Column(db.String(255), nullable=False)
    title_en = db.Column(db.String(255), default="")
    slug = db.Column(db.String(280), unique=True, nullable=False, index=True)
    description = db.Column(db.Text, default="")
    poster_url = db.Column(db.String(500), default="")
    poster_public_id = db.Column(db.String(255), default="")

    category = db.Column(db.String(80), default="tong-hop-review", index=True)
    release_year = db.Column(db.Integer, default=2026, index=True)
    country = db.Column(db.String(80), default="Việt Nam", index=True)
    status = db.Column(db.String(30), default="ongoing", index=True)  # ongoing | completed
    publish_status = db.Column(db.String(30), default="published", index=True)  # draft | scheduled | published
    published_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)

    views_count = db.Column(db.Integer, default=0, index=True)
    rating_avg = db.Column(db.Float, default=0.0)
    rating_count = db.Column(db.Integer, default=0)
    search_text = db.Column(db.Text, default="", index=True)

    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    episodes = db.relationship("Episode", backref="movie", lazy=True, cascade="all, delete-orphan", order_by="Episode.episode_number")

    def rebuild_search_text(self) -> None:
        raw = f"{self.title_vi} {self.title_en} {self.category} {self.country} {self.release_year}"
        self.search_text = remove_accents(raw)


class Episode(db.Model):
    __tablename__ = "episodes"

    id = db.Column(db.Integer, primary_key=True)
    movie_id = db.Column(db.Integer, db.ForeignKey("movies.id"), nullable=False, index=True)
    episode_number = db.Column(db.Float, nullable=False)
    title = db.Column(db.String(255), default="")
    video_url = db.Column(db.String(500), nullable=False)
    video_public_id = db.Column(db.String(255), default="")
    thumbnail_url = db.Column(db.String(500), default="")
    subtitle_url = db.Column(db.String(500), default="")
    qualities_json = db.Column(db.Text, default="{}")  # VD: {"1080p": "...", "720p": "..."}
    duration_sec = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class WatchHistory(db.Model):
    __tablename__ = "watch_history"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, nullable=False, index=True)
    movie_id = db.Column(db.Integer, db.ForeignKey("movies.id"), nullable=False, index=True)
    episode_id = db.Column(db.Integer, db.ForeignKey("episodes.id"), nullable=True)
    position_sec = db.Column(db.Integer, default=0)
    duration_sec = db.Column(db.Integer, default=0)
    updated_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class Rating(db.Model):
    __tablename__ = "ratings"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, nullable=False, index=True)
    movie_id = db.Column(db.Integer, db.ForeignKey("movies.id"), nullable=False, index=True)
    stars = db.Column(db.Integer, nullable=False)  # 1..5
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
