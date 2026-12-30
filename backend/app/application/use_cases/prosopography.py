import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

from app.application.dto.prosopography import (
    CreateAffiliationInput,
    CreateFactoidInput,
    CreateInstitutionInput,
    CreatePersonInput,
    CreateRelationInput,
    DocumentProvenanceDTO,
    DocumentProvenanceEntryDTO,
    FactoidWithSpansDTO,
    InstitutionDetailDTO,
    ListAffiliationsQuery,
    ListFactoidsQuery,
    ListInstitutionsQuery,
    ListPersonsQuery,
    ListRelationsQuery,
    ManualProvenanceSpanInput,
    PaginatedResult,
    PersonDetailDTO,
    Unset,
    UnsetType,
    UpdateAffiliationInput,
    UpdateFactoidInput,
    UpdateInstitutionInput,
    UpdatePersonInput,
    UpdateRelationInput,
)
from app.application.use_cases._quota_helpers import resolve_max_persons_per_workspace
from app.domain.entities.prosopography import (
    Affiliation,
    Factoid,
    Institution,
    Person,
    PersonRelation,
    ProvenanceSpan,
)
from app.domain.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.domain.ports.compute import TextProcessorPort
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.services.schema_builder import AttributeSpec, extract_attribute_specs
from app.domain.value_objects.common import TextSpan, YearRange

_MAX_SURNAME_CHARS = 200
_MAX_PHONETIC_CHARS = 64
_MAX_INSTITUTION_NAME_CHARS = 300
_MAX_TYPE_CHARS = 100
_MAX_LOCATION_CHARS = 255
_MAX_ROLE_TITLE_CHARS = 255
_MAX_SUMMARY_CHARS = 4000
_MAX_ATTR_KEY_CHARS = 64
_MAX_ATTR_COUNT = 100
_DETAIL_RELATED_LIMIT = 500
_MAX_PG_INT32 = 2_147_483_647


async def _require_active_persons(
    uow: UnitOfWorkPort, workspace_id: UUID, person_ids: Sequence[UUID]
) -> None:
    persons = await uow.prosopography.lock_persons_for_reference(workspace_id, person_ids)
    if any(person_id not in persons for person_id in person_ids):
        raise NotFoundError("Person not found", code="person_not_found")
    if any(person.is_merged for person in persons.values()):
        raise ConflictError("Cannot attach references to a merged person", code="person_is_merged")


def resolve_unset[T](incoming: T | Unset, current: T) -> T:
    return current if isinstance(incoming, UnsetType) else incoming


def validate_year_range(min_year: int | None, max_year: int | None) -> YearRange:
    try:
        return YearRange(min_year=min_year, max_year=max_year)
    except ValueError as exc:
        raise ValidationError(str(exc), code="invalid_year_range") from exc


def validate_positive_weight(weight: float) -> float:
    if isinstance(weight, bool) or not math.isfinite(weight) or weight <= 0.0:
        raise ValidationError("weight must be a finite positive number", code="invalid_weight")
    return float(weight)


def validate_confidence(confidence: float) -> float:
    if (
        isinstance(confidence, bool)
        or not math.isfinite(confidence)
        or not (0.0 <= confidence <= 1.0)
    ):
        raise ValidationError(
            "confidence must be a finite number between 0.0 and 1.0",
            code="invalid_confidence",
        )
    return float(confidence)


def _require_non_empty_text(
    value: str,
    *,
    field_name: str,
    max_len: int,
    lowercase: bool = False,
) -> str:
    cleaned = value.strip()
    if lowercase:
        cleaned = cleaned.lower()
    if not cleaned:
        raise ValidationError(f"'{field_name}' must not be empty", code=f"empty_{field_name}")
    if len(cleaned) > max_len:
        raise ValidationError(
            f"'{field_name}' must not exceed {max_len} characters",
            code=f"{field_name}_too_long",
        )
    return cleaned


def _clean_optional_text(
    value: str,
    *,
    field_name: str,
    max_len: int,
    lowercase: bool = False,
) -> str:
    cleaned = value.strip()
    if lowercase:
        cleaned = cleaned.lower()
    if len(cleaned) > max_len:
        raise ValidationError(
            f"'{field_name}' must not exceed {max_len} characters",
            code=f"{field_name}_too_long",
        )
    return cleaned


def _validate_declared_attr(key: str, value: Any, spec: AttributeSpec) -> Any:
    if spec.expected_type == "integer":
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        raise ValidationError(
            f"Attribute '{key}' must be an integer",
            code="invalid_attribute_value",
        )

    if spec.expected_type == "number":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                numeric = float(value)
            except OverflowError as exc:
                raise ValidationError(
                    f"Attribute '{key}' numeric value overflowed",
                    code="invalid_attribute_value",
                ) from exc
            if math.isfinite(numeric):
                return value
        raise ValidationError(
            f"Attribute '{key}' must be a finite number",
            code="invalid_attribute_value",
        )

    if spec.expected_type == "boolean":
        if isinstance(value, bool):
            return value
        raise ValidationError(
            f"Attribute '{key}' must be a boolean",
            code="invalid_attribute_value",
        )

    # Default / unsupported schema types fall back to string (matching schema_builder.py).
    if not isinstance(value, str):
        raise ValidationError(
            f"Attribute '{key}' must be a string",
            code="invalid_attribute_value",
        )
    cleaned = value.strip()
    if not cleaned:
        return None
    if spec.enum_values is not None and cleaned not in spec.enum_values:
        raise ValidationError(
            f"Value {cleaned!r} is not allowed for enum attribute '{key}'",
            code="invalid_attribute_value",
        )
    return cleaned


def validate_and_sanitize_attributes(
    raw_attrs: Mapping[str, Any],
    *,
    schema_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Enforce declared schema_config types/enums while allowing finite scalar ad-hoc notes."""
    if len(raw_attrs) > _MAX_ATTR_COUNT:
        raise ValidationError(
            f"Attributes must not contain more than {_MAX_ATTR_COUNT} entries",
            code="too_many_attributes",
        )

    specs = (
        extract_attribute_specs(schema_config, fallback_unsupported_to_string=True)
        if schema_config is not None
        else {}
    )
    cleaned: dict[str, Any] = {}

    for raw_key, value in raw_attrs.items():
        if not isinstance(raw_key, str):
            raise ValidationError("Attribute keys must be strings", code="invalid_attribute_key")
        key = raw_key.strip()
        if not key or len(key) > _MAX_ATTR_KEY_CHARS or any(ord(ch) < 32 for ch in key):
            raise ValidationError(
                f"Invalid attribute key: {raw_key!r}",
                code="invalid_attribute_key",
            )
        if value is None:
            continue

        spec = specs.get(key)
        if spec is not None:
            validated = _validate_declared_attr(key, value, spec)
            if validated is not None:
                cleaned[key] = validated
            continue

        if isinstance(value, str):
            stripped = value.strip()
            if stripped:
                cleaned[key] = stripped
        elif isinstance(value, bool):
            cleaned[key] = value
        elif isinstance(value, (int, float)):
            try:
                numeric = float(value)
            except OverflowError as exc:
                raise ValidationError(
                    f"Attribute '{key}' numeric value overflowed",
                    code="invalid_attribute_value",
                ) from exc
            if not math.isfinite(numeric):
                raise ValidationError(
                    f"Attribute '{key}' must be finite",
                    code="invalid_attribute_value",
                )
            cleaned[key] = value
        else:
            raise ValidationError(
                f"Attribute '{key}' must be a scalar value (string, number, or boolean)",
                code="invalid_attribute_value",
            )

    return cleaned


def _build_manual_spans(
    *,
    workspace_id: UUID,
    factoid_id: UUID,
    document_id: UUID,
    document_char_count: int,
    inputs: tuple[ManualProvenanceSpanInput, ...],
) -> list[ProvenanceSpan]:
    spans: list[ProvenanceSpan] = []
    for item in inputs:
        quote_text = _require_non_empty_text(
            item.quote_text,
            field_name="quote_text",
            max_len=_MAX_SUMMARY_CHARS,
        )
        if item.char_start < 0 or item.char_end <= item.char_start:
            raise ValidationError(
                "Provenance span must satisfy 0 <= char_start < char_end",
                code="invalid_provenance_span",
            )
        if item.char_end > document_char_count:
            raise ValidationError(
                "Provenance span char_end exceeds document length",
                code="invalid_provenance_span",
            )
        if item.edit_distance < 0 or item.edit_distance > _MAX_PG_INT32:
            raise ValidationError(
                f"edit_distance must be between 0 and {_MAX_PG_INT32}",
                code="invalid_provenance_span",
            )
        similarity = validate_confidence(item.similarity)
        spans.append(
            ProvenanceSpan(
                id=uuid4(),
                workspace_id=workspace_id,
                factoid_id=factoid_id,
                document_id=document_id,
                chunk_id=item.chunk_id,
                quote_text=quote_text,
                span=TextSpan(char_start=item.char_start, char_end=item.char_end),
                edit_distance=item.edit_distance,
                similarity=similarity,
            )
        )
    return spans


# ==============================================================================
# Persons
# ==============================================================================


class ListPersonsUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        text_processor: TextProcessorPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._text_processor = text_processor

    async def execute(self, query: ListPersonsQuery) -> PaginatedResult[Person]:
        norm_query: str | None = None
        if query.query and query.query.strip():
            norm_query = self._text_processor.normalize_historical_ru(query.query.strip())

        async with self._uow_factory() as uow:
            items, total = await uow.prosopography.list_persons(
                query.workspace_id,
                query_normalized=norm_query,
                include_merged=query.include_merged,
                birth_year_from=query.birth_year_from,
                birth_year_to=query.birth_year_to,
                death_year_from=query.death_year_from,
                death_year_to=query.death_year_to,
                limit=query.limit,
                offset=query.offset,
            )
        return PaginatedResult(
            items=tuple(items),
            total=total,
            limit=query.limit,
            offset=query.offset,
        )


class GetPersonDetailUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, person_id: UUID) -> PersonDetailDTO:
        async with self._uow_factory() as uow:
            person = await uow.prosopography.get_person_by_id(workspace_id, person_id)
            if person is None:
                raise NotFoundError("Person not found", code="person_not_found")

            affiliations, affiliations_total = await uow.prosopography.list_affiliations(
                workspace_id,
                person_id=person_id,
                limit=_DETAIL_RELATED_LIMIT,
                offset=0,
            )
            factoids, factoids_total = await uow.prosopography.list_factoids(
                workspace_id,
                person_id=person_id,
                limit=_DETAIL_RELATED_LIMIT,
                offset=0,
            )
            spans = await uow.prosopography.list_provenance_spans_for_factoids(
                workspace_id,
                [f.id for f in factoids],
            )
            relations, relations_total = await uow.prosopography.list_relations(
                workspace_id,
                person_id=person_id,
                limit=_DETAIL_RELATED_LIMIT,
                offset=0,
            )

        spans_by_factoid: dict[UUID, list[ProvenanceSpan]] = {}
        for span in spans:
            spans_by_factoid.setdefault(span.factoid_id, []).append(span)

        factoids_with_spans = tuple(
            FactoidWithSpansDTO(
                factoid=factoid,
                provenance_spans=tuple(spans_by_factoid.get(factoid.id, ())),
            )
            for factoid in factoids
        )
        return PersonDetailDTO(
            person=person,
            affiliations=tuple(affiliations),
            affiliations_total=affiliations_total,
            factoids=factoids_with_spans,
            factoids_total=factoids_total,
            relations=tuple(relations),
            relations_total=relations_total,
        )


class CreatePersonUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        text_processor: TextProcessorPort,
        *,
        free_max_persons: int,
        pro_max_persons: int,
    ) -> None:
        self._uow_factory = uow_factory
        self._text_processor = text_processor
        self._free_max_persons = free_max_persons
        self._pro_max_persons = pro_max_persons

    async def execute(self, data: CreatePersonInput) -> Person:
        surname = _require_non_empty_text(
            data.surname,
            field_name="surname",
            max_len=_MAX_SURNAME_CHARS,
        )
        given_name = _clean_optional_text(
            data.given_name,
            field_name="given_name",
            max_len=_MAX_SURNAME_CHARS,
        )
        patronymic = _clean_optional_text(
            data.patronymic,
            field_name="patronymic",
            max_len=_MAX_SURNAME_CHARS,
        )
        birth = validate_year_range(data.birth_year_min, data.birth_year_max)
        death = validate_year_range(data.death_year_min, data.death_year_max)

        surname_normalized = self._text_processor.normalize_historical_ru(surname)[
            :_MAX_SURNAME_CHARS
        ]
        if not surname_normalized:
            raise ValidationError("Surname contains no searchable characters", code="empty_surname")
        surname_phonetic = self._text_processor.encode_phonetic_ru(surname)[:_MAX_PHONETIC_CHARS]
        given_name_normalized = (
            self._text_processor.normalize_historical_ru(given_name)[:_MAX_SURNAME_CHARS]
            if given_name
            else ""
        )
        patronymic_normalized = (
            self._text_processor.normalize_historical_ru(patronymic)[:_MAX_SURNAME_CHARS]
            if patronymic
            else ""
        )

        async with self._uow_factory() as uow:
            workspace = await uow.workspaces.get_by_id(data.workspace_id)
            if workspace is None:
                raise NotFoundError("Workspace not found", code="workspace_not_found")

            owner = await uow.users.get_by_id_for_update(workspace.owner_id)
            if owner is None:
                raise NotFoundError("Workspace owner not found", code="user_not_found")

            max_persons = resolve_max_persons_per_workspace(
                owner,
                free_max_persons=self._free_max_persons,
                pro_max_persons=self._pro_max_persons,
            )
            active_count = await uow.prosopography.count_active_persons(data.workspace_id)
            if 0 < max_persons <= active_count:
                raise ForbiddenError(
                    f"Workspace person quota exceeded ({max_persons})",
                    code="person_quota_exceeded",
                )

            attributes = validate_and_sanitize_attributes(
                data.attributes,
                schema_config=workspace.schema_config,
            )
            created = await uow.prosopography.add_person(
                Person(
                    id=uuid4(),
                    workspace_id=data.workspace_id,
                    surname=surname,
                    given_name=given_name,
                    patronymic=patronymic,
                    surname_normalized=surname_normalized,
                    surname_phonetic=surname_phonetic,
                    given_name_normalized=given_name_normalized,
                    patronymic_normalized=patronymic_normalized,
                    birth=birth,
                    death=death,
                    attributes=attributes,
                )
            )
            await uow.commit()
            return created


class UpdatePersonUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        text_processor: TextProcessorPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._text_processor = text_processor

    async def execute(self, data: UpdatePersonInput) -> Person:
        async with self._uow_factory() as uow:
            workspace = await uow.workspaces.get_by_id(data.workspace_id)
            if workspace is None:
                raise NotFoundError("Workspace not found", code="workspace_not_found")

            person = await uow.prosopography.get_person_by_id(data.workspace_id, data.person_id)
            if person is None:
                raise NotFoundError("Person not found", code="person_not_found")
            if person.is_merged:
                raise ConflictError(
                    "Cannot edit a merged person; unmerge first",
                    code="person_is_merged",
                )

            if not isinstance(data.surname, UnsetType):
                new_surname = _require_non_empty_text(
                    data.surname,
                    field_name="surname",
                    max_len=_MAX_SURNAME_CHARS,
                )
                norm = self._text_processor.normalize_historical_ru(new_surname)[
                    :_MAX_SURNAME_CHARS
                ]
                if not norm:
                    raise ValidationError(
                        "Surname contains no searchable characters",
                        code="empty_surname",
                    )
                person.surname = new_surname
                person.surname_normalized = norm
                person.surname_phonetic = self._text_processor.encode_phonetic_ru(new_surname)[
                    :_MAX_PHONETIC_CHARS
                ]

            if not isinstance(data.given_name, UnsetType):
                person.given_name = _clean_optional_text(
                    data.given_name,
                    field_name="given_name",
                    max_len=_MAX_SURNAME_CHARS,
                )
                person.given_name_normalized = (
                    self._text_processor.normalize_historical_ru(person.given_name)[
                        :_MAX_SURNAME_CHARS
                    ]
                    if person.given_name
                    else ""
                )
            if not isinstance(data.patronymic, UnsetType):
                person.patronymic = _clean_optional_text(
                    data.patronymic,
                    field_name="patronymic",
                    max_len=_MAX_SURNAME_CHARS,
                )
                person.patronymic_normalized = (
                    self._text_processor.normalize_historical_ru(person.patronymic)[
                        :_MAX_SURNAME_CHARS
                    ]
                    if person.patronymic
                    else ""
                )

            person.birth = validate_year_range(
                resolve_unset(data.birth_year_min, person.birth.min_year),
                resolve_unset(data.birth_year_max, person.birth.max_year),
            )
            person.death = validate_year_range(
                resolve_unset(data.death_year_min, person.death.min_year),
                resolve_unset(data.death_year_max, person.death.max_year),
            )

            if not isinstance(data.attributes, UnsetType):
                person.attributes = validate_and_sanitize_attributes(
                    data.attributes,
                    schema_config=workspace.schema_config,
                )

            updated = await uow.prosopography.update_person(person)
            await uow.commit()
            return updated


class DeletePersonUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, person_id: UUID) -> None:
        async with self._uow_factory() as uow:
            person = await uow.prosopography.get_person_by_id(workspace_id, person_id)
            if person is None:
                raise NotFoundError("Person not found", code="person_not_found")
            if person.is_merged:
                raise ConflictError(
                    "Cannot delete a merged person; unmerge first",
                    code="person_is_merged",
                )
            await uow.prosopography.delete_person(workspace_id, person_id)
            await uow.commit()


# ==============================================================================
# Institutions
# ==============================================================================


class ListInstitutionsUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        text_processor: TextProcessorPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._text_processor = text_processor

    async def execute(self, query: ListInstitutionsQuery) -> PaginatedResult[Institution]:
        norm_query: str | None = None
        if query.query and query.query.strip():
            norm_query = self._text_processor.normalize_historical_ru(query.query.strip())

        async with self._uow_factory() as uow:
            items, total = await uow.prosopography.list_institutions(
                query.workspace_id,
                query_normalized=norm_query,
                institution_type=(
                    query.institution_type.strip().lower()
                    if query.institution_type and query.institution_type.strip()
                    else None
                ),
                location=(
                    query.location.strip() if query.location and query.location.strip() else None
                ),
                limit=query.limit,
                offset=query.offset,
            )
        return PaginatedResult(
            items=tuple(items),
            total=total,
            limit=query.limit,
            offset=query.offset,
        )


class GetInstitutionDetailUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, institution_id: UUID) -> InstitutionDetailDTO:
        async with self._uow_factory() as uow:
            institution = await uow.prosopography.get_institution_by_id(
                workspace_id,
                institution_id,
            )
            if institution is None:
                raise NotFoundError("Institution not found", code="institution_not_found")
            affiliations, affiliations_total = await uow.prosopography.list_affiliations(
                workspace_id,
                institution_id=institution_id,
                limit=_DETAIL_RELATED_LIMIT,
                offset=0,
            )
        return InstitutionDetailDTO(
            institution=institution,
            affiliations=tuple(affiliations),
            affiliations_total=affiliations_total,
        )


class CreateInstitutionUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        text_processor: TextProcessorPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._text_processor = text_processor

    async def execute(self, data: CreateInstitutionInput) -> Institution:
        name = _require_non_empty_text(
            data.name,
            field_name="name",
            max_len=_MAX_INSTITUTION_NAME_CHARS,
        )
        name_normalized = self._text_processor.normalize_historical_ru(name)[
            :_MAX_INSTITUTION_NAME_CHARS
        ]
        if not name_normalized:
            raise ValidationError(
                "Institution name contains no searchable characters",
                code="empty_name",
            )
        inst_type = (
            _clean_optional_text(
                data.institution_type,
                field_name="institution_type",
                max_len=_MAX_TYPE_CHARS,
                lowercase=True,
            )
            or "other"
        )
        location = _clean_optional_text(
            data.location,
            field_name="location",
            max_len=_MAX_LOCATION_CHARS,
        )

        async with self._uow_factory() as uow:
            created = await uow.prosopography.add_institution(
                Institution(
                    id=uuid4(),
                    workspace_id=data.workspace_id,
                    name=name,
                    name_normalized=name_normalized,
                    institution_type=inst_type,
                    location=location,
                )
            )
            await uow.commit()
            return created


class UpdateInstitutionUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        text_processor: TextProcessorPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._text_processor = text_processor

    async def execute(self, data: UpdateInstitutionInput) -> Institution:
        async with self._uow_factory() as uow:
            institution = await uow.prosopography.get_institution_by_id(
                data.workspace_id,
                data.institution_id,
            )
            if institution is None:
                raise NotFoundError("Institution not found", code="institution_not_found")

            if not isinstance(data.name, UnsetType):
                new_name = _require_non_empty_text(
                    data.name,
                    field_name="name",
                    max_len=_MAX_INSTITUTION_NAME_CHARS,
                )
                norm = self._text_processor.normalize_historical_ru(new_name)[
                    :_MAX_INSTITUTION_NAME_CHARS
                ]
                if not norm:
                    raise ValidationError(
                        "Institution name contains no searchable characters",
                        code="empty_name",
                    )
                institution.name = new_name
                institution.name_normalized = norm

            if not isinstance(data.institution_type, UnsetType):
                institution.institution_type = (
                    _clean_optional_text(
                        data.institution_type,
                        field_name="institution_type",
                        max_len=_MAX_TYPE_CHARS,
                        lowercase=True,
                    )
                    or "other"
                )
            if not isinstance(data.location, UnsetType):
                institution.location = _clean_optional_text(
                    data.location,
                    field_name="location",
                    max_len=_MAX_LOCATION_CHARS,
                )

            updated = await uow.prosopography.update_institution(institution)
            await uow.commit()
            return updated


class DeleteInstitutionUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, institution_id: UUID) -> None:
        async with self._uow_factory() as uow:
            if await uow.prosopography.get_institution_by_id(workspace_id, institution_id) is None:
                raise NotFoundError("Institution not found", code="institution_not_found")
            await uow.prosopography.delete_institution(workspace_id, institution_id)
            await uow.commit()


# ==============================================================================
# Affiliations
# ==============================================================================


class ListAffiliationsUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, query: ListAffiliationsQuery) -> PaginatedResult[Affiliation]:
        async with self._uow_factory() as uow:
            items, total = await uow.prosopography.list_affiliations(
                query.workspace_id,
                person_id=query.person_id,
                institution_id=query.institution_id,
                document_id=query.document_id,
                limit=query.limit,
                offset=query.offset,
            )
        return PaginatedResult(
            items=tuple(items),
            total=total,
            limit=query.limit,
            offset=query.offset,
        )


class CreateAffiliationUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: CreateAffiliationInput) -> Affiliation:
        role_title = _clean_optional_text(
            data.role_title,
            field_name="role_title",
            max_len=_MAX_ROLE_TITLE_CHARS,
        )
        period = validate_year_range(data.start_year, data.end_year)
        weight = validate_positive_weight(data.weight)

        async with self._uow_factory() as uow:
            await _require_active_persons(uow, data.workspace_id, [data.person_id])
            if (
                await uow.prosopography.get_institution_by_id(
                    data.workspace_id,
                    data.institution_id,
                )
                is None
            ):
                raise NotFoundError("Institution not found", code="institution_not_found")
            if data.document_id is not None and (
                await uow.documents.get_by_id(data.workspace_id, data.document_id) is None
            ):
                raise NotFoundError("Document not found", code="document_not_found")

            created = await uow.prosopography.add_affiliation(
                Affiliation(
                    id=uuid4(),
                    workspace_id=data.workspace_id,
                    person_id=data.person_id,
                    institution_id=data.institution_id,
                    document_id=data.document_id,
                    role_title=role_title,
                    period=period,
                    weight=weight,
                )
            )
            if data.document_id is not None:
                await uow.prosopography.link_document_persons(
                    data.workspace_id,
                    data.document_id,
                    [data.person_id],
                )
            await uow.commit()
            return created


class UpdateAffiliationUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: UpdateAffiliationInput) -> Affiliation:
        async with self._uow_factory() as uow:
            affiliation = await uow.prosopography.get_affiliation_by_id(
                data.workspace_id,
                data.affiliation_id,
            )
            if affiliation is None:
                raise NotFoundError("Affiliation not found", code="affiliation_not_found")

            if not isinstance(data.role_title, UnsetType):
                affiliation.role_title = _clean_optional_text(
                    data.role_title,
                    field_name="role_title",
                    max_len=_MAX_ROLE_TITLE_CHARS,
                )
            affiliation.period = validate_year_range(
                resolve_unset(data.start_year, affiliation.period.min_year),
                resolve_unset(data.end_year, affiliation.period.max_year),
            )
            if not isinstance(data.weight, UnsetType):
                affiliation.weight = validate_positive_weight(data.weight)

            updated = await uow.prosopography.update_affiliation(affiliation)
            await uow.commit()
            return updated


class DeleteAffiliationUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, affiliation_id: UUID) -> None:
        async with self._uow_factory() as uow:
            if await uow.prosopography.get_affiliation_by_id(workspace_id, affiliation_id) is None:
                raise NotFoundError("Affiliation not found", code="affiliation_not_found")
            await uow.prosopography.delete_affiliation(workspace_id, affiliation_id)
            await uow.commit()


# ==============================================================================
# Factoids
# ==============================================================================


class ListFactoidsUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, query: ListFactoidsQuery) -> PaginatedResult[Factoid]:
        async with self._uow_factory() as uow:
            items, total = await uow.prosopography.list_factoids(
                query.workspace_id,
                document_id=query.document_id,
                person_id=query.person_id,
                institution_id=query.institution_id,
                factoid_type=(
                    query.factoid_type.strip().lower()
                    if query.factoid_type and query.factoid_type.strip()
                    else None
                ),
                year_from=query.year_from,
                year_to=query.year_to,
                min_confidence=query.min_confidence,
                limit=query.limit,
                offset=query.offset,
            )
        return PaginatedResult(
            items=tuple(items),
            total=total,
            limit=query.limit,
            offset=query.offset,
        )


class GetFactoidDetailUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, factoid_id: UUID) -> FactoidWithSpansDTO:
        async with self._uow_factory() as uow:
            factoid = await uow.prosopography.get_factoid_by_id(workspace_id, factoid_id)
            if factoid is None:
                raise NotFoundError("Factoid not found", code="factoid_not_found")
            spans = await uow.prosopography.list_provenance_spans_for_factoids(
                workspace_id,
                [factoid.id],
            )
        return FactoidWithSpansDTO(factoid=factoid, provenance_spans=tuple(spans))


class CreateFactoidUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: CreateFactoidInput) -> FactoidWithSpansDTO:
        factoid_type = _require_non_empty_text(
            data.factoid_type,
            field_name="factoid_type",
            max_len=_MAX_TYPE_CHARS,
            lowercase=True,
        )
        summary = _require_non_empty_text(
            data.summary,
            field_name="summary",
            max_len=_MAX_SUMMARY_CHARS,
        )
        period = validate_year_range(data.year_start, data.year_end)
        confidence = validate_confidence(data.confidence)
        attributes = validate_and_sanitize_attributes(data.attributes)

        async with self._uow_factory() as uow:
            document = await uow.documents.get_by_id(data.workspace_id, data.document_id)
            if document is None:
                raise NotFoundError("Document not found", code="document_not_found")
            if data.person_id is not None:
                await _require_active_persons(uow, data.workspace_id, [data.person_id])
            if data.institution_id is not None and (
                await uow.prosopography.get_institution_by_id(
                    data.workspace_id,
                    data.institution_id,
                )
                is None
            ):
                raise NotFoundError("Institution not found", code="institution_not_found")

            supplied_chunk_ids = {
                s.chunk_id for s in data.provenance_spans if s.chunk_id is not None
            }
            if supplied_chunk_ids:
                doc_chunks = await uow.documents.list_chunks(data.workspace_id, data.document_id)
                valid_chunk_ids = {c.id for c in doc_chunks}
                if not supplied_chunk_ids.issubset(valid_chunk_ids):
                    raise NotFoundError(
                        "Referenced document chunk does not belong to this document",
                        code="chunk_not_found",
                    )

            factoid_id = uuid4()
            spans_to_add = _build_manual_spans(
                workspace_id=data.workspace_id,
                factoid_id=factoid_id,
                document_id=data.document_id,
                document_char_count=document.char_count,
                inputs=data.provenance_spans,
            )

            created = await uow.prosopography.add_factoid(
                Factoid(
                    id=factoid_id,
                    workspace_id=data.workspace_id,
                    document_id=data.document_id,
                    person_id=data.person_id,
                    original_person_id=data.person_id,
                    institution_id=data.institution_id,
                    factoid_type=factoid_type,
                    summary=summary,
                    attributes=attributes,
                    period=period,
                    confidence=confidence,
                )
            )
            persisted_spans = await uow.prosopography.add_provenance_spans(spans_to_add)
            if data.person_id is not None:
                await uow.prosopography.link_document_persons(
                    data.workspace_id,
                    data.document_id,
                    [data.person_id],
                )
            await uow.commit()
            return FactoidWithSpansDTO(
                factoid=created,
                provenance_spans=tuple(persisted_spans),
            )


class UpdateFactoidUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: UpdateFactoidInput) -> Factoid:
        async with self._uow_factory() as uow:
            factoid = await uow.prosopography.get_factoid_by_id(data.workspace_id, data.factoid_id)
            if factoid is None:
                raise NotFoundError("Factoid not found", code="factoid_not_found")

            if not isinstance(data.factoid_type, UnsetType):
                factoid.factoid_type = _require_non_empty_text(
                    data.factoid_type,
                    field_name="factoid_type",
                    max_len=_MAX_TYPE_CHARS,
                    lowercase=True,
                )
            if not isinstance(data.summary, UnsetType):
                factoid.summary = _require_non_empty_text(
                    data.summary,
                    field_name="summary",
                    max_len=_MAX_SUMMARY_CHARS,
                )
            new_person_id = resolve_unset(data.person_id, factoid.person_id)
            person_changed = new_person_id != factoid.person_id
            if person_changed and new_person_id is not None:
                await _require_active_persons(uow, data.workspace_id, [new_person_id])
            factoid.person_id = new_person_id
            if not isinstance(data.institution_id, UnsetType):
                if data.institution_id is not None and (
                    await uow.prosopography.get_institution_by_id(
                        data.workspace_id,
                        data.institution_id,
                    )
                    is None
                ):
                    raise NotFoundError("Institution not found", code="institution_not_found")
                factoid.institution_id = data.institution_id

            factoid.period = validate_year_range(
                resolve_unset(data.year_start, factoid.period.min_year),
                resolve_unset(data.year_end, factoid.period.max_year),
            )
            if not isinstance(data.confidence, UnsetType):
                factoid.confidence = validate_confidence(data.confidence)
            if not isinstance(data.attributes, UnsetType):
                factoid.attributes = validate_and_sanitize_attributes(data.attributes)

            # A concurrent merge may have reassigned the factoid since our initial read.
            updated = await uow.prosopography.update_factoid(
                factoid, update_person_id=person_changed
            )
            if person_changed and updated.person_id is not None:
                await uow.prosopography.link_document_persons(
                    data.workspace_id,
                    updated.document_id,
                    [updated.person_id],
                )
            await uow.commit()
            return updated


class DeleteFactoidUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, factoid_id: UUID) -> None:
        async with self._uow_factory() as uow:
            if await uow.prosopography.get_factoid_by_id(workspace_id, factoid_id) is None:
                raise NotFoundError("Factoid not found", code="factoid_not_found")
            await uow.prosopography.delete_factoid(workspace_id, factoid_id)
            await uow.commit()


# ==============================================================================
# Interpersonal Relations
# ==============================================================================


class ListRelationsUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, query: ListRelationsQuery) -> PaginatedResult[PersonRelation]:
        async with self._uow_factory() as uow:
            items, total = await uow.prosopography.list_relations(
                query.workspace_id,
                person_id=query.person_id,
                relation_type=(
                    query.relation_type.strip().lower()
                    if query.relation_type and query.relation_type.strip()
                    else None
                ),
                limit=query.limit,
                offset=query.offset,
            )
        return PaginatedResult(
            items=tuple(items),
            total=total,
            limit=query.limit,
            offset=query.offset,
        )


class CreateRelationUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: CreateRelationInput) -> PersonRelation:
        if data.source_person_id == data.target_person_id:
            raise ValidationError(
                "source_person_id and target_person_id must differ",
                code="self_relation_not_allowed",
            )
        relation_type = _require_non_empty_text(
            data.relation_type,
            field_name="relation_type",
            max_len=_MAX_TYPE_CHARS,
            lowercase=True,
        )
        weight = validate_positive_weight(data.weight)

        async with self._uow_factory() as uow:
            await _require_active_persons(
                uow, data.workspace_id, [data.source_person_id, data.target_person_id]
            )
            if data.factoid_id is not None and (
                await uow.prosopography.get_factoid_by_id(data.workspace_id, data.factoid_id)
                is None
            ):
                raise NotFoundError("Factoid not found", code="factoid_not_found")

            created = await uow.prosopography.add_relation(
                PersonRelation(
                    id=uuid4(),
                    workspace_id=data.workspace_id,
                    source_person_id=data.source_person_id,
                    target_person_id=data.target_person_id,
                    relation_type=relation_type,
                    weight=weight,
                    factoid_id=data.factoid_id,
                )
            )
            await uow.commit()
            return created


class UpdateRelationUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: UpdateRelationInput) -> PersonRelation:
        async with self._uow_factory() as uow:
            relation = await uow.prosopography.get_relation_by_id(
                data.workspace_id,
                data.relation_id,
            )
            if relation is None:
                raise NotFoundError("Relation not found", code="relation_not_found")

            if not isinstance(data.relation_type, UnsetType):
                relation.relation_type = _require_non_empty_text(
                    data.relation_type,
                    field_name="relation_type",
                    max_len=_MAX_TYPE_CHARS,
                    lowercase=True,
                )
            if not isinstance(data.weight, UnsetType):
                relation.weight = validate_positive_weight(data.weight)

            updated = await uow.prosopography.update_relation(relation)
            await uow.commit()
            return updated


class DeleteRelationUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, relation_id: UUID) -> None:
        async with self._uow_factory() as uow:
            if await uow.prosopography.get_relation_by_id(workspace_id, relation_id) is None:
                raise NotFoundError("Relation not found", code="relation_not_found")
            await uow.prosopography.delete_relation(workspace_id, relation_id)
            await uow.commit()


# ==============================================================================
# Document Provenance (Source-Highlighter Payload)
# ==============================================================================


class GetDocumentProvenanceUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, document_id: UUID) -> DocumentProvenanceDTO:
        async with self._uow_factory() as uow:
            document = await uow.documents.get_by_id(workspace_id, document_id)
            if document is None:
                raise NotFoundError("Document not found", code="document_not_found")

            spans = await uow.prosopography.list_provenance_spans_for_document(
                workspace_id,
                document_id,
            )
            factoid_ids = list(dict.fromkeys(span.factoid_id for span in spans))
            factoids = await uow.prosopography.list_factoids_by_ids(workspace_id, factoid_ids)
            factoids_by_id = {factoid.id: factoid for factoid in factoids}

        entries = tuple(
            DocumentProvenanceEntryDTO(span=span, factoid=factoids_by_id[span.factoid_id])
            for span in spans
            if span.factoid_id in factoids_by_id
        )
        return DocumentProvenanceDTO(document=document, entries=entries)
