import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, Optional
import uuid

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from ai_analyzer import analyze_frame
from cloudinary_storage import is_cloudinary_configured, upload_image_to_cloudinary
from database import (
    DuplicateCameraError,
    create_camera,
    delete_camera,
    get_camera,
    get_frame,
    get_stats,
    init_db,
    insert_frame,
    list_cameras,
    list_frames,
    update_camera,
)
from stream_manager import mask_stream_url, stream_manager

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
STATIC_INDEX = BASE_DIR / "static" / "index.html"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    stream_manager.start_all()
    try:
        yield
    finally:
        stream_manager.stop_all()


app = FastAPI(
    title="SaafAI CCTV — Operations Center",
    version="2.0.0",
    description="Real-time multi-company CCTV stream monitoring, AI cleanliness analysis, and Cloudinary archival.",
    lifespan=lifespan,
)


class CameraCreate(BaseModel):
    company_id: str = Field(..., min_length=1, max_length=64)
    camera_id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(default="", max_length=120)
    stream_url: str = Field(..., min_length=1, max_length=512)
    capture_interval_seconds: int = Field(default=60, ge=5, le=86400)
    is_active: bool = True
    capture_enabled: bool = True


class CameraUpdate(BaseModel):
    company_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    camera_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    name: Optional[str] = Field(default=None, max_length=120)
    stream_url: Optional[str] = Field(default=None, min_length=1, max_length=512)
    capture_interval_seconds: Optional[int] = Field(default=None, ge=5, le=86400)
    is_active: Optional[bool] = None
    capture_enabled: Optional[bool] = None


def _serialize_camera(cam: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(cam)
    out["stream_url_masked"] = mask_stream_url(cam["stream_url"])
    out.pop("stream_url", None)
    out["telemetry"] = stream_manager.get_telemetry(cam["id"])
    return out


@app.get("/health")
def health():
    api_key_configured = bool(os.getenv("GEMINI_API_KEY", "").strip())
    ai_mode = os.getenv("AI_MODE", "auto").strip().lower()
    active_mode = "gemini_vision" if (api_key_configured and ai_mode != "mock") else "mock_demo"
    cameras = list_cameras()
    return {
        "status": "ok",
        "ai_mode": active_mode,
        "model": os.getenv("GEMINI_MODEL", "gemini-2.5-flash") if active_mode == "gemini_vision" else "saafai-mock-v1",
        "storage": "cloudinary" if is_cloudinary_configured() else "unconfigured",
        "cloudinary_configured": is_cloudinary_configured(),
        "total_cameras": len(cameras),
        "active_streams": stream_manager.active_count(),
    }


# --- Camera Management ---

@app.get("/api/v1/cameras")
def api_list_cameras(company_id: Optional[str] = Query(default=None)):
    cams = list_cameras(company_id=company_id)
    return {"cameras": [_serialize_camera(c) for c in cams]}


@app.post("/api/v1/cameras", status_code=201)
async def api_create_camera(payload: CameraCreate):
    try:
        cam = create_camera(
            company_id=payload.company_id,
            camera_id=payload.camera_id,
            name=payload.name,
            stream_url=payload.stream_url,
            capture_interval_seconds=payload.capture_interval_seconds,
            is_active=payload.is_active,
            capture_enabled=payload.capture_enabled,
        )
    except DuplicateCameraError:
        raise HTTPException(
            status_code=409,
            detail=f"Camera '{payload.camera_id}' already exists for company '{payload.company_id}'.",
        )
    stream_manager.sync_camera(cam)
    return _serialize_camera(cam)


@app.patch("/api/v1/cameras/{cam_db_id}")
async def api_update_camera(cam_db_id: int, payload: CameraUpdate):
    existing = get_camera(cam_db_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Camera not found.")
    try:
        updated = update_camera(cam_db_id, payload.model_dump(exclude_unset=True))
    except DuplicateCameraError:
        raise HTTPException(
            status_code=409,
            detail="Another camera with the same company_id and camera_id already exists.",
        )
    if updated:
        stream_manager.sync_camera(updated)
    return _serialize_camera(updated)


@app.delete("/api/v1/cameras/{cam_db_id}")
async def api_delete_camera(cam_db_id: int):
    if not get_camera(cam_db_id):
        raise HTTPException(status_code=404, detail="Camera not found.")
    stream_manager.remove_camera(cam_db_id)
    delete_camera(cam_db_id)
    return {"deleted": True, "id": cam_db_id}


@app.post("/api/v1/cameras/{cam_db_id}/capture")
async def api_capture_camera_now(cam_db_id: int):
    cam = get_camera(cam_db_id)
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found.")
    if not is_cloudinary_configured():
        raise HTTPException(
            status_code=503,
            detail="Cloudinary is not configured. Set CLOUDINARY_URL or API keys in backend/.env.",
        )
    worker = stream_manager.get_worker(cam_db_id)
    if not worker:
        raise HTTPException(status_code=409, detail="Camera worker is not running.")
    try:
        result = await worker.capture_and_analyze()
        return result
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Capture/upload failed: {exc}")


@app.get("/api/v1/cameras/{cam_db_id}/live")
async def api_camera_live_stream(cam_db_id: int):
    cam = get_camera(cam_db_id)
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found.")
    worker = stream_manager.get_worker(cam_db_id)
    if not worker:
        raise HTTPException(status_code=409, detail="Camera stream is paused.")

    async def mjpeg_generator() -> AsyncGenerator[bytes, None]:
        last_seq = -1
        while True:
            if worker.status == "paused":
                break
            seq, frame_bytes = await asyncio.to_thread(worker.wait_next_frame, last_seq, 1.5)
            if frame_bytes is not None and seq != last_seq:
                last_seq = seq
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n"
                    + frame_bytes
                    + b"\r\n"
                )
            else:
                await asyncio.sleep(0.05)

    return StreamingResponse(
        mjpeg_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


# --- Frame Ingestion & Analysis (Cloudinary-only) ---

@app.post("/api/v1/frames/analyze")
async def analyze_uploaded_frame(
    camera_id: str = Form(...),
    captured_at: str = Form(...),
    company_id: str = Form(default="default"),
    image: UploadFile = File(...),
):
    if not is_cloudinary_configured():
        raise HTTPException(
            status_code=503,
            detail="Cloudinary is not configured. Local frame storage is disabled.",
        )

    image_bytes = await image.read()
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Uploaded image is empty.")

    public_id = f"{captured_at}_{uuid.uuid4().hex[:6]}"
    stored_filename = f"{camera_id}_{public_id}.jpg"

    upload_res = await asyncio.to_thread(
        upload_image_to_cloudinary,
        image_bytes,
        public_id,
        company_id,
        camera_id,
    )

    mime_type = image.content_type or "image/jpeg"
    analysis = await asyncio.to_thread(
        analyze_frame,
        image_bytes,
        camera_id,
        mime_type,
    )

    received_at = datetime.now(timezone.utc).isoformat()
    record = {
        "company_id": company_id,
        "camera_id": camera_id,
        "captured_at": captured_at,
        "received_at": received_at,
        "filename": stored_filename,
        "image_path": upload_res["secure_url"],
        "image_url": upload_res["secure_url"],
        "cloudinary_public_id": upload_res["public_id"],
        **analysis,
    }
    frame_id = insert_frame(record)

    return {
        "id": frame_id,
        "company_id": company_id,
        "camera_id": camera_id,
        "captured_at": captured_at,
        "received_at": received_at,
        "image_url": upload_res["secure_url"],
        "cloudinary_public_id": upload_res["public_id"],
        "ai_mode": analysis["ai_mode"],
        "model_name": analysis["model_name"],
        "cleanliness_score": analysis["cleanliness_score"],
        "is_clean": analysis["is_clean"],
        "status": analysis["status"],
        "issues": analysis["issues"],
        "summary": analysis["summary"],
    }


@app.get("/api/v1/frames")
def get_frames(
    company_id: Optional[str] = Query(default=None),
    camera_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
):
    return {
        "frames": list_frames(
            company_id=company_id,
            camera_id=camera_id,
            status=status,
            limit=limit,
        )
    }


@app.get("/api/v1/frames/{frame_id}")
def get_single_frame(frame_id: int):
    frame = get_frame(frame_id)
    if not frame:
        raise HTTPException(status_code=404, detail="Frame not found")
    return frame


@app.get("/api/v1/stats")
def stats(company_id: Optional[str] = Query(default=None)):
    return get_stats(company_id=company_id)


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
def dashboard():
    if STATIC_INDEX.exists():
        return HTMLResponse(content=STATIC_INDEX.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>SaafAI CCTV UI not found.</h1>", status_code=500)
