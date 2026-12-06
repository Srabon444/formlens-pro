import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from formlens import db  # noqa: E402
from formlens.config import load_settings  # noqa: E402
from formlens.users import add_user  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Load the demo users and sample forms into a running FormLens Pro")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--samples", type=Path, default=ROOT / "samples" / "seed-2")
    parser.add_argument("--reset", action="store_true", help="delete the local database and files first")
    parser.add_argument("--limit", type=int, default=0, help="upload only the first N samples")
    args = parser.parse_args()
    password = os.environ.get("DEMO_PASSWORD", "")
    if len(password) < 10:
        raise SystemExit("set DEMO_PASSWORD (10+ characters) for the demo users")
    settings = load_settings()
    if args.reset:
        Path(settings.db_path).unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            Path(settings.db_path + suffix).unlink(missing_ok=True)
        shutil.rmtree(settings.files_dir, ignore_errors=True)
        settings.files_dir.mkdir(parents=True)
    conn = db.connect(settings.db_path)
    db.init(conn)
    key = add_user(conn, "rina", password, "operator")
    add_user(conn, "karim", password, "reviewer")
    add_user(conn, "sadia", password, "reviewer")
    print("users: rina (operator), karim and sadia (reviewers)")
    truth = json.loads((args.samples / "truth.json").read_text())
    if args.limit:
        truth = truth[: args.limit]
    with httpx.Client(base_url=args.url, headers={"X-API-Key": key}, timeout=30) as client:
        for item in truth:
            path = args.samples / item["file"]
            r = client.post(
                "/api/documents", files={"file": (path.name, path.read_bytes())}, data={"form_type": item["form_type"]}
            )
            print(f"{item['file']}: {r.status_code} {r.json().get('id', r.text)}")
            time.sleep(0.2)


if __name__ == "__main__":
    main()
