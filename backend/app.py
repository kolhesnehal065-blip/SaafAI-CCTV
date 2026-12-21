from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from ai_analyzer import analyze_frame
from cloudinary_storage import is_cloudinary_configured, upload_image_to_cloudinary
from database import UPLOAD_DIR, get_frame, get_stats, init_db, insert_frame, list_frames

load_dotenv()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="SaafAI CCTV Backend (Demo)",
    version="1.0.0",
    description="Receives CCTV frames from capture.py, runs AI cleanliness analysis, and serves a live dashboard.",
    lifespan=lifespan,
)

try:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    # Read-only filesystem fallback (e.g. Vercel): use /tmp for uploads
    UPLOAD_DIR = Path("/tmp/saafai_uploads")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")


@app.get("/health")
def health():
    api_key_configured = bool(os.getenv("GEMINI_API_KEY", "").strip())
    ai_mode = os.getenv("AI_MODE", "auto").strip().lower()
    active_mode = "gemini_vision" if (api_key_configured and ai_mode != "mock") else "mock_demo"
    return {
        "status": "ok",
        "ai_mode": active_mode,
        "model": os.getenv("GEMINI_MODEL", "gemini-2.5-flash") if active_mode == "gemini_vision" else "saafai-mock-v1",
        "storage": "cloudinary" if is_cloudinary_configured() else "local",
    }


@app.post("/api/v1/frames/analyze")
async def analyze_uploaded_frame(
    camera_id: str = Form(...),
    captured_at: str = Form(...),
    image: UploadFile = File(...),
):
    image_bytes = await image.read()
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Uploaded image is empty.")

    safe_name = Path(image.filename or f"{camera_id}_{captured_at}.jpg").name
    stored_filename = f"{camera_id}_{captured_at}_{safe_name}"
    # Avoid duplicate camera_id prefix if filename already starts with it
    if safe_name.startswith(f"{camera_id}_"):
        stored_filename = safe_name

    if is_cloudinary_configured():
        public_id = Path(stored_filename).stem
        image_url = upload_image_to_cloudinary(image_bytes=image_bytes, public_id=public_id)
        image_path = image_url
    else:
        dest_path = UPLOAD_DIR / stored_filename
        dest_path.write_bytes(image_bytes)
        image_url = f"/uploads/{stored_filename}"
        image_path = str(dest_path)

    mime_type = image.content_type or "image/jpeg"
    analysis = analyze_frame(image_bytes=image_bytes, camera_id=camera_id, mime_type=mime_type)

    received_at = datetime.now(timezone.utc).isoformat()
    record = {
        "camera_id": camera_id,
        "captured_at": captured_at,
        "received_at": received_at,
        "filename": stored_filename,
        "image_path": image_path,
        "image_url": image_url,
        **analysis,
    }
    frame_id = insert_frame(record)

    return {
        "id": frame_id,
        "camera_id": camera_id,
        "captured_at": captured_at,
        "received_at": received_at,
        "image_url": image_url,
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
    camera_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
):
    return {"frames": list_frames(camera_id=camera_id, limit=limit)}


@app.get("/api/v1/frames/{frame_id}")
def get_single_frame(frame_id: int):
    frame = get_frame(frame_id)
    if not frame:
        raise HTTPException(status_code=404, detail="Frame not found")
    return frame


@app.get("/api/v1/stats")
def stats():
    return get_stats()


@app.get("/", response_class=HTMLResponse)
def dashboard():
    return """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SaafAI CCTV — Live Demo Dashboard</title>
  <style>
    :root {
      --bg: #0b1120;
      --card: #111827;
      --border: #1f2937;
      --text: #f3f4f6;
      --muted: #9ca3af;
      --green: #10b981;
      --yellow: #f59e0b;
      --red: #ef4444;
      --blue: #3b82f6;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 24px;
    }
    .header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      margin-bottom: 24px;
    }
    .title { font-size: 1.5rem; font-weight: 700; margin: 0; }
    .badge {
      padding: 6px 12px;
      border-radius: 999px;
      font-size: 0.85rem;
      font-weight: 600;
      background: #1e293b;
      border: 1px solid var(--border);
    }
    .stats {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }
    .stat-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
    }
    .stat-label { color: var(--muted); font-size: 0.85rem; }
    .stat-val { font-size: 1.8rem; font-weight: 700; margin-top: 6px; }
    .carousel-toolbar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 12px;
      gap: 12px;
    }
    .carousel-controls {
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .nav-btn {
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 6px 14px;
      font-size: 0.9rem;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.2s, border-color 0.2s;
    }
    .nav-btn:hover {
      background: #1e293b;
      border-color: var(--blue);
    }
    .carousel-track {
      display: flex;
      gap: 28px;
      overflow-x: auto;
      padding: 48px calc(50% - 170px);
      scrollbar-width: none;
      -webkit-mask-image: linear-gradient(to right, transparent 0%, black 7%, black 93%, transparent 100%);
      mask-image: linear-gradient(to right, transparent 0%, black 7%, black 93%, transparent 100%);
    }
    .carousel-track::-webkit-scrollbar { display: none; }
    .frame-card {
      flex: 0 0 340px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      will-change: transform, opacity;
      transition: box-shadow 0.35s ease, border-color 0.35s ease;
      cursor: pointer;
    }
    .frame-card.is-center {
      z-index: 2;
      border-color: var(--blue);
      box-shadow: 0 22px 48px rgba(0, 0, 0, 0.6);
    }
    .frame-card img {
      width: 100%;
      height: 200px;
      object-fit: cover;
      background: #000;
    }
    .frame-body { padding: 14px; display: flex; flex-direction: column; gap: 8px; }
    .row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .pill {
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 0.75rem;
      font-weight: 700;
      text-transform: uppercase;
    }
    .clean { background: rgba(16, 185, 129, 0.15); color: var(--green); }
    .needs_attention { background: rgba(245, 158, 11, 0.15); color: var(--yellow); }
    .critical { background: rgba(239, 68, 68, 0.15); color: var(--red); }
    .muted { color: var(--muted); font-size: 0.85rem; }
    .issues { display: flex; flex-wrap: wrap; gap: 6px; }
    .issue-tag {
      background: #1f2937;
      color: #fca5a5;
      padding: 2px 8px;
      border-radius: 6px;
      font-size: 0.78rem;
    }
    .empty {
      background: var(--card);
      border: 1px dashed var(--border);
      border-radius: 12px;
      padding: 40px;
      text-align: center;
      color: var(--muted);
    }
  </style>
</head>
<body>
  <div class="header">
    <div>
      <h1 class="title">SaafAI CCTV — Live Analysis Dashboard</h1>
      <div class="muted">Auto-refreshes every 5 seconds · Endpoint: <code>POST /api/v1/frames/analyze</code></div>
    </div>
    <div id="modeBadge" class="badge">Loading mode...</div>
  </div>

  <div class="stats">
    <div class="stat-card"><div class="stat-label">Total Frames</div><div id="totalFrames" class="stat-val">0</div></div>
    <div class="stat-card"><div class="stat-label">Clean</div><div id="cleanFrames" class="stat-val" style="color:var(--green)">0</div></div>
    <div class="stat-card"><div class="stat-label">Needs Attention</div><div id="attentionFrames" class="stat-val" style="color:var(--yellow)">0</div></div>
    <div class="stat-card"><div class="stat-label">Avg Score</div><div id="avgScore" class="stat-val">0</div></div>
  </div>

  <div class="carousel-toolbar">
    <div id="carouselCounter" class="badge">00 / 00</div>
    <div class="carousel-controls">
      <button id="prevBtn" class="nav-btn" type="button">‹ Prev</button>
      <button id="nextBtn" class="nav-btn" type="button">Next ›</button>
      <button id="autoBtn" class="nav-btn" type="button">Pause Auto</button>
    </div>
  </div>

  <div id="framesContainer" class="carousel-track"></div>

  <script>
    let lastSignature = '';
    let activeIndex = 0;
    let isAutoPlaying = true;
    let isHovered = false;

    function getCards() {
      return Array.from(document.querySelectorAll('#framesContainer .frame-card'));
    }

    let scrollAnimId = null;

    function updateCenterCard() {
      const container = document.getElementById('framesContainer');
      const cards = getCards();
      if (!cards.length) {
        document.getElementById('carouselCounter').textContent = '00 / 00';
        return;
      }
      const centerX = container.scrollLeft + container.clientWidth / 2;
      let closestIdx = 0;
      let minDist = Infinity;

      cards.forEach((card, idx) => {
        const cardCenter = card.offsetLeft + card.offsetWidth / 2;
        const dist = Math.abs(centerX - cardCenter);
        if (dist < minDist) {
          minDist = dist;
          closestIdx = idx;
        }
        // Smoothly interpolate scale (0.86..1.08) and opacity (0.55..1.0)
        const ratio = Math.min(dist / 360, 1);
        const eased = 1 - Math.pow(ratio, 1.5);
        const scale = 0.86 + eased * 0.22;
        const opacity = 0.55 + eased * 0.45;
        card.style.transform = `scale(${scale.toFixed(3)})`;
        card.style.opacity = opacity.toFixed(3);
      });

      activeIndex = closestIdx;
      cards.forEach((card, idx) => card.classList.toggle('is-center', idx === closestIdx));
      const pad = (n) => String(n).padStart(2, '0');
      document.getElementById('carouselCounter').textContent = `${pad(closestIdx + 1)} / ${pad(cards.length)}`;
    }

    function scrollToCard(index, duration = 650) {
      const container = document.getElementById('framesContainer');
      const cards = getCards();
      if (!cards.length) return;
      const wrapped = ((index % cards.length) + cards.length) % cards.length;
      const target = cards[wrapped];
      const targetLeft = target.offsetLeft - (container.clientWidth - target.offsetWidth) / 2;

      if (scrollAnimId) cancelAnimationFrame(scrollAnimId);
      const startLeft = container.scrollLeft;
      const delta = targetLeft - startLeft;
      if (Math.abs(delta) < 1 || duration <= 0) {
        container.scrollLeft = targetLeft;
        updateCenterCard();
        return;
      }

      const startTime = performance.now();
      const easeInOutCubic = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

      function step(now) {
        const elapsed = now - startTime;
        const progress = Math.min(elapsed / duration, 1);
        container.scrollLeft = startLeft + delta * easeInOutCubic(progress);
        updateCenterCard();
        if (progress < 1) {
          scrollAnimId = requestAnimationFrame(step);
        } else {
          scrollAnimId = null;
        }
      }
      scrollAnimId = requestAnimationFrame(step);
    }

    const containerEl = document.getElementById('framesContainer');
    containerEl.addEventListener('scroll', () => window.requestAnimationFrame(updateCenterCard));
    containerEl.addEventListener('mouseenter', () => { isHovered = true; });
    containerEl.addEventListener('mouseleave', () => { isHovered = false; });
    window.addEventListener('resize', updateCenterCard);

    document.getElementById('prevBtn').addEventListener('click', () => scrollToCard(activeIndex - 1));
    document.getElementById('nextBtn').addEventListener('click', () => scrollToCard(activeIndex + 1));
    document.getElementById('autoBtn').addEventListener('click', (e) => {
      isAutoPlaying = !isAutoPlaying;
      e.target.textContent = isAutoPlaying ? 'Pause Auto' : 'Resume Auto';
    });

    setInterval(() => {
      if (isAutoPlaying && !isHovered && getCards().length > 1) {
        scrollToCard(activeIndex + 1);
      }
    }, 3000);

    async function refreshDashboard() {
      try {
        const [healthRes, statsRes, framesRes] = await Promise.all([
          fetch('/health'),
          fetch('/api/v1/stats'),
          fetch('/api/v1/frames?limit=24')
        ]);
        const health = await healthRes.json();
        const stats = await statsRes.json();
        const framesData = await framesRes.json();

        document.getElementById('modeBadge').textContent =
          `AI Mode: ${health.ai_mode} (${health.model}) · Storage: ${health.storage}`;
        document.getElementById('totalFrames').textContent = stats.total_frames;
        document.getElementById('cleanFrames').textContent = stats.clean_frames;
        document.getElementById('attentionFrames').textContent = stats.attention_frames;
        document.getElementById('avgScore').textContent = `${stats.avg_score}/100`;

        const container = document.getElementById('framesContainer');
        if (!framesData.frames.length) {
          lastSignature = '';
          container.className = '';
          container.innerHTML = '<div class="empty">No frames received yet. Start <code>capture.py</code> or POST an image to <code>/api/v1/frames/analyze</code>.</div>';
          updateCenterCard();
          return;
        }

        const signature = framesData.frames.map(f => f.id).join(',');
        if (signature === lastSignature) return;
        lastSignature = signature;

        container.className = 'carousel-track';
        container.innerHTML = framesData.frames.map((f, idx) => `
          <div class="frame-card" onclick="scrollToCard(${idx})">
            <img src="${f.image_url}" alt="${f.camera_id}" />
            <div class="frame-body">
              <div class="row">
                <strong>${f.camera_id}</strong>
                <span class="pill ${f.status}">${f.status.replace('_', ' ')} · ${f.cleanliness_score}/100</span>
              </div>
              <div class="muted">Captured: ${f.captured_at} · Model: ${f.model_name}</div>
              <div>${f.summary}</div>
              ${f.issues.length ? `<div class="issues">${f.issues.map(i => `<span class="issue-tag">${i}</span>`).join('')}</div>` : ''}
            </div>
          </div>
        `).join('');

        requestAnimationFrame(() => {
          scrollToCard(Math.min(activeIndex, framesData.frames.length - 1));
          updateCenterCard();
        });
      } catch (err) {
        console.error('Dashboard refresh error:', err);
      }
    }
    refreshDashboard();
    setInterval(refreshDashboard, 5000);
  </script>
</body>
</html>
"""
