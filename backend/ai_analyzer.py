import hashlib
import json
import os
from typing import Any, Dict

CLEANLINESS_PROMPT = """You are SaafAI, an AI CCTV cleanliness & hygiene inspector.
Analyze this CCTV frame and return ONLY valid JSON with these exact keys:
{
  "cleanliness_score": <integer 0 to 100>,
  "is_clean": <boolean, true if score >= 75>,
  "status": "<one of: clean, needs_attention, critical>",
  "issues": [<short strings describing any litter, overflowing bins, spills, clutter, or hygiene issues; empty list if clean>],
  "summary": "<1-2 concise sentences describing the scene and cleanliness state>"
}
"""


def _mock_analyze(image_bytes: bytes, camera_id: str, fallback_reason: str = "") -> Dict[str, Any]:
    """Deterministic demo analyzer used when no Gemini API key is configured."""
    digest = hashlib.sha256(image_bytes).digest()
    bucket = digest[0] % 10

    if bucket < 6:
        score = 82 + (digest[1] % 17)  # 82..98
        is_clean = True
        status = "clean"
        issues = []
        summary = (
            f"Demo AI: Area monitored by {camera_id} appears tidy with no visible litter or spills."
        )
    elif bucket < 9:
        score = 52 + (digest[1] % 20)  # 52..71
        is_clean = False
        status = "needs_attention"
        issues = ["scattered litter", "minor clutter near walkway"]
        summary = (
            f"Demo AI: Minor litter detected in {camera_id} view; housekeeping attention recommended."
        )
    else:
        score = 25 + (digest[1] % 20)  # 25..44
        is_clean = False
        status = "critical"
        issues = ["overflowing waste bin", "heavy debris on floor"]
        summary = (
            f"Demo AI: Significant waste accumulation detected on {camera_id}; immediate cleanup needed."
        )

    raw = {"demo_size_bytes": len(image_bytes)}
    if fallback_reason:
        raw["fallback_reason"] = fallback_reason

    return {
        "ai_mode": "mock_demo",
        "model_name": "saafai-mock-v1",
        "cleanliness_score": score,
        "is_clean": is_clean,
        "status": status,
        "issues": issues,
        "summary": summary,
        "raw_response": raw,
    }


def _gemini_analyze(image_bytes: bytes, mime_type: str, api_key: str, model_name: str) -> Dict[str, Any]:
    """Analyze a CCTV frame using Google Gemini Vision via google-genai."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model_name,
        contents=[
            types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
            CLEANLINESS_PROMPT,
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.2,
        ),
    )

    text = (response.text or "").strip()
    parsed = json.loads(text)

    score = int(parsed.get("cleanliness_score", 75))
    score = max(0, min(100, score))
    is_clean = bool(parsed.get("is_clean", score >= 75))
    status = str(parsed.get("status", "clean" if is_clean else "needs_attention"))
    issues = [str(item) for item in parsed.get("issues", [])]
    summary = str(parsed.get("summary", "Analysis completed."))

    return {
        "ai_mode": "gemini_vision",
        "model_name": model_name,
        "cleanliness_score": score,
        "is_clean": is_clean,
        "status": status,
        "issues": issues,
        "summary": summary,
        "raw_response": parsed,
    }


def analyze_frame(image_bytes: bytes, camera_id: str, mime_type: str = "image/jpeg") -> Dict[str, Any]:
    """Analyze an uploaded CCTV image using Gemini Vision or the mock demo analyzer."""
    ai_mode = os.getenv("AI_MODE", "auto").strip().lower()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

    if ai_mode == "mock" or (ai_mode == "auto" and not api_key):
        return _mock_analyze(image_bytes, camera_id)

    if not api_key:
        return _mock_analyze(
            image_bytes,
            camera_id,
            fallback_reason="GEMINI_API_KEY not set; using mock demo analyzer.",
        )

    try:
        return _gemini_analyze(image_bytes, mime_type, api_key, model_name)
    except Exception as exc:
        if os.getenv("ALLOW_MOCK_FALLBACK", "true").strip().lower() == "true":
            return _mock_analyze(
                image_bytes,
                camera_id,
                fallback_reason=f"Gemini error: {exc}",
            )
        raise
