import logging
import sqlite3
import time
from pathlib import Path

import httpx

from . import db, pages, vlm
from .config import Settings, load_settings
from .forms import FORMS
from .validate import check, dhaka_today

MAX_ATTEMPTS = 3
STALE_SECONDS = 600
log = logging.getLogger("formlens.worker")


def document_dir(settings: Settings, doc_id: str) -> Path:
    return settings.files_dir / doc_id


def sweep(conn: sqlite3.Connection) -> None:
    cutoff = db.later(-STALE_SECONDS)
    for row in conn.execute(
        "SELECT id, attempts FROM documents WHERE status = 'processing' AND claimed_at < ?", (cutoff,)
    ).fetchall():
        if row["attempts"] >= MAX_ATTEMPTS:
            error = f"Worker stopped while processing {row['attempts']} times"
            db.cas(conn, row["id"], "processing", "failed", error=error)
            db.audit(conn, row["id"], "worker", "extraction_failed", error=error)
        else:
            db.cas(conn, row["id"], "processing", "queued", run_after=db.now())
            db.audit(conn, row["id"], "worker", "extraction_requeued", reason="stale claim")


def claim(conn: sqlite3.Connection) -> tuple[str, int] | None:
    with db.tx(conn):
        sweep(conn)
        row = conn.execute(
            "SELECT id, attempts, claims FROM documents WHERE status = 'queued' AND run_after <= ?"
            " ORDER BY run_after, created_at LIMIT 1",
            (db.now(),),
        ).fetchone()
        if not row:
            return None
        attempts, fence = row["attempts"] + 1, row["claims"] + 1
        db.cas(conn, row["id"], "queued", "processing", attempts=attempts, claims=fence, claimed_at=db.now())
        db.audit(conn, row["id"], "worker", "extraction_started", attempt=attempts)
    return row["id"], fence


def fail(conn: sqlite3.Connection, doc_id: str, fence: int, error: str) -> None:
    with db.tx(conn):
        if db.cas(conn, doc_id, "processing", "failed", fence, error=error):
            db.audit(conn, doc_id, "worker", "extraction_failed", error=error)


def retry(conn: sqlite3.Connection, doc_id: str, fence: int, error: str, after: float | None) -> None:
    attempts = conn.execute("SELECT attempts FROM documents WHERE id = ?", (doc_id,)).fetchone()["attempts"]
    if attempts >= MAX_ATTEMPTS:
        fail(conn, doc_id, fence, f"{error} (gave up after {attempts} attempts)")
        return
    delay = after if after is not None else 30 * 2 ** (attempts - 1)
    with db.tx(conn):
        if db.cas(conn, doc_id, "processing", "queued", fence, run_after=db.later(delay), error=error):
            db.audit(conn, doc_id, "worker", "extraction_retry", error=error, delay_seconds=delay)


def complete(
    conn: sqlite3.Connection, doc_id: str, fence: int, values: dict, raw: str, ms: int, model: str, page_count: int
) -> bool:
    with db.tx(conn):
        moved = db.cas(
            conn,
            doc_id,
            "processing",
            "needs_review",
            fence,
            pages=page_count,
            model=model,
            extract_ms=ms,
            raw_output=raw,
            error=None,
        )
        if not moved:
            return False
        conn.executemany(
            "INSERT INTO fields (document_id, key, extracted, value) VALUES (?, ?, ?, ?)",
            [(doc_id, key, value, value) for key, value in values.items()],
        )
        form_type = conn.execute("SELECT form_type FROM documents WHERE id = ?", (doc_id,)).fetchone()[0]
        result = check(FORMS[form_type], values, dhaka_today())
        db.audit(
            conn,
            doc_id,
            "worker",
            "extraction_completed",
            ms=ms,
            model=model,
            pages=page_count,
            fields_with_errors=sorted(result.errors),
        )
    return True


def process(
    settings: Settings, conn: sqlite3.Connection, doc_id: str, fence: int, client: httpx.Client | None = None
) -> None:
    doc = conn.execute("SELECT form_type FROM documents WHERE id = ?", (doc_id,)).fetchone()
    folder = document_dir(settings, doc_id)
    try:
        pngs = pages.render((folder / "original").read_bytes(), settings.max_pages)
        for n, png in enumerate(pngs, start=1):
            (folder / f"page-{n}.png").write_bytes(png)
        values, raw, ms = vlm.extract(settings, pngs, FORMS[doc["form_type"]], client)
    except (pages.Unreadable, vlm.Fatal) as exc:
        fail(conn, doc_id, fence, str(exc))
        return
    except vlm.Retryable as exc:
        retry(conn, doc_id, fence, str(exc), exc.retry_after)
        return
    except Exception as exc:
        log.exception("document %s: unexpected error", doc_id)
        retry(conn, doc_id, fence, f"Unexpected error: {type(exc).__name__}", None)
        return
    if not complete(conn, doc_id, fence, values, raw, ms, settings.vlm_model, len(pngs)):
        log.warning("document %s: claim lost before completion", doc_id)


def run_once(settings: Settings, conn: sqlite3.Connection, client: httpx.Client | None = None) -> bool:
    claimed = claim(conn)
    if not claimed:
        return False
    doc_id, fence = claimed
    log.info("document %s: claim %s", doc_id, fence)
    process(settings, conn, doc_id, fence, client)
    return True


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = load_settings()
    if not (settings.vlm_base_url and settings.vlm_model):
        raise SystemExit("VLM_BASE_URL and VLM_MODEL must be set")
    conn = db.connect(settings.db_path)
    db.init(conn)
    log.info("worker started, model %s", settings.vlm_model)
    with httpx.Client(timeout=settings.vlm_timeout) as client:
        while True:
            if not run_once(settings, conn, client):
                time.sleep(settings.poll_seconds)


if __name__ == "__main__":
    main()
