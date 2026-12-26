import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import LLMSettings
from app.domain.exceptions import ServiceUnavailableError, ValidationError
from app.domain.ports.llm import LLMOverrideConfig
from app.integrations.llm.client import UniversalLLMExtractor

_SAMPLE_EXTRACTION = {
    "persons": [
        {
            "surname": "Волконский",
            "given_name": "Сергей",
            "patronymic": "Григорьевич",
            "birth_year_min": 1788,
            "birth_year_max": 1788,
            "death_year_min": 1865,
            "death_year_max": 1865,
            "attributes": {"estate": "дворянство"},
        }
    ],
    "institutions": [
        {
            "name": "Южное общество",
            "institution_type": "society",
            "location": "Тульчин",
        }
    ],
    "affiliations": [
        {
            "person_surname": "Волконский",
            "person_given_name": "Сергей",
            "institution_name": "Южное общество",
            "role_title": "член",
            "start_year": 1820,
            "end_year": 1825,
            "quote": "член Южного общества",
        }
    ],
    "factoids": [
        {
            "factoid_type": "exile",
            "summary": "Сослан в Сибирь",
            "quote": "сослан на каторгу в Сибирь в 1826 году",
            "person_surname": "Волконский",
            "person_given_name": "Сергей",
            "institution_name": None,
            "year_start": 1826,
            "year_end": 1826,
            "confidence": 1.4,
        }
    ],
    "relations": [
        {
            "source_surname": "Волконский",
            "source_given_name": "Сергей",
            "target_surname": "Пестель",
            "target_given_name": "Павел",
            "relation_type": "co_member",
            "quote": "соратник Пестеля",
            "weight": -2.0,
        }
    ],
}


@pytest.mark.asyncio
async def test_openai_compatible_json_schema_mode_and_sanitization() -> None:
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["custom_header"] = request.headers.get("x-custom")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(_SAMPLE_EXTRACTION, ensure_ascii=False)}}
                ]
            },
        )

    settings = LLMSettings(
        provider_type="openai_compatible",
        guided_decoding_mode="json_schema",
        base_url="http://localhost:8001/v1",
        api_key=SecretStr("sk-test-token"),
        model="Qwen/Qwen3.5-9B",
        extra_headers={"X-Custom": "prosopo"},
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        extractor = UniversalLLMExtractor(
            settings,
            http_client=http_client,
            retry_base_delay_seconds=0.0,
        )
        result = await extractor.extract_chunk(
            "Волконский С. Г. — член Южного общества, сослан на каторгу в Сибирь в 1826 году.",
            schema_config={"attributes": ["estate"], "custom_events": ["exile"]},
        )

    assert captured["url"] == "http://localhost:8001/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-test-token"
    assert captured["custom_header"] == "prosopo"
    assert captured["body"]["response_format"]["type"] == "json_schema"
    assert captured["body"]["response_format"]["json_schema"]["strict"] is True
    assert captured["body"]["chat_template_kwargs"] == {"enable_thinking": False}

    assert len(result.persons) == 1
    assert result.persons[0].attributes == {"estate": "дворянство"}
    assert result.factoids[0].factoid_type == "exile"
    assert result.factoids[0].confidence == 1.0  # Clamped from 1.4
    assert result.relations[0].weight == 1.0  # Reset from -2.0


@pytest.mark.asyncio
async def test_vllm_guided_json_and_ollama_native_modes() -> None:
    seen_bodies: list[dict[str, Any]] = []
    seen_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        if str(request.url).endswith("/api/chat"):
            return httpx.Response(
                200,
                json={"message": {"content": json.dumps(_SAMPLE_EXTRACTION, ensure_ascii=False)}},
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(_SAMPLE_EXTRACTION, ensure_ascii=False)}}
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        extractor = UniversalLLMExtractor(
            LLMSettings(
                provider_type="openai_compatible",
                guided_decoding_mode="vllm_guided_json",
                base_url="http://localhost:8001/v1",
            ),
            http_client=http_client,
            retry_base_delay_seconds=0.0,
        )
        await extractor.extract_chunk("Текст 1", schema_config={})
        await extractor.extract_chunk(
            "Текст 2",
            schema_config={},
            overrides=LLMOverrideConfig(
                provider_type="ollama_native",
                guided_decoding_mode="ollama_format",
                base_url="http://localhost:11434/v1",
                model="qwen3:14b",
            ),
        )

    assert seen_urls[0] == "http://localhost:8001/v1/chat/completions"
    assert "guided_json" in seen_bodies[0]
    assert "response_format" not in seen_bodies[0]

    assert seen_urls[1] == "http://localhost:11434/api/chat"
    assert seen_bodies[1]["stream"] is False
    assert isinstance(seen_bodies[1]["format"], dict)
    assert seen_bodies[1]["model"] == "qwen3:14b"


@pytest.mark.asyncio
async def test_retries_on_transient_errors_and_handles_json_object_fences() -> None:
    attempts = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, text="overloaded")
        if attempts == 2:
            return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})
        fenced = f"```json\n{json.dumps(_SAMPLE_EXTRACTION, ensure_ascii=False)}\n```"
        return httpx.Response(200, json={"choices": [{"message": {"content": fenced}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        extractor = UniversalLLMExtractor(
            LLMSettings(guided_decoding_mode="json_object", max_retries=2),
            http_client=http_client,
            retry_base_delay_seconds=0.0,
        )
        result = await extractor.extract_chunk("Волконский", schema_config={})

    assert attempts == 3
    assert len(result.persons) == 1


@pytest.mark.asyncio
async def test_invalid_override_combination_and_non_retryable_4xx() -> None:
    attempts = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(401, text="unauthorized")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        extractor = UniversalLLMExtractor(
            LLMSettings(max_retries=3),
            http_client=http_client,
            retry_base_delay_seconds=0.0,
        )
        with pytest.raises(ValidationError):
            await extractor.extract_chunk(
                "Текст",
                schema_config={},
                overrides=LLMOverrideConfig(
                    provider_type="openai_compatible",
                    guided_decoding_mode="ollama_format",
                ),
            )

        with pytest.raises(ServiceUnavailableError) as exc_info:
            await extractor.extract_chunk("Текст", schema_config={})

    assert exc_info.value.code == "llm_request_failed"
    assert attempts == 1
