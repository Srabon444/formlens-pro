import hashlib
import hmac
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

SCHEMA_VERSION = 1
GENESIS = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL CHECK (role IN ('operator','reviewer')),
  password_hash TEXT NOT NULL,
  api_key_hash TEXT UNIQUE,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY,
  form_type TEXT NOT NULL CHECK (form_type IN ('credit_card','account_opening')),
  sha256 TEXT NOT NULL,
  mime TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  pages INTEGER,
  status TEXT NOT NULL CHECK (status IN ('queued','processing','needs_review','approved','rejected','failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  claims INTEGER NOT NULL DEFAULT 0,
  run_after TEXT NOT NULL,
  claimed_at TEXT,
  error TEXT,
  fields_version INTEGER NOT NULL DEFAULT 0,
  uploaded_by INTEGER NOT NULL REFERENCES users (id),
  reviewed_by INTEGER REFERENCES users (id),
  reject_reason TEXT,
  model TEXT,
  extract_ms INTEGER,
  raw_output TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS documents_dedup ON documents (sha256, form_type) WHERE status != 'rejected';
CREATE INDEX IF NOT EXISTS documents_queue ON documents (status, run_after);

CREATE TABLE IF NOT EXISTS document_uploads (
  document_id TEXT NOT NULL REFERENCES documents (id),
  user_id INTEGER NOT NULL REFERENCES users (id),
  created_at TEXT NOT NULL,
  PRIMARY KEY (document_id, user_id)
);

CREATE TABLE IF NOT EXISTS fields (
  document_id TEXT NOT NULL REFERENCES documents (id),
  key TEXT NOT NULL,
  extracted TEXT,
  value TEXT,
  PRIMARY KEY (document_id, key)
);
CREATE TRIGGER IF NOT EXISTS fields_locked_insert BEFORE INSERT ON fields
WHEN (SELECT status FROM documents WHERE id = NEW.document_id) IS NOT 'needs_review'
BEGIN SELECT RAISE(ABORT, 'fields are locked'); END;
CREATE TRIGGER IF NOT EXISTS fields_locked_update BEFORE UPDATE ON fields
WHEN (SELECT status FROM documents WHERE id = OLD.document_id) IS NOT 'needs_review'
BEGIN SELECT RAISE(ABORT, 'fields are locked'); END;
CREATE TRIGGER IF NOT EXISTS fields_locked_delete BEFORE DELETE ON fields
WHEN (SELECT status FROM documents WHERE id = OLD.document_id) IS NOT 'needs_review'
BEGIN SELECT RAISE(ABORT, 'fields are locked'); END;

CREATE TABLE IF NOT EXISTS core_submissions (
  id INTEGER PRIMARY KEY,
  document_id TEXT NOT NULL UNIQUE REFERENCES documents (id),
  payload TEXT NOT NULL,
  approved_by INTEGER NOT NULL REFERENCES users (id),
  created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS core_submissions_no_update BEFORE UPDATE ON core_submissions
BEGIN SELECT RAISE(ABORT, 'core submissions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS core_submissions_no_delete BEFORE DELETE ON core_submissions
BEGIN SELECT RAISE(ABORT, 'core submissions are immutable'); END;

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  document_id TEXT,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  detail TEXT NOT NULL,
  created_at TEXT NOT NULL,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS audit_document ON audit_log (document_id, id);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def later(seconds: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA recursive_triggers = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise SystemExit(f"database schema {version} is newer than this code ({SCHEMA_VERSION})")
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def cas(
    conn: sqlite3.Connection, doc_id: str, from_status: str, to_status: str, fence: int | None = None, **cols: object
) -> bool:
    assignments = "".join(f", {name} = ?" for name in cols)
    sql = f"UPDATE documents SET status = ?, updated_at = ?{assignments} WHERE id = ? AND status = ?"
    args = [to_status, now(), *cols.values(), doc_id, from_status]
    if fence is not None:
        sql += " AND claims = ?"
        args.append(fence)
    return conn.execute(sql, args).rowcount == 1


def mask(value: str | None) -> str | None:
    if value is None:
        return None
    return "*" * max(0, len(value) - 4) + value[-4:] if len(value) > 4 else "*" * len(value)


def fingerprint(secret: str, doc_id: str, value: str | None) -> str | None:
    if value is None:
        return None
    return hmac.new(secret.encode(), f"{doc_id}:{value}".encode(), hashlib.sha256).hexdigest()[:16]


def payload_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def row_hash(prev: str, document_id: str | None, actor: str, action: str, detail: str, created_at: str) -> str:
    body = json.dumps([prev, document_id, actor, action, detail, created_at], separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def audit(conn: sqlite3.Connection, document_id: str | None, actor: str, action: str, **detail: object) -> None:
    if not conn.in_transaction:
        raise RuntimeError("audit() must run inside tx()")
    prev = conn.execute("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    prev_hash = prev["hash"] if prev else GENESIS
    body = json.dumps(detail, sort_keys=True, separators=(",", ":"))
    stamp = now()
    conn.execute(
        "INSERT INTO audit_log (document_id, actor, action, detail, created_at, prev_hash, hash)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            document_id,
            actor,
            action,
            body,
            stamp,
            prev_hash,
            row_hash(prev_hash, document_id, actor, action, body, stamp),
        ),
    )


def verify_chain(conn: sqlite3.Connection) -> tuple[bool, int, int | None]:
    handoffs = {
        r["document_id"]: payload_hash(json.loads(r["payload"]))
        for r in conn.execute("SELECT document_id, payload FROM core_submissions")
    }
    prev, count = GENESIS, 0
    for row in conn.execute("SELECT * FROM audit_log ORDER BY id"):
        expected = row_hash(prev, row["document_id"], row["actor"], row["action"], row["detail"], row["created_at"])
        if row["prev_hash"] != prev or row["hash"] != expected:
            return False, count, row["id"]
        handoff = row["action"] == "core_handoff"
        if handoff and handoffs.pop(row["document_id"], None) != json.loads(row["detail"]).get("payload_sha256"):
            return False, count, row["id"]
        prev, count = row["hash"], count + 1
    return not handoffs, count, None
