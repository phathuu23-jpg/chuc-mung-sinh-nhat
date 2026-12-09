import base64
import io
import os
from google import genai
from storage import upload_media_to_cloud


def generate_and_store_video(prompt: str, folder_name: str = "cineai/ai_videos"):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, "Chưa cấu hình biến môi trường GEMINI_API_KEY."

    try:
        client = genai.Client(api_key=api_key)
        response = client.interactions.create(
            model="gemini-omni-1.2-flash",
            input=prompt,
        )
        output_video = getattr(response, "output_video", None)
        if not output_video or not getattr(output_video, "data", None):
            return None, "Model không trả về dữ liệu video."

        video_bytes = base64.b64decode(output_video.data)
        file_like = io.BytesIO(video_bytes)
        file_like.filename = "ai_generated.mp4"

        return upload_media_to_cloud(
            file_like, folder_name=folder_name, resource_type="video"
        )
    except Exception as exc:
        return None, f"Lỗi tạo video AI: {exc}"
