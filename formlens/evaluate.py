import argparse
import hashlib
import json
import math
import sqlite3
import time
from pathlib import Path

import httpx

from . import pages, vlm
from .config import ROOT, load_settings
from .forms import FORMS, Field
from .validate import Invalid, check, clean, dhaka_today, normalise


def wilson(correct: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total == 0:
        return 0.0, 0.0
    p = correct / total
    centre = p + z * z / (2 * total)
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    denominator = 1 + z * z / total
    return round((centre - margin) / denominator, 4), round((centre + margin) / denominator, 4)


def comparable(f: Field, value: str | None) -> str | None:
    text = clean(value)
    if not text:
        return None
    try:
        return normalise(f.kind, text, f.choices).casefold()
    except Invalid:
        return text.casefold()


def extract_with_retry(settings, pngs, form, client) -> tuple[dict, int]:
    for attempt in range(4):
        try:
            values, _, ms = vlm.extract(settings, pngs, form, client)
            return values, ms
        except vlm.Retryable as exc:
            if attempt == 3:
                raise
            time.sleep(exc.retry_after or 10 * (attempt + 1))
    raise RuntimeError("unreachable")


def from_api(settings, sample_dir: Path, client: httpx.Client):
    def extract(item: dict) -> tuple[dict, float, str]:
        pngs = pages.render((sample_dir / item["file"]).read_bytes(), settings.max_pages)
        started = time.monotonic()
        values, _ = extract_with_retry(settings, pngs, FORMS[item["form_type"]], client)
        return values, time.monotonic() - started, settings.vlm_model

    return extract


def from_db(db_path: str, sample_dir: Path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    def extract(item: dict) -> tuple[dict, float, str]:
        digest = hashlib.sha256((sample_dir / item["file"]).read_bytes()).hexdigest()
        row = conn.execute(
            "SELECT raw_output, extract_ms, model FROM documents WHERE sha256 = ? AND form_type = ?"
            " AND raw_output IS NOT NULL ORDER BY created_at DESC LIMIT 1",
            (digest, item["form_type"]),
        ).fetchone()
        if not row:
            raise SystemExit(f"{item['file']} has not been extracted in {db_path}")
        return vlm.parse(row["raw_output"], FORMS[item["form_type"]]), row["extract_ms"] / 1000, row["model"]

    return extract


def run(sample_dir: Path, seed: int, db_path: str | None = None) -> dict:
    settings = load_settings()
    truth = json.loads((sample_dir / "truth.json").read_text())
    filled = blank = filled_ok = blank_ok = planted = caught = clean_docs = clean_pass = 0
    seconds, misses, models = [], [], set()
    with httpx.Client(timeout=settings.vlm_timeout) as client:
        extract = from_db(db_path, sample_dir) if db_path else from_api(settings, sample_dir, client)
        for item in truth:
            form = FORMS[item["form_type"]]
            values, took, model = extract(item)
            seconds.append(took)
            models.add(model)
            for f in form.fields:
                want, got = comparable(f, item["fields"].get(f.key)), comparable(f, values.get(f.key))
                if want is None:
                    blank += 1
                    blank_ok += got is None
                else:
                    filled += 1
                    filled_ok += want == got
                if want != got:
                    misses.append(
                        {
                            "file": item["file"],
                            "field": f.key,
                            "expected": item["fields"].get(f.key),
                            "got": values.get(f.key),
                        }
                    )
            result = check(form, values, dhaka_today())
            planted += len(item["planted_errors"])
            caught += sum(key in result.errors for key in item["planted_errors"])
            if not item["planted_errors"]:
                clean_docs += 1
                clean_pass += result.ok
            print(f"{item['file']}: {seconds[-1]:.1f} s")
    return {
        "date": time.strftime("%Y-%m-%d"),
        "model": ", ".join(sorted(models)),
        "source": "pipeline run" if db_path else "direct calls",
        "seed": seed,
        "n_documents": len(truth),
        "filled": {
            "correct": filled_ok,
            "total": filled,
            "rate": round(filled_ok / filled, 4) if filled else 0,
            "ci": wilson(filled_ok, filled),
        },
        "blank": {"correct": blank_ok, "total": blank},
        "planted": {"caught": caught, "total": planted},
        "clean_forms_passing": {"passed": clean_pass, "total": clean_docs},
        "seconds": {"mean": round(sum(seconds) / len(seconds), 1), "max": round(max(seconds), 1)},
        "misses": misses,
    }


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m formlens.evaluate")
    parser.add_argument("--seed", type=int, default=2)
    parser.add_argument("--samples", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "eval" / "results.json")
    parser.add_argument("--db", help="score what an existing run extracted instead of calling the model")
    args = parser.parse_args()
    sample_dir = args.samples or ROOT / "samples" / f"seed-{args.seed}"
    report = run(sample_dir, args.seed, args.db)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    f = report["filled"]
    print(
        f"filled fields {f['correct']}/{f['total']} ({100 * f['rate']:.1f}%, 95% CI {f['ci'][0]:.3f}-{f['ci'][1]:.3f})"
    )
    print(f"blank {report['blank']}, planted {report['planted']}, clean {report['clean_forms_passing']}")
    print(f"seconds {report['seconds']}")


if __name__ == "__main__":
    main()
