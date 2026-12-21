# SaafAI CCTV Backend (Demo)

A lightweight FastAPI backend that receives captured CCTV images from `../capture.py`, runs AI cleanliness analysis (using **Google Gemini Vision** when `GEMINI_API_KEY` is set, or an automatic **Mock Demo** analyzer when no key is configured), stores results in SQLite, and serves a live dashboard.

## What Is Needed

1. **Python 3.10+**
2. **Backend packages** (`backend/requirements.txt`):
   - `fastapi` & `uvicorn` (web API & server)
   - `python-multipart` (for receiving uploaded JPEG images)
   - `python-dotenv` (for `.env` configuration)
   - `google-genai` (optional, for real Gemini Vision AI analysis)
3. **Optional Gemini API Key** (for real AI image analysis; works without it in `mock_demo` mode).

## Quick Start

1. Install dependencies:
   ```powershell
   cd backend
   pip install -r requirements.txt
   ```

2. (Optional) Enable real Gemini Vision AI & Cloudinary storage:
   - Create `.env` inside `backend/`
   - Set `GEMINI_API_KEY=your_api_key_here` for Gemini Vision
   - Set `CLOUDINARY_URL=cloudinary://API_KEY:API_SECRET@CLOUD_NAME` (or `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET`) to store uploaded frames on Cloudinary instead of local disk

3. Start the backend server:
   ```powershell
   python -m uvicorn app:app --host 0.0.0.0 --port 8000 --reload
   ```

4. Open the live dashboard in your browser:
   - Dashboard: `http://127.0.0.1:8000/`
   - API Docs (Swagger): `http://127.0.0.1:8000/docs`

5. Run the CCTV capture script in a second terminal (already pointed to `http://127.0.0.1:8000/api/v1/frames/analyze`):
   ```powershell
   python capture.py
   ```

## API Endpoints

- `POST /api/v1/frames/analyze` — Accepts `camera_id`, `captured_at`, and `image` (multipart/form-data)
- `GET /api/v1/frames` — List analyzed frames
- `GET /api/v1/frames/{frame_id}` — Get a single frame analysis
- `GET /api/v1/stats` — Summary statistics
- `GET /health` — Server & AI mode status
