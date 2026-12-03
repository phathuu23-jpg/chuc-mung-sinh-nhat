import os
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
# MODELS
# ==========================================
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(60), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    balance = db.Column(db.Integer, default=0)  # Số dư VNĐ
    is_admin = db.Column(db.Boolean, default=False)
    orders = db.relationship("Order", backref="user", lazy=True)


class Service(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    platform = db.Column(db.String(30), nullable=False)  # TikTok, Facebook, Shopee
    name = db.Column(db.String(120), nullable=False)
    price_per_unit = db.Column(db.Integer, nullable=False)  # Giá / 1 tương tác (VNĐ)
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
    status = db.Column(db.String(30), default="Đang xử lý")  # Đang xử lý, Hoàn thành, Đã hủy
    created_at = db.Column(db.String(25), default=now_str)

    service = db.relationship("Service")


def init_db():
    with app.app_context():
        db.create_all()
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
            flash("Vui lòng đăng nhập để sử dụng.", "error")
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
  nav { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  nav a {
    color: #cbd5e1; text-decoration: none; font-size: 14px; font-weight: 600;
    padding: 7px 12px; border-radius: 8px; background: #0f172a;
  }
  nav a:hover { color: #fff; background: #334155; }
  .wallet { background: #064e3b; color: #6ee7b7; padding: 7px 12px; border-radius: 8px; font-weight: 700; font-size: 13px; }
  .wrap { max-width: 1140px; margin: 24px auto; padding: 0 16px; }
  .grid { display: grid; grid-template-columns: 420px 1fr; gap: 20px; align-items: start; }
  @media (max-width: 880px) { .grid { grid-template-columns: 1fr; } }
  .card {
    background: #1e293b; border: 1px solid #334155; border-radius: 14px; padding: 20px; margin-bottom: 20px;
  }
  h2 { font-size: 16px; margin-bottom: 14px; color: #f8fafc; }
  label { display: block; font-size: 13px; color: #94a3b8; margin-bottom: 6px; font-weight: 600; }
  input, select {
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
  .link-cell { max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
</head>
<body>
<header>
  <a class="brand" href="/">⚡ BOOST247 • TikTok / FB / Shopee</a>
  <nav>
    <a href="/">Tạo đơn</a>
    {% if user %}
      <span class="wallet">Ví: {{ "{:,}".format(user.balance) }}đ ({{ user.username }})</span>
      {% if user.is_admin %}
        <a href="/admin">Quản trị</a>
      {% endif %}
      <a href="/logout">Đăng xuất</a>
    {% else %}
      <a href="/login">Đăng nhập / Đăng ký</a>
    {% endif %}
  </nav>
</header>
<div class="wrap">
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
    return render_template_string(BASE_HTML, content=body, user=current_user())


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/", methods=["GET", "POST"])
def index():
    user = current_user()
    services = Service.query.order_by(Service.platform.asc(), Service.id.asc()).all()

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
            return redirect(url_for("index"))

        if not target_link.startswith(("http://", "https://")):
            flash("Link mục tiêu phải bắt đầu bằng http:// hoặc https://", "error")
            return redirect(url_for("index"))

        if quantity < srv.min_qty or quantity > srv.max_qty:
            flash(f"Số lượng phải từ {srv.min_qty} đến {srv.max_qty}!", "error")
            return redirect(url_for("index"))

        total_price = quantity * srv.price_per_unit
        if user.balance < total_price:
            flash(f"Số dư không đủ! Cần {total_price:,}đ, hiện có {user.balance:,}đ.", "error")
            return redirect(url_for("index"))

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
        return redirect(url_for("index"))

    orders = []
    if user:
        orders = Order.query.filter_by(user_id=user.id).order_by(Order.id.desc()).limit(20).all()

    body = render_template_string(
        """
        <div class="grid">
          <div class="card">
            <h2>🚀 Tạo đơn tăng tương tác</h2>
            <form method="POST" id="orderForm">
              <label>Chọn gói dịch vụ (TikTok / Facebook / Shopee)</label>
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
              <p style="color:#94a3b8;font-size:14px;">Vui lòng <a href="/login" style="color:#38bdf8;">đăng nhập</a> để xem lịch sử đơn hàng.</p>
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
        services=services,
        orders=orders,
        user=user,
    )
    return render_template_string(BASE_HTML, content=body, user=user)


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
    if request.method == "POST" and request.form.get("action") == "topup":
        uname = request.form.get("username", "").strip().lower()
        amount = int(request.form.get("amount", 0))
        u = User.query.filter_by(username=uname).first()
        if not u or amount <= 0:
            flash("Tài khoản hoặc số tiền nạp không hợp lệ!", "error")
        else:
            u.balance += amount
            db.session.commit()
            flash(f"Đã cộng {amount:,}đ cho {u.username}. Số dư mới: {u.balance:,}đ.", "success")
        return redirect(url_for("admin"))

    all_orders = Order.query.order_by(Order.id.desc()).all()
    users = User.query.order_by(User.id.asc()).all()

    body = render_template_string(
        """
        <div class="grid">
          <div class="card">
            <h2>💰 Nạp tiền cho thành viên</h2>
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
        users=users,
    )
    return render_template_string(BASE_HTML, content=body, user=current_user())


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
            o.user.balance += o.total_price
            flash(f"Đã hủy đơn #{o.id} và hoàn {o.total_price:,}đ cho {o.user.username}.", "success")
        db.session.commit()
    return redirect(url_for("admin"))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
