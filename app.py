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
    resp = requests.post(get_smm_api_url(), data=payload, timeout=15)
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


# ==========================================
# UI TEMPLATE
# ==========================================
BASE_HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>TANGTUONGTAC - Tăng Tương Tác TikTok, FB, Shopee</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', sans-serif; }
  body { background: #0f172a; color: #e2e8f0; }
  header {
    background: #1e293b; border-bottom: 1px solid #334155; padding: 14px 24px;
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
  }
  .brand { font-size: 18px; font-weight: 800; color: #38bdf8; text-decoration: none; }
  nav { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  nav a {
    color: #cbd5e1; text-decoration: none; font-size: 13.5px; font-weight: 600;
    padding: 7px 12px; border-radius: 8px; background: #0f172a;
  }
  nav a:hover, nav a.active { color: #fff; background: #0284c7; }
  .wallet { background: #064e3b; color: #6ee7b7; padding: 7px 12px; border-radius: 8px; font-weight: 700; font-size: 13px; }
  .wrap { max-width: 1260px; margin: 20px auto; padding: 0 16px; }
  .notice {
    background: rgba(2, 132, 199, 0.14); border: 1px solid #0284c7; color: #bae6fd;
    padding: 11px 16px; border-radius: 10px; margin-bottom: 18px; font-size: 13.5px;
  }
  .warn-banner {
    background: rgba(217, 119, 6, 0.16); border: 1px solid #f59e0b; color: #fde68a;
    padding: 11px 16px; border-radius: 10px; margin-bottom: 18px; font-size: 13.5px;
  }
  .stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin-bottom: 18px; }
  @media (max-width: 820px) { .stats { grid-template-columns: repeat(2, 1fr); } }
  @media (max-width: 500px) { .stats { grid-template-columns: 1fr; } }
  .stat { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 14px 16px; }
  .stat span { font-size: 12px; color: #94a3b8; display: block; margin-bottom: 4px; }
  .stat b { font-size: 19px; color: #38bdf8; }
  .grid { display: grid; grid-template-columns: 430px 1fr; gap: 20px; align-items: start; }
  @media (max-width: 900px) { .grid { grid-template-columns: 1fr; } }
  .card {
    background: #1e293b; border: 1px solid #334155; border-radius: 14px; padding: 20px; margin-bottom: 20px;
  }
  h2 { font-size: 16px; margin-bottom: 14px; color: #f8fafc; }
  .tabs { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }
  .tab-btn {
    padding: 6px 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a;
    color: #cbd5e1; font-size: 12.5px; font-weight: 700; cursor: pointer; text-decoration: none;
  }
  .tab-btn.active, .tab-btn:hover { background: #0284c7; border-color: #0284c7; color: #fff; }
  label { display: block; font-size: 13px; color: #94a3b8; margin-bottom: 6px; font-weight: 600; }
  input, select, textarea {
    width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid #475569;
    background: #0f172a; color: #fff; font-size: 14px; margin-bottom: 14px;
  }
  .btn {
    width: 100%; padding: 11px 14px; border: none; border-radius: 8px;
    font-weight: 700; font-size: 14px; cursor: pointer; text-decoration: none; display: inline-block; text-align: center;
  }
  .btn-primary { background: #0284c7; color: #fff; }
  .btn-primary:hover { background: #0369a1; }
  .btn-sm { width: auto; padding: 5px 9px; font-size: 12px; margin-right: 4px; margin-bottom: 4px; }
  .btn-ok { background: #16a34a; color: #fff; }
  .btn-cancel { background: #dc2626; color: #fff; }
  .adj-wrap { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .adj-group { display: inline-flex; align-items: center; gap: 3px; background: #0f172a; padding: 3px 6px; border-radius: 6px; border: 1px solid #334155; }
  .adj-btn {
    display: inline-block; padding: 1px 6px; border-radius: 4px; text-decoration: none;
    font-weight: 800; font-size: 12px; background: #334155; color: #fff; line-height: 1.4;
  }
  .adj-btn:hover { background: #0284c7; }
  .est-box {
    background: #0f172a; border: 1px dashed #38bdf8; border-radius: 10px;
    padding: 12px; margin-bottom: 14px; font-size: 14px;
  }
  .est-box b { color: #38bdf8; font-size: 17px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 10px 8px; border-bottom: 1px solid #334155; text-align: left; }
  th { color: #94a3b8; font-weight: 700; }
  .tag { padding: 3px 8px; border-radius: 99px; font-size: 11px; font-weight: 700; }
  .t-wait { background: #78350f; color: #fde68a; }
  .t-done { background: #14532d; color: #86efac; }
  .t-bad { background: #7f1d1d; color: #fca5a5; }
  .flash { padding: 12px 14px; border-radius: 10px; margin-bottom: 16px; font-weight: 600; font-size: 14px; }
  .flash-success { background: #14532d; color: #bbf7d0; border: 1px solid #22c55e; }
  .flash-error { background: #7f1d1d; color: #fecaca; border: 1px solid #ef4444; }
  .link-cell { max-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .qr-wrap { background: #fff; border-radius: 12px; padding: 14px; text-align: center; color: #0f172a; margin-bottom: 14px; }
  .qr-wrap img { max-width: 230px; width: 100%; border-radius: 8px; }
  .bank-info { background: #0f172a; border-radius: 10px; padding: 12px; font-size: 13.5px; line-height: 1.7; margin-bottom: 14px; border: 1px solid #334155; }
  .bank-info b { color: #38bdf8; }
</style>
</head>
<body>
<header>
  <a class="brand" href="/">⚡ TANGTUONGTAC • TikTok / FB / Shopee</a>
  <nav>
    <a href="/" class="{{ 'active' if active_nav == 'home' else '' }}">Tạo đơn</a>
    <a href="/pricing" class="{{ 'active' if active_nav == 'pricing' else '' }}">Bảng giá</a>
    <a href="/deposit" class="{{ 'active' if active_nav == 'deposit' else '' }}">Nạp tiền QR</a>
    {% if user %}
      <a href="/account" class="{{ 'active' if active_nav == 'account' else '' }}">Đổi mật khẩu</a>
      <span class="wallet">Ví: {{ "{:,}".format(user.balance) }}đ ({{ user.username }})</span>
      {% if user.is_admin %}
        <a href="/admin" class="{{ 'active' if active_nav == 'admin' else '' }}">Quản trị</a>
      {% endif %}
      <a href="/logout">Đăng xuất</a>
    {% else %}
      <a href="/login" class="{{ 'active' if active_nav == 'login' else '' }}">Đăng nhập / Đăng ký</a>
    {% endif %}
  </nav>
</header>
<div class="wrap">
  {% if notice %}
    <div class="notice">📢 {{ notice }}</div>
  {% endif %}
  {% if using_fallback_sqlite and user and user.is_admin %}
    <div class="warn-banner">⚠️ Cảnh báo: Hệ thống đang dùng SQLite dự phòng (chưa cấu hình PostgreSQL hợp lệ). Dữ liệu có thể mất khi restart trên Render.</div>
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
</body>
</html>
"""


def render_page(content, user=None, active_nav="", notice=""):
    return render_template_string(
        BASE_HTML,
        content=content,
        user=user,
        active_nav=active_nav,
        notice=notice,
        using_fallback_sqlite=using_fallback_sqlite,
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        mode = request.form.get("mode")
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "").strip()

        if not username or not password:
            flash("Nhập đầy đủ tài khoản và mật khẩu!", "error")
            return redirect(url_for("login"))

        if len(username) < 3 or len(username) > 40 or not username.replace("_", "").isalnum():
            flash("Tên tài khoản chỉ gồm chữ, số hoặc dấu gạch dưới (3-40 ký tự).", "error")
            return redirect(url_for("login"))

        if mode == "register":
            if User.query.filter_by(username=username).first():
                flash("Tên tài khoản đã tồn tại!", "error")
                return redirect(url_for("login"))
            if len(password) < 6:
                flash("Mật khẩu phải có ít nhất 6 ký tự!", "error")
                return redirect(url_for("login"))
            u = User(username=username, password_hash=generate_password_hash(password), balance=0)
            db.session.add(u)
            db.session.commit()
            session["user_id"] = u.id
            flash("Đăng ký tài khoản thành công!", "success")
            return redirect(url_for("index"))

        u = User.query.filter_by(username=username).first()
        if not u or not check_password_hash(u.password_hash, password):
            flash("Sai tài khoản hoặc mật khẩu!", "error")
            return redirect(url_for("login"))

        session["user_id"] = u.id
        flash("Đăng nhập thành công!", "success")
        return redirect(url_for("index"))

    body = """
    <div style="max-width:420px;margin:20px auto;" class="card">
      <h2>Đăng nhập / Tạo tài khoản</h2>
      <form method="POST">
        <label>Tên đăng nhập</label>
        <input type="text" name="username" required>
        <label>Mật khẩu</label>
        <input type="password" name="password" required>
        <button type="submit" name="mode" value="login" class="btn btn-primary" style="margin-bottom:10px;">Đăng nhập</button>
        <button type="submit" name="mode" value="register" class="btn" style="background:#334155;color:#fff;">Đăng ký tài khoản mới</button>
      </form>
    </div>
    """
    return render_page(body, user=current_user(), active_nav="login", notice=get_setting("system_notice"))


@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    user = current_user()
    if request.method == "POST":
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

    body = """
    <div style="max-width:420px;margin:20px auto;" class="card">
      <h2>🔐 Đổi mật khẩu tài khoản</h2>
      <form method="POST">
        <label>Mật khẩu hiện tại</label>
        <input type="password" name="old_password" required>
        <label>Mật khẩu mới (tối thiểu 6 ký tự)</label>
        <input type="password" name="new_password" minlength="6" required>
        <button type="submit" class="btn btn-primary">Cập nhật mật khẩu</button>
      </form>
    </div>
    """
    return render_page(body, user=user, active_nav="account", notice=get_setting("system_notice"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/pricing")
def pricing():
    platform = request.args.get("platform", "All")
    platforms = ["All", "TikTok", "Facebook", "Shopee"]
    if platform in ["TikTok", "Facebook", "Shopee"]:
        services = Service.query.filter_by(platform=platform, active=True).order_by(Service.id.asc()).all()
    else:
        platform = "All"
        services = Service.query.filter_by(active=True).order_by(Service.platform.asc(), Service.id.asc()).all()

    tabs_html = "".join(
        f'<a class="tab-btn {"active" if p == platform else ""}" href="/pricing?platform={p}">{"Tất cả" if p == "All" else p}</a>'
        for p in platforms
    )
    rows_html = "".join(
        f"""
        <tr>
          <td><b>{s.platform}</b></td>
          <td>{s.name}</td>
          <td><b>{s.price_per_unit:,}đ</b> / 1</td>
          <td>{s.min_qty:,}</td>
          <td>{s.max_qty:,}</td>
          <td>{s.note}</td>
        </tr>
        """
        for s in services
    )
    body = f"""
    <div class="card">
      <h2>📊 Bảng giá dịch vụ chi tiết</h2>
      <div class="tabs">{tabs_html}</div>
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>Nền tảng</th>
              <th>Dịch vụ</th>
              <th>Đơn giá</th>
              <th>Tối thiểu</th>
              <th>Tối đa</th>
              <th>Ghi chú</th>
            </tr>
          </thead>
          <tbody>{rows_html}</tbody>
        </table>
      </div>
    </div>
    """
    return render_page(body, user=current_user(), active_nav="pricing", notice=get_setting("system_notice"))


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
        <div class="grid">
          <div class="card">
            <h2>💳 Tạo lệnh nạp tiền VietQR</h2>
            <form method="POST">
              <label>Số tiền muốn nạp (VNĐ - tối thiểu 10.000đ)</label>
              <input type="number" name="amount" value="50000" min="10000" step="5000" required>
              <button type="submit" class="btn btn-primary">Tạo mã QR chuyển khoản</button>
            </form>

            {% if active_dep %}
              <hr style="border-color:#334155;margin:18px 0;">
              <div class="qr-wrap">
                <img src="{{ qr_url }}" alt="VietQR">
                <p style="font-size:12px;margin-top:6px;font-weight:700;">Mở App Ngân hàng quét mã để thanh toán</p>
              </div>
              <div class="bank-info">
                <div>Ngân hàng: <b>{{ bank_id }}</b></div>
                <div>Số tài khoản: <b>{{ account_no }}</b></div>
                <div>Chủ tài khoản: <b>{{ account_name }}</b></div>
                <div>Số tiền: <b>{{ "{:,}".format(active_dep.amount) }}đ</b></div>
                <div>Nội dung CK: <b style="color:#facc15;">{{ active_dep.transfer_code }}</b></div>
              </div>
            {% endif %}
          </div>

          <div class="card">
            <h2>📜 Lịch sử nạp tiền của bạn</h2>
            <div style="overflow-x:auto;">
              <table>
                <thead>
                  <tr>
                    <th>Mã lệnh</th>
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
    return render_page(body, user=user, active_nav="deposit", notice=get_setting("system_notice"))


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
    u = User.query.get(matched.user_id)
    db.session.commit()
    return jsonify({"ok": True, "deposit_id": matched.id, "credited": credit_amount, "user": u.username if u else ""}), 200


@app.route("/", methods=["GET", "POST"])
def index():
    user = current_user()
    selected_platform = request.args.get("platform", "All")
    if selected_platform not in ["All", "TikTok", "Facebook", "Shopee"]:
        selected_platform = "All"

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
            fresh_u = User.query.get(user.id)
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
                db.session.commit()
                flash(f"Lỗi gửi đơn tới nhà cung cấp ({exc}). Đã tự hoàn {total_price:,}đ vào ví.", "error")
        else:
            db.session.commit()
            flash(f"Tạo đơn #{order.id} thành công! Đã trừ {total_price:,}đ.", "success")

        return redirect(url_for("index", platform=selected_platform))

    orders = []
    stats_html = ""
    if user:
        db.session.refresh(user)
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

    tabs_html = "".join(
        f'<a class="tab-btn {"active" if p == selected_platform else ""}" href="/?platform={p}">{"Tất cả" if p == "All" else p}</a>'
        for p in ["All", "TikTok", "Facebook", "Shopee"]
    )

    body = render_template_string(
        """
        {{ stats_html | safe }}
        <div class="grid">
          <div class="card">
            <h2>🚀 Tạo đơn tăng tương tác</h2>
            <div class="tabs">{{ tabs_html | safe }}</div>
            <form method="POST" id="orderForm">
              <label>Chọn gói dịch vụ</label>
              <select name="service_id" id="serviceSelect" required>
                {% for s in services %}
                  <option value="{{ s.id }}" data-price="{{ s.price_per_unit }}" data-min="{{ s.min_qty }}" data-max="{{ s.max_qty }}" data-note="{{ s.note }}">
                    [{{ s.platform }}] {{ s.name }} — {{ s.price_per_unit }}đ/1
                  </option>
                {% endfor %}
              </select>

              <p id="srvHint" style="font-size:12px;color:#94a3b8;margin-top:-8px;margin-bottom:12px;"></p>

              <label>Link bài viết / Video / Sản phẩm / Kênh</label>
              <input type="url" name="target_link" placeholder="https://www.tiktok.com/@.../video/..." required>

              <label>Số lượng</label>
              <input type="number" name="quantity" id="qtyInput" value="100" min="1" required>

              <div class="est-box">
                Thành tiền dự kiến: <b id="totalEst">0đ</b>
              </div>

              <button type="submit" class="btn btn-primary">Thanh toán & Chạy đơn</button>
            </form>
          </div>

          <div class="card">
            <h2>📋 Lịch sử đơn hàng của bạn</h2>
            {% if not user %}
              <p style="color:#94a3b8;font-size:14px;">Vui lòng <a href="/login" style="color:#38bdf8;">đăng nhập</a> để đặt đơn và xem lịch sử.</p>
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
                            <a href="/order/{{ o.id }}/cancel" class="btn btn-sm btn-cancel">Hủy</a>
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

        <script>
          const sel = document.getElementById('serviceSelect');
          const qty = document.getElementById('qtyInput');
          const totalEst = document.getElementById('totalEst');
          const srvHint = document.getElementById('srvHint');

          function calc() {
            const opt = sel.options[sel.selectedIndex];
            if (!opt) {
              srvHint.textContent = '';
              totalEst.textContent = '0đ';
              return;
            }
            const price = Number(opt.dataset.price || 0);
            const min = Number(opt.dataset.min || 1);
            const max = Number(opt.dataset.max || 100000);
            const note = opt.dataset.note || '';
            srvHint.textContent = `Min: ${min} | Max: ${max} | ${note}`;
            const n = Math.max(0, Number(qty.value || 0));
            totalEst.textContent = (n * price).toLocaleString('vi-VN') + 'đ';
          }
          sel.addEventListener('change', calc);
          qty.addEventListener('input', calc);
          calc();
        </script>
        """,
        stats_html=stats_html,
        tabs_html=tabs_html,
        services=services,
        orders=orders,
        user=user,
    )
    return render_page(body, user=user, active_nav="home", notice=get_setting("system_notice"))


@app.route("/order/<int:order_id>/cancel")
@login_required
def user_cancel_order(order_id):
    user = current_user()
    o = Order.query.filter_by(id=order_id, user_id=user.id).first_or_404()
    if o.status == "Đang xử lý" and not o.provider_order_id:
        o.status = "Đã hủy"
        User.query.filter_by(id=user.id).update({User.balance: User.balance + o.total_price}, synchronize_session=False)
        db.session.commit()
        flash(f"Đã hủy đơn #{o.id} và hoàn {o.total_price:,}đ vào ví.", "success")
    else:
        flash("Đơn này không thể tự hủy.", "error")
    return redirect(url_for("index"))


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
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
                db.session.commit()
                flash(f"Đã cộng {amount:,}đ cho {u.username}.", "success")
        elif action == "add_service":
            platform = request.form.get("platform", "TikTok")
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
            set_setting("system_notice", request.form.get("system_notice", "").strip())
            set_setting("webhook_secret", request.form.get("webhook_secret", "").strip())
            set_setting("smm_api_url", request.form.get("smm_api_url", "").strip())
            set_setting("smm_api_key", request.form.get("smm_api_key", "").strip())
            db.session.commit()
            flash("Đã lưu cấu hình VietQR, Webhook, API NCC & Thông báo!", "success")
        return redirect(url_for("admin"))

    all_orders = Order.query.order_by(Order.id.desc()).all()
    all_deposits = Deposit.query.order_by(Deposit.id.desc()).limit(30).all()
    services = Service.query.order_by(Service.platform.asc(), Service.id.asc()).all()
    users = User.query.order_by(User.id.asc()).all()

    completed_revenue = sum(o.total_price for o in all_orders if o.status == "Hoàn thành")
    estimated_profit = sum(o.profit for o in all_orders if o.status not in ["Đã hủy", "Hoàn một phần"])
    pending_orders = sum(1 for o in all_orders if o.status == "Đang xử lý")
    pending_deposits = sum(1 for d in all_deposits if d.status == "Chờ duyệt")

    body = render_template_string(
        """
        <div class="stats">
          <div class="stat"><span>Doanh thu hoàn thành</span><b>{{ "{:,}".format(completed_revenue) }}đ</b></div>
          <div class="stat"><span>Lợi nhuận ước tính</span><b>{{ "{:,}".format(estimated_profit) }}đ</b></div>
          <div class="stat"><span>Đơn chờ xử lý</span><b>{{ pending_orders }}</b></div>
          <div class="stat"><span>Nạp QR chờ duyệt</span><b>{{ pending_deposits }}</b></div>
        </div>

        <div class="card">
          <h2>💳 Duyệt lệnh nạp tiền</h2>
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
                        <a href="/admin/deposit/{{ d.id }}/approve" class="btn btn-sm btn-ok">Duyệt & Cộng tiền</a>
                        <a href="/admin/deposit/{{ d.id }}/reject" class="btn btn-sm btn-cancel">Từ chối</a>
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

        <div class="grid">
          <div>
            <div class="card">
              <h2>➕ Thêm gói dịch vụ mới</h2>
              <form method="POST">
                <input type="hidden" name="action" value="add_service">
                <label>Nền tảng</label>
                <select name="platform">
                  <option value="TikTok">TikTok</option>
                  <option value="Facebook">Facebook</option>
                  <option value="Shopee">Shopee</option>
                </select>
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
                  <input type="number" name="min_qty" value="50" min="1" required style="margin-bottom:14px;">
                  <input type="number" name="max_qty" value="50000" min="1" required style="margin-bottom:14px;">
                </div>
                <label>Ghi chú</label>
                <input type="text" name="note" placeholder="VD: Chạy tự động, link công khai">
                <button type="submit" class="btn btn-primary">Lưu gói dịch vụ</button>
              </form>
            </div>

            <div class="card">
              <h2>💰 Cộng tiền thủ công</h2>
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
              <h2>⚙️ Cấu hình VietQR, Webhook & API NCC</h2>
              <form method="POST">
                <input type="hidden" name="action" value="config">
                <label>Mã ngân hàng (VD: MB, VCB, TCB, ACB, BIDV)</label>
                <input type="text" name="bank_id" value="{{ bank_id }}" required>
                <label>Số tài khoản nhận tiền</label>
                <input type="text" name="account_no" value="{{ account_no }}" required>
                <label>Tên chủ tài khoản (Không dấu)</label>
                <input type="text" name="account_name" value="{{ account_name }}" required>
                <label>WEBHOOK_SECRET (Token bảo vệ webhook nạp tiền)</label>
                <input type="text" name="webhook_secret" value="{{ webhook_secret }}">
                <label>SMM_API_URL (Endpoint API v2 nhà cung cấp)</label>
                <input type="text" name="smm_api_url" value="{{ smm_api_url }}" placeholder="https://.../api/v2">
                <label>SMM_API_KEY (Khóa API nhà cung cấp)</label>
                <input type="text" name="smm_api_key" value="{{ smm_api_key }}" placeholder="Nhập API key">
                <label>Banner thông báo đầu trang</label>
                <textarea name="system_notice" rows="2">{{ system_notice }}</textarea>
                <button type="submit" class="btn btn-primary">Lưu cấu hình</button>
              </form>
            </div>
          </div>

          <div>
            <div class="card">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;">
                <h2 style="margin-bottom:0;">🛠️ Quản lý tất cả đơn hàng</h2>
                <a href="/admin/orders/sync" class="btn btn-sm btn-primary">Đồng bộ trạng thái API</a>
              </div>
              <div style="overflow-x:auto;">
                <table>
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Khách</th>
                      <th>Dịch vụ</th>
                      <th>Link</th>
                      <th>SL / Tiền</th>
                      <th>NCC</th>
                      <th>Trạng thái</th>
                      <th>Thao tác</th>
                    </tr>
                  </thead>
                  <tbody>
                    {% for o in orders %}
                      <tr>
                        <td>{{ o.id }}</td>
                        <td>{{ o.user.username }}</td>
                        <td><b>[{{ o.service.platform }}]</b> {{ o.service.name }}</td>
                        <td class="link-cell"><a href="{{ o.target_link }}" target="_blank" style="color:#38bdf8;">{{ o.target_link }}</a></td>
                        <td>{{ o.quantity }} / {{ "{:,}".format(o.total_price) }}đ</td>
                        <td>{{ o.provider_order_id or '-' }}</td>
                        <td>{{ o.status }}</td>
                        <td>
                          {% if o.status == 'Đang xử lý' %}
                            <a href="/admin/order/{{ o.id }}/done" class="btn btn-sm btn-ok">Xong</a>
                            <a href="/admin/order/{{ o.id }}/cancel" class="btn btn-sm btn-cancel">Hủy & Hoàn</a>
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
              <h2>📦 Danh sách gói dịch vụ</h2>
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
                              <a href="/admin/service/{{ s.id }}/cost/dec" class="adj-btn">-</a>
                              <a href="/admin/service/{{ s.id }}/cost/inc" class="adj-btn">+</a>
                            </span>
                            <span class="adj-group">
                              <b>Bán: {{ s.price_per_unit }}đ</b>
                              <a href="/admin/service/{{ s.id }}/price/dec" class="adj-btn">-</a>
                              <a href="/admin/service/{{ s.id }}/price/inc" class="adj-btn">+</a>
                            </span>
                          </div>
                        </td>
                        <td>{{ 'Bật' if s.active else 'Tắt' }}</td>
                        <td>
                          <a href="/admin/service/{{ s.id }}/toggle" class="btn btn-sm btn-primary">{{ 'Tắt' if s.active else 'Bật' }}</a>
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
        orders=all_orders,
        deposits=all_deposits,
        services=services,
        users=users,
        completed_revenue=completed_revenue,
        estimated_profit=estimated_profit,
        pending_orders=pending_orders,
        pending_deposits=pending_deposits,
        bank_id=get_setting("bank_id", "MB"),
        account_no=get_setting("account_no", "0987654321"),
        account_name=get_setting("account_name", "NGUYEN HUU PHAT"),
        webhook_secret=get_webhook_secret(),
        smm_api_url=get_smm_api_url(),
        smm_api_key=get_smm_api_key(),
        system_notice=get_setting("system_notice", ""),
    )
    return render_page(body, user=current_user(), active_nav="admin", notice=get_setting("system_notice"))


@app.route("/admin/service/<int:srv_id>/<field>/<direction>")
@admin_required
def admin_adjust_service_price(srv_id, field, direction):
    s = Service.query.get_or_404(srv_id)
    delta = 1 if direction == "inc" else (-1 if direction == "dec" else 0)
    if delta != 0:
        if field == "cost":
            s.cost_per_unit = max(0, s.cost_per_unit + delta)
            db.session.commit()
        elif field == "price":
            s.price_per_unit = max(1, s.price_per_unit + delta)
            db.session.commit()
    return redirect(url_for("admin"))


@app.route("/admin/orders/sync")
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


@app.route("/admin/service/<int:srv_id>/toggle")
@admin_required
def admin_toggle_service(srv_id):
    s = Service.query.get_or_404(srv_id)
    s.active = not s.active
    db.session.commit()
    flash(f"Đã cập nhật trạng thái gói: {s.name}", "success")
    return redirect(url_for("admin"))


@app.route("/admin/deposit/<int:dep_id>/<act>")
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
                u = User.query.get(d.user_id)
                flash(f"Đã duyệt nạp #{d.id} và cộng {d.amount:,}đ cho {u.username if u else d.user_id}.", "success")
        elif act == "reject":
            d.status = "Từ chối"
            flash(f"Đã từ chối lệnh nạp #{d.id}.", "error")
        db.session.commit()
    return redirect(url_for("admin"))


@app.route("/admin/order/<int:order_id>/<act>")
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
            u = User.query.get(o.user_id)
            flash(f"Đã hủy đơn #{o.id} và hoàn {o.total_price:,}đ cho {u.username if u else o.user_id}.", "success")
        db.session.commit()
    return redirect(url_for("admin"))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
