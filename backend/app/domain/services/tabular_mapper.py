import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.domain.exceptions import ValidationError
from app.domain.ports.llm import (
    ChunkExtractionResult,
    ExtractedAffiliation,
    ExtractedFactoid,
    ExtractedInstitution,
    ExtractedPerson,
)

_YEAR_RE = re.compile(r"\b(\d{3,4})\b")
_STRICT_INT_RE = re.compile(r"^[+-]?[0-9]+$")

# Ordered tuples define deterministic lookup priority when multiple alias columns coexist.
_FULL_NAME_ALIASES: tuple[str, ...] = (
    "full_name",
    "fio",
    "фио",
    "name_full",
    "person",
    "персона",
)
_SURNAME_ALIASES: tuple[str, ...] = ("surname", "фамилия", "last_name", "family_name")
_GIVEN_NAME_ALIASES: tuple[str, ...] = ("given_name", "имя", "first_name")
_PATRONYMIC_ALIASES: tuple[str, ...] = ("patronymic", "отчество", "middle_name")

_BIRTH_YEAR_ALIASES: tuple[str, ...] = (
    "birth_year",
    "год_рождения",
    "birth",
    "born",
    "рождение",
    "г.р.",
)
_BIRTH_MIN_ALIASES: tuple[str, ...] = ("birth_year_min", "год_рождения_мин")
_BIRTH_MAX_ALIASES: tuple[str, ...] = ("birth_year_max", "год_рождения_макс")

_DEATH_YEAR_ALIASES: tuple[str, ...] = (
    "death_year",
    "год_смерти",
    "death",
    "died",
    "смерть",
    "г.с.",
)
_DEATH_MIN_ALIASES: tuple[str, ...] = ("death_year_min", "год_смерти_мин")
_DEATH_MAX_ALIASES: tuple[str, ...] = ("death_year_max", "год_смерти_макс")

_INSTITUTION_ALIASES: tuple[str, ...] = (
    "institution",
    "учреждение",
    "organization",
    "организация",
    "org",
    "regiment",
    "полк",
    "university",
    "университет",
    "место_службы",
)
_INSTITUTION_TYPE_ALIASES: tuple[str, ...] = ("institution_type", "тип_учреждения", "org_type")
_LOCATION_ALIASES: tuple[str, ...] = ("location", "город", "city", "place", "место", "губерния")
_ROLE_TITLE_ALIASES: tuple[str, ...] = (
    "role_title",
    "должность",
    "role",
    "position",
    "rank_title",
)
_START_YEAR_ALIASES: tuple[str, ...] = ("start_year", "год_начала", "from_year", "начало")
_END_YEAR_ALIASES: tuple[str, ...] = ("end_year", "год_окончания", "to_year", "окончание")
_PERIOD_ALIASES: tuple[str, ...] = ("period", "годы_службы", "service_years", "период")

_FACTOID_SUMMARY_ALIASES: tuple[str, ...] = (
    "summary",
    "событие",
    "event",
    "factoid",
    "biography",
    "биография",
    "notes",
    "примечание",
)
_FACTOID_TYPE_ALIASES: tuple[str, ...] = ("factoid_type", "тип_события", "event_type")

_KNOWN_CORE_ALIASES: frozenset[str] = frozenset(
    _FULL_NAME_ALIASES
    + _SURNAME_ALIASES
    + _GIVEN_NAME_ALIASES
    + _PATRONYMIC_ALIASES
    + _BIRTH_YEAR_ALIASES
    + _BIRTH_MIN_ALIASES
    + _BIRTH_MAX_ALIASES
    + _DEATH_YEAR_ALIASES
    + _DEATH_MIN_ALIASES
    + _DEATH_MAX_ALIASES
    + _INSTITUTION_ALIASES
    + _INSTITUTION_TYPE_ALIASES
    + _LOCATION_ALIASES
    + _ROLE_TITLE_ALIASES
    + _START_YEAR_ALIASES
    + _END_YEAR_ALIASES
    + _PERIOD_ALIASES
    + _FACTOID_SUMMARY_ALIASES
    + _FACTOID_TYPE_ALIASES
)


@dataclass(frozen=True, slots=True)
class _AttrSpec:
    expected_type: str
    enum_values: frozenset[str] | None = None


def _normalize_header(header: str) -> str:
    return re.sub(r"\s+", "_", header.strip().lower())


def _parse_year_range(raw: str | None) -> tuple[int | None, int | None]:
    if not raw:
        return None, None
    matches = [int(m) for m in _YEAR_RE.findall(raw)]
    if not matches:
        return None, None
    if len(matches) == 1:
        return matches[0], matches[0]
    y_min, y_max = matches[0], matches[1]
    return (y_min, y_max) if y_min <= y_max else (y_max, y_min)


def _parse_single_year(raw: str | None) -> int | None:
    if not raw:
        return None
    match = _YEAR_RE.search(raw)
    return int(match.group(1)) if match else None


def _normalize_pair(
    min_year: int | None,
    max_year: int | None,
) -> tuple[int | None, int | None]:
    if min_year is not None and max_year is not None and min_year > max_year:
        return max_year, min_year
    return min_year, max_year


def _extract_attr_specs(schema_config: Mapping[str, Any]) -> dict[str, _AttrSpec]:
    raw_attrs = schema_config.get("attributes")
    if not isinstance(raw_attrs, list):
        raw_attrs = schema_config.get("person_attributes")
    if not isinstance(raw_attrs, list):
        return {}

    specs: dict[str, _AttrSpec] = {}
    for item in raw_attrs:
        if isinstance(item, str) and item.strip():
            specs[_normalize_header(item)] = _AttrSpec(expected_type="string")
        elif isinstance(item, Mapping):
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                raw_type = item.get("type", "string")
                expected_type = raw_type if isinstance(raw_type, str) else "string"
                raw_enum = item.get("enum")
                enum_vals = (
                    frozenset(v.strip() for v in raw_enum if isinstance(v, str) and v.strip())
                    if isinstance(raw_enum, list) and expected_type == "string"
                    else None
                )
                specs[_normalize_header(name)] = _AttrSpec(
                    expected_type=expected_type,
                    enum_values=enum_vals if enum_vals else None,
                )
    return specs


def _coerce_attr_value(raw_value: str, spec: _AttrSpec, *, field_name: str) -> Any:
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    if spec.expected_type == "integer":
        if not _STRICT_INT_RE.match(cleaned):
            raise ValidationError(
                f"Invalid integer value for attribute '{field_name}': {cleaned!r}",
                code="invalid_tabular_attribute_value",
            )
        return int(cleaned)
    if spec.expected_type == "number":
        try:
            numeric = float(cleaned.replace(",", "."))
        except (ValueError, OverflowError) as exc:
            raise ValidationError(
                f"Invalid numeric value for attribute '{field_name}': {cleaned!r}",
                code="invalid_tabular_attribute_value",
            ) from exc
        if not math.isfinite(numeric):
            raise ValidationError(
                f"Non-finite numeric value for attribute '{field_name}': {cleaned!r}",
                code="invalid_tabular_attribute_value",
            )
        return numeric
    if spec.expected_type == "boolean":
        lowered = cleaned.lower()
        if lowered in {"true", "1", "yes", "да"}:
            return True
        if lowered in {"false", "0", "no", "нет"}:
            return False
        raise ValidationError(
            f"Invalid boolean value for attribute '{field_name}': {cleaned!r}",
            code="invalid_tabular_attribute_value",
        )
    if spec.enum_values is not None and cleaned not in spec.enum_values:
        raise ValidationError(
            f"Value {cleaned!r} is not allowed for enum attribute '{field_name}'",
            code="invalid_tabular_attribute_value",
        )
    return cleaned


def _row_to_canonical_quote(row: Mapping[str, str]) -> str:
    parts = [f"{k}: {v}" for k, v in row.items() if v]
    return "; ".join(parts).replace("\r\n", "\n")


def _lookup_first(normalized_row: Mapping[str, str], aliases: Sequence[str]) -> str:
    for alias in aliases:
        val = normalized_row.get(alias)
        if val:
            return val
    return ""


def map_tabular_rows_to_extraction(
    rows: Sequence[Mapping[str, str]],
    *,
    schema_config: Mapping[str, Any],
) -> ChunkExtractionResult:
    """Deterministically map CSV/XLSX/JSON rows to structured prosopography entities."""
    attr_specs = _extract_attr_specs(schema_config)
    default_spec = _AttrSpec(expected_type="string")

    persons: list[ExtractedPerson] = []
    institutions_by_key: dict[str, ExtractedInstitution] = {}
    affiliations: list[ExtractedAffiliation] = []
    factoids: list[ExtractedFactoid] = []

    for row in rows:
        if not row:
            continue

        normalized_row: dict[str, str] = {}
        raw_by_norm_key: dict[str, tuple[str, str]] = {}
        for orig_key, orig_val in row.items():
            clean_val = orig_val.replace("\r\n", "\n").strip()
            if not clean_val:
                continue
            norm_key = _normalize_header(orig_key)
            if norm_key not in normalized_row:
                normalized_row[norm_key] = clean_val
                raw_by_norm_key[norm_key] = (orig_key.strip(), clean_val)

        if not normalized_row:
            continue

        quote = _row_to_canonical_quote(row)

        # 1. Name fields (explicit columns take priority over split ФИО/full_name)
        surname = _lookup_first(normalized_row, _SURNAME_ALIASES)
        given_name = _lookup_first(normalized_row, _GIVEN_NAME_ALIASES)
        patronymic = _lookup_first(normalized_row, _PATRONYMIC_ALIASES)

        full_name = _lookup_first(normalized_row, _FULL_NAME_ALIASES)
        if full_name and not surname:
            tokens = full_name.split()
            if len(tokens) >= 1:
                surname = tokens[0]
            if len(tokens) >= 2 and not given_name:
                given_name = tokens[1]
            if len(tokens) >= 3 and not patronymic:
                patronymic = " ".join(tokens[2:])

        # 2. Lifespan years
        b_min, b_max = _parse_year_range(_lookup_first(normalized_row, _BIRTH_YEAR_ALIASES))
        explicit_b_min = _parse_single_year(_lookup_first(normalized_row, _BIRTH_MIN_ALIASES))
        explicit_b_max = _parse_single_year(_lookup_first(normalized_row, _BIRTH_MAX_ALIASES))
        if explicit_b_min is not None:
            b_min = explicit_b_min
        if explicit_b_max is not None:
            b_max = explicit_b_max
        b_min, b_max = _normalize_pair(b_min, b_max)

        d_min, d_max = _parse_year_range(_lookup_first(normalized_row, _DEATH_YEAR_ALIASES))
        explicit_d_min = _parse_single_year(_lookup_first(normalized_row, _DEATH_MIN_ALIASES))
        explicit_d_max = _parse_single_year(_lookup_first(normalized_row, _DEATH_MAX_ALIASES))
        if explicit_d_min is not None:
            d_min = explicit_d_min
        if explicit_d_max is not None:
            d_max = explicit_d_max
        d_min, d_max = _normalize_pair(d_min, d_max)

        # 3. Custom / extra attributes (strictly validated against schema_config types)
        attributes: dict[str, Any] = {}
        for norm_key, (orig_key, val) in raw_by_norm_key.items():
            if norm_key in _KNOWN_CORE_ALIASES:
                continue
            spec = attr_specs.get(norm_key, default_spec)
            coerced = _coerce_attr_value(val, spec, field_name=orig_key)
            if coerced is not None:
                attributes[orig_key] = coerced

        if surname:
            persons.append(
                ExtractedPerson(
                    surname=surname,
                    given_name=given_name,
                    patronymic=patronymic,
                    birth_year_min=b_min,
                    birth_year_max=b_max,
                    death_year_min=d_min,
                    death_year_max=d_max,
                    attributes=attributes,
                )
            )

        # 4. Institution & Affiliation
        inst_name = _lookup_first(normalized_row, _INSTITUTION_ALIASES)
        inst_type = _lookup_first(normalized_row, _INSTITUTION_TYPE_ALIASES).lower() or "other"
        location = _lookup_first(normalized_row, _LOCATION_ALIASES)
        role_title = _lookup_first(normalized_row, _ROLE_TITLE_ALIASES)

        p_start, p_end = _parse_year_range(_lookup_first(normalized_row, _PERIOD_ALIASES))
        explicit_start = _parse_single_year(_lookup_first(normalized_row, _START_YEAR_ALIASES))
        explicit_end = _parse_single_year(_lookup_first(normalized_row, _END_YEAR_ALIASES))
        if explicit_start is not None:
            p_start = explicit_start
        if explicit_end is not None:
            p_end = explicit_end
        p_start, p_end = _normalize_pair(p_start, p_end)

        if inst_name:
            inst_key = inst_name.lower()
            if inst_key not in institutions_by_key:
                institutions_by_key[inst_key] = ExtractedInstitution(
                    name=inst_name,
                    institution_type=inst_type,
                    location=location,
                )
            if surname:
                affiliations.append(
                    ExtractedAffiliation(
                        person_surname=surname,
                        person_given_name=given_name,
                        person_patronymic=patronymic,
                        institution_name=inst_name,
                        role_title=role_title,
                        start_year=p_start,
                        end_year=p_end,
                        quote=quote,
                    )
                )

        # 5. Factoid (explicit event/summary column, or deterministic biography record)
        summary = _lookup_first(normalized_row, _FACTOID_SUMMARY_ALIASES)
        factoid_type = _lookup_first(normalized_row, _FACTOID_TYPE_ALIASES).lower() or "other"
        if summary and quote:
            factoids.append(
                ExtractedFactoid(
                    factoid_type=factoid_type,
                    summary=summary,
                    quote=quote,
                    person_surname=surname or None,
                    person_given_name=given_name,
                    person_patronymic=patronymic,
                    institution_name=inst_name or None,
                    year_start=p_start,
                    year_end=p_end,
                    confidence=1.0,
                )
            )
        elif surname and quote:
            auto_summary = (
                f"{surname} {given_name}".strip()
                + (f" — {role_title}" if role_title else "")
                + (f" ({inst_name})" if inst_name else "")
            )
            factoids.append(
                ExtractedFactoid(
                    factoid_type="career" if inst_name else "other",
                    summary=auto_summary,
                    quote=quote,
                    person_surname=surname,
                    person_given_name=given_name,
                    person_patronymic=patronymic,
                    institution_name=inst_name or None,
                    year_start=p_start or b_min,
                    year_end=p_end or d_max,
                    confidence=1.0,
                )
            )

    return ChunkExtractionResult(
        persons=tuple(persons),
        institutions=tuple(institutions_by_key.values()),
        affiliations=tuple(affiliations),
        factoids=tuple(factoids),
        relations=(),
    )
