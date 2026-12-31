"""SaafAI On-Site CCTV Agent.

Dynamically syncs camera configurations (RTSP/HTTP URLs, company_id, camera_id,
and per-camera capture intervals) from the SaafAI backend UI — no hardcoded
DVR IPs, passwords, or intervals required.

Frames are captured in memory and uploaded directly to the SaafAI backend
(which archives them in Cloudinary and runs Gemini Vision hygiene scoring).

Usage:
    set SAAFAI_URL=https://saafai-cctv.onrender.com
    set SAAFAI_AGENT_KEY=saafai-office-agent-2026
    python capture.py
"""

import argparse
from datetime import datetime, timezone
import os
import sys
import time
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Force TCP transport & 5s socket timeout for RTSP stability
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SaafAI Dynamic On-Site CCTV Capture Agent")
    parser.add_argument(
        "--url",
        default=os.getenv("SAAFAI_URL", "https://saafai-cctv.onrender.com"),
        help="Base URL of your SaafAI backend (default: $SAAFAI_URL or Render URL)",
    )
    parser.add_argument(
        "--agent-key",
        default=os.getenv("SAAFAI_AGENT_KEY", ""),
        help="Agent key matching SAAFAI_AGENT_KEY on the server",
    )
    parser.add_argument(
        "--company-id",
        default=os.getenv("SAAFAI_COMPANY_ID", ""),
        help="Optional company_id filter (default: sync all companies)",
    )
    parser.add_argument(
        "--sync-seconds",
        type=int,
        default=int(os.getenv("SAAFAI_SYNC_SECONDS", "15")),
        help="How often to sync camera settings from the UI (default: 15s)",
    )
    return parser.parse_args()


def _is_snapshot_url(stream_url: str) -> bool:
    lower = stream_url.lower().split("?", 1)[0]
    return lower.startswith(("http://", "https://")) and (
        lower.endswith((".jpg", ".jpeg", ".png", "/picture"))
        or "/isapi/" in lower and "/picture" in lower
    )


def _grab_http_snapshot(stream_url: str) -> bytes:
    parsed = urlparse(stream_url)
    auth = None
    clean_url = stream_url
    if parsed.username is not None:
        user = unquote(parsed.username)
        pwd = unquote(parsed.password or "")
        host_port = parsed.hostname or ""
        if parsed.port:
            host_port = f"{host_port}:{parsed.port}"
        clean_url = parsed._replace(netloc=host_port).geturl()
        auth = HTTPDigestAuth(user, pwd)

    res = requests.get(clean_url, auth=auth, timeout=12)
    if res.status_code == 401 and parsed.username is not None:
        res = requests.get(clean_url, auth=HTTPBasicAuth(user, pwd), timeout=12)
    res.raise_for_status()
    if not res.content:
        raise RuntimeError("Empty snapshot response from camera.")
    return res.content


def _grab_stream_frame(stream_url: str) -> bytes:
    import cv2

    src: Any = stream_url.strip()
    if src.isdigit():
        cap = cv2.VideoCapture(int(src))
    else:
        cap = cv2.VideoCapture(src, cv2.CAP_FFMPEG)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(src)

    if not cap.isOpened():
        cap.release()
        raise RuntimeError("Unable to open stream URL.")

    try:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        # Read a couple of frames to clear any initial keyframe buffer
        frame = None
        for _ in range(3):
            ok, candidate = cap.read()
            if ok and candidate is not None:
                frame = candidate
        if frame is None:
            raise RuntimeError("Failed to read frame from stream.")

        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok:
            raise RuntimeError("Failed to encode frame as JPEG.")
        return buf.tobytes()
    finally:
        cap.release()


def grab_frame_bytes(stream_url: str) -> bytes:
    if _is_snapshot_url(stream_url):
        return _grab_http_snapshot(stream_url)
    return _grab_stream_frame(stream_url)


def fetch_cameras(base_url: str, agent_key: str, company_id: str = "") -> List[Dict[str, Any]]:
    params = {"company_id": company_id} if company_id else {}
    res = requests.get(
        f"{base_url}/api/v1/agent/cameras",
        headers={"X-Agent-Key": agent_key},
        params=params,
        timeout=15,
    )
    res.raise_for_status()
    return res.json().get("cameras", [])


def upload_frame(
    base_url: str,
    company_id: str,
    camera_id: str,
    captured_at: str,
    jpeg_bytes: bytes,
) -> Dict[str, Any]: 
    filename = f"{camera_id}_{captured_at}.jpg"
    res = requests.post(
        f"{base_url}/api/v1/frames/analyze",
        data={
            "company_id": company_id,
            "camera_id": camera_id,
            "captured_at": captured_at,
        },
        files={"image": (filename, jpeg_bytes, "image/jpeg")},
        timeout=90,
    )
    if not res.ok:
        detail = res.text.strip()[:300]
        raise RuntimeError(f"HTTP {res.status_code} from {base_url}/api/v1/frames/analyze: {detail}")
    return res.json()


def send_heartbeat(
    base_url: str,
    agent_key: str,
    cam_db_id: int,
    status: str,
    last_error: Optional[str] = None,
    last_capture_at: Optional[str] = None,
    next_capture_in: Optional[int] = None,
) -> None:
    try:
        requests.post(
            f"{base_url}/api/v1/agent/heartbeat",
            headers={"X-Agent-Key": agent_key},
            json={
                "camera_db_id": cam_db_id,
                "status": status,
                "last_error": last_error,
                "last_capture_at": last_capture_at,
                "next_capture_in": next_capture_in,
            },
            timeout=10,
        )
    except Exception:
        pass


def main() -> None:
    args = _parse_args()
    base_url = args.url.rstrip("/")
    agent_key = args.agent_key.strip()
    company_filter = args.company_id.strip()
    sync_seconds = max(5, args.sync_seconds)

    if not agent_key:
        print(
            "[ERROR] Missing SAAFAI_AGENT_KEY. Set it as an env var or pass --agent-key.",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"[AGENT] Starting SaafAI On-Site Agent -> {base_url}")
    if company_filter:
        print(f"[AGENT] Scoped to company_id: {company_filter}")

    cameras: List[Dict[str, Any]] = []
    last_sync = 0.0
    last_capture_epoch: Dict[int, float] = {}
    last_capture_iso: Dict[int, str] = {}
    last_heartbeat_epoch: Dict[int, float] = {}

    while True:
        now = time.time()

        # 1. Periodically sync camera configs from Render UI / Neon Postgres
        if now - last_sync >= sync_seconds:
            try:
                cameras = fetch_cameras(base_url, agent_key, company_filter)
                last_sync = now
                print(f"[SYNC] Loaded {len(cameras)} camera(s) from UI")
            except Exception as exc:
                print(f"[SYNC ERROR] {exc}")
                last_sync = now

        # 2. Check each camera's schedule dynamically
        for cam in cameras:
            cam_db_id = int(cam["id"])
            company_id = cam["company_id"]
            camera_id = cam["camera_id"]
            interval = max(5, int(cam.get("capture_interval_seconds", 60)))

            if not cam.get("is_active", True) or not cam.get("capture_enabled", True):
                if now - last_heartbeat_epoch.get(cam_db_id, 0.0) >= 30:
                    send_heartbeat(base_url, agent_key, cam_db_id, "paused")
                    last_heartbeat_epoch[cam_db_id] = now
                continue

            prev = last_capture_epoch.get(cam_db_id, 0.0)
            elapsed = now - prev
            if elapsed >= interval:
                captured_dt = datetime.now(timezone.utc)
                captured_at = captured_dt.strftime("%Y%m%d_%H%M%S")
                try:
                    jpeg_bytes = grab_frame_bytes(cam["stream_url"])
                    result = upload_frame(base_url, company_id, camera_id, captured_at, jpeg_bytes)
                    last_capture_epoch[cam_db_id] = time.time()
                    last_capture_iso[cam_db_id] = captured_dt.isoformat()
                    last_heartbeat_epoch[cam_db_id] = time.time()
                    print(
                        f"[CAPTURED] {company_id}/{camera_id} -> "
                        f"Score {round(float(result.get('cleanliness_score') or 0) / 10.0, 1):.1f}/10 ({result.get('status')}) "
                        f"-> {result.get('image_url')}"
                    )
                    send_heartbeat(
                        base_url,
                        agent_key,
                        cam_db_id,
                        status="online",
                        last_capture_at=last_capture_iso[cam_db_id],
                        next_capture_in=interval,
                    )
                except Exception as exc:
                    last_capture_epoch[cam_db_id] = time.time()
                    last_heartbeat_epoch[cam_db_id] = time.time()
                    print(f"[CAPTURE ERROR] {company_id}/{camera_id}: {exc}")
                    send_heartbeat(
                        base_url,
                        agent_key,
                        cam_db_id,
                        status="offline",
                        last_error=str(exc),
                        last_capture_at=last_capture_iso.get(cam_db_id),
                    )
            elif now - last_heartbeat_epoch.get(cam_db_id, 0.0) >= 20:
                remaining = max(0, int(round(interval - elapsed)))
                send_heartbeat(
                    base_url,
                    agent_key,
                    cam_db_id,
                    status="online",
                    last_capture_at=last_capture_iso.get(cam_db_id),
                    next_capture_in=remaining,
                )
                last_heartbeat_epoch[cam_db_id] = now

        time.sleep(1)


if __name__ == "__main__":
    main()
