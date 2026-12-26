import asyncio
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from app.core.config import LLMSettings
from app.domain.exceptions import ServiceUnavailableError, ValidationError
from app.domain.ports.llm import (
    ChunkExtractionResult,
    ExtractedAffiliation,
    ExtractedFactoid,
    ExtractedInstitution,
    ExtractedPerson,
    ExtractedRelation,
    LLMOverrideConfig,
)
from app.domain.services.schema_builder import ExtractionSchemaSpec, build_extraction_schema

_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_PROTECTED_BODY_KEYS = frozenset({"model", "messages", "stream"})


@dataclass(frozen=True, slots=True)
class _ResolvedLLMConfig:
    provider_type: Literal["openai_compatible", "ollama_native"]
    guided_decoding_mode: Literal[
        "json_schema",
        "vllm_guided_json",
        "ollama_format",
        "json_object",
    ]
    base_url: str
    api_key: str
    model: str
    temperature: float
    max_tokens: int
    extra_headers: dict[str, str]
    extra_body: dict[str, Any]


def _coerce_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _coerce_optional_str(value: Any) -> str | None:
    cleaned = _coerce_str(value)
    return cleaned if cleaned else None


def _coerce_optional_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lstrip("-").isdigit():
            return int(stripped)
    return None


def _coerce_float(value: Any, *, default: float) -> float:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def _normalize_year_pair(
    min_year: int | None,
    max_year: int | None,
) -> tuple[int | None, int | None]:
    if min_year is not None and max_year is not None and min_year > max_year:
        return max_year, min_year
    return min_year, max_year


def _resolve_openai_chat_url(base_url: str) -> str:
    stripped = base_url.rstrip("/")
    if stripped.endswith("/chat/completions"):
        return stripped
    return f"{stripped}/chat/completions"


def _resolve_ollama_chat_url(base_url: str) -> str:
    stripped = base_url.rstrip("/")
    if stripped.endswith("/api/chat"):
        return stripped
    if stripped.endswith("/v1"):
        stripped = stripped[:-3].rstrip("/")
    return f"{stripped}/api/chat"


def _strip_json_fences(raw_text: str) -> str:
    stripped = raw_text.strip()
    if stripped.startswith("```"):
        return _CODE_FENCE_RE.sub("", stripped).strip()
    return stripped


def _sanitize_attributes(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    cleaned: dict[str, Any] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip() or val is None:
            continue
        if isinstance(val, str):
            text_val = val.strip()
            if text_val:
                cleaned[key.strip()] = text_val
        elif isinstance(val, (int, float, bool)):
            cleaned[key.strip()] = val
    return cleaned


def _parse_extraction_payload(
    raw_content: str,
    spec: ExtractionSchemaSpec,
) -> ChunkExtractionResult:
    cleaned_json = _strip_json_fences(raw_content)
    try:
        data = json.loads(cleaned_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"LLM returned malformed JSON: {exc}") from exc

    if not isinstance(data, Mapping):
        raise ValueError("LLM extraction root payload must be a JSON object")

    valid_factoid_types = set(spec.factoid_types)
    valid_inst_types = set(spec.institution_types)
    valid_rel_types = set(spec.relation_types)

    persons: list[ExtractedPerson] = []
    raw_persons = data.get("persons")
    if isinstance(raw_persons, list):
        for item in raw_persons:
            if not isinstance(item, Mapping):
                continue
            surname = _coerce_str(item.get("surname"))
            if not surname:
                continue
            b_min, b_max = _normalize_year_pair(
                _coerce_optional_int(item.get("birth_year_min")),
                _coerce_optional_int(item.get("birth_year_max")),
            )
            d_min, d_max = _normalize_year_pair(
                _coerce_optional_int(item.get("death_year_min")),
                _coerce_optional_int(item.get("death_year_max")),
            )
            persons.append(
                ExtractedPerson(
                    surname=surname,
                    given_name=_coerce_str(item.get("given_name")),
                    patronymic=_coerce_str(item.get("patronymic")),
                    birth_year_min=b_min,
                    birth_year_max=b_max,
                    death_year_min=d_min,
                    death_year_max=d_max,
                    attributes=_sanitize_attributes(item.get("attributes")),
                )
            )

    institutions: list[ExtractedInstitution] = []
    raw_institutions = data.get("institutions")
    if isinstance(raw_institutions, list):
        for item in raw_institutions:
            if not isinstance(item, Mapping):
                continue
            name = _coerce_str(item.get("name"))
            if not name:
                continue
            inst_type = _coerce_str(item.get("institution_type")).lower()
            if inst_type not in valid_inst_types:
                inst_type = "other"
            institutions.append(
                ExtractedInstitution(
                    name=name,
                    institution_type=inst_type,
                    location=_coerce_str(item.get("location")),
                )
            )

    affiliations: list[ExtractedAffiliation] = []
    raw_affiliations = data.get("affiliations")
    if isinstance(raw_affiliations, list):
        for item in raw_affiliations:
            if not isinstance(item, Mapping):
                continue
            p_surname = _coerce_str(item.get("person_surname"))
            inst_name = _coerce_str(item.get("institution_name"))
            if not p_surname or not inst_name:
                continue
            start_y, end_y = _normalize_year_pair(
                _coerce_optional_int(item.get("start_year")),
                _coerce_optional_int(item.get("end_year")),
            )
            affiliations.append(
                ExtractedAffiliation(
                    person_surname=p_surname,
                    person_given_name=_coerce_str(item.get("person_given_name")),
                    institution_name=inst_name,
                    role_title=_coerce_str(item.get("role_title")),
                    start_year=start_y,
                    end_year=end_y,
                    quote=_coerce_str(item.get("quote")),
                )
            )

    factoids: list[ExtractedFactoid] = []
    raw_factoids = data.get("factoids")
    if isinstance(raw_factoids, list):
        for item in raw_factoids:
            if not isinstance(item, Mapping):
                continue
            summary = _coerce_str(item.get("summary"))
            quote = _coerce_str(item.get("quote"))
            if not summary or not quote:
                continue
            f_type = _coerce_str(item.get("factoid_type")).lower()
            if f_type not in valid_factoid_types:
                f_type = "other"
            y_start, y_end = _normalize_year_pair(
                _coerce_optional_int(item.get("year_start")),
                _coerce_optional_int(item.get("year_end")),
            )
            confidence = _coerce_float(item.get("confidence"), default=1.0)
            confidence = max(0.0, min(1.0, confidence))
            factoids.append(
                ExtractedFactoid(
                    factoid_type=f_type,
                    summary=summary,
                    quote=quote,
                    person_surname=_coerce_optional_str(item.get("person_surname")),
                    person_given_name=_coerce_str(item.get("person_given_name")),
                    institution_name=_coerce_optional_str(item.get("institution_name")),
                    year_start=y_start,
                    year_end=y_end,
                    confidence=confidence,
                    attributes=_sanitize_attributes(item.get("attributes")),
                )
            )

    relations: list[ExtractedRelation] = []
    raw_relations = data.get("relations")
    if isinstance(raw_relations, list):
        for item in raw_relations:
            if not isinstance(item, Mapping):
                continue
            src = _coerce_str(item.get("source_surname"))
            tgt = _coerce_str(item.get("target_surname"))
            if not src or not tgt:
                continue
            rel_type = _coerce_str(item.get("relation_type")).lower()
            if rel_type not in valid_rel_types:
                rel_type = "other"
            weight = _coerce_float(item.get("weight"), default=1.0)
            if weight <= 0.0:
                weight = 1.0
            relations.append(
                ExtractedRelation(
                    source_surname=src,
                    source_given_name=_coerce_str(item.get("source_given_name")),
                    target_surname=tgt,
                    target_given_name=_coerce_str(item.get("target_given_name")),
                    relation_type=rel_type,
                    quote=_coerce_str(item.get("quote")),
                    weight=weight,
                )
            )

    return ChunkExtractionResult(
        persons=tuple(persons),
        institutions=tuple(institutions),
        affiliations=tuple(affiliations),
        factoids=tuple(factoids),
        relations=tuple(relations),
    )


class UniversalLLMExtractor:
    """Provider-agnostic Guided Decoding client (vLLM, llama-server, Ollama, OpenAI-compatible)."""

    def __init__(
        self,
        settings: LLMSettings,
        *,
        http_client: httpx.AsyncClient | None = None,
        retry_base_delay_seconds: float = 0.5,
    ) -> None:
        self._settings = settings
        self._client = http_client
        self._owns_client = http_client is None
        self._retry_base_delay_seconds = max(0.0, retry_base_delay_seconds)
        self._semaphore = asyncio.Semaphore(settings.concurrency_limit)

    def init(self) -> None:
        if self._client is not None:
            return
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._settings.timeout_seconds),
        )
        self._owns_client = True

    async def close(self) -> None:
        if self._client is None or not self._owns_client:
            return
        await self._client.aclose()
        self._client = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("UniversalLLMExtractor is not initialized; call init() first")
        return self._client

    def _resolve_config(self, overrides: LLMOverrideConfig | None) -> _ResolvedLLMConfig:
        base = self._settings
        headers = dict(base.extra_headers)
        body = dict(base.extra_body)
        if overrides is not None:
            if overrides.extra_headers:
                headers.update(overrides.extra_headers)
            if overrides.extra_body:
                body.update(overrides.extra_body)

        provider = (
            overrides.provider_type
            if overrides is not None and overrides.provider_type is not None
            else base.provider_type
        )
        mode = (
            overrides.guided_decoding_mode
            if overrides is not None and overrides.guided_decoding_mode is not None
            else base.guided_decoding_mode
        )
        if provider == "openai_compatible" and mode == "ollama_format":
            raise ValidationError(
                "guided_decoding_mode='ollama_format' requires provider_type='ollama_native'",
                code="invalid_llm_config",
            )
        if provider == "ollama_native" and mode == "vllm_guided_json":
            raise ValidationError(
                "guided_decoding_mode='vllm_guided_json' requires "
                "provider_type='openai_compatible'",
                code="invalid_llm_config",
            )

        return _ResolvedLLMConfig(
            provider_type=provider,
            guided_decoding_mode=mode,
            base_url=(
                overrides.base_url
                if overrides is not None and overrides.base_url is not None
                else base.base_url
            ),
            api_key=(
                overrides.api_key
                if overrides is not None and overrides.api_key is not None
                else base.api_key.get_secret_value()
            ),
            model=(
                overrides.model
                if overrides is not None and overrides.model is not None
                else base.model
            ),
            temperature=(
                overrides.temperature
                if overrides is not None and overrides.temperature is not None
                else base.temperature
            ),
            max_tokens=(
                overrides.max_tokens
                if overrides is not None and overrides.max_tokens is not None
                else base.max_tokens
            ),
            extra_headers=headers,
            extra_body=body,
        )

    def _build_request(
        self,
        chunk_text: str,
        spec: ExtractionSchemaSpec,
        cfg: _ResolvedLLMConfig,
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        system_prompt = spec.system_prompt
        if cfg.guided_decoding_mode == "json_object":
            schema_text = json.dumps(spec.json_schema, ensure_ascii=False)
            system_prompt = (
                f"{system_prompt}\n\n"
                f"Return ONLY valid JSON conforming strictly to this JSON Schema:\n{schema_text}"
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": chunk_text},
        ]

        headers: dict[str, str] = {"Content-Type": "application/json", **cfg.extra_headers}
        if cfg.api_key.strip():
            headers["Authorization"] = f"Bearer {cfg.api_key.strip()}"

        payload: dict[str, Any] = {
            k: v for k, v in cfg.extra_body.items() if k not in _PROTECTED_BODY_KEYS
        }

        if cfg.provider_type == "ollama_native":
            url = _resolve_ollama_chat_url(cfg.base_url)
            options = (
                dict(payload.get("options", {})) if isinstance(payload.get("options"), dict) else {}
            )
            options.setdefault("temperature", cfg.temperature)
            options.setdefault("num_predict", cfg.max_tokens)
            payload.update(
                {
                    "model": cfg.model,
                    "messages": messages,
                    "stream": False,
                    "options": options,
                    "format": (
                        "json" if cfg.guided_decoding_mode == "json_object" else spec.json_schema
                    ),
                }
            )
            return url, headers, payload

        url = _resolve_openai_chat_url(cfg.base_url)
        payload.update(
            {
                "model": cfg.model,
                "messages": messages,
                "temperature": cfg.temperature,
                "max_tokens": cfg.max_tokens,
            }
        )
        if cfg.guided_decoding_mode == "json_schema":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": spec.schema_name,
                    "strict": True,
                    "schema": spec.json_schema,
                },
            }
        elif cfg.guided_decoding_mode == "vllm_guided_json":
            payload["guided_json"] = spec.json_schema
        elif cfg.guided_decoding_mode == "json_object":
            payload["response_format"] = {"type": "json_object"}

        return url, headers, payload

    @staticmethod
    def _extract_content_text(
        response_json: Any,
        provider_type: Literal["openai_compatible", "ollama_native"],
    ) -> str:
        if not isinstance(response_json, Mapping):
            raise ValueError("LLM HTTP response body must be a JSON object")

        if provider_type == "ollama_native":
            message = response_json.get("message")
            if isinstance(message, Mapping):
                content = message.get("content")
                if isinstance(content, str):
                    return content
            raise ValueError("Missing message.content in Ollama response")

        choices = response_json.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0]
            if isinstance(first, Mapping):
                message = first.get("message")
                if isinstance(message, Mapping):
                    content = message.get("content")
                    if isinstance(content, str):
                        return content
        raise ValueError("Missing choices[0].message.content in OpenAI-compatible response")

    async def extract_chunk(
        self,
        chunk_text: str,
        *,
        schema_config: Mapping[str, Any],
        overrides: LLMOverrideConfig | None = None,
    ) -> ChunkExtractionResult:
        if not chunk_text.strip():
            return ChunkExtractionResult()

        cfg = self._resolve_config(overrides)
        spec = build_extraction_schema(schema_config)
        url, headers, payload = self._build_request(chunk_text, spec, cfg)
        client = self._get_client()

        max_attempts = self._settings.max_retries + 1
        last_error: str = "unknown error"

        async with self._semaphore:
            for attempt in range(max_attempts):
                try:
                    response = await client.post(url, headers=headers, json=payload)
                    if response.status_code in _RETRYABLE_STATUS_CODES:
                        last_error = f"HTTP {response.status_code}"
                    elif response.status_code >= 400:
                        raise ServiceUnavailableError(
                            f"LLM provider rejected request with HTTP {response.status_code}",
                            code="llm_request_failed",
                        )
                    else:
                        content = self._extract_content_text(
                            response.json(),
                            cfg.provider_type,
                        )
                        return _parse_extraction_payload(content, spec)
                except ServiceUnavailableError:
                    raise
                except (httpx.TimeoutException, httpx.TransportError, ValueError) as exc:
                    last_error = f"{type(exc).__name__}: {exc}"

                if attempt + 1 < max_attempts and self._retry_base_delay_seconds > 0:
                    await asyncio.sleep(self._retry_base_delay_seconds * (2**attempt))

        raise ServiceUnavailableError(
            f"LLM extraction failed after {max_attempts} attempt(s): {last_error}",
            code="llm_unavailable",
        )
