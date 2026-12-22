import asyncio
from datetime import datetime, timezone
import os
import threading
import time
import uuid
from typing import Any, Dict, Optional

import cv2

from ai_analyzer import analyze_frame
from cloudinary_storage import is_cloudinary_configured, upload_image_to_cloudinary
from database import insert_frame, list_cameras

# Use TCP for RTSP by default for fewer dropped packets / artifacts
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")


def mask_stream_url(url: str) -> str:
    """Mask embedded username/password in RTSP/HTTP URLs before returning to clients."""
    if "://" not in url or "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    if "@" not in rest:
        return url
    creds, host_part = rest.split("@", 1)
    if ":" in creds:
        return f"{scheme}://***:***@{host_part}"
    return f"{scheme}://***@{host_part}"


class CameraWorker:
    """Manages a single camera's live stream reader thread and scheduled Cloudinary capture."""

    def __init__(self, camera: Dict[str, Any]):
        self.camera: Dict[str, Any] = dict(camera)
        self._stop_event = threading.Event()
        self._frame_lock = threading.Lock()
        self._frame_cond = threading.Condition(self._frame_lock)
        self._capture_lock = asyncio.Lock()

        self._latest_jpeg: Optional[bytes] = None
        self._frame_seq: int = 0
        self._thread: Optional[threading.Thread] = None
        self._capture_task: Optional[asyncio.Task] = None

        self.status: str = "paused" if not self.camera.get("is_active", True) else "connecting"
        self.last_error: Optional[str] = None
        self.last_frame_at: Optional[float] = None
        self.last_capture_at: Optional[float] = None
        self.last_capture_error: Optional[str] = None
        self.fps: float = 0.0

    def start(self) -> None:
        if not self.camera.get("is_active", True):
            self.status = "paused"
            return

        if self._thread is None or not self._thread.is_alive():
            self._stop_event.clear()
            self.status = "connecting"
            self._thread = threading.Thread(
                target=self._reader_loop,
                name=f"cam-reader-{self.camera['id']}",
                daemon=True,
            )
            self._thread.start()

        if self._capture_task is None or self._capture_task.done():
            self._capture_task = asyncio.create_task(self._capture_loop())

    def stop(self) -> None:
        self._stop_event.set()
        with self._frame_cond:
            self._frame_cond.notify_all()
        if self._capture_task and not self._capture_task.done():
            self._capture_task.cancel()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._capture_task = None
        self.status = "paused"

    def update_config(self, new_camera: Dict[str, Any]) -> None:
        url_changed = new_camera["stream_url"] != self.camera["stream_url"]
        active_changed = bool(new_camera["is_active"]) != bool(self.camera["is_active"])
        self.camera = dict(new_camera)

        if not self.camera.get("is_active", True):
            self.stop()
            return

        if url_changed or active_changed:
            self.stop()
            self.start()

    def get_latest_jpeg(self) -> Optional[bytes]:
        with self._frame_lock:
            return self._latest_jpeg

    def wait_next_frame(self, last_seq: int, timeout: float = 2.0) -> tuple[int, Optional[bytes]]:
        with self._frame_cond:
            if self._frame_seq == last_seq and not self._stop_event.is_set():
                self._frame_cond.wait(timeout=timeout)
            return self._frame_seq, self._latest_jpeg

    def _open_capture(self) -> cv2.VideoCapture:
        src: Any = self.camera["stream_url"].strip()
        if src.isdigit():
            src = int(src)
            cap = cv2.VideoCapture(src)
        else:
            cap = cv2.VideoCapture(src, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap.release()
                cap = cv2.VideoCapture(src)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _reader_loop(self) -> None:
        backoff = 2.0
        target_interval = 1.0 / 15.0  # Cap MJPEG encoding at ~15 FPS to keep CPU low

        while not self._stop_event.is_set():
            self.status = "connecting" if backoff <= 2.0 else "reconnecting"
            cap: Optional[cv2.VideoCapture] = None
            try:
                cap = self._open_capture()
                if not cap.isOpened():
                    self.status = "offline"
                    self.last_error = "Unable to open stream URL."
                    self._stop_event.wait(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue

                self.status = "online"
                self.last_error = None
                backoff = 2.0
                last_encode = 0.0
                fps_counter = 0
                fps_window_start = time.time()

                while not self._stop_event.is_set():
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        self.status = "reconnecting"
                        self.last_error = "Stream frame read failed or disconnected."
                        break

                    now = time.time()
                    if now - last_encode < target_interval:
                        continue
                    last_encode = now

                    encoded_ok, buf = cv2.imencode(
                        ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82]
                    )
                    if not encoded_ok:
                        continue

                    jpeg_bytes = buf.tobytes()
                    with self._frame_cond:
                        self._latest_jpeg = jpeg_bytes
                        self._frame_seq += 1
                        self.last_frame_at = now
                        self._frame_cond.notify_all()

                    fps_counter += 1
                    elapsed = now - fps_window_start
                    if elapsed >= 2.0:
                        self.fps = round(fps_counter / elapsed, 1)
                        fps_counter = 0
                        fps_window_start = now

            except Exception as exc:
                self.status = "offline"
                self.last_error = str(exc)
            finally:
                if cap is not None:
                    cap.release()

            if not self._stop_event.is_set():
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2, 30.0)

    async def _capture_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.sleep(1.0)
                if not self.camera.get("is_active", True) or not self.camera.get("capture_enabled", True):
                    continue
                if self.status != "online" or self.get_latest_jpeg() is None:
                    continue

                interval = max(5, int(self.camera.get("capture_interval_seconds", 60)))
                now = time.time()
                if self.last_capture_at is not None and (now - self.last_capture_at) < interval:
                    continue

                await self.capture_and_analyze()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.last_capture_error = str(exc)

    async def capture_and_analyze(self) -> Dict[str, Any]:
        """Grab the latest frame from memory, analyze with AI, and upload to Cloudinary."""
        async with self._capture_lock:
            image_bytes = self.get_latest_jpeg()
            if not image_bytes:
                raise RuntimeError("No live frame available yet from this camera stream.")

            if not is_cloudinary_configured():
                raise RuntimeError(
                    "Cloudinary is not configured. Configure CLOUDINARY_URL or API keys in backend/.env."
                )

            company_id = self.camera["company_id"]
            camera_id = self.camera["camera_id"]
            now_dt = datetime.now(timezone.utc)
            captured_at = now_dt.strftime("%Y%m%d_%H%M%S")
            public_id = f"{captured_at}_{uuid.uuid4().hex[:6]}"
            filename = f"{camera_id}_{public_id}.jpg"

            upload_res = await asyncio.to_thread(
                upload_image_to_cloudinary,
                image_bytes,
                public_id,
                company_id,
                camera_id,
            )

            analysis = await asyncio.to_thread(
                analyze_frame,
                image_bytes,
                camera_id,
                "image/jpeg",
            )

            received_at = now_dt.isoformat()
            record = {
                "company_id": company_id,
                "camera_id": camera_id,
                "captured_at": captured_at,
                "received_at": received_at,
                "filename": filename,
                "image_path": upload_res["secure_url"],
                "image_url": upload_res["secure_url"],
                "cloudinary_public_id": upload_res["public_id"],
                **analysis,
            }
            frame_id = await asyncio.to_thread(insert_frame, record)

            self.last_capture_at = time.time()
            self.last_capture_error = None

            return {
                "id": frame_id,
                **record,
            }

    def telemetry(self) -> Dict[str, Any]:
        interval = max(5, int(self.camera.get("capture_interval_seconds", 60)))
        next_in: Optional[int] = None
        if self.camera.get("is_active") and self.camera.get("capture_enabled"):
            if self.last_capture_at is None:
                next_in = 0 if self.status == "online" else None
            else:
                remaining = int(round(interval - (time.time() - self.last_capture_at)))
                next_in = max(0, remaining)

        return {
            "status": self.status,
            "fps": self.fps,
            "has_frame": self._latest_jpeg is not None,
            "last_error": self.last_error,
            "last_capture_at": (
                datetime.fromtimestamp(self.last_capture_at, tz=timezone.utc).isoformat()
                if self.last_capture_at
                else None
            ),
            "next_capture_in": next_in,
            "last_capture_error": self.last_capture_error,
        }


class StreamManager:
    """Registry of active CameraWorkers synchronized with the database."""

    def __init__(self) -> None:
        self._workers: Dict[int, CameraWorker] = {}
        self._agent_telemetry: Dict[int, Dict[str, Any]] = {}

    @staticmethod
    def is_cloud_rtsp_disabled() -> bool:
        return os.getenv("ENABLE_STREAM_WORKERS", "false").strip().lower() != "true"

    def start_all(self) -> None:
        if self.is_cloud_rtsp_disabled():
            return
        for cam in list_cameras():
            self.sync_camera(cam)

    def stop_all(self) -> None:
        for worker in list(self._workers.values()):
            worker.stop()
        self._workers.clear()

    def sync_camera(self, cam: Dict[str, Any]) -> Optional[CameraWorker]:
        if self.is_cloud_rtsp_disabled():
            return None
        cam_id = int(cam["id"])
        worker = self._workers.get(cam_id)
        if worker is None:
            worker = CameraWorker(cam)
            self._workers[cam_id] = worker
            worker.start()
        else:
            worker.update_config(cam)
        return worker

    def remove_camera(self, cam_db_id: int) -> None:
        self._agent_telemetry.pop(cam_db_id, None)
        worker = self._workers.pop(cam_db_id, None)
        if worker:
            worker.stop()

    def record_agent_heartbeat(
        self,
        cam_db_id: int,
        status: str,
        last_error: Optional[str] = None,
        last_capture_at: Optional[str] = None,
        next_capture_in: Optional[int] = None,
    ) -> None:
        self._agent_telemetry[cam_db_id] = {
            "status": status,
            "fps": 0.0,
            "has_frame": False,
            "last_error": last_error,
            "last_capture_at": last_capture_at,
            "next_capture_in": next_capture_in,
            "last_capture_error": last_error if status == "error" else None,
            "updated_at": time.time(),
            "via_agent": True,
        }

    def get_worker(self, cam_db_id: int) -> Optional[CameraWorker]:
        if self.is_cloud_rtsp_disabled():
            return None
        return self._workers.get(cam_db_id)

    def get_telemetry(self, cam_db_id: int) -> Dict[str, Any]:
        worker = self._workers.get(cam_db_id)
        if worker:
            return worker.telemetry()

        agent_info = self._agent_telemetry.get(cam_db_id)
        if agent_info and (time.time() - agent_info["updated_at"]) < 90:
            return {k: v for k, v in agent_info.items() if k != "updated_at"}

        if self.is_cloud_rtsp_disabled():
            return {
                "status": "awaiting_agent",
                "fps": 0.0,
                "has_frame": False,
                "last_error": "Waiting for on-site capture.py agent to connect.",
                "last_capture_at": agent_info.get("last_capture_at") if agent_info else None,
                "next_capture_in": None,
                "last_capture_error": None,
                "via_agent": True,
            }

        return {
            "status": "paused",
            "fps": 0.0,
            "has_frame": False,
            "last_error": None,
            "last_capture_at": None,
            "next_capture_in": None,
            "last_capture_error": None,
        }

    def active_count(self) -> int:
        if self.is_cloud_rtsp_disabled():
            now = time.time()
            return sum(
                1
                for info in self._agent_telemetry.values()
                if info.get("status") == "online" and (now - info["updated_at"]) < 90
            )
        return sum(1 for w in self._workers.values() if w.status == "online")


stream_manager = StreamManager()
