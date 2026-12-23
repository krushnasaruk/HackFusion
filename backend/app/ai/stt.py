"""Configurable speech-to-text providers with validation and secure temp file cleanup."""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile
from pathlib import Path
from typing import ClassVar, Protocol

import httpx
from pydantic import BaseModel, ConfigDict

from app.core.config import Settings
from app.core.errors import ServiceUnavailableError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.models.enums import Language

_stt_logger = logging.getLogger(f"{APP_LOGGER_NAME}.stt")

ALLOWED_AUDIO_MIME_TYPES: frozenset[str] = frozenset(
    {
        "audio/ogg",
        "application/ogg",
        "audio/mpeg",
        "audio/mp3",
        "audio/mp4",
        "audio/x-m4a",
        "audio/m4a",
        "audio/wav",
        "audio/x-wav",
        "audio/wave",
        "audio/webm",
        "audio/flac",
        "audio/aac",
    }
)

ALLOWED_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {".ogg", ".oga", ".mp3", ".mp4", ".m4a", ".wav", ".webm", ".flac", ".aac"}
)


class SpeechTranscriptionResult(BaseModel):
    """Normalized transcription response distinguishing mock vs real STT."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    transcript: str
    detected_language: Language | None = None
    provider_name: str
    is_mock: bool = False
    duration_seconds: float | None = None


def validate_audio_upload(
    *,
    filename: str | None,
    content_type: str | None,
    payload: bytes,
    duration_seconds: float | None,
    max_bytes: int,
    max_duration_seconds: int,
) -> tuple[str, str]:
    """Validate audio size, duration, extension, and MIME type."""
    if not payload:
        raise ValidationAppError(
            "Uploaded audio file is empty.",
            code="empty_audio",
        )
    if len(payload) > max_bytes:
        raise ValidationAppError(
            f"Audio file exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB.",
            code="audio_too_large",
        )
    if duration_seconds is not None and duration_seconds > max_duration_seconds:
        raise ValidationAppError(
            f"Audio duration exceeds maximum allowed {max_duration_seconds} seconds.",
            code="audio_too_long",
        )

    clean_name = Path(filename or "voice.ogg").name
    ext = Path(clean_name).suffix.lower()
    mime = (content_type or "").split(";", 1)[0].strip().lower()

    mime_ok = bool(mime and mime in ALLOWED_AUDIO_MIME_TYPES)
    ext_ok = bool(ext and ext in ALLOWED_AUDIO_EXTENSIONS)
    if not mime_ok and not ext_ok:
        raise ValidationAppError(
            "Unsupported audio format. Allowed formats: OGG, MP3, WAV, M4A, WEBM, FLAC, AAC.",
            code="unsupported_audio_format",
        )
    safe_mime = mime if mime_ok else "audio/ogg"
    safe_name = clean_name if ext_ok else f"{clean_name}.ogg"
    return safe_name, safe_mime


class SpeechToTextProvider(Protocol):
    """Abstract STT provider interface."""

    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language_hint: Language | None = None,
        duration_seconds: float | None = None,
    ) -> SpeechTranscriptionResult: ...


class MockSpeechToTextProvider:
    """Deterministic offline/dev/test STT provider with secure temp-file lifecycle."""

    _DEFAULT_SAMPLES: ClassVar[dict[Language, str]] = {
        Language.EN: (
            "Synthetic voice transcript: The classroom lights and fan are not working "
            "since morning in Academic Block Room 204."
        ),
        Language.HI: (
            "सिंथेटिक वॉइस ट्रांसक्रिप्ट: हमारे कॉलेज के क्लासरूम में पिछले तीन दिनों से पानी नहीं आ रहा है।"
        ),
        Language.MR: (
            "सिंथेटिक व्हॉइस ट्रान्सक्रिप्ट: आमच्या क्लासरूममध्ये लाइट चालू नाहीये आणि खूप त्रास होत आहे."
        ),
    }

    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language_hint: Language | None = None,
        duration_seconds: float | None = None,
    ) -> SpeechTranscriptionResult:
        del content_type
        suffix = Path(filename).suffix or ".ogg"
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="hf_stt_",
                suffix=suffix,
                delete=False,
            ) as tmp:
                tmp.write(audio_bytes)
                tmp_path = tmp.name

            decoded = audio_bytes.decode("utf-8", errors="ignore").strip()
            if decoded.startswith("MOCK_TRANSCRIPT:"):
                transcript = decoded[len("MOCK_TRANSCRIPT:") :].strip()
                if not transcript:
                    raise ValidationAppError(
                        "Transcription produced an empty result.",
                        code="empty_transcript",
                    )
            else:
                lang = language_hint or Language.EN
                transcript = self._DEFAULT_SAMPLES.get(lang, self._DEFAULT_SAMPLES[Language.EN])
            return SpeechTranscriptionResult(
                transcript=transcript,
                detected_language=language_hint or Language.EN,
                provider_name="mock_stt",
                is_mock=True,
                duration_seconds=duration_seconds,
            )
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)


class OpenAICompatibleSTTProvider:
    """OpenAI-compatible /audio/transcriptions client with temp file cleanup."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout_seconds

    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language_hint: Language | None = None,
        duration_seconds: float | None = None,
    ) -> SpeechTranscriptionResult:
        suffix = Path(filename).suffix or ".ogg"
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="hf_stt_",
                suffix=suffix,
                delete=False,
            ) as tmp:
                tmp.write(audio_bytes)
                tmp_path = tmp.name

            data: dict[str, str] = {"model": self._model}
            if language_hint is not None:
                data["language"] = language_hint.value

            with open(tmp_path, "rb") as audio_fh:
                files = {"file": (filename, audio_fh, content_type)}
                headers = {"Authorization": f"Bearer {self._api_key}"}
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(
                        f"{self._base_url}/audio/transcriptions",
                        headers=headers,
                        data=data,
                        files=files,
                    )
            if response.status_code >= 400:
                _stt_logger.warning(
                    "STT provider returned error status",
                    extra={"context": {"status_code": response.status_code}},
                )
                raise ServiceUnavailableError(
                    "Speech-to-text provider failed to transcribe audio.",
                    code="stt_provider_error",
                )
            payload = response.json()
            transcript = str(payload.get("text") or "").strip()
            if not transcript:
                raise ValidationAppError(
                    "Speech-to-text provider returned an empty transcript.",
                    code="empty_transcript",
                )
            return SpeechTranscriptionResult(
                transcript=transcript,
                detected_language=language_hint,
                provider_name="openai_stt",
                is_mock=False,
                duration_seconds=duration_seconds,
            )
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            raise ServiceUnavailableError(
                "Speech-to-text service is temporarily unavailable.",
                code="stt_unavailable",
            ) from exc
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)


def build_stt_provider(settings: Settings) -> SpeechToTextProvider:
    """Select configured STT provider or safe mock provider when credentials are absent."""
    if (
        settings.stt_provider == "openai"
        and settings.stt_api_key is not None
        and settings.stt_api_key.get_secret_value().strip()
    ):
        return OpenAICompatibleSTTProvider(
            api_key=settings.stt_api_key.get_secret_value().strip(),
            base_url=settings.stt_base_url,
            model=settings.stt_model,
        )
    return MockSpeechToTextProvider()
