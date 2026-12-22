from datetime import datetime, timezone
import json
import os
from typing import Any, Dict, List, Optional

import psycopg
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from ai_analyzer import normalize_score_deductions


class DuplicateCameraError(Exception):
    """Raised when a camera with the same (company_id, camera_id) already exists."""


def _get_database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Configure your PostgreSQL connection string in environment variables."
        )
    return url


def _get_connection() -> psycopg.Connection[Dict[str, Any]]:
    # prepare_threshold=None avoids prepared-statement issues on Neon PgBouncer poolers
    return psycopg.connect(
        _get_database_url(),
        row_factory=dict_row,
        prepare_threshold=None,
    )


def init_db() -> None:
    """Initialize PostgreSQL tables and indexes."""
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS cameras (
                    id SERIAL PRIMARY KEY,
                    company_id TEXT NOT NULL,
                    camera_id TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    stream_url TEXT NOT NULL,
                    capture_interval_seconds INTEGER NOT NULL DEFAULT 60,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    capture_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (company_id, camera_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS frame_analyses (
                    id SERIAL PRIMARY KEY,
                    company_id TEXT NOT NULL DEFAULT 'default',
                    camera_id TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    image_path TEXT NOT NULL,
                    image_url TEXT NOT NULL,
                    cloudinary_public_id TEXT,
                    ai_mode TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    cleanliness_score INTEGER NOT NULL,
                    is_clean BOOLEAN NOT NULL,
                    issues_json TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    raw_response_json TEXT
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_frames_company_camera
                ON frame_analyses (company_id, camera_id, id DESC)
                """
            )
        conn.commit()


# --- Camera CRUD ---

def _camera_row_to_dict(row: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(row)
    data["is_active"] = bool(data["is_active"])
    data["capture_enabled"] = bool(data["capture_enabled"])
    return data


def create_camera(
    company_id: str,
    camera_id: str,
    stream_url: str,
    name: str = "",
    capture_interval_seconds: int = 60,
    is_active: bool = True,
    capture_enabled: bool = True,
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    try:
        with _get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO cameras (
                        company_id, camera_id, name, stream_url,
                        capture_interval_seconds, is_active, capture_enabled,
                        created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (
                        company_id.strip(),
                        camera_id.strip(),
                        name.strip(),
                        stream_url.strip(),
                        max(5, int(capture_interval_seconds)),
                        bool(is_active),
                        bool(capture_enabled),
                        now,
                        now,
                    ),
                )
                row = cur.fetchone()
            conn.commit()
    except UniqueViolation as exc:
        raise DuplicateCameraError(str(exc)) from exc
    return _camera_row_to_dict(row)


def list_cameras(company_id: Optional[str] = None) -> List[Dict[str, Any]]:
    with _get_connection() as conn:
        with conn.cursor() as cur:
            if company_id:
                cur.execute(
                    "SELECT * FROM cameras WHERE company_id = %s ORDER BY company_id, camera_id",
                    (company_id,),
                )
            else:
                cur.execute("SELECT * FROM cameras ORDER BY company_id, camera_id")
            rows = cur.fetchall()
    return [_camera_row_to_dict(r) for r in rows]


def get_camera(cam_db_id: int) -> Optional[Dict[str, Any]]:
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM cameras WHERE id = %s", (cam_db_id,))
            row = cur.fetchone()
    return _camera_row_to_dict(row) if row else None


def update_camera(cam_db_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {
        "company_id",
        "camera_id",
        "name",
        "stream_url",
        "capture_interval_seconds",
        "is_active",
        "capture_enabled",
    }
    fields: List[str] = []
    values: List[Any] = []
    for key, val in updates.items():
        if key not in allowed or val is None:
            continue
        if key == "capture_interval_seconds":
            val = max(5, int(val))
        elif key in ("is_active", "capture_enabled"):
            val = bool(val)
        elif isinstance(val, str):
            val = val.strip()
        fields.append(f"{key} = %s")
        values.append(val)

    if not fields:
        return get_camera(cam_db_id)

    fields.append("updated_at = %s")
    values.append(datetime.now(timezone.utc).isoformat())
    values.append(cam_db_id)

    try:
        with _get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE cameras SET {', '.join(fields)} WHERE id = %s RETURNING *",
                    values,
                )
                row = cur.fetchone()
            conn.commit()
    except UniqueViolation as exc:
        raise DuplicateCameraError(str(exc)) from exc
    return _camera_row_to_dict(row) if row else None


def delete_camera(cam_db_id: int) -> bool:
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM cameras WHERE id = %s", (cam_db_id,))
            deleted = cur.rowcount > 0
        conn.commit()
    return deleted


# --- Frame Analyses ---

def insert_frame(record: Dict[str, Any]) -> int:
    """Insert an analyzed frame record and return its row ID."""
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO frame_analyses (
                    company_id, camera_id, captured_at, received_at, filename,
                    image_path, image_url, cloudinary_public_id,
                    ai_mode, model_name, status, cleanliness_score, is_clean,
                    issues_json, summary, raw_response_json
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    record.get("company_id", "default"),
                    record["camera_id"],
                    record["captured_at"],
                    record["received_at"],
                    record["filename"],
                    record["image_path"],
                    record["image_url"],
                    record.get("cloudinary_public_id"),
                    record["ai_mode"],
                    record["model_name"],
                    record["status"],
                    int(record["cleanliness_score"]),
                    bool(record["is_clean"]),
                    json.dumps(record.get("issues", [])),
                    record["summary"],
                    json.dumps(record.get("raw_response")) if record.get("raw_response") is not None else None,
                ),
            )
            row = cur.fetchone()
        conn.commit()
    return int(row["id"])


def _row_to_dict(row: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(row)
    data["is_clean"] = bool(data["is_clean"])
    issues = json.loads(data.pop("issues_json") or "[]")
    data["issues"] = issues
    raw = data.pop("raw_response_json", None)
    raw_obj = json.loads(raw) if raw else None
    data["raw_response"] = raw_obj
    score = int(data.get("cleanliness_score", 0))
    raw_deductions = raw_obj.get("score_deductions") if isinstance(raw_obj, dict) else None
    data["score_deductions"] = normalize_score_deductions(raw_deductions, score, issues)
    data["base_score"] = 100
    data["total_deducted"] = max(0, 100 - max(0, min(100, score)))
    return data


def list_frames(
    company_id: Optional[str] = None,
    camera_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    """Return recent analyzed frames filtered by company_id, camera_id, and/or status."""
    clauses: List[str] = []
    params: List[Any] = []
    if company_id:
        clauses.append("company_id = %s")
        params.append(company_id)
    if camera_id:
        clauses.append("camera_id = %s")
        params.append(camera_id)
    if status:
        clauses.append("status = %s")
        params.append(status)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)

    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT * FROM frame_analyses {where_sql} ORDER BY id DESC LIMIT %s",
                params,
            )
            rows = cur.fetchall()
    return [_row_to_dict(r) for r in rows]


def get_frame(frame_id: int) -> Optional[Dict[str, Any]]:
    """Return a single analyzed frame by ID, or None if not found."""
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM frame_analyses WHERE id = %s", (frame_id,))
            row = cur.fetchone()
    return _row_to_dict(row) if row else None


def get_frames_by_ids(frame_ids: List[int]) -> List[Dict[str, Any]]:
    """Return analyzed frames matching the given IDs."""
    if not frame_ids:
        return []
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM frame_analyses WHERE id = ANY(%s) ORDER BY id DESC",
                (frame_ids,),
            )
            rows = cur.fetchall()
    return [_row_to_dict(r) for r in rows]


def update_frame(frame_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Update editable fields on a frame analysis record."""
    existing = get_frame(frame_id)
    if not existing:
        return None

    fields: List[str] = []
    values: List[Any] = []

    new_score = existing["cleanliness_score"]
    if "cleanliness_score" in updates and updates["cleanliness_score"] is not None:
        new_score = max(0, min(100, int(updates["cleanliness_score"])))
        fields.append("cleanliness_score = %s")
        values.append(new_score)

    if "is_clean" in updates and updates["is_clean"] is not None:
        fields.append("is_clean = %s")
        values.append(bool(updates["is_clean"]))
    elif "cleanliness_score" in updates and updates["cleanliness_score"] is not None:
        fields.append("is_clean = %s")
        values.append(new_score >= 75)

    if "status" in updates and updates["status"] is not None:
        fields.append("status = %s")
        values.append(str(updates["status"]).strip())
    elif "cleanliness_score" in updates and updates["cleanliness_score"] is not None:
        derived_status = "clean" if new_score >= 75 else ("needs_attention" if new_score >= 45 else "critical")
        fields.append("status = %s")
        values.append(derived_status)

    for str_key in ("company_id", "camera_id", "summary", "ai_mode", "model_name"):
        if str_key in updates and updates[str_key] is not None:
            fields.append(f"{str_key} = %s")
            values.append(str(updates[str_key]).strip())

    new_issues = existing["issues"]
    if "issues" in updates and updates["issues"] is not None:
        new_issues = [str(item).strip() for item in updates["issues"] if str(item).strip()]
        fields.append("issues_json = %s")
        values.append(json.dumps(new_issues))

    if "raw_response" in updates and isinstance(updates["raw_response"], dict):
        raw_obj = dict(updates["raw_response"])
        raw_obj["score_10"] = round(new_score / 10.0, 2) if "score_10" not in raw_obj else raw_obj["score_10"]
        raw_obj["score_100"] = new_score
        if "score_deductions" in updates and updates["score_deductions"] is not None:
            raw_obj["score_deductions"] = normalize_score_deductions(
                updates["score_deductions"],
                new_score,
                new_issues,
            )
        fields.append("raw_response_json = %s")
        values.append(json.dumps(raw_obj))
    elif (
        "score_deductions" in updates
        or "issues" in updates
        or "cleanliness_score" in updates
    ):
        raw_obj = existing["raw_response"] if isinstance(existing["raw_response"], dict) else {}
        raw_obj["score_10"] = round(new_score / 10.0, 2)
        raw_obj["score_100"] = new_score
        raw_obj["overall_score"] = round(new_score / 10.0, 2)
        incoming_deductions = updates.get("score_deductions")
        if incoming_deductions is not None:
            raw_obj["score_deductions"] = normalize_score_deductions(
                incoming_deductions,
                new_score,
                new_issues,
            )
        else:
            raw_obj["score_deductions"] = normalize_score_deductions(
                None,
                new_score,
                new_issues,
            )
        fields.append("raw_response_json = %s")
        values.append(json.dumps(raw_obj))

    if not fields:
        return existing

    values.append(frame_id)
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE frame_analyses SET {', '.join(fields)} WHERE id = %s RETURNING *",
                values,
            )
            row = cur.fetchone()
        conn.commit()
    return _row_to_dict(row) if row else None


def delete_frame(frame_id: int) -> Optional[Dict[str, Any]]:
    """Delete a single frame record and return its id and cloudinary_public_id."""
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM frame_analyses WHERE id = %s RETURNING id, cloudinary_public_id",
                (frame_id,),
            )
            row = cur.fetchone()
        conn.commit()
    return dict(row) if row else None


def delete_frames_bulk(frame_ids: List[int]) -> List[Dict[str, Any]]:
    """Delete multiple frame records and return deleted ids and cloudinary_public_ids."""
    if not frame_ids:
        return []
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM frame_analyses WHERE id = ANY(%s) RETURNING id, cloudinary_public_id",
                (frame_ids,),
            )
            rows = cur.fetchall()
        conn.commit()
    return [dict(r) for r in rows]


def get_stats(company_id: Optional[str] = None) -> Dict[str, Any]:
    """Return aggregate statistics across analyzed frames, optionally scoped by company_id."""
    where_sql = "WHERE company_id = %s" if company_id else ""
    params = (company_id,) if company_id else ()

    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    COUNT(*) AS total_frames,
                    COALESCE(SUM(CASE WHEN is_clean THEN 1 ELSE 0 END), 0) AS clean_frames,
                    COALESCE(SUM(CASE WHEN NOT is_clean THEN 1 ELSE 0 END), 0) AS attention_frames,
                    ROUND(AVG(cleanliness_score)::numeric, 1) AS avg_score
                FROM frame_analyses
                {where_sql}
                """,
                params,
            )
            totals = cur.fetchone()

            cur.execute(
                f"""
                SELECT
                    company_id,
                    camera_id,
                    COUNT(*) AS total,
                    SUM(CASE WHEN is_clean THEN 1 ELSE 0 END) AS clean,
                    SUM(CASE WHEN NOT is_clean THEN 1 ELSE 0 END) AS needs_attention,
                    ROUND(AVG(cleanliness_score)::numeric, 1) AS avg_score
                FROM frame_analyses
                {where_sql}
                GROUP BY company_id, camera_id
                ORDER BY company_id, camera_id
                """,
                params,
            )
            by_camera = cur.fetchall()

            cur.execute(
                """
                SELECT DISTINCT company_id FROM (
                    SELECT company_id FROM cameras
                    UNION
                    SELECT company_id FROM frame_analyses
                ) AS all_companies
                ORDER BY company_id
                """
            )
            companies = [row["company_id"] for row in cur.fetchall()]

    return {
        "total_frames": int(totals["total_frames"] or 0),
        "clean_frames": int(totals["clean_frames"] or 0),
        "attention_frames": int(totals["attention_frames"] or 0),
        "avg_score": float(totals["avg_score"]) if totals["avg_score"] is not None else 0.0,
        "cameras": [
            {
                **r,
                "total": int(r["total"]),
                "clean": int(r["clean"]),
                "needs_attention": int(r["needs_attention"]),
                "avg_score": float(r["avg_score"]) if r["avg_score"] is not None else 0.0,
            }
            for r in by_camera
        ],
        "companies": companies,
    }
