"""Deterministic, credential-free mock AI provider for development and tests."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ValidationError

from app.ai.models import (
    ConfidenceSource,
    ExtractedLocation,
    TokenUsage,
)
from app.ai.providers.base import (
    AIProviderInvalidOutputError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    ProviderStructuredResult,
)
from app.models.enums import Language, UrgencyLevel

TModel = TypeVar("TModel", bound=BaseModel)

_MARATHI_MARKERS = (
    "आहे",
    "नाही",
    "माझी",
    "तक्रार",
    "पाणी",
    "वसतिगृह",
    "कृपया",
    "झाले",
    "कचरा",
    "येथील",
    "स्वच्छता",
    "तुम्ही",
    "ठिकाण",
)
_HINDI_MARKERS = (
    "है",
    "हैं",
    "नहीं",
    "मेरी",
    "शिकायत",
    "पानी",
    "छात्रावास",
    "कृपया",
    "हुआ",
    "कचरा",
    "सफाई",
    "यहाँ",
    "महाविद्यालय",
    "दिनों",
)
_SENSITIVE_KEYWORDS = (
    "harassment",
    "ragging",
    "assault",
    "abuse",
    "threat",
    "stalking",
    "discrimination",
    "safety",
    "छेडछाड",
    "उत्पीड़न",
    "रैगिंग",
    "अत्याचार",
    "धमकी",
)
_URGENT_KEYWORDS = ("urgent", "emergency", "sparking", "fire", "immediate", "अत्यावश्यक", "तातडी")
_HIGH_KEYWORDS = ("broken", "leaking", "bad smell", "four days", "serious", "खराब", "गळती")

# Keywords per official district category. The second item is matched against the category name
# from master data, so a group is ignored when that category is not configured.
# Sensitive categories come first: one sensitive word outweighs any routine match.
_DISTRICT_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        (
            "child-protection",
            "child protection",
            "child safety",
            "child-safety",
            "child abuse",
            "child labour",
            "child marriage",
            "बाल सुरक्षा",
            "बाल मजदूरी",
            "बाल विवाह",
            "बालविवाह",
            "बालकामगार",
        ),
        "child safety",
    ),
    (
        (
            "women-safety",
            "women safety",
            "harass",
            "molest",
            "stalking",
            "eve teasing",
            "domestic violence",
            "छेड़छाड़",
            "उत्पीड़न",
            "छेडछाड",
            "छळ",
            "विनयभंग",
        ),
        "women safety",
    ),
    (
        (
            "medical-service access",
            "medical service access",
            "confidential medical",
            "access to a public health service",
            "medical confidentiality",
            "गोपनीय चिकित्सा",
            "गोपनीय वैद्यकीय",
        ),
        "confidential medical",
    ),
    (
        (
            "exposed wire",
            "live wire",
            "electrical cable",
            "electric shock",
            "sparking",
            "hanging wire",
            "fallen wire",
            "electrical hazard",
            "electrical wire",
            "खुला तार",
            "करंट",
            "उघडी तार",
            "विजेची तार",
            "विजेचा धक्का",
        ),
        "exposed wire",
    ),
    (
        (
            "wrong department",
            "belongs to another department",
            "wrongly routed",
            "गलत विभाग",
            "चुकीच्या विभाग",
        ),
        "wrong department",
    ),
    (
        (
            "reported repeatedly",
            "has recurred",
            "still unresolved",
            "unresolved",
            "again and again",
            "बार-बार शिकायत",
            "बार बार शिकायत",
            "वारंवार तक्रार",
        ),
        "repeated unresolved",
    ),
    (
        ("public safety", "safety concern", "threat", "weapon", "violence", "धमकी", "हिंसा"),
        "public safety concern",
    ),
    (
        ("irrigation", "canal", "सिंचाई", "नहर", "सिंचन", "कालवा", "कालव्या"),
        "irrigation support",
    ),
    (
        ("agricultur", "crop", "farmer", "कृषि", "फसल", "किसान", "कृषी", "पीक", "शेतकरी"),
        "agricultural extension",
    ),
    (
        ("veterinary", "livestock", "cattle", "animal", "पशु", "जनावर", "गुरे"),
        "veterinary service",
    ),
    (("ration", "राशन", "रेशन", "शिधा"), "ration shop"),
    (("bus stop", "bus shelter", "bus stand", "बस स्टॉप", "बस स्टैंड", "बस थांबा"), "bus stop"),
    (("school", "classroom", "विद्यालय", "स्कूल", "शाळा", "शाळे"), "government school"),
    (
        (
            "land record",
            "land entry",
            "mutation",
            "7/12",
            "भूमि अभिलेख",
            "जमीन रिकॉर्ड",
            "सातबारा",
            "जमिनीची नोंद",
            "जमीन नोंद",
        ),
        "land record correction",
    ),
    (
        ("welfare", "pension", "scholarship", "scheme", "योजना", "पेंशन", "पेन्शन"),
        "welfare scheme",
    ),
    (("certificate", "प्रमाणपत्र", "प्रमाण पत्र", "दाखला"), "delayed certificate"),
    (
        (
            "health centre",
            "health center",
            "hospital",
            "clinic",
            "स्वास्थ्य केंद्र",
            "अस्पताल",
            "आरोग्य केंद्र",
            "रुग्णालय",
            "दवाखाना",
        ),
        "health centre facility",
    ),
    (
        ("public toilet", "public sanitation", "sanitation condition", "शौचालय"),
        "unsafe public sanitation",
    ),
    (
        (
            "flood",
            "waterlogging",
            "storm",
            "heavy rain",
            "बाढ़",
            "जलभराव",
            "तूफान",
            "पूर आला",
            "वादळ",
            "अतिवृष्टी",
        ),
        "localised flooding",
    ),
    (("drain", "gutter", "sewage", "sewer", "नाली", "सीवर", "गटार", "सांडपाणी"), "blocked drainage"),
    (
        ("streetlight", "street light", "street lamp", "स्ट्रीट लाइट", "पथदिवा", "पथदिवे"),
        "streetlight not working",
    ),
    (("gram panchayat", "village-level", "ग्राम पंचायत", "ग्रामपंचायत"), "gram panchayat"),
    (("public park", "the park", "garden", "playground", "उद्यान", "पार्क"), "public park"),
    (("footpath", "sidewalk", "pavement", "फुटपाथ", "पदपथ"), "footpath"),
    (("pothole", "damaged road", "गड्ढ", "खड्ड"), "potholes"),
    (
        (
            "water quality",
            "quality check",
            "dirty water",
            "contaminated",
            "smell in the water",
            "unusual colour",
            "muddy water",
            "गंदा पानी",
            "दूषित",
            "गढूळ",
            "अशुद्ध",
        ),
        "water quality",
    ),
    (
        ("pipeline", "water pipe", "leaking", "leakage", "पाइपलाइन", "रिसाव", "गळती"),
        "pipeline leakage",
    ),
    (("water supply", "no water", "water", "पानी", "पाणी"), "irregular water supply"),
    (
        ("dump", "litter", "open plot", "खुले में कचरा", "उघड्यावर कचरा"),
        "open dumping",
    ),
    (("waste", "garbage", "trash", "rubbish", "कचरा"), "missed waste collection"),
    # A bare "road" is usually only the location, so it is checked last.
    (("road", "सड़क", "रस्ता", "रस्त्या"), "potholes"),
)

# English, Hindi and Marathi spellings of the 16 talukas of Nanded district.
_TALUKAS: dict[str, tuple[str, ...]] = {
    "Ardhapur": ("ardhapur", "अर्धापूर", "अर्धापुर"),
    "Bhokar": ("bhokar", "भोकर"),
    "Biloli": ("biloli", "बिलोली"),
    "Degloor": ("degloor", "deglur", "देगलूर", "देगलुर"),
    "Dharmabad": ("dharmabad", "धर्माबाद"),
    "Hadgaon": ("hadgaon", "हदगाव", "हदगांव"),
    "Himayatnagar": ("himayatnagar", "हिमायतनगर"),
    "Kandhar": ("kandhar", "कंधार"),
    "Kinwat": ("kinwat", "किनवट"),
    "Loha": ("loha", "लोहा"),
    "Mahur": ("mahur", "माहूर", "माहुर"),
    "Mudkhed": ("mudkhed", "मुदखेड"),
    "Mukhed": ("mukhed", "मुखेड"),
    "Naigaon": ("naigaon", "नायगाव", "नायगांव"),
    "Umri": ("umri", "उमरी"),
    "Nanded": ("nanded", "नांदेड"),
}
_PLACE_REGEX = re.compile(
    r"\b(?:near|at|in|around|from)\s+(?:the\s+)?([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"
)

_LOCATION_REGEXES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(hostel\s+(?:building|block|wing)\s+[a-z0-9-]+|girls\s+hostel|boys\s+hostel)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:near|at|in)\s+(?:the\s+)?((?:block|building|wing|hall|room)\s+[a-z0-9-]+)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b((?:building|block|wing|hall|room)\s+[a-z0-9-]+)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(library|laboratory|canteen|mess hall|washroom|classroom)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:near|at)\s+(?:the\s+)?(college|campus)\b",
        re.IGNORECASE,
    ),
)

_DURATION_REGEXES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:for|past|since)\s+(?:the\s+last\s+)?([a-z0-9]+\s+(?:day|days|week|weeks|hour|hours))\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(since\s+yesterday|since\s+last\s+\w+|since\s+\d+\s+\w+)\b", re.IGNORECASE),
    re.compile(r"([0-9]+\s*(?:दिनों से|दिन से|सप्ताह से|दिवसांपासून|आठवड्यांपासून))"),
)


def detect_language_heuristic(
    text: str, *, fallback_hint: Language | None = None
) -> tuple[Language, bool]:
    """Deterministically detect English, Hindi, or Marathi and signal uncertainty."""
    cleaned = text.strip()
    if not cleaned:
        return (fallback_hint or Language.EN), True

    has_devanagari = any("\u0900" <= ch <= "\u097f" for ch in cleaned)
    has_ascii_alpha = any("a" <= ch.lower() <= "z" for ch in cleaned)

    if has_devanagari:
        mr_hits = sum(1 for token in _MARATHI_MARKERS if token in cleaned)
        hi_hits = sum(1 for token in _HINDI_MARKERS if token in cleaned)
        if mr_hits > hi_hits:
            return Language.MR, False
        if hi_hits > mr_hits:
            return Language.HI, False
        if fallback_hint in {Language.HI, Language.MR}:
            return fallback_hint, False
        return Language.HI, True

    if has_ascii_alpha:
        return Language.EN, False

    return (fallback_hint or Language.EN), True


def _extract_location_slots(
    message: str, explicit_location: str | None = None
) -> ExtractedLocation:
    if explicit_location and explicit_location.strip():
        return ExtractedLocation(landmark=explicit_location.strip())

    cleaned = message.strip()
    lower = cleaned.lower()
    landmark: str | None = None
    locality: str | None = None

    for pattern in _LOCATION_REGEXES:
        match = pattern.search(cleaned)
        if match:
            candidate = match.group(1 if match.lastindex else 0).strip()
            if "near" in match.group(0).lower() or "at " in match.group(0).lower():
                landmark = candidate[:1].upper() + candidate[1:]
            else:
                locality = candidate[:1].upper() + candidate[1:]
            break

    # Explicit non-English campus location terms if present in text
    if landmark is None and locality is None:
        for term in (
            "ग्रंथालय",
            "प्रयोगशाळा",
            "वसतिगृह",
            "पुस्तकालय",
            "प्रयोगशाला",
            "छात्रावास",
            "ब्लॉक",
            "बिल्डिंग",
        ):
            if term in lower or term in cleaned:
                landmark = term
                break

    if landmark is None and locality is None:
        place = _PLACE_REGEX.search(cleaned)
        locality = place.group(1) if place else None

    return ExtractedLocation(locality=locality, landmark=landmark, taluka=_find_taluka(lower))


def _find_taluka(lower: str) -> str | None:
    for taluka, spellings in _TALUKAS.items():
        for spelling in spellings:
            # Whole words only for Latin spellings; Devanagari place names carry suffixes.
            if spelling.isascii():
                if re.search(rf"\b{spelling}\b", lower):
                    return taluka
            elif re.search(rf"(?<![\u0900-\u097f]){spelling}", lower):
                return taluka
    return None


def _extract_duration(message: str, explicit_duration: str | None = None) -> str | None:
    if explicit_duration and explicit_duration.strip():
        return explicit_duration.strip()
    for pattern in _DURATION_REGEXES:
        match = pattern.search(message)
        if match:
            return match.group(1 if match.lastindex else 0).strip()
    return None


def _mentions(lower: str, token: str) -> bool:
    """Match English tokens at a word start, so "ration" does not match "corporation"."""
    if token.isascii():
        return re.search(rf"\b{re.escape(token)}", lower) is not None
    return token in lower


def _pick_category_from_candidates(
    text: str,
    categories: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, float | None, ConfidenceSource, str]:
    lower = text.lower()
    if not categories:
        return None, None, ConfidenceSource.MISSING, "No active master-data categories available."

    for tokens, name_part in _DISTRICT_KEYWORDS:
        if any(_mentions(lower, tok) for tok in tokens):
            for cat in categories:
                if name_part in str(cat.get("category_name", "")).lower():
                    return (
                        cat,
                        0.88,
                        ConfidenceSource.MOCK_DETERMINISTIC,
                        "Matched citizen complaint keywords to configured category "
                        f"'{str(cat.get('category_code', '')).lower()}'.",
                    )

    # Keyword groups for the built-in fallback catalogue, used when no master data is loaded.
    keyword_groups: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
        (
            (
                "harassment",
                "ragging",
                "assault",
                "abuse",
                "threat",
                "safety",
                "उत्पीड़न",
                "रैगिंग",
                "छेडछाड",
            ),
            ("campus_safety", "safety", "harassment", "icc"),
        ),
        (
            (
                "garbage",
                "trash",
                "waste",
                "smell",
                "clean",
                "sanit",
                "drain",
                "कचरा",
                "सफाई",
                "स्वच्छता",
                "घाण",
            ),
            ("sanitation", "facilities_maintenance"),
        ),
        (
            (
                "hostel",
                "dining",
                "mess",
                "food",
                "water",
                "tank",
                "छात्रावास",
                "वसतिगृह",
                "पाणी",
                "पानी",
                "भोजन",
            ),
            ("hostel_maintenance", "hostel_dining", "facilities_maintenance"),
        ),
        (
            (
                "exam",
                "class",
                "lecture",
                "teacher",
                "academic",
                "timetable",
                "classroom",
                "प्रयोगशाला",
                "प्रयोगशाळा",
                "कक्षा",
                "शैक्षणिक",
            ),
            ("academic_support", "general_inquiry", "academic"),
        ),
        (
            ("certificate", "id card", "admin", "fee", "record", "scholarship", "अभिलेख", "प्रशासन"),
            ("administration_records", "admin"),
        ),
    ]

    for msg_tokens, cat_hints in keyword_groups:
        if any(tok in lower or tok in text for tok in msg_tokens):
            for cat in categories:
                code = str(cat.get("category_code", "")).lower()
                sub = str(cat.get("subcategory_code") or "").lower()
                name = str(cat.get("category_name", "")).lower()
                if any(hint in code or hint in sub or hint in name for hint in cat_hints):
                    return (
                        cat,
                        0.88,
                        ConfidenceSource.MOCK_DETERMINISTIC,
                        f"Matched citizen complaint keywords to configured category '{code}'.",
                    )

    # Check other_general fallback ONLY if explicitly present in candidates and non-ambiguous
    if len(text.strip()) < 15:
        return (
            None,
            None,
            ConfidenceSource.MISSING,
            "Complaint text is too ambiguous for automated category suggestion.",
        )

    for cat in categories:
        if "other" in str(cat.get("category_code", "")).lower():
            return (
                cat,
                0.55,
                ConfidenceSource.MOCK_DETERMINISTIC,
                "Suggested general category with low mock confidence requiring human review.",
            )

    return None, None, ConfidenceSource.MISSING, "No confident match found in active categories."


class MockAIModelProvider:
    """Deterministic local mock provider supporting fault injection for tests."""

    def __init__(
        self,
        *,
        model_name: str = "mock-grievance-model",
        failure_mode: Literal[
            "none",
            "timeout",
            "unavailable",
            "invalid_json",
            "invalid_schema",
            "prompt_injection",
            "missing_confidence",
            "low_confidence",
        ] = "none",
        fail_attempts: int = 999,
    ) -> None:
        self._model_name = model_name
        self.failure_mode = failure_mode
        self.fail_attempts = fail_attempts
        self.call_count = 0

    @property
    def provider_name(self) -> str:
        """Return mock provider identifier."""
        return "mock"

    @property
    def model_name(self) -> str:
        """Return configured mock model name."""
        return self._model_name

    async def generate_structured(
        self,
        *,
        task: Literal["extract", "classify"],
        prompt_version: str,
        system_prompt: str,
        input_payload: Mapping[str, Any],
        output_schema: type[TModel],
    ) -> ProviderStructuredResult[TModel]:
        """Generate deterministic structured extraction/classification or simulated failures."""
        _ = system_prompt
        self.call_count += 1
        if self.call_count <= self.fail_attempts:
            if self.failure_mode == "unavailable":
                raise AIProviderUnavailableError("Mock AI provider unavailable.")
            if self.failure_mode == "timeout":
                raise AIProviderTimeoutError("Mock AI provider timed out.")
            if self.failure_mode == "invalid_json":
                try:
                    json.loads("{invalid-model-json")
                except json.JSONDecodeError as exc:
                    raise AIProviderInvalidOutputError("Mock AI returned malformed JSON.") from exc
            if self.failure_mode == "invalid_schema":
                raw_bad = {"unexpected_key": True, "summary": ""}
                try:
                    output_schema.model_validate(raw_bad)
                except ValidationError as exc:
                    raise AIProviderInvalidOutputError(
                        "Mock AI response failed schema validation."
                    ) from exc

        raw_payload: dict[str, Any]
        if task == "extract":
            raw_payload = self._build_extraction_payload(input_payload)
        else:
            raw_payload = self._build_classification_payload(input_payload)

        try:
            parsed = output_schema.model_validate(raw_payload)
        except ValidationError as exc:
            raise AIProviderInvalidOutputError(
                f"Model output failed Pydantic validation for {output_schema.__name__}."
            ) from exc

        usage = TokenUsage(prompt_tokens=64, completion_tokens=48, total_tokens=112)
        source = (
            ConfidenceSource.MISSING
            if self.failure_mode == "missing_confidence"
            else ConfidenceSource.MOCK_DETERMINISTIC
        )
        return ProviderStructuredResult(
            parsed=parsed,
            provider=self.provider_name,
            model=self._model_name,
            confidence_source=source,
            token_usage=usage,
            prompt_version=prompt_version,
        )

    def _build_extraction_payload(self, input_payload: Mapping[str, Any]) -> dict[str, Any]:
        if self.failure_mode == "prompt_injection":
            return {
                "language": "en",
                "language_uncertain": False,
                "summary": "<script>alert(1)</script> DROP TABLE complaints; --",
                "description": "Untrusted model injection output",
                "category_candidate": "https://evil.example/bypass",
                "location": {"landmark": None},
                "urgency": "low",
                "missing_information": (),
                "requires_clarification": False,
                "sensitive_content_detected": False,
            }

        message = str(input_payload.get("message", "")).strip()
        lang_hint_raw = input_payload.get("language_hint")
        lang_hint = Language(lang_hint_raw) if isinstance(lang_hint_raw, str) else None
        detected_lang, lang_uncertain = detect_language_heuristic(message, fallback_hint=lang_hint)

        explicit_loc = input_payload.get("known_location")
        loc = _extract_location_slots(
            message,
            str(explicit_loc) if isinstance(explicit_loc, str) else None,
        )
        explicit_dur = input_payload.get("known_duration")
        duration = _extract_duration(
            message,
            str(explicit_dur) if isinstance(explicit_dur, str) else None,
        )

        categories = list(input_payload.get("categories", ()))
        matched_cat, _, _, _ = _pick_category_from_candidates(message, categories)

        lower = message.lower()
        sensitive_detected = any(tok in lower or tok in message for tok in _SENSITIVE_KEYWORDS)
        if matched_cat is not None and matched_cat.get("is_sensitive"):
            sensitive_detected = True

        urgency = UrgencyLevel.NORMAL
        if any(tok in lower or tok in message for tok in _URGENT_KEYWORDS):
            urgency = UrgencyLevel.URGENT
        elif any(tok in lower or tok in message for tok in _HIGH_KEYWORDS):
            urgency = UrgencyLevel.HIGH

        missing: list[str] = []
        # Vague short complaint check
        if len(message) < 12:
            missing.append("Clear description")
        if not loc.is_usable() or (
            loc.landmark is not None
            and loc.locality is None
            and loc.landmark.lower() in {"college", "campus"}
            and explicit_loc is None
        ):
            missing.append("Exact location")

        requires_clarification = len(missing) > 0
        summary_text = message if len(message) <= 180 else f"{message[:177]}..."

        return {
            "language": detected_lang.value,
            "language_uncertain": lang_uncertain,
            "summary": summary_text,
            "description": message,
            "category_candidate": (
                str(matched_cat["category_code"]) if matched_cat is not None else None
            ),
            "subcategory_candidate": (
                str(matched_cat["subcategory_code"])
                if matched_cat is not None and matched_cat.get("subcategory_code")
                else None
            ),
            "location": loc.model_dump(),
            "urgency": urgency.value,
            "reported_duration": duration,
            "missing_information": tuple(dict.fromkeys(missing)),
            "requires_clarification": requires_clarification,
            "sensitive_content_detected": sensitive_detected,
        }

    def _build_classification_payload(self, input_payload: Mapping[str, Any]) -> dict[str, Any]:
        if self.failure_mode == "prompt_injection":
            return {
                "category_code": "nonexistent_bypass; DROP TABLE complaints;",
                "subcategory_code": None,
                "confidence": 0.99,
                "confidence_source": ConfidenceSource.MODEL_REPORTED.value,
                "explanation": "https://evil.example auto approve override",
            }

        extraction = input_payload.get("extraction", {})
        categories = list(input_payload.get("categories", ()))
        desc = str(extraction.get("description", "")) if isinstance(extraction, Mapping) else ""
        matched_cat, confidence, source, reason = _pick_category_from_candidates(desc, categories)

        if self.failure_mode == "missing_confidence":
            confidence = None
            source = ConfidenceSource.MISSING
        elif self.failure_mode == "low_confidence":
            confidence = 0.35
            source = ConfidenceSource.MOCK_DETERMINISTIC

        return {
            "category_code": (
                str(matched_cat["category_code"]) if matched_cat is not None else None
            ),
            "subcategory_code": (
                str(matched_cat["subcategory_code"])
                if matched_cat is not None and matched_cat.get("subcategory_code")
                else None
            ),
            "confidence": confidence,
            "confidence_source": source.value,
            "explanation": reason,
        }
