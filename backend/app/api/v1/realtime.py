"""Authenticated role-scoped Server-Sent Events (SSE) and WebSocket live update endpoints."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from app.api.dependencies import get_container, require_roles
from app.core.errors import AuthenticationError, AuthorizationError, ServiceUnavailableError
from app.core.security import ActorContext
from app.models.enums import Role
from app.models.phase8 import RealtimeEvent
from app.schemas.phase8 import RealtimeTicketResponse

if TYPE_CHECKING:
    from app.api.container import ServiceContainer

router = APIRouter(tags=["realtime"])


def _serialize_realtime_event(event: RealtimeEvent) -> str:
    return json.dumps(
        {
            "event_id": event.event_id,
            "sequence": event.sequence,
            "event_type": event.event_type,
            "timestamp": event.timestamp.isoformat(),
            "complaint_id": event.complaint_id,
            "department_code": event.department_code,
            "incident_id": event.incident_id,
            "payload": event.payload,
        }
    )


async def _authenticate_stream_actor(
    *,
    container: ServiceContainer,
    authorization: str | None,
    ticket: str | None,
) -> ActorContext:
    actor: ActorContext | None = None
    if authorization:
        actor = await container.auth_verifier.authenticate(authorization)
    elif ticket and ticket.strip():
        actor = await container.realtime_broker.consume_stream_ticket(ticket)
    if actor is None:
        raise AuthenticationError()
    if actor.role not in {Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN}:
        raise AuthorizationError()
    return actor


@router.post("/realtime/ticket", response_model=RealtimeTicketResponse)
async def issue_realtime_ticket(
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
) -> RealtimeTicketResponse:
    """Issue a short-lived single-use stream ticket so long-lived JWTs never appear in URLs."""
    container = get_container(request)
    ticket = await container.realtime_broker.issue_stream_ticket(actor, ttl_seconds=60.0)
    return RealtimeTicketResponse(ticket=ticket, expires_in=60)


@router.get("/events/stream")
async def stream_events_sse(
    request: Request,
    authorization: str | None = Header(default=None),
    ticket: str | None = Query(default=None),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    cursor: str | None = Query(default=None),
    max_events: int | None = Query(default=None, ge=1, le=50),
) -> StreamingResponse:
    """Stream role-filtered events over Server-Sent Events with Last-Event-ID reconnect replay."""
    container = get_container(request)
    actor = await _authenticate_stream_actor(
        container=container,
        authorization=authorization,
        ticket=ticket,
    )
    resume_cursor = last_event_id or cursor

    # Events are unnamed so browsers deliver them to EventSource.onmessage; the type is in the data.
    async def event_generator() -> AsyncIterator[str]:
        sent_count = 0
        async with container.realtime_broker.subscribe(
            actor=actor,
            last_event_id=resume_cursor,
        ) as (replay, queue):
            for ev in replay:
                data_json = _serialize_realtime_event(ev)
                yield f"id: {ev.event_id}\ndata: {data_json}\n\n"
                sent_count += 1
                if max_events is not None and sent_count >= max_events:
                    return
            # Immediate connection comment ensures headers flush immediately for SSE subscribers.
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    return
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                    data_json = _serialize_realtime_event(ev)
                    yield f"id: {ev.event_id}\ndata: {data_json}\n\n"
                    sent_count += 1
                    if max_events is not None and sent_count >= max_events:
                        return
                except TimeoutError:
                    yield ": keepalive\n\n"
                    if max_events is not None:
                        return

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.websocket("/ws/events")
async def stream_events_websocket(
    websocket: WebSocket,
    ticket: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
) -> None:
    """Stream authenticated, role-filtered operational events over WebSocket."""
    from app.api.container import ServiceContainer

    raw_container = getattr(websocket.app.state, "container", None)
    if not isinstance(raw_container, ServiceContainer):
        await websocket.close(code=1013)
        return
    origin = websocket.headers.get("origin")
    if raw_container.settings.cors_allowed_origins:
        allowed_origins = {o.rstrip("/") for o in raw_container.settings.cors_allowed_origins}
        if origin is not None:
            if origin.strip().rstrip("/") not in allowed_origins:
                await websocket.close(code=1008)
                return
        elif raw_container.settings.is_production:
            await websocket.close(code=1008)
            return
    elif raw_container.settings.is_production:
        await websocket.close(code=1008)
        return
    auth_header = websocket.headers.get("authorization")
    try:
        actor = await _authenticate_stream_actor(
            container=raw_container,
            authorization=auth_header,
            ticket=ticket,
        )
    except (AuthenticationError, AuthorizationError, ServiceUnavailableError):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    try:
        async with raw_container.realtime_broker.subscribe(
            actor=actor,
            last_event_id=cursor,
        ) as (replay, queue):
            for ev in replay:
                await websocket.send_text(_serialize_realtime_event(ev))
            while True:
                ev = await queue.get()
                await websocket.send_text(_serialize_realtime_event(ev))
    except WebSocketDisconnect:
        return
