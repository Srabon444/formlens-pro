import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from formlens import db  # noqa: E402
from formlens.config import load_settings  # noqa: E402
from formlens.users import add_user  # noqa: E402

CAPTION = """
(text) => {
  let el = document.getElementById('walkthrough-caption');
  if (!el) {
    el = document.createElement('div');
    el.id = 'walkthrough-caption';
    Object.assign(el.style, {
      position: 'fixed', left: '50%', bottom: '28px', transform: 'translateX(-50%)', zIndex: 9999,
      background: 'rgba(14,13,41,.92)', color: '#fff', font: '600 20px/1.4 system-ui,sans-serif',
      padding: '12px 22px', borderRadius: '12px', maxWidth: '80%', textAlign: 'center',
      boxShadow: '0 8px 24px rgba(0,0,0,.25)'
    });
    document.body.appendChild(el);
  }
  el.textContent = text;
}
"""


def say(page: Page, text: str, hold: int = 3200) -> None:
    page.evaluate(CAPTION, text)
    page.wait_for_timeout(hold)


def login(page: Page, url: str, name: str, password: str) -> None:
    page.goto(f"{url}/login")
    say(page, f"Sign in as {name}", 1200)
    page.locator("input[name=username]").press_sequentially(name, delay=60)
    page.locator("input[name=password]").fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_load_state()


def logout(page: Page) -> None:
    page.get_by_role("button", name="Sign out").click()
    page.wait_for_load_state()


def document_id(conn, path: Path, form_type: str) -> str:
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    row = conn.execute(
        "SELECT id FROM documents WHERE sha256 = ? AND form_type = ? AND status != 'rejected'", (sha, form_type)
    ).fetchone()
    if not row:
        raise SystemExit(f"{path.name} is not loaded; run scripts/demo.py first")
    return row["id"]


def record(url: str, password: str, upload: Path, flagged: Path, video_dir: Path) -> Path:
    settings = load_settings()
    conn = db.connect(settings.db_path)
    flagged_id = document_id(conn, flagged, "account_opening")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            viewport={"width": 1280, "height": 760},
            record_video_dir=str(video_dir),
            record_video_size={"width": 1280, "height": 760},
            bypass_csp=True,
        )
        page = context.new_page()

        page.goto(f"{url}/login")
        say(page, "FormLens Pro: scanned bank forms in, reviewed JSON out", 3500)
        login(page, url, "rina", password)
        say(page, "Rina is a branch operator. She sees only the forms she uploaded.")

        page.goto(f"{url}/upload")
        say(page, "She uploads a scanned credit card application", 2000)
        page.locator("select[name=form_type]").select_option("credit_card")
        page.locator("input[type=file]").set_input_files(str(upload))
        page.get_by_role("button", name="Upload and extract").click()
        page.wait_for_load_state()
        say(page, "The upload returns at once. A background worker renders the pages and calls the model.", 2500)
        for _ in range(40):
            if page.locator(".status.big.s-queued, .status.big.s-processing").count() == 0:
                break
            page.evaluate(CAPTION, "Worker: render pages, ask the VLM for strict JSON, validate every field")
            page.wait_for_timeout(1500)
        page.evaluate(CAPTION, "")
        say(page, "Every field is checked against bank rules. Rina cannot approve her own upload.", 4000)
        logout(page)

        login(page, url, "karim", password)
        page.goto(f"{url}/documents?status=needs_review")
        say(page, "Karim is a reviewer. The review queue holds every extracted form.")
        page.goto(f"{url}/documents/{flagged_id}")
        say(page, "This account opening form has a flagged mobile number", 2500)
        bad = page.locator(".field.bad").first
        bad.scroll_into_view_if_needed()
        say(page, "Too short to be a Bangladeshi mobile. Karim checks the scan and corrects it.", 3500)
        box = page.locator("input[name=f_mobile]")
        box.fill("")
        box.press_sequentially("01958228406", delay=90)
        page.get_by_role("button", name="Save changes").click()
        page.wait_for_load_state()
        say(page, "Saved and re-validated. The edit is logged with the old and new value masked.", 3500)
        page.get_by_role("button", name="Approve and send to core").click()
        page.wait_for_load_state()
        say(page, "Approved. The record goes to the core banking hand-off and can no longer change.", 3500)
        page.locator(".trail").scroll_into_view_if_needed()
        say(page, "The audit trail: each row carries the hash of the one before it", 4000)

        page.goto(f"{url}/stats")
        say(page, "Stats: status counts, reviewer correction rate, and a full check of the audit chain", 4500)

        key = add_user(conn, "rina", password, "operator")
        page.set_extra_http_headers({"X-API-Key": key})
        page.goto(f"{url}/api/documents/{flagged_id}")
        say(page, "Branch systems poll the API. The record appears only after a person approves it.", 4500)
        context.close()
        browser.close()
    return next(video_dir.glob("*.webm"))


def encode(webm: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    mp4 = out_dir / "walkthrough.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(webm),
            "-c:v",
            "libx264",
            "-preset",
            "slow",
            "-crf",
            "26",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-an",
            str(mp4),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-ss",
            "4",
            "-i",
            str(mp4),
            "-frames:v",
            "1",
            str(out_dir / "poster.png"),
        ],
        check=True,
    )
    gif_filter = (
        "fps=6,scale=800:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=bayer"
    )
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp4), "-vf", gif_filter, str(out_dir / "walkthrough.gif")],
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Record the walkthrough video against a running FormLens Pro")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--upload", type=Path, default=ROOT / "data" / "samples-seed-1" / "01-credit_card.jpg")
    parser.add_argument("--flagged", type=Path, default=ROOT / "samples" / "seed-2" / "02-account_opening.png")
    parser.add_argument("--out", type=Path, default=ROOT / "site" / "media")
    args = parser.parse_args()
    password = os.environ.get("DEMO_PASSWORD", "")
    if len(password) < 10:
        raise SystemExit("set DEMO_PASSWORD to the password used by scripts/demo.py")
    work = Path(tempfile.mkdtemp())
    try:
        webm = record(args.url, password, args.upload, args.flagged, work)
        encode(webm, args.out)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(json.dumps({p.name: p.stat().st_size for p in args.out.iterdir()}))


if __name__ == "__main__":
    main()
