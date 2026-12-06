import base64
import json
import math
import time

import httpx

from .config import Settings
from .forms import SYSTEM_PROMPT, Form, json_schema, user_prompt

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
MAX_RETRY_AFTER = 3600


class Retryable(Exception):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class Fatal(Exception):
    pass


def request_body(settings: Settings, pngs: list[bytes], form: Form) -> dict:
    images = [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}
        for png in pngs
    ]
    body = {
        "model": settings.vlm_model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": [{"type": "text", "text": user_prompt(form)}, *images]},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": form.key, "strict": True, "schema": json_schema(form)},
        },
    }
    if settings.vlm_reasoning_effort:
        body["reasoning_effort"] = settings.vlm_reasoning_effort
    return body


def retry_after(response: httpx.Response) -> float | None:
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return min(seconds, MAX_RETRY_AFTER) if math.isfinite(seconds) and seconds >= 0 else None


def parse(content: str | None, form: Form) -> dict[str, str | None]:
    if not content or not isinstance(content, str):
        raise Fatal("Model returned no text content")
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise Fatal("Model returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise Fatal("Model returned JSON that is not an object")
    values: dict[str, str | None] = {}
    for f in form.fields:
        value = data.get(f.key)
        if value is not None and not isinstance(value, str):
            raise Fatal(f"Model returned a non-string value for {f.key}")
        values[f.key] = " ".join((value or "").split())[: f.max_len * 2] or None
    return values


def extract(
    settings: Settings, pngs: list[bytes], form: Form, client: httpx.Client | None = None
) -> tuple[dict[str, str | None], str, int]:
    started = time.monotonic()
    own = client is None
    client = client or httpx.Client(timeout=settings.vlm_timeout)
    try:
        response = client.post(
            settings.vlm_base_url + "chat/completions",
            json=request_body(settings, pngs, form),
            headers={"Authorization": f"Bearer {settings.vlm_api_key}"},
        )
    except httpx.TransportError as exc:
        raise Retryable(f"VLM unreachable: {type(exc).__name__}") from exc
    finally:
        if own:
            client.close()
    if response.status_code in RETRYABLE_STATUS:
        raise Retryable(f"VLM answered {response.status_code}", retry_after(response))
    if response.status_code != 200:
        raise Fatal(f"VLM answered {response.status_code}")
    try:
        choice = response.json()["choices"][0]
        finish = choice.get("finish_reason")
        content = (choice.get("message") or {}).get("content")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise Fatal("VLM response has an unexpected shape") from exc
    if finish not in (None, "stop"):
        raise Fatal(f"VLM stopped early: {str(finish)[:40]}")
    values = parse(content, form)
    return values, content, int((time.monotonic() - started) * 1000)
