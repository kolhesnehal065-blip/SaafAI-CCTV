import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import secrets
from typing import Any, AsyncGenerator, Dict, Optional
import uuid

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ai_analyzer import analyze_frame
from cloudinary_storage import (
    delete_image_from_cloudinary,
    delete_images_from_cloudinary_bulk,
    is_cloudinary_configured,
    upload_image_to_cloudinary,
)
from database import (
    DuplicateCameraError,
    create_camera,
    delete_camera,
    delete_frame,
    delete_frames_bulk,
    get_camera,
    get_frame,
    get_frames_by_ids,
    get_stats,
    init_db,
    insert_frame,
    list_cameras,
    list_frames,
    update_camera,
    update_frame,
)
from stream_manager import mask_stream_url, stream_manager

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
STATIC_INDEX = STATIC_DIR / "index.html"
STREAM_WORKERS_ENABLED = os.getenv("ENABLE_STREAM_WORKERS", "false").strip().lower() == "true"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    if STREAM_WORKERS_ENABLED:
        stream_manager.start_all()
    try:
        yield
    finally:
        if STREAM_WORKERS_ENABLED:
            stream_manager.stop_all()


app = FastAPI(
    title="saafAI CCTV — Cleanliness Archive",
    version="3.0.0",
    description="AI-powered CCTV captured frame archive, cleanliness score deduction insights, and full frame CRUD management.",
    lifespan=lifespan,
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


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


class ScoreDeductionItem(BaseModel):
    category: str = Field(default="Other", max_length=64)
    reason: str = Field(..., min_length=1, max_length=300)
    points_deducted: int = Field(..., ge=1, le=100)
    severity: Optional[str] = Field(default=None, max_length=24)
    location: str = Field(default="Camera frame", max_length=120)
    region: Optional[Dict[str, Any]] = None


class FrameUpdate(BaseModel):
    company_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    camera_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    cleanliness_score: Optional[int] = Field(default=None, ge=0, le=100)
    is_clean: Optional[bool] = None
    status: Optional[str] = Field(default=None, pattern="^(clean|needs_attention|critical)$")
    summary: Optional[str] = Field(default=None, max_length=1000)
    issues: Optional[list[str]] = None
    score_deductions: Optional[list[ScoreDeductionItem]] = None


class BulkFrameIds(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=1000)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=256)


class CompanyCreate(BaseModel):
    id: Optional[str] = Field(default=None, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    code: str = Field(default="", max_length=32)
    location: str = Field(default="", max_length=120)


class CompanyUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    code: Optional[str] = Field(default=None, max_length=32)
    location: Optional[str] = Field(default=None, max_length=120)


class PlatformCreate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=80)
    number: Optional[str] = Field(default=None, max_length=24)
    count: Optional[int] = Field(default=None, ge=1, le=50)


class PlatformUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    number: Optional[str] = Field(default=None, min_length=1, max_length=24)
    status: Optional[str] = Field(default=None, pattern="^(active|needs_attention|offline)$")


class ReanalyzeRequest(BaseModel):
    modelProvider: Optional[str] = Field(default=None, max_length=64)
    model_provider: Optional[str] = Field(default=None, max_length=64)


# TODO: connect to backend database table for persistent multi-user auth, companies & platforms
_COMPANIES_STORE: Dict[str, Dict[str, Any]] = {
    "railway-mumbai": {
        "id": "railway-mumbai",
        "name": "Railway Mumbai",
        "code": "CR-MUM",
        "location": "CSMT, Mumbai, Maharashtra",
    },
    "railway-nagpur": {
        "id": "railway-nagpur",
        "name": "Railway Nagpur",
        "code": "CR-NGP",
        "location": "Nagpur Junction, Maharashtra",
    },
    "railway-pune": {
        "id": "railway-pune",
        "name": "Railway Pune",
        "code": "CR-PNQ",
        "location": "Pune Junction, Maharashtra",
    },
    "railway-delhi": {
        "id": "railway-delhi",
        "name": "Railway Delhi",
        "code": "NR-DEL",
        "location": "New Delhi Station, Delhi",
    },
    "railway-bengaluru": {
        "id": "railway-bengaluru",
        "name": "Railway Bengaluru",
        "code": "SWR-BLR",
        "location": "KSR Bengaluru City, Karnataka",
    },
    "railway-hyderabad": {
        "id": "railway-hyderabad",
        "name": "Railway Hyderabad",
        "code": "SCR-HYD",
        "location": "Secunderabad Junction, Telangana",
    },
}

_PLATFORMS_STORE: Dict[str, list[Dict[str, Any]]] = {
    "railway-mumbai": [
        {"id": "pf-1", "name": "Platform 1 — Harbour Line", "number": "1", "camera_count": 3, "status": "active"},
        {"id": "pf-2", "name": "Platform 2 — Southbound Local", "number": "2", "camera_count": 3, "status": "active"},
        {"id": "pf-3", "name": "Platform 3 — Foot Over Bridge", "number": "3", "camera_count": 2, "status": "needs_attention"},
        {"id": "pf-4", "name": "Platform 4 — Express Concourse", "number": "4", "camera_count": 2, "status": "active"},
    ],
    "railway-nagpur": [
        {"id": "pf-1", "name": "Platform 1 — Main Line East", "number": "1", "camera_count": 3, "status": "active"},
        {"id": "pf-2", "name": "Platform 2 — Waiting Hall", "number": "2", "camera_count": 2, "status": "needs_attention"},
        {"id": "pf-3", "name": "Platform 3 — West Exit", "number": "3", "camera_count": 2, "status": "active"},
    ],
    "railway-pune": [
        {"id": "pf-1", "name": "Platform 1 — Deccan Queen", "number": "1", "camera_count": 3, "status": "active"},
        {"id": "pf-2", "name": "Platform 2 — Central FOB", "number": "2", "camera_count": 2, "status": "active"},
        {"id": "pf-3", "name": "Platform 3 — East Booking Hall", "number": "3", "camera_count": 2, "status": "needs_attention"},
    ],
    "railway-delhi": [
        {"id": "pf-1", "name": "Platform 1 — Rajdhani Express", "number": "1", "camera_count": 3, "status": "active"},
        {"id": "pf-2", "name": "Platform 2 — Ajmeri Gate Entry", "number": "2", "camera_count": 3, "status": "needs_attention"},
        {"id": "pf-3", "name": "Platform 3 — Metro Connector", "number": "3", "camera_count": 2, "status": "active"},
        {"id": "pf-4", "name": "Platform 4 — Paharganj Exit", "number": "4", "camera_count": 2, "status": "active"},
    ],
    "railway-bengaluru": [
        {"id": "pf-1", "name": "Platform 1 — Shatabdi Terminal", "number": "1", "camera_count": 3, "status": "active"},
        {"id": "pf-2", "name": "Platform 2 — North Concourse", "number": "2", "camera_count": 2, "status": "active"},
        {"id": "pf-3", "name": "Platform 3 — Subway Passage", "number": "3", "camera_count": 2, "status": "needs_attention"},
    ],
    "railway-hyderabad": [
        {"id": "pf-1", "name": "Platform 1 — Main Departure", "number": "1", "camera_count": 3, "status": "active"},
        {"id": "pf-2", "name": "Platform 2 — Food Court Wing", "number": "2", "camera_count": 2, "status": "needs_attention"},
        {"id": "pf-3", "name": "Platform 3 — MMTS Link", "number": "3", "camera_count": 2, "status": "active"},
    ],
}


def _slugify(text: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "-" for ch in text).strip("-") or "item"


def _ensure_company_entry(company_id: str) -> Dict[str, Any]:
    cid = company_id.strip()
    if cid not in _COMPANIES_STORE:
        _COMPANIES_STORE[cid] = {
            "id": cid,
            "name": cid.replace("-", " ").title(),
            "code": cid[:8].upper(),
            "location": "Configured Zone",
        }
    if cid not in _PLATFORMS_STORE:
        _PLATFORMS_STORE[cid] = [
            {"id": "pf-1", "name": "Platform 1", "number": "1", "camera_count": 2, "status": "active"},
            {"id": "pf-2", "name": "Platform 2", "number": "2", "camera_count": 2, "status": "active"},
        ]
    return _COMPANIES_STORE[cid]


def _serialize_camera(cam: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(cam)
    out["stream_url_masked"] = mask_stream_url(cam["stream_url"])
    out.pop("stream_url", None)
    out["telemetry"] = stream_manager.get_telemetry(cam["id"])
    return out


@app.get("/health")
def health():
    ai_mode = os.getenv("AI_MODE", "saafai").strip().lower()
    if ai_mode == "mock":
        active_mode = "mock_demo"
        model_name = "saafai-mock-v1"
    elif ai_mode == "gemini" and os.getenv("GEMINI_API_KEY", "").strip():
        active_mode = "gemini_vision"
        model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    elif ai_mode in ("pugarch", "pugarch_c_score"):
        active_mode = "pugarch_c_score"
        model_name = "pugarch-c-score-v1"
    else:
        active_mode = "saafai_platform"
        model_name = "saafai-platform-v1"
    cameras = list_cameras()
    return {
        "status": "ok",
        "ai_mode": active_mode,
        "model": model_name,
        "storage": "cloudinary" if is_cloudinary_configured() else "unconfigured",
        "cloudinary_configured": is_cloudinary_configured(),
        "total_cameras": len(cameras),
        "stream_workers_enabled": STREAM_WORKERS_ENABLED,
        "active_streams": stream_manager.active_count() if STREAM_WORKERS_ENABLED else 0,
    }


# --- On-Site Agent Sync (for private LAN capture.py) ---

class AgentHeartbeat(BaseModel):
    camera_db_id: int
    status: str = Field(..., min_length=1, max_length=32)
    last_error: Optional[str] = None
    last_capture_at: Optional[str] = None
    next_capture_in: Optional[int] = None


def _verify_agent_key(x_agent_key: Optional[str]) -> None:
    expected = os.getenv("SAAFAI_AGENT_KEY", "").strip()
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="SAAFAI_AGENT_KEY is not configured on the server.",
        )
    if not x_agent_key or not secrets.compare_digest(x_agent_key.strip(), expected):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Agent-Key.")


@app.get("/api/v1/agent/cameras")
def api_agent_list_cameras(
    company_id: Optional[str] = Query(default=None),
    x_agent_key: Optional[str] = Header(default=None, alias="X-Agent-Key"),
):
    """Return unmasked camera configs for the authenticated on-site capture.py agent."""
    _verify_agent_key(x_agent_key)
    cams = list_cameras(company_id=company_id)
    return {
        "cameras": [
            {
                "id": c["id"],
                "company_id": c["company_id"],
                "camera_id": c["camera_id"],
                "name": c["name"],
                "stream_url": c["stream_url"],
                "capture_interval_seconds": c["capture_interval_seconds"],
                "is_active": c["is_active"],
                "capture_enabled": c["capture_enabled"],
            }
            for c in cams
        ]
    }


@app.post("/api/v1/agent/heartbeat")
def api_agent_heartbeat(
    payload: AgentHeartbeat,
    x_agent_key: Optional[str] = Header(default=None, alias="X-Agent-Key"),
):
    """Receive live status & capture countdown telemetry from the on-site agent."""
    _verify_agent_key(x_agent_key)
    stream_manager.record_agent_heartbeat(
        cam_db_id=payload.camera_db_id,
        status=payload.status,
        last_error=payload.last_error,
        last_capture_at=payload.last_capture_at,
        next_capture_in=payload.next_capture_in,
    )
    return {"ok": True}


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
    if STREAM_WORKERS_ENABLED:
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
    if updated and STREAM_WORKERS_ENABLED:
        stream_manager.sync_camera(updated)
    return _serialize_camera(updated)


@app.delete("/api/v1/cameras/{cam_db_id}")
async def api_delete_camera(cam_db_id: int):
    if not get_camera(cam_db_id):
        raise HTTPException(status_code=404, detail="Camera not found.")
    if STREAM_WORKERS_ENABLED:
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


@app.post("/api/v1/auth/login")
def api_login(payload: LoginRequest):
    expected_user = os.getenv("SAAFAI_ADMIN_USER", "admin").strip()
    expected_pass = os.getenv("SAAFAI_ADMIN_PASS", "saafai123").strip()
    user_ok = secrets.compare_digest(payload.username.strip(), expected_user)
    pass_ok = secrets.compare_digest(payload.password, expected_pass)
    if not (user_ok and pass_ok):
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    return {
        "authenticated": True,
        "user": {"username": expected_user, "role": "admin"},
        "token": secrets.token_urlsafe(24),
    }


@app.get("/api/v1/companies")
def api_list_companies():
    try:
        cams = list_cameras()
    except Exception:
        cams = []
    cam_counts: Dict[str, int] = {}
    for c in cams:
        cid = str(c.get("company_id") or "").strip()
        if cid:
            _ensure_company_entry(cid)
            cam_counts[cid] = cam_counts.get(cid, 0) + 1

    items = []
    for cid, meta in _COMPANIES_STORE.items():
        platforms = _PLATFORMS_STORE.get(cid, [])
        sample_cam_total = sum(int(p.get("camera_count", 0)) for p in platforms)
        real_cams = cam_counts.get(cid, 0)
        items.append({
            **meta,
            "platform_count": len(platforms),
            "camera_count": real_cams if real_cams > 0 else sample_cam_total,
        })
    return {"companies": items}


@app.post("/api/v1/companies")
def api_create_company(payload: CompanyCreate):
    cid = (payload.id or _slugify(payload.name)).strip()
    if cid in _COMPANIES_STORE:
        raise HTTPException(status_code=409, detail=f'Company "{cid}" already exists.')
    entry = {
        "id": cid,
        "name": payload.name.strip(),
        "code": payload.code.strip() or cid[:8].upper(),
        "location": payload.location.strip() or "New Zone",
    }
    _COMPANIES_STORE[cid] = entry
    _PLATFORMS_STORE[cid] = [
        {"id": "pf-1", "name": "Platform 1", "number": "1", "camera_count": 0, "status": "active"},
    ]
    return {**entry, "platform_count": 1, "camera_count": 0}


@app.patch("/api/v1/companies/{company_id}")
def api_update_company(company_id: str, payload: CompanyUpdate):
    _ensure_company_entry(company_id)
    entry = _COMPANIES_STORE[company_id]
    if payload.name is not None:
        entry["name"] = payload.name.strip()
    if payload.code is not None:
        entry["code"] = payload.code.strip()
    if payload.location is not None:
        entry["location"] = payload.location.strip()
    platforms = _PLATFORMS_STORE.get(company_id, [])
    return {
        **entry,
        "platform_count": len(platforms),
        "camera_count": sum(int(p.get("camera_count", 0)) for p in platforms),
    }


@app.get("/api/v1/companies/{company_id}/platforms")
def api_list_platforms(company_id: str):
    _ensure_company_entry(company_id)
    platforms = _PLATFORMS_STORE.get(company_id, [])
    try:
        real_cams = [c for c in list_cameras(company_id=company_id) if c.get("is_active", True)]
    except Exception:
        real_cams = []
    if real_cams:
        out_platforms = [
            {**p, "camera_count": len(real_cams)}
            for p in platforms
        ]
    else:
        out_platforms = platforms
    return {
        "company": _COMPANIES_STORE[company_id],
        "platforms": out_platforms,
    }


@app.post("/api/v1/companies/{company_id}/platforms")
def api_create_platforms(company_id: str, payload: PlatformCreate):
    _ensure_company_entry(company_id)
    existing = _PLATFORMS_STORE.setdefault(company_id, [])
    added = []
    if payload.count and payload.count >= 1:
        start_num = len(existing) + 1
        for i in range(payload.count):
            num = str(start_num + i)
            pf = {
                "id": f"pf-{num}",
                "name": f"Platform {num}",
                "number": num,
                "camera_count": 2,
                "status": "active",
            }
            if not any(p["id"] == pf["id"] for p in existing):
                existing.append(pf)
                added.append(pf)
    else:
        num = (payload.number or str(len(existing) + 1)).strip()
        name = (payload.name or f"Platform {num}").strip()
        pf_id = f"pf-{_slugify(num)}"
        if any(p["id"] == pf_id for p in existing):
            pf_id = f"pf-{_slugify(num)}-{uuid.uuid4().hex[:4]}"
        pf = {
            "id": pf_id,
            "name": name,
            "number": num,
            "camera_count": 2,
            "status": "active",
        }
        existing.append(pf)
        added.append(pf)
    return {"added": added, "platforms": existing}


@app.patch("/api/v1/companies/{company_id}/platforms/{platform_id}")
def api_update_platform(company_id: str, platform_id: str, payload: PlatformUpdate):
    _ensure_company_entry(company_id)
    platforms = _PLATFORMS_STORE.get(company_id, [])
    target = next((p for p in platforms if p["id"] == platform_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Platform not found.")
    if payload.number is not None:
        target["number"] = payload.number.strip()
    if payload.name is not None:
        target["name"] = payload.name.strip()
    if payload.status is not None:
        target["status"] = payload.status
    return target


# --- Frame Ingestion & Analysis (Cloudinary-only) ---

@app.post("/api/v1/frames/analyze")
async def analyze_uploaded_frame(
    camera_id: str = Form(...),
    captured_at: str = Form(...),
    company_id: str = Form(default="default"),
    model_provider: Optional[str] = Form(default=None),
    modelProvider: Optional[str] = Form(default=None),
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

    try:
        upload_res = await asyncio.to_thread(
            upload_image_to_cloudinary,
            image_bytes,
            public_id,
            company_id,
            camera_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Cloudinary upload failed: {exc}")

    raw_provider = (modelProvider or model_provider or "").strip()
    chosen_provider = raw_provider or None
    mime_type = image.content_type or "image/jpeg"
    try:
        analysis = await asyncio.to_thread(
            analyze_frame,
            image_bytes,
            camera_id,
            mime_type,
            False,
            upload_res["secure_url"],
            chosen_provider,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI scoring failed ({chosen_provider or 'default'}): {exc}")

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
    try:
        frame_id = insert_frame(record)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Database save failed: {exc}")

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
        "base_score": 100,
        "total_deducted": max(0, 100 - int(analysis["cleanliness_score"])),
        "is_clean": analysis["is_clean"],
        "status": analysis["status"],
        "issues": analysis["issues"],
        "score_deductions": analysis.get("score_deductions", []),
        "summary": analysis["summary"],
    }


@app.get("/api/v1/frames")
def get_frames(
    company_id: Optional[str] = Query(default=None),
    camera_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    date: Optional[str] = Query(default=None),
    time: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
):
    frames = list_frames(
        company_id=company_id,
        camera_id=camera_id,
        status=status,
        limit=limit,
    )
    if date:
        date_compact = date.replace("-", "")
        frames = [
            f for f in frames
            if str(f.get("captured_at") or "").startswith(date_compact)
            or str(f.get("received_at") or "").startswith(date)
        ]
    if time:
        hhmm = time.replace(":", "")[:4]
        filtered = []
        for f in frames:
            cap = str(f.get("captured_at") or "")
            rec = str(f.get("received_at") or "")
            # captured_at format: YYYYMMDD_HHMMSS
            if "_" in cap and cap.split("_", 1)[1][:4] == hhmm:
                filtered.append(f)
            elif "T" in rec and rec.split("T", 1)[1].replace(":", "")[:4] == hhmm:
                filtered.append(f)
        frames = filtered
    return {"frames": frames}


@app.get("/api/v1/frames/{frame_id}")
def get_single_frame(frame_id: int):
    frame = get_frame(frame_id)
    if not frame:
        raise HTTPException(status_code=404, detail="Frame not found")
    return frame


@app.patch("/api/v1/frames/{frame_id}")
def api_update_frame(frame_id: int, payload: FrameUpdate):
    existing = get_frame(frame_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Frame not found")
    updates = payload.model_dump(exclude_unset=True)
    if "score_deductions" in updates and updates["score_deductions"] is not None:
        updates["score_deductions"] = [
            d.model_dump() if hasattr(d, "model_dump") else d
            for d in payload.score_deductions or []
        ]
    updated = update_frame(frame_id, updates)
    return updated


@app.post("/api/v1/frames/{frame_id}/reanalyze")
async def api_reanalyze_frame(frame_id: int, payload: Optional[ReanalyzeRequest] = None):
    existing = get_frame(frame_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Frame not found")
    image_url = str(existing.get("image_url") or "").strip()
    if not image_url.startswith(("https://", "http://")):
        raise HTTPException(status_code=400, detail="Frame does not have a valid image URL.")

    raw_provider = (
        (payload.modelProvider if payload else None)
        or (payload.model_provider if payload else None)
        or ""
    ).strip()
    chosen_provider = raw_provider or None

    import requests

    def _download() -> tuple[bytes, str]:
        resp = requests.get(image_url, timeout=20)
        resp.raise_for_status()
        ctype = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        if not ctype.startswith("image/"):
            ctype = "image/jpeg"
        return resp.content, ctype

    try:
        image_bytes, mime_type = await asyncio.to_thread(_download)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to download frame image: {exc}")

    try:
        analysis = await asyncio.to_thread(
            analyze_frame,
            image_bytes,
            existing["camera_id"],
            mime_type,
            True,
            image_url,
            chosen_provider,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI scoring failed: {exc}")

    updated = update_frame(
        frame_id,
        {
            "ai_mode": analysis["ai_mode"],
            "model_name": analysis["model_name"],
            "cleanliness_score": analysis["cleanliness_score"],
            "is_clean": analysis["is_clean"],
            "status": analysis["status"],
            "summary": analysis["summary"],
            "issues": analysis["issues"],
            "score_deductions": analysis["score_deductions"],
            "raw_response": analysis.get("raw_response"),
        },
    )
    return updated


@app.delete("/api/v1/frames/{frame_id}")
async def api_delete_frame(frame_id: int, background_tasks: BackgroundTasks):
    deleted = delete_frame(frame_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Frame not found")
    public_id = deleted.get("cloudinary_public_id")
    if public_id:
        background_tasks.add_task(delete_image_from_cloudinary, public_id)
    return {"deleted": True, "id": frame_id}


@app.post("/api/v1/frames/bulk-delete")
async def api_bulk_delete_frames(payload: BulkFrameIds, background_tasks: BackgroundTasks):
    unique_ids = list(dict.fromkeys(int(i) for i in payload.ids))
    deleted_rows = delete_frames_bulk(unique_ids)
    public_ids = [
        str(r["cloudinary_public_id"])
        for r in deleted_rows
        if r.get("cloudinary_public_id")
    ]
    if public_ids:
        background_tasks.add_task(delete_images_from_cloudinary_bulk, public_ids)
    return {
        "deleted_count": len(deleted_rows),
        "deleted_ids": [int(r["id"]) for r in deleted_rows],
    }


@app.post("/api/v1/frames/share")
def api_share_frames(payload: BulkFrameIds):
    unique_ids = list(dict.fromkeys(payload.ids))
    frames = get_frames_by_ids(unique_ids)
    if not frames:
        raise HTTPException(status_code=404, detail="No matching frames found.")

    lines = [
        f"saafAI Cleanliness Report ({len(frames)} frame{'s' if len(frames) != 1 else ''})",
        "=" * 42,
    ]
    for f in frames:
        raw_obj = f.get("raw_response") if isinstance(f.get("raw_response"), dict) else {}
        s10 = raw_obj.get("score_10")
        score_10 = float(s10) if isinstance(s10, (int, float)) else round(float(f["cleanliness_score"]) / 10.0, 2)
        lines.append(
            f"\n• [{f['company_id']} / {f['camera_id']}] Score: {score_10:.2f}/10 ({f['status'].replace('_', ' ').upper()})"
        )
        lines.append(f"  Captured: {f['captured_at']}")
        lines.append(f"  Summary: {f['summary']}")
        deductions = f.get("score_deductions") or []
        if deductions:
            lines.append("  Score Deductions:")
            for d in deductions:
                d_pts10 = round(float(d["points_deducted"]) / 10.0, 2)
                lines.append(
                    f"    - -{d_pts10:.2f} [{d['category']}]: {d['reason']}"
                )
        lines.append(f"  Image: {f['image_url']}")

    return {
        "count": len(frames),
        "title": f"saafAI Report ({len(frames)} Frame{'s' if len(frames) != 1 else ''})",
        "text": "\n".join(lines),
        "urls": [f["image_url"] for f in frames if f.get("image_url")],
    }


@app.get("/api/v1/stats")
def stats(company_id: Optional[str] = Query(default=None)):
    return get_stats(company_id=company_id)


@app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
def favicon():
    logo = STATIC_DIR / "assets" / "saafai-logo.jpg"
    if logo.exists():
        return FileResponse(str(logo), media_type="image/jpeg")
    return HTMLResponse(status_code=204)


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
@app.api_route("/login", methods=["GET", "HEAD"], response_class=HTMLResponse)
@app.api_route("/analytics", methods=["GET", "HEAD"], response_class=HTMLResponse)
@app.api_route("/companies", methods=["GET", "HEAD"], response_class=HTMLResponse)
@app.api_route("/companies/{company_id}/platforms", methods=["GET", "HEAD"], response_class=HTMLResponse)
@app.api_route("/companies/{company_id}/platforms/{platform_id}/cameras", methods=["GET", "HEAD"], response_class=HTMLResponse)
def dashboard(company_id: Optional[str] = None, platform_id: Optional[str] = None):
    if STATIC_INDEX.exists():
        return HTMLResponse(content=STATIC_INDEX.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>SaafAI CCTV UI not found.</h1>", status_code=500)
