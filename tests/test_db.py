import sqlite3

import pytest

from formlens import db, worker
from formlens.web import review

from .conftest import GOOD_CARD
from .test_worker import upload


def test_audit_is_append_only_and_chain_verifies(conn, settings, people):
    upload(conn, settings)
    ok, rows, _ = db.verify_chain(conn)
    assert ok and rows >= 5
    for sql in (
        "UPDATE audit_log SET actor = 'x'",
        "DELETE FROM audit_log",
        "INSERT OR REPLACE INTO audit_log SELECT * FROM audit_log WHERE id = 1",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)


def test_chain_detects_a_rewrite(conn, settings, people):
    upload(conn, settings)
    conn.execute("DROP TRIGGER audit_no_update")
    conn.execute("UPDATE audit_log SET detail = '{}' WHERE id = 2")
    ok, _, bad = db.verify_chain(conn)
    assert not ok and bad == 2


def test_audit_outside_tx_is_refused(conn):
    with pytest.raises(RuntimeError):
        db.audit(conn, None, "x", "y")


def test_fields_lock_after_approval_and_core_record_is_immutable(conn, settings, people):
    doc_id = upload(conn, settings)
    _, fence = worker.claim(conn)
    worker.complete(conn, doc_id, fence, GOOD_CARD, "{}", 1, "m", 1)
    with db.tx(conn):
        db.cas(conn, doc_id, "needs_review", "approved")
        conn.execute(
            "INSERT INTO core_submissions (document_id, payload, approved_by, created_at) VALUES (?, '{}', 3, ?)",
            (doc_id, db.now()),
        )
    for sql in (
        "UPDATE fields SET value = 'x'",
        "DELETE FROM fields",
        "INSERT OR REPLACE INTO fields (document_id, key, extracted, value) VALUES"
        f" ('{doc_id}', 'full_name', 'a', 'b')",
        "UPDATE core_submissions SET payload = '[]'",
        "DELETE FROM core_submissions",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)


def test_mask_and_fingerprint():
    assert db.mask("01712345678") == "*******5678"
    assert db.mask("Gold") == "****"
    assert db.mask(None) is None
    assert db.fingerprint("k", "d", "1712345678") != db.fingerprint("k", "d", "2712345678")
    assert db.fingerprint("k", "d", "1712345678") != db.fingerprint("other", "d", "1712345678")


def test_chain_detects_a_replaced_core_record(conn, settings, people):
    doc_id = upload(conn, settings)
    _, fence = worker.claim(conn)
    worker.complete(conn, doc_id, fence, GOOD_CARD, "{}", 1, "m", 1)
    reviewer = conn.execute("SELECT * FROM users WHERE name = 'karim'").fetchone()
    review(conn, reviewer, doc_id, 0, {}, True, "secret")
    assert db.verify_chain(conn)[0]
    conn.execute("PRAGMA recursive_triggers = OFF")
    row = conn.execute("SELECT * FROM core_submissions").fetchone()
    forged = row["payload"].replace('"requested_limit": "300000"', '"requested_limit": "9999999"')
    assert forged != row["payload"]
    conn.execute(
        "INSERT OR REPLACE INTO core_submissions VALUES (?, ?, ?, ?, ?)",
        (row["id"], row["document_id"], forged, row["approved_by"], row["created_at"]),
    )
    assert not db.verify_chain(conn)[0]
