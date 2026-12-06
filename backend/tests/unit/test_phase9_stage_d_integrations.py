"""Phase 9 Stage D offline external integration tests using httpx.MockTransport."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr

from app.ai.models import ConfidenceSource
from app.ai.providers.base import (
    AIProviderInvalidOutputError,
    AIProviderTimeoutError,
)
from app.ai.providers.factory import UnavailableAIProvider, build_ai_provider
from app.ai.providers.openai_compatible import OpenAICompatibleAIProvider
from app.core.config import Settings
from app.embeddings.providers.base import (
    EmbeddingDimensionMismatchError,
    EmbeddingInvalidOutputError,
)
from app.embeddings.providers.factory import UnavailableEmbeddingProvider, build_embedding_provider
from app.embeddings.providers.openai_compatible import OpenAICompatibleEmbeddingProvider
from app.infrastructure.observability import LangfuseCompatibleTracer
from app.main import create_app
from tests.conftest import make_test_container

pytestmark = pytest.mark.unit


class _DummyAIOutput(BaseModel):
    category_code: str
    confidence: float


def test_stage_d_provider_factories_fail_closed_and_build_remote_adapters() -> None:
    unconfigured = Settings.for_testing(
        ai_provider="openai_compatible",
        embedding_provider="openai_compatible",
        ai_api_key=None,
        ai_base_url=None,
    )
    assert isinstance(build_ai_provider(unconfigured), UnavailableAIProvider)
    assert isinstance(build_embedding_provider(unconfigured), UnavailableEmbeddingProvider)

    configured = Settings.for_testing(
        ai_provider="openai_compatible",
        ai_model="gpt-4o-mini",
        ai_api_key=SecretStr("sk-test-1234567890"),
        ai_base_url="https://llm.example.test/v1",
        embedding_provider="openai_compatible",
        embedding_model="text-embedding-3-small",
        embedding_dimensions=384,
    )
    assert isinstance(build_ai_provider(configured), OpenAICompatibleAIProvider)
    assert isinstance(build_embedding_provider(configured), OpenAICompatibleEmbeddingProvider)


async def test_stage_d_openai_compatible_ai_provider_retries_json_and_errors() -> None:
    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer sk-test"
        if attempts == 1:
            return httpx.Response(503, json={"error": "overloaded"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                '```json\n{"category_code": "hostel_dining", '
                                '"confidence": 0.91}\n```'
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            },
        )

    provider = OpenAICompatibleAIProvider(
        base_url="https://llm.example.test/v1",
        api_key="sk-test",
        model_name="gpt-4o-mini",
        max_retries=2,
        transport=httpx.MockTransport(_handler),
    )
    res = await provider.generate_structured(
        task="classify",
        prompt_version="v1",
        system_prompt="Classify strictly.",
        input_payload={"text": "No water in dining hall."},
        output_schema=_DummyAIOutput,
    )
    assert attempts == 2
    assert res.parsed.category_code == "hostel_dining"
    assert res.confidence_source == ConfidenceSource.MODEL_REPORTED
    assert res.token_usage.total_tokens == 20

    # Timeout raises AIProviderTimeoutError cleanly
    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_provider = OpenAICompatibleAIProvider(
        base_url="https://llm.example.test/v1",
        api_key="sk-test",
        model_name="gpt-4o-mini",
        max_retries=0,
        transport=httpx.MockTransport(_timeout_handler),
    )
    with pytest.raises(AIProviderTimeoutError):
        await timeout_provider.generate_structured(
            task="extract",
            prompt_version="v1",
            system_prompt="Extract.",
            input_payload={"text": "x"},
            output_schema=_DummyAIOutput,
        )

    # Invalid JSON / schema failure raises AIProviderInvalidOutputError
    bad_provider = OpenAICompatibleAIProvider(
        base_url="https://llm.example.test/v1",
        api_key="sk-test",
        model_name="gpt-4o-mini",
        max_retries=0,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"choices": [{"message": {"content": "{bad"}}]})
        ),
    )
    with pytest.raises(AIProviderInvalidOutputError):
        await bad_provider.generate_structured(
            task="extract",
            prompt_version="v1",
            system_prompt="Extract.",
            input_payload={"text": "x"},
            output_schema=_DummyAIOutput,
        )


async def test_stage_d_openai_compatible_embedding_provider_batching_and_validation() -> None:
    calls: list[list[str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        calls.append(payload["input"])
        if len(calls) == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": idx, "embedding": [3.0, 4.0, 0.0, 0.0]}
                    for idx, _ in enumerate(payload["input"])
                ]
            },
        )

    emb = OpenAICompatibleEmbeddingProvider(
        base_url="https://emb.example.test/v1",
        api_key="sk-emb",
        model_name="emb-test",
        dimensions=4,
        batch_size=2,
        max_retries=1,
        transport=httpx.MockTransport(_handler),
    )
    vecs = await emb.generate_embeddings(["first text", "second text", "third text"])
    assert len(vecs) == 3
    assert len(vecs[0]) == 4
    assert pytest.approx(vecs[0][0], rel=1e-5) == 0.6
    assert pytest.approx(vecs[0][1], rel=1e-5) == 0.8

    # Dimension mismatch raises EmbeddingDimensionMismatchError
    dim_bad = OpenAICompatibleEmbeddingProvider(
        base_url="https://emb.example.test/v1",
        api_key="sk-emb",
        model_name="emb-test",
        dimensions=4,
        max_retries=0,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 2.0]}]})
        ),
    )
    with pytest.raises(EmbeddingDimensionMismatchError):
        await dim_bad.generate_embedding("hello")

    # Zero-norm vector raises EmbeddingInvalidOutputError
    zero_bad = OpenAICompatibleEmbeddingProvider(
        base_url="https://emb.example.test/v1",
        api_key="sk-emb",
        model_name="emb-test",
        dimensions=4,
        max_retries=0,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200, json={"data": [{"index": 0, "embedding": [0.0, 0.0, 0.0, 0.0]}]}
            )
        ),
    )
    with pytest.raises(EmbeddingInvalidOutputError):
        await zero_bad.generate_embedding("hello")


async def test_stage_d_langfuse_tracer_requeue_bounded_and_shutdown_flush() -> None:
    fail_mode = True
    seen_batches: list[dict[str, object]] = []

    def _lf_handler(request: httpx.Request) -> httpx.Response:
        if fail_mode:
            return httpx.Response(500, text="langfuse down")
        seen_batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(207, json={"successes": [], "errors": []})

    tracer = LangfuseCompatibleTracer(
        enabled=True,
        langfuse_enabled=True,
        langfuse_host="https://langfuse.example.test",
        public_key="pk-lf-test",
        secret_key="sk-lf-test",
        max_events=2,
        transport=httpx.MockTransport(_lf_handler),
    )
    tracer.trace_event(
        "triage.run",
        attributes={"description": "SECRET CITIZEN STORY", "api_key": "sk-secret", "stage": "ok"},
    )
    assert tracer.pending_export_count == 1
    # Failed flush re-queues safely
    assert await tracer.flush_async() == 0
    assert tracer.pending_export_count == 1

    # Exceeding bounded queue capacity drops oldest without growing unboundedly
    for i in range(10):
        tracer.trace_event(f"evt.{i}", attributes={"idx": i})
    assert tracer.pending_export_count <= 4

    # Lifespan shutdown flushes remaining sanitized batch automatically
    fail_mode = False
    settings = Settings.for_testing()
    container = make_test_container(settings)
    object.__setattr__(container, "observability_tracer", tracer)
    app = create_app(settings=settings, container=container)
    with TestClient(app):
        pass

    assert tracer.pending_export_count == 0
    assert len(seen_batches) == 1
    batch = seen_batches[0]["batch"]
    assert isinstance(batch, list) and len(batch) > 0
