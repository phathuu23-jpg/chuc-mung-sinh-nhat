import os
from urllib.parse import quote
from datetime import datetime, timezone, timedelta
from functools import wraps
from flask import Flask, request, redirect, url_for, session, render_template_string, flash
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "tang-tuong-tac-2026-secret")

basedir = os.path.abspath(os.path.dirname(__file__))
db_url = os.environ.get("DATABASE_URL")
if db_url and db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = db_url or ("sqlite:///" + os.path.join(basedir, "smm_app.db"))
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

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
    balance = db.Column(db.Integer, default=0)
    is_admin = db.Column(db.Boolean, default=False)
    orders = db.relationship("Order", backref="user", lazy=True)
    deposits = db.relationship("Deposit", backref="user", lazy=True)


class Service(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    platform = db.Column(db.String(30), nullable=False)  # TikTok, Facebook, Shopee
    name = db.Column(db.String(120), nullable=False)
    price_per_unit = db.Column(db.Integer, nullable=False)
    min_qty = db.Column(db.Integer, default=10)
    max_qty = db.Column(db.Integer, default=10000)
    note = db.Column(db.String(200), default="")


class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    service_id = db.Column(db.Integer, db.ForeignKey("service.id"), nullable=False)
    target_link = db.Column(db.String(500), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    total_price = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(30), default="Đang xử lý")
    created_at = db.Column(db.String(25), default=now_str)

    service = db.relationship("Service")


class Deposit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    amount = db.Column(db.Integer, nullable=False)
    transfer_code = db.Column(db.String(60), unique=True, nullable=False)
    status = db.Column(db.String(30), default="Chờ duyệt")  # Chờ duyệt, Đã duyệt, Từ chối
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


def init_db():
    with app.app_context():
        db.create_all()
        defaults = {
            "bank_id": "MB",
            "account_no": "0987654321",
            "account_name": "NGUYEN HUU PHAT",
            "system_notice": "Khung giờ chạy ổn định: 00h - 23h30 (VN). Vui lòng để link & bài viết/video ở chế độ Công khai trước khi đặt đơn.",
        }
        for k, v in defaults.items():
            if not Setting.query.get(k):
                db.session.add(Setting(key=k, value=v))

        if not User.query.filter_by(username="admin").first():
            admin = User(
                username="admin",
                password_hash=generate_password_hash("123456"),
                balance=1000000,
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
                Service(platform="TikTok", name="Tăng Like Video TikTok", price_per_unit=25, min_qty=20, max_qty=50000, note="Link công khai, tốc độ nhanh"),
                Service(platform="TikTok", name="Tăng Share Video TikTok", price_per_unit=30, min_qty=20, max_qty=20000, note="Hỗ trợ đẩy xu hướng"),
                Service(platform="TikTok", name="Tăng Follow Kênh TikTok", price_per_unit=45, min_qty=50, max_qty=20000, note="Không cần mật khẩu"),
                Service(platform="Facebook", name="Tăng Like Bài Viết FB", price_per_unit=20, min_qty=20, max_qty=30000, note="Bài viết để chế độ Công khai"),
                Service(platform="Facebook", name="Tăng Share Bài Viết FB", price_per_unit=60, min_qty=10, max_qty=10000, note="Chia sẻ tài khoản thật"),
                Service(platform="Shopee", name="Tăng Like Sản Phẩm Shopee", price_per_unit=15, min_qty=20, max_qty=10000, note="Dán link sản phẩm Shopee"),
                Service(platform="Shopee", name="Tăng Theo Dõi Shop Shopee", price_per_unit=35, min_qty=20, max_qty=10000, note="Tăng uy tín gian hàng"),
            ]
            db.session.add_all(services)
        db.session.commit()


init_db()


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


BASE_HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Boost247 - Tăng Tương Tác TikTok, FB, Shopee</title>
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
  .wrap { max-width: 1180px; margin: 20px auto; padding: 0 16px; }
  .notice {
    background: rgba(2, 132, 199, 0.14); border: 1px solid #0284c7; color: #bae6fd;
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
  .btn-sm { width: auto; padding: 5px 9px; font-size: 12px; margin-right: 4px; }
  .btn-ok { background: #16a34a; color: #fff; }
  .btn-cancel { background: #dc2626; color: #fff; }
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
  <a class="brand" href="/">⚡ BOOST247 • TikTok / FB / Shopee</a>
  <nav>
    <a href="/" class="{{ 'active' if active_nav == 'home' else '' }}">Tạo đơn</a>
    <a href="/pricing" class="{{ 'active' if active_nav == 'pricing' else '' }}">Bảng giá</a>
    <a href="/deposit" class="{{ 'active' if active_nav == 'deposit' else '' }}">Nạp tiền QR</a>
    {% if user %}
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


# ==========================================
# AUTH
# ==========================================
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        mode = request.form.get("mode")
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "").strip()

        if not username or not password:
            flash("Nhập đầy đủ tài khoản và mật khẩu!", "error")
            return redirect(url_for("login"))

        if mode == "register":
            if User.query.filter_by(username=username).first():
                flash("Tên tài khoản đã tồn tại!", "error")
                return redirect(url_for("login"))
            u = User(username=username, password_hash=generate_password_hash(password), balance=10000)
            db.session.add(u)
            db.session.commit()
            session["user_id"] = u.id
            flash("Đăng ký thành công! Tặng bạn 10.000đ trải nghiệm.", "success")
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
      <p style="font-size:12.5px;color:#94a3b8;margin-bottom:14px;">
        Tài khoản test: <b>user1</b> / <b>123456</b> (50.000đ) hoặc Admin: <b>admin</b> / <b>123456</b>
      </p>
      <form method="POST">
        <label>Tên đăng nhập</label>
        <input type="text" name="username" required>
        <label>Mật khẩu</label>
        <input type="password" name="password" required>
        <button type="submit" name="mode" value="login" class="btn btn-primary" style="margin-bottom:10px;">Đăng nhập</button>
        <button type="submit" name="mode" value="register" class="btn" style="background:#334155;color:#fff;">Đăng ký mới (+10.000đ)</button>
      </form>
    </div>
    """
    return render_template_string(BASE_HTML, content=body, user=current_user(), active_nav="login", notice=get_setting("system_notice"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


# ==========================================
# MỤC 3: BẢNG GIÁ CHI TIẾT
# ==========================================
@app.route("/pricing")
def pricing():
    platform = request.args.get("platform", "All")
    platforms = ["All", "TikTok", "Facebook", "Shopee"]
    if platform in ["TikTok", "Facebook", "Shopee"]:
        services = Service.query.filter_by(platform=platform).order_by(Service.id.asc()).all()
    else:
        platform = "All"
        services = Service.query.order_by(Service.platform.asc(), Service.id.asc()).all()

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
    return render_template_string(BASE_HTML, content=body, user=current_user(), active_nav="pricing", notice=get_setting("system_notice"))


# ==========================================
# MỤC 2: NẠP TIỀN VIETQR TỰ ĐỘNG
# ==========================================
@app.route("/deposit", methods=["GET", "POST"])
@login_required
def deposit():
    user = current_user()
    bank_id = get_setting("bank_id", "MB")
    account_no = get_setting("account_no", "0987654321")
    account_name = get_setting("account_name", "NGUYEN HUU PHAT")

    if request.method == "POST":
        amount = int(request.form.get("amount", 0))
        if amount < 10000:
            flash("Số tiền nạp tối thiểu là 10.000đ!", "error")
            return redirect(url_for("deposit"))

        code = f"NAP{user.username.upper()}{datetime.now(VN_TZ).strftime('%H%M%S')}"
        dep = Deposit(user_id=user.id, amount=amount, transfer_code=code, status="Chờ duyệt")
        db.session.add(dep)
        db.session.commit()
        flash(f"Đã tạo lệnh nạp {amount:,}đ. Quét mã QR bên dưới và chuyển đúng nội dung {code}!", "success")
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

    history = Deposit.query.filter_by(user_id=user.id).order_by(Deposit.id.desc()).limit(15).all()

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
                <div>Nội dung CK bắt buộc: <b style="color:#facc15;">{{ active_dep.transfer_code }}</b></div>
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
    return render_template_string(BASE_HTML, content=body, user=user, active_nav="deposit", notice=get_setting("system_notice"))


# ==========================================
# TRANG CHỦ: TẠO ĐƠN + LỌC NỀN TẢNG + THỐNG KÊ
# ==========================================
@app.route("/", methods=["GET", "POST"])
def index():
    user = current_user()
    selected_platform = request.args.get("platform", "All")
    if selected_platform not in ["All", "TikTok", "Facebook", "Shopee"]:
        selected_platform = "All"

    if selected_platform == "All":
        services = Service.query.order_by(Service.platform.asc(), Service.id.asc()).all()
    else:
        services = Service.query.filter_by(platform=selected_platform).order_by(Service.id.asc()).all()

    if request.method == "POST":
        if not user:
            flash("Vui lòng đăng nhập trước khi đặt đơn!", "error")
            return redirect(url_for("login"))

        service_id = int(request.form.get("service_id", 0))
        target_link = request.form.get("target_link", "").strip()
        quantity = int(request.form.get("quantity", 0))

        srv = Service.query.get(service_id)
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
        if user.balance < total_price:
            flash(f"Số dư không đủ! Cần {total_price:,}đ, hiện có {user.balance:,}đ.", "error")
            return redirect(url_for("deposit"))

        user.balance -= total_price
        order = Order(
            user_id=user.id,
            service_id=srv.id,
            target_link=target_link,
            quantity=quantity,
            total_price=total_price,
            status="Đang xử lý",
        )
        db.session.add(order)
        db.session.commit()
        flash(f"Tạo đơn #{order.id} thành công! Đã trừ {total_price:,}đ.", "success")
        return redirect(url_for("index", platform=selected_platform))

    orders = []
    stats_html = ""
    if user:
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
                          {% elif o.status == 'Đã hủy' %}
                            <span class="tag t-bad">Đã hủy</span>
                          {% else %}
                            <span class="tag t-wait">Đang xử lý</span>
                          {% endif %}
                        </td>
                      </tr>
                    {% else %}
                      <tr><td colspan="6" style="text-align:center;color:#94a3b8;padding:20px;">Chưa có đơn hàng nào</td></tr>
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
    return render_template_string(BASE_HTML, content=body, user=user, active_nav="home", notice=get_setting("system_notice"))


# ==========================================
# QUẢN TRỊ ADMIN (DUYỆT NẠP + ĐƠN + CẤU HÌNH)
# ==========================================
@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "topup":
            uname = request.form.get("username", "").strip().lower()
            amount = int(request.form.get("amount", 0))
            u = User.query.filter_by(username=uname).first()
            if not u or amount <= 0:
                flash("Tài khoản hoặc số tiền nạp không hợp lệ!", "error")
            else:
                u.balance += amount
                db.session.commit()
                flash(f"Đã cộng {amount:,}đ cho {u.username}. Số dư mới: {u.balance:,}đ.", "success")
        elif action == "config":
            set_setting("bank_id", request.form.get("bank_id", "MB").strip().upper())
            set_setting("account_no", request.form.get("account_no", "").strip())
            set_setting("account_name", request.form.get("account_name", "").strip().upper())
            set_setting("system_notice", request.form.get("system_notice", "").strip())
            db.session.commit()
            flash("Đã lưu cấu hình VietQR & Thông báo hệ thống!", "success")
        return redirect(url_for("admin"))

    all_orders = Order.query.order_by(Order.id.desc()).all()
    all_deposits = Deposit.query.order_by(Deposit.id.desc()).limit(30).all()
    users = User.query.order_by(User.id.asc()).all()

    completed_revenue = sum(o.total_price for o in all_orders if o.status == "Hoàn thành")
    pending_orders = sum(1 for o in all_orders if o.status == "Đang xử lý")
    pending_deposits = sum(1 for d in all_deposits if d.status == "Chờ duyệt")
    total_wallet = sum(u.balance for u in users if not u.is_admin)

    body = render_template_string(
        """
        <div class="stats">
          <div class="stat"><span>Doanh thu đơn hoàn thành</span><b>{{ "{:,}".format(completed_revenue) }}đ</b></div>
          <div class="stat"><span>Đơn chờ xử lý</span><b>{{ pending_orders }}</b></div>
          <div class="stat"><span>Lệnh nạp QR chờ duyệt</span><b>{{ pending_deposits }}</b></div>
          <div class="stat"><span>Tổng số dư ví khách</span><b>{{ "{:,}".format(total_wallet) }}đ</b></div>
        </div>

        <div class="card">
          <h2>💳 Duyệt lệnh nạp tiền VietQR</h2>
          <div style="overflow-x:auto;">
            <table>
              <thead>
                <tr>
                  <th>#</th>
                  <th>Tài khoản</th>
                  <th>Số tiền</th>
                  <th>Nội dung CK</th>
                  <th>Thời gian</th>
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
                    <td>{{ d.created_at }}</td>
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
              <h2>⚙️ Cấu hình VietQR & Thông báo</h2>
              <form method="POST">
                <input type="hidden" name="action" value="config">
                <label>Mã ngân hàng (VD: MB, VCB, TCB, ACB, BIDV)</label>
                <input type="text" name="bank_id" value="{{ bank_id }}" required>
                <label>Số tài khoản nhận tiền</label>
                <input type="text" name="account_no" value="{{ account_no }}" required>
                <label>Tên chủ tài khoản (Không dấu)</label>
                <input type="text" name="account_name" value="{{ account_name }}" required>
                <label>Banner thông báo đầu trang</label>
                <textarea name="system_notice" rows="2">{{ system_notice }}</textarea>
                <button type="submit" class="btn btn-primary">Lưu cấu hình</button>
              </form>
            </div>
          </div>

          <div class="card">
            <h2>🛠️ Quản lý tất cả đơn hàng</h2>
            <div style="overflow-x:auto;">
              <table>
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Khách</th>
                    <th>Dịch vụ</th>
                    <th>Link</th>
                    <th>SL / Tiền</th>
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
        </div>
        """,
        orders=all_orders,
        deposits=all_deposits,
        users=users,
        completed_revenue=completed_revenue,
        pending_orders=pending_orders,
        pending_deposits=pending_deposits,
        total_wallet=total_wallet,
        bank_id=get_setting("bank_id", "MB"),
        account_no=get_setting("account_no", "0987654321"),
        account_name=get_setting("account_name", "NGUYEN HUU PHAT"),
        system_notice=get_setting("system_notice", ""),
    )
    return render_template_string(BASE_HTML, content=body, user=current_user(), active_nav="admin", notice=get_setting("system_notice"))


@app.route("/admin/deposit/<int:dep_id>/<act>")
@admin_required
def admin_deposit_action(dep_id, act):
    d = Deposit.query.get_or_404(dep_id)
    if d.status == "Chờ duyệt":
        if act == "approve":
            d.status = "Đã duyệt"
            d.user.balance += d.amount
            flash(f"Đã duyệt nạp #{d.id} và cộng {d.amount:,}đ cho {d.user.username}.", "success")
        elif act == "reject":
            d.status = "Từ chối"
            flash(f"Đã từ chối lệnh nạp #{d.id}.", "error")
        db
