"""Authenticated role-filtered real-time event broker with bounded replay for reconnects."""

from __future__ import annotations

import asyncio
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from app.core.security import ActorContext
from app.interfaces.clock import Clock
from app.models.enums import Channel, Role
from app.models.phase8 import RealtimeEvent


def actor_can_receive_event(actor: ActorContext, event: RealtimeEvent) -> bool:
    """Enforce zero cross-citizen or unauthorized event leakage per subscriber."""
    if event.target_roles and actor.role not in event.target_roles:
        return False

    if actor.role == Role.STUDENT:
        # Citizens only ever receive events explicitly addressed to their actor/channel identity.
        if (
            event.originating_channel is not None
            and actor.channel is not None
            and event.originating_channel != actor.channel
        ):
            return False
        candidate_refs = {actor.actor_id}
        if actor.channel_user_ref:
            candidate_refs.add(actor.channel_user_ref)
        if not bool(set(event.target_actor_ids) & candidate_refs):
            return False
        return not (
            actor.scoped_complaint_id
            and (event.complaint_id is None or event.complaint_id != actor.scoped_complaint_id)
        )

    if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code:
        # Department-scoped officers/supervisors must never receive untagged or cross-dept events
        # unless directly addressed to their actor_id.
        if actor.actor_id in event.target_actor_ids:
            return True
        if (
            not event.department_code
            or event.department_code.lower() != actor.department_code.lower()
        ):
            return False

    return actor.role in {Role.OFFICER, Role.SUPERVISOR, Role.ADMIN}


@dataclass
class _Subscriber:
    actor: ActorContext
    queue: asyncio.Queue[RealtimeEvent]


class RealtimeEventBroker:
    """In-process async pub/sub event bus with sequence tracking and reconnect replay."""

    def __init__(self, *, clock: Clock, max_history: int = 250) -> None:
        self._clock = clock
        self._history: deque[RealtimeEvent] = deque(maxlen=max(max_history, 10))
        self._subscribers: dict[int, _Subscriber] = {}
        self._tickets: dict[str, tuple[ActorContext, float]] = {}
        self._next_seq = 0
        self._next_sub_id = 0
        self._lock = asyncio.Lock()

    async def issue_stream_ticket(
        self,
        actor: ActorContext,
        *,
        ttl_seconds: float = 60.0,
    ) -> str:
        """Issue a short-lived single-use stream ticket avoiding JWT exposure in URLs."""
        now_mono = time.monotonic()
        ticket = secrets.token_urlsafe(32)
        async with self._lock:
            expired = [k for k, (_, exp) in self._tickets.items() if exp <= now_mono]
            for k in expired:
                self._tickets.pop(k, None)
            self._tickets[ticket] = (actor, now_mono + max(ttl_seconds, 5.0))
        return ticket

    async def consume_stream_ticket(self, ticket: str) -> ActorContext | None:
        """Validate and atomically consume a single-use stream ticket."""
        cleaned = ticket.strip()
        if not cleaned:
            return None
        now_mono = time.monotonic()
        async with self._lock:
            entry = self._tickets.pop(cleaned, None)
        if entry is None:
            return None
        actor, expires_at = entry
        return actor if now_mono <= expires_at else None

    async def publish(
        self,
        *,
        event_type: str,
        complaint_id: str | None = None,
        department_code: str | None = None,
        originating_channel: Channel | None = None,
        incident_id: str | None = None,
        target_roles: tuple[Role, ...] = (Role.OFFICER, Role.SUPERVISOR, Role.ADMIN),
        target_actor_ids: tuple[str, ...] = (),
        payload: dict[str, Any] | None = None,
    ) -> RealtimeEvent:
        """Broadcast a sanitized event to authorized subscribers and store for replay."""
        async with self._lock:
            self._next_seq += 1
            seq = self._next_seq
            event = RealtimeEvent(
                event_id=f"evt-{seq}",
                sequence=seq,
                event_type=event_type,
                timestamp=self._clock.now_utc(),
                complaint_id=complaint_id,
                department_code=department_code,
                originating_channel=originating_channel,
                incident_id=incident_id,
                target_roles=target_roles,
                target_actor_ids=target_actor_ids,
                payload=dict(payload or {}),
            )
            self._history.append(event)
            subscribers = list(self._subscribers.values())

        for sub in subscribers:
            if actor_can_receive_event(sub.actor, event):
                if sub.queue.full():
                    with suppress(asyncio.QueueEmpty):
                        sub.queue.get_nowait()
                sub.queue.put_nowait(event)
        return event

    @staticmethod
    def _parse_last_event_seq(last_event_id: str | None) -> int:
        if not last_event_id:
            return 0
        raw = last_event_id.strip()
        if raw.startswith("evt-"):
            raw = raw.removeprefix("evt-")
        try:
            return max(int(raw), 0)
        except ValueError:
            return 0

    @asynccontextmanager
    async def subscribe(
        self,
        *,
        actor: ActorContext,
        last_event_id: str | None = None,
    ) -> AsyncIterator[tuple[tuple[RealtimeEvent, ...], asyncio.Queue[RealtimeEvent]]]:
        """Subscribe atomically and return deduplicated missed replay events > Last-Event-ID."""
        min_seq = self._parse_last_event_seq(last_event_id)
        queue: asyncio.Queue[RealtimeEvent] = asyncio.Queue(maxsize=200)
        async with self._lock:
            self._next_sub_id += 1
            sub_id = self._next_sub_id
            self._subscribers[sub_id] = _Subscriber(actor=actor, queue=queue)
            replay = tuple(
                ev
                for ev in self._history
                if ev.sequence > min_seq and actor_can_receive_event(actor, ev)
            )
        try:
            yield replay, queue
        finally:
            async with self._lock:
                self._subscribers.pop(sub_id, None)
