import os
import hmac
import importlib.util
import requests
from urllib.parse import quote
from datetime import datetime, timezone, timedelta
from functools import wraps
from flask import Flask, request, redirect, url_for, session, render_template_string, flash, jsonify
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "tangtuongtac-2026-secret-change-me")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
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
using_fallback_sqlite = True
if db_url:
    candidate = db_url
    for prefix in ("postgresql+psycopg2://", "postgresql+psycopg://", "postgresql://", "postgres://"):
        if candidate.startswith(prefix):
            candidate = pg_driver + candidate[len(prefix):]
            break
    try:
        make_url(candidate)
        db_uri = candidate
        using_fallback_sqlite = False
    except Exception:
        print("WARNING: Invalid DATABASE_URL format, using fallback SQLite.")

app.config["SQLALCHEMY_DATABASE_URI"] = db_uri
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "pool_recycle": 300,
    "connect_args": {"connect_timeout": 8} if db_uri.startswith("postgresql") else {},
}

db = SQLAlchemy(app)
VN_TZ = timezone(timedelta(hours=7))

PLATFORM_META = {
    "Facebook": {"icon": "f", "bg": "#1877f2", "desc": "Like, Share, Follow"},
    "TikTok": {"icon": "♪", "bg": "#0f172a", "border": "#38bdf8", "desc": "Like, View, Follow, Share"},
    "Instagram": {"icon": "◎", "bg": "#c026d3", "desc": "Like, Follow, View"},
    "YouTube": {"icon": "▶", "bg": "#dc2626", "desc": "View, Like, Sub"},
    "Shopee": {"icon": "🛍", "bg": "#ea580c", "desc": "Like SP, Follow Shop"},
}
SUPPORTED_PLATFORMS = list(PLATFORM_META.keys())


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
    phone = db.Column(db.String(30), default="")
    note = db.Column(db.String(250), default="")
    balance = db.Column(db.BigInteger, default=0, nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    orders = db.relationship("Order", backref="user", lazy=True)
    deposits = db.relationship("Deposit", backref="user", lazy=True)
    cashflows = db.relationship("Cashflow", backref="user", lazy=True)
    messages = db.relationship("ChatMessage", backref="user", lazy=True)


class ChatMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    sender_role = db.Column(db.String(20), nullable=False)
    body = db.Column(db.String(1000), nullable=False)
    is_read_by_admin = db.Column(db.Boolean, default=False)
    is_read_by_user = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.String(25), default=now_str)


class Cashflow(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    delta = db.Column(db.BigInteger, nullable=False)
    balance_after = db.Column(db.BigInteger, nullable=False)
    reason = db.Column(db.String(250), nullable=False)
    created_at = db.Column(db.String(25), default=now_str)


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


def log_cashflow(user_id, delta, reason):
    u = db.session.get(User, user_id)
    bal_after = u.balance if u else 0
    db.session.add(Cashflow(user_id=user_id, delta=delta, balance_after=bal_after, reason=reason))


def get_setting(key, default=""):
    s = db.session.get(Setting, key)
    return s.value if s else default


def set_setting(key, value):
    s = db.session.get(Setting, key)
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


def ensure_schema():
    if not db_uri.startswith("postgresql"):
        return
    migrations = [
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS phone VARCHAR(30) DEFAULT \'\'',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS note VARCHAR(250) DEFAULT \'\'',
        "ALTER TABLE service ADD COLUMN IF NOT EXISTS cost_per_unit INTEGER DEFAULT 0",
        "ALTER TABLE service ADD COLUMN IF NOT EXISTS provider_service_id VARCHAR(40) DEFAULT ''",
        "ALTER TABLE service ADD COLUMN IF NOT EXISTS note VARCHAR(200) DEFAULT ''",
        "ALTER TABLE service ADD COLUMN IF NOT EXISTS active BOOLEAN DEFAULT TRUE",
        'ALTER TABLE "order" ADD COLUMN IF NOT EXISTS profit BIGINT DEFAULT 0',
        'ALTER TABLE "order" ADD COLUMN IF NOT EXISTS provider_order_id VARCHAR(80) DEFAULT \'\'',
        "ALTER TABLE deposit ADD COLUMN IF NOT EXISTS tx_ref VARCHAR(120)",
        "ALTER TABLE deposit ADD COLUMN IF NOT EXISTS method VARCHAR(30) DEFAULT 'VietQR'",
    ]
    for stmt in migrations:
        try:
            db.session.execute(text(stmt))
        except Exception:
            db.session.rollback()
    db.session.commit()


def ensure_admin_account():
    admin = User.query.filter_by(username="admin").first()
    if not admin:
        admin = User(
            username="admin",
            password_hash=generate_password_hash(ADMIN_DEFAULT_PASS),
            balance=0,
            is_admin=True,
        )
        db.session.add(admin)
        db.session.commit()
    else:
        changed = False
        if not admin.is_admin:
            admin.is_admin = True
            changed = True
        if os.environ.get("RESET_ADMIN_PASS") == "1":
            admin.password_hash = generate_password_hash(ADMIN_DEFAULT_PASS)
            changed = True
        if changed:
            db.session.commit()


def init_db():
    with app.app_context():
        db.create_all()
        ensure_schema()
        defaults = {
            "bank_id": "TCB",
            "account_no": "6666662829",
            "account_name": "NGUYEN HUU PHAT",
            "zalo_link": "https://zalo.me",
            "telegram_link": "https://t.me",
            "messenger_link": "https://m.me",
            "facebook_link": "https://facebook.com",
            "support_phone": "0987654321",
            "system_notice": "TANGTUONGTAC 24/7 — Nạp tiền VietQR tự động, đặt đơn nhanh, hỗ trợ đa nền tảng.",
            "webhook_secret": "change-this-webhook-token",
            "smm_api_url": "",
            "smm_api_key": "",
        }
        for k, v in defaults.items():
            if not db.session.get(Setting, k):
                db.session.add(Setting(key=k, value=v))

        ensure_admin_account()

        if not User.query.filter_by(username="user1").first():
            demo = User(
                username="user1",
                password_hash=generate_password_hash("123456"),
                phone="0912345678",
                balance=50000,
                is_admin=False,
            )
            db.session.add(demo)
            db.session.flush()
            log_cashflow(demo.id, 50000, "Số dư khởi tạo tài khoản")

        if Service.query.count() == 0:
            services = [
                Service(platform="TikTok", name="Tăng Like Video TikTok", cost_per_unit=12, price_per_unit=25, min_qty=20, max_qty=50000, note="Link công khai, tốc độ nhanh"),
                Service(platform="TikTok", name="Tăng View Video TikTok", cost_per_unit=2, price_per_unit=5, min_qty=100, max_qty=500000, note="Tăng lượt xem ổn định"),
                Service(platform="TikTok", name="Tăng Follow Kênh TikTok", cost_per_unit=25, price_per_unit=45, min_qty=50, max_qty=20000, note="Không cần mật khẩu"),
                Service(platform="Facebook", name="Tăng Like Bài Viết FB", cost_per_unit=10, price_per_unit=20, min_qty=20, max_qty=30000, note="Bài viết để chế độ Công khai"),
                Service(platform="Facebook", name="Tăng Share Bài Viết FB", cost_per_unit=35, price_per_unit=60, min_qty=10, max_qty=10000, note="Chia sẻ tài khoản thật"),
                Service(platform="Instagram", name="Tăng Like Ảnh Instagram", cost_per_unit=10, price_per_unit=20, min_qty=20, max_qty=30000, note="Tài khoản công khai"),
                Service(platform="YouTube", name="Tăng View Video YouTube", cost_per_unit=15, price_per_unit=30, min_qty=100, max_qty=200000, note="Giữ chân xem ổn định"),
                Service(platform="Shopee", name="Tăng Like Sản Phẩm Shopee", cost_per_unit=8, price_per_unit=15, min_qty=20, max_qty=10000, note="Dán link sản phẩm Shopee"),
                Service(platform="Shopee", name="Tăng Theo Dõi Shop Shopee", cost_per_unit=20, price_per_unit=35, min_qty=20, max_qty=10000, note="Tăng uy tín gian hàng"),
            ]
            db.session.add_all(services)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()


try:
    init_db()
except Exception as exc:
    print(f"WARNING: init_db skipped during startup: {exc}")


def current_user():
    uid = session.get("user_id")
    return db.session.get(User, uid) if uid else None


def unread_chat_count(user):
    if not user:
        return 0
    if user.is_admin:
        return ChatMessage.query.filter_by(sender_role="user", is_read_by_admin=False).count()
    return ChatMessage.query.filter_by(user_id=user.id, sender_role="admin", is_read_by_user=False).count()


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
    resp = requests.post(get_smm_api_url(), data=payload, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError("Invalid JSON response from provider")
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
    resp = requests.post(get_smm_api_url(), data=payload, timeout=8)
    resp.raise_for_status()
    data = resp.json()
    return data if isinstance(data, dict) else {}


def map_provider_status(raw_status):
    s = str(raw_status or "").strip().lower()
    if s in {"completed", "complete", "done", "finished"}:
        return "Hoàn thành"
    if s in {"canceled", "cancelled", "refunded", "fail", "failed"}:
        return "Đã hủy"
    if s in {"partial"}:
        return "Hoàn một phần"
    return "Đang xử lý"


@app.route("/health")
def health():
    return jsonify({"status": "ok", "service": "TANGTUONGTAC", "time": now_str()}), 200


# ==========================================
# UI TEMPLATE
# ==========================================
BASE_HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="description" content="TANGTUONGTAC - Hệ thống tăng tương tác TikTok, Facebook, Instagram, YouTube, Shopee 24/7. Nạp tiền VietQR tự động, bảng giá minh bạch.">
<meta property="og:type" content="website">
<meta property="og:title" content="TANGTUONGTAC - Tăng Tương Tác 24/7">
<meta property="og:description" content="Đặt đơn tăng tương tác nhanh chóng, nạp tiền VietQR tự động, hỗ trợ tận tâm.">
<title>TANGTUONGTAC - Tăng Tương Tác 24/7</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', system-ui, sans-serif; }
  html { scroll-behavior: smooth; }
  body { background: #0b1120; color: #e2e8f0; line-height: 1.45; }
  header {
    background: rgba(15, 23, 42, 0.95); backdrop-filter: blur(8px);
    border-bottom: 1px solid #1e293b; padding: 12px 22px; position: sticky; top: 0; z-index: 30;
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
  }
  .brand-wrap { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .brand { font-size: 17px; font-weight: 800; color: #f8fafc; text-decoration: none; letter-spacing: 0.3px; }
  .badge-247 {
    font-size: 11px; font-weight: 700; color: #38bdf8; background: rgba(56, 189, 248, 0.12);
    border: 1px solid rgba(56, 189, 248, 0.35); padding: 2px 8px; border-radius: 999px;
  }
  nav { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  nav a {
    color: #cbd5e1; text-decoration: none; font-size: 13px; font-weight: 600;
    padding: 7px 12px; border-radius: 8px; background: #1e293b; border: 1px solid #334155;
  }
  nav a:hover, nav a.active { color: #fff; background: #2563eb; border-color: #3b82f6; }
  .badge-cnt {
    background: #ef4444; color: #fff; font-size: 11px; font-weight: 800;
    padding: 1px 6px; border-radius: 999px; margin-left: 4px;
  }
  .wallet {
    background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(16, 185, 129, 0.4);
    color: #6ee7b7; padding: 7px 12px; border-radius: 8px; font-weight: 700; font-size: 13px;
  }
  .menu-btn {
    background: #1e293b; color: #f8fafc; border: 1px solid #334155; border-radius: 8px;
    padding: 7px 11px; font-size: 15px; font-weight: 700; cursor: pointer;
  }
  .menu-btn:hover { background: #2563eb; border-color: #3b82f6; }
  .drawer-backdrop {
    display: none; position: fixed; inset: 0; background: rgba(2, 6, 23, 0.65); z-index: 50;
  }
  .drawer-backdrop.open { display: block; }
  .drawer {
    position: fixed; top: 0; right: -360px; width: 340px; max-width: 92vw; height: 100vh;
    background: #0f172a; border-left: 1px solid #1e293b; z-index: 60;
    padding: 16px; overflow-y: auto; transition: right 0.2s ease;
  }
  .drawer.open { right: 0; }
  .drawer-profile {
    background: #111827; border: 1px solid #1f2937; border-radius: 12px; padding: 14px; margin-bottom: 14px;
  }
  .drawer-top { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
  .avatar {
    width: 38px; height: 38px; border-radius: 10px; background: #312e81; color: #e0e7ff;
    display: flex; align-items: center; justify-content: center; font-weight: 800; font-size: 14px;
  }
  .drawer-bal { font-size: 20px; font-weight: 800; color: #f8fafc; margin-top: 10px; }
  .drawer-link {
    display: flex; align-items: center; gap: 10px; padding: 10px 12px; border-radius: 9px;
    color: #cbd5e1; text-decoration: none; font-size: 13.5px; font-weight: 600; margin-bottom: 4px;
  }
  .drawer-link:hover, .drawer-link.active { background: #1e293b; color: #fff; }
  .drawer-hr { border: none; border-top: 1px solid #1e293b; margin: 10px 0; }
  .wrap { max-width: 1320px; margin: 18px auto; padding: 0 16px; }
  .top-bar {
    background: #111827; border: 1px solid #1f2937; border-radius: 12px;
    padding: 11px 16px; margin-bottom: 16px;
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
  }
  .top-bar-msg { font-size: 13.5px; color: #cbd5e1; }
  .social-pills { display: flex; gap: 8px; flex-wrap: wrap; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 5px 12px; border-radius: 999px;
    font-size: 12px; font-weight: 700; text-decoration: none; color: #fff;
  }
  .pill-zalo { background: #0284c7; }
  .pill-tg { background: #0369a1; }
  .warn-banner {
    background: rgba(217, 119, 6, 0.16); border: 1px solid #f59e0b; color: #fde68a;
    padding: 11px 16px; border-radius: 10px; margin-bottom: 16px; font-size: 13.5px;
  }
  .stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 16px; }
  @media (max-width: 820px) { .stats { grid-template-columns: repeat(2, 1fr); } }
  @media (max-width: 480px) { .stats { grid-template-columns: 1fr; } }
  .stat { background: #111827; border: 1px solid #1f2937; border-radius: 12px; padding: 14px 16px; }
  .stat span { font-size: 12px; color: #94a3b8; display: block; margin-bottom: 4px; }
  .stat b { font-size: 19px; color: #38bdf8; }
  .main-split { display: grid; grid-template-columns: 1fr 340px; gap: 18px; align-items: start; }
  @media (max-width: 980px) { .main-split { grid-template-columns: 1fr; } }
  .grid-2 { display: grid; grid-template-columns: 440px 1fr; gap: 18px; align-items: start; }
  @media (max-width: 920px) { .grid-2 { grid-template-columns: 1fr; } }
  .chat-layout { display: grid; grid-template-columns: 280px 1fr; gap: 16px; align-items: start; }
  @media (max-width: 820px) { .chat-layout { grid-template-columns: 1fr; } }
  .chat-box {
    max-height: 430px; overflow-y: auto; background: #0f172a; border: 1px solid #1e293b;
    border-radius: 12px; padding: 14px; margin-bottom: 14px; display: flex; flex-direction: column; gap: 10px;
  }
  .msg-row { max-width: 80%; padding: 10px 13px; border-radius: 12px; font-size: 13.5px; }
  .msg-me { align-self: flex-end; background: #2563eb; color: #fff; }
  .msg-other { align-self: flex-start; background: #1e293b; color: #e2e8f0; border: 1px solid #334155; }
  .msg-meta { font-size: 10.5px; opacity: 0.78; margin-top: 4px; }
  .card {
    background: #111827; border: 1px solid #1f2937; border-radius: 14px; padding: 18px; margin-bottom: 18px;
  }
  h2 { font-size: 16px; margin-bottom: 6px; color: #f8fafc; }
  .sub { font-size: 12.5px; color: #94a3b8; margin-bottom: 14px; }
  .platform-grid { display: grid; grid-template-columns: repeat(6, 1fr); gap: 10px; margin-bottom: 16px; }
  @media (max-width: 860px) { .platform-grid { grid-template-columns: repeat(3, 1fr); } }
  @media (max-width: 460px) { .platform-grid { grid-template-columns: repeat(2, 1fr); } }
  .plat-card {
    display: flex; flex-direction: column; align-items: center; text-align: center;
    padding: 12px 8px; border-radius: 12px; text-decoration: none; color: #e2e8f0;
    background: #0f172a; border: 1px solid #1e293b; transition: transform 0.12s ease, border-color 0.12s ease;
  }
  .plat-card:hover { transform: translateY(-2px); border-color: #38bdf8; }
  .plat-card.active { border-color: #3b82f6; background: rgba(37, 99, 235, 0.16); }
  .plat-icon {
    width: 38px; height: 38px; border-radius: 10px; display: flex; align-items: center; justify-content: center;
    font-weight: 800; font-size: 16px; color: #fff; margin-bottom: 7px;
  }
  .plat-name { font-size: 13px; font-weight: 700; }
  .plat-desc { font-size: 11px; color: #94a3b8; margin-top: 2px; }
  .tabs { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }
  .tab-btn {
    padding: 6px 12px; border-radius: 8px; border: 1px solid #334155; background: #0f172a;
    color: #cbd5e1; font-size: 12.5px; font-weight: 700; cursor: pointer; text-decoration: none;
  }
  .tab-btn.active, .tab-btn:hover { background: #2563eb; border-color: #3b82f6; color: #fff; }
  label { display: block; font-size: 13px; color: #94a3b8; margin-bottom: 6px; font-weight: 600; }
  input, select, textarea {
    width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid #334155;
    background: #0f172a; color: #fff; font-size: 14px; margin-bottom: 13px;
  }
  .inp-sm { padding: 6px 8px; font-size: 12.5px; margin-bottom: 4px; }
  .btn {
    width: 100%; padding: 11px 14px; border: none; border-radius: 8px;
    font-weight: 700; font-size: 14px; cursor: pointer; text-decoration: none; display: inline-block; text-align: center;
  }
  .btn-primary { background: #2563eb; color: #fff; }
  .btn-primary:hover { background: #1d4ed8; }
  .btn-sm { width: auto; padding: 5px 9px; font-size: 12px; margin-right: 4px; margin-bottom: 4px; }
  .btn-ok { background: #16a34a; color: #fff; }
  .btn-cancel { background: #dc2626; color: #fff; }
  .inline-form { display: inline; }
  .adj-wrap { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .adj-group { display: inline-flex; align-items: center; gap: 3px; background: #0f172a; padding: 3px 6px; border-radius: 6px; border: 1px solid #334155; }
  .adj-btn {
    display: inline-block; padding: 1px 6px; border-radius: 4px; border: none; cursor: pointer;
    font-weight: 800; font-size: 11.5px; background: #334155; color: #fff; line-height: 1.4;
  }
  .adj-btn:hover { background: #2563eb; }
  .est-box {
    background: #0f172a; border: 1px dashed #38bdf8; border-radius: 10px;
    padding: 12px; margin-bottom: 14px; font-size: 14px;
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;
  }
  .est-box b { color: #38bdf8; font-size: 17px; }
  .bal-warn { font-size: 12.5px; color: #fbbf24; margin-top: -8px; margin-bottom: 12px; display: none; }
  details.note-box {
    background: #0f172a; border: 1px solid #1e293b; border-radius: 10px; padding: 10px 12px; margin-bottom: 10px;
  }
  details.note-box summary { font-size: 13px; font-weight: 700; color: #f8fafc; cursor: pointer; list-style: none; }
  details.note-box p { font-size: 12.5px; color: #94a3b8; margin-top: 8px; }
  .sup-card {
    display: flex; align-items: center; gap: 12px;
    background: #0f172a; border: 1px solid #1e293b; border-radius: 10px;
    padding: 10px 12px; margin-bottom: 10px; text-decoration: none; color: #e2e8f0;
  }
  .sup-card:hover { border-color: #38bdf8; }
  .sup-badge {
    width: 34px; height: 34px; border-radius: 9px; display: flex; align-items: center; justify-content: center;
    font-weight: 800; font-size: 13px; color: #fff; flex-shrink: 0;
  }
  .sup-meta small { display: block; font-size: 10.5px; font-weight: 700; letter-spacing: 0.4px; color: #94a3b8; }
  .sup-meta b { font-size: 13.5px; color: #f8fafc; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 10px 8px; border-bottom: 1px solid #1f2937; text-align: left; vertical-align: top; }
  th { color: #94a3b8; font-weight: 700; }
  .tag { padding: 3px 8px; border-radius: 99px; font-size: 11px; font-weight: 700; }
  .t-wait { background: #78350f; color: #fde68a; }
  .t-done { background: #14532d; color: #86efac; }
  .t-bad { background: #7f1d1d; color: #fca5a5; }
  .flash { padding: 12px 14px; border-radius: 10px; margin-bottom: 14px; font-weight: 600; font-size: 13.5px; }
  .flash-success { background: #14532d; color: #bbf7d0; border: 1px solid #22c55e; }
  .flash-error { background: #7f1d1d; color: #fecaca; border: 1px solid #ef4444; }
  .link-cell { max-width: 170px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .qr-wrap { background: #fff; border-radius: 12px; padding: 14px; text-align: center; color: #0f172a; margin-bottom: 14px; }
  .qr-wrap img { max-width: 220px; width: 100%; border-radius: 8px; }
  .bank-info { background: #0f172a; border-radius: 10px; padding: 12px; font-size: 13.5px; line-height: 1.85; margin-bottom: 14px; border: 1px solid #1e293b; }
  .bank-info b { color: #38bdf8; }
  .copy-btn {
    background: #1e293b; color: #38bdf8; border: 1px solid #334155; border-radius: 6px;
    padding: 2px 8px; font-size: 11.5px; font-weight: 700; cursor: pointer; margin-left: 6px;
  }
  .copy-btn:hover { background: #2563eb; color: #fff; }
</style>
</head>
<body>
<header>
  <div class="brand-wrap">
    <a class="brand" href="/">TANGTUONGTAC</a>
    <span class="badge-247">AUTO 24/7</span>
  </div>
  <nav>
    <a href="/#order-section" class="{{ 'active' if active_nav == 'home' else '' }}">Đơn hàng mới</a>
    <a href="/pricing" class="{{ 'active' if active_nav == 'pricing' else '' }}">Dịch vụ</a>
    <a href="/deposit" class="{{ 'active' if active_nav == 'deposit' else '' }}">Nạp tiền</a>
    <a href="/chat" class="{{ 'active' if active_nav == 'chat' else '' }}">
      Chat{% if unread_chat > 0 %}<span class="badge-cnt">{{ unread_chat }}</span>{% endif %}
    </a>
    <a href="/cashflow" class="{{ 'active' if active_nav == 'cashflow' else '' }}">Dòng tiền</a>
    {% if user %}
      <span class="wallet">Ví: {{ "{:,}".format(user.balance) }}đ</span>
      {% if user.is_admin %}
        <a href="/admin" class="{{ 'active' if active_nav == 'admin' else '' }}">Quản trị</a>
      {% endif %}
    {% else %}
      <a href="/login" class="{{ 'active' if active_nav == 'login' else '' }}">Đăng nhập</a>
    {% endif %}
    <button type="button" class="menu-btn" onclick="toggleDrawer(true)" aria-label="Menu">☰</button>
  </nav>
</header>

<div id="drawerBackdrop" class="drawer-backdrop" onclick="toggleDrawer(false)"></div>
<aside id="sideDrawer" class="drawer" aria-label="Menu điều hướng">
  <div class="drawer-profile">
    {% if user %}
      <div class="drawer-top">
        <div style="display:flex;align-items:center;gap:10px;">
          <div class="avatar">{{ user.username[:2].upper() }}</div>
          <div>
            <div style="font-weight:800;font-size:15px;color:#f8fafc;">{{ user.username }}</div>
            <div style="font-size:12px;color:#34d399;">● {{ 'Quản trị viên' if user.is_admin else 'Thành viên' }}</div>
          </div>
        </div>
        <div style="display:flex;gap:6px;">
          <a href="/account" title="Thông tin & Đổi mật khẩu" style="color:#cbd5e1;text-decoration:none;background:#1e293b;padding:6px 8px;border-radius:8px;font-size:13px;">⚙</a>
          <a href="/logout" title="Đăng xuất" style="color:#fca5a5;text-decoration:none;background:#1e293b;padding:6px 8px;border-radius:8px;font-size:13px;">⎋</a>
        </div>
      </div>
      {% if user.phone %}
        <div style="font-size:12px;color:#94a3b8;margin-top:8px;">SĐT: <b style="color:#e2e8f0;">{{ user.phone }}</b></div>
      {% endif %}
      <div style="font-size:11px;color:#94a3b8;margin-top:10px;letter-spacing:0.4px;">SỐ DƯ</div>
      <div class="drawer-bal">{{ "{:,}".format(user.balance) }} đ</div>
    {% else %}
      <div style="font-weight:800;font-size:15px;margin-bottom:6px;">Chào mừng đến TANGTUONGTAC</div>
      <div style="font-size:12.5px;color:#94a3b8;margin-bottom:10px;">Đăng nhập để quản lý số dư, đơn hàng và dòng tiền.</div>
      <a href="/login" class="btn btn-primary">Đăng nhập / Đăng ký</a>
    {% endif %}
  </div>

  <a href="/#order-section" onclick="toggleDrawer(false)" class="drawer-link {{ 'active' if active_nav == 'home' else '' }}">+ Đơn hàng mới</a>
  <a href="/#orders-history" onclick="toggleDrawer(false)" class="drawer-link">🧾 Đơn hàng đã mua</a>
  <a href="/deposit" class="drawer-link {{ 'active' if active_nav == 'deposit' else '' }}">💳 Nạp tiền</a>
  <a href="/chat" class="drawer-link {{ 'active' if active_nav == 'chat' else '' }}">
    💬 Chat trực tiếp{% if unread_chat > 0 %}<span class="badge-cnt">{{ unread_chat }}</span>{% endif %}
  </a>
  <a href="/#notes-box" onclick="toggleDrawer(false)" class="drawer-link">🛡 Hỗ trợ và Bảo hành</a>
  <a href="/cashflow" class="drawer-link {{ 'active' if active_nav == 'cashflow' else '' }}">⇄ Dòng tiền</a>
  <a href="/pricing" class="drawer-link {{ 'active' if active_nav == 'pricing' else '' }}">⊞ Dịch vụ</a>

  <hr class="drawer-hr">
  <a href="/account" class="drawer-link {{ 'active' if active_nav == 'account' else '' }}">🔑 Thông tin & Đổi mật khẩu</a>
  {% if user and user.is_admin %}
    <a href="/admin" class="drawer-link {{ 'active' if active_nav == 'admin' else '' }}">🛠 Quản trị hệ thống</a>
  {% endif %}
  <a href="{{ zalo_link }}" target="_blank" rel="noopener" class="drawer-link">🤝 Tiếp thị liên kết</a>
  <a href="/health" target="_blank" rel="noopener" class="drawer-link">&lt;/&gt; Trạng thái API</a>
  <a href="{{ telegram_link }}" target="_blank" rel="noopener" class="drawer-link">⑂ Cộng đồng / Cập nhật</a>
  <a href="/pricing" class="drawer-link">▤ Bảng giá & Lưu ý</a>
</aside>

<div class="wrap">
  <div class="top-bar">
    <div class="top-bar-msg">🔔 {{ notice }}</div>
    <div class="social-pills">
      <a class="pill pill-zalo" href="{{ zalo_link }}" target="_blank" rel="noopener">Zalo hỗ trợ</a>
      <a class="pill pill-tg" href="{{ telegram_link }}" target="_blank" rel="noopener">Telegram</a>
    </div>
  </div>
  {% if using_fallback_sqlite and user and user.is_admin %}
    <div class="warn-banner">⚠️ Cảnh báo: Hệ thống đang chạy SQLite dự phòng (chưa cấu hình PostgreSQL hợp lệ). Dữ liệu có thể mất khi restart.</div>
  {% endif %}
  {% with messages = get_flashed_messages(with_categories=true) %}
    {% if messages %}
      {% for cat, msg in messages %}
        <div class="flash flash-{{ cat }}">{{ msg }}</div>
      {% endfor %}
    {% endif %}
  {% endwith %}
  {{ content | safe }}
</div>
<script>
  function toggleDrawer(open) {
    document.getElementById('sideDrawer').classList.toggle('open', open);
    document.getElementById('drawerBackdrop').classList.toggle('open', open);
    document.body.style.overflow = open ? 'hidden' : '';
  }
  function copyText(txt, btn) {
    if (!navigator.clipboard) return;
    navigator.clipboard.writeText(txt).then(() => {
      const old = btn.textContent;
      btn.textContent = 'Đã copy';
      setTimeout(() => btn.textContent = old, 1400);
    });
  }
</script>
</body>
</html>
"""


def render_page(content, user=None, active_nav=""):
    return render_template_string(
        BASE_HTML,
        content=content,
        user=user,
        unread_chat=unread_chat_count(user),
        active_nav=active_nav,
        notice=get_setting("system_notice"),
        zalo_link=get_setting("zalo_link", "https://zalo.me"),
        telegram_link=get_setting("telegram_link", "https://t.me"),
        using_fallback_sqlite=using_fallback_sqlite,
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ensure_admin_account()
        mode = request.form.get("mode")
        identifier = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "").strip()
        phone = request.form.get("phone", "").strip()
        remember = request.form.get("remember") == "1"

        if not identifier or not password:
            flash("Nhập đầy đủ tài khoản và mật khẩu!", "error")
            return redirect(url_for("login"))

        clean_user = identifier.split("@", 1)[0] if "@" in identifier else identifier
        clean_user = "".join(ch for ch in clean_user if ch.isalnum() or ch == "_")
        if len(clean_user) < 3 or len(clean_user) > 40:
            flash("Tên tài khoản chỉ gồm chữ, số hoặc dấu gạch dưới (3-40 ký tự).", "error")
            return redirect(url_for("login"))

        if mode == "register":
            if User.query.filter_by(username=clean_user).first():
                flash("Tên tài khoản đã tồn tại!", "error")
                return redirect(url_for("login"))
            if len(password) < 6:
                flash("Mật khẩu phải có ít nhất 6 ký tự!", "error")
                return redirect(url_for("login"))
            u = User(
                username=clean_user,
                password_hash=generate_password_hash(password),
                phone=phone,
                balance=0,
            )
            db.session.add(u)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                flash("Tên tài khoản đã tồn tại!", "error")
                return redirect(url_for("login"))
            session.permanent = remember
            session["user_id"] = u.id
            flash("Đăng ký tài khoản thành công!", "success")
            return redirect(url_for("index"))

        u = User.query.filter_by(username=clean_user).first()
        if not u or not check_password_hash(u.password_hash, password):
            flash("Sai tài khoản hoặc mật khẩu!", "error")
            return redirect(url_for("login"))

        if clean_user == "admin" and not u.is_admin:
            u.is_admin = True
            db.session.commit()

        session.permanent = remember
        session["user_id"] = u.id
        flash("Đăng nhập thành công!", "success")
        return redirect(url_for("admin" if u.is_admin else "index"))

    body = """
    <div style="max-width:430px;margin:20px auto;" class="card">
      <h2 style="font-size:20px;margin-bottom:14px;">Đăng nhập thành viên</h2>
      <form method="POST">
        <label>Email hoặc tên đăng nhập</label>
        <input type="text" name="username" placeholder="username@example.com hoặc admin" required>

        <label>Số điện thoại (tùy chọn khi đăng ký)</label>
        <input type="text" name="phone" placeholder="09xxxxxxxx">

        <label>Mật khẩu</label>
        <div style="position:relative;margin-bottom:13px;">
          <input type="password" id="loginPass" name="password" placeholder="••••••••" style="margin-bottom:0;padding-right:42px;" required>
          <button type="button" onclick="togglePass()" title="Hiện/ẩn mật khẩu"
            style="position:absolute;right:8px;top:50%;transform:translateY(-50%);background:#1e293b;color:#cbd5e1;border:1px solid #334155;border-radius:6px;padding:4px 8px;cursor:pointer;font-size:12px;">
            👁
          </button>
        </div>

        <label style="display:flex;align-items:center;gap:8px;cursor:pointer;color:#cbd5e1;font-weight:500;margin-bottom:16px;">
          <input type="checkbox" name="remember" value="1" checked style="width:auto;margin:0;">
          <span>Duy trì đăng nhập lâu dài</span>
        </label>

        <button type="submit" name="mode" value="login" class="btn btn-primary" style="background:#38bdf8;color:#082f49;margin-bottom:10px;">
          → Đăng nhập
        </button>
        <button type="submit" name="mode" value="register" class="btn" style="background:#1e293b;color:#f8fafc;border:1px solid #334155;">
          + Đăng ký
        </button>
      </form>
    </div>
    <script>
      function togglePass() {
        const inp = document.getElementById('loginPass');
        inp.type = inp.type === 'password' ? 'text' : 'password';
      }
    </script>
    """
    return render_page(body, user=current_user(), active_nav="login")


@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    user = current_user()
    if request.method == "POST":
        form_type = request.form.get("form_type", "profile")
        if form_type == "profile":
            user.phone = request.form.get("phone", "").strip()
            user.note = request.form.get("note", "").strip()
            db.session.commit()
            flash("Đã cập nhật thông tin liên hệ!", "success")
        elif form_type == "password":
            old_pass = request.form.get("old_password", "").strip()
            new_pass = request.form.get("new_password", "").strip()
            if not check_password_hash(user.password_hash, old_pass):
                flash("Mật khẩu hiện tại không đúng!", "error")
            elif len(new_pass) < 6:
                flash("Mật khẩu mới phải có ít nhất 6 ký tự!", "error")
            else:
                user.password_hash = generate_password_hash(new_pass)
                db.session.commit()
                flash("Đã đổi mật khẩu thành công!", "success")
        return redirect(url_for("account"))

    body = render_template_string(
        """
        <div style="max-width:460px;margin:16px auto;">
          <div class="card">
            <h2>Thông tin tài khoản ({{ user.username }})</h2>
            <p class="sub">Cập nhật số điện thoại và thông tin liên hệ của bạn.</p>
            <form method="POST">
              <input type="hidden" name="form_type" value="profile">
              <label>Số điện thoại</label>
              <input type="text" name="phone" value="{{ user.phone or '' }}" placeholder="09xxxxxxxx">
              <label>Ghi chú / Thông tin thêm</label>
              <input type="text" name="note" value="{{ user.note or '' }}" placeholder="Tên Zalo, kênh bán hàng...">
              <button type="submit" class="btn btn-primary">Lưu thông tin</button>
            </form>
          </div>

          <div class="card">
            <h2>Đổi mật khẩu</h2>
            <p class="sub">Nên dùng mật khẩu mạnh từ 6 ký tự trở lên.</p>
            <form method="POST">
              <input type="hidden" name="form_type" value="password">
              <label>Mật khẩu hiện tại</label>
              <input type="password" name="old_password" required>
              <label>Mật khẩu mới</label>
              <input type="password" name="new_password" minlength="6" required>
              <button type="submit" class="btn btn-primary">Cập nhật mật khẩu</button>
            </form>
          </div>
        </div>
        """,
        user=user,
    )
    return render_page(body, user=user, active_nav="account")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/chat", methods=["GET", "POST"])
@login_required
def chat():
    user = current_user()
    selected_uid = request.args.get("user_id", type=int)

    if user.is_admin:
        customers = User.query.filter(User.id != user.id).order_by(User.id.desc()).all()
        if not selected_uid and customers:
            selected_uid = customers[0].id
        target_user = db.session.get(User, selected_uid) if selected_uid else None

        if request.method == "POST" and target_user:
            text_msg = request.form.get("message", "").strip()
            if text_msg:
                db.session.add(
                    ChatMessage(
                        user_id=target_user.id,
                        sender_role="admin",
                        body=text_msg,
                        is_read_by_admin=True,
                        is_read_by_user=False,
                    )
                )
                db.session.commit()
            return redirect(url_for("chat", user_id=target_user.id))

        messages = []
        if target_user:
            ChatMessage.query.filter_by(user_id=target_user.id, sender_role="user", is_read_by_admin=False).update(
                {"is_read_by_admin": True}, synchronize_session=False
            )
            db.session.commit()
            messages = ChatMessage.query.filter_by(user_id=target_user.id).order_by(ChatMessage.id.asc()).all()

        cust_rows = []
        for c in customers:
            unread = ChatMessage.query.filter_by(user_id=c.id, sender_role="user", is_read_by_admin=False).count()
            cust_rows.append({
                "id": c.id,
                "username": c.username,
                "unread": unread,
                "active": bool(target_user and c.id == target_user.id),
            })

        body = render_template_string(
            """
            <div class="card">
              <h2>Chat trực tiếp với khách hàng</h2>
              <p class="sub">Trao đổi trực tiếp trên web, không cần chuyển ứng dụng.</p>
              <div class="chat-layout">
                <div>
                  <div class="sub" style="margin-bottom:8px;">Danh sách tài khoản</div>
                  {% for c in cust_rows %}
                    <a class="drawer-link {{ 'active' if c.active else '' }}" href="/chat?user_id={{ c.id }}">
                      💬 <b>{{ c.username }}</b>
                      {% if c.unread > 0 %}<span class="badge-cnt">{{ c.unread }}</span>{% endif %}
                    </a>
                  {% else %}
                    <div style="color:#94a3b8;font-size:13px;">Chưa có khách hàng.</div>
                  {% endfor %}
                </div>
                <div>
                  {% if target_user %}
                    <div style="font-size:13.5px;margin-bottom:10px;color:#94a3b8;">
                      Đang chat với: <b style="color:#f8fafc;">{{ target_user.username }}</b>
                      {% if target_user.phone %}• SĐT: <b style="color:#38bdf8;">{{ target_user.phone }}</b>{% endif %}
                      • Ví: <b style="color:#34d399;">{{ "{:,}".format(target_user.balance) }}đ</b>
                    </div>
                    <div class="chat-box" id="chatBox">
                      {% for m in messages %}
                        <div class="msg-row {{ 'msg-me' if m.sender_role == 'admin' else 'msg-other' }}">
                          <div>{{ m.body }}</div>
                          <div class="msg-meta">{{ 'Admin' if m.sender_role == 'admin' else target_user.username }} • {{ m.created_at }}</div>
                        </div>
                      {% else %}
                        <div style="color:#94a3b8;text-align:center;padding:24px;">Chưa có tin nhắn nào với khách này.</div>
                      {% endfor %}
                    </div>
                    <form method="POST" style="display:flex;gap:8px;align-items:center;">
                      <input type="text" name="message" placeholder="Nhập tin nhắn trả lời khách..." style="margin-bottom:0;" required>
                      <button type="submit" class="btn btn-primary" style="width:auto;padding:10px 18px;">Gửi</button>
                    </form>
                  {% else %}
                    <div style="color:#94a3b8;padding:20px;">Chọn một tài khoản bên trái để bắt đầu chat.</div>
                  {% endif %}
                </div>
              </div>
            </div>
            <script>
              const cb = document.getElementById('chatBox');
              if (cb) cb.scrollTop = cb.scrollHeight;
            </script>
            """,
            cust_rows=cust_rows,
            target_user=target_user,
            messages=messages,
        )
        return render_page(body, user=user, active_nav="chat")

    if request.method == "POST":
        text_msg = request.form.get("message", "").strip()
        if text_msg:
            db.session.add(
                ChatMessage(
                    user_id=user.id,
                    sender_role="user",
                    body=text_msg,
                    is_read_by_admin=False,
                    is_read_by_user=True,
                )
            )
            db.session.commit()
        return redirect(url_for("chat"))

    ChatMessage.query.filter_by(user_id=user.id, sender_role="admin", is_read_by_user=False).update(
        {"is_read_by_user": True}, synchronize_session=False
    )
    db.session.commit()
    messages = ChatMessage.query.filter_by(user_id=user.id).order_by(ChatMessage.id.asc()).all()

    body = render_template_string(
        """
        <div style="max-width:760px;margin:12px auto;" class="card">
          <h2>Chat trực tiếp với Admin</h2>
          <p class="sub">Hỗ trợ đơn hàng, nạp tiền và tư vấn gói dịch vụ trực tiếp tại đây.</p>
          <div class="chat-box" id="chatBox">
            {% for m in messages %}
              <div class="msg-row {{ 'msg-me' if m.sender_role == 'user' else 'msg-other' }}">
                <div>{{ m.body }}</div>
                <div class="msg-meta">{{ 'Bạn' if m.sender_role == 'user' else 'Admin hỗ trợ' }} • {{ m.created_at }}</div>
              </div>
            {% else %}
              <div style="color:#94a3b8;text-align:center;padding:24px;">Gửi tin nhắn để chat trực tiếp với Admin ngay trên web.</div>
            {% endfor %}
          </div>
          <form method="POST" style="display:flex;gap:8px;align-items:center;">
            <input type="text" name="message" placeholder="Nhập nội dung cần hỗ trợ..." style="margin-bottom:0;" required>
            <button type="submit" class="btn btn-primary" style="width:auto;padding:10px 18px;">Gửi</button>
          </form>
        </div>
        <script>
          const cb = document.getElementById('chatBox');
          if (cb) cb.scrollTop = cb.scrollHeight;
        </script>
        """,
        messages=messages,
    )
    return render_page(body, user=user, active_nav="chat")


@app.route("/cashflow")
@login_required
def cashflow():
    user = current_user()
    flows = Cashflow.query.filter_by(user_id=user.id).order_by(Cashflow.id.desc()).limit(50).all()
    rows = "".join(
        f"""
        <tr>
          <td>#{f.id}</td>
          <td style="color:{'#34d399' if f.delta >= 0 else '#f87171'};font-weight:700;">
            {'+' if f.delta >= 0 else ''}{f.delta:,}đ
          </td>
          <td><b>{f.balance_after:,}đ</b></td>
          <td>{f.reason}</td>
          <td>{f.created_at}</td>
        </tr>
        """
        for f in flows
    ) or '<tr><td colspan="5" style="text-align:center;color:#94a3b8;padding:20px;">Chưa có biến động dòng tiền</td></tr>'

    body = f"""
    <div class="card">
      <h2>Dòng tiền biến động số dư</h2>
      <p class="sub">50 giao dịch cộng/trừ ví gần nhất của tài khoản <b>{user.username}</b>.</p>
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>Mã</th>
              <th>Biến động</th>
              <th>Số dư sau</th>
              <th>Nội dung</th>
              <th>Thời gian</th>
            </tr>
          </thead>
          <tbody>{rows}</tbody>
        </table>
      </div>
    </div>
    """
    return render_page(body, user=user, active_nav="cashflow")


@app.route("/pricing")
def pricing():
    platform = request.args.get("platform", "All")
    if platform in SUPPORTED_PLATFORMS:
        services = Service.query.filter_by(platform=platform, active=True).order_by(Service.id.asc()).all()
    else:
        platform = "All"
        services = Service.query.filter_by(active=True).order_by(Service.platform.asc(), Service.id.asc()).all()

    tabs_html = "".join(
        f'<a class="tab-btn {"active" if p == platform else ""}" href="/pricing?platform={p}">{"Tất cả" if p == "All" else p}</a>'
        for p in ["All"] + SUPPORTED_PLATFORMS
    )
    rows_html = "".join(
        f"""
        <tr>
          <td><b>[{s.platform}]</b> {s.name}<br><span style="font-size:12px;color:#94a3b8;">{s.note or ''}</span></td>
          <td><b>{s.price_per_unit:,}đ</b></td>
          <td>{s.min_qty:,} – {s.max_qty:,}</td>
          <td><a class="btn btn-sm btn-primary" href="/?platform={s.platform}&service_id={s.id}#order-section">Đặt ngay</a></td>
        </tr>
        """
        for s in services
    )
    body = f"""
    <div class="card">
      <h2>Danh sách dịch vụ & Bảng giá</h2>
      <p class="sub">Đơn giá tính trên 1 đơn vị. Bấm Đặt ngay để chuyển sang form với gói đã chọn.</p>
      <div class="tabs">{tabs_html}</div>
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>Gói dịch vụ</th>
              <th>Giá / 1</th>
              <th>Min – Max</th>
              <th></th>
            </tr>
          </thead>
          <tbody>{rows_html}</tbody>
        </table>
      </div>
    </div>
    """
    return render_page(body, user=current_user(), active_nav="pricing")


@app.route("/deposit", methods=["GET", "POST"])
@login_required
def deposit():
    user = current_user()
    bank_id = get_setting("bank_id", "MB")
    account_no = get_setting("account_no", "0987654321")
    account_name = get_setting("account_name", "NGUYEN HUU PHAT")

    if request.method == "POST":
        try:
            amount = int(request.form.get("amount", 0))
        except ValueError:
            amount = 0
        if amount < 10000:
            flash("Số tiền nạp tối thiểu là 10.000đ!", "error")
            return redirect(url_for("deposit"))

        suffix = datetime.now(VN_TZ).strftime("%m%d%H%M%S")
        code = f"NAP{user.username.upper()}{suffix}"
        dep = Deposit(user_id=user.id, amount=amount, transfer_code=code, method="VietQR", status="Chờ duyệt")
        db.session.add(dep)
        db.session.commit()
        flash(f"Đã tạo lệnh nạp {amount:,}đ. Chuyển khoản đúng nội dung {code}.", "success")
        return redirect(url_for("deposit", dep_id=dep.id))

    active_dep = None
    dep_id = request.args.get("dep_id", type=int)
    if dep_id:
        active_dep = Deposit.query.filter_by(id=dep_id, user_id=user.id).first()
    if not active_dep:
        active_dep = Deposit.query.filter_by(user_id=user.id, status="Chờ duyệt").order_by(Deposit.id.desc()).first()

    qr_url = ""
    if active_dep:
        qr_url = (
            f"https://img.vietqr.io/image/{bank_id}-{account_no}-compact2.png"
            f"?amount={active_dep.amount}&addInfo={quote(active_dep.transfer_code)}&accountName={quote(account_name)}"
        )

    history = Deposit.query.filter_by(user_id=user.id).order_by(Deposit.id.desc()).limit(20).all()

    body = render_template_string(
        """
        <div class="grid-2">
          <div class="card">
            <h2>Nạp tiền VietQR</h2>
            <p class="sub">Quét mã QR hoặc chuyển khoản đúng nội dung để cộng tiền tự động.</p>
            <form method="POST">
              <label>Số tiền muốn nạp (VNĐ - tối thiểu 10.000đ)</label>
              <input type="number" name="amount" value="50000" min="10000" step="5000" required>
              <button type="submit" class="btn btn-primary">Tạo mã QR chuyển khoản</button>
            </form>

            {% if active_dep %}
              <hr style="border-color:#1f2937;margin:18px 0;">
              <div class="qr-wrap">
                <img src="{{ qr_url }}" alt="VietQR">
                <p style="font-size:12px;margin-top:6px;font-weight:700;">Quét bằng ứng dụng ngân hàng</p>
              </div>
              <div class="bank-info">
                <div>Ngân hàng: <b>{{ bank_id }}</b></div>
                <div>Số tài khoản: <b>{{ account_no }}</b> <button type="button" class="copy-btn" onclick="copyText('{{ account_no }}', this)">Copy</button></div>
                <div>Chủ tài khoản: <b>{{ account_name }}</b></div>
                <div>Số tiền: <b>{{ "{:,}".format(active_dep.amount) }}đ</b></div>
                <div>Nội dung CK: <b style="color:#facc15;">{{ active_dep.transfer_code }}</b> <button type="button" class="copy-btn" onclick="copyText('{{ active_dep.transfer_code }}', this)">Copy</button></div>
              </div>
            {% endif %}
          </div>

          <div class="card">
            <h2>Lịch sử nạp tiền</h2>
            <p class="sub">20 giao dịch nạp gần nhất của tài khoản.</p>
            <div style="overflow-x:auto;">
              <table>
                <thead>
                  <tr>
                    <th>Mã</th>
                    <th>Số tiền</th>
                    <th>Nội dung CK</th>
                    <th>Trạng thái</th>
                    <th>Thời gian</th>
                  </tr>
                </thead>
                <tbody>
                  {% for d in history %}
                    <tr>
                      <td>#{{ d.id }}</td>
                      <td><b>{{ "{:,}".format(d.amount) }}đ</b></td>
                      <td><a href="/deposit?dep_id={{ d.id }}" style="color:#38bdf8;">{{ d.transfer_code }}</a></td>
                      <td>
                        {% if d.status == 'Đã duyệt' %}
                          <span class="tag t-done">Đã duyệt</span>
                        {% elif d.status == 'Từ chối' %}
                          <span class="tag t-bad">Từ chối</span>
                        {% else %}
                          <span class="tag t-wait">Chờ duyệt</span>
                        {% endif %}
                      </td>
                      <td>{{ d.created_at }}</td>
                    </tr>
                  {% else %}
                    <tr><td colspan="5" style="text-align:center;color:#94a3b8;padding:20px;">Chưa có giao dịch nạp nào</td></tr>
                  {% endfor %}
                </tbody>
              </table>
            </div>
          </div>
        </div>
        """,
        active_dep=active_dep,
        qr_url=qr_url,
        bank_id=bank_id,
        account_no=account_no,
        account_name=account_name,
        history=history,
    )
    return render_page(body, user=user, active_nav="deposit")


def _extract_webhook_token():
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith(("apikey ", "bearer ")):
        return auth.split(" ", 1)[1].strip()
    return (request.headers.get("X-Webhook-Token") or request.args.get("token") or "").strip()


@app.route("/api/webhook/deposit", methods=["POST"])
def webhook_deposit():
    token = _extract_webhook_token()
    secret = get_webhook_secret()
    if not token or not hmac.compare_digest(token, secret):
        return jsonify({"ok": False, "error": "unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    content = str(
        data.get("content")
        or data.get("description")
        or data.get("transferContent")
        or ""
    ).upper()
    try:
        amount = int(float(data.get("amount") or data.get("transferAmount") or 0))
    except (TypeError, ValueError):
        amount = 0

    tx_ref = str(
        data.get("id")
        or data.get("referenceCode")
        or data.get("code")
        or ""
    ).strip() or None

    if amount <= 0 or not content:
        return jsonify({"ok": False, "error": "invalid_payload"}), 400

    if tx_ref and Deposit.query.filter_by(tx_ref=tx_ref).first():
        return jsonify({"ok": True, "duplicate": True, "tx_ref": tx_ref}), 200

    pending_deposits = Deposit.query.filter_by(status="Chờ duyệt").order_by(Deposit.id.asc()).all()
    matched = None
    for d in pending_deposits:
        if d.transfer_code.upper() in content and amount >= d.amount:
            matched = d
            break

    if not matched:
        return jsonify({"ok": False, "error": "no_matching_pending_deposit"}), 404

    credit_amount = matched.amount
    try:
        claimed = (
            Deposit.query.filter(Deposit.id == matched.id, Deposit.status == "Chờ duyệt")
            .update({"status": "Đã duyệt", "method": "AutoWebhook", "tx_ref": tx_ref}, synchronize_session=False)
        )
        if claimed == 0:
            db.session.rollback()
            return jsonify({"ok": True, "already_processed": True, "deposit_id": matched.id}), 200

        User.query.filter_by(id=matched.user_id).update(
            {User.balance: User.balance + credit_amount},
            synchronize_session=False,
        )
        log_cashflow(matched.user_id, credit_amount, f"Nạp tự động VietQR #{matched.id} ({matched.transfer_code})")
        u = db.session.get(User, matched.user_id)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"ok": True, "duplicate": True}), 200

    return jsonify({"ok": True, "deposit_id": matched.id, "credited": credit_amount, "user": u.username if u else ""}), 200


@app.route("/", methods=["GET", "POST"])
def index():
    user = current_user()
    selected_platform = request.args.get("platform", "All")
    if selected_platform not in ["All"] + SUPPORTED_PLATFORMS:
        selected_platform = "All"

    preselect_service_id = request.args.get("service_id", type=int)

    if selected_platform == "All":
        services = Service.query.filter_by(active=True).order_by(Service.platform.asc(), Service.id.asc()).all()
    else:
        services = Service.query.filter_by(platform=selected_platform, active=True).order_by(Service.id.asc()).all()

    if request.method == "POST":
        if not user:
            flash("Vui lòng đăng nhập trước khi đặt đơn!", "error")
            return redirect(url_for("login"))

        try:
            service_id = int(request.form.get("service_id", 0))
            quantity = int(request.form.get("quantity", 0))
        except ValueError:
            flash("Dữ liệu dịch vụ hoặc số lượng không hợp lệ!", "error")
            return redirect(url_for("index", platform=selected_platform))

        target_link = request.form.get("target_link", "").strip()

        srv = Service.query.filter_by(id=service_id, active=True).first()
        if not srv:
            flash("Gói dịch vụ không hợp lệ!", "error")
            return redirect(url_for("index", platform=selected_platform))

        if not target_link.startswith(("http://", "https://")):
            flash("Link mục tiêu phải bắt đầu bằng http:// hoặc https://", "error")
            return redirect(url_for("index", platform=selected_platform))

        if quantity < srv.min_qty or quantity > srv.max_qty:
            flash(f"Số lượng phải từ {srv.min_qty} đến {srv.max_qty}!", "error")
            return redirect(url_for("index", platform=selected_platform))

        total_price = quantity * srv.price_per_unit
        profit = (srv.price_per_unit - srv.cost_per_unit) * quantity

        deducted = (
            User.query.filter(User.id == user.id, User.balance >= total_price)
            .update({User.balance: User.balance - total_price}, synchronize_session=False)
        )
        if deducted == 0:
            db.session.rollback()
            fresh_u = db.session.get(User, user.id)
            cur_bal = fresh_u.balance if fresh_u else 0
            flash(f"Số dư không đủ! Cần {total_price:,}đ, hiện có {cur_bal:,}đ.", "error")
            return redirect(url_for("deposit"))

        order = Order(
            user_id=user.id,
            service_id=srv.id,
            target_link=target_link,
            quantity=quantity,
            total_price=total_price,
            profit=profit,
            status="Đang xử lý",
        )
        db.session.add(order)
        db.session.flush()
        log_cashflow(user.id, -total_price, f"Đặt đơn #{order.id} — {srv.name} (SL {quantity})")

        if smm_provider_configured(srv):
            try:
                order.provider_order_id = smm_create_order(srv, target_link, quantity)
                db.session.commit()
                flash(f"Tạo đơn #{order.id} (Mã NCC #{order.provider_order_id}) thành công!", "success")
            except Exception as exc:
                order.status = "Đã hủy"
                User.query.filter_by(id=user.id).update(
                    {User.balance: User.balance + total_price},
                    synchronize_session=False,
                )
                log_cashflow(user.id, total_price, f"Hoàn tiền đơn lỗi #{order.id} ({exc})")
                db.session.commit()
                flash(f"Lỗi gửi đơn tới nhà cung cấp ({exc}). Đã tự hoàn {total_price:,}đ vào ví.", "error")
        else:
            db.session.commit()
            flash(f"Tạo đơn #{order.id} thành công! Đã trừ {total_price:,}đ.", "success")

        return redirect(url_for("index", platform=selected_platform))

    orders = []
    stats_html = ""
    user_balance = 0
    if user:
        db.session.refresh(user)
        user_balance = user.balance
        orders = Order.query.filter_by(user_id=user.id).order_by(Order.id.desc()).limit(25).all()
        all_u_orders = Order.query.filter_by(user_id=user.id).all()
        total_orders = len(all_u_orders)
        running_orders = sum(1 for o in all_u_orders if o.status == "Đang xử lý")
        total_spent = sum(o.total_price for o in all_u_orders if o.status != "Đã hủy")
        stats_html = f"""
        <div class="stats">
          <div class="stat"><span>Số dư hiện tại</span><b>{user.balance:,}đ</b></div>
          <div class="stat"><span>Tổng đơn đã tạo</span><b>{total_orders}</b></div>
          <div class="stat"><span>Đơn đang xử lý</span><b>{running_orders}</b></div>
          <div class="stat"><span>Tổng chi tiêu</span><b>{total_spent:,}đ</b></div>
        </div>
        """

    platform_cards = [
        f"""
        <a class="plat-card {'active' if selected_platform == 'All' else ''}" href="/?platform=All#order-section">
          <div class="plat-icon" style="background:#334155;">★</div>
          <div class="plat-name">Tất cả</div>
          <div class="plat-desc">Mọi nền tảng</div>
        </a>
        """
    ]
    for p in SUPPORTED_PLATFORMS:
        meta = PLATFORM_META[p]
        border_css = f"border:1px solid {meta['border']};" if meta.get("border") else ""
        active_cls = "active" if selected_platform == p else ""
        platform_cards.append(
            f"""
            <a class="plat-card {active_cls}" href="/?platform={p}#order-section">
              <div class="plat-icon" style="background:{meta['bg']};{border_css}">{meta['icon']}</div>
              <div class="plat-name">{p}</div>
              <div class="plat-desc">{meta['desc']}</div>
            </a>
            """
        )
    platform_grid_html = "".join(platform_cards)

    body = render_template_string(
        """
        {{ stats_html | safe }}
        <div class="main-split">
          <div>
            <div class="card" id="order-section">
              <h2>Chọn nền tảng dịch vụ</h2>
              <p class="sub">Bấm vào từng nền tảng để lọc nhanh gói tương tác phù hợp.</p>
              <div class="platform-grid">{{ platform_grid_html | safe }}</div>

              <h2 style="margin-top:8px;">Tạo đơn mới</h2>
              <p class="sub">Kiểm tra kỹ link công khai và số lượng trước khi thanh toán.</p>
              <form method="POST" id="orderForm">
                <label>Gói dịch vụ</label>
                <select name="service_id" id="serviceSelect" required>
                  {% for s in services %}
                    <option value="{{ s.id }}" data-price="{{ s.price_per_unit }}" data-min="{{ s.min_qty }}" data-max="{{ s.max_qty }}" data-note="{{ s.note }}">
                      [{{ s.platform }}] {{ s.name }} — {{ s.price_per_unit }}đ/1
                    </option>
                  {% endfor %}
                </select>

                <p id="srvHint" style="font-size:12px;color:#94a3b8;margin-top:-6px;margin-bottom:12px;"></p>

                <label>Link bài viết / Video / Sản phẩm / Kênh</label>
                <input type="url" name="target_link" placeholder="https://..." required>

                <label>Số lượng</label>
                <input type="number" name="quantity" id="qtyInput" value="100" min="1" required>

                <div class="est-box">
                  <span>Thành tiền dự kiến</span>
                  <b id="totalEst">0đ</b>
                </div>
                <div id="balWarn" class="bal-warn"></div>

                <button type="submit" class="btn btn-primary">Thanh toán & Chạy đơn</button>
              </form>
            </div>

            <div class="card" id="orders-history">
              <h2>Đơn hàng đã mua</h2>
              <p class="sub">Theo dõi tiến độ và hoàn tiền tự động khi đơn đủ điều kiện hủy.</p>
              {% if not user %}
                <p style="color:#94a3b8;font-size:13.5px;">Vui lòng <a href="/login" style="color:#38bdf8;font-weight:700;">đăng nhập</a> để đặt đơn và xem lịch sử.</p>
              {% else %}
                <div style="overflow-x:auto;">
                  <table>
                    <thead>
                      <tr>
                        <th>ID</th>
                        <th>Dịch vụ</th>
                        <th>Link</th>
                        <th>SL</th>
                        <th>Giá</th>
                        <th>Trạng thái</th>
                        <th>Hủy</th>
                      </tr>
                    </thead>
                    <tbody>
                      {% for o in orders %}
                        <tr>
                          <td>#{{ o.id }}</td>
                          <td><b>[{{ o.service.platform }}]</b> {{ o.service.name }}</td>
                          <td class="link-cell"><a href="{{ o.target_link }}" target="_blank" style="color:#38bdf8;">{{ o.target_link }}</a></td>
                          <td>{{ o.quantity }}</td>
                          <td>{{ "{:,}".format(o.total_price) }}đ</td>
                          <td>
                            {% if o.status == 'Hoàn thành' %}
                              <span class="tag t-done">Hoàn thành</span>
                            {% elif o.status in ['Đã hủy', 'Hoàn một phần'] %}
                              <span class="tag t-bad">{{ o.status }}</span>
                            {% else %}
                              <span class="tag t-wait">Đang xử lý</span>
                            {% endif %}
                          </td>
                          <td>
                            {% if o.status == 'Đang xử lý' and not o.provider_order_id %}
                              <form method="POST" action="/order/{{ o.id }}/cancel" class="inline-form" onsubmit="return confirm('Hủy đơn #{{ o.id }} và hoàn tiền về ví?');">
                                <button type="submit" class="btn btn-sm btn-cancel">Hủy</button>
                              </form>
                            {% else %}
                              -
                            {% endif %}
                          </td>
                        </tr>
                      {% else %}
                        <tr><td colspan="7" style="text-align:center;color:#94a3b8;padding:20px;">Chưa có đơn hàng nào</td></tr>
                      {% endfor %}
                    </tbody>
                  </table>
                </div>
              {% endif %}
            </div>
          </div>

          <div>
            <div class="card" id="notes-box">
              <h2>Lưu ý sử dụng</h2>
              <p class="sub">Đọc nhanh trước khi lên đơn lớn.</p>
              <details class="note-box" open>
                <summary>Test trước cho chắc</summary>
                <p>Nên đặt thử số lượng nhỏ ở gói mới để kiểm tra tốc độ và độ ổn định trước khi chạy số lượng lớn.</p>
              </details>
              <details class="note-box">
                <summary>Link công khai & đúng định dạng</summary>
                <p>Đảm bảo bài viết, video, kênh hoặc gian hàng để ở chế độ công khai và không đổi link khi đơn đang chạy.</p>
              </details>
              <details class="note-box">
                <summary>Hủy đơn & hoàn tiền</summary>
                <p>Đơn chưa đẩy mã NCC có thể bấm Hủy để hoàn tiền ngay; đơn lỗi hoặc hoàn phần sẽ được xử lý theo trạng thái.</p>
              </details>
            </div>

            <div class="card" id="support-box">
              <h2>Liên hệ & Hỗ trợ</h2>
              <p class="sub">Chat trực tiếp trên web hoặc qua kênh liên hệ nhanh.</p>
              <a class="sup-card" href="/chat">
                <div class="sup-badge" style="background:#16a34a;">💬</div>
                <div class="sup-meta"><small>TRỰC TIẾP TRÊN WEB</small><b>Chat ngay với Admin</b></div>
              </a>
              <a class="sup-card" href="{{ messenger_link }}" target="_blank" rel="noopener">
                <div class="sup-badge" style="background:#1d4ed8;">m</div>
                <div class="sup-meta"><small>MESSENGER</small><b>Chat Messenger</b></div>
              </a>
              <a class="sup-card" href="{{ zalo_link }}" target="_blank" rel="noopener">
                <div class="sup-badge" style="background:#0284c7;">Z</div>
                <div class="sup-meta"><small>ZALO</small><b>{{ support_phone }}</b></div>
              </a>
              <a class="sup-card" href="{{ facebook_link }}" target="_blank" rel="noopener">
                <div class="sup-badge" style="background:#2563eb;">f</div>
                <div class="sup-meta"><small>FACEBOOK</small><b>Liên hệ admin</b></div>
              </a>
              <a class="sup-card" href="{{ telegram_link }}" target="_blank" rel="noopener">
                <div class="sup-badge" style="background:#0369a1;">✈</div>
                <div class="sup-meta"><small>TELEGRAM</small><b>Nhắn cho admin</b></div>
              </a>
            </div>
          </div>
        </div>

        <script>
          const sel = document.getElementById('serviceSelect');
          const qty = document.getElementById('qtyInput');
          const totalEst = document.getElementById('totalEst');
          const srvHint = document.getElementById('srvHint');
          const balWarn = document.getElementById('balWarn');
          const isLoggedIn = {{ 'true' if user else 'false' }};
          const userBalance = {{ user_balance }};

          function calc() {
            const opt = sel.options[sel.selectedIndex];
            if (!opt) {
              srvHint.textContent = '';
              totalEst.textContent = '0đ';
              balWarn.style.display = 'none';
              return;
            }
            const price = Number(opt.dataset.price || 0);
            const min = Number(opt.dataset.min || 1);
            const max = Number(opt.dataset.max || 100000);
            const note = opt.dataset.note || '';
            qty.min = min;
            qty.max = max;
            srvHint.textContent = `Min: ${min.toLocaleString('vi-VN')} | Max: ${max.toLocaleString('vi-VN')}${note ? ' | ' + note : ''}`;
            const n = Math.max(0, Number(qty.value || 0));
            const total = n * price;
            totalEst.textContent = total.toLocaleString('vi-VN') + 'đ';

            if (isLoggedIn && total > userBalance) {
              const need = total - userBalance;
              balWarn.style.display = 'block';
              balWarn.innerHTML = `Số dư hiện tại chưa đủ (thiếu ${need.toLocaleString('vi-VN')}đ). <a href="/deposit" style="color:#38bdf8;font-weight:700;">Nạp thêm ngay</a>`;
            } else {
              balWarn.style.display = 'none';
            }
          }
          sel.addEventListener('change', calc);
          qty.addEventListener('input', calc);
          const preselect = {{ preselect_service_id or 'null' }};
          if (preselect) {
            const found = Array.from(sel.options).find(o => Number(o.value) === Number(preselect));
            if (found) sel.value = found.value;
          }
          calc();
        </script>
        """,
        stats_html=stats_html,
        platform_grid_html=platform_grid_html,
        services=services,
        orders=orders,
        user=user,
        user_balance=user_balance,
        preselect_service_id=preselect_service_id,
        messenger_link=get_setting("messenger_link", "https://m.me"),
        zalo_link=get_setting("zalo_link", "https://zalo.me"),
        facebook_link=get_setting("facebook_link", "https://facebook.com"),
        telegram_link=get_setting("telegram_link", "https://t.me"),
        support_phone=get_setting("support_phone", "0987654321"),
    )
    return render_page(body, user=user, active_nav="home")


@app.route("/order/<int:order_id>/cancel", methods=["POST"])
@login_required
def user_cancel_order(order_id):
    user = current_user()
    o = Order.query.filter_by(id=order_id, user_id=user.id).first_or_404()
    if o.status == "Đang xử lý" and not o.provider_order_id:
        o.status = "Đã hủy"
        User.query.filter_by(id=user.id).update({User.balance: User.balance + o.total_price}, synchronize_session=False)
        log_cashflow(user.id, o.total_price, f"Hủy đơn #{o.id} & hoàn tiền")
        db.session.commit()
        flash(f"Đã hủy đơn #{o.id} và hoàn {o.total_price:,}đ vào ví.", "success")
    else:
        flash("Đơn này không thể tự hủy.", "error")
    return redirect(url_for("index"))


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
    ensure_admin_account()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "topup":
            uname = request.form.get("username", "").strip().lower()
            try:
                amount = int(request.form.get("amount", 0))
            except ValueError:
                amount = 0
            u = User.query.filter_by(username=uname).first()
            if not u or amount <= 0:
                flash("Tài khoản hoặc số tiền nạp không hợp lệ!", "error")
            else:
                User.query.filter_by(id=u.id).update({User.balance: User.balance + amount}, synchronize_session=False)
                db.session.add(
                    Deposit(
                        user_id=u.id,
                        amount=amount,
                        transfer_code=f"MANUAL{u.id}{datetime.now(VN_TZ).strftime('%H%M%S')}",
                        method="Manual",
                        status="Đã duyệt",
                    )
                )
                log_cashflow(u.id, amount, "Admin cộng tiền thủ công")
                db.session.commit()
                flash(f"Đã cộng {amount:,}đ cho {u.username}.", "success")
        elif action == "edit_user":
            uid = request.form.get("user_id", type=int)
            u = db.session.get(User, uid) if uid else None
            if u:
                u.phone = request.form.get("phone", "").strip()
                u.note = request.form.get("note", "").strip()
                try:
                    new_bal = int(request.form.get("balance", u.balance))
                except ValueError:
                    new_bal = u.balance
                if new_bal != u.balance:
                    diff = new_bal - u.balance
                    u.balance = new_bal
                    log_cashflow(u.id, diff, f"Admin điều chỉnh số dư thành {new_bal:,}đ")
                new_pass = request.form.get("new_password", "").strip()
                if new_pass:
                    if len(new_pass) >= 6:
                        u.password_hash = generate_password_hash(new_pass)
                        flash(f"Đã cập nhật thông tin & mật khẩu cho {u.username}.", "success")
                    else:
                        flash("Mật khẩu mới phải từ 6 ký tự trở lên.", "error")
                        db.session.commit()
                        return redirect(url_for("admin"))
                else:
                    flash(f"Đã cập nhật thông tin cho {u.username}.", "success")
                db.session.commit()
        elif action == "edit_order_money":
            oid = request.form.get("order_id", type=int)
            o = db.session.get(Order, oid) if oid else None
            if o:
                try:
                    new_total = max(0, int(request.form.get("total_price", o.total_price)))
                    new_profit = int(request.form.get("profit", o.profit))
                except ValueError:
                    flash("Số tiền nhập không hợp lệ!", "error")
                    return redirect(url_for("admin"))
                o.total_price = new_total
                o.profit = new_profit
                db.session.commit()
                flash(f"Đã cập nhật tiền đơn #{o.id}: bán {new_total:,}đ, lãi {new_profit:,}đ.", "success")
        elif action == "add_service":
            platform = request.form.get("platform", "TikTok")
            if platform not in SUPPORTED_PLATFORMS:
                platform = "TikTok"
            name = request.form.get("name", "").strip()
            try:
                cost_per_unit = int(request.form.get("cost_per_unit", 0))
                price_per_unit = int(request.form.get("price_per_unit", 0))
                min_qty = int(request.form.get("min_qty", 10))
                max_qty = int(request.form.get("max_qty", 10000))
            except ValueError:
                cost_per_unit, price_per_unit, min_qty, max_qty = 0, 0, 10, 10000
            provider_service_id = request.form.get("provider_service_id", "").strip()
            note = request.form.get("note", "").strip()
            if name and price_per_unit > 0:
                db.session.add(
                    Service(
                        platform=platform,
                        name=name,
                        cost_per_unit=max(0, cost_per_unit),
                        price_per_unit=price_per_unit,
                        min_qty=max(1, min_qty),
                        max_qty=max(max(1, min_qty), max_qty),
                        provider_service_id=provider_service_id,
                        note=note,
                        active=True,
                    )
                )
                db.session.commit()
                flash(f"Đã thêm gói dịch vụ: {name}", "success")
            else:
                flash("Tên gói và đơn giá bán phải hợp lệ!", "error")
        elif action == "config":
            set_setting("bank_id", request.form.get("bank_id", "MB").strip().upper())
            set_setting("account_no", request.form.get("account_no", "").strip())
            set_setting("account_name", request.form.get("account_name", "").strip().upper())
            set_setting("messenger_link", request.form.get("messenger_link", "https://m.me").strip())
            set_setting("zalo_link", request.form.get("zalo_link", "https://zalo.me").strip())
            set_setting("facebook_link", request.form.get("facebook_link", "https://facebook.com").strip())
            set_setting("telegram_link", request.form.get("telegram_link", "https://t.me").strip())
            set_setting("support_phone", request.form.get("support_phone", "").strip())
            set_setting("system_notice", request.form.get("system_notice", "").strip())
            set_setting("webhook_secret", request.form.get("webhook_secret", "").strip())
            set_setting("smm_api_url", request.form.get("smm_api_url", "").strip())
            set_setting("smm_api_key", request.form.get("smm_api_key", "").strip())
            db.session.commit()
            flash("Đã lưu cấu hình hệ thống!", "success")
        return redirect(url_for("admin"))

    q = request.args.get("q", "").strip().lower()
    all_orders = Order.query.order_by(Order.id.desc()).all()
    all_deposits = Deposit.query.order_by(Deposit.id.desc()).limit(30).all()
    services = Service.query.order_by(Service.platform.asc(), Service.id.asc()).all()
    users = User.query.order_by(User.id.asc()).all()

    if q:
        filtered_orders = [
            o for o in all_orders
            if q in str(o.id)
            or q in (o.user.username or "").lower()
            or q in (o.target_link or "").lower()
            or q in (o.service.name or "").lower()
        ]
        filtered_users = [
            u for u in users
            if q in (u.username or "").lower()
            or q in (u.phone or "").lower()
            or q in (u.note or "").lower()
        ]
    else:
        filtered_orders = all_orders[:50]
        filtered_users = users

    completed_revenue = sum(o.total_price for o in all_orders if o.status == "Hoàn thành")
    estimated_profit = sum(o.profit for o in all_orders if o.status not in ["Đã hủy", "Hoàn một phần"])
    pending_orders = sum(1 for o in all_orders if o.status == "Đang xử lý")
    pending_deposits = sum(1 for d in all_deposits if d.status == "Chờ duyệt")

    platform_opts = "".join(f'<option value="{p}">{p}</option>' for p in SUPPORTED_PLATFORMS)

    body = render_template_string(
        """
        <div class="stats">
          <div class="stat"><span>Doanh thu hoàn thành</span><b>{{ "{:,}".format(completed_revenue) }}đ</b></div>
          <div class="stat"><span>Lợi nhuận ước tính</span><b>{{ "{:,}".format(estimated_profit) }}đ</b></div>
          <div class="stat"><span>Đơn chờ xử lý</span><b>{{ pending_orders }}</b></div>
          <div class="stat"><span>Nạp QR chờ duyệt</span><b>{{ pending_deposits }}</b></div>
        </div>

        <div class="card">
          <form method="GET" style="display:flex;gap:8px;align-items:center;margin-bottom:0;">
            <input type="text" name="q" value="{{ q }}" placeholder="Tìm nhanh theo username, SĐT, mã đơn, link..." style="margin-bottom:0;">
            <button type="submit" class="btn btn-primary" style="width:auto;padding:10px 16px;">Tìm</button>
            {% if q %}<a href="/admin" class="btn" style="width:auto;padding:10px 14px;background:#1e293b;color:#cbd5e1;">Xóa lọc</a>{% endif %}
          </form>
        </div>

        <div class="card">
          <h2>Duyệt lệnh nạp tiền</h2>
          <div style="overflow-x:auto;">
            <table>
              <thead>
                <tr>
                  <th>#</th>
                  <th>Tài khoản</th>
                  <th>Số tiền</th>
                  <th>Nội dung CK</th>
                  <th>Kênh</th>
                  <th>Trạng thái</th>
                  <th>Thao tác</th>
                </tr>
              </thead>
              <tbody>
                {% for d in deposits %}
                  <tr>
                    <td>{{ d.id }}</td>
                    <td><b>{{ d.user.username }}</b></td>
                    <td>{{ "{:,}".format(d.amount) }}đ</td>
                    <td>{{ d.transfer_code }}</td>
                    <td>{{ d.method }}</td>
                    <td>{{ d.status }}</td>
                    <td>
                      {% if d.status == 'Chờ duyệt' %}
                        <form method="POST" action="/admin/deposit/{{ d.id }}/approve" class="inline-form">
                          <button type="submit" class="btn btn-sm btn-ok">Duyệt & Cộng tiền</button>
                        </form>
                        <form method="POST" action="/admin/deposit/{{ d.id }}/reject" class="inline-form" onsubmit="return confirm('Từ chối lệnh nạp #{{ d.id }}?');">
                          <button type="submit" class="btn btn-sm btn-cancel">Từ chối</button>
                        </form>
                      {% else %}
                        -
                      {% endif %}
                    </td>
                  </tr>
                {% else %}
                  <tr><td colspan="7" style="text-align:center;color:#94a3b8;padding:16px;">Chưa có lệnh nạp nào</td></tr>
                {% endfor %}
              </tbody>
            </table>
          </div>
        </div>

        <div class="grid-2">
          <div>
            <div class="card">
              <h2>Thêm gói dịch vụ mới</h2>
              <form method="POST">
                <input type="hidden" name="action" value="add_service">
                <label>Nền tảng</label>
                <select name="platform">{{ platform_opts | safe }}</select>
                <label>Tên gói dịch vụ</label>
                <input type="text" name="name" placeholder="VD: Tăng View TikTok Nhanh" required>
                <label>Mã dịch vụ trên API NCC (để trống nếu chạy tay)</label>
                <input type="text" name="provider_service_id" placeholder="VD: 102">
                <label>Giá vốn / 1 đơn vị (VNĐ)</label>
                <input type="number" name="cost_per_unit" value="5" required>
                <label>Giá bán khách / 1 đơn vị (VNĐ)</label>
                <input type="number" name="price_per_unit" value="15" required>
                <label>Min / Max số lượng</label>
                <div style="display:flex;gap:8px;">
                  <input type="number" name="min_qty" value="50" min="1" required>
                  <input type="number" name="max_qty" value="50000" min="1" required>
                </div>
                <label>Ghi chú</label>
                <input type="text" name="note" placeholder="VD: Chạy tự động, link công khai">
                <button type="submit" class="btn btn-primary">Lưu gói dịch vụ</button>
              </form>
            </div>

            <div class="card">
              <h2>Cộng tiền thủ công</h2>
              <form method="POST">
                <input type="hidden" name="action" value="topup">
                <label>Tên tài khoản</label>
                <input type="text" name="username" list="userList" required>
                <datalist id="userList">
                  {% for u in users %}
                    <option value="{{ u.username }}">{{ u.username }} ({{ "{:,}".format(u.balance) }}đ)</option>
                  {% endfor %}
                </datalist>
                <label>Số tiền cộng (VNĐ)</label>
                <input type="number" name="amount" value="50000" min="1000" step="1000" required>
                <button type="submit" class="btn btn-primary">Cộng tiền ngay</button>
              </form>
            </div>

            <div class="card">
              <h2>Cấu hình VietQR, Webhook, API & Liên hệ</h2>
              <form method="POST">
                <input type="hidden" name="action" value="config">
                <label>Mã ngân hàng (VD: MB, VCB, TCB, ACB)</label>
                <input type="text" name="bank_id" value="{{ bank_id }}" required>
                <label>Số tài khoản nhận tiền</label>
                <input type="text" name="account_no" value="{{ account_no }}" required>
                <label>Tên chủ tài khoản (Không dấu)</label>
                <input type="text" name="account_name" value="{{ account_name }}" required>
                <label>Link Messenger (Chat ngay)</label>
                <input type="text" name="messenger_link" value="{{ messenger_link }}">
                <label>Link Zalo hỗ trợ</label>
                <input type="text" name="zalo_link" value="{{ zalo_link }}">
                <label>Link Facebook (Liên hệ admin)</label>
                <input type="text" name="facebook_link" value="{{ facebook_link }}">
                <label>Link Telegram (Nhắn cho admin)</label>
                <input type="text" name="telegram_link" value="{{ telegram_link }}">
                <label>Số điện thoại / Zalo hiển thị</label>
                <input type="text" name="support_phone" value="{{ support_phone }}">
                <label>WEBHOOK_SECRET</label>
                <input type="text" name="webhook_secret" value="{{ webhook_secret }}">
                <label>SMM_API_URL</label>
                <input type="text" name="smm_api_url" value="{{ smm_api_url }}" placeholder="https://.../api/v2">
                <label>SMM_API_KEY</label>
                <input type="text" name="smm_api_key" value="{{ smm_api_key }}" placeholder="Nhập API key">
                <label>Thông báo đầu trang</label>
                <textarea name="system_notice" rows="2">{{ system_notice }}</textarea>
                <button type="submit" class="btn btn-primary">Lưu cấu hình</button>
              </form>
            </div>
          </div>

          <div>
            <div class="card">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;">
                <h2 style="margin-bottom:0;">Quản lý tất cả đơn hàng & Sửa tiền mua/bán</h2>
                <form method="POST" action="/admin/orders/sync" class="inline-form">
                  <button type="submit" class="btn btn-sm btn-primary">Đồng bộ trạng thái API</button>
                </form>
              </div>
              <div style="overflow-x:auto;">
                <table>
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Khách</th>
                      <th>Dịch vụ</th>
                      <th>Link</th>
                      <th>Tiền bán / Lãi</th>
                      <th>Trạng thái</th>
                      <th>Thao tác</th>
                    </tr>
                  </thead>
                  <tbody>
                    {% for o in orders %}
                      <tr>
                        <td>{{ o.id }}</td>
                        <td>{{ o.user.username }}</td>
                        <td><b>[{{ o.service.platform }}]</b> {{ o.service.name }}<br><span style="font-size:11.5px;color:#94a3b8;">SL: {{ o.quantity }} • NCC: {{ o.provider_order_id or '-' }}</span></td>
                        <td class="link-cell"><a href="{{ o.target_link }}" target="_blank" style="color:#38bdf8;">{{ o.target_link }}</a></td>
                        <td>
                          <form method="POST" style="display:flex;flex-direction:column;gap:4px;">
                            <input type="hidden" name="action" value="edit_order_money">
                            <input type="hidden" name="order_id" value="{{ o.id }}">
                            <input type="number" name="total_price" value="{{ o.total_price }}" class="inp-sm" title="Tiền bán">
                            <input type="number" name="profit" value="{{ o.profit }}" class="inp-sm" title="Lãi">
                            <button type="submit" class="btn btn-sm btn-primary">Lưu tiền</button>
                          </form>
                        </td>
                        <td>{{ o.status }}</td>
                        <td>
                          {% if o.status == 'Đang xử lý' %}
                            <form method="POST" action="/admin/order/{{ o.id }}/done" class="inline-form">
                              <button type="submit" class="btn btn-sm btn-ok">Xong</button>
                            </form>
                            <form method="POST" action="/admin/order/{{ o.id }}/cancel" class="inline-form" onsubmit="return confirm('Hủy đơn #{{ o.id }} và hoàn {{ o.total_price }}đ cho khách?');">
                              <button type="submit" class="btn btn-sm btn-cancel">Hủy & Hoàn</button>
                            </form>
                          {% else %}
                            -
                          {% endif %}
                        </td>
                      </tr>
                    {% endfor %}
                  </tbody>
                </table>
              </div>
            </div>

            <div class="card">
              <h2>Danh sách gói dịch vụ (Sửa giá vốn / giá bán)</h2>
              <div style="overflow-x:auto;">
                <table>
                  <thead>
                    <tr>
                      <th>Nền tảng</th>
                      <th>Tên gói</th>
                      <th>Mã NCC</th>
                      <th>Vốn / Bán</th>
                      <th>Trạng thái</th>
                      <th>Thao tác</th>
                    </tr>
                  </thead>
                  <tbody>
                    {% for s in services %}
                      <tr>
                        <td><b>{{ s.platform }}</b></td>
                        <td>{{ s.name }}</td>
                        <td>{{ s.provider_service_id or '-' }}</td>
                        <td>
                          <div class="adj-wrap">
                            <span class="adj-group">
                              <span>Vốn: {{ s.cost_per_unit }}đ</span>
                              {% for step, dir, lbl in [(5, 'dec', '-5'), (1, 'dec', '-1'), (1, 'inc', '+1'), (5, 'inc', '+5')] %}
                                <form method="POST" action="/admin/service/{{ s.id }}/cost/{{ dir }}" class="inline-form">
                                  <input type="hidden" name="step" value="{{ step }}">
                                  <button type="submit" class="adj-btn">{{ lbl }}</button>
                                </form>
                              {% endfor %}
                            </span>
                            <span class="adj-group">
                              <b>Bán: {{ s.price_per_unit }}đ</b>
                              {% for step, dir, lbl in [(5, 'dec', '-5'), (1, 'dec', '-1'), (1, 'inc', '+1'), (5, 'inc', '+5')] %}
                                <form method="POST" action="/admin/service/{{ s.id }}/price/{{ dir }}" class="inline-form">
                                  <input type="hidden" name="step" value="{{ step }}">
                                  <button type="submit" class="adj-btn">{{ lbl }}</button>
                                </form>
                              {% endfor %}
                            </span>
                          </div>
                        </td>
                        <td>{{ 'Bật' if s.active else 'Tắt' }}</td>
                        <td>
                          <form method="POST" action="/admin/service/{{ s.id }}/toggle" class="inline-form">
                            <button type="submit" class="btn btn-sm btn-primary">{{ 'Tắt' if s.active else 'Bật' }}</button>
                          </form>
                        </td>
                      </tr>
                    {% endfor %}
                  </tbody>
                </table>
              </div>
            </div>

            <div class="card">
              <h2>Quản lý khách hàng (Sửa SĐT, Ghi chú, Số dư, Mật khẩu)</h2>
              <div style="overflow-x:auto;">
                <table>
                  <thead>
                    <tr>
                      <th>Tài khoản</th>
                      <th>SĐT & Ghi chú</th>
                      <th>Số dư & Mật khẩu mới</th>
                      <th>Lưu</th>
                    </tr>
                  </thead>
                  <tbody>
                    {% for u in managed_users %}
                      <tr>
                        <td><b>{{ u.username }}</b><br><span style="font-size:11px;color:#94a3b8;">{{ 'Admin' if u.is_admin else 'User' }}</span></td>
                        <td>
                          <form method="POST" style="display:flex;flex-direction:column;gap:4px;">
                            <input type="hidden" name="action" value="edit_user">
                            <input type="hidden" name="user_id" value="{{ u.id }}">
                            <input type="text" name="phone" value="{{ u.phone or '' }}" placeholder="SĐT" class="inp-sm">
                            <input type="text" name="note" value="{{ u.note or '' }}" placeholder="Ghi chú khách" class="inp-sm">
                        </td>
                        <td>
                            <input type="number" name="balance" value="{{ u.balance }}" class="inp-sm" title="Số dư ví">
                            <input type="text" name="new_password" placeholder="Đổi mật khẩu (nếu cần)" class="inp-sm">
                        </td>
                        <td>
                            <button type="submit" class="btn btn-sm btn-ok">Lưu</button>
                            <a href="/chat?user_id={{ u.id }}" class="btn btn-sm btn-primary">Chat</a>
                          </form>
                        </td>
                      </tr>
                    {% endfor %}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
        """,
        q=q,
        platform_opts=platform_opts,
        orders=filtered_orders,
        deposits=all_deposits,
        services=services,
        users=users,
        managed_users=filtered_users,
        completed_revenue=completed_revenue,
        estimated_profit=estimated_profit,
        pending_orders=pending_orders,
        pending_deposits=pending_deposits,
        bank_id=get_setting("bank_id", "MB"),
        account_no=get_setting("account_no", "0987654321"),
        account_name=get_setting("account_name", "NGUYEN HUU PHAT"),
        messenger_link=get_setting("messenger_link", "https://m.me"),
        zalo_link=get_setting("zalo_link", "https://zalo.me"),
        facebook_link=get_setting("facebook_link", "https://facebook.com"),
        telegram_link=get_setting("telegram_link", "https://t.me"),
        support_phone=get_setting("support_phone", "0987654321"),
        webhook_secret=get_webhook_secret(),
        smm_api_url=get_smm_api_url(),
        smm_api_key=get_smm_api_key(),
        system_notice=get_setting("system_notice", ""),
    )
    return render_page(body, user=current_user(), active_nav="admin")


@app.route("/admin/service/<int:srv_id>/<field>/<direction>", methods=["POST"])
@admin_required
def admin_adjust_service_price(srv_id, field, direction):
    s = Service.query.get_or_404(srv_id)
    try:
        step = int(request.form.get("step", request.args.get("step", 1)))
    except ValueError:
        step = 1
    step = max(1, min(100, step))
    delta = step if direction == "inc" else (-step if direction == "dec" else 0)
    if delta != 0:
        if field == "cost":
            s.cost_per_unit = max(0, s.cost_per_unit + delta)
            db.session.commit()
        elif field == "price":
            s.price_per_unit = max(1, s.price_per_unit + delta)
            db.session.commit()
    return redirect(url_for("admin"))


@app.route("/admin/orders/sync", methods=["POST"])
@admin_required
def admin_sync_orders():
    if not (get_smm_api_url() and get_smm_api_key()):
        flash("Chưa cấu hình SMM_API_URL hoặc SMM_API_KEY! Bạn có thể nhập ngay ở ô Cấu hình trên trang /admin.", "error")
        return redirect(url_for("admin"))

    running = Order.query.filter(Order.status == "Đang xử lý", Order.provider_order_id != "").all()
    updated_count = 0
    error_count = 0
    for o in running:
        try:
            info = smm_fetch_status(o.provider_order_id)
            mapped = map_provider_status(info.get("status"))
            if mapped == "Hoàn thành":
                o.status = "Hoàn thành"
                updated_count += 1
            elif mapped == "Đã hủy":
                o.status = "Đã hủy"
                User.query.filter_by(id=o.user_id).update(
                    {User.balance: User.balance + o.total_price},
                    synchronize_session=False,
                )
                log_cashflow(o.user_id, o.total_price, f"Hoàn tiền đơn hủy NCC #{o.id}")
                updated_count += 1
            elif mapped == "Hoàn một phần":
                o.status = "Hoàn một phần"
                try:
                    remains = int(float(info.get("remains") or 0))
                except (TypeError, ValueError):
                    remains = 0
                if remains > 0 and o.quantity > 0:
                    refund_amt = min(o.total_price, int(round(o.total_price * (remains / o.quantity))))
                    if refund_amt > 0:
                        User.query.filter_by(id=o.user_id).update(
                            {User.balance: User.balance + refund_amt},
                            synchronize_session=False,
                        )
                        log_cashflow(o.user_id, refund_amt, f"Hoàn một phần đơn #{o.id} (còn {remains})")
                updated_count += 1
        except Exception:
            error_count += 1
            continue

    db.session.commit()
    msg = f"Đã đồng bộ {updated_count} đơn hàng từ nhà cung cấp."
    if error_count:
        msg += f" ({error_count} đơn lỗi kết nối tạm thời)"
    flash(msg, "success" if updated_count or not error_count else "error")
    return redirect(url_for("admin"))


@app.route("/admin/service/<int:srv_id>/toggle", methods=["POST"])
@admin_required
def admin_toggle_service(srv_id):
    s = Service.query.get_or_404(srv_id)
    s.active = not s.active
    db.session.commit()
    flash(f"Đã cập nhật trạng thái gói: {s.name}", "success")
    return redirect(url_for("admin"))


@app.route("/admin/deposit/<int:dep_id>/<act>", methods=["POST"])
@admin_required
def admin_deposit_action(dep_id, act):
    d = Deposit.query.get_or_404(dep_id)
    if d.status == "Chờ duyệt":
        if act == "approve":
            claimed = (
                Deposit.query.filter(Deposit.id == d.id, Deposit.status == "Chờ duyệt")
                .update({"status": "Đã duyệt", "method": "ManualApprove"}, synchronize_session=False)
            )
            if claimed:
                User.query.filter_by(id=d.user_id).update({User.balance: User.balance + d.amount}, synchronize_session=False)
                log_cashflow(d.user_id, d.amount, f"Duyệt nạp tiền #{d.id} ({d.transfer_code})")
                u = db.session.get(User, d.user_id)
                flash(f"Đã duyệt nạp #{d.id} và cộng {d.amount:,}đ cho {u.username if u else d.user_id}.", "success")
        elif act == "reject":
            d.status = "Từ chối"
            flash(f"Đã từ chối lệnh nạp #{d.id}.", "error")
        db.session.commit()
    return redirect(url_for("admin"))


@app.route("/admin/order/<int:order_id>/<act>", methods=["POST"])
@admin_required
def admin_order_action(order_id, act):
    o = Order.query.get_or_404(order_id)
    if o.status == "Đang xử lý":
        if act == "done":
            o.status = "Hoàn thành"
            flash(f"Đơn #{o.id} đã chuyển sang Hoàn thành.", "success")
        elif act == "cancel":
            o.status = "Đã hủy"
            User.query.filter_by(id=o.user_id).update({User.balance: User.balance + o.total_price}, synchronize_session=False)
            log_cashflow(o.user_id, o.total_price, f"Admin hủy đơn #{o.id} & hoàn tiền")
            u = db.session.get(User, o.user_id)
            flash(f"Đã hủy đơn #{o.id} và hoàn {o.total_price:,}đ cho {u.username if u else o.user_id}.", "success")
        db.session.commit()
    return redirect(url_for("admin"))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
