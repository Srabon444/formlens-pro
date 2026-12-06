import httpx
import pytest

from formlens import vlm
from formlens.forms import FORMS

from .conftest import GOOD_CARD, completion, fake_vlm, png_bytes

CARD = FORMS["credit_card"]


def test_request_shape_and_parse(settings):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.read()
        return httpx.Response(200, json=completion({**GOOD_CARD, "extra": "dropped"}))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    values, raw, ms = vlm.extract(settings, [png_bytes()], CARD, client)
    assert seen["url"] == "http://vlm.test/v1/chat/completions"
    assert seen["auth"] == "Bearer k"
    assert b'"strict":true' in seen["body"].replace(b" ", b"")
    assert b"data:image/png;base64," in seen["body"]
    assert values["full_name"] == "Karim Hossain"
    assert "extra" not in values
    assert set(values) == {f.key for f in CARD.fields}


def test_missing_key_becomes_null(settings):
    partial = {k: v for k, v in GOOD_CARD.items() if k != "employer"}
    values, _, _ = vlm.extract(settings, [png_bytes()], CARD, fake_vlm(partial))
    assert values["employer"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"choices": [{"finish_reason": "stop", "message": {"content": None}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": "not json"}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": "[1, 2]"}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": '{"full_name": 5}'}}]},
        {"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]},
        {"choices": []},
    ],
)
def test_bad_answers_are_fatal(settings, body):
    with pytest.raises(vlm.Fatal):
        vlm.extract(settings, [png_bytes()], CARD, fake_vlm(body=body))


@pytest.mark.parametrize("status", [429, 500, 503])
def test_busy_is_retryable(settings, status):
    with pytest.raises(vlm.Retryable) as exc:
        vlm.extract(settings, [png_bytes()], CARD, fake_vlm(status=status))
    assert exc.value.retry_after == 60


def test_client_error_is_fatal(settings):
    with pytest.raises(vlm.Fatal):
        vlm.extract(settings, [png_bytes()], CARD, fake_vlm(status=400))


def test_unreachable_is_retryable(settings):
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(vlm.Retryable):
        vlm.extract(settings, [png_bytes()], CARD, httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("header,expected", [("inf", None), ("nan", None), ("-5", None), ("1e12", 3600), ("12", 12)])
def test_retry_after_is_bounded(header, expected):
    assert vlm.retry_after(httpx.Response(429, headers={"retry-after": header})) == expected


@pytest.mark.parametrize(
    "body", [[], {"choices": [None]}, {"choices": "x"}, {"choices": [{"message": {"content": ["a"]}}]}]
)
def test_malformed_responses_fail_at_once(settings, body):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)))
    with pytest.raises(vlm.Fatal):
        vlm.extract(settings, [png_bytes()], CARD, client)


def test_provider_error_text_is_not_kept(settings):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad key AIza-secret")))
    with pytest.raises(vlm.Fatal) as exc:
        vlm.extract(settings, [png_bytes()], CARD, client)
    assert str(exc.value) == "VLM answered 401"


def test_whitespace_is_collapsed(settings):
    values, _, _ = vlm.extract(
        settings, [png_bytes()], CARD, fake_vlm({**GOOD_CARD, "full_name": " Karim \n Hossain "})
    )
    assert values["full_name"] == "Karim Hossain"
