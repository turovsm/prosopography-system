from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Final, Literal
from uuid import UUID

from app.domain.entities.corpus import Document
from app.domain.entities.prosopography import (
    Affiliation,
    Factoid,
    Institution,
    Person,
    PersonRelation,
    ProvenanceSpan,
)


class UnsetType(Enum):
    UNSET = "UNSET"


UNSET: Final = UnsetType.UNSET
type Unset = Literal[UnsetType.UNSET]


@dataclass(frozen=True, slots=True)
class PaginatedResult[T]:
    items: tuple[T, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class ListPersonsQuery:
    workspace_id: UUID
    query: str | None = None
    include_merged: bool = False
    birth_year_from: int | None = None
    birth_year_to: int | None = None
    death_year_from: int | None = None
    death_year_to: int | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class CreatePersonInput:
    workspace_id: UUID
    surname: str
    given_name: str = ""
    patronymic: str = ""
    birth_year_min: int | None = None
    birth_year_max: int | None = None
    death_year_min: int | None = None
    death_year_max: int | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class UpdatePersonInput:
    workspace_id: UUID
    person_id: UUID
    surname: str | Unset = UNSET
    given_name: str | Unset = UNSET
    patronymic: str | Unset = UNSET
    birth_year_min: int | Unset | None = UNSET
    birth_year_max: int | Unset | None = UNSET
    death_year_min: int | Unset | None = UNSET
    death_year_max: int | Unset | None = UNSET
    attributes: Mapping[str, Any] | Unset = UNSET


@dataclass(frozen=True, slots=True)
class FactoidWithSpansDTO:
    factoid: Factoid
    provenance_spans: tuple[ProvenanceSpan, ...]


@dataclass(frozen=True, slots=True)
class PersonDetailDTO:
    person: Person
    affiliations: tuple[Affiliation, ...]
    affiliations_total: int
    factoids: tuple[FactoidWithSpansDTO, ...]
    factoids_total: int
    relations: tuple[PersonRelation, ...]
    relations_total: int


@dataclass(frozen=True, slots=True)
class ListInstitutionsQuery:
    workspace_id: UUID
    query: str | None = None
    institution_type: str | None = None
    location: str | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class CreateInstitutionInput:
    workspace_id: UUID
    name: str
    institution_type: str = "other"
    location: str = ""


@dataclass(frozen=True, slots=True)
class UpdateInstitutionInput:
    workspace_id: UUID
    institution_id: UUID
    name: str | Unset = UNSET
    institution_type: str | Unset = UNSET
    location: str | Unset = UNSET


@dataclass(frozen=True, slots=True)
class InstitutionDetailDTO:
    institution: Institution
    affiliations: tuple[Affiliation, ...]
    affiliations_total: int


@dataclass(frozen=True, slots=True)
class ListAffiliationsQuery:
    workspace_id: UUID
    person_id: UUID | None = None
    institution_id: UUID | None = None
    document_id: UUID | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class CreateAffiliationInput:
    workspace_id: UUID
    person_id: UUID
    institution_id: UUID
    document_id: UUID | None = None
    role_title: str = ""
    start_year: int | None = None
    end_year: int | None = None
    weight: float = 1.0


@dataclass(frozen=True, slots=True)
class UpdateAffiliationInput:
    workspace_id: UUID
    affiliation_id: UUID
    role_title: str | Unset = UNSET
    start_year: int | Unset | None = UNSET
    end_year: int | Unset | None = UNSET
    weight: float | Unset = UNSET


@dataclass(frozen=True, slots=True)
class ManualProvenanceSpanInput:
    quote_text: str
    char_start: int
    char_end: int
    chunk_id: UUID | None = None
    edit_distance: int = 0
    similarity: float = 1.0


@dataclass(frozen=True, slots=True)
class ListFactoidsQuery:
    workspace_id: UUID
    document_id: UUID | None = None
    person_id: UUID | None = None
    institution_id: UUID | None = None
    factoid_type: str | None = None
    year_from: int | None = None
    year_to: int | None = None
    min_confidence: float | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class CreateFactoidInput:
    workspace_id: UUID
    document_id: UUID
    factoid_type: str
    summary: str
    person_id: UUID | None = None
    institution_id: UUID | None = None
    year_start: int | None = None
    year_end: int | None = None
    confidence: float = 1.0
    attributes: Mapping[str, Any] = field(default_factory=dict)
    provenance_spans: tuple[ManualProvenanceSpanInput, ...] = ()


@dataclass(frozen=True, slots=True)
class UpdateFactoidInput:
    workspace_id: UUID
    factoid_id: UUID
    factoid_type: str | Unset = UNSET
    summary: str | Unset = UNSET
    person_id: UUID | Unset | None = UNSET
    institution_id: UUID | Unset | None = UNSET
    year_start: int | Unset | None = UNSET
    year_end: int | Unset | None = UNSET
    confidence: float | Unset = UNSET
    attributes: Mapping[str, Any] | Unset = UNSET


@dataclass(frozen=True, slots=True)
class ListRelationsQuery:
    workspace_id: UUID
    person_id: UUID | None = None
    relation_type: str | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class CreateRelationInput:
    workspace_id: UUID
    source_person_id: UUID
    target_person_id: UUID
    relation_type: str
    weight: float = 1.0
    factoid_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class UpdateRelationInput:
    workspace_id: UUID
    relation_id: UUID
    relation_type: str | Unset = UNSET
    weight: float | Unset = UNSET


@dataclass(frozen=True, slots=True)
class DocumentProvenanceEntryDTO:
    span: ProvenanceSpan
    factoid: Factoid


@dataclass(frozen=True, slots=True)
class DocumentProvenanceDTO:
    document: Document
    entries: tuple[DocumentProvenanceEntryDTO, ...]
