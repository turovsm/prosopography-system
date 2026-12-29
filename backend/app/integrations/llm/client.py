import asyncio
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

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
_CREDENTIAL_HEADER_TOKENS = ("auth", "token", "secret", "key", "cookie", "credential")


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


def _extract_origin(url: str) -> tuple[str, str, int | None]:
    parsed = urlsplit(url.strip())
    scheme = str(parsed.scheme).lower()
    hostname = str(parsed.hostname or "").lower()
    try:
        port: int | None = parsed.port
    except ValueError:
        port = None
    if port is None:
        if scheme == "http":
            port = 80
        elif scheme == "https":
            port = 443
    return scheme, hostname, port


def _is_credential_header(header_name: str) -> bool:
    lowered = header_name.strip().lower()
    return any(token in lowered for token in _CREDENTIAL_HEADER_TOKENS)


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
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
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
        try:
            converted = float(value)
        except OverflowError:
            return default
        return converted if math.isfinite(converted) else default
    if isinstance(value, str):
        try:
            converted = float(value.strip())
        except (ValueError, OverflowError):
            return default
        return converted if math.isfinite(converted) else default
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


def _extract_person_attribute_schemas(spec: ExtractionSchemaSpec) -> Mapping[str, Any]:
    root_props = spec.json_schema.get("properties")
    if not isinstance(root_props, Mapping):
        return {}
    persons_schema = root_props.get("persons")
    if not isinstance(persons_schema, Mapping):
        return {}
    person_items = persons_schema.get("items")
    if not isinstance(person_items, Mapping):
        return {}
    person_props = person_items.get("properties")
    if not isinstance(person_props, Mapping):
        return {}
    attrs_schema = person_props.get("attributes")
    if not isinstance(attrs_schema, Mapping):
        return {}
    attr_props = attrs_schema.get("properties")
    return attr_props if isinstance(attr_props, Mapping) else {}


def _validate_attribute_value(value: Any, prop_schema: Any) -> Any:
    if value is None or not isinstance(prop_schema, Mapping):
        return None

    target_schema: Mapping[str, Any] | None = None
    any_of = prop_schema.get("anyOf")
    if isinstance(any_of, list):
        for branch in any_of:
            if isinstance(branch, Mapping) and branch.get("type") != "null":
                target_schema = branch
                break
    else:
        target_schema = prop_schema

    if target_schema is None:
        return None

    expected_type = target_schema.get("type")
    if expected_type == "string":
        if not isinstance(value, str):
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        enum_vals = target_schema.get("enum")
        if isinstance(enum_vals, list) and cleaned not in enum_vals:
            return None
        return cleaned

    if expected_type == "integer":
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        return None

    if expected_type == "number":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                numeric = float(value)
            except OverflowError:
                return None
            return value if math.isfinite(numeric) else None
        return None

    if expected_type == "boolean":
        return value if isinstance(value, bool) else None

    return None


def _sanitize_person_attributes(
    raw: Any,
    attr_schemas: Mapping[str, Any],
) -> dict[str, Any]:
    if not attr_schemas or not isinstance(raw, Mapping):
        return {}
    cleaned: dict[str, Any] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or key not in attr_schemas:
            continue
        validated = _validate_attribute_value(val, attr_schemas[key])
        if validated is not None:
            cleaned[key] = validated
    return cleaned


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
        elif isinstance(val, bool):
            cleaned[key.strip()] = val
        elif isinstance(val, (int, float)):
            try:
                numeric = float(val)
            except OverflowError:
                continue
            if math.isfinite(numeric):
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

    required_fields = spec.json_schema.get("required")
    if not isinstance(required_fields, list):
        raise ValueError("Invalid compiled extraction schema: missing required fields")
    for field_name in required_fields:
        if not isinstance(field_name, str) or not isinstance(data.get(field_name), list):
            raise ValueError(
                f"LLM extraction payload missing or invalid array field: '{field_name}'"
            )

    valid_factoid_types = set(spec.factoid_types)
    valid_inst_types = set(spec.institution_types)
    valid_rel_types = set(spec.relation_types)
    person_attr_schemas = _extract_person_attribute_schemas(spec)

    persons: list[ExtractedPerson] = []
    for item in data["persons"]:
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
                attributes=_sanitize_person_attributes(
                    item.get("attributes"),
                    person_attr_schemas,
                ),
            )
        )

    institutions: list[ExtractedInstitution] = []
    for item in data["institutions"]:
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
    for item in data["affiliations"]:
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
                person_patronymic=_coerce_str(item.get("person_patronymic")),
                institution_name=inst_name,
                role_title=_coerce_str(item.get("role_title")),
                start_year=start_y,
                end_year=end_y,
                quote=_coerce_str(item.get("quote")),
            )
        )

    factoids: list[ExtractedFactoid] = []
    for item in data["factoids"]:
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
                person_patronymic=_coerce_str(item.get("person_patronymic")),
                institution_name=_coerce_optional_str(item.get("institution_name")),
                year_start=y_start,
                year_end=y_end,
                confidence=confidence,
                attributes=_sanitize_attributes(item.get("attributes")),
            )
        )

    relations: list[ExtractedRelation] = []
    for item in data["relations"]:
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
                source_patronymic=_coerce_str(item.get("source_patronymic")),
                target_surname=tgt,
                target_given_name=_coerce_str(item.get("target_given_name")),
                target_patronymic=_coerce_str(item.get("target_patronymic")),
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
        resolved_base_url = (
            overrides.base_url
            if overrides is not None and overrides.base_url is not None
            else base.base_url
        )
        same_origin = _extract_origin(resolved_base_url) == _extract_origin(base.base_url)

        if same_origin:
            headers = dict(base.extra_headers)
        else:
            headers = {k: v for k, v in base.extra_headers.items() if not _is_credential_header(k)}

        body = dict(base.extra_body)
        if overrides is not None:
            if overrides.extra_headers:
                headers.update(overrides.extra_headers)
            if overrides.extra_body:
                body.update(overrides.extra_body)

        if overrides is not None and overrides.api_key is not None:
            resolved_api_key = overrides.api_key
        elif same_origin:
            resolved_api_key = base.api_key.get_secret_value()
        else:
            resolved_api_key = ""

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
            base_url=resolved_base_url,
            api_key=resolved_api_key,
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

    @staticmethod
    def _build_request(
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
