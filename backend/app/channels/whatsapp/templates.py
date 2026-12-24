"""Multilingual (EN/HI/MR) templates and text prompts for WhatsApp Cloud API intake."""

from __future__ import annotations

from collections.abc import Sequence

from app.models.complaint import CategoryOption, ComplaintRecord
from app.models.enums import Language, UrgencyLevel

APPROVED_WHATSAPP_TEMPLATES: dict[str, dict[Language, str]] = {
    "grievance_status_update": {
        Language.EN: "en_US",
        Language.HI: "hi",
        Language.MR: "mr",
    },
    "grievance_registered": {
        Language.EN: "en_US",
        Language.HI: "hi",
        Language.MR: "mr",
    },
    "grievance_clarification_request": {
        Language.EN: "en_US",
        Language.HI: "hi",
        Language.MR: "mr",
    },
    "grievance_resolution_notice": {
        Language.EN: "en_US",
        Language.HI: "hi",
        Language.MR: "mr",
    },
}


def whatsapp_welcome_prompt() -> str:
    """Return multilingual WhatsApp onboarding prompt mirroring Telegram language choices."""
    return (
        "TakrarSetu - Nanded District Grievance Portal\n"
        "Submit and track district grievances via WhatsApp.\n\n"
        "Reply with a language number or name:\n"
        "1. English (en)\n"
        "2. हिन्दी (hi)\n"
        "3. मराठी (mr)\n\n"
        "Tip: Reply `triage <your message>` anytime for AI-assisted classification."
    )


def parse_language_input(raw_text: str) -> Language | None:
    """Parse explicit WhatsApp language choice cleanly."""
    cleaned = raw_text.strip().lower()
    mapping = {
        "1": Language.EN,
        "en": Language.EN,
        "english": Language.EN,
        "lang:en": Language.EN,
        "2": Language.HI,
        "hi": Language.HI,
        "hindi": Language.HI,
        "हिन्दी": Language.HI,
        "हिंदी": Language.HI,
        "lang:hi": Language.HI,
        "3": Language.MR,
        "mr": Language.MR,
        "marathi": Language.MR,
        "मराठी": Language.MR,
        "lang:mr": Language.MR,
    }
    return mapping.get(cleaned)


def format_whatsapp_category_prompt(categories: Sequence[CategoryOption], lang: Language) -> str:
    """Render numbered category selection menu for WhatsApp text or interactive selection."""
    header = {
        Language.EN: "Please select a grievance category (reply with number or code):",
        Language.HI: "कृपया शिकायत श्रेणी चुनें (संख्या या कोड भेजें):",
        Language.MR: "कृपया तक्रार श्रेणी निवडा (क्रमांक किंवा कोड पाठवा):",
    }[lang]
    lines = [header]
    for idx, opt in enumerate(categories, start=1):
        lines.append(f"{idx}. {opt.label_for(lang)} ({opt.code})")
    return "\n".join(lines)


def format_whatsapp_urgency_prompt(lang: Language) -> str:
    """Render numbered urgency prompt for WhatsApp."""
    header = {
        Language.EN: "Select urgency (reply 1-4):",
        Language.HI: "तात्कालिकता चुनें (1-4 भेजें):",
        Language.MR: "तातडीची पातळी निवडा (1-4 पाठवा):",
    }[lang]
    return f"{header}\n1. low\n2. normal\n3. high\n4. urgent"


def parse_whatsapp_urgency(raw_text: str) -> UrgencyLevel | None:
    """Parse numbered or keyword urgency choice."""
    cleaned = raw_text.strip().lower().removeprefix("urg:")
    num_map = {
        "1": UrgencyLevel.LOW,
        "2": UrgencyLevel.NORMAL,
        "3": UrgencyLevel.HIGH,
        "4": UrgencyLevel.URGENT,
    }
    if cleaned in num_map:
        return num_map[cleaned]
    try:
        return UrgencyLevel(cleaned)
    except ValueError:
        return None


def format_whatsapp_confirmation_card(
    *,
    lang: Language,
    category_label: str,
    description: str,
    location: str,
    urgency: UrgencyLevel,
    ai_summary: str | None = None,
    requires_human_review: bool = False,
) -> str:
    """Render review & confirmation prompt prior to complaint submission."""
    lines = [
        {
            Language.EN: "Please review your grievance before submission:",
            Language.HI: "सबमिट करने से पहले अपनी शिकायत की समीक्षा करें:",
            Language.MR: "सबमिट करण्यापूर्वी आपल्या तक्रारीची पडताळणी करा:",
        }[lang],
        f"- Category: {category_label}",
        f"- Location: {location}",
        f"- Urgency: {urgency.value}",
        f"- Details: {description}",
    ]
    if ai_summary:
        lines.append(f"- AI Summary: {ai_summary}")
    if requires_human_review:
        lines.append("- Note: Policy requires human review by an authorized officer.")
    lines.append(
        {
            Language.EN: "Reply CONFIRM to submit, EDIT to change details, or CANCEL to discard.",
            Language.HI: ("सबमिट करने के लिए CONFIRM, बदलने के लिए EDIT, या रद्द करने के लिए CANCEL भेजें।"),
            Language.MR: (
                "सबमिट करण्यासाठी CONFIRM, बदलण्यासाठी EDIT, किंवा रद्द करण्यासाठी CANCEL पाठवा."
            ),
        }[lang]
    )
    return "\n".join(lines)


def whatsapp_unsupported_media_message(lang: Language) -> str:
    """Return clear fallback text for media/voice unsupported on WhatsApp text intake."""
    return {
        Language.EN: (
            "Audio, voice notes, images, and attachments are not yet enabled in WhatsApp text "
            "intake. Please reply with your grievance message in text."
        ),
        Language.HI: (
            "व्हाट्सएप टेक्स्ट सेवा में ऑडियो, वॉयस या मीडिया अभी उपलब्ध नहीं है। कृपया अपनी शिकायत टेक्स्ट में लिखें।"
        ),
        Language.MR: (
            "व्हॉट्सॲप मजकूर सेवेत ऑडिओ, व्हॉइस किंवा मीडिया अद्याप उपलब्ध नाही. "
            "कृपया तुमची तक्रार मजकुरात टाइप करा."
        ),
    }[lang]


def whatsapp_status_summary(lang: Language, records: Sequence[ComplaintRecord]) -> str:
    """Format citizen-scoped WhatsApp status output."""
    if not records:
        return {
            Language.EN: "No submitted grievances found for this WhatsApp number.",
            Language.HI: "इस व्हाट्सएप नंबर पर कोई दर्ज शिकायत नहीं मिली।",
            Language.MR: "या व्हॉट्सॲप क्रमांकावर कोणतीही नोंदवलेली तक्रार आढळली नाही.",
        }[lang]
    lines = ["Your grievances:"]
    for rec in records[:10]:
        lines.append(f"- {rec.complaint_id} | {rec.status.value} | {rec.category_label}")
    return "\n".join(lines)
