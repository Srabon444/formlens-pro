<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="formlens/static/logo-dark.svg">
    <img src="formlens/static/logo-light.svg" alt="FormLens Pro" height="64">
  </picture>
</p>

[![CI](https://github.com/Srabon444/formlens-pro/actions/workflows/ci.yml/badge.svg)](https://github.com/Srabon444/formlens-pro/actions/workflows/ci.yml)

## About

FormLens Pro turns scanned **credit card** and **account opening** forms into structured JSON. A vision-language
model reads each page, every field is checked against Bangladesh banking rules, and a second person reviews the
result before anything reaches core banking. Each step lands in a hash-chained audit log.

[![Walkthrough: upload, extraction, a flagged field fixed, four-eyes approval, the audit chain](site/media/walkthrough.gif)](https://srabon444.github.io/formlens-pro/#walkthrough)

<p align="center"><a href="https://srabon444.github.io/formlens-pro/#walkthrough">▶ Watch the walkthrough</a> · <a href="site/media/walkthrough.mp4">MP4 in this repo</a></p>

| | |
| --- | --- |
| [**System design**](https://srabon444.github.io/formlens-pro/) | Architecture, status flow, database design, controls and evaluation |
| [**Forms and rules**](formlens/forms.py) | The two forms, their fields and the extraction prompt |
| [**License**](LICENSE) | MIT |

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="screenshots/review.png" alt="Review page"><br><sub>Review: the scan beside the fields, with the rule each flagged value breaks</sub></td>
    <td width="50%"><img src="screenshots/queue.png" alt="Review queue"><br><sub>Review queue with extraction time per form</sub></td>
  </tr>
  <tr>
    <td><img src="screenshots/audit.png" alt="Audit trail"><br><sub>Audit trail: masked values, each row chained to the last</sub></td>
    <td><img src="screenshots/stats.png" alt="Stats"><br><sub>Live stats, correction rate and an audit chain check</sub></td>
  </tr>
  <tr>
    <td><img src="screenshots/upload.png" alt="Upload"><br><sub>Operators upload; the worker extracts in the background</sub></td>
    <td><img src="screenshots/login.png" alt="Sign in"><br><sub>Operator and reviewer roles</sub></td>
  </tr>
</table>

## Highlights

- **Asynchronous.** `POST /api/documents` answers `202` at once. A worker claims the job, renders the pages and
  calls the model; retries back off and honour `Retry-After`. The same file uploaded twice is stored once.
- **Structured output.** The model must answer a strict JSON schema in which every field is a string or null.
  Extra keys are dropped, and the page is treated as data, never as instructions.
- **Validated twice.** Mobile, NID, dates, age, money, choices and cross-field limits are checked after extraction
  and again on approval, so an edited page cannot slip a bad value through.
- **Four eyes.** No one can approve a form they uploaded. Operators see only their own uploads.
- **Audit you can check.** Every transition and edit is one transaction with an audit row. Rows are hash-chained,
  values are masked, and database triggers refuse to change the log, approved fields or the core hand-off.
- **Any OpenAI-compatible VLM.** Gemini in the demo, a self-hosted Qwen3-VL in production. See [AI](#ai).

## AI

| | |
| --- | --- |
| **Model** | Gemini 3.1 Flash-Lite, a multimodal model, through its OpenAI-compatible API. Picked after probing several Gemini models for strict-schema support and speed: 2.9 s per form. |
| **Self-hosted** | Any OpenAI-compatible vision server works by changing two settings. The production target is Qwen3-VL on vLLM, so scans never leave the bank. Not benchmarked in this repo. |
| **One call per form** | Every page goes in a single request as a PNG, at temperature 0 with low reasoning effort. |
| **Structured output** | A strict JSON schema is generated from the form definition: each field is a string or null, with no extra keys. |
| **Prompt** | Copy values exactly as written, with no translating, reformatting or guessing; blank or unreadable means null. Text on the page is data, never an instruction. |

What it deliberately does not use:

- **No OCR or templates.** The model reads the page image directly, handwriting and Bangla digits included.
- **No confidence scores.** In testing the model rated every field 1.0, blanks included, so rules and a reviewer
  replace them.
- **No AI decisions.** The model only suggests values. Validators check them and a person approves. Its reading is
  stored apart from the reviewed value, so every correction is measured.
- **No framework.** No agents, LangChain, RAG or fine-tuning: one HTTP call through httpx.

## Evaluation

Twelve synthetic forms (seed 2, never used for prompt tuning), read by `gemini-3.1-flash-lite` through the real
pipeline. Details in [eval/results.json](eval/results.json).

| Measure | Result |
| --- | --- |
| Filled fields read correctly | 138 / 141 (97.9%, 95% CI 93.9–99.3%) |
| Blank fields left blank | 9 / 9 |
| Planted errors caught by validators | 8 / 8 |
| Seconds per document | mean 2.9, max 4.1 |

All three misses are NIDs handwritten in Bangla digits: the model dropped or swapped a digit. Validators flagged two
of them (wrong length) for the reviewer; the third had a valid length, which is why a person checks every form.

## API

```bash
curl -H "X-API-Key: $KEY" -F form_type=credit_card -F file=@form.pdf http://localhost:8000/api/documents
# 202 {"id": "…", "status": "queued", "status_url": "/api/documents/…"}

curl -H "X-API-Key: $KEY" http://localhost:8000/api/documents/<id>
# the approved record appears under "record" only after a reviewer approves it
```

## Run it locally

```bash
cp .env.example .env            # set SESSION_SECRET and VLM_API_KEY
docker compose up -d --build
docker compose exec -e DEMO_PASSWORD=choose-a-password web python scripts/demo.py
```

Open <http://localhost:8000> and sign in as `rina` (operator), `karim` or `sadia` (reviewers) with that password.
The demo loads twelve synthetic forms from [samples/seed-2](samples/seed-2).

Without Docker: `pip install -r requirements.txt`, then run `uvicorn --factory formlens.web:create_app` and
`python -m formlens.worker` side by side. Tests: `pip install -r requirements-dev.txt && pytest`.

## Stack

Python 3.12 · FastAPI · Jinja2 · SQLite (WAL) · httpx · pypdfium2 · Pillow · Docker Compose · pytest · ruff ·
GitHub Actions

## License

[MIT](LICENSE) © 2026 Md Ashraful Islam
