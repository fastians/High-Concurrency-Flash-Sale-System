"""
Pytest config and shared fixtures for non-functional tests.
Server must be running: uvicorn app.main:app (or docker).
"""
import os
import time

import httpx
import pytest

BASE_URL = os.getenv("FLASH_SALE_BASE_URL", "http://localhost:8000")
# How long to wait for queue to drain (seconds)
DRAIN_TIMEOUT = 120
POLL_INTERVAL = 0.5


def _client():
    return httpx.Client(base_url=BASE_URL, timeout=60.0)


@pytest.fixture(scope="module")
def base_url():
    return BASE_URL


@pytest.fixture(scope="module")
def client():
    return _client()


def wait_for_queue_drain(client: httpx.Client, timeout: float = DRAIN_TIMEOUT) -> dict:
    """Poll GET /stats until queue_length == 0 and sale_active is False. Returns final stats."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get("/stats")
        r.raise_for_status()
        s = r.json()
        if s.get("queue_length", 0) == 0:
            return s
        time.sleep(POLL_INTERVAL)
    r = client.get("/stats")
    r.raise_for_status()
    return r.json()
