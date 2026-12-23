"""SSRF-guarded outbound department webhook dispatcher with idempotency and bounded retries."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, desc, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.database.engine import DatabaseManager
from app.database.tables import department_webhook_deliveries_table
from app.interfaces.clock import Clock
from app.interfaces.master_data import MasterDataRepository
from app.models.enums import WebhookDispatchStatus
from app.models.observability import TelemetryEventRecord
from app.services.observability_service import ObservabilityService

_webhook_logger = logging.getLogger(f"{APP_LOGGER_NAME}.department_webhooks")

WebhookTransportCallable = Callable[
    [str, dict[str, Any], dict[str, str], float],
    Awaitable[int],
]
DnsResolverCallable = Callable[[str, int], Sequence[str]]


class WebhookDestinationError(ValidationAppError):
    """Raised when an outbound department webhook URL fails SSRF validation."""

    def __init__(self, message: str, *, code: str = "ssrf_blocked") -> None:
        super().__init__(message, code=code)


def _default_dns_resolve(hostname: str, port: int) -> tuple[str, ...]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for item in infos:
        sockaddr = item[4]
        if sockaddr and isinstance(sockaddr[0], str):
            ips.append(sockaddr[0])
    return tuple(dict.fromkeys(ips))


def _is_forbidden_ip(
    ip_text: str,
    *,
    allow_test_local: bool,
) -> bool:
    addr = ipaddress.ip_address(ip_text)
    if addr.is_multicast or addr.is_unspecified or addr.is_link_local:
        return True
    if allow_test_local and addr.is_loopback:
        return False
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_reserved
        or not addr.is_global
    )


def validate_webhook_destination(
    url: str,
    *,
    allow_test_local: bool = False,
    dns_resolver: DnsResolverCallable | None = None,
) -> str:
    """Validate scheme, host, and resolved IP addresses against SSRF/DNS-rebinding."""
    raw = url.strip()
    if not raw:
        raise WebhookDestinationError("Webhook destination URL cannot be empty.")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if allow_test_local:
        if scheme not in {"http", "https"}:
            raise WebhookDestinationError("Webhook URL must use http or https in test mode.")
    elif scheme != "https":
        raise WebhookDestinationError("Webhook URL must use https.")

    if parsed.username or parsed.password:
        raise WebhookDestinationError("Webhook URL must not embed credentials.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise WebhookDestinationError("Webhook URL must include a valid hostname.")

    if not allow_test_local and hostname in {"localhost", "localhost.localdomain"}:
        raise WebhookDestinationError("Localhost webhook destinations are prohibited.")

    port = parsed.port or (443 if scheme == "https" else 80)

    # Check literal IP hostnames directly first.
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        resolver = dns_resolver if dns_resolver is not None else _default_dns_resolve
        try:
            resolved_ips = tuple(resolver(hostname, port))
        except OSError as exc:
            raise WebhookDestinationError(
                f"Unable to resolve webhook hostname '{hostname}'.",
                code="webhook_dns_resolution_failed",
            ) from exc
        if not resolved_ips:
            raise WebhookDestinationError(
                f"Webhook hostname '{hostname}' returned no IP addresses.",
                code="webhook_dns_resolution_failed",
            ) from None
    else:
        resolved_ips = (hostname,)

    for ip_text in resolved_ips:
        if _is_forbidden_ip(ip_text, allow_test_local=allow_test_local):
            raise WebhookDestinationError(
                f"Webhook destination resolved to prohibited address '{ip_text}'.",
            )
    return raw


class DepartmentWebhookDeliveryRecord(BaseModel):
    """Persisted outbound department webhook delivery state."""

    model_config = ConfigDict(extra="forbid")

    delivery_id: UUID = Field(default_factory=uuid4)
    complaint_id: str = Field(min_length=1, max_length=16)
    department_code: str = Field(min_length=1, max_length=64)
    event_type: str = Field(min_length=1, max_length=64)
    endpoint_url: str = Field(min_length=1, max_length=255)
    delivery_status: WebhookDispatchStatus = WebhookDispatchStatus.PENDING
    attempt_count: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=3, ge=1)
    next_retry_at: datetime | None = None
    http_status: int | None = None
    error_code: str | None = Field(default=None, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=160)
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
    delivered_at: datetime | None = None


class DepartmentWebhookDeliveryRepository(Protocol):
    """Storage abstraction for outbound department webhook deliveries."""

    async def create_or_get(
        self,
        record: DepartmentWebhookDeliveryRecord,
    ) -> tuple[DepartmentWebhookDeliveryRecord, bool]: ...

    async def update_delivery(
        self,
        record: DepartmentWebhookDeliveryRecord,
    ) -> DepartmentWebhookDeliveryRecord: ...

    async def list_due_retries(
        self,
        *,
        now: datetime,
        limit: int = 50,
    ) -> tuple[DepartmentWebhookDeliveryRecord, ...]: ...

    async def list_for_complaint(
        self,
        complaint_id: str,
    ) -> tuple[DepartmentWebhookDeliveryRecord, ...]: ...


class InMemoryDepartmentWebhookDeliveryRepository:
    """Thread/async-safe in-memory store for outbound webhook deliveries."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._by_id: dict[UUID, DepartmentWebhookDeliveryRecord] = {}
        self._id_by_key: dict[str, UUID] = {}

    async def create_or_get(
        self,
        record: DepartmentWebhookDeliveryRecord,
    ) -> tuple[DepartmentWebhookDeliveryRecord, bool]:
        async with self._lock:
            existing_id = self._id_by_key.get(record.idempotency_key)
            if existing_id is not None:
                return self._by_id[existing_id], False
            self._by_id[record.delivery_id] = record
            self._id_by_key[record.idempotency_key] = record.delivery_id
            return record, True

    async def update_delivery(
        self,
        record: DepartmentWebhookDeliveryRecord,
    ) -> DepartmentWebhookDeliveryRecord:
        async with self._lock:
            self._by_id[record.delivery_id] = record
            return record

    async def list_due_retries(
        self,
        *,
        now: datetime,
        limit: int = 50,
    ) -> tuple[DepartmentWebhookDeliveryRecord, ...]:
        now_utc = now.astimezone(UTC)
        async with self._lock:
            due = [
                rec
                for rec in self._by_id.values()
                if rec.delivery_status == WebhookDispatchStatus.RETRY_SCHEDULED
                and (rec.next_retry_at is None or rec.next_retry_at <= now_utc)
            ]
        due.sort(key=lambda item: item.next_retry_at or item.created_at)
        return tuple(due[:limit])

    async def list_for_complaint(
        self,
        complaint_id: str,
    ) -> tuple[DepartmentWebhookDeliveryRecord, ...]:
        async with self._lock:
            matches = [
                rec for rec in self._by_id.values() if rec.complaint_id == complaint_id
            ]
        matches.sort(key=lambda item: item.created_at, reverse=True)
        return tuple(matches)


def _row_to_delivery(row: Any) -> DepartmentWebhookDeliveryRecord:
    return DepartmentWebhookDeliveryRecord(
        delivery_id=row["delivery_id"],
        complaint_id=row["complaint_id"],
        department_code=row["department_code"],
        event_type=row["event_type"],
        endpoint_url=row["endpoint_url"],
        delivery_status=WebhookDispatchStatus(row["delivery_status"]),
        attempt_count=int(row["attempt_count"]),
        max_attempts=int(row["max_attempts"]),
        next_retry_at=row["next_retry_at"],
        http_status=row["http_status"],
        error_code=row["error_code"],
        idempotency_key=row["idempotency_key"],
        payload=dict(row["payload"] or {}),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        delivered_at=row["delivered_at"],
    )


class PostgreSQLDepartmentWebhookDeliveryRepository:
    """PostgreSQL adapter for department_webhook_deliveries."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def create_or_get(
        self,
        record: DepartmentWebhookDeliveryRecord,
    ) -> tuple[DepartmentWebhookDeliveryRecord, bool]:
        stmt = (
            pg_insert(department_webhook_deliveries_table)
            .values(
                delivery_id=record.delivery_id,
                complaint_id=record.complaint_id,
                department_code=record.department_code,
                event_type=record.event_type,
                endpoint_url=record.endpoint_url,
                delivery_status=record.delivery_status.value,
                attempt_count=record.attempt_count,
                max_attempts=record.max_attempts,
                next_retry_at=record.next_retry_at,
                http_status=record.http_status,
                error_code=record.error_code,
                idempotency_key=record.idempotency_key,
                payload=record.payload,
                created_at=record.created_at,
                updated_at=record.updated_at,
                delivered_at=record.delivered_at,
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
            .returning(*department_webhook_deliveries_table.c)
        )
        async with self._db.session_scope() as (session, _):
            result = await session.execute(stmt)
            inserted = result.mappings().first()
            if inserted is not None:
                return _row_to_delivery(inserted), True
            existing_stmt = select(department_webhook_deliveries_table).where(
                department_webhook_deliveries_table.c.idempotency_key == record.idempotency_key
            )
            existing_row = (await session.execute(existing_stmt)).mappings().one()
            return _row_to_delivery(existing_row), False

    async def update_delivery(
        self,
        record: DepartmentWebhookDeliveryRecord,
    ) -> DepartmentWebhookDeliveryRecord:
        stmt = (
            update(department_webhook_deliveries_table)
            .where(department_webhook_deliveries_table.c.delivery_id == record.delivery_id)
            .values(
                delivery_status=record.delivery_status.value,
                attempt_count=record.attempt_count,
                next_retry_at=record.next_retry_at,
                http_status=record.http_status,
                error_code=record.error_code,
                updated_at=record.updated_at,
                delivered_at=record.delivered_at,
            )
            .returning(*department_webhook_deliveries_table.c)
        )
        async with self._db.session_scope() as (session, _):
            row = (await session.execute(stmt)).mappings().one()
            return _row_to_delivery(row)

    async def list_due_retries(
        self,
        *,
        now: datetime,
        limit: int = 50,
    ) -> tuple[DepartmentWebhookDeliveryRecord, ...]:
        now_utc = now.astimezone(UTC)
        stmt = (
            select(department_webhook_deliveries_table)
            .where(
                and_(
                    department_webhook_deliveries_table.c.delivery_status
                    == WebhookDispatchStatus.RETRY_SCHEDULED.value,
                    or_(
                        department_webhook_deliveries_table.c.next_retry_at.is_(None),
                        department_webhook_deliveries_table.c.next_retry_at <= now_utc,
                    ),
                )
            )
            .order_by(department_webhook_deliveries_table.c.next_retry_at.asc())
            .limit(limit)
        )
        async with self._db.session_scope() as (session, _):
            rows = (await session.execute(stmt)).mappings().all()
        return tuple(_row_to_delivery(row) for row in rows)

    async def list_for_complaint(
        self,
        complaint_id: str,
    ) -> tuple[DepartmentWebhookDeliveryRecord, ...]:
        stmt = (
            select(department_webhook_deliveries_table)
            .where(department_webhook_deliveries_table.c.complaint_id == complaint_id)
            .order_by(desc(department_webhook_deliveries_table.c.created_at))
        )
        async with self._db.session_scope() as (session, _):
            rows = (await session.execute(stmt)).mappings().all()
        return tuple(_row_to_delivery(row) for row in rows)


async def _default_httpx_transport(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_seconds: float,
) -> int:
    async with httpx.AsyncClient(
        timeout=timeout_seconds,
        follow_redirects=False,
    ) as client:
        response = await client.post(url, json=payload, headers=headers)
        return response.status_code


class DepartmentWebhookDispatcher:
    """Executes SSRF-safe outbound department webhook calls with bounded retries."""

    def __init__(
        self,
        *,
        delivery_repo: DepartmentWebhookDeliveryRepository,
        master_repo: MasterDataRepository,
        clock: Clock,
        settings: Settings,
        observability_service: ObservabilityService | None = None,
        transport: WebhookTransportCallable | None = None,
        dns_resolver: DnsResolverCallable | None = None,
    ) -> None:
        self._delivery_repo = delivery_repo
        self._master_repo = master_repo
        self._clock = clock
        self._settings = settings
        self._observability = observability_service
        self._transport = transport if transport is not None else _default_httpx_transport
        self._dns_resolver = dns_resolver

    async def dispatch_complaint_event(
        self,
        *,
        complaint_id: str,
        department_code: str | None,
        event_type: str,
        complaint_status: str,
        idempotency_key: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> DepartmentWebhookDeliveryRecord | None:
        """Create and attempt an idempotent non-sensitive department webhook delivery."""
        if not self._settings.department_webhook_enabled or not department_code:
            return None
        department = await self._master_repo.get_department(department_code)
        if department is None or not department.mock_webhook_endpoint:
            return None
        endpoint_url = department.mock_webhook_endpoint.strip()
        if not endpoint_url:
            return None

        now = self._clock.now_utc()
        event_id = uuid4()
        key = idempotency_key or (
            f"deptwh:{complaint_id}:{department.department_code}:{event_type}:{complaint_status}"
        )
        safe_metadata: dict[str, Any] = {}
        if metadata:
            for mkey, mval in metadata.items():
                if mkey in {"category_code", "urgency", "assigned_officer_id", "escalation_level"}:
                    safe_metadata[mkey] = mval
        payload: dict[str, Any] = {
            "event_id": str(event_id),
            "complaint_id": complaint_id,
            "event_type": event_type,
            "department_code": department.department_code,
            "status": complaint_status,
            "timestamp": now.isoformat(),
            "metadata": safe_metadata,
        }
        record = DepartmentWebhookDeliveryRecord(
            delivery_id=event_id,
            complaint_id=complaint_id,
            department_code=department.department_code,
            event_type=event_type,
            endpoint_url=endpoint_url,
            delivery_status=WebhookDispatchStatus.PENDING,
            attempt_count=0,
            max_attempts=self._settings.department_webhook_max_retries,
            idempotency_key=key,
            payload=payload,
            created_at=now,
            updated_at=now,
        )
        persisted, created = await self._delivery_repo.create_or_get(record)
        if not created:
            return persisted
        return await self._attempt_delivery(persisted)

    async def retry_due_deliveries(self, *, limit: int = 50) -> int:
        """Sweep retry_scheduled deliveries whose backoff window has elapsed."""
        if not self._settings.department_webhook_enabled:
            return 0
        now = self._clock.now_utc()
        due = await self._delivery_repo.list_due_retries(now=now, limit=limit)
        attempted = 0
        for record in due:
            await self._attempt_delivery(record)
            attempted += 1
        return attempted

    async def _attempt_delivery(
        self,
        record: DepartmentWebhookDeliveryRecord,
    ) -> DepartmentWebhookDeliveryRecord:
        started_at = self._clock.now_utc()
        attempt = record.attempt_count + 1
        allow_test_local = (
            self._settings.department_webhook_allow_test_local
            and not self._settings.is_production
        )
        http_status: int | None = None
        error_code: str | None = None
        next_status: WebhookDispatchStatus
        next_retry_at: datetime | None = None
        delivered_at: datetime | None = None

        try:
            validated_url = validate_webhook_destination(
                record.endpoint_url,
                allow_test_local=allow_test_local,
                dns_resolver=self._dns_resolver,
            )
            headers = {
                "Content-Type": "application/json",
                "X-HackFusion-Event-Id": str(record.delivery_id),
                "X-HackFusion-Event-Type": record.event_type,
                "X-HackFusion-Idempotency-Key": record.idempotency_key,
            }
            http_status = await self._transport(
                validated_url,
                record.payload,
                headers,
                self._settings.department_webhook_timeout_seconds,
            )
            if 200 <= http_status < 300:
                next_status = WebhookDispatchStatus.DELIVERED
                delivered_at = self._clock.now_utc()
            else:
                error_code = f"http_{http_status}"
                if attempt < record.max_attempts:
                    backoff_seconds = min(300, 2**attempt)
                    next_status = WebhookDispatchStatus.RETRY_SCHEDULED
                    next_retry_at = self._clock.now_utc() + timedelta(seconds=backoff_seconds)
                else:
                    next_status = WebhookDispatchStatus.FAILED
        except WebhookDestinationError as exc:
            error_code = exc.code
            next_status = WebhookDispatchStatus.FAILED
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            error_code = type(exc).__name__[:64]
            if attempt < record.max_attempts:
                backoff_seconds = min(300, 2**attempt)
                next_status = WebhookDispatchStatus.RETRY_SCHEDULED
                next_retry_at = self._clock.now_utc() + timedelta(seconds=backoff_seconds)
            else:
                next_status = WebhookDispatchStatus.FAILED

        completed_at = self._clock.now_utc()
        updated = record.model_copy(
            update={
                "delivery_status": next_status,
                "attempt_count": attempt,
                "next_retry_at": next_retry_at,
                "http_status": http_status,
                "error_code": error_code,
                "updated_at": completed_at,
                "delivered_at": delivered_at,
            }
        )
        saved = await self._delivery_repo.update_delivery(updated)
        await self._emit_telemetry(saved, started_at=started_at, completed_at=completed_at)
        return saved

    async def _emit_telemetry(
        self,
        record: DepartmentWebhookDeliveryRecord,
        *,
        started_at: datetime,
        completed_at: datetime,
    ) -> None:
        if self._observability is None:
            return
        latency_ms = float(max(0, int((completed_at - started_at).total_seconds() * 1000)))
        obs_status = (
            "completed"
            if record.delivery_status == WebhookDispatchStatus.DELIVERED
            else ("failed" if record.delivery_status == WebhookDispatchStatus.FAILED else "started")
        )
        await self._observability.record_spans(
            [
                TelemetryEventRecord(
                    execution_id=f"deptwh-{record.delivery_id}",
                    complaint_id=record.complaint_id,
                    span_id=f"deptwh-{record.delivery_id}:attempt-{record.attempt_count}",
                    component_id="department_webhook_dispatcher",
                    component_type="notification",
                    event_type=f"department_webhook.{record.event_type}",
                    status=obs_status,
                    provider_name="httpx",
                    started_at=started_at,
                    completed_at=completed_at,
                    created_at=completed_at,
                    latency_ms=latency_ms,
                    input_summary={
                        "department_code": record.department_code,
                        "event_type": record.event_type,
                        "attempt": record.attempt_count,
                    },
                    output_summary={
                        "delivery_status": record.delivery_status.value,
                        "http_status": record.http_status,
                    },
                    error_code=record.error_code,
                )
            ]
        )
