"""Multilingual EN/HI/MR clarification question templates (never exposed internal prompts)."""

from __future__ import annotations

from app.models.enums import Language

CLARIFICATION_PROMPT_VERSION = "clarify-v1.0.0"

_CLARIFICATION_TEMPLATES: dict[str, dict[Language, str]] = {
    "location": {
        Language.EN: (
            "Could you share the exact location where this issue occurred "
            "(for example: hostel block, building, room, or nearest landmark)?"
        ),
        Language.HI: (
            "क्या आप इस समस्या का सटीक स्थान बता सकते हैं "
            "(उदाहरण: छात्रावास ब्लॉक, भवन, कमरा या पास का प्रमुख स्थान)?"
        ),
        Language.MR: (
            "कृपया ही समस्या नेमकी कोठे घडली ते ठिकाण सांगू शकाल का "
            "(उदा.: वसतिगृह ब्लॉक, इमारत, खोली किंवा जवळची ओळख)?"
        ),
    },
    "reported_duration": {
        Language.EN: "When did this issue start, or how long has it been happening?",
        Language.HI: "यह समस्या कब से शुरू हुई है या कितने समय से चल रही है?",
        Language.MR: "ही समस्या कधीपासून सुरू झाली आहे किंवा किती दिवसांपासून सुरू आहे?",
    },
    "description": {
        Language.EN: (
            "Could you briefly describe what happened so institutional reviewers can "
            "understand the issue clearly?"
        ),
        Language.HI: (
            "क्या आप कृपया समस्या का थोड़ा स्पष्ट विवरण दे सकते हैं ताकि समीक्षा टीम इसे ठीक से समझ सके?"
        ),
        Language.MR: (
            "कृपया घडलेल्या समस्येचे थोडे अधिक स्पष्ट वर्णन द्याल का जेणेकरून पुनरावलोकन समितीला नीट माहिती मिळेल?"
        ),
    },
    "language": {
        Language.EN: (
            "I could not detect your preferred language with certainty. "
            "Please reply in English, हिन्दी, or मराठी."
        ),
        Language.HI: (
            "आपकी पसंदीदा भाषा स्पष्ट रूप से पहचानी नहीं जा सकी। कृपया English, हिन्दी या मराठी में उत्तर दें।"
        ),
        Language.MR: (
            "तुमची पसंतीची भाषा निश्चितपणे ओळखता आली नाही. कृपया English, हिन्दी किंवा मराठीमध्ये उत्तर द्या."
        ),
    },
}


def build_clarification_question(*, field: str, language: Language) -> str:
    """Return a single concise, localized clarification question for the missing field."""
    normalized = field.strip().lower()
    if "location" in normalized:
        key = "location"
    elif "duration" in normalized or "when" in normalized:
        key = "reported_duration"
    elif "language" in normalized:
        key = "language"
    else:
        key = "description"
    return _CLARIFICATION_TEMPLATES[key][language]
