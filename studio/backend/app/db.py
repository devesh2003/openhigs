"""SQLite persistence (small, local; synchronous sqlite3 calls are sub-millisecond in WAL mode)."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

JOB_COLUMNS = [
    "id", "kind", "parent_id", "status", "progress", "stage", "params", "brief", "seed",
    "width", "height", "frames", "duration_s", "video_url", "thumb_url", "resolution", "error",
    "created_at", "started_at", "finished_at", "extra",
]
JSON_JOB_COLUMNS = {"params", "extra"}

UPLOAD_COLUMNS = [
    "id", "kind", "filename", "ext", "mime", "size", "width", "height", "duration_s",
    "has_thumb", "created_at", "is_asset", "name", "source_id", "clip_start", "clip_end",
    "analysis", "analysis_status", "analysis_version", "analysis_at", "deleted_at",
]
# Columns added after the first release; existing databases get them via ALTER TABLE.
UPLOAD_MIGRATIONS = {
    "is_asset": "INTEGER NOT NULL DEFAULT 0",
    "name": "TEXT",
    "source_id": "TEXT",
    "clip_start": "REAL",
    "clip_end": "REAL",
    "analysis": "TEXT",
    "analysis_status": "TEXT",
    "analysis_version": "TEXT",
    "analysis_at": "REAL",
    "deleted_at": "REAL",  # set while an asset sits in the trash
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    parent_id TEXT,
    status TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0,
    stage TEXT,
    params TEXT,
    brief TEXT,
    seed INTEGER,
    width INTEGER,
    height INTEGER,
    frames INTEGER,
    duration_s REAL,
    video_url TEXT,
    thumb_url TEXT,
    resolution TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    extra TEXT
);
CREATE INDEX IF NOT EXISTS jobs_parent ON jobs(parent_id);
CREATE TABLE IF NOT EXISTS uploads (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    filename TEXT,
    ext TEXT,
    mime TEXT,
    size INTEGER,
    width INTEGER,
    height INTEGER,
    duration_s REAL,
    has_thumb INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
"""

# Cinematic studio documents: one JSON blob per row, keyed by id, grouped by parent id.
DOC_TABLES = ("cine_projects", "cine_subjects", "cine_scenes", "cine_clips", "agent_runs")
DOC_SCHEMA = "".join(f"""
CREATE TABLE IF NOT EXISTS {t} (
    id TEXT PRIMARY KEY,
    parent_id TEXT,
    data TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS {t}_parent ON {t}(parent_id, created_at);
""" for t in DOC_TABLES)


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)
        self._conn.executescript(DOC_SCHEMA)
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(uploads)")}
        for col, decl in UPLOAD_MIGRATIONS.items():
            if col not in have:
                self._conn.execute(f"ALTER TABLE uploads ADD COLUMN {col} {decl}")
        self._conn.execute("CREATE INDEX IF NOT EXISTS uploads_assets ON uploads(is_asset, created_at)")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # jobs
    def save_job(self, data: dict[str, Any]) -> None:
        row = []
        for col in JOB_COLUMNS:
            val = data.get(col)
            if col in JSON_JOB_COLUMNS:
                val = json.dumps(val if val is not None else {})
            row.append(val)
        placeholders = ",".join("?" for _ in JOB_COLUMNS)
        with self._lock:
            self._conn.execute(
                f"INSERT OR REPLACE INTO jobs ({','.join(JOB_COLUMNS)}) VALUES ({placeholders})", row
            )

    def load_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs ORDER BY created_at").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for col in JSON_JOB_COLUMNS:
                try:
                    d[col] = json.loads(d[col]) if d[col] else {}
                except json.JSONDecodeError:
                    d[col] = {}
            out.append(d)
        return out

    def delete_job(self, job_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    # uploads
    def save_upload(self, data: dict[str, Any]) -> None:
        placeholders = ",".join("?" for _ in UPLOAD_COLUMNS)
        with self._lock:
            self._conn.execute(
                f"INSERT OR REPLACE INTO uploads ({','.join(UPLOAD_COLUMNS)}) VALUES ({placeholders})",
                [int(bool(data.get(c))) if c == "is_asset" else data.get(c) for c in UPLOAD_COLUMNS],
            )

    def get_upload(self, upload_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone()
        return dict(row) if row else None

    def list_assets(self, kind: str | None = None, trash: bool = False) -> list[dict[str, Any]]:
        query = "SELECT * FROM uploads WHERE is_asset = 1 AND deleted_at IS " + ("NOT NULL" if trash else "NULL")
        args: tuple[Any, ...] = ()
        if kind:
            query += " AND kind = ?"
            args = (kind,)
        with self._lock:
            rows = self._conn.execute(query + " ORDER BY created_at DESC", args).fetchall()
        return [dict(r) for r in rows]

    def update_upload(self, upload_id: str, **fields: Any) -> None:
        cols = [c for c in fields if c in UPLOAD_COLUMNS and c != "id"]
        if not cols:
            return
        with self._lock:
            self._conn.execute(
                f"UPDATE uploads SET {', '.join(f'{c} = ?' for c in cols)} WHERE id = ?",
                [fields[c] for c in cols] + [upload_id],
            )

    def trashed_before(self, cutoff: float) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM uploads WHERE deleted_at IS NOT NULL AND deleted_at < ?",
                                      (cutoff,)).fetchall()
        return [dict(r) for r in rows]

    def delete_upload(self, upload_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))

    # documents (cinematic studio)
    def doc_put(self, table: str, doc_id: str, parent_id: str | None, data: dict[str, Any], now: float) -> None:
        assert table in DOC_TABLES
        with self._lock:
            self._conn.execute(
                f"INSERT INTO {table} (id, parent_id, data, created_at, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET parent_id = excluded.parent_id, data = excluded.data, "
                "updated_at = excluded.updated_at",
                (doc_id, parent_id, json.dumps(data, ensure_ascii=False), now, now),
            )

    def doc_get(self, table: str, doc_id: str) -> dict[str, Any] | None:
        assert table in DOC_TABLES
        with self._lock:
            row = self._conn.execute(f"SELECT data FROM {table} WHERE id = ?", (doc_id,)).fetchone()
        return json.loads(row["data"]) if row else None

    def doc_list(self, table: str, parent_id: str | None = None) -> list[dict[str, Any]]:
        assert table in DOC_TABLES
        query, args = f"SELECT data FROM {table}", ()
        if parent_id is not None:
            query, args = query + " WHERE parent_id = ?", (parent_id,)
        with self._lock:
            rows = self._conn.execute(query + " ORDER BY created_at", args).fetchall()
        return [json.loads(r["data"]) for r in rows]

    def doc_delete(self, table: str, doc_id: str) -> None:
        assert table in DOC_TABLES
        with self._lock:
            self._conn.execute(f"DELETE FROM {table} WHERE id = ?", (doc_id,))
