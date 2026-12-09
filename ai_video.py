import base64
import csv
import io
import json
import os
from pathlib import Path
from urllib.parse import unquote

from google import genai
from huggingface_hub import HfApi, hf_hub_download, hf_hub_url
from storage import upload_media_to_cloud

VIDEO_EXTENSIONS = (".mp4", ".webm", ".mov", ".avi", ".mkv")


def generate_and_store_video(prompt: str, folder_name: str = "cineai/ai_videos"):
    """Tạo video AI từ prompt qua Gemini và đẩy lên Cloudinary."""
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        return None, "Vui lòng nhập prompt mô tả video AI."

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, "Chưa cấu hình biến môi trường GEMINI_API_KEY."

    try:
        client = genai.Client(api_key=api_key)
        response = client.interactions.create(
            model="gemini-omni-1.2-flash",
            input=clean_prompt,
        )
        output_video = getattr(response, "output_video", None)
        raw_data = getattr(output_video, "data", None) if output_video else None
        if not raw_data:
            return None, "Model không trả về dữ liệu video."

        if isinstance(raw_data, bytes):
            video_bytes = raw_data
        else:
            video_bytes = base64.b64decode(raw_data)

        file_like = io.BytesIO(video_bytes)
        file_like.filename = "ai_generated.mp4"

        return upload_media_to_cloud(
            file_like, folder_name=folder_name, resource_type="video"
        )
    except Exception as exc:
        return None, f"Lỗi tạo video AI: {exc}"


def search_video_datasets(query: str = "video caption", limit: int = 5):
    """Tìm các dataset công khai trên Hugging Face theo từ khóa."""
    api = HfApi()
    datasets = api.list_datasets(search=query, limit=limit)
    return [
        {
            "repo_id": ds.id,
            "downloads": ds.downloads or 0,
            "likes": ds.likes or 0,
        }
        for ds in datasets
    ]


def _load_captions_map(api: HfApi, repo_id: str, all_files: list[str]) -> dict[str, str]:
    """Đọc metadata.jsonl hoặc metadata.csv (nếu có) để ánh xạ tên file -> mô tả."""
    captions: dict[str, str] = {}

    for meta_path in all_files:
        name = Path(meta_path).name.lower()
        parent = str(Path(meta_path).parent)
        prefix = "" if parent in ("", ".") else f"{parent.rstrip('/')}/"

        if name == "metadata.jsonl":
            local_file = hf_hub_download(
                repo_id=repo_id, filename=meta_path, repo_type="dataset"
            )
            with open(local_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    row = json.loads(line)
                    rel_file = (
                        row.get("file_name") or row.get("video") or ""
                    ).strip()
                    desc = (
                        row.get("text")
                        or row.get("caption")
                        or row.get("description")
                        or ""
                    ).strip()
                    if rel_file:
                        full_key = rel_file if "/" in rel_file else f"{prefix}{rel_file}"
                        captions[full_key] = desc
                        captions[Path(rel_file).name] = desc

        elif name == "metadata.csv":
            local_file = hf_hub_download(
                repo_id=repo_id, filename=meta_path, repo_type="dataset"
            )
            with open(local_file, "r", encoding="utf-8", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    rel_file = (
                        row.get("file_name") or row.get("video") or ""
                    ).strip()
                    desc = (
                        row.get("text")
                        or row.get("caption")
                        or row.get("description")
                        or ""
                    ).strip()
                    if rel_file:
                        full_key = rel_file if "/" in rel_file else f"{prefix}{rel_file}"
                        captions[full_key] = desc
                        captions[Path(rel_file).name] = desc

    return captions


def list_videos_with_descriptions(repo_id: str, limit: int = 20):
    """Lấy danh sách file video kèm mô tả và link tải trực tiếp từ một dataset."""
    clean_repo = (repo_id or "").strip()
    if not clean_repo:
        return []

    api = HfApi()
    all_files = api.list_repo_files(repo_id=clean_repo, repo_type="dataset")

    video_files = [
        f for f in all_files if f.lower().endswith(VIDEO_EXTENSIONS)
    ][:limit]

    captions_map = _load_captions_map(api, clean_repo, all_files)

    results = []
    for file_path in video_files:
        filename = Path(file_path).name
        title = Path(file_path).stem.replace("_", " ").replace("-", " ").strip()
        description = (
            captions_map.get(file_path)
            or captions_map.get(filename)
            or f"Video từ dataset {clean_repo} ({filename})"
        )
        download_url = hf_hub_url(
            repo_id=clean_repo, filename=file_path, repo_type="dataset"
        )
        results.append(
            {
                "title": title,
                "file_path": file_path,
                "description": description,
                "video_url": unquote(download_url),
            }
        )

    return results
