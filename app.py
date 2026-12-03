import os
import hmac
import importlib.util
import requests
from urllib.parse import quote
from datetime import datetime, timezone, timedelta
from functools import wraps
from flask import Flask, request, redirect, url_for, session, render_template_string, flash, jsonify
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.engine.url import make_url
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "tangtuongtac-2026-secret-change-me")
ADMIN_DEFAULT_PASS = os.environ.get("ADMIN_DEFAULT_PASS", "123456")

basedir = os.path.abspath(os.path.dirname(__file__))

has_psycopg3 = importlib.util.find_spec("psycopg") is not None
has_psycopg2 = importlib.util.find_spec("psycopg2") is not None
pg_driver = "postgresql+psycopg://" if has_psycopg3 else ("postgresql+psycopg2://" if has_psycopg2 else "postgresql://")

db_url = (os.environ.get("DATABASE_URL") or "").strip().strip('"').strip("'")
if db_url.startswith("psql "):
    parts = db_url.split()
    db_url = next((p.strip('"').strip("'") for p in parts if p.startswith(("postgres://", "postgresql://"))), "")

db_uri = "sqlite:///" + os.path.join(basedir, "smm_live.db")
if db_url:
    candidate = db_url
    for prefix in ("postgresql+psycopg2://", "postgresql+psycopg://", "postgresql://", "postgres://"):
        if candidate.startswith(prefix):
            candidate = pg_driver + candidate[len(prefix):]
            break
    try:
        make_url(candidate)
        db_uri = candidate
    except Exception:
        print("WARNING: Invalid DATABASE_URL format, using fallback SQLite.")

app.config["SQLALCHEMY_DATABASE_URI"] = db_uri
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "pool_recycle": 300,
    "connect_args": {"connect_timeout": 10} if db_uri.startswith("postgresql") else {},
}

db = SQLAlchemy(app)
VN_TZ = timezone(timedelta(hours=7))


def now_str():
    return datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")


# ==========================================
# DATABASE MODELS
# ==========================================
class Setting(db.Model):
    key = db.Column(db.String(60), primary_key=True)
    value = db.Column(db.String(500), nullable=False)


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(60), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    balance = db.Column(db.BigInteger, default=0, nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    orders = db.relationship("Order", backref="user", lazy=True)
    deposits = db.relationship("Deposit", backref="user", lazy=True)


class Service(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    platform = db.Column(db.String(30), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    cost_per_unit = db.Column(db.Integer, default=0)
    price_per_unit = db.Column(db.Integer, nullable=False)
    min_qty = db.Column(db.Integer, default=10)
    max_qty = db.Column(db.Integer, default=10000)
    provider_service_id = db.Column(db.String(40), default="")
    note = db.Column(db.String(200), default="")
    active = db.Column(db.Boolean, default=True)


class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    service_id = db.Column(db.Integer, db.ForeignKey("service.id"), nullable=False)
    target_link = db.Column(db.String(500), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    total_price = db.Column(db.BigInteger, nullable=False)
    profit = db.Column(db.BigInteger, default=0)
    provider_order_id = db.Column(db.String(80), default="")
    status = db.Column(db.String(30), default="Đang xử lý")
    created_at = db.Column(db.String(25), default=now_str)

    service = db.relationship("Service")


class Deposit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    amount = db.Column(db.BigInteger, nullable=False)
    transfer_code = db.Column(db.String(60), unique=True, nullable=False)
    tx_ref = db.Column(db.String(120), unique=True, nullable=True)
    method = db.Column(db.String(30), default="VietQR")
    status = db.Column(db.String(30), default="Chờ duyệt")
    created_at = db.Column(db.String(25), default=now_str)


def get_setting(key, default=""):
    s = Setting.query.get(key)
    return s.value if s else default


def set_setting(key, value):
    s = Setting.query.get(key)
    if s:
        s.value = value
    else:
        db.session.add(Setting(key=key, value=value))


def get_webhook_secret():
    return (os.environ.get("WEBHOOK_SECRET") or get_setting("webhook_secret", "change-this-webhook-token")).strip()


def get_smm_api_url():
    return (os.environ.get("SMM_API_URL") or get_setting("smm_api_url", "")).strip()


def get_smm_api_key():
    return (os.environ.get("SMM_API_KEY") or get_setting("smm_api_key", "")).strip()


def init_db():
    with app.app_context():
        db.create_all()
        defaults = {
            "bank_id": "MB",
            "account_no": "0987654321",
            "account_name": "NGUYEN HUU PHAT",
            "system_notice": "TANGTUONGTAC hoạt động 24/7. Nạp tiền chuyển khoản đúng mã nội dung để cộng ví tự động.",
            "webhook_secret": "change-this-webhook-token",
            "smm_api_url": "",
            "smm_api_key": "",
        }
        for k, v in defaults.items():
            if not Setting.query.get(k):
                db.session.add(Setting(key=k, value=v))

        if not User.query.filter_by(username="admin").first():
            admin = User(
                username="admin",
                password_hash=generate_password_hash(ADMIN_DEFAULT_PASS),
                balance=0,
                is_admin=True,
            )
            demo = User(
                username="user1",
                password_hash=generate_password_hash("123456"),
                balance=50000,
                is_admin=False,
            )
            db.session.add_all([admin, demo])

        if Service.query.count() == 0:
            services = [
                Service(platform="TikTok", name="Tăng Like Video TikTok", cost_per_unit=12, price_per_unit=25, min_qty=20, max_qty=50000, note="Link công khai, tốc độ nhanh"),
                Service(platform="TikTok", name="Tăng Share Video TikTok", cost_per_unit=15, price_per_unit=30, min_qty=20, max_qty=20000, note="Hỗ trợ đẩy xu hướng"),
                Service(platform="TikTok", name="Tăng Follow Kênh TikTok", cost_per_unit=25, price_per_unit=45, min_qty=50, max_qty=20000, note="Không cần mật khẩu"),
                Service(platform="Facebook", name="Tăng Like Bài Viết FB", cost_per_unit=10, price_per_unit=20, min_qty=20, max_qty=30000, note="Bài viết để chế độ Công khai"),
                Service(platform="Facebook", name="Tăng Share Bài Viết FB", cost_per_unit=35, price_per_unit=60, min_qty=10, max_qty=10000, note="Chia sẻ tài khoản thật"),
                Service(platform="Shopee", name="Tăng Like Sản Phẩm Shopee", cost_per_unit=8, price_per_unit=15, min_qty=20, max_qty=10000, note="Dán link sản phẩm Shopee"),
                Service(platform="Shopee", name="Tăng Theo Dõi Shop Shopee", cost_per_unit=20, price_per_unit=35, min_qty=20, max_qty=10000, note="Tăng uy tín gian hàng"),
            ]
            db.session.add_all(services)
        db.session.commit()


try:
    init_db()
except Exception as exc:
    print(f"WARNING: init_db skipped during startup: {exc}")


def current_user():
    uid = session.get("user_id")
    return User.query.get(uid) if uid else None


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user():
            flash("Vui lòng đăng nhập để sử dụng chức năng này.", "error")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        u = current_user()
        if not u or not u.is_admin:
            flash("Chỉ tài khoản Admin mới truy cập được trang này.", "error")
            return redirect(url_for("index"))
        return f(*args, **kwargs)
    return decorated


# ==========================================
# SMM PROVIDER API HELPERS (STANDARD v2)
# ==========================================
def smm_provider_configured(srv):
    return bool(get_smm_api_url() and get_smm_api_key() and srv.provider_service_id)


def smm_create_order(srv, link, quantity):
    payload = {
        "key": get_smm_api_key(),
        "action": "add",
        "service": srv.provider_service_id,
        "link": link,
        "quantity": quantity,
    }
    resp = requests.post(get_smm_api_url(), data=payload, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    order_id = data.get("order")
    if not order_id:
        raise RuntimeError(data.get("error") or "Provider did not return order id")
    return str(order_id)


def smm_fetch_status(provider_order_id):
    payload = {
        "key": get_smm_api_key(),
        "action": "status",
        "order": provider_order_id,
    }
    resp = requests.post(get_smm_api_url(), data=payload, timeout=15)
    resp.raise_for_status()
    return resp.json()
