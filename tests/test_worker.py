import sqlite3

import httpx

from formlens import db, worker
from formlens.web import create_document

from .conftest import GOOD_CARD, fake_vlm, png_bytes


def upload(conn, settings, name="rina", colour="white"):
    user = conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
    doc_id, _ = create_document(conn, settings, user, png_bytes(colour=colour), "credit_card")
    return doc_id


def status(conn, doc_id) -> sqlite3.Row:
    return conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()


def test_happy_path_extracts_and_waits_for_review(conn, settings, people):
    doc_id = upload(conn, settings)
    assert worker.run_once(settings, conn, fake_vlm())
    doc = status(conn, doc_id)
    assert doc["status"] == "needs_review" and doc["pages"] == 1 and doc["model"] == "fake-vl"
    fields = dict(conn.execute("SELECT key, value FROM fields WHERE document_id = ?", (doc_id,)).fetchall())
    assert fields["full_name"] == GOOD_CARD["full_name"]
    assert (settings.files_dir / doc_id / "page-1.png").exists()
    assert not worker.run_once(settings, conn, fake_vlm())


def test_busy_model_retries_with_backoff_then_fails(conn, settings, people):
    doc_id = upload(conn, settings)
    for attempt in (1, 2):
        assert worker.run_once(settings, conn, fake_vlm(status=503))
        doc = status(conn, doc_id)
        assert doc["status"] == "queued" and doc["attempts"] == attempt and doc["run_after"] > db.now()
        assert not worker.run_once(settings, conn, fake_vlm())
        conn.execute("UPDATE documents SET run_after = ? WHERE id = ?", (db.now(), doc_id))
    worker.run_once(settings, conn, fake_vlm(status=503))
    doc = status(conn, doc_id)
    assert doc["status"] == "failed" and "gave up after 3" in doc["error"]


def test_fatal_answer_fails_at_once(conn, settings, people):
    doc_id = upload(conn, settings)
    worker.run_once(settings, conn, fake_vlm(status=400))
    assert status(conn, doc_id)["status"] == "failed"


def test_unreadable_file_fails(conn, settings, people):
    doc_id = upload(conn, settings)
    (settings.files_dir / doc_id / "original").write_bytes(b"\x89PNG\r\n\x1a\njunk")
    worker.run_once(settings, conn, fake_vlm())
    assert "could not be read" in status(conn, doc_id)["error"]


def test_two_workers_cannot_claim_the_same_document(conn, settings, people):
    doc_id = upload(conn, settings)
    other = db.connect(settings.db_path)
    first, second = worker.claim(conn), worker.claim(other)
    assert first == (doc_id, 1) and second is None


def test_stale_claim_is_swept_and_old_worker_cannot_finish(conn, settings, people):
    doc_id = upload(conn, settings)
    _, fence = worker.claim(conn)
    conn.execute("UPDATE documents SET claimed_at = ? WHERE id = ?", (db.later(-3600), doc_id))
    _, new_fence = worker.claim(conn)
    assert new_fence == fence + 1
    assert not worker.complete(conn, doc_id, fence, GOOD_CARD, "{}", 10, "m", 1)
    assert worker.complete(conn, doc_id, new_fence, GOOD_CARD, "{}", 10, "m", 1)
    assert conn.execute("SELECT count(*) FROM fields WHERE document_id = ?", (doc_id,)).fetchone()[0] == 13


def test_poison_document_ends_failed_after_three_stale_claims(conn, settings, people):
    doc_id = upload(conn, settings)
    for _ in range(3):
        assert worker.claim(conn)
        conn.execute("UPDATE documents SET claimed_at = ? WHERE id = ?", (db.later(-3600), doc_id))
    assert worker.claim(conn) is None
    doc = status(conn, doc_id)
    assert doc["status"] == "failed" and "stopped while processing 3 times" in doc["error"]


def test_worker_from_before_a_manual_retry_cannot_finish(conn, settings, people):
    doc_id = upload(conn, settings)
    _, zombie = worker.claim(conn)
    conn.execute("UPDATE documents SET claimed_at = ? WHERE id = ?", (db.later(-3600), doc_id))
    _, second = worker.claim(conn)
    worker.fail(conn, doc_id, second, "boom")
    conn.execute("UPDATE documents SET status = 'queued', attempts = 0 WHERE id = ?", (doc_id,))
    _, third = worker.claim(conn)
    assert third != zombie
    assert not worker.complete(conn, doc_id, zombie, GOOD_CARD, "{}", 10, "m", 1)
    assert worker.complete(conn, doc_id, third, GOOD_CARD, "{}", 10, "m", 1)


def test_huge_retry_after_does_not_crash_the_worker(conn, settings, people):
    doc_id = upload(conn, settings)
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429, headers={"retry-after": "inf"})))
    assert worker.run_once(settings, conn, client)
    assert status(conn, doc_id)["status"] == "queued"
