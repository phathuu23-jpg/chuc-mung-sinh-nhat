import os
import cloudinary
import cloudinary.uploader

# Cấu hình lấy từ Environment Variables trên Render
CLOUD_NAME = os.environ.get("CLOUDINARY_CLOUD_NAME", "").strip()
API_KEY = os.environ.get("CLOUDINARY_API_KEY", "").strip()
API_SECRET = os.environ.get("CLOUDINARY_API_SECRET", "").strip()

IS_CLOUD_READY = bool(CLOUD_NAME and API_KEY and API_SECRET)

if IS_CLOUD_READY:
    cloudinary.config(
        cloud_name=CLOUD_NAME,
        api_key=API_KEY,
        api_secret=API_SECRET,
        secure=True
    )

def upload_media_to_cloud(file_storage, folder_name="cineai", resource_type="auto"):
    """
    Đẩy file video hoặc ảnh lên Cloudinary.
    Trả về: (secure_url, error_message)
    """
    if not file_storage or not getattr(file_storage, "filename", ""):
        return "", None

    if not IS_CLOUD_READY:
        return "", "Chưa cấu hình CLOUDINARY trên Render."

    try:
        # upload_large hỗ trợ cả file video dung lượng lớn (tới 250MB của bạn)
        result = cloudinary.uploader.upload_large(
            file_storage,
            folder=folder_name,
            resource_type=resource_type,
            chunk_size=6000000  # Chia nhỏ 6MB/lần để không bị timeout trên Render
        )
        return result.get("secure_url", ""), None
    except Exception as e:
        return "", f"Lỗi upload lên Cloud: {str(e)}"
