# SaafAI CCTV — Operations Center

A real-time multi-company CCTV monitoring system built with FastAPI, OpenCV, Google Gemini Vision, and Cloudinary.

- **Live RTSP / HTTP / MJPEG Stream Relay**: Ingests `rtsp://`, HTTP/MJPEG, or webcam streams in background threads and serves low-latency MJPEG feeds to the Operations Center UI.
- **Per-Camera Capture Scheduler**: Configure each camera's `company_id`, `camera_id`, stream URL, and screenshot interval (minimum 5s).
- **Strict Cloudinary Archival**: Captured frames are never written to local disk—they are uploaded directly from memory to Cloudinary under `{CLOUDINARY_FOLDER}/{company_id}/{camera_id}/`.

## Local Quick Start

1. Install dependencies (Python 3.10+):
   ```powershell
   cd backend
   pip install -r requirements.txt
   ```

2. Configure `backend/.env`:
   - `CLOUDINARY_URL=cloudinary://API_KEY:API_SECRET@CLOUD_NAME` (or `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET`) — **required** (ensure the key has upload/`create` permissions).
   - `GEMINI_API_KEY=your_api_key_here` (optional; falls back to `mock_demo` if omitted).
   - `CLOUDINARY_FOLDER=saafai-cctv` (optional base folder).

3. Start the server:
   ```powershell
   python -m uvicorn app:app --host 0.0.0.0 --port 8000 --reload
   ```

4. Open the Operations Center:
   - Dashboard: `http://127.0.0.1:8000/`
   - Swagger API Docs: `http://127.0.0.1:8000/docs`
   - Health Check: `http://127.0.0.1:8000/health`

## Docker Deployment (Recommended for VPS / On-Prem)

From `SaafAI-CCTV/`:
```powershell
docker compose up -d --build
```
This runs the backend on port `8000` with a persistent Docker volume (`saafai_db`) mounted at `/app/storage` for SQLite metadata.

## Cloud Deployment (Railway / Render / Fly.io)

1. Push the repository to GitHub.
2. Create a new Web Service / Docker service with **Root Directory** set to `backend` (uses `backend/Dockerfile`).
3. Add a **Persistent Volume** mounted at `/app/storage` so camera configurations and frame metadata persist across deploys.
4. Set Environment Variables:
   - `CLOUDINARY_URL` (or `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET`)
   - `GEMINI_API_KEY`
   - `CLOUDINARY_FOLDER=saafai-cctv`
5. **Networking Note for RTSP**: If your cameras are on a private LAN (`192.168.x.x` / `10.x.x.x`), a cloud-hosted container cannot reach them directly—either run `docker compose up -d` on an on-site machine/VM on that LAN (with Cloudflare Tunnel/Tailscale for remote dashboard access) or expose/tunnel the RTSP streams securely.

## Key API Endpoints

- `GET /api/v1/cameras` — List cameras (stream credentials masked) & live telemetry
- `POST /api/v1/cameras` — Register a camera (`company_id`, `camera_id`, `stream_url`, `capture_interval_seconds`)
- `PATCH /api/v1/cameras/{id}` — Update stream URL, interval, or pause/resume
- `DELETE /api/v1/cameras/{id}` — Stop worker and remove camera
- `GET /api/v1/cameras/{id}/live` — Live MJPEG stream relay
- `POST /api/v1/cameras/{id}/capture` — Capture, analyze, and upload to Cloudinary immediately
- `GET /api/v1/frames` — List analyzed frames (filterable by `company_id`, `camera_id`, `status`)
- `GET /api/v1/stats` — Aggregate cleanliness statistics
- `GET /health` — Server, AI mode, Cloudinary, and active stream status
