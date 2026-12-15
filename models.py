from datetime import datetime, timezone
import re
import unicodedata
from werkzeug.security import generate_password_hash, check_password_hash
from storage import db


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    email = db.Column(db.String(160), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)

    # Phân quyền: "user" | "editor" (biên tập viên) | "admin"
    role = db.Column(db.String(20), default="user", nullable=False, index=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    # Bảo mật 2FA (TOTP base32 secret)
    totp_secret = db.Column(db.String(64), nullable=True)
    is_2fa_enabled = db.Column(db.Boolean, default=False, nullable=False)

    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, raw_password)

    @property
    def is_staff(self) -> bool:
        return bool(self.is_active and self.role in ("admin", "editor"))

    @property
    def is_admin(self) -> bool:
        return bool(self.is_active and self.role == "admin")


class LoginAttempt(db.Model):
    __tablename__ = "login_attempts"

    id = db.Column(db.Integer, primary_key=True)
    identifier = db.Column(db.String(160), nullable=False, index=True)
    ip_address = db.Column(db.String(64), nullable=False, index=True)
    user_agent = db.Column(db.String(255), default="")
    success = db.Column(db.Boolean, default=False, index=True)
    reason = db.Column(db.String(120), default="")
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    actor_role = db.Column(db.String(20), default="")
    action = db.Column(db.String(100), nullable=False, index=True)
    target_type = db.Column(db.String(50), default="")
    target_id = db.Column(db.String(64), default="")
    detail = db.Column(db.Text, default="")
    ip_address = db.Column(db.String(64), default="")
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)
