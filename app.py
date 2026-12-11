import math
import os
import tempfile
from functools import wraps
from pathlib import Path
from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from ai_video import RECOMMENDED_HF_REPOS, generate_video_with_ai, list_videos_with_descriptions
import storage

app = Flask(__name__)
app.secret_key = (os.getenv("SECRET_KEY") or "dev-secret-key-change-on-render").strip()

is_prod = bool(os.getenv("RENDER") or os.getenv("FLASK_ENV") == "production")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=is_prod,
    MAX_CONTENT_LENGTH=250 * 1024 * 1024,
)

ADMIN_USER = (os.getenv("ADMIN_USER") or "admin").strip()
ADMIN_PASS = (os.getenv("ADMIN_PASS") or "admin123").strip()
SITE_NAME = (os.getenv("SITE_NAME") or "CineAI").strip()


def is_admin() -> bool:
    return bool(session.get("is_admin"))


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not is_admin():
            flash("Vui lòng đăng nhập quyền quản trị.", "warning")
            return redirect(url_for("admin_login", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


@app.context_processor
def inject_globals():
    return {
        "site_name": SITE_NAME,
        "is_admin": is_admin(),
        "recommended_repos": RECOMMENDED_HF_REPOS,
    }


@app.get("/health")
@app.get("/healthz")
def health_check():
    return jsonify({"status": "ok", "service": SITE_NAME}), 200


@app.get("/")
def index():
    q = (request.args.get("q") or "").strip()
    category = (request.args.get("category") or "all").strip()
    source = (request.args.get("source") or "all").strip()
    try:
        page = max(1, int(request.args.get("page") or 1))
    except ValueError:
        page = 1
    per_page = 12

    all_matching = storage.list_videos(
        q=q,
        category=category,
        source_type=source,
        include_hidden=False,
    )
    total = len(all_matching)
    total_pages = max(1, math.ceil(total / per_page))
    page = min(page, total_pages)
    start = (page - 1) * per_page
    videos = all_matching[start : start + per_page]

    return render_template(
        "index.html",
        videos=videos,
        categories=storage.list_categories(),
        q=q,
        category=category,
        source=source,
        page=page,
        total_pages=total_pages,
        total=total,
    )


@app.get("/watch/<video_id>")
def watch(video_id: str):
    video = storage.get_video(video_id)
    if not video or (not video["is_published"] and not is_admin()):
        flash("Không tìm thấy video hoặc video đã bị ẩn.", "warning")
        return redirect(url_for("index"))

    viewed_ids = set(session.get("viewed_videos") or [])
    if video_id not in viewed_ids:
        video["views"] = storage.increment_views(video_id)
        viewed_ids.add(video_id)
        session["viewed_videos"] = list(viewed_ids)[-100:]

    related = [
        v for v in storage.list_videos(include_hidden=False) if v["id"] != video_id
    ][:8]

    return render_template("watch.html", video=video, related=related)


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if is_admin():
        return redirect(url_for("admin_dashboard"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = (request.form.get("password") or "").strip()
        if username == ADMIN_USER and password == ADMIN_PASS:
            session["is_admin"] = True
            flash("Đăng nhập quản trị thành công.", "success")
            next_url = request.args.get("next") or url_for("admin_dashboard")
            if not next_url.startswith("/"):
                next_url = url_for("admin_dashboard")
            return redirect(next_url)
        flash("Sai tài khoản hoặc mật khẩu quản trị.", "danger")

    return render_template("admin.html", mode="login")


@app.post("/admin/logout")
@login_required
def admin_logout():
    session.pop("is_admin", None)
    flash("Đã đăng xuất.", "info")
    return redirect(url_for("index"))


@app.get("/admin")
@login_required
def admin_dashboard():
    q = (request.args.get("q") or "").strip()
    videos = storage.list_videos(q=q, include_hidden=True)
    preview_items = session.pop("hf_preview", None)
    return render_template(
        "admin.html",
        mode="dashboard",
        videos=videos,
        q=q,
        preview_items=preview_items,
    )


@app.post("/admin/videos/add")
@login_required
def admin_add_video():
    title = (request.form.get("title") or "").strip()
    description = (request.form.get("description") or "").strip()
    category = (request.form.get("category") or "Tổng hợp").strip()
    video_url = (request.form.get("video_url") or "").strip()
    poster_url = (request.form.get("poster_url") or "").strip()
    is_published = request.form.get("is_published") == "on"

    temp_files: list[str] = []
    try:
        upload_file = request.files.get("video_file")
        if upload_file and upload_file.filename:
            suffix = Path(upload_file.filename).suffix or ".mp4"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                upload_file.save(tmp.name)
                temp_files.append(tmp.name)
                video_url = tmp.name

        poster_file = request.files.get("poster_file")
        if poster_file and poster_file.filename:
            suffix = Path(poster_file.filename).suffix or ".jpg"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                poster_file.save(tmp.name)
                temp_files.append(tmp.name)
                poster_url = tmp.name

        created = storage.add_video(
            {
                "title": title or (upload_file.filename if upload_file and upload_file.filename else "Video mới"),
                "description": description,
                "category": category,
                "video_url": video_url,
                "poster_url": poster_url,
                "source_type": "upload" if (upload_file and upload_file.filename) else "link",
                "is_published": is_published,
            }
        )
        flash(f"Đã thêm video: {created['title']}", "success")
    except Exception as exc:
        flash(f"Không thể thêm video: {exc}", "danger")
    finally:
        for p in temp_files:
            try:
                os.remove(p)
            except OSError:
                pass

    return redirect(url_for("admin_dashboard"))


@app.post("/admin/hf/scan")
@login_required
def admin_hf_scan():
    repo_input = (request.form.get("repo_id") or "").strip()
    keyword = (request.form.get("keyword") or "").strip()
    auto_import = request.form.get("auto_import") == "on"
    try:
        limit = int(request.form.get("limit") or 24)
    except ValueError:
        limit = 24

    try:
        items = list_videos_with_descriptions(repo_input, limit=limit, keyword=keyword)
        if auto_import:
            added = storage.add_videos_bulk(items)
            flash(f"Đã nhập thành công {len(added)} video từ Hugging Face.", "success")
        else:
            session["hf_preview"] = items
            flash(f"Tìm thấy {len(items)} video. Hãy chọn lưu vào danh sách bên dưới.", "info")
    except Exception as exc:
        flash(f"Lỗi quét Hugging Face: {exc}", "danger")

    return redirect(url_for("admin_dashboard"))


@app.post("/admin/hf/import")
@login_required
def admin_hf_import():
    selected_urls = request.form.getlist("selected_urls")
    titles = request.form.getlist("titles")
    descriptions = request.form.getlist("descriptions")
    posters = request.form.getlist("posters")
    all_urls = request.form.getlist("all_urls")

    selected_set = set(selected_urls)
    to_add: list[dict] = []
    for idx, url in enumerate(all_urls):
        if url in selected_set:
            to_add.append(
                {
                    "title": titles[idx] if idx < len(titles) else "Video Hugging Face",
                    "description": descriptions[idx] if idx < len(descriptions) else "",
                    "video_url": url,
                    "poster_url": posters[idx] if idx < len(posters) else "",
                    "source_type": "huggingface",
                    "category": "Hugging Face",
                }
            )

    if not to_add:
        flash("Bạn chưa chọn video nào để nhập.", "warning")
        return redirect(url_for("admin_dashboard"))

    added = storage.add_videos_bulk(to_add)
    flash(f"Đã lưu {len(added)} video vào thư viện.", "success")
    return redirect(url_for("admin_dashboard"))


@app.post("/admin/ai/generate")
@login_required
def admin_ai_generate():
    prompt = (request.form.get("prompt") or "").strip()
    title = (request.form.get("title") or "").strip()
    try:
        generated = generate_video_with_ai(prompt=prompt, title=title)
        temp_path = generated["video_url"]
        saved = storage.add_video(generated)
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        flash(f"Đã tạo và lưu video AI: {saved['title']}", "success")
    except Exception as exc:
        flash(f"Lỗi tạo video AI: {exc}", "danger")

    return redirect(url_for("admin_dashboard"))


@app.post("/admin/videos/<video_id>/update")
@login_required
def admin_update_video(video_id: str):
    title = (request.form.get("title") or "").strip()
    category = (request.form.get("category") or "Tổng hợp").strip()
    description = (request.form.get("description") or "").strip()
    poster_url = (request.form.get("poster_url") or "").strip()
    is_published = request.form.get("is_published") == "on"
    try:
        sort_order = int(request.form.get("sort_order") or 0)
    except ValueError:
        sort_order = 0

    updated = storage.update_video(
        video_id,
        {
            "title": title,
            "category": category,
            "description": description,
            "poster_url": poster_url,
            "is_published": is_published,
            "sort_order": sort_order,
        },
    )
    if updated:
        flash(f"Đã cập nhật: {updated['title']}", "success")
    else:
        flash("Không tìm thấy video để cập nhật.", "warning")
    return redirect(url_for("admin_dashboard"))


@app.post("/admin/videos/<video_id>/delete")
@login_required
def admin_delete_video(video_id: str):
    if storage.delete_video(video_id):
        flash("Đã xóa video.", "success")
    else:
        flash("Không tìm thấy video để xóa.", "warning")
    return redirect(url_for("admin_dashboard"))


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=not is_prod)
