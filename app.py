from datetime import datetime, timezone
import re
import unicodedata
from typing import Any, Dict, Optional

from flask import Blueprint, jsonify, request, session
from flask_login import current_user, login_required
from sqlalchemy import or_

from storage import db
from models import Episode, Movie, Rating, WatchHistory

api_bp = Blueprint("api_bp", __name__)


def remove_accents(text: str) -> str:
    """Chuẩn hóa chuỗi tiếng Việt về dạng chữ thường không dấu để tìm kiếm."""
    if not text:
        return ""
    text = text.replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn").lower().strip()


def _get_json_payload() -> Dict[str, Any]:
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return data
    if request.form:
        return dict(request.form)
    return {}


def _get_guest_session_key() -> str:
    key = session.get("guest_watch_key")
    if not key:
        import uuid
        key = f"guest_{uuid.uuid4().hex[:16]}"
        session["guest_watch_key"] = key
    return key


def _recalculate_movie_rating(movie: Movie) -> None:
    """Tính lại điểm đánh giá trung bình thật và tổng số lượt đánh giá của phim."""
    ratings = Rating.query.filter_by(movie_id=movie.id).all()
    count = len(ratings)
    if count == 0:
        movie.rating_count = 0
        movie.rating_avg = 0.0
    else:
        total_stars = sum(int(r.stars or 0) for r in ratings)
        movie.rating_count = count
        movie.rating_avg = round(total_stars / count, 1)


@api_bp.get("/api/search/suggest")
def api_search_suggest():
    """Gợi ý tìm kiếm phim nhanh khi gõ, hỗ trợ tiếng Việt không dấu."""
    raw_q = (request.args.get("q") or "").strip()
    if not raw_q:
        return jsonify({"results": []})

    norm_q = remove_accents(raw_q)
    like_raw = f"%{raw_q}%"
    like_norm = f"%{norm_q}%"

    now_utc = datetime.now(timezone.utc)
    base_query = Movie.query.filter(
        Movie.publish_status == "published",
        or_(Movie.published_at.is_(None), Movie.published_at <= now_utc),
    )

    # Ưu tiên tìm trên search_text (không dấu), fallback title_vi / title_en
    candidates = (
        base_query.filter(
            or_(
                Movie.search_text.ilike(like_norm),
                Movie.title_vi.ilike(like_raw),
                Movie.title_en.ilike(like_raw),
            )
        )
        .order_by(Movie.views_count.desc(), Movie.id.desc())
        .limit(20)
        .all()
    )

    # Lọc/sắp xếp bổ sung để đảm bảo khớp chính xác không dấu kể cả khi DB cũ chưa rebuild search_text
    scored = []
    for m in candidates:
        haystack = m.search_text or remove_accents(f"{m.title_vi} {m.title_en} {m.description or ''}")
        if norm_q and norm_q not in haystack and raw_q.lower() not in (m.title_vi or "").lower():
            continue
        starts_bonus = 1 if (
            remove_accents(m.title_vi).startswith(norm_q)
            or remove_accents(m.title_en).startswith(norm_q)
        ) else 0
        scored.append((starts_bonus, m.views_count or 0, m))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    top_movies = [item[2] for item in scored[:8]]

    results = [
        {
            "id": m.id,
            "slug": m.slug,
            "title_vi": m.title_vi,
            "title_en": m.title_en or "",
            "poster_url": m.poster_url or "",
            "release_year": m.release_year,
            "status": m.status,
            "rating_avg": round(float(m.rating_avg or 0.0), 1),
        }
        for m in top_movies
    ]
    return jsonify({"results": results})


@api_bp.post("/api/watch/progress")
def api_watch_progress():
    """Lưu vị trí đang xem của người dùng và cập nhật lượt xem hợp lệ."""
    data = _get_json_payload()

    try:
        movie_id = int(data.get("movie_id") or 0)
    except (TypeError, ValueError):
        movie_id = 0

    if movie_id <= 0:
        return jsonify({"ok": False, "error": "movie_id không hợp lệ."}), 400

    movie = Movie.query.get(movie_id)
    if not movie:
        return jsonify({"ok": False, "error": "Không tìm thấy phim."}), 404

    episode_id: Optional[int] = None
    if data.get("episode_id") not in (None, "", "null"):
        try:
            episode_id = int(data.get("episode_id"))
        except (TypeError, ValueError):
            episode_id = None

    try:
        position_sec = max(0, int(float(data.get("position_sec") or 0)))
    except (TypeError, ValueError):
        position_sec = 0

    try:
        duration_sec = max(0, int(float(data.get("duration_sec") or 0)))
    except (TypeError, ValueError):
        duration_sec = 0

    if duration_sec > 0 and position_sec > duration_sec:
        position_sec = duration_sec

    is_auth = bool(getattr(current_user, "is_authenticated", False))
    user_id = getattr(current_user, "id", None) if is_auth else None
    guest_key = None if is_auth else _get_guest_session_key()

    # Tìm bản ghi lịch sử xem gần nhất của phim này
    if is_auth and user_id is not None:
        history = (
            WatchHistory.query.filter_by(user_id=user_id, movie_id=movie.id)
            .order_by(WatchHistory.updated_at.desc(), WatchHistory.id.desc())
            .first()
        )
    else:
        # Nếu model WatchHistory có cột guest_key thì lọc theo guest_key, ngược lại lưu session
        if hasattr(WatchHistory, "guest_key"):
            history = (
                WatchHistory.query.filter_by(guest_key=guest_key, movie_id=movie.id)
                .order_by(WatchHistory.updated_at.desc(), WatchHistory.id.desc())
                .first()
            )
        else:
            history = None

    counted_view = False
    view_session_flag = f"viewed_movie_{movie.id}_{episode_id or 0}"

    # Tăng lượt xem khi người dùng thực sự xem >= 10 giây và chưa tính trong phiên này
    if position_sec >= 10 and not session.get(view_session_flag):
        movie.views_count = int(movie.views_count or 0) + 1
        session[view_session_flag] = True
        counted_view = True

    if is_auth and user_id is not None:
        if not history:
            history = WatchHistory(
                user_id=user_id,
                movie_id=movie.id,
                episode_id=episode_id,
                position_sec=position_sec,
                duration_sec=duration_sec,
            )
            db.session.add(history)
        else:
            history.episode_id = episode_id or history.episode_id
            history.position_sec = position_sec
            if duration_sec > 0:
                history.duration_sec = duration_sec
            history.updated_at = datetime.now(timezone.utc)
    else:
        # Lưu tạm cho khách chưa đăng nhập qua session để vẫn nhớ vị trí xem
        guest_prog = session.get("guest_watch_progress") or {}
        guest_prog[f"{movie.id}:{episode_id or 0}"] = {
            "movie_id": movie.id,
            "episode_id": episode_id,
            "position_sec": position_sec,
            "duration_sec": duration_sec,
        }
        session["guest_watch_progress"] = guest_prog

    try:
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        return jsonify({"ok": False, "error": f"Lỗi lưu tiến độ xem: {exc}"}), 500

    return jsonify(
        {
            "ok": True,
            "movie_id": movie.id,
            "episode_id": episode_id,
            "position_sec": position_sec,
            "duration_sec": duration_sec,
            "views_count": movie.views_count,
            "counted_view": counted_view,
        }
    )


@api_bp.post("/api/movies/<int:movie_id>/rate")
def api_rate_movie(movie_id: int):
    """Lưu đánh giá sao thật (1..5) theo tài khoản và cập nhật điểm trung bình phim."""
    if not getattr(current_user, "is_authenticated", False):
        return jsonify({"ok": False, "error": "Vui lòng đăng nhập để đánh giá sao."}), 401

    movie = Movie.query.get(movie_id)
    if not movie:
        return jsonify({"ok": False, "error": "Không tìm thấy phim."}), 404

    data = _get_json_payload()
    try:
        stars = int(data.get("stars") or 0)
    except (TypeError, ValueError):
        stars = 0

    if stars < 1 or stars > 5:
        return jsonify({"ok": False, "error": "Số sao phải nằm trong khoảng từ 1 đến 5."}), 400

    user_id = current_user.id
    existing_rating = Rating.query.filter_by(user_id=user_id, movie_id=movie.id).first()
    if existing_rating:
        existing_rating.stars = stars
        if hasattr(existing_rating, "updated_at"):
            existing_rating.updated_at = datetime.now(timezone.utc)
    else:
        new_rating = Rating(user_id=user_id, movie_id=movie.id, stars=stars)
        db.session.add(new_rating)

    db.session.flush()
    _recalculate_movie_rating(movie)

    try:
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        return jsonify({"ok": False, "error": f"Lỗi lưu đánh giá: {exc}"}), 500

    return jsonify(
        {
            "ok": True,
            "movie_id": movie.id,
            "user_rating": stars,
            "rating_avg": movie.rating_avg,
            "rating_count": movie.rating_count,
        }
    )
