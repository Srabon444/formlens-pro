import argparse
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from formlens import db  # noqa: E402
from formlens.config import load_settings  # noqa: E402


def pick(conn, sql: str) -> str:
    row = conn.execute(sql).fetchone()
    if not row:
        raise SystemExit("Demo data missing; run scripts/demo.py and scripts/walkthrough.py first")
    return row["id"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Take the README screenshots against a running FormLens Pro")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--out", type=Path, default=ROOT / "screenshots")
    args = parser.parse_args()
    password = os.environ["DEMO_PASSWORD"]
    conn = db.connect(load_settings().db_path)
    flagged = pick(
        conn,
        "SELECT d.id FROM documents d JOIN audit_log a ON a.document_id = d.id "
        "WHERE d.status = 'needs_review' AND a.detail LIKE '%requested_limit%' ORDER BY d.created_at LIMIT 1",
    )
    approved = pick(
        conn,
        "SELECT d.id FROM documents d JOIN audit_log a ON a.document_id = d.id "
        "WHERE d.status = 'approved' AND a.action = 'field_edited' ORDER BY d.updated_at DESC LIMIT 1",
    )
    args.out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800}, device_scale_factor=2)

        def shot(name: str, path: str, anchor: str | None = None, full: bool = False) -> None:
            page.goto(args.url + path)
            page.wait_for_load_state("networkidle")
            if anchor:
                page.get_by_text(anchor, exact=True).first.scroll_into_view_if_needed()
            page.screenshot(path=args.out / f"{name}.png", full_page=full)

        def login(name: str) -> None:
            page.context.clear_cookies()
            page.goto(args.url + "/login")
            page.fill("input[name=username]", name)
            page.fill("input[name=password]", password)
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_load_state()

        shot("login", "/login")
        login("rina")
        shot("upload", "/upload")
        login("karim")
        shot("queue", "/documents?status=needs_review")
        shot("review", f"/documents/{flagged}", full=True)
        shot("audit", f"/documents/{approved}", "Audit trail")
        shot("stats", "/stats")
        browser.close()
    print("\n".join(sorted(p.name for p in args.out.glob("*.png"))))


if __name__ == "__main__":
    main()
