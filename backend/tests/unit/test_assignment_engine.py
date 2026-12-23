"""Unit tests for deterministic routing, officer load-balancing, RBAC, and concurrency."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.channels.intake_service import UnifiedChannelIntakeService
from app.core.config import Settings
from app.core.errors import AuthorizationError, ConflictError, ValidationAppError
from app.core.security import ActorContext
from app.models.assignment import DepartmentOfficerRecord
from app.models.enums import (
    AssignmentSource,
    Channel,
    ComplaintStatus,
    Language,
    NotificationChannel,
    NotificationEventType,
    Role,
    RoutingStatus,
    UrgencyLevel,
)
from app.schemas.master_data import MasterDataImportRequest
from app.services.assignment_service import parse_officers_csv
from tests.conftest import FixedClock, make_test_container

ROOT_DIR = Path(__file__).resolve().parents[3]


async def _seed_department_and_mapping(
    container,
    *,
    dept_code: str = "synth_academic_affairs",
    dept_name: str = "[SYNTHETIC] Academic Affairs",
    category_code: str = "academic_support",
    category_name: str = "Academic & Classes",
    subcategory_code: str | None = None,
    dept_active: bool = True,
    sensitive: bool = False,
    requires_human_review: bool = False,
    auto_resolution_allowed: bool = False,
    default_assignee: str | None = None,
) -> None:
    sub_code = subcategory_code or ""
    sub_name = "Subcategory" if subcategory_code else ""
    summary = await container.master_data_service.validate_or_import(
        MasterDataImportRequest(
            source_version="test-v1",
            departments_csv="\n".join(
                [
                    "department_code,department_name,jurisdiction,taluka,description,is_active",
                    f"{dept_code},{dept_name},Synthetic Campus Zone,Taluka Alpha,"
                    f"Synthetic unit test department,{str(dept_active).lower()}",
                ]
            ),
            categories_csv="\n".join(
                [
                    "category_code,category_name,subcategory_code,subcategory_name,"
                    "department_code,is_sensitive,requires_identity_hiding,"
                    "requires_human_review,auto_resolution_allowed,default_sla_days,is_active",
                    f"{category_code},{category_name},{sub_code},{sub_name},{dept_code},"
                    f"{str(sensitive).lower()},{str(sensitive).lower()},"
                    f"{str(requires_human_review).lower()},"
                    f"{str(auto_resolution_allowed).lower()},3,true",
                ]
            ),
            mappings_csv="\n".join(
                [
                    "category_code,department_code,priority,is_primary,is_active,default_assignee",
                    f"{category_code},{dept_code},1,true,true,{default_assignee or ''}",
                ]
            ),
        ),
        actor_id="admin-seed",
    )
    assert summary.valid is True


async def _add_officer(
    container,
    *,
    officer_id: str,
    department_code: str,
    display_name: str | None = None,
    jurisdiction: str | None = "Synthetic Campus Zone",
    taluka: str | None = "Taluka Alpha",
    specializations: tuple[str, ...] = (),
    is_supervisor: bool = False,
    is_active: bool = True,
    is_available: bool = True,
    max_active_workload: int = 5,
) -> DepartmentOfficerRecord:
    now = container.clock.now_utc()
    rec = DepartmentOfficerRecord(
        officer_id=officer_id,
        display_name=display_name or officer_id,
        department_code=department_code,
        jurisdiction=jurisdiction,
        taluka=taluka,
        category_specializations=specializations,
        is_supervisor=is_supervisor,
        is_active=is_active,
        is_available=is_available,
        max_active_workload=max_active_workload,
        source_version="synthetic-test-v1",
        created_at=now,
        updated_at=now,
    )
    stored = await container.assignment_repository.upsert_officers((rec,))
    return stored[0]


def _staff_actor(
    *,
    actor_id: str,
    role: Role,
    department_code: str | None = None,
) -> ActorContext:
    return ActorContext(
        actor_id=actor_id,
        role=role,
        department_code=department_code,
        scopes=("complaints:read", "complaints:write"),
    )


@pytest.mark.asyncio
async def test_automatic_routing_and_least_loaded_tie_breaking() -> None:
    clock = FixedClock()
    container = make_test_container(Settings.for_testing(), clock=clock)
    await _seed_department_and_mapping(container)
    await _add_officer(
        container,
        officer_id="officer_a",
        department_code="synth_academic_affairs",
        specializations=("academic_support",),
        max_active_workload=4,
    )
    await _add_officer(
        container,
        officer_id="officer_b",
        department_code="synth_academic_affairs",
        specializations=("academic_support",),
        max_active_workload=4,
    )

    intake = UnifiedChannelIntakeService(
        complaint_service=container.complaint_service,
        clock=clock,
        settings=container.settings,
    )

    assigned_officers: list[str | None] = []
    for i in range(4):
        clock.advance(seconds=10)
        comp = await intake.submit_confirmed_complaint(
            originating_channel=Channel.WEB if i % 2 == 0 else Channel.TELEGRAM,
            channel_user_ref=f"student-{i}",
            language=Language.EN,
            category_code="academic_support",
            description=f"Exam schedule query number {i} requires department review.",
            location="Main Academic Block",
            urgency=UrgencyLevel.NORMAL,
            classification_confidence=0.95,
        )
        assert comp.assigned_department_code == "synth_academic_affairs"
        assert comp.routing_status == RoutingStatus.ASSIGNED
        assigned_officers.append(comp.assigned_officer_id)

    # First two balance strictly across officer_a and officer_b -> total 2 each.
    assert assigned_officers == ["officer_a", "officer_b", "officer_a", "officer_b"]

    workloads, dept_workloads = await container.assignment_service.get_workloads_for_staff(
        _staff_actor(actor_id="admin-1", role=Role.ADMIN)
    )
    by_id = {w.officer.officer_id: w.active_complaint_count for w in workloads}
    assert by_id == {"officer_a": 2, "officer_b": 2}
    assert dept_workloads[0].total_active_complaints == 4
    assert dept_workloads[0].available_capacity == 4
    assert dept_workloads[0].workload_imbalance_detected is False


@pytest.mark.asyncio
async def test_inactive_unavailable_jurisdiction_and_capacity_fallback() -> None:
    clock = FixedClock()
    container = make_test_container(Settings.for_testing(), clock=clock)
    await _seed_department_and_mapping(
        container,
        dept_code="synth_facilities_maint",
        category_code="facilities_maintenance",
        category_name="Facilities & Maintenance",
    )
    # Inactive, unavailable, wrong-taluka, and tight-capacity matching officers
    await _add_officer(
        container,
        officer_id="officer_inactive",
        department_code="synth_facilities_maint",
        is_active=False,
        max_active_workload=10,
    )
    await _add_officer(
        container,
        officer_id="officer_unavail",
        department_code="synth_facilities_maint",
        is_available=False,
        max_active_workload=10,
    )
    await _add_officer(
        container,
        officer_id="officer_north",
        department_code="synth_facilities_maint",
        taluka="North Wing",
        jurisdiction="North Wing",
        max_active_workload=1,
    )
    await _add_officer(
        container,
        officer_id="officer_south",
        department_code="synth_facilities_maint",
        taluka="South Wing",
        jurisdiction="South Wing",
        max_active_workload=1,
    )

    intake = UnifiedChannelIntakeService(
        complaint_service=container.complaint_service,
        clock=clock,
        settings=container.settings,
    )

    # First complaint specifically mentions South Wing -> picks officer_south despite lexical tie.
    c1 = await intake.submit_confirmed_complaint(
        originating_channel=Channel.TELEGRAM,
        channel_user_ref="tg-101",
        language=Language.EN,
        category_code="facilities_maintenance",
        description="Power outage reported in South Wing Classroom 12.",
        location="South Wing Classroom 12",
        urgency=UrgencyLevel.URGENT,
        classification_confidence=0.95,
    )
    assert c1.assigned_officer_id == "officer_south"
    assert c1.routing_status == RoutingStatus.ASSIGNED

    clock.advance(seconds=5)
    # Second complaint overflows from at-capacity officer_south to officer_north.
    c2 = await intake.submit_confirmed_complaint(
        originating_channel=Channel.WEB,
        channel_user_ref="web-102",
        language=Language.EN,
        category_code="facilities_maintenance",
        description="Lighting failure inside South Wing Corridor.",
        location="South Wing Corridor",
        urgency=UrgencyLevel.HIGH,
        classification_confidence=0.95,
    )
    assert c2.assigned_officer_id == "officer_north"
    assert c2.routing_status == RoutingStatus.ASSIGNED

    clock.advance(seconds=5)
    # All active available officers at max capacity -> AWAITING_OFFICER + supervisor notice!
    c3 = await intake.submit_confirmed_complaint(
        originating_channel=Channel.WEB,
        channel_user_ref="web-103",
        language=Language.EN,
        category_code="facilities_maintenance",
        description="Water leak near lab bench needs plumber dispatch.",
        location="Lab Block",
        urgency=UrgencyLevel.NORMAL,
        classification_confidence=0.95,
    )
    assert c3.assigned_department_code == "synth_facilities_maint"
    assert c3.assigned_officer_id is None
    assert c3.routing_status == RoutingStatus.AWAITING_OFFICER
    assert c3.routing_failure_reason == "no_eligible_officer_available"

    sup_notifs = await container.notification_repository.list_for_recipient(
        recipient_user_ref="supervisor:synth_facilities_maint",
        recipient_channel=NotificationChannel.IN_APP,
    )
    assert any(n.event_type == NotificationEventType.ESCALATION for n in sup_notifs)


@pytest.mark.asyncio
async def test_unmapped_category_or_inactive_dept_creates_pending_routing_and_recommendation() -> (
    None
):
    clock = FixedClock()
    container = make_test_container(Settings.for_testing(), clock=clock)
    # Department inactive!
    await _seed_department_and_mapping(
        container,
        dept_code="synth_hostel_dining",
        category_code="hostel_dining",
        category_name="Hostel & Dining",
        dept_active=False,
    )
    intake = UnifiedChannelIntakeService(
        complaint_service=container.complaint_service,
        clock=clock,
        settings=container.settings,
    )
    comp = await intake.submit_confirmed_complaint(
        originating_channel=Channel.WEB,
        channel_user_ref="web-unmapped-1",
        language=Language.EN,
        category_code="hostel_dining",
        description="Drinking water cooler on Hostel Floor 2 is not working.",
        location="Hostel Block A",
        urgency=UrgencyLevel.HIGH,
        classification_confidence=0.95,
    )
    assert comp.assigned_department_code is None
    assert comp.assigned_officer_id is None
    assert comp.routing_status == RoutingStatus.PENDING_ROUTING
    assert comp.routing_failure_reason is not None

    recs = await container.prediction_repository.list_recommendations()
    assert any(r.complaint_id == comp.complaint_id for r in recs)
    history = await container.assignment_repository.list_assignments_for_complaint(
        comp.complaint_id
    )
    assert len(history) == 1
    assert history[0].assignment_source == AssignmentSource.UNASSIGNED_FALLBACK
    assert history[0].routing_status == RoutingStatus.PENDING_ROUTING


@pytest.mark.asyncio
async def test_concurrent_routing_enforces_officer_capacity_without_oversubscription() -> None:
    clock = FixedClock()
    container = make_test_container(Settings.for_testing(), clock=clock)
    await _seed_department_and_mapping(container)
    await _add_officer(
        container,
        officer_id="officer_single_slot",
        department_code="synth_academic_affairs",
        max_active_workload=1,
    )

    intake = UnifiedChannelIntakeService(
        complaint_service=container.complaint_service,
        clock=clock,
        settings=container.settings,
    )

    c1, c2 = await asyncio.gather(
        intake.submit_confirmed_complaint(
            originating_channel=Channel.WEB,
            channel_user_ref="conc-1",
            language=Language.EN,
            category_code="academic_support",
            description="Concurrent academic grievance one needing slot check.",
            location="Room 1",
            urgency=UrgencyLevel.NORMAL,
            classification_confidence=0.95,
        ),
        intake.submit_confirmed_complaint(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="conc-2",
            language=Language.EN,
            category_code="academic_support",
            description="Concurrent academic grievance two needing slot check.",
            location="Room 2",
            urgency=UrgencyLevel.NORMAL,
            classification_confidence=0.95,
        ),
    )

    assigned = [c for c in (c1, c2) if c.routing_status == RoutingStatus.ASSIGNED]
    awaiting = [c for c in (c1, c2) if c.routing_status == RoutingStatus.AWAITING_OFFICER]
    assert len(assigned) == 1
    assert len(awaiting) == 1
    assert assigned[0].assigned_officer_id == "officer_single_slot"
    assert awaiting[0].assigned_officer_id is None


@pytest.mark.asyncio
async def test_manual_reassign_unassign_reclassify_and_rbac_guards() -> None:
    clock = FixedClock()
    container = make_test_container(Settings.for_testing(), clock=clock)
    await _seed_department_and_mapping(
        container,
        dept_code="synth_academic_affairs",
        category_code="academic_support",
        category_name="Academic & Classes",
    )
    await _seed_department_and_mapping(
        container,
        dept_code="synth_admin_records",
        category_code="administration_records",
        category_name="Administration & Records",
    )
    await _add_officer(
        container,
        officer_id="off_acad_1",
        department_code="synth_academic_affairs",
        max_active_workload=5,
    )
    await _add_officer(
        container,
        officer_id="off_acad_2",
        department_code="synth_academic_affairs",
        max_active_workload=5,
    )
    await _add_officer(
        container,
        officer_id="off_admin_1",
        department_code="synth_admin_records",
        max_active_workload=5,
    )

    intake = UnifiedChannelIntakeService(
        complaint_service=container.complaint_service,
        clock=clock,
        settings=container.settings,
    )
    comp = await intake.submit_confirmed_complaint(
        originating_channel=Channel.WEB,
        channel_user_ref="stu-rbac",
        language=Language.EN,
        category_code="academic_support",
        description="Official transcript verification fee receipt is wrong.",
        location="Registrar Office",
        urgency=UrgencyLevel.HIGH,
        classification_confidence=0.95,
    )
    assert comp.assigned_officer_id == "off_acad_1"

    student = _staff_actor(actor_id="stu-rbac", role=Role.STUDENT)
    other_dept_sup = _staff_actor(
        actor_id="sup-admin",
        role=Role.SUPERVISOR,
        department_code="synth_admin_records",
    )
    acad_officer_2 = _staff_actor(
        actor_id="off_acad_2",
        role=Role.OFFICER,
        department_code="synth_academic_affairs",
    )
    acad_supervisor = _staff_actor(
        actor_id="sup-acad",
        role=Role.SUPERVISOR,
        department_code="synth_academic_affairs",
    )
    admin = _staff_actor(actor_id="admin-1", role=Role.ADMIN)

    # RBAC negative assertions
    with pytest.raises(AuthorizationError):
        await container.assignment_service.manual_assign(
            student,
            complaint_id=comp.complaint_id,
            department_code="synth_academic_affairs",
            officer_id="off_acad_2",
        )
    with pytest.raises(AuthorizationError):
        await container.assignment_service.manual_assign(
            other_dept_sup,
            complaint_id=comp.complaint_id,
            department_code="synth_admin_records",
            officer_id="off_admin_1",
        )
    with pytest.raises(AuthorizationError):
        await container.assignment_service.manual_assign(
            acad_officer_2,
            complaint_id=comp.complaint_id,
            department_code="synth_academic_affairs",
            officer_id="off_acad_2",
        )
    with pytest.raises(AuthorizationError):
        await container.assignment_service.reclassify_category(
            acad_officer_2,
            complaint_id=comp.complaint_id,
            new_category_code="administration_records",
            reason="Officer should not reclassify.",
        )

    # Optimistic concurrency version conflict check
    with pytest.raises(ConflictError) as exc_info:
        await container.assignment_service.manual_assign(
            acad_supervisor,
            complaint_id=comp.complaint_id,
            department_code="synth_academic_affairs",
            officer_id="off_acad_2",
            expected_version=999,
        )
    assert exc_info.value.code == "concurrent_modification"

    # Supervisor reassigns to off_acad_2 with internal remark
    clock.advance(seconds=10)
    reassigned = await container.assignment_service.manual_assign(
        acad_supervisor,
        complaint_id=comp.complaint_id,
        department_code="synth_academic_affairs",
        officer_id="off_acad_2",
        reason="Rebalancing load across academic officers.",
        internal_remark="Prioritize before exam window.",
    )
    assert reassigned.assigned_officer_id == "off_acad_2"
    assert reassigned.status == ComplaintStatus.UNDER_REVIEW
    assert reassigned.version == comp.version + 1

    # Supervisor unassigns officer cleanly -> back to awaiting_officer
    clock.advance(seconds=10)
    unassigned = await container.assignment_service.unassign_officer(
        acad_supervisor,
        complaint_id=comp.complaint_id,
        reason="Officer moved to exam duty; awaiting reassignment.",
    )
    assert unassigned.assigned_department_code == "synth_academic_affairs"
    assert unassigned.assigned_officer_id is None
    assert unassigned.routing_status == RoutingStatus.AWAITING_OFFICER

    # Officer 2 claims unassigned complaint inside own department cleanly!
    clock.advance(seconds=5)
    claimed = await container.assignment_service.manual_assign(
        acad_officer_2,
        complaint_id=comp.complaint_id,
        department_code="synth_academic_affairs",
        officer_id="off_acad_2",
        reason="Officer claiming queue ticket.",
    )
    assert claimed.assigned_officer_id == "off_acad_2"

    # Admin reclassifies academic_support -> administration_records -> re-routes cleanly!
    clock.advance(seconds=10)
    reclassified = await container.assignment_service.reclassify_category(
        admin,
        complaint_id=comp.complaint_id,
        new_category_code="administration_records",
        reason="Transcript fee receipt belongs to Administration & Records.",
    )
    assert reclassified.complaint_id == comp.complaint_id
    assert reclassified.category_code == "administration_records"
    assert reclassified.assigned_department_code == "synth_admin_records"
    assert reclassified.assigned_officer_id == "off_admin_1"
    assert reclassified.routing_status == RoutingStatus.ASSIGNED

    history = await container.assignment_service.list_assignment_history(
        admin, complaint_id=comp.complaint_id
    )
    sources = [h.assignment_source for h in history]
    assert sources == [
        AssignmentSource.AUTOMATIC_POLICY,
        AssignmentSource.MANUAL_SUPERVISOR,
        AssignmentSource.OFFICER_UNASSIGNED,
        AssignmentSource.MANUAL_OFFICER,
        AssignmentSource.AUTOMATIC_RECLASSIFICATION,
    ]
    # Wrong department officer forbidden to assign or see
    with pytest.raises(ValidationAppError):
        await container.assignment_service.manual_assign(
            admin,
            complaint_id=comp.complaint_id,
            department_code="synth_admin_records",
            officer_id="off_acad_1",
        )


def test_synthetic_officer_csv_file_parses_cleanly() -> None:
    csv_path = ROOT_DIR / "datasets" / "department_officers.csv"
    csv_text = csv_path.read_text(encoding="utf-8")
    clock = FixedClock()
    parsed = parse_officers_csv(csv_text, now=clock.now_utc())
    assert len(parsed) >= 10
    assert all("synthetic-demo" in rec.source_version for rec in parsed)
    assert {rec.department_code for rec in parsed} == {
        "synth_academic_affairs",
        "synth_facilities_maint",
        "synth_hostel_dining",
        "synth_admin_records",
        "synth_general_triage",
    }
