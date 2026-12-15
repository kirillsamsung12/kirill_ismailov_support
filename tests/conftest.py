"""Фикстуры pytest для проверки контракта kirill_ismailov_support."""
import os
import httpx
import pytest

BASE_URL = os.environ.get("TEST_BASE_URL", "http://127.0.0.1:8000")


@pytest.fixture
def client():
    with httpx.Client(base_url=BASE_URL, timeout=30.0) as c:
        yield c


@pytest.fixture
def auth_client():
    with httpx.Client(base_url=BASE_URL, timeout=30.0) as c:
        resp = c.post("/api/login", json={"login": "support_lead", "password": "changeme"})
        assert resp.status_code == 200, f"Login failed: {resp.status_code} {resp.text}"
        yield c
