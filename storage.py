import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR / "data"))
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", BASE_DIR / "static" / "uploads"))
DATA_FILE = DATA_DIR / "videos.json"
BACKUP_FILE = DATA_DIR / "videos.backup.json"

DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:  # pragma: no cover
    psycopg2 = None
    RealDictCursor = None

try:
    import cloudinary
    import cloudinary.uploader
except ImportError:  # pragma: no cover
    cloudinary = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _slugify_filename(name: str, default: str = "media") -> str:
    stem = Path(name or default).stem
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", stem).strip("_").lower()
    return (clean or default)[:50]


def _cloudinary_ready() -> bool:
    if not cloudinary:
        return False
    cloud_url = (os.getenv("CLOUDINARY_URL") or "").strip()
    cloud_name = (os.getenv("CLOUDINARY_CLOUD_NAME") or "").strip()
    api_key = (os.getenv("CLOUDINARY_API_KEY") or "").strip()
    api_secret = (os.getenv("CLOUDINARY_API_SECRET") or "").strip()
    if cloud_url:
        cloudinary.config(cloudinary_url=cloud_url, secure=True)
        return True
    if cloud_name and api_key and api_secret:
        cloudinary.config(
            cloud_name=cloud_name,
            api_key=api_key,
            api_secret=api_secret,
            secure=True,
        )
        return True
    return False


def publish_media(source: str, resource_type: str = "auto", folder: str = "cineai") -> str:
    """Đưa file cục bộ hoặc URL ngoài về link sử dụng được ổn định (ưu tiên Cloudinary nếu có)."""
    val = (source or "").strip()
    if not val:
        return ""

    if val.startswith("http://") or val.startswith("https://"):
        return val

    local_path = Path(val)
    if not local_path.exists() or not local_path.is_file():
        return val

    if _cloudinary_ready():
        try:
            res = cloudinary.uploader.upload(
                str(local_path),
                resource_type=resource_type,
                folder=folder,
            )
            secure_url = res.get("secure_url") or res.get("url")
            if secure_url:
                return str(secure_url)
        except Exception:
            pass

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    ext = local_path.suffix.lower() or (".mp4" if resource_type == "video" else ".jpg")
    safe_name = f"{_slugify_filename(local_path.name)}_{int(time.time())}_{uuid.uuid4().hex[:6]}{ext}"
    dest = UPLOAD_DIR / safe_name
    if local_path.resolve() != dest.resolve():
        dest.write_bytes(local_path.read_bytes())
    return f"/static/uploads/{safe_name}"


def normalize_video_record(raw: dict[str, Any], default_sort: int = 0) -> dict[str, Any]:
    title = re.sub(r"\s+", " ", str(raw.get("title") or "Video chưa đặt tên")).strip()[:180]
    description = str(raw.get("description") or "").strip()[:1000]
    video_url = str(raw.get("video_url") or "").strip()
    poster_url = str(raw.get("poster_url") or "").strip()
    category = re.sub(r"\s+", " ", str(raw.get("category") or "Tổng hợp")).strip()[:60] or "Tổng hợp"
    source_type = str(raw.get("source_type") or "link").strip().lower()[:30] or "link"
    created_at = str(raw.get("created_at") or "").strip() or _now_iso()

    try:
        views = max(0, int(raw.get("views") or 0))
    except (TypeError, ValueError):
        views = 0

    try:
        sort_order = int(raw.get("sort_order") if raw.get("sort_order") is not None else default_sort)
    except (TypeError, ValueError):
        sort_order = default_sort

    try:
        is_published = bool(raw.get("is_published", True))
    except Exception:
        is_published = True

    vid_id = str(raw.get("id") or "").strip() or uuid.uuid4().hex[:12]

    return {
        "id": vid_id,
        "title": title or "Video chưa đặt tên",
        "description": description,
        "video_url": video_url,
        "poster_url": poster_url,
        "category": category,
        "source_type": source_type,
        "views": views,
        "sort_order": sort_order,
        "is_published": is_published,
        "created_at": created_at,
    }


def _use_pg() -> bool:
    return bool(DATABASE_URL and psycopg2 is not None)


def _pg_conn():
    dsn = DATABASE_URL
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://") :]
    return psycopg2.connect(dsn, cursor_factory=RealDictCursor)


def _ensure_storage() -> None:
    if _use_pg():
        with _pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS videos (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        description TEXT NOT NULL DEFAULT '',
                        video_url TEXT NOT NULL,
                        poster_url TEXT NOT NULL DEFAULT '',
                        category TEXT NOT NULL DEFAULT 'Tổng hợp',
                        source_type TEXT NOT NULL DEFAULT 'link',
                        views INTEGER NOT NULL DEFAULT 0,
                        sort_order INTEGER NOT NULL DEFAULT 0,
                        is_published BOOLEAN NOT NULL DEFAULT TRUE,
                        created_at TEXT NOT NULL
                    )
                    """
                )
        return

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not DATA_FILE.exists():
        _write_json_atomic(DATA_FILE, [])


def _write_json_atomic(target: Path, payload: list[dict[str, Any]]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp_file = target.with_suffix(".tmp")
    tmp_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_file.replace(target)
    try:
        BACKUP_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _read_json_list() -> list[dict[str, Any]]:
    _ensure_storage()
    for candidate in (DATA_FILE, BACKUP_FILE):
        if candidate.exists():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return [normalize_video_record(item, idx) for idx, item in enumerate(data)]
            except Exception:
                continue
    return []


def list_videos(
    *,
    q: str = "",
    category: str = "",
    source_type: str = "",
    include_hidden: bool = False,
) -> list[dict[str, Any]]:
    q_norm = (q or "").strip().lower()
    cat_norm = (category or "").strip().lower()
    src_norm = (source_type or "").strip().lower()

    if _use_pg():
        _ensure_storage()
        clauses: list[str] = []
        params: list[Any] = []
        if not include_hidden:
            clauses.append("is_published = TRUE")
        if cat_norm and cat_norm != "all":
            clauses.append("LOWER(category) = %s")
            params.append(cat_norm)
        if src_norm and src_norm != "all":
            clauses.append("LOWER(source_type) = %s")
            params.append(src_norm)
        if q_norm:
            clauses.append("(LOWER(title) LIKE %s OR LOWER(description) LIKE %s OR LOWER(category) LIKE %s)")
            like_val = f"%{q_norm}%"
            params.extend([like_val, like_val, like_val])

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM videos {where_sql} ORDER BY sort_order ASC, created_at DESC"
        with _pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
        return [normalize_video_record(dict(r), idx) for idx, r in enumerate(rows)]

    items = _read_json_list()
    items.sort(key=lambda x: (x["sort_order"], x["created_at"]), reverse=False)
    filtered: list[dict[str, Any]] = []
    for item in items:
        if not include_hidden and not item["is_published"]:
            continue
        if cat_norm and cat_norm != "all" and item["category"].lower() != cat_norm:
            continue
        if src_norm and src_norm != "all" and item["source_type"].lower() != src_norm:
            continue
        if q_norm:
            hay = f"{item['title']} {item['description']} {item['category']}".lower()
            if q_norm not in hay:
                continue
        filtered.append(item)
    return filtered


def get_video(video_id: str) -> dict[str, Any] | None:
    vid = (video_id or "").strip()
    if not vid:
        return None

    if _use_pg():
        _ensure_storage()
        with _pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM videos WHERE id = %s", (vid,))
                row = cur.fetchone()
        return normalize_video_record(dict(row)) if row else None

    for item in _read_json_list():
        if item["id"] == vid:
            return item
    return None


def add_video(payload: dict[str, Any]) -> dict[str, Any]:
    _ensure_storage()
    video_url = publish_media(str(payload.get("video_url") or ""), resource_type="video")
    poster_url = publish_media(str(payload.get("poster_url") or ""), resource_type="image")
    if not video_url:
        raise ValueError("Thiếu đường dẫn hoặc tệp video hợp lệ.")

    record = normalize_video_record(
        {
            **payload,
            "video_url": video_url,
            "poster_url": poster_url,
        }
    )

    if _use_pg():
        with _pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO videos (
                        id, title, description, video_url, poster_url,
                        category, source_type, views, sort_order, is_published, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        record["id"],
                        record["title"],
                        record["description"],
                        record["video_url"],
                        record["poster_url"],
                        record["category"],
                        record["source_type"],
                        record["views"],
                        record["sort_order"],
                        record["is_published"],
                        record["created_at"],
                    ),
                )
        return record

    items = _read_json_list()
    items.insert(0, record)
    _write_json_atomic(DATA_FILE, items)
    return record


def add_videos_bulk(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    added: list[dict[str, Any]] = []
    for p in payloads:
        if not (p.get("video_url") or "").strip():
            continue
        added.append(add_video(p))
    return added


def update_video(video_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    _ensure_storage()
    current = get_video(video_id)
    if not current:
        return None

    merged = {**current}
    for key in ("title", "description", "category", "source_type", "poster_url", "video_url", "is_published", "sort_order"):
        if key in updates and updates[key] is not None:
            merged[key] = updates[key]

    if "video_url" in updates and updates["video_url"]:
        merged["video_url"] = publish_media(str(updates["video_url"]), resource_type="video")
    if "poster_url" in updates and updates["poster_url"]:
        merged["poster_url"] = publish_media(str(updates["poster_url"]), resource_type="image")

    normalized = normalize_video_record(merged, default_sort=current["sort_order"])

    if _use_pg():
        with _pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE videos SET
                        title = %s,
                        description = %s,
                        video_url = %s,
                        poster_url = %s,
                        category = %s,
                        source_type = %s,
                        sort_order = %s,
                        is_published = %s
                    WHERE id = %s
                    """,
                    (
                        normalized["title"],
                        normalized["description"],
                        normalized["video_url"],
                        normalized["poster_url"],
                        normalized["category"],
                        normalized["source_type"],
                        normalized["sort_order"],
                        normalized["is_published"],
                        normalized["id"],
                    ),
                )
        return normalized

    items = _read_json_list()
    for idx, item in enumerate(items):
        if item["id"] == normalized["id"]:
            items[idx] = normalized
            break
    _write_json_atomic(DATA_FILE, items)
    return normalized


def delete_video(video_id: str) -> bool:
    _ensure_storage()
    vid = (video_id or "").strip()
    if not vid:
        return False

    if _use_pg():
        with _pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM videos WHERE id = %s", (vid,))
                return cur.rowcount > 0

    items = _read_json_list()
    new_items = [x for x in items if x["id"] != vid]
    if len(new_items) == len(items):
        return False
    _write_json_atomic(DATA_FILE, new_items)
    return True


def increment_views(video_id: str) -> int:
    _ensure_storage()
    vid = (video_id or "").strip()
    if not vid:
        return 0

    if _use_pg():
        with _pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE videos SET views = views + 1 WHERE id = %s RETURNING views",
                    (vid,),
                )
                row = cur.fetchone()
        return int(row["views"]) if row else 0

    items = _read_json_list()
    updated_views = 0
    for idx, item in enumerate(items):
        if item["id"] == vid:
            item["views"] = int(item.get("views") or 0) + 1
            updated_views = item["views"]
            items[idx] = item
            break
    if updated_views:
        _write_json_atomic(DATA_FILE, items)
    return updated_views


def list_categories() -> list[str]:
    videos = list_videos(include_hidden=False)
    cats = sorted({v["category"] for v in videos if v.get("category")})
    return cats
