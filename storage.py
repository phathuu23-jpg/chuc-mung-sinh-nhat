import os
import cloudinary
import cloudinary.uploader

CLOUD_NAME = os.environ.get("CLOUDINARY_CLOUD_NAME", "").strip()
API_KEY = os.environ.get("CLOUDINARY_API_KEY", "").strip()
API_SECRET = os.environ.get("CLOUDINARY_API_SECRET", "").strip()

IS_CLOUD_READY = bool(CLOUD_NAME and API_KEY and API_SECRET)

if IS_CLOUD_READY:
    cloudinary.config(
        cloud_name=CLOUD_NAME,
        api_key=API_KEY,
        api_secret=API_SECRET,
        secure=True,
    )


def upload_media_to_cloud(file_obj, folder_name: str = "cineai", resource_type: str = "auto"):
    """Đẩy file ảnh/video lên Cloudinary và trả về (secure_url, error_message)."""
    if not file_obj or not getattr(file_obj, "filename", ""):
        return None, "Không tìm thấy file để tải lên."

    if not IS_CLOUD_READY:
        return None, "Chưa cấu hình đầy đủ CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET."

    try:
        result = cloudinary.uploader.upload(
            file_obj,
            folder=folder_name,
            resource_type=resource_type,
        )
        secure_url = result.get("secure_url")
        if not secure_url:
            return None, "Cloudinary không trả về đường dẫn tệp sau khi tải lên."
        return secure_url, None
    except Exception as exc:
        return None, f"Lỗi tải tệp lên Cloudinary: {exc}"
