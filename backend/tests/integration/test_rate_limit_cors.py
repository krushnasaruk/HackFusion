"""A rate-limited reply must stay readable for the web portal, not look like a CORS fault."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.conftest import FixedClock, make_test_container

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:3000"


def test_429_has_cors_headers_and_preflight_is_not_counted() -> None:
    settings = Settings.for_testing(
        cors_allowed_origins=[ORIGIN],
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=10,
    )
    container = make_test_container(settings, clock=FixedClock())
    with TestClient(create_app(settings=settings, container=container)) as client:
        for _ in range(12):
            preflight = client.options(
                "/api/v1/complaints",
                headers={"Origin": ORIGIN, "Access-Control-Request-Method": "GET"},
            )
            assert preflight.status_code == 200
        replies = [client.get("/api/v1/complaints", headers={"Origin": ORIGIN}) for _ in range(11)]
    assert 429 not in [r.status_code for r in replies[:10]]
    assert replies[10].status_code == 429
    assert replies[10].headers["access-control-allow-origin"] == ORIGIN
