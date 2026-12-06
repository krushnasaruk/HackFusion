"""Authorized operational incident grouping service preserving individual complaints."""

from __future__ import annotations

import hashlib
import logging
from uuid import UUID, uuid4

from app.core.errors import NotFoundError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.database.engine import DatabaseManager, NoOpTransactionManager, TransactionManager
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import ComplaintRepository
from app.interfaces.historical import HistoricalRepository
from app.models.audit import AuditEntry
from app.models.enums import ActorType
from app.models.historical import (
    IncidentComplaintLink,
    IncidentRecord,
    IncidentRelationshipType,
    IncidentStatus,
)
from app.models.ids import parse_complaint_id
from app.schemas.historical import (
    IncidentComplaintItem,
    IncidentComplaintListResponse,
    IncidentCreateRequest,
    IncidentLinkComplaintRequest,
    IncidentListResponse,
    IncidentResponse,
)

_inc_logger = logging.getLogger(f"{APP_LOGGER_NAME}.historical.incidents")


def _incident_lock_key(incident_id: UUID) -> int:
    digest = hashlib.sha256(f"incident:{incident_id}".encode()).digest()[:8]
    return int.from_bytes(digest, byteorder="big", signed=True)


class IncidentService:
    """Manages operational incident clusters while preserving every complaint intact."""

    def __init__(
        self,
        *,
        historical_repo: HistoricalRepository,
        complaint_repo: ComplaintRepository,
        audit_sink: AuditSink,
        clock: Clock,
        transaction_manager: TransactionManager | None = None,
    ) -> None:
        self._repo = historical_repo
        self._complaint_repo = complaint_repo
        self._audit_sink = audit_sink
        self._clock = clock
        self._tx = transaction_manager or NoOpTransactionManager()

    async def create_incident(
        self,
        payload: IncidentCreateRequest,
        *,
        actor_id: str,
        request_id: str | None = None,
    ) -> IncidentResponse:
        """Create a new incident record and optionally link an initial complaint."""
        now = self._clock.now_utc()
        inc_id = uuid4()
        inc_ref = f"INC-{now.year}-{inc_id.hex[:6].upper()}"

        first_dt = now
        last_dt = now
        initial_comp_id: str | None = None
        if payload.initial_complaint_id:
            initial_comp_id = payload.initial_complaint_id.strip().upper()
            parse_complaint_id(initial_comp_id)
            comp = await self._complaint_repo.get_by_id(initial_comp_id)
            if comp is None:
                raise NotFoundError(f"Initial complaint '{initial_comp_id}' was not found.")
            first_dt = comp.created_at
            last_dt = comp.created_at

        record = IncidentRecord(
            incident_id=inc_id,
            incident_reference=inc_ref,
            title=payload.title.strip(),
            category_code=payload.category_code.strip().lower(),
            subcategory_code=(
                payload.subcategory_code.strip().lower() if payload.subcategory_code else None
            ),
            jurisdiction=payload.jurisdiction.strip(),
            taluka=payload.taluka.strip() if payload.taluka else None,
            locality=payload.locality.strip() if payload.locality else None,
            status=IncidentStatus.OPEN,
            first_reported_at=first_dt,
            last_reported_at=last_dt,
            complaint_count=0,
            created_at=now,
            updated_at=now,
        )

        async with self._tx.transaction():
            created = await self._repo.create_incident(record)
            if initial_comp_id is not None:
                link = IncidentComplaintLink(
                    id=uuid4(),
                    incident_id=created.incident_id,
                    complaint_id=initial_comp_id,
                    relationship_type=IncidentRelationshipType.PRIMARY,
                    similarity_score=1.0,
                    similarity_signals={"source": "initial_complaint"},
                    linking_reason=payload.linking_reason.strip(),
                    linked_by_actor=actor_id,
                    linked_at=now,
                )
                await self._repo.link_complaint_to_incident(
                    link,
                    complaint_reported_at=first_dt,
                    now=now,
                )
                created = await self._repo.get_incident(created.incident_id) or created

            await self._audit_sink.record(
                AuditEntry(
                    complaint_id=initial_comp_id,
                    actor_type=ActorType.USER,
                    actor_id=actor_id,
                    action="incident_created",
                    timestamp=now,
                    component_id="incident_service",
                    reason=f"Authorized actor created incident {created.incident_reference}.",
                    request_id=request_id,
                    metadata={
                        "incident_id": str(created.incident_id),
                        "incident_reference": created.incident_reference,
                        "category_code": created.category_code,
                        "jurisdiction": created.jurisdiction,
                        "initial_complaint_id": initial_comp_id,
                    },
                )
            )
        return IncidentResponse.from_record(created)

    async def link_complaint(
        self,
        *,
        incident_id: UUID,
        payload: IncidentLinkComplaintRequest,
        actor_id: str,
        request_id: str | None = None,
    ) -> IncidentComplaintItem:
        """Explicitly link an existing complaint to an incident without altering the complaint."""
        cleaned_comp_id = payload.complaint_id.strip().upper()
        parse_complaint_id(cleaned_comp_id)
        now = self._clock.now_utc()

        comp = await self._complaint_repo.get_by_id(cleaned_comp_id)
        if comp is None:
            raise NotFoundError(f"Complaint '{cleaned_comp_id}' was not found.")

        link = IncidentComplaintLink(
            id=uuid4(),
            incident_id=incident_id,
            complaint_id=cleaned_comp_id,
            relationship_type=payload.relationship_type,
            similarity_score=payload.similarity_score,
            similarity_signals=dict(payload.similarity_signals),
            linking_reason=payload.linking_reason.strip(),
            linked_by_actor=actor_id,
            linked_at=now,
        )

        async with self._tx.transaction():
            if isinstance(self._tx, DatabaseManager):
                async with self._tx.advisory_lock(_incident_lock_key(incident_id)):
                    saved_link = await self._repo.link_complaint_to_incident(
                        link,
                        complaint_reported_at=comp.created_at,
                        now=now,
                    )
            else:
                saved_link = await self._repo.link_complaint_to_incident(
                    link,
                    complaint_reported_at=comp.created_at,
                    now=now,
                )
            await self._audit_sink.record(
                AuditEntry(
                    complaint_id=cleaned_comp_id,
                    actor_type=ActorType.USER,
                    actor_id=actor_id,
                    action="incident_complaint_linked",
                    timestamp=now,
                    component_id="incident_service",
                    reason=payload.linking_reason.strip(),
                    confidence=payload.similarity_score,
                    request_id=request_id,
                    metadata={
                        "incident_id": str(incident_id),
                        "relationship_type": payload.relationship_type.value,
                        "similarity_score": payload.similarity_score,
                    },
                )
            )
        _inc_logger.info(
            "Complaint linked to incident",
            extra={
                "context": {
                    "incident_id": str(incident_id),
                    "complaint_id": cleaned_comp_id,
                    "relationship": payload.relationship_type.value,
                }
            },
        )
        return IncidentComplaintItem.from_pair(saved_link, comp)

    async def unlink_complaint(
        self,
        *,
        incident_id: UUID,
        complaint_id: str,
        actor_id: str,
        reason: str = "Officer unlinked complaint after review.",
        request_id: str | None = None,
    ) -> None:
        """Remove complaint-to-incident association while preserving the complaint completely."""
        cleaned_comp_id = complaint_id.strip().upper()
        parse_complaint_id(cleaned_comp_id)
        now = self._clock.now_utc()

        async with self._tx.transaction():
            if isinstance(self._tx, DatabaseManager):
                async with self._tx.advisory_lock(_incident_lock_key(incident_id)):
                    removed = await self._repo.unlink_complaint_from_incident(
                        incident_id=incident_id,
                        complaint_id=cleaned_comp_id,
                        now=now,
                    )
            else:
                removed = await self._repo.unlink_complaint_from_incident(
                    incident_id=incident_id,
                    complaint_id=cleaned_comp_id,
                    now=now,
                )
            if not removed:
                raise NotFoundError(
                    f"Complaint '{cleaned_comp_id}' is not linked to incident '{incident_id}'."
                )
            await self._audit_sink.record(
                AuditEntry(
                    complaint_id=cleaned_comp_id,
                    actor_type=ActorType.USER,
                    actor_id=actor_id,
                    action="incident_complaint_unlinked",
                    timestamp=now,
                    component_id="incident_service",
                    reason=reason,
                    request_id=request_id,
                    metadata={"incident_id": str(incident_id)},
                )
            )

    async def list_incidents(
        self,
        *,
        status: IncidentStatus | None = None,
        category_code: str | None = None,
        jurisdiction: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> IncidentListResponse:
        if limit < 1 or limit > 200 or offset < 0:
            raise ValidationAppError(
                "Pagination bounds must satisfy 1 <= limit <= 200, offset >= 0."
            )
        rows = await self._repo.list_incidents(
            status=status,
            category_code=category_code,
            jurisdiction=jurisdiction,
            limit=limit + 1,
            offset=offset,
        )
        has_more = len(rows) > limit
        return IncidentListResponse(
            items=[IncidentResponse.from_record(r) for r in rows[:limit]],
            limit=limit,
            offset=offset,
            has_more=has_more,
        )

    async def get_incident(self, incident_id: UUID) -> IncidentResponse:
        rec = await self._repo.get_incident(incident_id)
        if rec is None:
            raise NotFoundError(f"Incident '{incident_id}' was not found.")
        return IncidentResponse.from_record(rec)

    async def list_incident_complaints(self, incident_id: UUID) -> IncidentComplaintListResponse:
        inc = await self._repo.get_incident(incident_id)
        if inc is None:
            raise NotFoundError(f"Incident '{incident_id}' was not found.")
        pairs = await self._repo.list_incident_complaints(incident_id)
        return IncidentComplaintListResponse(
            incident_id=incident_id,
            complaint_count=inc.complaint_count,
            items=[IncidentComplaintItem.from_pair(lnk, comp) for lnk, comp in pairs],
        )
