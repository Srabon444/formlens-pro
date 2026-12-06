import json

import pytest
from fastapi.testclient import TestClient

from formlens import worker

from .conftest import GOOD_CARD, as_user, csrf_of, fake_vlm, login, png_bytes


def api_upload(app, key, data=None, form_type="credit_card"):
    client = TestClient(app)
    return client.post(
        "/api/documents",
        headers={"X-API-Key": key or ""},
        files={"file": ("f.png", data if data is not None else png_bytes(), "image/png")},
        data={"form_type": form_type},
    )


def extracted(app, conn, settings, people, values=None, key="rina"):
    r = api_upload(app, people[key])
    assert r.status_code == 202, r.text
    worker.run_once(settings, conn, fake_vlm(values or GOOD_CARD))
    return r.json()["id"]


def review(client, doc_id, action="approve", **fields):
    page = client.get(f"/documents/{doc_id}").text
    version = page.split('name="fields_version" value="')[1].split('"')[0]
    data = {"csrf": csrf_of(client), "fields_version": version, "action": action}
    data |= {f"f_{k}": v for k, v in fields.items()}
    return client.post(f"/documents/{doc_id}/review", data=data, follow_redirects=True)


def test_api_needs_key(app, people):
    assert api_upload(app, "nope").status_code == 401
    assert TestClient(app).get("/api/documents/x").status_code == 401


def test_api_upload_is_async_and_idempotent(app, people):
    first = api_upload(app, people["rina"])
    assert first.status_code == 202 and first.json()["status"] == "queued"
    again = api_upload(app, people["rina"])
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    other_type = api_upload(app, people["rina"], form_type="account_opening")
    assert other_type.status_code == 202 and other_type.json()["id"] != first.json()["id"]


def test_api_rejects_bad_uploads(app, people):
    assert api_upload(app, people["rina"], b"<html>hi</html>").status_code == 415
    assert api_upload(app, people["rina"], b"").status_code == 400
    assert api_upload(app, people["rina"], form_type="loan").status_code == 422
    assert api_upload(app, people["rina"], b"\x89PNG\r\n\x1a\n" + b"0" * (2 * 1024 * 1024)).status_code == 413


def test_queue_cap(app, people):
    for colour in ["red", "green", "blue", "black", "gray"]:
        assert api_upload(app, people["rina"], png_bytes(colour=colour)).status_code == 202
    assert api_upload(app, people["rina"], png_bytes(colour="yellow")).status_code == 429
    assert api_upload(app, people["rina"], png_bytes(colour="red")).status_code == 200


def test_operator_cannot_see_another_operators_document(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people)
    omar = TestClient(app)
    assert omar.get(f"/api/documents/{doc_id}", headers={"X-API-Key": people["omar"]}).status_code == 404
    omar_ui = as_user(app, "omar")
    assert omar_ui.get(f"/documents/{doc_id}").status_code == 404
    assert omar_ui.get(f"/documents/{doc_id}/pages/1").status_code == 404
    assert as_user(app, "rina").get(f"/documents/{doc_id}/pages/1").headers["content-type"] == "image/png"


def test_final_record_only_after_approval(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people)
    status = TestClient(app).get(f"/api/documents/{doc_id}", headers={"X-API-Key": people["rina"]}).json()
    assert status["status"] == "needs_review" and status["record"] is None
    review(as_user(app, "karim"), doc_id)
    status = TestClient(app).get(f"/api/documents/{doc_id}", headers={"X-API-Key": people["rina"]}).json()
    assert status["status"] == "approved"
    assert status["record"]["fields"]["mobile"] == "01712345678"
    assert status["record"]["approved_by"] == "karim"


def test_approve_blocked_until_errors_fixed_and_edit_is_audited(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people, {**GOOD_CARD, "mobile": "01712"})
    karim = as_user(app, "karim")
    page = review(karim, doc_id)
    assert "Fix 1 field(s) before approving" in page.text
    assert conn.execute("SELECT status FROM documents WHERE id = ?", (doc_id,)).fetchone()[0] == "needs_review"
    review(karim, doc_id, mobile="01712345678")
    row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    assert row["status"] == "approved" and row["fields_version"] == 1
    edit = conn.execute("SELECT detail FROM audit_log WHERE action = 'field_edited'").fetchone()
    detail = json.loads(edit["detail"])
    assert (detail["field"], detail["old"], detail["new"]) == ("mobile", "*1712", "*******5678")
    assert "01712345678" not in edit["detail"]
    payload = json.loads(conn.execute("SELECT payload FROM core_submissions").fetchone()[0])
    assert payload["fields"]["mobile"] == "01712345678"


def test_edit_after_approval_refused(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people)
    karim = as_user(app, "karim")
    page = karim.get(f"/documents/{doc_id}").text
    version = page.split('name="fields_version" value="')[1].split('"')[0]
    review(karim, doc_id)
    r = karim.post(
        f"/documents/{doc_id}/review",
        data={"csrf": csrf_of(karim), "fields_version": version, "action": "save", "f_full_name": "Mallory"},
        follow_redirects=True,
    )
    assert "no longer waiting for review" in r.text
    assert conn.execute("SELECT value FROM fields WHERE key = 'full_name'").fetchone()[0] == "Karim Hossain"


def test_stale_page_cannot_approve(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people)
    karim, sadia = as_user(app, "karim"), as_user(app, "sadia")
    old = sadia.get(f"/documents/{doc_id}").text.split('name="fields_version" value="')[1].split('"')[0]
    review(karim, doc_id, action="save", full_name="Karim Hossein")
    r = sadia.post(
        f"/documents/{doc_id}/review",
        data={"csrf": csrf_of(sadia), "fields_version": old, "action": "approve"},
        follow_redirects=True,
    )
    assert "Someone changed this document" in r.text


def test_four_eyes_reviewer_who_uploaded_cannot_approve(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people)
    conn.execute("UPDATE users SET role = 'reviewer' WHERE name = 'rina'")
    rina = as_user(app, "rina")
    page = rina.get(f"/documents/{doc_id}").text
    assert "another reviewer must review it" in page
    r = rina.post(
        f"/documents/{doc_id}/review",
        data={"csrf": csrf_of(rina), "fields_version": "0", "action": "approve"},
        follow_redirects=True,
    )
    assert "another reviewer must review it" in r.text
    assert conn.execute("SELECT status FROM documents").fetchone()[0] == "needs_review"


def test_operator_cannot_review(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people)
    omar = as_user(app, "omar")
    r = omar.post(
        f"/documents/{doc_id}/review", data={"csrf": csrf_of(omar), "fields_version": "0", "action": "approve"}
    )
    assert r.status_code in (403, 404)


def test_reject_needs_reason_and_allows_reupload(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people)
    karim = as_user(app, "karim")
    data = {"csrf": csrf_of(karim), "fields_version": "0", "reason": "  "}
    assert "Give a reason" in karim.post(f"/documents/{doc_id}/reject", data=data, follow_redirects=True).text
    data["reason"] = "Blurry scan"
    karim.post(f"/documents/{doc_id}/reject", data=data)
    assert conn.execute("SELECT status, reject_reason FROM documents").fetchone()[:] == ("rejected", "Blurry scan")
    again = api_upload(app, people["rina"])
    assert again.status_code == 202 and again.json()["id"] != doc_id


def test_csrf_required(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people)
    karim = as_user(app, "karim")
    r = karim.post(f"/documents/{doc_id}/review", data={"csrf": "bad", "fields_version": "0", "action": "approve"})
    assert r.status_code == 403


def test_values_are_escaped(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people, {**GOOD_CARD, "full_name": "<script>alert(1)</script>"})
    page = as_user(app, "karim").get(f"/documents/{doc_id}").text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page


def test_failed_document_retry_resets_attempts(app, conn, settings, people):
    r = api_upload(app, people["rina"])
    worker.run_once(settings, conn, fake_vlm(status=400))
    rina = as_user(app, "rina")
    rina.post(f"/documents/{r.json()['id']}/retry", data={"csrf": csrf_of(rina)})
    row = conn.execute("SELECT status, attempts FROM documents").fetchone()
    assert row[:] == ("queued", 0)


def test_login_throttle_and_audit(app, conn, people):
    client = TestClient(app)
    for _ in range(5):
        token = csrf_of(client, "/login")
        client.post("/login", data={"username": "karim", "password": "wrong-password", "csrf": token})
    token = csrf_of(client, "/login")
    r = client.post("/login", data={"username": "karim", "password": "reviewer-pass-1", "csrf": token})
    assert r.status_code == 429
    assert conn.execute("SELECT count(*) FROM audit_log WHERE action = 'login_failed'").fetchone()[0] == 1


def test_security_headers_and_stats(app, conn, settings, people):
    extracted(app, conn, settings, people)
    r = as_user(app, "karim").get("/stats")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert "intact" in r.text


@pytest.mark.parametrize("path", ["/documents", "/stats", "/upload"])
def test_pages_need_login(app, path):
    r = TestClient(app).get(path, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_failed_logins_lock_only_that_name_from_that_address(app, people):
    client = TestClient(app)
    for _ in range(5):
        token = csrf_of(client, "/login")
        client.post("/login", data={"username": "karim", "password": "wrong-password", "csrf": token})
    login(client, "sadia", "reviewer-pass-2")


def test_non_ascii_csrf_is_refused_not_a_crash(app):
    client = TestClient(app)
    client.get("/login")
    r = client.post("/login", data={"username": "karim", "password": "x", "csrf": "é"})
    assert r.status_code == 403


def test_waiting_page_refresh_is_not_audited(app, conn, people):
    doc_id = api_upload(app, people["rina"]).json()["id"]
    rina = as_user(app, "rina")
    for _ in range(3):
        rina.get(f"/documents/{doc_id}")
    assert conn.execute("SELECT count(*) FROM audit_log WHERE action = 'view_document'").fetchone()[0] == 0


def test_unchanged_save_writes_nothing(app, conn, settings, people):
    doc_id = extracted(app, conn, settings, people, {**GOOD_CARD, "full_name": "Karim  Hossain"})
    karim = as_user(app, "karim")
    page = review(karim, doc_id, action="save", full_name="Karim Hossain")
    assert "Saved 0 changes" in page.text
