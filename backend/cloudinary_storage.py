from io import BytesIO
import os
import re
from typing import Dict, Optional


def is_cloudinary_configured() -> bool:
    """Return True if Cloudinary credentials are set in environment variables."""
    if os.getenv("CLOUDINARY_URL", "").strip():
        return True
    return all(
        os.getenv(k, "").strip()
        for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET")
    )


def _configure_cloudinary() -> None:
    if not is_cloudinary_configured():
        raise RuntimeError(
            "Cloudinary is not configured. Set CLOUDINARY_URL or "
            "CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, and CLOUDINARY_API_SECRET in backend/.env."
        )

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


def _sanitize_segment(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", (value or "").strip()).strip("-.")
    return cleaned or fallback


def upload_image_to_cloudinary(
    image_bytes: bytes,
    public_id: str,
    company_id: str = "default",
    camera_id: str = "cam",
    folder: Optional[str] = None,
) -> Dict[str, str]:
    """Upload image bytes directly to Cloudinary under <base>/<company_id>/<camera_id>.

    Returns a dict with ``secure_url`` and ``public_id``.
    """
    import cloudinary.uploader

    _configure_cloudinary()
    base_folder = (folder or os.getenv("CLOUDINARY_FOLDER", "saafai-cctv")).strip().strip("/")
    safe_company = _sanitize_segment(company_id, "default")
    safe_camera = _sanitize_segment(camera_id, "camera")
    target_folder = f"{base_folder}/{safe_company}/{safe_camera}"

    result = cloudinary.uploader.upload(
        BytesIO(image_bytes),
        folder=target_folder,
        public_id=public_id,
        overwrite=True,
        resource_type="image",
    )
    return {
        "secure_url": str(result["secure_url"]),
        "public_id": str(result["public_id"]),
    }


def delete_image_from_cloudinary(public_id: str) -> None:
    """Delete an image from Cloudinary by public_id (best effort)."""
    if not public_id or not is_cloudinary_configured():
        return
    import cloudinary.uploader

    _configure_cloudinary()
    cloudinary.uploader.destroy(public_id, resource_type="image")


def delete_images_from_cloudinary_bulk(public_ids: list[str]) -> None:
    """Delete multiple images from Cloudinary efficiently in batches of 100 (best effort)."""
    ids = [str(pid).strip() for pid in (public_ids or []) if str(pid or "").strip()]
    if not ids or not is_cloudinary_configured():
        return
    import cloudinary.api
    import cloudinary.uploader

    _configure_cloudinary()
    for i in range(0, len(ids), 100):
        chunk = ids[i : i + 100]
        try:
            cloudinary.api.delete_resources(chunk, resource_type="image")
        except Exception:
            for pid in chunk:
                try:
                    cloudinary.uploader.destroy(pid, resource_type="image")
                except Exception:
                    pass
