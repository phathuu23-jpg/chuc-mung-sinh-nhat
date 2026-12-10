import os
import re
from typing import Any, Dict, List
from urllib.parse import quote

import requests
from google import genai
from google.genai import types

VIDEO_EXTS = (".mp4", ".webm", ".mov", ".m4v", ".avi", ".mkv")

# Danh sách dataset công khai gợi ý để lấy phim nhanh trên Hugging Face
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


def generate_video_with_ai(prompt: str, title: str = "") -> Dict[str, Any]:
    """
    Tạo kịch bản / gợi ý prompt tối ưu bằng Gemini và thử gọi Veo nếu khả dụng.
    Trả về dict gồm: video_url, poster_url, refined_prompt, note.
    """
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Prompt mô tả video AI không được để trống.")

    client = _get_gemini_client()

    # Tối ưu prompt tiếng Anh & tóm tắt cảnh quay bằng Gemini model chuẩn
    refined_prompt = clean_prompt
    try:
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
                refined_prompt = candidate
    except Exception:
        refined_prompt = clean_prompt

    # Thử gọi Veo (nếu project/API key của bạn đã mở quyền Veo)
    try:
        if hasattr(client, "models") and hasattr(client.models, "generate_videos"):
            operation = client.models.generate_videos(
                model="veo-2.0-generate-001",
                prompt=refined_prompt,
                config=types.GenerateVideosConfig(
                    aspect_ratio="16:9",
                    number_of_videos=1,
                ),
            )
            # Nếu trả về URI trực tiếp trong response/operation
            generated_videos = getattr(getattr(operation, "response", None), "generated_videos", None) or []
            if generated_videos:
                vid_obj = generated_videos[0]
                video_file = getattr(vid_obj, "video", None)
                uri = getattr(video_file, "uri", None)
                if uri:
                    return {
                        "video_url": uri,
                        "poster_url": "",
                        "refined_prompt": refined_prompt,
                        "note": "Đã tạo video qua Veo.",
                    }
    except Exception as exc:
        err_msg = str(exc)
        raise RuntimeError(
            "API Gemini hiện chưa trả về file video trực tiếp cho tài khoản này "
            f"(chi tiết: {err_msg[:180]}). Bạn có thể dùng prompt tối ưu bên dưới để tạo video ở công cụ AI ngoài rồi dán link/tải file ở mục 1."
        )

    raise RuntimeError(
        "Model tạo video chưa khả dụng trên API key hiện tại. Hãy dán link video MP4/YouTube hoặc tải file ở mục 1."
    )


def _build_hf_resolve_url(repo_id: str, file_path: str) -> str:
    safe_repo = "/".join(part.strip("/") for part in repo_id.strip().split("/") if part.strip())
    safe_path = "/".join(quote(part, safe="") for part in file_path.lstrip("/").split("/"))
    return f"https://huggingface.co/datasets/{safe_repo}/resolve/main/{safe_path}?download=true"


def _humanize_title_from_path(file_path: str, index: int) -> str:
    base = os.path.basename(file_path)
    stem, _ = os.path.splitext(base)
    cleaned = re.sub(r"[_\-]+", " ", stem).strip()
    if not cleaned or cleaned.isdigit():
        return f"Clip Phim Mẫu #{index}"
    return cleaned.title()


def list_videos_with_descriptions(repo_id: str, limit: int = 24) -> List[Dict[str, str]]:
    """
    Lấy danh sách file video kèm mô tả từ Hugging Face Hub API.
    Ưu tiên ghép kèm file .txt / .json / .md cùng tên nếu có trong repo.
    """
    clean_repo = (repo_id or "").strip()
    if not clean_repo or "/" not in clean_repo:
        raise ValueError("Repo ID không hợp lệ. Vui lòng nhập theo định dạng owner/dataset_name.")

    api_url = f"https://huggingface.co/api/datasets/{clean_repo}/tree/main?recursive=true"
    resp = requests.get(api_url, timeout=20)
    if resp.status_code == 404:
        raise RuntimeError(f"Không tìm thấy dataset '{clean_repo}' trên Hugging Face Hub.")
    if resp.status_code != 200:
        raise RuntimeError(f"Lỗi khi truy cập Hugging Face Hub (HTTP {resp.status_code}).")

    entries = resp.json()
    if not isinstance(entries, list):
        raise RuntimeError("Dữ liệu trả về từ Hugging Face Hub không đúng định dạng danh sách file.")

    # Gom nội dung mô tả văn bản nếu có file đi kèm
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
            "Hãy chọn một dataset khác hoặc thử repo gợi ý."
        )

    results: List[Dict[str, str]] = []
    for idx, vpath in enumerate(video_paths[:limit], start=1):
        stem, _ = os.path.splitext(vpath.lower())
        description = f"Video lấy từ dataset Hugging Face: {clean_repo} ({os.path.basename(vpath)})."

        note_path = text_notes.get(stem)
        if note_path:
            try:
                note_url = _build_hf_resolve_url(clean_repo, note_path)
                n_resp = requests.get(note_url, timeout=8)
                if n_resp.status_code == 200 and n_resp.text.strip():
                    description = n_resp.text.strip()[:400]
            except Exception:
                pass

        results.append(
            {
                "title": _humanize_title_from_path(vpath, idx),
                "description": description,
                "video_url": _build_hf_resolve_url(clean_repo, vpath),
                "file_path": vpath,
            }
        )

    return results
