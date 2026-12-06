"""Privacy-safe multilingual notification template renderer across all grievance events."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.security import mask_identifier
from app.models.enums import Language, NotificationEventType


@dataclass(frozen=True, slots=True)
class RenderedNotification:
    """Rendered subject, privacy-aware body, and approved template identifier."""

    template_key: str
    subject: str
    body: str
    is_sensitive_redacted: bool
    whatsapp_template_name: str
    whatsapp_params: tuple[str, ...]


_EVENT_TITLES: dict[NotificationEventType, dict[Language, str]] = {
    NotificationEventType.COMPLAINT_REGISTERED: {
        Language.EN: "Grievance Registered",
        Language.HI: "शिकायत दर्ज हुई",
        Language.MR: "तक्रार नोंदवली गेली",
    },
    NotificationEventType.COMPLAINT_ASSIGNED: {
        Language.EN: "Grievance Assigned to Department",
        Language.HI: "शिकायत विभाग को सौंपी गई",
        Language.MR: "तक्रार विभागाकडे सोपवली",
    },
    NotificationEventType.STATUS_CHANGED: {
        Language.EN: "Grievance Status Updated",
        Language.HI: "शिकायत स्थिति अपडेट हुई",
        Language.MR: "तक्रारीची स्थिती अद्यतनित झाली",
    },
    NotificationEventType.CLARIFICATION_REQUESTED: {
        Language.EN: "Additional Information Requested",
        Language.HI: "अतिरिक्त जानकारी का अनुरोध",
        Language.MR: "अतिरिक्त माहितीची विनंती",
    },
    NotificationEventType.CLARIFICATION_RECEIVED: {
        Language.EN: "Citizen Clarification Received",
        Language.HI: "नागरिक स्पष्टीकरण प्राप्त हुआ",
        Language.MR: "नागरिकाचे स्पष्टीकरण प्राप्त झाले",
    },
    NotificationEventType.SLA_WARNING: {
        Language.EN: "SLA Deadline Warning",
        Language.HI: "SLA समय-सीमा चेतावनी",
        Language.MR: "SLA मुदत इशारा",
    },
    NotificationEventType.ESCALATION: {
        Language.EN: "Escalation Notice",
        Language.HI: "उच्च-स्तरीय समीक्षा सूचना",
        Language.MR: "वरिष्ठ पुनरावलोकन सूचना",
    },
    NotificationEventType.RESOLUTION_PROPOSED: {
        Language.EN: "Resolution Proposed — Confirmation Requested",
        Language.HI: "समाधान प्रस्तावित — पुष्टि आवश्यक",
        Language.MR: "निराकरण प्रस्तावित — पुष्टी आवश्यक",
    },
    NotificationEventType.RESOLUTION_CONFIRMED: {
        Language.EN: "Resolution Confirmed",
        Language.HI: "समाधान की पुष्टि हुई",
        Language.MR: "निराकरणाची पुष्टी झाली",
    },
    NotificationEventType.RESOLUTION_DISPUTED: {
        Language.EN: "Resolution Disputed",
        Language.HI: "समाधान पर आपत्ति दर्ज",
        Language.MR: "निराकरणावर आक्षेप नोंदवला",
    },
    NotificationEventType.COMPLAINT_REOPENED: {
        Language.EN: "Grievance Reopened for Review",
        Language.HI: "शिकायत पुनः समीक्षा के लिए खोली गई",
        Language.MR: "तक्रार पुनर्तपासणीसाठी पुन्हा उघडली",
    },
}


def render_notification_template(
    *,
    event_type: NotificationEventType,
    language: Language,
    complaint_id: str | None,
    status_label: str | None = None,
    detail_summary: str | None = None,
    department_code: str | None = None,
    is_sensitive: bool = False,
) -> RenderedNotification:
    """Render privacy-safe notification text masking sensitive details strictly."""
    title = _EVENT_TITLES[event_type][language]
    ref_label = complaint_id or "System Notice"
    status_fragment = status_label or "updated"

    if is_sensitive:
        # Strict sensitivity guard: never echo raw descriptions, categories,
        # locations, or personal references across external or in-app messages.
        body = {
            Language.EN: (
                f"[{ref_label}] A protected grievance update is available "
                f"(status: {status_fragment}). Please check inside your authenticated portal."
            ),
            Language.HI: (
                f"[{ref_label}] आपकी सुरक्षित शिकायत पर नया अपडेट उपलब्ध है "
                f"(स्थिति: {status_fragment})। कृपया सुरक्षित पोर्टल पर जांचें।"
            ),
            Language.MR: (
                f"[{ref_label}] तुमच्या संरक्षित तक्रारीबाबत नवीन अद्यतन उपलब्ध आहे "
                f"(स्थिती: {status_fragment}). कृपया सुरक्षित पोर्टलवर पहा."
            ),
        }[language]
        safe_param = mask_identifier(ref_label, visible_tail=4)
        return RenderedNotification(
            template_key=f"sensitive_{event_type.value}",
            subject=f"{title} ({ref_label})",
            body=body,
            is_sensitive_redacted=True,
            whatsapp_template_name="grievance_status_update",
            whatsapp_params=(safe_param, status_fragment),
        )

    extras: list[str] = []
    if department_code:
        extras.append(f"Department: {department_code}")
    if detail_summary:
        # Cap length to prevent accidental payload bloat in messaging channels.
        cleaned_detail = " ".join(detail_summary.strip().split())[:220]
        if cleaned_detail:
            extras.append(cleaned_detail)
    extra_suffix = f" {' | '.join(extras)}" if extras else ""

    body = {
        Language.EN: f"[{ref_label}] {title} — current status: {status_fragment}.{extra_suffix}",
        Language.HI: f"[{ref_label}] {title} — वर्तमान स्थिति: {status_fragment}.{extra_suffix}",
        Language.MR: f"[{ref_label}] {title} — सध्याची स्थिती: {status_fragment}.{extra_suffix}",
    }[language]

    wa_template = (
        "grievance_registered"
        if event_type == NotificationEventType.COMPLAINT_REGISTERED
        else (
            "grievance_clarification_request"
            if event_type == NotificationEventType.CLARIFICATION_REQUESTED
            else (
                "grievance_resolution_notice"
                if event_type
                in {
                    NotificationEventType.RESOLUTION_PROPOSED,
                    NotificationEventType.RESOLUTION_CONFIRMED,
                    NotificationEventType.RESOLUTION_DISPUTED,
                }
                else "grievance_status_update"
            )
        )
    )

    return RenderedNotification(
        template_key=event_type.value,
        subject=f"{title} ({ref_label})",
        body=body,
        is_sensitive_redacted=False,
        whatsapp_template_name=wa_template,
        whatsapp_params=(ref_label, status_fragment),
    )
