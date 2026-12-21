from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent


def _resolve_storage_dir() -> Path:
    """Return a writable directory for the SQLite metadata database."""
    default = BASE_DIR / "storage"
    try:
        default.mkdir(parents=True, exist_ok=True)
        probe = default / ".write_probe"
        probe.touch()
        probe.unlink()
        return default
    except OSError:
        fallback = Path("/tmp") / "saafai_storage"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


STORAGE_DIR = _resolve_storage_dir()
DB_PATH = STORAGE_DIR / "saafai.db"


def _get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    """Initialize SQLite tables and run lightweight column migrations."""
    with _get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cameras (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id TEXT NOT NULL,
                camera_id TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                stream_url TEXT NOT NULL,
                capture_interval_seconds INTEGER NOT NULL DEFAULT 60,
                is_active INTEGER NOT NULL DEFAULT 1,
                capture_enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(company_id, camera_id)
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS frame_analyses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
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
                is_clean INTEGER NOT NULL,
                issues_json TEXT NOT NULL,
                summary TEXT NOT NULL,
                raw_response_json TEXT
            )
            """
        )

        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(frame_analyses)").fetchall()
        }
        if "company_id" not in cols:
            conn.execute("ALTER TABLE frame_analyses ADD COLUMN company_id TEXT NOT NULL DEFAULT 'default'")
        if "cloudinary_public_id" not in cols:
            conn.execute("ALTER TABLE frame_analyses ADD COLUMN cloudinary_public_id TEXT")
        if "image_url" not in cols:
            conn.execute("ALTER TABLE frame_analyses ADD COLUMN image_url TEXT NOT NULL DEFAULT ''")

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_frames_company_camera ON frame_analyses(company_id, camera_id, id DESC)"
        )
        conn.commit()


# --- Camera CRUD ---

def _camera_row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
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
    with _get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO cameras (
                company_id, camera_id, name, stream_url,
                capture_interval_seconds, is_active, capture_enabled,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                company_id.strip(),
                camera_id.strip(),
                name.strip(),
                stream_url.strip(),
                max(5, int(capture_interval_seconds)),
                1 if is_active else 0,
                1 if capture_enabled else 0,
                now,
                now,
            ),
        )
        conn.commit()
        cam_id = int(cursor.lastrowid)
        row = conn.execute("SELECT * FROM cameras WHERE id = ?", (cam_id,)).fetchone()
    return _camera_row_to_dict(row)


def list_cameras(company_id: Optional[str] = None) -> List[Dict[str, Any]]:
    with _get_connection() as conn:
        if company_id:
            rows = conn.execute(
                "SELECT * FROM cameras WHERE company_id = ? ORDER BY company_id, camera_id",
                (company_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM cameras ORDER BY company_id, camera_id"
            ).fetchall()
    return [_camera_row_to_dict(r) for r in rows]


def get_camera(cam_db_id: int) -> Optional[Dict[str, Any]]:
    with _get_connection() as conn:
        row = conn.execute("SELECT * FROM cameras WHERE id = ?", (cam_db_id,)).fetchone()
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
            val = 1 if val else 0
        elif isinstance(val, str):
            val = val.strip()
        fields.append(f"{key} = ?")
        values.append(val)

    if not fields:
        return get_camera(cam_db_id)

    fields.append("updated_at = ?")
    values.append(datetime.now(timezone.utc).isoformat())
    values.append(cam_db_id)

    with _get_connection() as conn:
        conn.execute(f"UPDATE cameras SET {', '.join(fields)} WHERE id = ?", values)
        conn.commit()
    return get_camera(cam_db_id)


def delete_camera(cam_db_id: int) -> bool:
    with _get_connection() as conn:
        cursor = conn.execute("DELETE FROM cameras WHERE id = ?", (cam_db_id,))
        conn.commit()
        return cursor.rowcount > 0


# --- Frame Analyses ---

def insert_frame(record: Dict[str, Any]) -> int:
    """Insert an analyzed frame record and return its row ID."""
    with _get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO frame_analyses (
                company_id, camera_id, captured_at, received_at, filename,
                image_path, image_url, cloudinary_public_id,
                ai_mode, model_name, status, cleanliness_score, is_clean,
                issues_json, summary, raw_response_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                record["cleanliness_score"],
                1 if record["is_clean"] else 0,
                json.dumps(record.get("issues", [])),
                record["summary"],
                json.dumps(record.get("raw_response")) if record.get("raw_response") is not None else None,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid)


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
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
        clauses.append("company_id = ?")
        params.append(company_id)
    if camera_id:
        clauses.append("camera_id = ?")
        params.append(camera_id)
    if status:
        clauses.append("status = ?")
        params.append(status)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)

    with _get_connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM frame_analyses {where_sql} ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_frame(frame_id: int) -> Optional[Dict[str, Any]]:
    """Return a single analyzed frame by ID, or None if not found."""
    with _get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM frame_analyses WHERE id = ?",
            (frame_id,),
        ).fetchone()
    return _row_to_dict(row) if row else None


def get_stats(company_id: Optional[str] = None) -> Dict[str, Any]:
    """Return aggregate statistics across analyzed frames, optionally scoped by company_id."""
    where_sql = "WHERE company_id = ?" if company_id else ""
    params = (company_id,) if company_id else ()

    with _get_connection() as conn:
        totals = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_frames,
                SUM(CASE WHEN is_clean = 1 THEN 1 ELSE 0 END) AS clean_frames,
                SUM(CASE WHEN is_clean = 0 THEN 1 ELSE 0 END) AS attention_frames,
                ROUND(AVG(cleanliness_score), 1) AS avg_score
            FROM frame_analyses
            {where_sql}
            """,
            params,
        ).fetchone()

        by_camera = conn.execute(
            f"""
            SELECT
                company_id,
                camera_id,
                COUNT(*) AS total,
                SUM(CASE WHEN is_clean = 1 THEN 1 ELSE 0 END) AS clean,
                SUM(CASE WHEN is_clean = 0 THEN 1 ELSE 0 END) AS needs_attention,
                ROUND(AVG(cleanliness_score), 1) AS avg_score
            FROM frame_analyses
            {where_sql}
            GROUP BY company_id, camera_id
            ORDER BY company_id, camera_id
            """,
            params,
        ).fetchall()

        companies = [
            row["company_id"]
            for row in conn.execute(
                """
                SELECT DISTINCT company_id FROM (
                    SELECT company_id FROM cameras
                    UNION
                    SELECT company_id FROM frame_analyses
                ) ORDER BY company_id
                """
            ).fetchall()
        ]

    return {
        "total_frames": totals["total_frames"] or 0,
        "clean_frames": totals["clean_frames"] or 0,
        "attention_frames": totals["attention_frames"] or 0,
        "avg_score": totals["avg_score"] if totals["avg_score"] is not None else 0.0,
        "cameras": [dict(r) for r in by_camera],
        "companies": companies,
    }
