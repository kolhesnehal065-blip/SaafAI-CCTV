from datetime import datetime, timezone
import json
import os
from typing import Any, Dict, List, Optional

import psycopg
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row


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
    data["issues"] = json.loads(data.pop("issues_json") or "[]")
    raw = data.pop("raw_response_json", None)
    data["raw_response"] = json.loads(raw) if raw else None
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
