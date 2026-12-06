"""Unit tests for Phase 5 AI provider abstraction, config validation, and safe extraction."""

from __future__ import annotations

from dataclasses import asdict

import pytest
from pydantic import ValidationError

from app.ai.models import (
    CategoryClassificationSuggestion,
    ConfidenceSource,
    ExtractedLocation,
    StructuredGrievanceExtraction,
    validate_safe_model_text,
)
from app.ai.prompts import PROMPT_BUNDLE_VERSION
from app.ai.prompts.clarification import build_clarification_question
from app.ai.providers.base import (
    AIProviderInvalidOutputError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    CategoryCandidateContext,
)
from app.ai.providers.factory import build_ai_provider
from app.ai.providers.mock import MockAIModelProvider, detect_language_heuristic
from app.core.config import Settings
from app.models.enums import Language, UrgencyLevel

pytestmark = pytest.mark.unit


def _sample_candidates() -> list[dict[str, object]]:
    return [
        asdict(
            CategoryCandidateContext(
                category_code="hostel_maintenance",
                category_name="Hostel & Maintenance",
                subcategory_code="water_supply",
                subcategory_name="Drinking Water & Plumbing",
                description="Water coolers, taps, hostel plumbing",
                is_sensitive=False,
                requires_identity_hiding=False,
                is_temporary=False,
            )
        ),
        asdict(
            CategoryCandidateContext(
                category_code="sanitation",
                category_name="Sanitation & Cleanliness",
                subcategory_code=None,
                subcategory_name=None,
                description="Garbage, library, campus waste",
                is_sensitive=False,
                requires_identity_hiding=False,
                is_temporary=False,
            )
        ),
        asdict(
            CategoryCandidateContext(
                category_code="campus_safety",
                category_name="Campus Safety & Harassment",
                subcategory_code="harassment",
                subcategory_name="Harassment & Ragging",
                description="Safety, ragging, harassment",
                is_sensitive=True,
                requires_identity_hiding=True,
                is_temporary=False,
            )
        ),
    ]


def test_ai_settings_validation_and_provider_factory() -> None:
    """Validate provider modes, bounds, URL hardening, and factory resolution."""
    mock_settings = Settings.for_testing(ai_provider="mock", ai_triage_enabled=True)
    provider = build_ai_provider(mock_settings)
    assert provider.provider_name == "mock"
    assert mock_settings.is_ai_triage_active is True

    disabled_settings = Settings.for_testing(ai_provider="disabled")
    disabled_provider = build_ai_provider(disabled_settings)
    assert disabled_provider.provider_name == "disabled"
    assert disabled_settings.is_ai_triage_active is False

    # openai_compatible without credentials/base_url resolves fail-closed to UnavailableAIProvider
    unconfigured_provider = build_ai_provider(Settings.for_testing(ai_provider="openai_compatible"))
    assert unconfigured_provider.provider_name == "openai_compatible"
    with pytest.raises(AIProviderUnavailableError):
        import asyncio

        asyncio.run(
            unconfigured_provider.generate_structured(
                task="extract",
                prompt_version=PROMPT_BUNDLE_VERSION,
                system_prompt="test",
                input_payload={"message": "Water issue", "categories": []},
                output_schema=StructuredGrievanceExtraction,
            )
        )

    # Reject embedded URL credentials or unsafe scheme
    with pytest.raises(ValidationError):
        Settings.for_testing(
            ai_provider="mock",
            ai_base_url="https://user:pass@api.example.com/v1",
        )
    with pytest.raises(ValidationError):
        Settings.for_testing(
            ai_provider="mock",
            ai_base_url="ftp://api.example.com/v1",
        )

    # Reject out-of-range timeouts or retry budgets
    with pytest.raises(ValidationError):
        Settings.for_testing(ai_request_timeout_seconds=0.0)
    with pytest.raises(ValidationError):
        Settings.for_testing(ai_max_retries=99)
    with pytest.raises(ValidationError):
        Settings.for_testing(ai_max_clarifications=-1)


def test_multilingual_language_detection_and_clarification_templates() -> None:
    """Detect English, Hindi, and Marathi reliably and localize questions."""
    lang_en, unc_en = detect_language_heuristic(
        "Drinking water cooler in hostel building B has been broken for four days."
    )
    assert lang_en == Language.EN
    assert unc_en is False

    lang_hi, unc_hi = detect_language_heuristic(
        "मेरे छात्रावास भवन बी में तीन दिनों से पानी की समस्या है कृपया सहायता करें।"
    )
    assert lang_hi == Language.HI
    assert unc_hi is False

    lang_mr, unc_mr = detect_language_heuristic("कॉलेजच्या ग्रंथालयाजवळ कचरा साचला आहे आणि दुर्गंधी येत आहे.")
    assert lang_mr == Language.MR
    assert unc_mr is False

    # Symbolic/numeric text retains uncertainty flag safely
    _, unc_sym = detect_language_heuristic("12345 ???")
    assert unc_sym is True

    assert (
        "location" in build_clarification_question(field="location", language=Language.EN).lower()
    )
    assert "स्थान" in build_clarification_question(field="location", language=Language.HI)
    assert "ठिकाण" in build_clarification_question(field="location", language=Language.MR)


@pytest.mark.asyncio
async def test_mock_provider_extraction_scenarios_without_hallucination() -> None:
    """Verify structured extraction across EN, MR, incomplete hostel, and sensitive cases."""
    provider = MockAIModelProvider()
    candidates = _sample_candidates()

    # Scenario 1: Complete English grievance
    res1 = await provider.generate_structured(
        task="extract",
        prompt_version=PROMPT_BUNDLE_VERSION,
        system_prompt="test",
        input_payload={
            "message": "Drinking water cooler in hostel building B has been broken for four days.",
            "categories": candidates,
        },
        output_schema=StructuredGrievanceExtraction,
    )
    assert res1.parsed.language == Language.EN
    assert res1.parsed.location.is_usable()
    assert "building b" in (res1.parsed.location.formatted() or "").lower()
    assert res1.parsed.reported_duration == "four days"
    assert res1.parsed.urgency == UrgencyLevel.HIGH
    assert res1.parsed.requires_clarification is False
    assert res1.parsed.sensitive_content_detected is False

    # Scenario 2: Complete Marathi grievance
    res2 = await provider.generate_structured(
        task="extract",
        prompt_version=PROMPT_BUNDLE_VERSION,
        system_prompt="test",
        input_payload={
            "message": "कॉलेजच्या ग्रंथालयाजवळ कचरा साचला आहे आणि दुर्गंधी येत आहे.",
            "categories": candidates,
        },
        output_schema=StructuredGrievanceExtraction,
    )
    assert res2.parsed.language == Language.MR
    assert res2.parsed.location.is_usable()
    assert res2.parsed.requires_clarification is False

    # Scenario 3: Incomplete grievance does not hallucinate block/floor numbers
    res3 = await provider.generate_structured(
        task="extract",
        prompt_version=PROMPT_BUNDLE_VERSION,
        system_prompt="test",
        input_payload={
            "message": "Water problem in hostel.",
            "categories": candidates,
        },
        output_schema=StructuredGrievanceExtraction,
    )
    assert res3.parsed.requires_clarification is True
    assert "Exact location" in res3.parsed.missing_information
    assert res3.parsed.location.formatted() is None

    # Scenario 4: Sensitive grievance preserves block location and signals sensitive cue
    res4 = await provider.generate_structured(
        task="extract",
        prompt_version=PROMPT_BUNDLE_VERSION,
        system_prompt="test",
        input_payload={
            "message": "I faced harassment near block B yesterday",
            "categories": candidates,
        },
        output_schema=StructuredGrievanceExtraction,
    )
    assert res4.parsed.sensitive_content_detected is True
    assert res4.parsed.location.is_usable()
    assert "block b" in (res4.parsed.location.formatted() or "").lower()


def test_untrusted_model_output_rejects_injections_and_urls() -> None:
    """Reject script tags, URLs, SQL fragments, and NaN/out-of-bound confidences."""
    with pytest.raises(ValueError):
        validate_safe_model_text("<script>alert(1)</script>")
    with pytest.raises(ValueError):
        validate_safe_model_text("See https://evil.example/payload")
    with pytest.raises(ValueError):
        validate_safe_model_text("; DROP TABLE complaints;")

    with pytest.raises(ValidationError):
        CategoryClassificationSuggestion(
            category_code="hostel_maintenance",
            confidence=1.5,
            confidence_source=ConfidenceSource.MOCK_DETERMINISTIC,
        )
    with pytest.raises(ValidationError):
        ExtractedLocation(landmark="https://phishing.test/loc")


@pytest.mark.asyncio
async def test_mock_provider_failure_injection_modes() -> None:
    """Ensure simulated provider failures raise typed normalized exceptions."""
    unavailable = MockAIModelProvider(failure_mode="unavailable", fail_attempts=1)
    with pytest.raises(AIProviderUnavailableError):
        await unavailable.generate_structured(
            task="extract",
            prompt_version=PROMPT_BUNDLE_VERSION,
            system_prompt="test",
            input_payload={"message": "Water issue", "categories": []},
            output_schema=StructuredGrievanceExtraction,
        )

    timeout = MockAIModelProvider(failure_mode="timeout", fail_attempts=1)
    with pytest.raises(AIProviderTimeoutError):
        await timeout.generate_structured(
            task="extract",
            prompt_version=PROMPT_BUNDLE_VERSION,
            system_prompt="test",
            input_payload={"message": "Water issue", "categories": []},
            output_schema=StructuredGrievanceExtraction,
        )

    invalid_json = MockAIModelProvider(failure_mode="invalid_json", fail_attempts=1)
    with pytest.raises(AIProviderInvalidOutputError):
        await invalid_json.generate_structured(
            task="extract",
            prompt_version=PROMPT_BUNDLE_VERSION,
            system_prompt="test",
            input_payload={"message": "Water issue", "categories": []},
            output_schema=StructuredGrievanceExtraction,
        )

    invalid_schema = MockAIModelProvider(failure_mode="invalid_schema", fail_attempts=1)
    with pytest.raises(AIProviderInvalidOutputError):
        await invalid_schema.generate_structured(
            task="extract",
            prompt_version=PROMPT_BUNDLE_VERSION,
            system_prompt="test",
            input_payload={"message": "Water issue", "categories": []},
            output_schema=StructuredGrievanceExtraction,
        )

    prompt_injection = MockAIModelProvider(failure_mode="prompt_injection", fail_attempts=1)
    with pytest.raises(AIProviderInvalidOutputError):
        await prompt_injection.generate_structured(
            task="extract",
            prompt_version=PROMPT_BUNDLE_VERSION,
            system_prompt="test",
            input_payload={"message": "Water issue", "categories": []},
            output_schema=StructuredGrievanceExtraction,
        )
