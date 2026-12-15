from datetime import datetime, timezone
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from storage import db, Movie, Episode, WatchHistory, Rating, slugify, remove_accents

__all__ = [
    "db",
    "User",
    "Movie",
    "Episode",
    "WatchHistory",
    "Rating",
    "slugify",
    "remove_accents",
]


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    email = db.Column(db.String(160), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    # Phân quyền: "user" | "editor" (biên tập viên) | "admin"
    role = db.Column(db.String(20), default="user", nullable=False, index=True)
    active = db.Column("is_active", db.Boolean, default=True, nullable=False)
    # Bảo mật 2FA (TOTP base32 secret)
    totp_secret = db.Column(db.String(64), nullable=True)
    is_2fa_enabled = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    @property
    def is_active(self) -> bool:
        return bool(self.active)

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, raw_password)

    @property
    def is_staff(self) -> bool:
        return bool(self.active and self.role in ("admin", "editor"))
