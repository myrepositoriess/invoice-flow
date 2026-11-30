"""Invoice Flow's own state store (SQLite for the prototype; Postgres in production).

Tables:
  emails       - every inbound message id ever seen (event-level dedupe)
  attachments  - content hash of every document ever seen (file-level dedupe)
  cases        - one per invoice document: state, route, resume pointer, canonical invoice JSON
  step_runs    - every execution of every workflow step, with output (what makes resume possible)
  events       - append-only audit log; no update/delete methods exist on purpose
  jobs         - durable work queue (process / reconcile), with attempts and backoff
  outbox       - one row per downstream submission, keyed by the business idempotency key

Atomicity: every state change that spans more than one write (a step finishing, a case resuming, an
email being ingested) runs inside `Store.transaction()`, so case state, step journal, audit events and
queued jobs can never disagree after a crash. External calls (OCR, LLM, P2P) never run inside one.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from .models import utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS emails(
  message_id TEXT PRIMARY KEY, received_at TEXT, sender TEXT, subject TEXT, body TEXT, ingested_at TEXT);
CREATE TABLE IF NOT EXISTS attachments(
  sha256 TEXT PRIMARY KEY, filename TEXT, blob_path TEXT, first_message_id TEXT, case_id TEXT);
CREATE TABLE IF NOT EXISTS cases(
  id TEXT PRIMARY KEY, message_id TEXT, attachment_sha TEXT, filename TEXT, state TEXT, route TEXT,
  next_step TEXT, generation INTEGER DEFAULT 1, invoice_json TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS step_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, step TEXT, generation INTEGER, status TEXT,
  started_at TEXT, finished_at TEXT, output_json TEXT, error TEXT, component TEXT);
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, actor TEXT, actor_type TEXT,
  type TEXT, payload_json TEXT);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, kind TEXT, run_after TEXT, attempts INTEGER DEFAULT 0,
  status TEXT, last_error TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS outbox(
  idempotency_key TEXT PRIMARY KEY, case_id TEXT, status TEXT, attempts INTEGER DEFAULT 0,
  payload_json TEXT, p2p_ref TEXT, last_error TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS idx_events_case ON events(case_id, seq);
CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(status, run_after);
"""


def _dumps(obj: Any) -> str:
    return json.dumps(obj, default=str, sort_keys=True)


class _LockedConnection:
    """The one shared SQLite connection, with every statement serialised on the store's lock.

    The API serves requests from a thread pool on this connection. Without the lock, another thread's
    statement could run inside (and be rolled back with) a transaction it knows nothing about.
    """

    def __init__(self, raw: sqlite3.Connection, lock: threading.RLock):
        self._raw, self._lock = raw, lock

    def execute(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._raw.execute(sql, args)

    def executescript(self, script: str) -> sqlite3.Cursor:
        with self._lock:
            return self._raw.executescript(script)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        raw = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA journal_mode=WAL")
        raw.executescript(SCHEMA)
        self.conn = _LockedConnection(raw, self._lock)
        self._tx_depth = 0

    # ---------- transactions ----------
    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run a group of writes as one atomic unit: all of them land, or none do.

        Reentrant: a nested call becomes a SAVEPOINT inside the outer transaction, so a helper that is
        atomic on its own (e.g. Workflow.resume) stays atomic when called from a larger unit (a review).
        The lock is held for the whole transaction, so other threads wait rather than interleave.
        """
        with self._lock:
            if self._tx_depth == 0:
                begin, commit, rollback = "BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"
            else:
                sp = f"sp{self._tx_depth}"
                begin, commit, rollback = f"SAVEPOINT {sp}", f"RELEASE {sp}", f"ROLLBACK TO {sp}; RELEASE {sp}"
            self.conn.execute(begin)
            self._tx_depth += 1
            try:
                yield
            except BaseException:
                self._tx_depth -= 1
                for stmt in rollback.split("; "):
                    self.conn.execute(stmt)
                raise
            else:
                self._tx_depth -= 1
                self.conn.execute(commit)

    # ---------- generic ----------
    def _one(self, sql: str, *args) -> Optional[sqlite3.Row]:
        return self.conn.execute(sql, args).fetchone()

    def _all(self, sql: str, *args) -> list[sqlite3.Row]:
        return self.conn.execute(sql, args).fetchall()

    # ---------- intake ----------
    def record_email(self, message_id: str, received_at: str, sender: str, subject: str, body: str) -> bool:
        """Returns False if this message id was already seen (duplicate delivery)."""
        try:
            self.conn.execute(
                "INSERT INTO emails VALUES(?,?,?,?,?,?)",
                (message_id, received_at, sender, subject, body, utcnow()))
            return True
        except sqlite3.IntegrityError:
            return False

    def get_attachment(self, sha: str) -> Optional[dict]:
        row = self._one("SELECT * FROM attachments WHERE sha256=?", sha)
        return dict(row) if row else None

    def record_attachment(self, sha: str, filename: str, blob_path: str, message_id: str, case_id: str) -> bool:
        try:
            self.conn.execute("INSERT INTO attachments VALUES(?,?,?,?,?)",
                              (sha, filename, blob_path, message_id, case_id))
            return True
        except sqlite3.IntegrityError:
            return False

    # ---------- cases ----------
    def next_case_id(self) -> str:
        row = self._one("SELECT COUNT(*) AS n FROM cases")
        return f"C{row['n'] + 1:04d}"

    def create_case(self, case_id: str, message_id: str, sha: str, filename: str, invoice: dict) -> None:
        now = utcnow()
        self.conn.execute(
            "INSERT INTO cases(id,message_id,attachment_sha,filename,state,route,next_step,generation,"
            "invoice_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (case_id, message_id, sha, filename, "RECEIVED", None, "read_document", 1, _dumps(invoice), now, now))

    def get_case(self, case_id: str) -> Optional[dict]:
        row = self._one("SELECT * FROM cases WHERE id=?", case_id)
        if not row:
            return None
        d = dict(row)
        d["invoice"] = json.loads(d.pop("invoice_json"))
        return d

    def list_cases(self) -> list[dict]:
        return [dict(r) for r in self._all(
            "SELECT id, filename, state, route, next_step, generation, updated_at FROM cases ORDER BY id")]

    def update_case(self, case_id: str, **fields) -> None:
        if "invoice" in fields:
            fields["invoice_json"] = _dumps(fields.pop("invoice"))
        fields["updated_at"] = utcnow()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE cases SET {cols} WHERE id=?", (*fields.values(), case_id))

    # ---------- step runs ----------
    def start_step(self, case_id: str, step: str, generation: int, component: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO step_runs(case_id,step,generation,status,started_at,component) VALUES(?,?,?,?,?,?)",
            (case_id, step, generation, "running", utcnow(), component))
        return cur.lastrowid

    def finish_step(self, run_id: int, status: str, output: Any = None, error: str | None = None) -> None:
        self.conn.execute(
            "UPDATE step_runs SET status=?, finished_at=?, output_json=?, error=? WHERE id=?",
            (status, utcnow(), _dumps(output) if output is not None else None, error, run_id))

    def step_runs(self, case_id: str) -> list[dict]:
        rows = self._all("SELECT * FROM step_runs WHERE case_id=? ORDER BY id", case_id)
        out = []
        for r in rows:
            d = dict(r)
            d["output"] = json.loads(d.pop("output_json")) if d.get("output_json") else None
            out.append(d)
        return out

    def last_step_output(self, case_id: str, step: str) -> Optional[dict]:
        row = self._one("SELECT output_json FROM step_runs WHERE case_id=? AND step=? AND status='ok' "
                        "ORDER BY id DESC LIMIT 1", case_id, step)
        return json.loads(row["output_json"]) if row and row["output_json"] else None

    # ---------- events (append-only) ----------
    def event(self, case_id: Optional[str], type_: str, payload: dict | None = None,
              actor: str = "system", actor_type: str = "system") -> None:
        self.conn.execute(
            "INSERT INTO events(case_id,ts,actor,actor_type,type,payload_json) VALUES(?,?,?,?,?,?)",
            (case_id, utcnow(), actor, actor_type, type_, _dumps(payload or {})))

    def events(self, case_id: Optional[str] = None) -> list[dict]:
        rows = (self._all("SELECT * FROM events WHERE case_id=? ORDER BY seq", case_id) if case_id
                else self._all("SELECT * FROM events ORDER BY seq"))
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d.pop("payload_json"))
            out.append(d)
        return out

    # ---------- jobs ----------
    def enqueue(self, case_id: str, kind: str, delay_seconds: float = 0) -> None:
        run_after = (datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)).isoformat(timespec="seconds")
        self.conn.execute(
            "INSERT INTO jobs(case_id,kind,run_after,status,created_at) VALUES(?,?,?,?,?)",
            (case_id, kind, run_after, "queued", utcnow()))

    def due_jobs(self, ignore_schedule: bool = False) -> list[dict]:
        if ignore_schedule:
            rows = self._all("SELECT * FROM jobs WHERE status='queued' ORDER BY id")
        else:
            rows = self._all("SELECT * FROM jobs WHERE status='queued' AND run_after<=? ORDER BY id", utcnow())
        return [dict(r) for r in rows]

    def claim_job(self, job_id: int) -> bool:
        cur = self.conn.execute("UPDATE jobs SET status='running' WHERE id=? AND status='queued'", (job_id,))
        return cur.rowcount == 1

    def finish_job(self, job_id: int, status: str, error: str | None = None) -> None:
        self.conn.execute("UPDATE jobs SET status=?, last_error=? WHERE id=?", (status, error, job_id))

    def retry_job(self, job_id: int, delay_seconds: float, error: str) -> None:
        run_after = (datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)).isoformat(timespec="seconds")
        self.conn.execute(
            "UPDATE jobs SET status='queued', attempts=attempts+1, run_after=?, last_error=? WHERE id=?",
            (run_after, error, job_id))

    def job(self, job_id: int) -> dict:
        return dict(self._one("SELECT * FROM jobs WHERE id=?", job_id))

    # ---------- outbox ----------
    def get_outbox(self, key: str) -> Optional[dict]:
        row = self._one("SELECT * FROM outbox WHERE idempotency_key=?", key)
        return dict(row) if row else None

    def upsert_outbox(self, key: str, case_id: str, status: str, payload: dict | None = None,
                      p2p_ref: str | None = None, error: str | None = None, bump_attempt: bool = False) -> None:
        with self._lock:
            existing = self.get_outbox(key)
            if existing is None:
                self.conn.execute(
                    "INSERT INTO outbox VALUES(?,?,?,?,?,?,?,?)",
                    (key, case_id, status, 1 if bump_attempt else 0, _dumps(payload) if payload else None,
                     p2p_ref, error, utcnow()))
            else:
                self.conn.execute(
                    "UPDATE outbox SET status=?, attempts=attempts+?, payload_json=COALESCE(?,payload_json), "
                    "p2p_ref=COALESCE(?,p2p_ref), last_error=?, updated_at=? WHERE idempotency_key=?",
                    (status, 1 if bump_attempt else 0, _dumps(payload) if payload else None, p2p_ref, error,
                     utcnow(), key))
