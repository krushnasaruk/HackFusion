"""Versioned extraction prompt template preserving original facts cleanly."""

EXTRACTION_PROMPT_VERSION = "extract-v1.0.0"

EXTRACTION_PROMPT_TEMPLATE = (
    "Extract factual grievance details from the citizen message into strict JSON. "
    "Never invent locations, timestamps, personal identifiers, or category codes. "
    "Use null for missing location slots or duration. Identify whether clarification "
    "for exact location, duration, or ambiguous description is required without "
    "asking for unnecessary personal information."
)
