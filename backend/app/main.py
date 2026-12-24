"""FastAPI application factory and ASGI entrypoint."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.container import ServiceContainer, build_default_container
from app.api.error_handlers import register_exception_handlers
from app.api.router import build_api_router
from app.core.config import Settings, get_settings
from app.core.errors import ServiceUnavailableError
from app.core.logging import APP_LOGGER_NAME, configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.rate_limit import RateLimitMiddleware
from app.infrastructure.observability import LangfuseCompatibleTracer


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    logger = logging.getLogger(APP_LOGGER_NAME)
    container = getattr(app.state, "container", None)
    if isinstance(container, ServiceContainer):
        if container.database_manager is not None:
            try:
                container.database_manager.initialize()
            except ServiceUnavailableError as exc:
                logger.error(
                    "Database pool not initialized at startup; readiness will fail closed",
                    extra={"context": {"code": exc.code}},
                )
        context: dict[str, object] = {
            "environment": container.settings.environment.value,
            "version": container.settings.app_version,
            "persistence_backend": container.settings.resolved_persistence_backend,
        }
    else:
        context = {"container_initialized": False}

    logger.info("Starting TakrarSetu backend service", extra={"context": context})
    try:
        yield
    finally:
        logger.info("Shutting down TakrarSetu backend service")
        if isinstance(container, ServiceContainer):
            if isinstance(container.observability_tracer, LangfuseCompatibleTracer):
                try:
                    await container.observability_tracer.flush_async(timeout_seconds=2.0)
                except Exception:
                    logger.warning("Langfuse shutdown flush skipped cleanly")
            await container.aclose()


def create_app(
    *,
    settings: Settings | None = None,
    container: ServiceContainer | None = None,
) -> FastAPI:
    """Create and configure a testable FastAPI application instance."""
    resolved_settings = settings or (
        container.settings if container is not None else get_settings()
    )
    resolved_container = container or build_default_container(resolved_settings)

    configure_logging(
        level=resolved_settings.log_level,
        log_format=resolved_settings.log_format,
    )

    fastapi_app = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        debug=resolved_settings.debug,
        lifespan=_lifespan,
    )
    fastapi_app.state.container = resolved_container

    if resolved_settings.rate_limit_enabled:
        fastapi_app.add_middleware(
            RateLimitMiddleware,
            enabled=True,
            requests_per_minute=resolved_settings.rate_limit_requests_per_minute,
            auth_requests_per_minute=resolved_settings.rate_limit_auth_requests_per_minute,
            trust_proxy_headers=resolved_settings.trust_proxy_headers,
            trusted_proxy_ips=tuple(resolved_settings.trusted_proxy_ips),
        )

    # Outside the rate limiter, so a 429 still carries CORS headers and a preflight
    # is not counted as a second request.
    if resolved_settings.cors_allowed_origins:
        fastapi_app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_settings.cors_allowed_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID", "Last-Event-ID"],
        )

    # Added after CORS so RequestContextMiddleware runs outermost and guarantees
    # X-Request-ID correlation and baseline security headers on every HTTP response.
    fastapi_app.add_middleware(
        RequestContextMiddleware,
        hsts_enabled=resolved_settings.is_production,
    )

    register_exception_handlers(fastapi_app)
    fastapi_app.include_router(build_api_router(resolved_settings.api_v1_prefix))
    return fastapi_app


app = create_app()
