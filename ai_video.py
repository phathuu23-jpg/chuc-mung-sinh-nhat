import os
import re
import time
from typing import Any, Dict, List
from urllib.parse import quote

import requests
from google import genai
from google.genai import types

VIDEO_EXTS = (".mp4", ".webm", ".mov", ".m4v", ".avi", ".mkv")

RECOMMENDED_HF_REPOS = [
    {
        "repo_id": "nateraw/kinetics-mini",
        "label": "Kinetics Mini (Clip hành động / sinh hoạt)",
    },
    {
        "repo_id": "sayakpaul/ucf101-subset",
        "label": "UCF101 Subset (Thể thao / kỹ năng / chuyển động)",
    },
    {
        "repo_id": "raushan-turk/Video-Dataset-Sample",
        "label": "Video Dataset Sample (Clip mẫu đa dạng)",
    },
]


def _get_gemini_client() -> genai.Client:
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("Thiếu biến môi trường GEMINI_API_KEY trên Render.")
    return genai.Client(api_key=api_key)


def refine_video_prompt(prompt: str, title: str = "") -> str:
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        return ""
    try:
        client = _get_gemini_client()
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=(
                "Chuyển mô tả video sau thành 1 prompt ngắn gọn, chi tiết bằng tiếng Anh "
                "phù hợp để tạo video AI (nêu rõ chủ thể, bối cảnh, ánh sáng, chuyển động camera). "
                "Chỉ trả về đúng 1 đoạn prompt, không giải thích thêm:\n"
                f"Tiêu đề: {title}\nMô tả: {clean_prompt}"
            ),
        )
        if resp and getattr(resp, "text", None):
            candidate = resp.text.strip().strip('"')
            if candidate:
                return candidate
    except Exception:
        pass
    return clean_prompt


def _extract_video_uri(obj: Any) -> str:
    if not obj:
        return ""
    generated_videos = getattr(getattr(obj, "response", None), "generated_videos", None) or []
    for item in generated_videos:
        video_obj = getattr(item, "video", None)
        uri = (getattr(video_obj, "uri", None) or "").strip()
        if uri:
            return uri
    return ""


def generate_video_with_ai(prompt: str, title: str = "") -> Dict[str, Any]:
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Prompt mô tả video AI không được để trống.")

    client = _get_gemini_client()
    refined_prompt = refine_video_prompt(clean_prompt, title=title)

    if not hasattr(client, "models") or not hasattr(client.models, "generate_videos"):
        raise RuntimeError(
            f"SDK/API hiện tại chưa hỗ trợ tạo video trực tiếp. Prompt gợi ý: {refined_prompt}"
        )

    try:
        operation = client.models.generate_videos(
            model="veo-2.0-generate-001",
            prompt=refined_prompt,
            config=types.GenerateVideosConfig(
                aspect_ratio="16:9",
                number_of_videos=1,
            ),
        )

        uri = _extract_video_uri(operation)
        if not uri and hasattr(client, "operations") and hasattr(client.operations, "get"):
            deadline = time.monotonic() + 45.0
            while time.monotonic() < deadline:
                if getattr(operation, "done", False):
                    break
                time.sleep(3.0)
                operation = client.operations.get(operation)
                op_error = getattr(operation, "error", None)
                if op_error:
                    raise RuntimeError(f"Tiến trình tạo video báo lỗi: {op_error}")
                uri = _extract_video_uri(operation)
                if uri:
                    break

        if uri:
            return {
                "video_url": uri,
                "poster_url": "",
                "refined_prompt": refined_prompt,
                "note": "Đã tạo video thành công.",
            }

        raise RuntimeError(
            "Video đang xử lý lâu hơn thời gian chờ hoặc tài khoản chưa mở quyền xuất file video trực tiếp. "
            f"Prompt tối ưu để bạn dùng: {refined_prompt}"
        )
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(
            f"Không thể tạo video AI trực tiếp ({str(exc)[:180]}). "
            f"Prompt tối ưu để bạn dùng: {refined_prompt}"
        )


def _build_hf_resolve_url(repo_id: str, file_path: str, branch: str = "main") -> str:
    safe_repo = "/".join(part.strip("/") for part in repo_id.strip().split("/") if part.strip())
    safe_path = "/".join(quote(part, safe="") for part in file_path.lstrip("/").split("/"))
    return f"https://huggingface.co/datasets/{safe_repo}/resolve/{branch}/{safe_path}?download=true"


def _humanize_title_from_path(file_path: str, index: int) -> str:
    base = os.path.basename(file_path)
    stem, _ = os.path.splitext(base)
    cleaned = re.sub(r"[_\-]+", " ", stem).strip()
    if not cleaned or cleaned.isdigit():
        return f"Clip Phim Mẫu #{index}"
    return cleaned.title()


def _fetch_hf_tree(clean_repo: str) -> tuple[list[Any], str]:
    last_status = None
    for branch in ("main", "master"):
        api_url = f"https://huggingface.co/api/datasets/{clean_repo}/tree/{branch}?recursive=true"
        resp = requests.get(api_url, timeout=15)
        last_status = resp.status_code
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list):
                return data, branch
    if last_status == 404:
        raise RuntimeError(f"Không tìm thấy dataset '{clean_repo}' trên Hugging Face Hub.")
    raise RuntimeError(f"Lỗi khi truy cập Hugging Face Hub (HTTP {last_status}).")


def list_videos_with_descriptions(repo_id: str, limit: int = 24) -> List[Dict[str, str]]:
    clean_repo = (repo_id or "").strip()
    if not clean_repo or "/" not in clean_repo:
        raise ValueError("Repo ID không hợp lệ. Vui lòng nhập theo định dạng owner/dataset_name.")

    entries, branch = _fetch_hf_tree(clean_repo)

    text_notes: Dict[str, str] = {}
    video_paths: List[str] = []

    for item in entries:
        if not isinstance(item, dict):
            continue
        if item.get("type") and item.get("type") != "file":
            continue
        path = (item.get("path") or "").strip()
        if not path:
            continue
        lower = path.lower()
        if lower.endswith(VIDEO_EXTS):
            video_paths.append(path)
        elif lower.endswith((".txt", ".md", ".caption")):
            stem, _ = os.path.splitext(lower)
            text_notes[stem] = path

    if not video_paths:
        raise RuntimeError(
            f"Dataset '{clean_repo}' không chứa file video trực tiếp (.mp4, .webm, .mov...). "
            "Hãy chọn một dataset gợi ý hoặc thử repo khác có file video."
        )

    results: List[Dict[str, str]] = []
    selected_paths = video_paths[:limit]

    for idx, vpath in enumerate(selected_paths, start=1):
        stem, _ = os.path.splitext(vpath.lower())
        description = f"Video lấy từ dataset Hugging Face: {clean_repo} ({os.path.basename(vpath)})."

        note_path = text_notes.get(stem)
        if note_path and idx <= 12:
            try:
                note_url = _build_hf_resolve_url(clean_repo, note_path, branch=branch)
                n_resp = requests.get(note_url, timeout=4)
                if n_resp.status_code == 200 and n_resp.text.strip():
                    description = n_resp.text.strip()[:400]
            except Exception:
                pass

        results.append(
            {
                "title": _humanize_title_from_path(vpath, idx),
                "description": description,
                "video_url": _build_hf_resolve_url(clean_repo, vpath, branch=branch),
                "file_path": vpath,
            }
        )

    return results
