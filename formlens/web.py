import hashlib
import json
import secrets
import shutil
import sqlite3
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Iterator
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from . import db
from .config import PACKAGE, ROOT, Settings, load_settings
from .forms import FORMS
from .pages import sniff
from .users import authenticate, by_api_key
from .validate import check, dhaka_today
from .worker import document_dir

LOGIN_LIMIT = 5
LOGIN_WINDOW = 600
PAGE_SIZE = 200
STATUS_LABELS = {
    "queued": "Queued",
    "processing": "Extracting",
    "needs_review": "Needs review",
    "approved": "Approved",
    "rejected": "Rejected",
    "failed": "Failed",
}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self'; style-src 'self'; script-src 'self';"
    " frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


class LoginRequired(Exception):
    pass


class TooLarge(HTTPException):
    def __init__(self):
        super().__init__(413, "File too large")


class BodyLimit:
    def __init__(self, app, limit: int):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length")
        if length and length.isdigit() and int(length) > self.limit:
            response = JSONResponse({"detail": "File too large"}, status_code=413)
            return await response(scope, receive, send)
        seen = 0

        async def limited():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > self.limit:
                raise TooLarge()
            return message

        return await self.app(scope, limited, send)


class Rejected(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def ago(stamp: str | None) -> str:
    if not stamp:
        return ""
    seconds = max(0, int((datetime.now(UTC) - datetime.fromisoformat(stamp)).total_seconds()))
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} d ago"


def create_document(
    conn: sqlite3.Connection, settings: Settings, user: sqlite3.Row, data: bytes, form_type: str
) -> tuple[str, bool]:
    if form_type not in FORMS:
        raise Rejected(422, "form_type must be credit_card or account_opening")
    if not data:
        raise Rejected(400, "File is empty")
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise Rejected(413, "File too large")
    mime = sniff(data[:8])
    if not mime:
        raise Rejected(415, "Only PDF, PNG and JPEG files are accepted")
    digest = hashlib.sha256(data).hexdigest()
    with db.tx(conn):
        existing = conn.execute(
            "SELECT id FROM documents WHERE sha256 = ? AND form_type = ? AND status != 'rejected'", (digest, form_type)
        ).fetchone()
        if existing:
            conn.execute(
                "INSERT OR IGNORE INTO document_uploads (document_id, user_id, created_at) VALUES (?, ?, ?)",
                (existing["id"], user["id"], db.now()),
            )
            db.audit(conn, existing["id"], user["name"], "duplicate_upload")
            return existing["id"], False
        queued = conn.execute("SELECT count(*) FROM documents WHERE status = 'queued'").fetchone()[0]
        if queued >= settings.max_queued:
            raise Rejected(429, "Queue is full, try again later")
        doc_id = uuid.uuid4().hex
        folder = document_dir(settings, doc_id)
        folder.mkdir(parents=True)
        try:
            (folder / "original").write_bytes(data)
            stamp = db.now()
            conn.execute(
                "INSERT INTO documents (id, form_type, sha256, mime, size_bytes, status, run_after, uploaded_by,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
                (doc_id, form_type, digest, mime, len(data), stamp, user["id"], stamp, stamp),
            )
            conn.execute(
                "INSERT INTO document_uploads (document_id, user_id, created_at) VALUES (?, ?, ?)",
                (doc_id, user["id"], stamp),
            )
            db.audit(conn, doc_id, user["name"], "uploaded", form_type=form_type, mime=mime, bytes=len(data))
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
    return doc_id, True


def can_see(conn: sqlite3.Connection, user: sqlite3.Row, doc_id: str) -> sqlite3.Row:
    doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not doc:
        raise HTTPException(404, "Document not found")
    if user["role"] == "reviewer":
        return doc
    own = conn.execute(
        "SELECT 1 FROM document_uploads WHERE document_id = ? AND user_id = ?", (doc_id, user["id"])
    ).fetchone()
    if not own:
        raise HTTPException(404, "Document not found")
    return doc


def uploaded_it(conn: sqlite3.Connection, user: sqlite3.Row, doc_id: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM document_uploads WHERE document_id = ? AND user_id = ?", (doc_id, user["id"])
        ).fetchone()
    )


def field_values(conn: sqlite3.Connection, doc_id: str) -> dict[str, sqlite3.Row]:
    return {r["key"]: r for r in conn.execute("SELECT * FROM fields WHERE document_id = ?", (doc_id,))}


def review(
    conn: sqlite3.Connection,
    user: sqlite3.Row,
    doc_id: str,
    version: int,
    edits: dict[str, str],
    approve: bool,
    secret: str,
) -> str:
    if user["role"] != "reviewer":
        raise HTTPException(403, "Only reviewers can change documents")
    with db.tx(conn):
        doc = can_see(conn, user, doc_id)
        if doc["status"] != "needs_review":
            raise Rejected(409, "This document is no longer waiting for review.")
        if doc["fields_version"] != version:
            raise Rejected(409, "Someone changed this document while you were looking. Reload and check again.")
        if uploaded_it(conn, user, doc_id):
            raise Rejected(403, "You uploaded this document, so another reviewer must review it.")
        form = FORMS[doc["form_type"]]
        current = field_values(conn, doc_id)
        changed = 0
        for f in form.fields:
            if f.key not in edits:
                continue
            new = " ".join(edits[f.key].split())[: f.max_len * 2] or None
            old = current[f.key]["value"] if f.key in current else None
            if new == old:
                continue
            conn.execute("UPDATE fields SET value = ? WHERE document_id = ? AND key = ?", (new, doc_id, f.key))
            db.audit(
                conn,
                doc_id,
                user["name"],
                "field_edited",
                field=f.key,
                old=db.mask(old),
                new=db.mask(new),
                old_fp=db.fingerprint(secret, doc_id, old),
                new_fp=db.fingerprint(secret, doc_id, new),
            )
            changed += 1
        if changed:
            conn.execute(
                "UPDATE documents SET fields_version = fields_version + 1, updated_at = ? WHERE id = ?",
                (db.now(), doc_id),
            )
        saved = f"Saved {changed} change{'s' if changed != 1 else ''}."
        if not approve:
            return saved
        values = {k: r["value"] for k, r in field_values(conn, doc_id).items()}
        result = check(form, values, dhaka_today())
        if not result.ok:
            return f"{saved} Fix {len(result.errors)} field(s) before approving."
        db.cas(conn, doc_id, "needs_review", "approved", reviewed_by=user["id"])
        payload = {
            "document_id": doc_id,
            "form_type": form.key,
            "fields": result.values,
            "approved_by": user["name"],
            "approved_at": db.now(),
        }
        conn.execute(
            "INSERT INTO core_submissions (document_id, payload, approved_by, created_at) VALUES (?, ?, ?, ?)",
            (doc_id, json.dumps(payload, ensure_ascii=False), user["id"], db.now()),
        )
        db.audit(conn, doc_id, user["name"], "approved", edited_fields=changed)
        db.audit(
            conn,
            doc_id,
            "system",
            "core_handoff",
            payload_sha256=db.payload_hash(payload),
        )
    return "Approved and handed to core banking."


def reject(conn: sqlite3.Connection, user: sqlite3.Row, doc_id: str, version: int, reason: str) -> None:
    if user["role"] != "reviewer":
        raise HTTPException(403, "Only reviewers can change documents")
    reason = " ".join(reason.split())[:500]
    if not reason:
        raise Rejected(400, "Give a reason for rejecting.")
    with db.tx(conn):
        doc = can_see(conn, user, doc_id)
        if doc["fields_version"] != version:
            raise Rejected(409, "Someone changed this document while you were looking. Reload and check again.")
        if uploaded_it(conn, user, doc_id):
            raise Rejected(403, "You uploaded this document, so another reviewer must review it.")
        if not db.cas(conn, doc_id, "needs_review", "rejected", reviewed_by=user["id"], reject_reason=reason):
            raise Rejected(409, "This document is no longer waiting for review.")
        db.audit(conn, doc_id, user["name"], "rejected", reason=reason)


def retry(conn: sqlite3.Connection, user: sqlite3.Row, doc_id: str) -> None:
    with db.tx(conn):
        can_see(conn, user, doc_id)
        if not db.cas(conn, doc_id, "failed", "queued", attempts=0, run_after=db.now(), error=None):
            raise Rejected(409, "Only failed documents can be retried.")
        db.audit(conn, doc_id, user["name"], "retry")


def api_view(conn: sqlite3.Connection, doc: sqlite3.Row) -> dict:
    out = {
        "id": doc["id"],
        "form_type": doc["form_type"],
        "status": doc["status"],
        "error": doc["error"],
        "created_at": doc["created_at"],
        "updated_at": doc["updated_at"],
        "record": None,
    }
    if doc["status"] == "approved":
        row = conn.execute("SELECT payload FROM core_submissions WHERE document_id = ?", (doc["id"],)).fetchone()
        out["record"] = json.loads(row["payload"]) if row else None
    if doc["status"] == "rejected":
        out["reject_reason"] = doc["reject_reason"]
    return out


def stats(conn: sqlite3.Connection) -> dict:
    counts = dict(conn.execute("SELECT status, count(*) FROM documents GROUP BY status").fetchall())
    mean_ms = conn.execute("SELECT avg(extract_ms) FROM documents WHERE extract_ms IS NOT NULL").fetchone()[0]
    reviewed = conn.execute(
        "SELECT count(*), coalesce(sum(f.value IS NOT f.extracted), 0) FROM fields f"
        " JOIN documents d ON d.id = f.document_id WHERE d.status = 'approved'"
    ).fetchone()
    ok, rows, bad = db.verify_chain(conn)
    eval_file = ROOT / "eval" / "results.json"
    return {
        "counts": {k: counts.get(k, 0) for k in STATUS_LABELS},
        "total": sum(counts.values()),
        "mean_seconds": round(mean_ms / 1000, 1) if mean_ms else None,
        "reviewed_fields": reviewed[0],
        "corrected_fields": reviewed[1],
        "chain": {"ok": ok, "rows": rows, "first_bad": bad},
        "eval": json.loads(eval_file.read_text()) if eval_file.exists() else None,
    }


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    if len(settings.session_secret) < 32:
        raise SystemExit("SESSION_SECRET must be set to a random string of at least 32 characters")
    setup = db.connect(settings.db_path)
    db.init(setup)
    setup.close()

    app = FastAPI(title="FormLens Pro", version="1.0.0", docs_url=None, redoc_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie="formlens",
        max_age=8 * 3600,
        same_site="lax",
        https_only=settings.https_only,
    )
    app.add_middleware(BodyLimit, limit=settings.max_upload_mb * 1024 * 1024 + 64 * 1024)
    app.mount("/static", StaticFiles(directory=PACKAGE / "static"), name="static")
    templates = Jinja2Templates(directory=PACKAGE / "templates")
    templates.env.globals.update(STATUS_LABELS=STATUS_LABELS, FORMS=FORMS, ago=ago)
    failures: dict[str, deque] = defaultdict(deque)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        if not request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(LoginRequired)
    async def to_login(request: Request, exc: LoginRequired):
        return RedirectResponse("/login", status_code=303)

    def get_db() -> Iterator[sqlite3.Connection]:
        conn = db.connect(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def current_user(request: Request, conn: sqlite3.Connection = Depends(get_db)) -> sqlite3.Row:
        user_id = request.session.get("user_id")
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone() if user_id else None
        if not user:
            request.session.clear()
            raise LoginRequired()
        return user

    def api_user(x_api_key: str = Header(""), conn: sqlite3.Connection = Depends(get_db)) -> sqlite3.Row:
        user = by_api_key(conn, x_api_key)
        if not user or user["role"] != "operator":
            raise HTTPException(401, "Missing or invalid X-API-Key")
        return user

    def csrf_token(request: Request) -> str:
        if "csrf" not in request.session:
            request.session["csrf"] = secrets.token_urlsafe(32)
        return request.session["csrf"]

    def check_csrf(request: Request, token: str) -> None:
        expected = request.session.get("csrf", "")
        if not expected or not secrets.compare_digest(expected.encode(), token.encode()):
            raise HTTPException(403, "Form expired. Reload the page and try again.")

    def render(
        request: Request,
        name: str,
        user: sqlite3.Row | None = None,
        conn: sqlite3.Connection | None = None,
        status_code: int = 200,
        **context,
    ) -> HTMLResponse:
        review_count = 0
        if conn is not None and user is not None and user["role"] == "reviewer":
            review_count = conn.execute("SELECT count(*) FROM documents WHERE status = 'needs_review'").fetchone()[0]
        return templates.TemplateResponse(
            request,
            name,
            {
                "user": user,
                "csrf": csrf_token(request),
                "review_count": review_count,
                "flash": request.session.pop("flash", None),
                **context,
            },
            status_code=status_code,
        )

    def flash(request: Request, message: str) -> None:
        request.session["flash"] = message

    def throttled(**limits: int) -> bool:
        cutoff = time.monotonic() - LOGIN_WINDOW
        if len(failures) > 10_000:
            failures.clear()
        for key, limit in limits.items():
            recent = failures[key]
            while recent and recent[0] < cutoff:
                recent.popleft()
            if len(recent) >= limit:
                return True
        return False

    @app.get("/healthz")
    def healthz(conn: sqlite3.Connection = Depends(get_db)):
        conn.execute("SELECT 1").fetchone()
        return {"ok": True}

    @app.get("/login")
    def login_form(request: Request):
        return render(request, "login.html")

    @app.post("/login")
    def login(
        request: Request,
        username: str = Form(..., max_length=40),
        password: str = Form(..., max_length=200),
        csrf: str = Form(""),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        check_csrf(request, csrf)
        ip_key = "ip:" + (request.client.host if request.client else "unknown")
        name_key = f"{ip_key} name:{username.lower()}"
        if throttled(**{ip_key: LOGIN_LIMIT * 10, name_key: LOGIN_LIMIT}):
            return render(request, "login.html", status_code=429, error="Too many failed sign-ins. Try again later.")
        user = authenticate(conn, username, password)
        if not user:
            first = not failures[name_key]
            failures[ip_key].append(time.monotonic())
            failures[name_key].append(time.monotonic())
            if first:
                with db.tx(conn):
                    db.audit(conn, None, username[:40], "login_failed")
            return render(request, "login.html", error="Wrong user name or password.")
        failures.pop(name_key, None)
        request.session.clear()
        request.session["user_id"] = user["id"]
        with db.tx(conn):
            db.audit(conn, None, user["name"], "login")
        return RedirectResponse("/documents", status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form("")):
        check_csrf(request, csrf)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.get("/")
    def home(user: sqlite3.Row = Depends(current_user)):
        return RedirectResponse("/documents", status_code=303)

    @app.get("/documents")
    def documents(
        request: Request,
        status: str = "",
        user: sqlite3.Row = Depends(current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        where, args = [], []
        if user["role"] != "reviewer":
            where.append("d.id IN (SELECT document_id FROM document_uploads WHERE user_id = ?)")
            args.append(user["id"])
        if status in STATUS_LABELS:
            where.append("d.status = ?")
            args.append(status)
        order = "d.created_at" if status == "needs_review" else "d.created_at DESC"
        rows = conn.execute(
            "SELECT d.*, u.name AS uploader, r.name AS reviewer FROM documents d"
            " JOIN users u ON u.id = d.uploaded_by LEFT JOIN users r ON r.id = d.reviewed_by"
            + (" WHERE " + " AND ".join(where) if where else "")
            + f" ORDER BY {order} LIMIT ?",
            (*args, PAGE_SIZE),
        ).fetchall()
        return render(request, "documents.html", user, conn, documents=rows, status=status)

    @app.get("/upload")
    def upload_form(
        request: Request, user: sqlite3.Row = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)
    ):
        if user["role"] != "operator":
            raise HTTPException(403, "Only operators upload documents")
        return render(request, "upload.html", user, conn)

    @app.post("/upload")
    def upload(
        request: Request,
        file: UploadFile = File(...),
        form_type: str = Form(...),
        csrf: str = Form(""),
        user: sqlite3.Row = Depends(current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        check_csrf(request, csrf)
        if user["role"] != "operator":
            raise HTTPException(403, "Only operators upload documents")
        try:
            doc_id, created = create_document(conn, settings, user, file.file.read(), form_type)
        except Rejected as exc:
            return render(request, "upload.html", user, conn, status_code=exc.status, error=exc.message)
        flash(request, "Uploaded. Extraction has started." if created else "This file was already uploaded.")
        return RedirectResponse(f"/documents/{doc_id}", status_code=303)

    @app.get("/documents/{doc_id}")
    def document(
        request: Request,
        doc_id: str,
        user: sqlite3.Row = Depends(current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        doc = can_see(conn, user, doc_id)
        form = FORMS[doc["form_type"]]
        fields = field_values(conn, doc_id)
        result = check(form, {k: r["value"] for k, r in fields.items()}, dhaka_today()) if fields else None
        if fields:
            with db.tx(conn):
                db.audit(conn, doc_id, user["name"], "view_document")
        trail = conn.execute("SELECT * FROM audit_log WHERE document_id = ? ORDER BY id", (doc_id,)).fetchall()
        names = dict(conn.execute("SELECT id, name FROM users").fetchall())
        can_review = (
            user["role"] == "reviewer" and doc["status"] == "needs_review" and not uploaded_it(conn, user, doc_id)
        )
        return render(
            request,
            "document.html",
            user,
            conn,
            doc=doc,
            form=form,
            fields=fields,
            result=result,
            trail=trail,
            names=names,
            can_review=can_review,
            parse=json.loads,
        )

    @app.post("/documents/{doc_id}/review")
    async def review_post(
        request: Request,
        doc_id: str,
        user: sqlite3.Row = Depends(current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        data = await request.form()
        check_csrf(request, str(data.get("csrf", "")))
        try:
            version = int(str(data.get("fields_version", "")))
        except ValueError as exc:
            raise HTTPException(400, "fields_version missing") from exc
        edits = {k[2:]: str(v) for k, v in data.items() if k.startswith("f_")}
        approve = data.get("action") == "approve"
        try:
            message = await run_in_threadpool(
                review, conn, user, doc_id, version, edits, approve, settings.session_secret
            )
        except Rejected as exc:
            message = exc.message
        flash(request, message)
        return RedirectResponse(f"/documents/{doc_id}", status_code=303)

    @app.post("/documents/{doc_id}/reject")
    def reject_post(
        request: Request,
        doc_id: str,
        reason: str = Form("", max_length=2000),
        fields_version: int = Form(...),
        csrf: str = Form(""),
        user: sqlite3.Row = Depends(current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        check_csrf(request, csrf)
        try:
            reject(conn, user, doc_id, fields_version, reason)
            flash(request, "Rejected. The uploader can send a better scan.")
        except Rejected as exc:
            flash(request, exc.message)
        return RedirectResponse(f"/documents/{doc_id}", status_code=303)

    @app.post("/documents/{doc_id}/retry")
    def retry_post(
        request: Request,
        doc_id: str,
        csrf: str = Form(""),
        user: sqlite3.Row = Depends(current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        check_csrf(request, csrf)
        try:
            retry(conn, user, doc_id)
            flash(request, "Queued again.")
        except Rejected as exc:
            flash(request, exc.message)
        return RedirectResponse(f"/documents/{doc_id}", status_code=303)

    @app.get("/documents/{doc_id}/pages/{page}")
    def page_image(
        doc_id: str, page: int, user: sqlite3.Row = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)
    ):
        doc = can_see(conn, user, doc_id)
        path = document_dir(settings, doc_id) / f"page-{page}.png"
        if not doc["pages"] or not 1 <= page <= doc["pages"] or not path.exists():
            raise HTTPException(404, "Page not found")
        return FileResponse(path, media_type="image/png")

    @app.get("/stats")
    def stats_page(
        request: Request, user: sqlite3.Row = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)
    ):
        return render(request, "stats.html", user, conn, s=stats(conn))

    @app.post("/api/documents", status_code=202)
    def api_upload(
        file: UploadFile = File(...),
        form_type: str = Form(...),
        user: sqlite3.Row = Depends(api_user),
        conn: sqlite3.Connection = Depends(get_db),
    ):
        try:
            doc_id, created = create_document(conn, settings, user, file.file.read(), form_type)
        except Rejected as exc:
            return JSONResponse({"detail": exc.message}, status_code=exc.status)
        doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        body = {**api_view(conn, doc), "status_url": f"/api/documents/{doc_id}"}
        return JSONResponse(body, status_code=202 if created else 200)

    @app.get("/api/documents/{doc_id}")
    def api_status(doc_id: str, user: sqlite3.Row = Depends(api_user), conn: sqlite3.Connection = Depends(get_db)):
        return api_view(conn, can_see(conn, user, doc_id))

    return app
