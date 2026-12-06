"""Sliding-window ASGI rate-limiting middleware for public, auth, and webhook endpoints."""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.logging import request_id_var


class RateLimitMiddleware:
    """In-memory sliding-window HTTP rate limiter failing with a uniform 429 JSON envelope."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        enabled: bool = True,
        requests_per_minute: int = 120,
        auth_requests_per_minute: int = 30,
        trust_proxy_headers: bool = False,
        trusted_proxy_ips: tuple[str, ...] = ("127.0.0.1", "::1"),
        exempt_paths: frozenset[str] = frozenset(
            {"/health", "/api/v1/health", "/api/v1/health/ready"}
        ),
    ) -> None:
        self.app = app
        self._enabled = enabled
        self._requests_per_minute = max(int(requests_per_minute), 1)
        self._auth_requests_per_minute = max(int(auth_requests_per_minute), 1)
        self._trust_proxy_headers = trust_proxy_headers
        self._trusted_proxy_ips = frozenset(ip.strip() for ip in trusted_proxy_ips if ip.strip())
        self._exempt_paths = exempt_paths
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    def _resolve_client_host(self, scope: Scope, headers: Headers) -> str:
        peer_host = str((scope.get("client") or ("unknown", 0))[0]).strip() or "unknown"
        if self._trust_proxy_headers and peer_host in self._trusted_proxy_ips:
            forwarded = headers.get("x-forwarded-for")
            if forwarded:
                hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
                # Walk right-to-left skipping configured trusted proxies so a forged
                # leftmost client X-Forwarded-For value cannot defeat rate limiting.
                for hop in reversed(hops):
                    if hop not in self._trusted_proxy_ips:
                        return hop
                if hops:
                    return hops[0]
        return peer_host

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._enabled or scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        if path in self._exempt_paths:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        client_host = self._resolve_client_host(scope, headers)
        normalized_path = path.rstrip("/")
        is_auth_route = (
            normalized_path.startswith("/api/v1/auth")
            or normalized_path == "/auth"
            or "/auth/" in normalized_path
        )
        limit = self._auth_requests_per_minute if is_auth_route else self._requests_per_minute
        bucket_key = f"{client_host}:{'auth' if is_auth_route else 'general'}"

        now = time.monotonic()
        cutoff = now - 60.0
        allowed = True
        async with self._lock:
            window = self._buckets[bucket_key]
            while window and window[0] < cutoff:
                window.popleft()
            if len(window) >= limit:
                allowed = False
            else:
                window.append(now)
            # Prune idle keys periodically to prevent unbounded memory growth.
            if len(self._buckets) > 4096:
                stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] < cutoff]
                for k in stale:
                    del self._buckets[k]

        if not allowed:
            req_id = None
            state = scope.get("state")
            if isinstance(state, dict):
                req_id = state.get("request_id")
            if not req_id:
                req_id = request_id_var.get()
            payload = {
                "code": "rate_limit_exceeded",
                "message": "Too many requests. Please slow down and retry shortly.",
            }
            if req_id:
                payload["request_id"] = str(req_id)
            body = json.dumps(payload).encode("utf-8")
            resp_headers: list[tuple[bytes, bytes]] = [
                (b"content-type", b"application/json"),
                (b"retry-after", b"60"),
                (b"content-length", str(len(body)).encode("ascii")),
            ]
            if req_id:
                resp_headers.append((b"x-request-id", str(req_id).encode("utf-8")))
            await send(
                {
                    "type": "http.response.start",
                    "status": 429,
                    "headers": resp_headers,
                }
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})
            return

        await self.app(scope, receive, send)
