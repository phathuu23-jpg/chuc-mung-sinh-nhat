import os
import re
import time
from urllib.parse import quote, urlparse
import requests

RECOMMENDED_HF_REPOS = [
    "HuggingFaceM4/FineVision",
    "nateraw/kinetics-mini",
    "friedenberg/UCF101",
]

VIDEO_EXTS = (".mp4", ".webm", ".mov", ".m3u8", ".mkv")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
DEFAULT_VIDEO_MODEL = "Wan-AI/Wan2.1-T2V-1.3B"


def _hf_headers() -> dict:
    token = (os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or "").strip()
    headers = {"User-Agent": "CineAI-Video-Fetcher/2.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def normalize_repo_id(repo_input: str) -> str:
    raw = (repo_input or "").strip().strip("/")
    if not raw:
        return ""

    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urlparse(raw)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 3 and parts[0] == "datasets":
            return f"{parts[1]}/{parts[2]}"
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"

    if raw.startswith("datasets/"):
        parts = [p for p in raw.split("/") if p]
        if len(parts) >= 3:
            return f"{parts[1]}/{parts[2]}"

    return raw


def _resolve_hf_url(repo_id: str, path_or_url: str, branch: str = "main") -> str:
    val = (path_or_url or "").strip()
    if not val:
        return ""
    if val.startswith("http://") or val.startswith("https://"):
        return val

    clean_path = val.lstrip("/")
    if clean_path.startswith("datasets/"):
        return f"https://huggingface.co/{clean_path}"

    encoded_path = quote(clean_path, safe="/")
    return f"https://huggingface.co/datasets/{repo_id}/resolve/{branch}/{encoded_path}"


def _format_title(file_path: str) -> str:
    stem = os.path.splitext(os.path.basename(file_path))[0]
    cleaned = re.sub(r"[_\-]+", " ", stem).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return "Video Hugging Face"
    return cleaned[:180].capitalize()


def _request_with_retry(
    method: str,
    url: str,
    headers: dict,
    json_payload: dict | None = None,
    timeout: int = 25,
    retries: int = 2,
) -> requests.Response:
    last_exc = None
    for attempt in range(retries + 1):
        try:
            resp = requests.request(
                method=method,
                url=url,
                headers=headers,
                json=json_payload,
                timeout=timeout,
            )
            if resp.status_code in (429, 502, 503, 504) and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
            else:
                raise ConnectionError(
                    f"Không thể kết nối tới Hugging Face sau {retries + 1} lần thử: {exc}"
                ) from exc
    raise last_exc  # type: ignore[misc]


def list_videos_with_descriptions(
    repo_id: str,
    limit: int = 24,
    branch: str = "main",
    recursive: bool = True,
    keyword: str = "",
) -> list[dict]:
    repo = normalize_repo_id(repo_id)
    if not repo or "/" not in repo:
        raise ValueError(
            "Vui lòng nhập đúng dataset Hugging Face (ví dụ: tac-gia/ten-dataset hoặc dán link dataset)."
        )

    safe_limit = max(1, min(int(limit or 24), 100))
    kw = (keyword or "").strip().lower()
    query_param = "?recursive=true" if recursive else ""
    api_url = f"https://huggingface.co/api/datasets/{repo}/tree/{branch}{query_param}"

    resp = _request_with_retry("GET", api_url, headers=_hf_headers(), timeout=25)

    if resp.status_code in (401, 403):
        raise PermissionError(
            f"Dataset '{repo}' riêng tư hoặc yêu cầu xác thực. Hãy kiểm tra biến HF_TOKEN trên Render."
        )
    if resp.status_code == 404:
        raise FileNotFoundError(
            f"Không tìm thấy dataset '{repo}' (nhánh '{branch}') trên Hugging Face."
        )
    resp.raise_for_status()

    entries = resp.json()
    if not isinstance(entries, list):
        raise ValueError("Dữ liệu trả về từ Hugging Face không đúng định dạng danh sách file.")

    image_lookup: dict[str, str] = {}
    folder_covers: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "file":
            continue
        p = (entry.get("path") or "").strip()
        lower_p = p.lower()
        if lower_p.endswith(IMAGE_EXTS):
            stem_lower = os.path.splitext(lower_p)[0]
            image_lookup[stem_lower] = p
            folder = os.path.dirname(lower_p)
            base_name = os.path.splitext(os.path.basename(lower_p))[0]
            if base_name in ("cover", "poster", "thumbnail", "thumb") and folder not in folder_covers:
                folder_covers[folder] = p

    items: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "file":
            continue

        path = (entry.get("path") or "").strip()
        lower_path = path.lower()
        if not lower_path.endswith(VIDEO_EXTS):
            continue

        title = _format_title(path)
        if kw and kw not in path.lower() and kw not in title.lower():
            continue

        video_url = _resolve_hf_url(repo, path, branch=branch)
        stem_lower = os.path.splitext(lower_path)[0]
        folder_lower = os.path.dirname(lower_path)
        matched_img = image_lookup.get(stem_lower) or folder_covers.get(folder_lower, "")
        poster_url = _resolve_hf_url(repo, matched_img, branch=branch) if matched_img else ""

        size_bytes = entry.get("size") or 0
        size_mb = round(size_bytes / (1024 * 1024), 2) if isinstance(size_bytes, (int, float)) and size_bytes > 0 else None
        size_note = f" • {size_mb} MB" if size_mb else ""

        items.append(
            {
                "title": title,
                "description": f"Nguồn Hugging Face: {repo} ({path}{size_note})",
                "video_url": video_url,
                "poster_url": poster_url,
                "source_type": "huggingface",
                "category": "Hugging Face",
            }
        )

        if len(items) >= safe_limit:
            break

    if not items:
        raise ValueError(
            f"Không tìm thấy file video phù hợp ({', '.join(VIDEO_EXTS)}) trong '{repo}'."
        )

    return items


def generate_video_with_ai(prompt: str, title: str = "", save_dir: str = "/tmp") -> dict:
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Prompt tạo video AI không được để trống.")

    token = (os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(
            "Chưa cấu hình HF_TOKEN trên Render. Hãy thêm biến môi trường HF_TOKEN."
        )

    model_id = (os.getenv("HF_VIDEO_MODEL") or DEFAULT_VIDEO_MODEL).strip()
    api_url = f"https://router.huggingface.co/hf-inference/models/{model_id}"

    resp = _request_with_retry(
        "POST",
        api_url,
        headers=_hf_headers(),
        json_payload={"inputs": clean_prompt},
        timeout=90,
        retries=1,
    )

    if resp.status_code in (401, 403):
        raise PermissionError("HF_TOKEN không hợp lệ hoặc chưa được cấp quyền Inference Providers.")
    if resp.status_code == 503:
        raise RuntimeError(f"Model '{model_id}' đang khởi động. Vui lòng thử lại sau 30–60 giây.")
    if not resp.ok:
        raise RuntimeError(f"Lỗi tạo video AI ({resp.status_code}): {resp.text[:200]}")

    content_type = (resp.headers.get("Content-Type") or "").lower()
    if "application/json" in content_type:
        data = resp.json()
        video_url = data.get("url") or data.get("video_url") or ""
        if not video_url:
            raise RuntimeError(f"API trả về JSON nhưng không có link video: {data}")
    else:
        os.makedirs(save_dir, exist_ok=True)
        safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (title or clean_prompt)[:40]).strip("_") or "ai_video"
        filename = f"{safe_slug}_{int(time.time())}.mp4"
        file_path = os.path.join(save_dir, filename)
        with open(file_path, "wb") as f:
            f.write(resp.content)
        video_url = file_path

    final_title = (title or "").strip() or _format_title(clean_prompt[:60])
    return {
        "title": final_title,
        "description": f"Video tạo bởi AI ({model_id}): {clean_prompt}",
        "video_url": video_url,
        "poster_url": "",
        "source_type": "ai",
        "category": "AI Generated",
    }
