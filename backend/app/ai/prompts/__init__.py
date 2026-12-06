"""Versioned internal prompt templates and localized clarification bank."""

from app.ai.prompts.category_classification import (
    CLASSIFICATION_PROMPT_TEMPLATE,
    CLASSIFICATION_PROMPT_VERSION,
)
from app.ai.prompts.clarification import CLARIFICATION_PROMPT_VERSION, build_clarification_question
from app.ai.prompts.grievance_extraction import (
    EXTRACTION_PROMPT_TEMPLATE,
    EXTRACTION_PROMPT_VERSION,
)

PROMPT_BUNDLE_VERSION = "2026.1.0"

__all__ = [
    "CLARIFICATION_PROMPT_VERSION",
    "CLASSIFICATION_PROMPT_TEMPLATE",
    "CLASSIFICATION_PROMPT_VERSION",
    "EXTRACTION_PROMPT_TEMPLATE",
    "EXTRACTION_PROMPT_VERSION",
    "PROMPT_BUNDLE_VERSION",
    "build_clarification_question",
]
