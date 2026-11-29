"""Durable workflow store + append-only audit log.

SQLite (stdlib, WAL mode) so the service survives restarts with zero infrastructure; the `Store`
interface is small on purpose so a PostgreSQL / Azure Cosmos DB implementation is a drop-in for
multi-replica deployments (SQLite is single-node: one API replica per database file).

What is persisted and why:
* the full `WorkflowRecord` (result trace, review, final action) - the system of record for decisions;
* the submitted document text - so work interrupted by a crash/redeploy is re-queued on startup
  (at-least-once processing) instead of silently lost;
* an append-only audit trail (who submitted, what the pipeline decided, who reviewed/overrode, when) -
  the evidence an internal-controls auditor asks for. There is no update/delete path for audit rows.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS workflows (
    id            TEXT PRIMARY KEY,
    status        TEXT NOT NULL,
    submitted_by  TEXT NOT NULL,
    submitted_utc TEXT NOT NULL,
    updated_utc   TEXT NOT NULL,
    document      TEXT NOT NULL,
    record        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_workflows_status ON workflows(status, submitted_utc);
CREATE TABLE IF NOT EXISTS audit (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc      TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    actor       TEXT NOT NULL,
    event       TEXT NOT NULL,
    detail      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_workflow ON audit(workflow_id, seq);
"""


def now_utc() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ------------------------------------------------------------------ workflows
    def create(self, record: dict[str, Any], document: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO workflows (id, status, submitted_by, submitted_utc, updated_utc, document, record) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (record["id"], record["status"], record["submitted_by"], record["submitted_utc"], now_utc(),
                 document, json.dumps(record)))

    def update(self, record: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute("UPDATE workflows SET status = ?, updated_utc = ?, record = ? WHERE id = ?",
                             (record["status"], now_utc(), json.dumps(record), record["id"]))

    def get(self, wid: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT record FROM workflows WHERE id = ?", (wid,)).fetchone()
        return json.loads(row["record"]) if row else None

    def document(self, wid: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT document FROM workflows WHERE id = ?", (wid,)).fetchone()
        return row["document"] if row else None

    def list(self, status: str | None = None, submitted_by: str | None = None,
             limit: int = 200) -> list[dict[str, Any]]:
        sql, args = "SELECT record FROM workflows WHERE 1 = 1", []
        if status:
            sql += " AND status = ?"
            args.append(status)
        if submitted_by:
            sql += " AND submitted_by = ?"
            args.append(submitted_by)
        sql += " ORDER BY submitted_utc DESC, rowid DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [json.loads(r["record"]) for r in rows]

    def interrupted(self) -> list[str]:
        """Workflows that were queued/running when the process stopped."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id FROM workflows WHERE status IN ('queued', 'running') ORDER BY submitted_utc").fetchall()
        return [r["id"] for r in rows]

    # ------------------------------------------------------------------ audit (append-only)
    def audit(self, workflow_id: str, actor: str, event: str, detail: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._db.execute("INSERT INTO audit (ts_utc, workflow_id, actor, event, detail) VALUES (?, ?, ?, ?, ?)",
                             (now_utc(), workflow_id, actor, event, json.dumps(detail or {})))

    def events(self, workflow_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT seq, ts_utc, actor, event, detail FROM audit WHERE workflow_id = ? "
                                    "ORDER BY seq", (workflow_id,)).fetchall()
        return [{"seq": r["seq"], "ts_utc": r["ts_utc"], "actor": r["actor"], "event": r["event"],
                 "detail": json.loads(r["detail"])} for r in rows]
