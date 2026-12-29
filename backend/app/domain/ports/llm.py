from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


@dataclass(frozen=True, slots=True)
class ExtractedPerson:
    surname: str
    given_name: str = ""
    patronymic: str = ""
    birth_year_min: int | None = None
    birth_year_max: int | None = None
    death_year_min: int | None = None
    death_year_max: int | None = None
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExtractedInstitution:
    name: str
    institution_type: str = "other"
    location: str = ""


@dataclass(frozen=True, slots=True)
class ExtractedAffiliation:
    person_surname: str
    institution_name: str
    person_given_name: str = ""
    person_patronymic: str = ""
    role_title: str = ""
    start_year: int | None = None
    end_year: int | None = None
    quote: str = ""


@dataclass(frozen=True, slots=True)
class ExtractedFactoid:
    factoid_type: str
    summary: str
    quote: str
    person_surname: str | None = None
    person_given_name: str = ""
    person_patronymic: str = ""
    institution_name: str | None = None
    year_start: int | None = None
    year_end: int | None = None
    confidence: float = 1.0
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExtractedRelation:
    source_surname: str
    target_surname: str
    relation_type: str
    source_given_name: str = ""
    source_patronymic: str = ""
    target_given_name: str = ""
    target_patronymic: str = ""
    quote: str = ""
    weight: float = 1.0


@dataclass(frozen=True, slots=True)
class ChunkExtractionResult:
    persons: tuple[ExtractedPerson, ...] = ()
    institutions: tuple[ExtractedInstitution, ...] = ()
    affiliations: tuple[ExtractedAffiliation, ...] = ()
    factoids: tuple[ExtractedFactoid, ...] = ()
    relations: tuple[ExtractedRelation, ...] = ()


@dataclass(frozen=True, slots=True)
class LLMOverrideConfig:
    provider_type: Literal["openai_compatible", "ollama_native"] | None = None
    guided_decoding_mode: (
        Literal["json_schema", "vllm_guided_json", "ollama_format", "json_object"] | None
    ) = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    extra_headers: dict[str, str] | None = None
    extra_body: dict[str, Any] | None = None


class FactoidExtractorPort(Protocol):
    async def extract_chunk(
        self,
        chunk_text: str,
        *,
        schema_config: Mapping[str, Any],
        overrides: LLMOverrideConfig | None = None,
    ) -> ChunkExtractionResult: ...
