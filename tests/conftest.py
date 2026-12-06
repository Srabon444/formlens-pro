import io
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from formlens import db
from formlens.config import Settings
from formlens.users import add_user
from formlens.web import create_app

GOOD_CARD = {
    "full_name": "Karim Hossain",
    "father_name": "Arif Hossain",
    "mother_name": "Tahmina Sarkar",
    "date_of_birth": "12/03/1985",
    "nid_number": "19851234567890123",
    "mobile": "+880 1712-345678",
    "email": None,
    "present_address": "House 8, Sector 7, Uttara, Dhaka 1230",
    "profession": "Engineer",
    "employer": "Padma Builders",
    "monthly_income": "Tk 1,20,000/-",
    "card_type": "Gold",
    "requested_limit": "3,00,000",
}


def png_bytes(size=(60, 40), colour="white") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")
    return out.getvalue()


def completion(values: dict, finish: str = "stop") -> dict:
    return {"choices": [{"finish_reason": finish, "message": {"content": json.dumps(values)}}]}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(
        data_dir=tmp_path,
        session_secret="x" * 40,
        https_only=False,
        vlm_base_url="http://vlm.test/v1/",
        vlm_model="fake-vl",
        vlm_api_key="k",
        vlm_timeout=5,
        vlm_reasoning_effort="",
        max_upload_mb=1,
        max_pages=2,
        max_queued=5,
        poll_seconds=0,
    )
    s.files_dir.mkdir(parents=True, exist_ok=True)
    return s


@pytest.fixture
def conn(settings):
    c = db.connect(settings.db_path)
    db.init(c)
    yield c
    c.close()


@pytest.fixture
def people(conn):
    keys = {
        "rina": add_user(conn, "rina", "operator-pass-1", "operator"),
        "omar": add_user(conn, "omar", "operator-pass-2", "operator"),
    }
    add_user(conn, "karim", "reviewer-pass-1", "reviewer")
    add_user(conn, "sadia", "reviewer-pass-2", "reviewer")
    return keys


def fake_vlm(values: dict | None = None, status: int = 200, body: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status, json={"error": "nope"}, headers={"retry-after": "60"})
        return httpx.Response(200, json=body or completion(values or GOOD_CARD))

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def app(settings, people):
    return create_app(settings)


PASSWORDS = {
    "rina": "operator-pass-1",
    "omar": "operator-pass-2",
    "karim": "reviewer-pass-1",
    "sadia": "reviewer-pass-2",
}


def as_user(app, name: str) -> TestClient:
    client = TestClient(app)
    login(client, name, PASSWORDS[name])
    return client


def login(client: TestClient, name: str, password: str) -> None:
    page = client.get("/login")
    csrf = page.text.split('name="csrf" value="')[1].split('"')[0]
    r = client.post("/login", data={"username": name, "password": password, "csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303, r.text


def csrf_of(client: TestClient, path: str = "/documents") -> str:
    return client.get(path).text.split('name="csrf" value="')[1].split('"')[0]


@pytest.fixture(autouse=True)
def fast_hashing(monkeypatch):
    monkeypatch.setattr("formlens.users.ITERATIONS", 1000)
