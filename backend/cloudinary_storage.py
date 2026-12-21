from io import BytesIO
import os
from typing import Optional


def is_cloudinary_configured() -> bool:
    """Return True if Cloudinary credentials are set in environment variables."""
    if os.getenv("CLOUDINARY_URL", "").strip():
        return True
    return all(
        os.getenv(k, "").strip()
        for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET")
    )


def _configure_cloudinary() -> None:
    import cloudinary

    cloudinary_url = os.getenv("CLOUDINARY_URL", "").strip()
    if cloudinary_url:
        cloudinary.config(cloudinary_url=cloudinary_url, secure=True)
    else:
        cloudinary.config(
            cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME", "").strip(),
            api_key=os.getenv("CLOUDINARY_API_KEY", "").strip(),
            api_secret=os.getenv("CLOUDINARY_API_SECRET", "").strip(),
            secure=True,
        )


def upload_image_to_cloudinary(
    image_bytes: bytes,
    public_id: str,
    folder: Optional[str] = None,
) -> str:
    """Upload image bytes to Cloudinary and return the HTTPS secure_url."""
    import cloudinary.uploader

    _configure_cloudinary()
    target_folder = (folder or os.getenv("CLOUDINARY_FOLDER", "saafai-cctv")).strip()

    result = cloudinary.uploader.upload(
        BytesIO(image_bytes),
        folder=target_folder,
        public_id=public_id,
        overwrite=True,
        resource_type="image",
    )
    return str(result["secure_url"])
