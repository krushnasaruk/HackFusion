"""Versioned category classification prompt strictly bound to master catalogue."""

CLASSIFICATION_PROMPT_VERSION = "classify-v1.0.0"

CLASSIFICATION_PROMPT_TEMPLATE = (
    "Select only from the provided active category catalogue codes. "
    "Never invent new category codes or department names. "
    "Report missing confidence as null when uncertain. Sensitive and safety decisions "
    "are always controlled by the backend deterministic policy engine."
)
