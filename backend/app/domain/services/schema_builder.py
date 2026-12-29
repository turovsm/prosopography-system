from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

_SCHEMA_NAME = "prosopography_chunk_extraction"

_DEFAULT_FACTOID_TYPES: tuple[str, ...] = (
    "birth",
    "death",
    "education",
    "career",
    "military",
    "family",
    "social_tie",
    "residence",
    "other",
)

_DEFAULT_INSTITUTION_TYPES: tuple[str, ...] = (
    "military",
    "university",
    "ministry",
    "society",
    "church",
    "other",
)

_DEFAULT_RELATION_TYPES: tuple[str, ...] = (
    "kinship",
    "colleague",
    "patronage",
    "correspondence",
    "co_member",
    "other",
)

_ALLOWED_ATTR_TYPES = frozenset({"string", "integer", "number", "boolean"})
_MAX_CUSTOM_ATTRIBUTES = 50
_MAX_ENUM_VALUES = 100
_MAX_IDENTIFIER_LEN = 64
_MAX_DESCRIPTION_LEN = 300
_MAX_PROMPT_HINT_LEN = 2000


@dataclass(frozen=True, slots=True)
class ExtractionSchemaSpec:
    schema_name: str
    json_schema: dict[str, Any]
    system_prompt: str
    factoid_types: tuple[str, ...]
    institution_types: tuple[str, ...]
    relation_types: tuple[str, ...]
    custom_attribute_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AttributeSpec:
    expected_type: str
    enum_values: frozenset[str] | None = None


def extract_attribute_specs(
    schema_config: Mapping[str, Any],
    *,
    key_normalizer: Callable[[str], str] | None = None,
    fallback_unsupported_to_string: bool = False,
) -> dict[str, AttributeSpec]:
    """Parse workspace schema_config attribute definitions into typed AttributeSpec entries."""
    raw_attrs = schema_config.get("attributes")
    if not isinstance(raw_attrs, list):
        raw_attrs = schema_config.get("person_attributes")
    if not isinstance(raw_attrs, list):
        return {}

    normalize = key_normalizer or str.strip
    specs: dict[str, AttributeSpec] = {}
    for item in raw_attrs:
        if isinstance(item, str) and item.strip():
            specs[normalize(item)] = AttributeSpec(expected_type="string")
        elif isinstance(item, Mapping):
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                raw_type = item.get("type", "string")
                if fallback_unsupported_to_string:
                    expected_type = (
                        raw_type
                        if isinstance(raw_type, str) and raw_type in _ALLOWED_ATTR_TYPES
                        else "string"
                    )
                else:
                    expected_type = raw_type if isinstance(raw_type, str) else "string"
                raw_enum = item.get("enum")
                enum_vals = (
                    frozenset(
                        [v.strip() for v in raw_enum if isinstance(v, str) and v.strip()][
                            :_MAX_ENUM_VALUES
                        ]
                    )
                    if isinstance(raw_enum, list) and expected_type == "string"
                    else None
                )
                specs[normalize(name)] = AttributeSpec(
                    expected_type=expected_type,
                    enum_values=enum_vals if enum_vals else None,
                )
    return specs


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def _clean_identifier(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > _MAX_IDENTIFIER_LEN:
        return None
    if any(ord(ch) < 32 for ch in cleaned) or "." in cleaned or "$" in cleaned:
        return None
    return cleaned


def _merge_type_vocab(
    defaults: tuple[str, ...],
    schema_config: Mapping[str, Any],
    keys: tuple[str, ...],
) -> tuple[str, ...]:
    merged: list[str] = list(defaults)
    seen = set(defaults)
    for key in keys:
        raw_values = schema_config.get(key)
        if not isinstance(raw_values, list):
            continue
        for item in raw_values:
            cleaned = _clean_identifier(item)
            if cleaned is None:
                continue
            normalized = cleaned.lower()
            if normalized not in seen and len(merged) < _MAX_ENUM_VALUES:
                merged.append(normalized)
                seen.add(normalized)
    return tuple(merged)


def _build_custom_attribute_properties(
    schema_config: Mapping[str, Any],
) -> tuple[dict[str, Any], tuple[str, ...]]:
    raw_attrs = schema_config.get("attributes")
    if not isinstance(raw_attrs, list):
        raw_attrs = schema_config.get("person_attributes")
    if not isinstance(raw_attrs, list):
        return {}, ()

    properties: dict[str, Any] = {}
    ordered_names: list[str] = []

    for item in raw_attrs:
        if len(ordered_names) >= _MAX_CUSTOM_ATTRIBUTES:
            break
        if isinstance(item, str):
            name = _clean_identifier(item)
            if name is None or name in properties:
                continue
            properties[name] = _nullable({"type": "string"})
            ordered_names.append(name)
        elif isinstance(item, Mapping):
            name = _clean_identifier(item.get("name"))
            if name is None or name in properties:
                continue
            raw_type = item.get("type", "string")
            json_type = (
                raw_type
                if isinstance(raw_type, str) and raw_type in _ALLOWED_ATTR_TYPES
                else "string"
            )
            base_prop: dict[str, Any] = {"type": json_type}

            raw_enum = item.get("enum")
            if isinstance(raw_enum, list) and json_type == "string":
                enum_vals = [v.strip() for v in raw_enum if isinstance(v, str) and v.strip()][
                    :_MAX_ENUM_VALUES
                ]
                if enum_vals:
                    base_prop["enum"] = enum_vals

            prop_schema = _nullable(base_prop)
            raw_desc = item.get("description")
            if isinstance(raw_desc, str) and raw_desc.strip():
                prop_schema["description"] = raw_desc.strip()[:_MAX_DESCRIPTION_LEN]

            properties[name] = prop_schema
            ordered_names.append(name)

    return properties, tuple(ordered_names)


def _strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties.keys()),
        "additionalProperties": False,
    }


def build_extraction_schema(schema_config: Mapping[str, Any]) -> ExtractionSchemaSpec:
    """Compile a workspace's dynamic schema_config into a strict JSON Schema and prompt."""
    factoid_types = _merge_type_vocab(
        _DEFAULT_FACTOID_TYPES,
        schema_config,
        ("factoid_types", "custom_events", "event_types"),
    )
    institution_types = _merge_type_vocab(
        _DEFAULT_INSTITUTION_TYPES,
        schema_config,
        ("institution_types",),
    )
    relation_types = _merge_type_vocab(
        _DEFAULT_RELATION_TYPES,
        schema_config,
        ("relation_types",),
    )
    attr_properties, attr_names = _build_custom_attribute_properties(schema_config)

    person_props: dict[str, Any] = {
        "surname": {"type": "string"},
        "given_name": {"type": "string"},
        "patronymic": {"type": "string"},
        "birth_year_min": _nullable({"type": "integer"}),
        "birth_year_max": _nullable({"type": "integer"}),
        "death_year_min": _nullable({"type": "integer"}),
        "death_year_max": _nullable({"type": "integer"}),
    }
    if attr_properties:
        person_props["attributes"] = _strict_object(attr_properties)

    institution_props: dict[str, Any] = {
        "name": {"type": "string"},
        "institution_type": {"type": "string", "enum": list(institution_types)},
        "location": {"type": "string"},
    }

    affiliation_props: dict[str, Any] = {
        "person_surname": {"type": "string"},
        "person_given_name": {"type": "string"},
        "person_patronymic": {"type": "string"},
        "institution_name": {"type": "string"},
        "role_title": {"type": "string"},
        "start_year": _nullable({"type": "integer"}),
        "end_year": _nullable({"type": "integer"}),
        "quote": {"type": "string"},
    }

    factoid_props: dict[str, Any] = {
        "factoid_type": {"type": "string", "enum": list(factoid_types)},
        "summary": {"type": "string"},
        "quote": {"type": "string"},
        "person_surname": _nullable({"type": "string"}),
        "person_given_name": {"type": "string"},
        "person_patronymic": {"type": "string"},
        "institution_name": _nullable({"type": "string"}),
        "year_start": _nullable({"type": "integer"}),
        "year_end": _nullable({"type": "integer"}),
        "confidence": {"type": "number"},
    }

    relation_props: dict[str, Any] = {
        "source_surname": {"type": "string"},
        "source_given_name": {"type": "string"},
        "source_patronymic": {"type": "string"},
        "target_surname": {"type": "string"},
        "target_given_name": {"type": "string"},
        "target_patronymic": {"type": "string"},
        "relation_type": {"type": "string", "enum": list(relation_types)},
        "quote": {"type": "string"},
        "weight": {"type": "number"},
    }

    root_schema = _strict_object(
        {
            "persons": {"type": "array", "items": _strict_object(person_props)},
            "institutions": {"type": "array", "items": _strict_object(institution_props)},
            "affiliations": {"type": "array", "items": _strict_object(affiliation_props)},
            "factoids": {"type": "array", "items": _strict_object(factoid_props)},
            "relations": {"type": "array", "items": _strict_object(relation_props)},
        }
    )

    prompt_lines = [
        "You are a precision historical prosopography extraction engine.",
        "Extract structured persons, institutions, affiliations, factoids, and interpersonal "
        "relations strictly from the provided historical source text.",
        "Rules:",
        "1. Never invent facts, names, dates, or attributes absent from the text; use null or "
        "empty string when unknown.",
        "2. Every 'quote' field MUST be a verbatim substring copied from the source text "
        "(preserving original spelling and punctuation) that proves the extracted fact.",
        "3. Use integer years only; if a date is approximate or a span, fill min/max or "
        "year_start/year_end accordingly.",
        f"4. Allowed factoid_type values: {', '.join(factoid_types)}.",
        f"5. Allowed institution_type values: {', '.join(institution_types)}.",
        f"6. Allowed relation_type values: {', '.join(relation_types)}.",
    ]
    if attr_names:
        prompt_lines.append(
            f"7. Extract these custom person attributes when mentioned: {', '.join(attr_names)}."
        )

    raw_hint = schema_config.get("system_prompt_hint")
    if isinstance(raw_hint, str) and raw_hint.strip():
        prompt_lines.append(f"Researcher context: {raw_hint.strip()[:_MAX_PROMPT_HINT_LEN]}")

    return ExtractionSchemaSpec(
        schema_name=_SCHEMA_NAME,
        json_schema=root_schema,
        system_prompt="\n".join(prompt_lines),
        factoid_types=factoid_types,
        institution_types=institution_types,
        relation_types=relation_types,
        custom_attribute_names=attr_names,
    )
