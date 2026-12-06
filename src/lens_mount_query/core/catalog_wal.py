"""SQLite WAL catalog persistence and atomic artifact writer."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def canonical_json_sha256(payload: Any) -> str:
    """Compute a deterministic SHA-256 digest over canonicalized JSON."""
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def atomic_write_json(target_path: str | Path, payload: Any) -> Path:
    """Atomically write JSON via same-directory temp file, fsync, and os.replace."""
    dest = Path(target_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, dest)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return dest


class CatalogWalStore:
    """SQLite WAL backing store for mount lexicon editions and rewrite traces."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def immediate_tx(self) -> Iterator[sqlite3.Connection]:
        """Run a BEGIN IMMEDIATE transaction with guaranteed commit or rollback."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        """Open a read-only snapshot connection."""
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        ddl_statements = (
            """
            CREATE TABLE IF NOT EXISTS lexicon_editions (
                edition_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                edition_id TEXT NOT NULL UNIQUE,
                config_hash TEXT NOT NULL,
                effective_from TEXT NOT NULL,
                effective_until TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                parent_edition_id TEXT,
                created_at TEXT NOT NULL
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS active_lexicon_head (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                edition_id TEXT NOT NULL,
                edition_seq INTEGER NOT NULL,
                config_hash TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS rewrite_trace_ledger (
                trace_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                trace_id TEXT NOT NULL UNIQUE,
                query_id TEXT NOT NULL,
                raw_query TEXT NOT NULL,
                edition_id TEXT NOT NULL,
                config_hash TEXT NOT NULL,
                decision_status TEXT NOT NULL,
                canonical_expr TEXT NOT NULL,
                trace_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """,
        )
        with self.immediate_tx() as conn:
            for stmt in ddl_statements:
                conn.execute(stmt)
