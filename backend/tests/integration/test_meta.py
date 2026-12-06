"""Integration tests for service metadata, request correlation, and CORS."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.models.enums import Environment
from tests.conftest import FixedClock, make_test_container

pytestmark = pytest.mark.integration


def test_meta_endpoint_exposes_phase1_capabilities(client: TestClient) -> None:
    response = client.get("/api/v1/meta")
    assert response.status_code == 200

    body = response.json()
    assert body == {
        "service": "HackFusion Grievance Redressal API",
        "version": "0.1.0",
        "environment": "test",
        "phase": 1,
        "supported_languages": ["en", "hi", "mr"],
        "complaint_id_format": "HF-YYYY-XXXXXXXX",
        "observability_enabled": False,
        "timestamp": "2026-12-03T12:00:00Z",
    }


def test_request_id_echoes_safe_header_and_replaces_unsafe_header(
    client: TestClient,
) -> None:
    safe_response = client.get(
        "/api/v1/meta",
        headers={"X-Request-ID": "trace_123.abc-9"},
    )
    assert safe_response.status_code == 200
    assert safe_response.headers["x-request-id"] == "trace_123.abc-9"

    unsafe_id = "bad id with spaces and $pecial!"
    unsafe_response = client.get(
        "/api/v1/meta",
        headers={"X-Request-ID": unsafe_id},
    )
    assert unsafe_response.status_code == 200
    generated_id = unsafe_response.headers["x-request-id"]
    assert generated_id != unsafe_id
    assert len(generated_id) == 32


def test_cors_allows_configured_origin_and_blocks_unknown_origin(
    client: TestClient,
) -> None:
    allowed = client.options(
        "/api/v1/meta",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert allowed.status_code == 200
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"

    disallowed = client.options(
        "/api/v1/meta",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in disallowed.headers


async def test_meta_endpoint_works_over_async_asgi_transport() -> None:
    settings = Settings(_env_file=None, environment=Environment.TEST)
    container = make_test_container(settings, clock=FixedClock())
    app = create_app(settings=settings, container=container)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        response = await async_client.get("/api/v1/meta")

    assert response.status_code == 200
    assert response.json()["supported_languages"] == ["en", "hi", "mr"]
