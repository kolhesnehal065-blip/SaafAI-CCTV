import hashlib
import json
import os
from typing import Any, Dict, List

CLEANLINESS_PROMPT = """You are SaafAI, a precision computer-vision CCTV cleanliness & litter inspector.
Your job is to inspect the image carefully, detect EVERY visible piece of litter, spill, stain, clutter, or overflowing waste bin, pinpoint its EXACT location with a tight bounding box, and score the scene from 0 to 100.

Start from a base score of 100 and deduct points for each concrete visible issue.
Return ONLY valid JSON with these exact keys:
{
  "cleanliness_score": <integer 0 to 100>,
  "is_clean": <boolean, true if score >= 75>,
  "status": "<one of: clean, needs_attention, critical>",
  "issues": [<concise strings naming each detected item/issue; empty list if clean>],
  "score_deductions": [
    {
      "category": "<one of: Litter, Waste Bin, Spill, Clutter, Surface Dirt, Odor/Hygiene, Other>",
      "reason": "<specific visual description of the exact item(s) and why points were deducted, e.g. 'Crumpled white paper wrapper on floor near left chair wheel'>",
      "points_deducted": <positive integer>,
      "severity": "<one of: minor, moderate, major, critical>",
      "location": "<precise spatial position, e.g. 'bottom-left near desk leg', 'center floor tile', 'top-right by trash bin'>",
      "bbox": [<ymin 0-1000>, <xmin 0-1000>, <ymax 0-1000>, <xmax 0-1000>]
    }
  ],
  "summary": "<1-2 concise sentences describing overall cleanliness and exact findings>"
}
Strict rules:
- Each bbox MUST tightly enclose the actual visible defect/litter/spill/clutter item in normalized [ymin, xmin, ymax, xmax] coordinates from 0 to 1000 (do NOT draw one giant box over the whole floor unless the entire floor is covered in debris).
- Separate distinct litter items or clusters into their own entries when clearly separated.
- Only deduct points for issues you can actually see in the image. Do not invent litter if the floor is clean.
- The sum of points_deducted across score_deductions MUST equal (100 - cleanliness_score).
- If cleanliness_score is 100, return empty lists for both issues and score_deductions.
"""


def _default_region_for_location(location: str, idx: int) -> Dict[str, Any]:
    """Return a clean percentage-based region (x, y, w, h) derived from location hints."""
    low = (location or "").lower()
    if any(k in low for k in ("top left", "upper left", "entrance")):
        return {"x": 10, "y": 16, "w": 26, "h": 28, "estimated": True}
    if any(k in low for k in ("top right", "upper right", "bin")):
        return {"x": 64, "y": 20, "w": 24, "h": 30, "estimated": True}
    if any(k in low for k in ("walkway", "edge", "side", "corridor")):
        return {"x": 60, "y": 54, "w": 28, "h": 26, "estimated": True}
    if any(k in low for k in ("foreground", "bottom")):
        return {"x": 30, "y": 60, "w": 36, "h": 26, "estimated": True}
    if any(k in low for k in ("center", "middle", "main floor")):
        return {"x": 34, "y": 42, "w": 30, "h": 28, "estimated": True}
    presets = [
        {"x": 28, "y": 44, "w": 26, "h": 24, "estimated": True},
        {"x": 58, "y": 50, "w": 25, "h": 24, "estimated": True},
        {"x": 16, "y": 56, "w": 24, "h": 22, "estimated": True},
        {"x": 46, "y": 24, "w": 24, "h": 22, "estimated": True},
    ]
    return dict(presets[idx % len(presets)])


def _normalize_region(raw_bbox: Any, raw_region: Any, location: str, idx: int) -> Dict[str, Any]:
    """Normalize Gemini [ymin, xmin, ymax, xmax] (0-1000) or {x,y,w,h} (%) into percentage dict."""
    if isinstance(raw_region, dict):
        try:
            x = max(0.0, min(95.0, float(raw_region.get("x", 0))))
            y = max(0.0, min(95.0, float(raw_region.get("y", 0))))
            w = max(6.0, min(100.0 - x, float(raw_region.get("w", 20))))
            h = max(6.0, min(100.0 - y, float(raw_region.get("h", 20))))
            return {
                "x": round(x, 1),
                "y": round(y, 1),
                "w": round(w, 1),
                "h": round(h, 1),
                "estimated": bool(raw_region.get("estimated", False)),
            }
        except (TypeError, ValueError):
            pass

    if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
        try:
            vals = [float(v) for v in raw_bbox]
            scale = 10.0 if max(vals) > 1.0 else 0.01  # 0..1000 -> 0..100%
            ymin, xmin, ymax, xmax = [max(0.0, min(100.0, v / scale)) for v in vals]
            if ymax > ymin and xmax > xmin:
                x = round(xmin, 1)
                y = round(ymin, 1)
                w = round(max(6.0, min(100.0 - x, xmax - xmin)), 1)
                h = round(max(6.0, min(100.0 - y, ymax - ymin)), 1)
                return {"x": x, "y": y, "w": w, "h": h, "estimated": False}
        except (TypeError, ValueError):
            pass

    return _default_region_for_location(location, idx)


def _severity_for_points(points: int) -> str:
    if points >= 25:
        return "critical"
    if points >= 15:
        return "major"
    if points >= 8:
        return "moderate"
    return "minor"


def _guess_category(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in ("bin", "trash", "garbage", "overflow")):
        return "Waste Bin"
    if any(k in low for k in ("spill", "wet", "liquid", "leak", "stain")):
        return "Spill"
    if any(k in low for k in ("clutter", "boxes", "debris", "mess", "pile")):
        return "Clutter"
    if any(k in low for k in ("dirt", "dust", "mud", "scuff", "mark", "floor")):
        return "Surface Dirt"
    if any(k in low for k in ("litter", "wrapper", "paper", "plastic", "bottle", "cup")):
        return "Litter"
    if any(k in low for k in ("odor", "hygiene", "sanit", "waste")):
        return "Odor/Hygiene"
    return "Other"


def normalize_score_deductions(
    raw_deductions: Any,
    score: int,
    issues: List[str],
) -> List[Dict[str, Any]]:
    """Return normalized structured score deductions, deriving sensible reasons if missing."""
    safe_score = max(0, min(100, int(score)))
    total_deducted = max(0, 100 - safe_score)

    normalized: List[Dict[str, Any]] = []
    if isinstance(raw_deductions, list):
        for item in raw_deductions:
            if not isinstance(item, dict):
                continue
            reason = str(item.get("reason", "")).strip()
            if not reason:
                continue
            pts = max(1, int(item.get("points_deducted", 1) or 1))
            category = str(item.get("category") or _guess_category(reason)).strip()
            severity = str(item.get("severity") or _severity_for_points(pts)).strip().lower()
            if severity not in ("minor", "moderate", "major", "critical"):
                severity = _severity_for_points(pts)
            location = str(item.get("location") or "Camera frame").strip()
            region = _normalize_region(
                item.get("bbox"),
                item.get("region"),
                location,
                len(normalized),
            )
            normalized.append({
                "category": category,
                "reason": reason,
                "points_deducted": pts,
                "severity": severity,
                "location": location,
                "region": region,
            })

    if normalized:
        return normalized

    if total_deducted == 0:
        return []

    clean_issues = [str(i).strip() for i in (issues or []) if str(i).strip()]
    if clean_issues:
        count = len(clean_issues)
        base_pts = total_deducted // count
        remainder = total_deducted % count
        derived: List[Dict[str, Any]] = []
        for idx, issue_text in enumerate(clean_issues):
            pts = base_pts + (1 if idx < remainder else 0)
            if pts <= 0:
                continue
            derived.append({
                "category": _guess_category(issue_text),
                "reason": issue_text,
                "points_deducted": pts,
                "severity": _severity_for_points(pts),
                "location": "Detected in frame",
                "region": _default_region_for_location(issue_text, idx),
            })
        return derived

    return [{
        "category": "General Hygiene",
        "reason": "Overall cleanliness fell below the 100-point baseline score.",
        "points_deducted": total_deducted,
        "severity": _severity_for_points(total_deducted),
        "location": "Overall scene",
        "region": {"x": 28, "y": 40, "w": 44, "h": 34, "estimated": True},
    }]


def _mock_analyze(image_bytes: bytes, camera_id: str, fallback_reason: str = "") -> Dict[str, Any]:
    """Deterministic demo analyzer used when no Gemini API key is configured."""
    digest = hashlib.sha256(image_bytes).digest()
    bucket = digest[0] % 10

    if bucket < 6:
        score = 82 + (digest[1] % 17)  # 82..98
        deducted = 100 - score
        is_clean = True
        status = "clean"
        issues = ["light floor scuffs"] if deducted >= 8 else []
        score_deductions = (
            [{
                "category": "Surface Dirt",
                "reason": "Minor surface dust or light foot-traffic scuffs visible near walkway.",
                "points_deducted": deducted,
                "severity": _severity_for_points(deducted),
                "location": "Main floor area",
                "region": {"x": 32, "y": 46, "w": 32, "h": 28, "estimated": True},
            }]
            if deducted > 0
            else []
        )
        summary = (
            f"Demo AI: Area monitored by {camera_id} appears tidy with no visible litter or spills."
        )
    elif bucket < 9:
        score = 52 + (digest[1] % 20)  # 52..71
        deducted = 100 - score
        first = deducted // 2 + (deducted % 2)
        second = deducted - first
        is_clean = False
        status = "needs_attention"
        issues = ["scattered litter", "minor clutter near walkway"]
        score_deductions = [
            {
                "category": "Litter",
                "reason": "Scattered paper/plastic litter spotted on the visible floor area.",
                "points_deducted": first,
                "severity": _severity_for_points(first),
                "location": "Center floor",
            },
            {
                "category": "Clutter",
                "reason": "Misplaced items creating visual clutter along the walkway.",
                "points_deducted": second,
                "severity": _severity_for_points(second),
                "location": "Walkway edge",
            },
        ]
        summary = (
            f"Demo AI: Minor litter detected in {camera_id} view; housekeeping attention recommended."
        )
    else:
        score = 25 + (digest[1] % 20)  # 25..44
        deducted = 100 - score
        first = int(deducted * 0.55)
        second = deducted - first
        is_clean = False
        status = "critical"
        issues = ["overflowing waste bin", "heavy debris on floor"]
        score_deductions = [
            {
                "category": "Waste Bin",
                "reason": "Overflowing waste bin exceeding capacity and spilling outward.",
                "points_deducted": first,
                "severity": _severity_for_points(first),
                "location": "Bin zone",
            },
            {
                "category": "Clutter",
                "reason": "Heavy debris accumulated across the floor requiring immediate cleanup.",
                "points_deducted": second,
                "severity": _severity_for_points(second),
                "location": "Foreground floor",
            },
        ]
        summary = (
            f"Demo AI: Significant waste accumulation detected on {camera_id}; immediate cleanup needed."
        )

    raw: Dict[str, Any] = {
        "demo_size_bytes": len(image_bytes),
        "score_deductions": score_deductions,
    }
    if fallback_reason:
        raw["fallback_reason"] = fallback_reason

    return {
        "ai_mode": "mock_demo",
        "model_name": "saafai-mock-v1",
        "cleanliness_score": score,
        "is_clean": is_clean,
        "status": status,
        "issues": issues,
        "score_deductions": score_deductions,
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
    score_deductions = normalize_score_deductions(
        parsed.get("score_deductions"),
        score,
        issues,
    )
    parsed["score_deductions"] = score_deductions
    summary = str(parsed.get("summary", "Analysis completed."))

    return {
        "ai_mode": "gemini_vision",
        "model_name": model_name,
        "cleanliness_score": score,
        "is_clean": is_clean,
        "status": status,
        "issues": issues,
        "score_deductions": score_deductions,
        "summary": summary,
        "raw_response": parsed,
    }


def analyze_frame(
    image_bytes: bytes,
    camera_id: str,
    mime_type: str = "image/jpeg",
    require_real_ai: bool = False,
) -> Dict[str, Any]:
    """Analyze an uploaded CCTV image using Gemini Vision or the mock demo analyzer."""
    ai_mode = os.getenv("AI_MODE", "auto").strip().lower()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

    if require_real_ai:
        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not configured. Add it to your environment variables to enable exact AI litter detection."
            )
        return _gemini_analyze(image_bytes, mime_type, api_key, model_name)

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
