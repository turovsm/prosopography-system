from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.presentation.api.v1.schemas.documents import DocumentSummaryResponseSchema


class PaginatedResponseSchema[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class PersonResponseSchema(BaseModel):
    id: UUID
    workspace_id: UUID
    core_id: int | None = None
    surname: str
    given_name: str
    patronymic: str
    surname_normalized: str
    surname_phonetic: str
    birth_year_min: int | None = None
    birth_year_max: int | None = None
    death_year_min: int | None = None
    death_year_max: int | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    is_merged: bool
    merged_into_id: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CreatePersonRequestSchema(BaseModel):
    surname: str = Field(min_length=1, max_length=200)
    given_name: str = Field(default="", max_length=200)
    patronymic: str = Field(default="", max_length=200)
    birth_year_min: int | None = Field(default=None, ge=-3000, le=2100)
    birth_year_max: int | None = Field(default=None, ge=-3000, le=2100)
    death_year_min: int | None = Field(default=None, ge=-3000, le=2100)
    death_year_max: int | None = Field(default=None, ge=-3000, le=2100)
    attributes: dict[str, Any] = Field(default_factory=dict)


class UpdatePersonRequestSchema(BaseModel):
    surname: str | None = Field(default=None, max_length=200)
    given_name: str | None = Field(default=None, max_length=200)
    patronymic: str | None = Field(default=None, max_length=200)
    birth_year_min: int | None = Field(default=None, ge=-3000, le=2100)
    birth_year_max: int | None = Field(default=None, ge=-3000, le=2100)
    death_year_min: int | None = Field(default=None, ge=-3000, le=2100)
    death_year_max: int | None = Field(default=None, ge=-3000, le=2100)
    attributes: dict[str, Any] | None = None


class InstitutionResponseSchema(BaseModel):
    id: UUID
    workspace_id: UUID
    core_id: int | None = None
    name: str
    name_normalized: str
    institution_type: str
    location: str
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CreateInstitutionRequestSchema(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    institution_type: str = Field(default="other", max_length=100)
    location: str = Field(default="", max_length=255)


class UpdateInstitutionRequestSchema(BaseModel):
    name: str | None = Field(default=None, max_length=300)
    institution_type: str | None = Field(default=None, max_length=100)
    location: str | None = Field(default=None, max_length=255)


class AffiliationResponseSchema(BaseModel):
    id: UUID
    workspace_id: UUID
    person_id: UUID
    institution_id: UUID
    document_id: UUID | None = None
    role_title: str
    start_year: int | None = None
    end_year: int | None = None
    weight: float
    created_at: datetime | None = None


class CreateAffiliationRequestSchema(BaseModel):
    person_id: UUID
    institution_id: UUID
    document_id: UUID | None = None
    role_title: str = Field(default="", max_length=255)
    start_year: int | None = Field(default=None, ge=-3000, le=2100)
    end_year: int | None = Field(default=None, ge=-3000, le=2100)
    weight: float = Field(default=1.0, gt=0.0)


class UpdateAffiliationRequestSchema(BaseModel):
    role_title: str | None = Field(default=None, max_length=255)
    start_year: int | None = Field(default=None, ge=-3000, le=2100)
    end_year: int | None = Field(default=None, ge=-3000, le=2100)
    weight: float | None = Field(default=None, gt=0.0)


class ProvenanceSpanResponseSchema(BaseModel):
    id: UUID
    workspace_id: UUID
    factoid_id: UUID
    document_id: UUID
    chunk_id: UUID | None = None
    quote_text: str
    char_start: int
    char_end: int
    edit_distance: int
    similarity: float
    created_at: datetime | None = None


class ManualProvenanceSpanRequestSchema(BaseModel):
    quote_text: str = Field(min_length=1, max_length=4000)
    char_start: int = Field(ge=0, le=2_147_483_647)
    char_end: int = Field(gt=0, le=2_147_483_647)
    chunk_id: UUID | None = None
    edit_distance: int = Field(default=0, ge=0, le=2_147_483_647)
    similarity: float = Field(default=1.0, ge=0.0, le=1.0)


class FactoidResponseSchema(BaseModel):
    id: UUID
    workspace_id: UUID
    document_id: UUID
    person_id: UUID | None = None
    original_person_id: UUID | None = None
    institution_id: UUID | None = None
    factoid_type: str
    summary: str
    attributes: dict[str, Any] = Field(default_factory=dict)
    year_start: int | None = None
    year_end: int | None = None
    confidence: float
    created_at: datetime | None = None


class FactoidDetailResponseSchema(FactoidResponseSchema):
    provenance_spans: list[ProvenanceSpanResponseSchema]


class CreateFactoidRequestSchema(BaseModel):
    document_id: UUID
    factoid_type: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=4000)
    person_id: UUID | None = None
    institution_id: UUID | None = None
    year_start: int | None = Field(default=None, ge=-3000, le=2100)
    year_end: int | None = Field(default=None, ge=-3000, le=2100)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    attributes: dict[str, Any] = Field(default_factory=dict)
    provenance_spans: list[ManualProvenanceSpanRequestSchema] = Field(default_factory=list)


class UpdateFactoidRequestSchema(BaseModel):
    factoid_type: str | None = Field(default=None, max_length=100)
    summary: str | None = Field(default=None, max_length=4000)
    person_id: UUID | None = None
    institution_id: UUID | None = None
    year_start: int | None = Field(default=None, ge=-3000, le=2100)
    year_end: int | None = Field(default=None, ge=-3000, le=2100)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    attributes: dict[str, Any] | None = None


class RelationResponseSchema(BaseModel):
    id: UUID
    workspace_id: UUID
    source_person_id: UUID
    target_person_id: UUID
    relation_type: str
    weight: float
    factoid_id: UUID | None = None
    created_at: datetime | None = None


class CreateRelationRequestSchema(BaseModel):
    source_person_id: UUID
    target_person_id: UUID
    relation_type: str = Field(min_length=1, max_length=100)
    weight: float = Field(default=1.0, gt=0.0)
    factoid_id: UUID | None = None


class UpdateRelationRequestSchema(BaseModel):
    relation_type: str | None = Field(default=None, max_length=100)
    weight: float | None = Field(default=None, gt=0.0)


class PersonDetailResponseSchema(BaseModel):
    person: PersonResponseSchema
    affiliations: list[AffiliationResponseSchema]
    affiliations_total: int
    factoids: list[FactoidDetailResponseSchema]
    factoids_total: int
    relations: list[RelationResponseSchema]
    relations_total: int


class InstitutionDetailResponseSchema(BaseModel):
    institution: InstitutionResponseSchema
    affiliations: list[AffiliationResponseSchema]
    affiliations_total: int


class DocumentProvenanceEntryResponseSchema(BaseModel):
    span: ProvenanceSpanResponseSchema
    factoid: FactoidResponseSchema


class DocumentProvenanceResponseSchema(BaseModel):
    document: DocumentSummaryResponseSchema
    raw_text: str
    entries: list[DocumentProvenanceEntryResponseSchema]
