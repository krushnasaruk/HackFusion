"""Top-level API router wiring root health endpoint and versioned /api/v1 routes."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.health import router as health_router
from app.api.v1.router import router as v1_router


def build_api_router(api_v1_prefix: str) -> APIRouter:
    """Construct root APIRouter with GET /health and versioned routes."""
    root_router = APIRouter()
    root_router.include_router(health_router)
    root_router.include_router(v1_router, prefix=api_v1_prefix)
    return root_router
