"""Deterministic safety and routing policy evaluator independent of LLMs or transport."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from app.core.security import mask_identifier
from app.models.master_data import (
    CategoryDepartmentMappingRecord,
    DepartmentRecord,
    GrievanceCategoryRecord,
    PolicyVersionRecord,
)
from app.policy.models import (
    DETERMINISTIC_POLICY_COMPONENT_ID,
    DepartmentCandidate,
    PolicyAction,
    PolicyDecision,
    PolicyEvaluationInput,
)


class DeterministicPolicyEngine:
    """Authoritative rule-based evaluator enforcing HackFusion's safety invariants."""

    def evaluate(
        self,
        *,
        decision_id: UUID,
        evaluation_input: PolicyEvaluationInput,
        category: GrievanceCategoryRecord | None,
        mapping_pairs: Sequence[tuple[CategoryDepartmentMappingRecord, DepartmentRecord]],
        policy_version: PolicyVersionRecord,
        now: datetime,
        ambiguous_routing: bool = False,
    ) -> PolicyDecision:
        """Evaluate grievance context against master data and active policy configuration."""
        threshold = policy_version.confidence_threshold
        confidence = evaluation_input.classification_confidence
        reasons: list[str] = []
        permitted: list[PolicyAction] = [PolicyAction.REQUEST_HUMAN_REVIEW]
        blocked: list[PolicyAction] = [PolicyAction.AUTO_REJECT_COMPLAINT]

        reasons.append(
            "automated_rejection_prohibited: Automated rejection of grievances is always "
            "blocked by backend policy."
        )

        requires_human_review = True
        identity_hiding_required = False
        sensitive = False
        auto_resolution_allowed = False
        sla_days: int | None = None
        candidates: tuple[DepartmentCandidate, ...] = ()
        selected_department: DepartmentCandidate | None = None

        # Rule 3: Missing or inactive category must fail closed to human review.
        if category is None or not category.is_active:
            blocked.extend(
                [
                    PolicyAction.AUTO_ROUTE_DEPARTMENT,
                    PolicyAction.ALLOW_AUTO_RESOLUTION,
                    PolicyAction.AUTO_CLOSE_COMPLAINT,
                ]
            )
            reason_code = (
                "category_inactive"
                if category is not None and not category.is_active
                else "category_missing_or_unknown"
            )
            reasons.append(
                f"{reason_code}: Grievance category could not be resolved to an active "
                "authoritative category; human review is mandatory and automatic routing is "
                "disabled."
            )
            return self._finalize(
                decision_id=decision_id,
                evaluation_input=evaluation_input,
                policy_version=policy_version,
                sla_days=sla_days,
                candidates=candidates,
                selected_department=selected_department,
                requires_human_review=True,
                identity_hiding_required=False,
                sensitive=False,
                auto_resolution_allowed=False,
                permitted=permitted,
                blocked=blocked,
                reasons=reasons,
                now=now,
            )

        sla_days = category.default_sla_days
        sensitive = category.is_sensitive
        identity_hiding_required = category.requires_identity_hiding

        # Rule 2: Identity-hiding restriction.
        if identity_hiding_required:
            permitted.append(PolicyAction.MASK_IDENTITY)
            reasons.append(
                "identity_hiding_enabled: Protected identifiers are masked in summaries, "
                "logs, and agent-facing payloads (RBAC-restricted institutional review still "
                "retains controlled audit traceability; absolute anonymity is not claimed)."
            )

        # Rule 5: Deterministic department routing with jurisdiction & taluka constraints.
        filtered_pairs = _filter_and_sort_departments(
            mapping_pairs=mapping_pairs,
            jurisdiction=evaluation_input.jurisdiction,
            taluka=evaluation_input.taluka,
        )
        candidates = tuple(
            DepartmentCandidate(
                department_code=dept.department_code,
                department_name=dept.department_name,
                jurisdiction=dept.jurisdiction,
                taluka=dept.taluka,
                default_assignee=mapping.default_assignee,
                priority=mapping.priority,
                is_primary=mapping.is_primary,
            )
            for mapping, dept in filtered_pairs
        )

        routing_ambiguous = bool(candidates) and (
            ambiguous_routing or _has_ambiguous_department_mapping(filtered_pairs)
        )

        if candidates and not routing_ambiguous:
            selected_department = candidates[0]
            permitted.extend([PolicyAction.ROUTE_TO_DEPARTMENT, PolicyAction.APPLY_SLA])
            if selected_department.is_primary:
                reasons.append(
                    f"department_routed_primary: Selected primary mapped department "
                    f"'{selected_department.department_code}' deterministically."
                )
            else:
                reasons.append(
                    f"department_routed_priority: Selected highest-priority matching department "
                    f"'{selected_department.department_code}'."
                )
        elif routing_ambiguous:
            selected_department = None
            blocked.append(PolicyAction.AUTO_ROUTE_DEPARTMENT)
            reasons.append(
                "ambiguous_department_mapping: Multiple competing department mappings match this "
                "category or subcategory; automatic routing and auto-resolution are disabled "
                "pending human review."
            )
        else:
            blocked.append(PolicyAction.AUTO_ROUTE_DEPARTMENT)
            if evaluation_input.jurisdiction or evaluation_input.taluka:
                reasons.append(
                    "no_matching_department_for_scope: No active mapped department matches "
                    "the requested jurisdiction/taluka constraints; human review required."
                )
            else:
                reasons.append(
                    "no_department_mapping: Category has no active department mapping; "
                    "human review required without fabricating a department."
                )

        # Rule 1 & Rule 7: Sensitive check overrides any permissive automation flags.
        human_review_reasons: list[str] = []
        if sensitive:
            human_review_reasons.append(
                "sensitive_category_human_review: Category is marked sensitive; human "
                "review is mandatory and automated closure/resolution are strictly forbidden."
            )

        if category.requires_human_review:
            human_review_reasons.append(
                "category_requires_human_review: Authoritative category configuration mandates "
                "human review."
            )

        if routing_ambiguous:
            human_review_reasons.append(
                "ambiguous_mapping_human_review: Ambiguous category or department mapping "
                "mandates human review."
            )
        elif selected_department is None:
            human_review_reasons.append(
                "routing_unresolved_human_review: Missing valid department mapping mandates "
                "human review."
            )

        # Rule 4: Confidence threshold gate (missing confidence never counts as high confidence).
        if confidence is None:
            human_review_reasons.append(
                "confidence_missing: No classification confidence score was supplied; "
                "human review is required and automation is disabled."
            )
        elif confidence < threshold:
            human_review_reasons.append(
                f"confidence_below_threshold: Classification confidence {confidence:.4f} is "
                f"below required policy threshold {threshold:.4f}; human review is required."
            )

        if not category.auto_resolution_allowed:
            human_review_reasons.append(
                "category_disables_auto_resolution: Authoritative category does not permit "
                "automated resolution."
            )

        if (
            human_review_reasons
            or sensitive
            or not category.auto_resolution_allowed
            or selected_department is None
            or confidence is None
        ):
            requires_human_review = True
            auto_resolution_allowed = False
            blocked.extend([PolicyAction.ALLOW_AUTO_RESOLUTION, PolicyAction.AUTO_CLOSE_COMPLAINT])
            reasons.extend(human_review_reasons)
        else:
            requires_human_review = False
            auto_resolution_allowed = True
            permitted.extend(
                [PolicyAction.ALLOW_AUTO_RESOLUTION, PolicyAction.AUTO_CLOSE_COMPLAINT]
            )
            reasons.append(
                f"routine_policy_gates_passed: Non-sensitive category permits automation, "
                f"valid primary department '{selected_department.department_code}' matched, and "
                f"confidence {confidence:.4f} meets threshold {threshold:.4f}."
            )

        return self._finalize(
            decision_id=decision_id,
            evaluation_input=evaluation_input,
            policy_version=policy_version,
            sla_days=sla_days,
            candidates=candidates,
            selected_department=selected_department,
            requires_human_review=requires_human_review,
            identity_hiding_required=identity_hiding_required,
            sensitive=sensitive,
            auto_resolution_allowed=auto_resolution_allowed,
            permitted=permitted,
            blocked=blocked,
            reasons=reasons,
            now=now,
        )

    def _finalize(
        self,
        *,
        decision_id: UUID,
        evaluation_input: PolicyEvaluationInput,
        policy_version: PolicyVersionRecord,
        sla_days: int | None,
        candidates: tuple[DepartmentCandidate, ...],
        selected_department: DepartmentCandidate | None,
        requires_human_review: bool,
        identity_hiding_required: bool,
        sensitive: bool,
        auto_resolution_allowed: bool,
        permitted: list[PolicyAction],
        blocked: list[PolicyAction],
        reasons: list[str],
        now: datetime,
    ) -> PolicyDecision:
        dedup_permitted = tuple(dict.fromkeys(permitted))
        dedup_blocked = tuple(dict.fromkeys(blocked))
        masked_ref: str | None = None
        if evaluation_input.protected_identity_ref is not None:
            masked_ref = (
                mask_identifier(evaluation_input.protected_identity_ref, visible_tail=2)
                if identity_hiding_required
                else mask_identifier(evaluation_input.protected_identity_ref, visible_tail=4)
            )
        return PolicyDecision(
            decision_id=decision_id,
            complaint_id=evaluation_input.complaint_id,
            policy_version=policy_version.version,
            category_code=(
                evaluation_input.category_code.strip().lower()
                if evaluation_input.category_code
                else None
            ),
            subcategory_code=(
                evaluation_input.subcategory_code.strip().lower()
                if evaluation_input.subcategory_code
                else None
            ),
            jurisdiction=evaluation_input.jurisdiction,
            taluka=evaluation_input.taluka,
            confidence_input=evaluation_input.classification_confidence,
            confidence_threshold=policy_version.confidence_threshold,
            sla_days=sla_days,
            department_candidates=candidates,
            selected_department=selected_department,
            requires_human_review=requires_human_review,
            identity_hiding_required=identity_hiding_required,
            sensitive=sensitive,
            auto_resolution_allowed=auto_resolution_allowed,
            permitted_actions=dedup_permitted,
            blocked_actions=dedup_blocked,
            decision_reasons=tuple(dict.fromkeys(reasons)),
            identity_protection_applied=identity_hiding_required,
            protected_identity_preview=masked_ref,
            requested_by_actor_id=evaluation_input.requested_by_actor_id,
            requested_by_actor_type=evaluation_input.requested_by_actor_type,
            requested_by_component_id=evaluation_input.requested_by_component_id,
            evaluated_by_component=DETERMINISTIC_POLICY_COMPONENT_ID,
            created_at=now,
        )


def _filter_and_sort_departments(
    *,
    mapping_pairs: Sequence[tuple[CategoryDepartmentMappingRecord, DepartmentRecord]],
    jurisdiction: str | None,
    taluka: str | None,
) -> list[tuple[CategoryDepartmentMappingRecord, DepartmentRecord]]:
    jur_norm = jurisdiction.strip().lower() if jurisdiction and jurisdiction.strip() else None
    tal_norm = taluka.strip().lower() if taluka and taluka.strip() else None

    eligible: list[tuple[CategoryDepartmentMappingRecord, DepartmentRecord]] = []
    for mapping, dept in mapping_pairs:
        if not mapping.is_active or not dept.is_active:
            continue
        if jur_norm is not None and dept.jurisdiction.strip().lower() != jur_norm:
            continue
        if (
            tal_norm is not None
            and dept.taluka is not None
            and dept.taluka.strip().lower() != tal_norm
        ):
            continue
        eligible.append((mapping, dept))

    eligible.sort(
        key=lambda item: (
            not item[0].is_primary,
            item[0].priority,
            item[1].department_code,
        )
    )
    return eligible


def _has_ambiguous_department_mapping(
    filtered_pairs: Sequence[tuple[CategoryDepartmentMappingRecord, DepartmentRecord]],
) -> bool:
    """Return True when competing mappings tie without a unique primary or priority winner."""
    if len(filtered_pairs) <= 1:
        return False
    primary_count = sum(1 for mapping, _ in filtered_pairs if mapping.is_primary)
    if primary_count > 1:
        return True
    if primary_count == 1:
        return False
    top_priority = filtered_pairs[0][0].priority
    return sum(1 for mapping, _ in filtered_pairs if mapping.priority == top_priority) > 1
