import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent


def _resolve_storage_dir() -> Path:
    """Return a writable storage directory.

    Serverless platforms (e.g. Vercel) mount the project filesystem as
    read-only, so creating ``storage/`` next to the code fails. Fall back to
    ``/tmp`` which is writable for the lifetime of the function invocation.
    """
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
UPLOAD_DIR = STORAGE_DIR / "uploads"
DB_PATH = STORAGE_DIR / "saafai.db"


def _get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create storage directories and initialize the SQLite schema."""
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with _get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS frame_analyses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                camera_id TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                received_at TEXT NOT NULL,
                filename TEXT NOT NULL,
                image_path TEXT NOT NULL,
                image_url TEXT,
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
        if "image_url" not in cols:
            conn.execute("ALTER TABLE frame_analyses ADD COLUMN image_url TEXT")
        conn.commit()


def insert_frame(record: Dict[str, Any]) -> int:
    """Insert an analyzed frame record and return its row ID."""
    with _get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO frame_analyses (
                camera_id, captured_at, received_at, filename, image_path, image_url,
                ai_mode, model_name, status, cleanliness_score, is_clean,
                issues_json, summary, raw_response_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["camera_id"],
                record["captured_at"],
                record["received_at"],
                record["filename"],
                record["image_path"],
                record.get("image_url"),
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
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(frame_analyses)").fetchall()
        }
        if "image_url" not in cols:
            conn.execute("ALTER TABLE frame_analyses ADD COLUMN image_url TEXT")
        conn.commit()
        return int(cursor.lastrowid)


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    data["is_clean"] = bool(data["is_clean"])
    data["issues"] = json.loads(data.pop("issues_json") or "[]")
    raw = data.pop("raw_response_json", None)
    data["raw_response"] = json.loads(raw) if raw else None
    if not data.get("image_url"):
        data["image_url"] = f"/uploads/{data['filename']}"
    return data


def list_frames(camera_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    """Return recent analyzed frames, optionally filtered by camera_id."""
    with _get_connection() as conn:
        if camera_id:
            rows = conn.execute(
                """
                SELECT * FROM frame_analyses
                WHERE camera_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (camera_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM frame_analyses
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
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


def get_stats() -> Dict[str, Any]:
    """Return aggregate statistics across all analyzed frames."""
    with _get_connection() as conn:
        totals = conn.execute(
            """
            SELECT
                COUNT(*) AS total_frames,
                SUM(CASE WHEN is_clean = 1 THEN 1 ELSE 0 END) AS clean_frames,
                SUM(CASE WHEN is_clean = 0 THEN 1 ELSE 0 END) AS attention_frames,
                ROUND(AVG(cleanliness_score), 1) AS avg_score
            FROM frame_analyses
            """
        ).fetchone()

        by_camera = conn.execute(
            """
            SELECT
                camera_id,
                COUNT(*) AS total,
                SUM(CASE WHEN is_clean = 1 THEN 1 ELSE 0 END) AS clean,
                SUM(CASE WHEN is_clean = 0 THEN 1 ELSE 0 END) AS needs_attention,
                ROUND(AVG(cleanliness_score), 1) AS avg_score
            FROM frame_analyses
            GROUP BY camera_id
            ORDER BY camera_id
            """
        ).fetchall()

    return {
        "total_frames": totals["total_frames"] or 0,
        "clean_frames": totals["clean_frames"] or 0,
        "attention_frames": totals["attention_frames"] or 0,
        "avg_score": totals["avg_score"] if totals["avg_score"] is not None else 0.0,
        "cameras": [dict(r) for r in by_camera],
    }
