import hashlib
import json
import os
from typing import Any, Dict, List, Optional


DEFAULT_SAAFAI_PUBLIC_URL = (
    "https://saafai-platform-m5w27fp7iq-uc.a.run.app/analyze-public"
)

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


def _class_to_label(raw_class: str) -> str:
    return str(raw_class or "object").replace("_", " ").replace("-", " ").strip().title()


def _extract_pugarch_box_region(
    entry: Dict[str, Any],
    img_w: Optional[int] = None,
    img_h: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Extract a real (non-estimated) percentage region from a YOLO/Pugarch box or polygon."""
    raw_box = (
        entry.get("bbox")
        or entry.get("box")
        or entry.get("xyxy")
        or (entry.get("boxes")[0] if isinstance(entry.get("boxes"), list) and entry.get("boxes") else None)
    )
    if isinstance(raw_box, dict):
        # Support {x1, y1, x2, y2} or {x, y, w, h}
        if all(k in raw_box for k in ("x1", "y1", "x2", "y2")):
            raw_box = [raw_box["x1"], raw_box["y1"], raw_box["x2"], raw_box["y2"]]
        elif all(k in raw_box for k in ("xmin", "ymin", "xmax", "ymax")):
            raw_box = [raw_box["xmin"], raw_box["ymin"], raw_box["xmax"], raw_box["ymax"]]
        elif all(k in raw_box for k in ("x", "y", "w", "h")):
            try:
                x, y, w, h = [float(raw_box[k]) for k in ("x", "y", "w", "h")]
                if max(x + w, y + h) > 1.5 and img_w and img_h:
                    x, w = (x / img_w) * 100.0, (w / img_w) * 100.0
                    y, h = (y / img_h) * 100.0, (h / img_h) * 100.0
                elif max(x + w, y + h) <= 1.5:
                    x, y, w, h = x * 100.0, y * 100.0, w * 100.0, h * 100.0
                return {
                    "x": round(max(0.0, min(98.0, x)), 1),
                    "y": round(max(0.0, min(98.0, y)), 1),
                    "w": round(max(1.0, min(100.0 - x, w)), 1),
                    "h": round(max(1.0, min(100.0 - y, h)), 1),
                    "estimated": False,
                }
            except (TypeError, ValueError):
                return None

    if isinstance(raw_box, (list, tuple)) and len(raw_box) == 4:
        try:
            x1, y1, x2, y2 = [float(v) for v in raw_box]
            max_val = max(x1, y1, x2, y2)
            if max_val <= 1.5:
                x1, y1, x2, y2 = x1 * 100.0, y1 * 100.0, x2 * 100.0, y2 * 100.0
            elif max_val > 100.0 and img_w and img_h:
                x1, x2 = (x1 / img_w) * 100.0, (x2 / img_w) * 100.0
                y1, y2 = (y1 / img_h) * 100.0, (y2 / img_h) * 100.0
            elif max_val > 100.0:
                x1, y1, x2, y2 = [v / 10.0 for v in (x1, y1, x2, y2)]
            if x2 > x1 and y2 > y1:
                x = round(max(0.0, min(98.0, x1)), 1)
                y = round(max(0.0, min(98.0, y1)), 1)
                w = round(max(1.0, min(100.0 - x, x2 - x1)), 1)
                h = round(max(1.0, min(100.0 - y, y2 - y1)), 1)
                return {"x": x, "y": y, "w": w, "h": h, "estimated": False}
        except (TypeError, ValueError):
            return None

    raw_poly = entry.get("polygon") or entry.get("points")
    if isinstance(raw_poly, list) and len(raw_poly) >= 3:
        try:
            pts = []
            for p in raw_poly:
                if isinstance(p, (list, tuple)) and len(p) >= 2:
                    pts.append((float(p[0]), float(p[1])))
                elif isinstance(p, dict) and "x" in p and "y" in p:
                    pts.append((float(p["x"]), float(p["y"])))
            if len(pts) >= 3:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                max_xy = max(max(xs), max(ys))
                if max_xy <= 1.5:
                    xs = [x * 100.0 for x in xs]
                    ys = [y * 100.0 for y in ys]
                elif max_xy > 100.0 and img_w and img_h:
                    xs = [(x / img_w) * 100.0 for x in xs]
                    ys = [(y / img_h) * 100.0 for y in ys]
                x1, x2 = max(0.0, min(xs)), min(100.0, max(xs))
                y1, y2 = max(0.0, min(ys)), min(100.0, max(ys))
                if x2 > x1 and y2 > y1:
                    return {
                        "x": round(x1, 1),
                        "y": round(y1, 1),
                        "w": round(max(1.0, x2 - x1), 1),
                        "h": round(max(1.0, y2 - y1), 1),
                        "estimated": False,
                    }
        except (TypeError, ValueError):
            return None
    return None


def _parse_pugarch_item(
    item: Dict[str, Any],
    camera_id: str,
    img_w: Optional[int] = None,
    img_h: Optional[int] = None,
) -> Dict[str, Any]:
    """Convert a single Pugarch Cloud Run /predict response object into SaafAI format."""
    if not isinstance(item, dict) or not isinstance(item.get("score"), (int, float)):
        raise ValueError(f"Invalid Pugarch scoring item: {item!r}")

    raw_score_val = float(item["score"])
    # Cloud Run returns 0..10 scale; also safely handle 0..100 if ever returned
    if raw_score_val <= 10.0:
        score_10 = max(0.0, min(10.0, raw_score_val))
        score_100 = int(round(score_10 * 10.0))
    else:
        score_100 = int(round(max(0.0, min(100.0, raw_score_val))))
        score_10 = round(score_100 / 10.0, 2)

    score_100 = max(0, min(100, score_100))
    total_deducted = max(0, 100 - score_100)
    is_clean = score_100 >= 75
    status = "clean" if is_clean else ("needs_attention" if score_100 >= 45 else "critical")

    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    breakdown = metadata.get("breakdown") if isinstance(metadata.get("breakdown"), list) else []
    extra_detections = (
        item.get("detections")
        or item.get("boxes")
        or metadata.get("detections")
        or metadata.get("boxes")
        or []
    )
    if not isinstance(extra_detections, list):
        extra_detections = []

    issues: List[str] = []
    score_deductions: List[Dict[str, Any]] = []

    if breakdown:
        # Compute weighted raw penalty per class so deduction points sum to total_deducted
        raw_penalties: List[float] = []
        for entry in breakdown:
            if not isinstance(entry, dict):
                raw_penalties.append(0.0)
                continue
            count = max(1, int(entry.get("count", 1) or 1))
            weight = float(entry.get("weight", 1.0) or 0.0)
            conf = float(entry.get("avg_conf", 1.0) or 0.0)
            raw_penalties.append(max(0.0, count * weight * conf))

        penalty_sum = sum(raw_penalties)
        allocated = 0

        for idx, entry in enumerate(breakdown):
            if not isinstance(entry, dict):
                continue
            raw_cls = str(entry.get("class") or "litter")
            cls_label = _class_to_label(raw_cls)
            count = max(1, int(entry.get("count", 1) or 1))
            conf = float(entry.get("avg_conf", 0.0) or 0.0)
            weight = float(entry.get("weight", 0.0) or 0.0)
            conf_pct = int(round(conf * 100)) if conf <= 1.0 else int(round(conf))

            if total_deducted == 0:
                pts = 0
            elif idx == len(breakdown) - 1:
                pts = max(1, total_deducted - allocated) if (total_deducted - allocated) > 0 else 0
            elif penalty_sum > 0:
                pts = max(1, int(round((raw_penalties[idx] / penalty_sum) * total_deducted)))
            else:
                pts = max(1, total_deducted // max(1, len(breakdown)))
            allocated += pts

            # Try to attach a real box/polygon if include_boxes returned coordinates
            real_region = _extract_pugarch_box_region(entry, img_w, img_h)
            if real_region is None and extra_detections:
                for det in extra_detections:
                    if not isinstance(det, dict):
                        continue
                    det_cls = str(det.get("class") or det.get("label") or "").lower()
                    if det_cls and det_cls == raw_cls.lower():
                        real_region = _extract_pugarch_box_region(det, img_w, img_h)
                        if real_region:
                            break

            issues.append(f"{count}x {cls_label} ({conf_pct}% conf)")
            if pts > 0:
                score_deductions.append({
                    "category": _guess_category(f"{raw_cls} {cls_label}"),
                    "reason": (
                        f"Detected {count}x {cls_label} "
                        f"({conf_pct}% confidence, penalty weight {weight:.2f})"
                    ),
                    "points_deducted": pts,
                    "severity": _severity_for_points(pts),
                    "location": "Detected by Pugarch C-Score",
                    "region": real_region or _default_region_for_location(cls_label, idx),
                })

    if not score_deductions and total_deducted > 0:
        score_deductions = normalize_score_deductions(None, score_100, issues)

    if issues:
        summary = (
            f"Pugarch C-Score: {score_10:.2f}/10 ({score_100}/100) on {camera_id}. "
            f"Detected {', '.join(issues[:4])}{'...' if len(issues) > 4 else ''}."
        )
    else:
        summary = (
            f"Pugarch C-Score: {score_10:.2f}/10 ({score_100}/100) on {camera_id}. "
            f"No litter or waste objects detected."
        )

    raw_response: Dict[str, Any] = {
        **item,
        "score_10": round(score_10, 2),
        "score_100": score_100,
        "score_deductions": score_deductions,
    }

    return {
        "ai_mode": "pugarch_c_score",
        "model_name": "pugarch-c-score-v1",
        "cleanliness_score": score_100,
        "is_clean": is_clean,
        "status": status,
        "issues": issues,
        "score_deductions": score_deductions,
        "summary": summary,
        "raw_response": raw_response,
    }


def _pugarch_analyze(
    image_bytes: bytes,
    camera_id: str,
    mime_type: str = "image/jpeg",
    image_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Score a CCTV frame using the Pugarch Cloud Run /predict endpoint."""
    import requests

    endpoint = os.getenv("PUGARCH_SCORING_URL", DEFAULT_PUGARCH_SCORING_URL).strip()
    if not endpoint:
        raise RuntimeError("PUGARCH_SCORING_URL is empty.")

    ext = "png" if "png" in (mime_type or "").lower() else "jpg"
    filename = f"{camera_id or 'frame'}.{ext}"

    # Best-effort image dimensions so pixel-space YOLO boxes convert cleanly to %
    img_w: Optional[int] = None
    img_h: Optional[int] = None
    try:
        import cv2
        import numpy as np

        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if decoded is not None:
            img_h, img_w = decoded.shape[:2]
    except Exception:
        pass

    last_error: Optional[Exception] = None

    # Method 1: Upload raw image bytes directly as multipart FormData ("images") with include_boxes=true
    try:
        resp = requests.post(
            endpoint,
            files=[("images", (filename, image_bytes, mime_type or "image/jpeg"))],
            data={"include_boxes": "true"},
            headers={"User-Agent": "SaafAI-CCTV/3.0"},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list) or not data:
            raise ValueError(f"Unexpected /predict response format: {data!r}")
        return _parse_pugarch_item(data[0], camera_id, img_w=img_w, img_h=img_h)
    except Exception as exc:
        last_error = exc

    # Method 2: Fallback to JSON URL payload if image_url is available
    if image_url and str(image_url).startswith(("https://", "http://")):
        try:
            resp = requests.post(
                endpoint,
                json={"images": [image_url], "include_boxes": True},
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "SaafAI-CCTV/3.0",
                },
                timeout=20,
            )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, list) or not data:
                raise ValueError(f"Unexpected /predict URL response format: {data!r}")
            return _parse_pugarch_item(data[0], camera_id, img_w=img_w, img_h=img_h)
        except Exception as exc:
            last_error = exc

    raise RuntimeError(f"Pugarch C-Score endpoint failed: {last_error}")


def _get_exif_transposed_size(image_bytes: bytes) -> tuple[Optional[int], Optional[int]]:
    """Return (width, height) after applying EXIF orientation (OpenCV 4.x applies EXIF by default)."""
    if not image_bytes:
        return None, None
    try:
        import cv2
        import numpy as np

        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if decoded is not None:
            h, w = decoded.shape[:2]
            return int(w), int(h)
    except Exception:
        pass
    return None, None


def _parse_saafai_bbox_yx(
    raw_box: Any,
    img_w: Optional[int] = None,
    img_h: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Parse saafai-platform bounding_box strictly in [ymin, xmin, ymax, xmax] pixel format into % region.

    Coordinates are expected to match the EXIF-transposed image (img_w x img_h).
    """
    if raw_box is None:
        return None
    nums: List[float] = []
    if isinstance(raw_box, str):
        import re

        found = re.findall(r"-?\d+(?:\.\d+)?", raw_box)
        if len(found) == 4:
            nums = [float(n) for n in found]
    elif isinstance(raw_box, (list, tuple)) and len(raw_box) == 4:
        try:
            nums = [float(n) for n in raw_box]
        except (TypeError, ValueError):
            return None
    elif isinstance(raw_box, dict):
        if all(k in raw_box for k in ("ymin", "xmin", "ymax", "xmax")):
            nums = [float(raw_box[k]) for k in ("ymin", "xmin", "ymax", "xmax")]
        elif all(k in raw_box for k in ("y1", "x1", "y2", "x2")):
            nums = [float(raw_box[k]) for k in ("y1", "x1", "y2", "x2")]
    if len(nums) != 4:
        return None

    y1, x1, y2, x2 = nums
    max_val = max(y1, x1, y2, x2)
    if max_val <= 1.0:
        # Normalized 0..1 [ymin, xmin, ymax, xmax]
        y1_p, x1_p, y2_p, x2_p = y1 * 100.0, x1 * 100.0, y2 * 100.0, x2 * 100.0
    elif img_w and img_h and img_w > 0 and img_h > 0:
        # Strictly [ymin, xmin, ymax, xmax] in pixels relative to EXIF-transposed (img_w x img_h).
        # Never swap axes heuristically.
        y1_p, y2_p = (y1 / float(img_h)) * 100.0, (y2 / float(img_h)) * 100.0
        x1_p, x2_p = (x1 / float(img_w)) * 100.0, (x2 / float(img_w)) * 100.0
    else:
        # Fallback when dimensions are missing: assume 0..1000 normalized [ymin, xmin, ymax, xmax]
        y1_p, x1_p, y2_p, x2_p = [v / 10.0 for v in (y1, x1, y2, x2)]

    y1_p = max(0.0, min(100.0, y1_p))
    y2_p = max(0.0, min(100.0, y2_p))
    x1_p = max(0.0, min(100.0, x1_p))
    x2_p = max(0.0, min(100.0, x2_p))

    if x2_p <= x1_p or y2_p <= y1_p:
        return None
    x = round(max(0.0, min(98.5, x1_p)), 1)
    y = round(max(0.0, min(98.5, y1_p)), 1)
    w = round(max(1.5, min(100.0 - x, x2_p - x1_p)), 1)
    h = round(max(1.5, min(100.0 - y, y2_p - y1_p)), 1)
    return {"x": x, "y": y, "w": w, "h": h, "estimated": False}


def _normalize_saafai_polygon_yx_pct(
    raw_poly: Any,
    img_w: Optional[int] = None,
    img_h: Optional[int] = None,
) -> Optional[List[List[float]]]:
    """Convert saafai-platform polygon strictly in [[y, x], ...] pixels into [[x%, y%], ...] for SVG.

    Coordinates match the EXIF-transposed image (img_w x img_h).
    """
    if not isinstance(raw_poly, list) or len(raw_poly) < 3:
        return None
    pts: List[List[float]] = []
    for p in raw_poly:
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            try:
                pts.append([float(p[0]), float(p[1])])
            except (TypeError, ValueError):
                return None
    if len(pts) < 3:
        return None
    max_any = max(max(p[0], p[1]) for p in pts)

    out: List[List[float]] = []
    for y, x in pts:
        if max_any <= 1.0:
            py, px = y * 100.0, x * 100.0
        elif img_w and img_h and img_w > 0 and img_h > 0:
            py, px = (y / float(img_h)) * 100.0, (x / float(img_w)) * 100.0
        else:
            py, px = y / 10.0, x / 10.0
        out.append([round(max(0.0, min(100.0, px)), 2), round(max(0.0, min(100.0, py)), 2)])
    return out


def _saafai_public_analyze(
    image_bytes: bytes,
    camera_id: str,
    mime_type: str = "image/jpeg",
) -> Dict[str, Any]:
    """Score a CCTV frame using saafai-platform /analyze-public with include_boxes=true."""
    import requests

    endpoint = os.getenv("SAAFAI_PUBLIC_URL", DEFAULT_SAAFAI_PUBLIC_URL).strip()
    api_key = (
        os.getenv("SAAFAI_API_KEY", "").strip()
        or os.getenv("SAAFAI_PUBLIC_API_KEY", "").strip()
    )
    if not api_key:
        raise RuntimeError(
            "SAAFAI_API_KEY is not set. Configure it in environment variables to use saafai-platform /analyze-public."
        )

    analysis_type = os.getenv("SAAFAI_ANALYSIS_TYPE", "general").strip() or "general"
    ext = "png" if "png" in (mime_type or "").lower() else "jpg"
    filename = f"{camera_id or 'frame'}.{ext}"

    resp = requests.post(
        endpoint,
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "SaafAI-CCTV/3.0",
        },
        files=[("files", (filename, image_bytes, mime_type or "image/jpeg"))],
        data={
            "include_boxes": "true",
            "type": analysis_type,
        },
        timeout=90,
    )
    if resp.status_code == 401:
        raise RuntimeError("saafai-platform returned 401 Unauthorized. Verify SAAFAI_API_KEY.")
    resp.raise_for_status()
    data = resp.json()

    if not isinstance(data, dict) or not isinstance(data.get("overall_score"), (int, float)):
        raise ValueError(f"Unexpected /analyze-public response: {str(data)[:400]}")

    score_10 = max(0.0, min(10.0, float(data["overall_score"])))
    score_100 = int(round(score_10 * 10.0))
    total_deducted_100 = max(0, 100 - score_100)
    threshold = float(data.get("threshold", 7.0) or 7.0)
    is_clean = score_10 >= threshold
    status = "clean" if score_10 >= 7.5 else ("needs_attention" if score_10 >= 4.5 else "critical")

    images_arr = data.get("images") if isinstance(data.get("images"), list) else []
    img_info = images_arr[0] if images_arr and isinstance(images_arr[0], dict) else {}
    img_w = img_info.get("image_width")
    img_h = img_info.get("image_height")
    if not img_w or not img_h:
        fallback_w, fallback_h = _get_exif_transposed_size(image_bytes)
        img_w = img_w or fallback_w
        img_h = img_h or fallback_h
    detections = img_info.get("detections") if isinstance(img_info.get("detections"), list) else []
    segmentations = img_info.get("segmentations") if isinstance(img_info.get("segmentations"), list) else []
    score_calc = data.get("score_calculation") if isinstance(data.get("score_calculation"), dict) else {}
    raw_deductions = score_calc.get("deductions") if isinstance(score_calc.get("deductions"), list) else []

    issues: List[str] = []
    score_deductions: List[Dict[str, Any]] = []

    # Filter detections to actual defects/issues (exclude benign objects like "Clean Floor Tiles", "Desk", "Chair")
    benign_types = {"clean", "good", "benign", "neutral", "fixture", "furniture", "object", "infrastructure"}
    defect_detections: List[Dict[str, Any]] = []
    for det in detections:
        if not isinstance(det, dict):
            continue
        label_low = str(det.get("label") or "").strip().lower()
        dtype_low = str(det.get("type") or "").strip().lower()
        sev_low = str(det.get("severity") or "").strip().lower()
        has_real_severity = sev_low in ("low", "minor", "moderate", "medium", "high", "major", "critical", "severe")
        if has_real_severity:
            defect_detections.append(det)
        elif label_low.startswith("clean ") or dtype_low in benign_types:
            continue
        elif total_deducted_100 > 0:
            defect_detections.append(det)

    # Primary source: real defect detections with bounding_box / polygon
    if defect_detections:
        confs = [max(0.1, float(d.get("confidence", 0.5) or 0.5)) for d in defect_detections]
        conf_sum = sum(confs) or 1.0
        allocated = 0
        for idx, det in enumerate(defect_detections):
            label = str(det.get("label") or det.get("type") or "Issue").strip()
            det_type = str(det.get("type") or label).strip()
            conf = float(det.get("confidence", 0.0) or 0.0)
            conf_pct = int(round(conf * 100)) if conf <= 1.0 else int(round(conf))
            severity = str(det.get("severity") or "").strip().lower()

            region = _parse_saafai_bbox_yx(det.get("bounding_box"), img_w, img_h)
            poly_pct = _normalize_saafai_polygon_yx_pct(det.get("polygon"), img_w, img_h)
            if region is None and poly_pct:
                xs = [p[0] for p in poly_pct]
                ys = [p[1] for p in poly_pct]
                x1, x2 = min(xs), max(xs)
                y1, y2 = min(ys), max(ys)
                region = {
                    "x": round(x1, 1),
                    "y": round(y1, 1),
                    "w": round(max(1.0, x2 - x1), 1),
                    "h": round(max(1.0, y2 - y1), 1),
                    "estimated": False,
                }
            if region is not None and poly_pct:
                region["polygon"] = poly_pct
            if region is None:
                region = _default_region_for_location(label, idx)

            if total_deducted_100 == 0:
                pts = 0
            elif idx == len(defect_detections) - 1:
                pts = max(1, total_deducted_100 - allocated) if (total_deducted_100 - allocated) > 0 else 0
            else:
                pts = max(1, int(round((confs[idx] / conf_sum) * total_deducted_100)))
            allocated += pts

            if severity not in ("minor", "moderate", "major", "critical"):
                severity = _severity_for_points(pts)

            issues.append(f"{label} ({conf_pct}% conf)")
            if pts > 0:
                score_deductions.append({
                    "category": _guess_category(f"{det_type} {label}"),
                    "reason": f"{label} detected ({conf_pct}% confidence)",
                    "points_deducted": pts,
                    "severity": severity,
                    "location": det_type if det_type != label else "",
                    "region": region,
                })

    # Secondary source: structured score_calculation.deductions when no detections returned
    elif raw_deductions:
        for idx, item in enumerate(raw_deductions):
            if not isinstance(item, dict):
                continue
            reason = str(
                item.get("reason")
                or item.get("description")
                or item.get("summary")
                or item.get("label")
                or item.get("category")
                or "Cleanliness deduction"
            ).strip()
            raw_pts = item.get("deducted_points", item.get("points", item.get("impact", 0)))
            try:
                pts_val = abs(float(raw_pts or 0))
            except (TypeError, ValueError):
                pts_val = 0.0
            pts_100 = int(round(pts_val * 10.0)) if pts_val <= 10.0 else int(round(pts_val))
            pts_100 = max(1, pts_100) if total_deducted_100 > 0 else 0
            issues.append(reason)
            score_deductions.append({
                "category": _guess_category(f"{item.get('category', '')} {reason}"),
                "reason": reason,
                "points_deducted": pts_100,
                "severity": _severity_for_points(pts_100),
                "location": str(item.get("category") or ""),
                "region": _default_region_for_location(reason, idx),
            })
    elif total_deducted_100 > 0:
        score_deductions = normalize_score_deductions(None, score_100, issues)

    summary = str(
        data.get("public_summary")
        or img_info.get("scene_analysis")
        or f"saafAI Platform score: {score_10:.2f}/10 ({data.get('verdict_title') or status})."
    ).strip()

    raw_response: Dict[str, Any] = {
        **data,
        "score_10": round(score_10, 2),
        "score_100": score_100,
        "image_width": img_w,
        "image_height": img_h,
        "segmentations": segmentations,
        "detections": detections,
        "score_deductions": score_deductions,
    }

    return {
        "ai_mode": "saafai_platform",
        "model_name": "saafai-platform-v1",
        "cleanliness_score": score_100,
        "is_clean": is_clean,
        "status": status,
        "issues": issues,
        "score_deductions": score_deductions,
        "summary": summary,
        "raw_response": raw_response,
    }


def analyze_frame(
    image_bytes: bytes,
    camera_id: str,
    mime_type: str = "image/jpeg",
    require_real_ai: bool = False,
    image_url: Optional[str] = None,
    model_provider: Optional[str] = None,
) -> Dict[str, Any]:
    """Analyze a CCTV image using explicit model_provider ('pugarch' | 'gemini-2.5-flash') or AI_MODE env."""
    provider = (model_provider or "").strip().lower()
    ai_mode = os.getenv("AI_MODE", "saafai").strip().lower()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"

    # Explicit per-request model toggle routing (never cross-calls providers)
    if provider in ("gemini-2.5-flash", "gemini", "gemini_vision"):
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured on the server.")
        result = _gemini_analyze(image_bytes, mime_type, api_key, "gemini-2.5-flash")
        result["model_provider"] = "gemini-2.5-flash"
        result["model_label"] = "Gemini 2.5 Flash"
        return result

    if provider in ("pugarch", "pugarch_c_score", "pugarch-ai"):
        try:
            result = _pugarch_analyze(
                image_bytes,
                camera_id,
                mime_type=mime_type,
                image_url=image_url,
            )
            result["model_provider"] = "pugarch"
            result["model_label"] = "PugArch AI"
            return result
        except Exception as exc:
            if require_real_ai:
                raise RuntimeError(f"PugArch AI scoring failed: {exc}") from exc
            if os.getenv("ALLOW_MOCK_FALLBACK", "false").strip().lower() == "true":
                mock = _mock_analyze(
                    image_bytes,
                    camera_id,
                    fallback_reason=f"PugArch AI error: {exc}",
                )
                mock["model_provider"] = "pugarch"
                mock["model_label"] = "PugArch AI"
                return mock
            raise

    if ai_mode == "mock" and not require_real_ai:
        return _mock_analyze(image_bytes, camera_id)

    if ai_mode == "gemini":
        if not api_key:
            if require_real_ai:
                raise RuntimeError("GEMINI_API_KEY is not configured.")
            return _mock_analyze(
                image_bytes,
                camera_id,
                fallback_reason="GEMINI_API_KEY not set; using mock demo analyzer.",
            )
        try:
            result = _gemini_analyze(image_bytes, mime_type, api_key, model_name)
            result["model_provider"] = "gemini-2.5-flash"
            result["model_label"] = "Gemini 2.5 Flash"
            return result
        except Exception as exc:
            if not require_real_ai and os.getenv("ALLOW_MOCK_FALLBACK", "false").strip().lower() == "true":
                return _mock_analyze(image_bytes, camera_id, fallback_reason=f"Gemini error: {exc}")
            raise

    if ai_mode in ("pugarch", "pugarch_c_score"):
        try:
            result = _pugarch_analyze(
                image_bytes,
                camera_id,
                mime_type=mime_type,
                image_url=image_url,
            )
            result["model_provider"] = "pugarch"
            result["model_label"] = "PugArch AI"
            return result
        except Exception as exc:
            if require_real_ai:
                raise RuntimeError(f"Pugarch C-Score failed: {exc}") from exc
            if os.getenv("ALLOW_MOCK_FALLBACK", "false").strip().lower() == "true":
                return _mock_analyze(
                    image_bytes,
                    camera_id,
                    fallback_reason=f"Pugarch C-Score error: {exc}",
                )
            raise

    # Default: saafai-platform /analyze-public (with include_boxes=true & real bounding boxes/polygons)
    try:
        return _saafai_public_analyze(
            image_bytes,
            camera_id,
            mime_type=mime_type,
        )
    except Exception as exc:
        if require_real_ai:
            raise RuntimeError(f"saafai-platform failed: {exc}") from exc
        if os.getenv("ALLOW_MOCK_FALLBACK", "false").strip().lower() == "true":
            return _mock_analyze(
                image_bytes,
                camera_id,
                fallback_reason=f"saafai-platform error: {exc}",
            )
        raise
