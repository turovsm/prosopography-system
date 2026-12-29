from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel

from app.application.dto.prosopography import (
    UNSET,
    CreateAffiliationInput,
    CreateFactoidInput,
    CreateInstitutionInput,
    CreatePersonInput,
    CreateRelationInput,
    FactoidWithSpansDTO,
    ListAffiliationsQuery,
    ListFactoidsQuery,
    ListInstitutionsQuery,
    ListPersonsQuery,
    ListRelationsQuery,
    ManualProvenanceSpanInput,
    Unset,
    UpdateAffiliationInput,
    UpdateFactoidInput,
    UpdateInstitutionInput,
    UpdatePersonInput,
    UpdateRelationInput,
)
from app.core.container import AppContainer
from app.domain.entities.identity import Workspace
from app.domain.entities.prosopography import (
    Affiliation,
    Factoid,
    Institution,
    Person,
    PersonRelation,
    ProvenanceSpan,
)
from app.domain.exceptions import ValidationError
from app.presentation.api.dependencies import get_authorized_workspace, get_container
from app.presentation.api.v1.schemas.prosopography import (
    AffiliationResponseSchema,
    CreateAffiliationRequestSchema,
    CreateFactoidRequestSchema,
    CreateInstitutionRequestSchema,
    CreatePersonRequestSchema,
    CreateRelationRequestSchema,
    FactoidDetailResponseSchema,
    FactoidResponseSchema,
    InstitutionDetailResponseSchema,
    InstitutionResponseSchema,
    PaginatedResponseSchema,
    PersonDetailResponseSchema,
    PersonResponseSchema,
    ProvenanceSpanResponseSchema,
    RelationResponseSchema,
    UpdateAffiliationRequestSchema,
    UpdateFactoidRequestSchema,
    UpdateInstitutionRequestSchema,
    UpdatePersonRequestSchema,
    UpdateRelationRequestSchema,
)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["prosopography"])


def _patch_required[T](body: BaseModel, field_name: str, value: T | None) -> T | Unset:
    if field_name not in body.model_fields_set:
        return UNSET
    if value is None:
        raise ValidationError(
            f"Field '{field_name}' cannot be null",
            code=f"null_{field_name}",
        )
    return value


def _patch_nullable[T](body: BaseModel, field_name: str, value: T | None) -> T | Unset | None:
    if field_name not in body.model_fields_set:
        return UNSET
    return value


def to_person_schema(person: Person) -> PersonResponseSchema:
    return PersonResponseSchema(
        id=person.id,
        workspace_id=person.workspace_id,
        core_id=person.core_id,
        surname=person.surname,
        given_name=person.given_name,
        patronymic=person.patronymic,
        surname_normalized=person.surname_normalized,
        surname_phonetic=person.surname_phonetic,
        birth_year_min=person.birth.min_year,
        birth_year_max=person.birth.max_year,
        death_year_min=person.death.min_year,
        death_year_max=person.death.max_year,
        attributes=dict(person.attributes),
        is_merged=person.is_merged,
        merged_into_id=person.merged_into_id,
        created_at=person.created_at,
        updated_at=person.updated_at,
    )


def to_institution_schema(inst: Institution) -> InstitutionResponseSchema:
    return InstitutionResponseSchema(
        id=inst.id,
        workspace_id=inst.workspace_id,
        core_id=inst.core_id,
        name=inst.name,
        name_normalized=inst.name_normalized,
        institution_type=inst.institution_type,
        location=inst.location,
        created_at=inst.created_at,
        updated_at=inst.updated_at,
    )


def to_affiliation_schema(aff: Affiliation) -> AffiliationResponseSchema:
    return AffiliationResponseSchema(
        id=aff.id,
        workspace_id=aff.workspace_id,
        person_id=aff.person_id,
        institution_id=aff.institution_id,
        document_id=aff.document_id,
        role_title=aff.role_title,
        start_year=aff.period.min_year,
        end_year=aff.period.max_year,
        weight=aff.weight,
        created_at=aff.created_at,
    )


def to_provenance_span_schema(span: ProvenanceSpan) -> ProvenanceSpanResponseSchema:
    return ProvenanceSpanResponseSchema(
        id=span.id,
        workspace_id=span.workspace_id,
        factoid_id=span.factoid_id,
        document_id=span.document_id,
        chunk_id=span.chunk_id,
        quote_text=span.quote_text,
        char_start=span.span.char_start,
        char_end=span.span.char_end,
        edit_distance=span.edit_distance,
        similarity=span.similarity,
        created_at=span.created_at,
    )


def to_factoid_schema(factoid: Factoid) -> FactoidResponseSchema:
    return FactoidResponseSchema(
        id=factoid.id,
        workspace_id=factoid.workspace_id,
        document_id=factoid.document_id,
        person_id=factoid.person_id,
        original_person_id=factoid.original_person_id,
        institution_id=factoid.institution_id,
        factoid_type=factoid.factoid_type,
        summary=factoid.summary,
        attributes=dict(factoid.attributes),
        year_start=factoid.period.min_year,
        year_end=factoid.period.max_year,
        confidence=factoid.confidence,
        created_at=factoid.created_at,
    )


def to_factoid_detail_schema(dto: FactoidWithSpansDTO) -> FactoidDetailResponseSchema:
    return FactoidDetailResponseSchema(
        **to_factoid_schema(dto.factoid).model_dump(),
        provenance_spans=[to_provenance_span_schema(s) for s in dto.provenance_spans],
    )


def to_relation_schema(rel: PersonRelation) -> RelationResponseSchema:
    return RelationResponseSchema(
        id=rel.id,
        workspace_id=rel.workspace_id,
        source_person_id=rel.source_person_id,
        target_person_id=rel.target_person_id,
        relation_type=rel.relation_type,
        weight=rel.weight,
        factoid_id=rel.factoid_id,
        created_at=rel.created_at,
    )


# ==============================================================================
# Persons
# ==============================================================================


@router.get("/persons", response_model=PaginatedResponseSchema[PersonResponseSchema])
async def list_persons(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    q: Annotated[str | None, Query(max_length=200)] = None,
    include_merged: bool = False,
    birth_year_from: Annotated[int | None, Query(ge=-3000, le=2100)] = None,
    birth_year_to: Annotated[int | None, Query(ge=-3000, le=2100)] = None,
    death_year_from: Annotated[int | None, Query(ge=-3000, le=2100)] = None,
    death_year_to: Annotated[int | None, Query(ge=-3000, le=2100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponseSchema[PersonResponseSchema]:
    use_case = container.build_list_persons_use_case()
    page = await use_case.execute(
        ListPersonsQuery(
            workspace_id=workspace.id,
            query=q,
            include_merged=include_merged,
            birth_year_from=birth_year_from,
            birth_year_to=birth_year_to,
            death_year_from=death_year_from,
            death_year_to=death_year_to,
            limit=limit,
            offset=offset,
        )
    )
    return PaginatedResponseSchema(
        items=[to_person_schema(p) for p in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/persons",
    response_model=PersonResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_person(
    body: CreatePersonRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> PersonResponseSchema:
    use_case = container.build_create_person_use_case()
    created = await use_case.execute(
        CreatePersonInput(
            workspace_id=workspace.id,
            surname=body.surname,
            given_name=body.given_name,
            patronymic=body.patronymic,
            birth_year_min=body.birth_year_min,
            birth_year_max=body.birth_year_max,
            death_year_min=body.death_year_min,
            death_year_max=body.death_year_max,
            attributes=body.attributes,
        )
    )
    return to_person_schema(created)


@router.get("/persons/{person_id}", response_model=PersonDetailResponseSchema)
async def get_person(
    person_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> PersonDetailResponseSchema:
    use_case = container.build_get_person_detail_use_case()
    detail = await use_case.execute(workspace_id=workspace.id, person_id=person_id)
    return PersonDetailResponseSchema(
        person=to_person_schema(detail.person),
        affiliations=[to_affiliation_schema(a) for a in detail.affiliations],
        factoids=[to_factoid_detail_schema(f) for f in detail.factoids],
        relations=[to_relation_schema(r) for r in detail.relations],
        affiliations_total=detail.affiliations_total,
        factoids_total=detail.factoids_total,
        relations_total=detail.relations_total,
    )


@router.patch("/persons/{person_id}", response_model=PersonResponseSchema)
async def update_person(
    person_id: UUID,
    body: UpdatePersonRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> PersonResponseSchema:
    use_case = container.build_update_person_use_case()
    updated = await use_case.execute(
        UpdatePersonInput(
            workspace_id=workspace.id,
            person_id=person_id,
            surname=_patch_required(body, "surname", body.surname),
            given_name=_patch_required(body, "given_name", body.given_name),
            patronymic=_patch_required(body, "patronymic", body.patronymic),
            birth_year_min=_patch_nullable(body, "birth_year_min", body.birth_year_min),
            birth_year_max=_patch_nullable(body, "birth_year_max", body.birth_year_max),
            death_year_min=_patch_nullable(body, "death_year_min", body.death_year_min),
            death_year_max=_patch_nullable(body, "death_year_max", body.death_year_max),
            attributes=_patch_required(body, "attributes", body.attributes),
        )
    )
    return to_person_schema(updated)


@router.delete("/persons/{person_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_person(
    person_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> Response:
    use_case = container.build_delete_person_use_case()
    await use_case.execute(workspace_id=workspace.id, person_id=person_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ==============================================================================
# Institutions
# ==============================================================================


@router.get("/institutions", response_model=PaginatedResponseSchema[InstitutionResponseSchema])
async def list_institutions(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    q: Annotated[str | None, Query(max_length=300)] = None,
    institution_type: Annotated[str | None, Query(max_length=100)] = None,
    location: Annotated[str | None, Query(max_length=255)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponseSchema[InstitutionResponseSchema]:
    use_case = container.build_list_institutions_use_case()
    page = await use_case.execute(
        ListInstitutionsQuery(
            workspace_id=workspace.id,
            query=q,
            institution_type=institution_type,
            location=location,
            limit=limit,
            offset=offset,
        )
    )
    return PaginatedResponseSchema(
        items=[to_institution_schema(i) for i in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/institutions",
    response_model=InstitutionResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_institution(
    body: CreateInstitutionRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> InstitutionResponseSchema:
    use_case = container.build_create_institution_use_case()
    created = await use_case.execute(
        CreateInstitutionInput(
            workspace_id=workspace.id,
            name=body.name,
            institution_type=body.institution_type,
            location=body.location,
        )
    )
    return to_institution_schema(created)


@router.get("/institutions/{institution_id}", response_model=InstitutionDetailResponseSchema)
async def get_institution(
    institution_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> InstitutionDetailResponseSchema:
    use_case = container.build_get_institution_detail_use_case()
    detail = await use_case.execute(workspace_id=workspace.id, institution_id=institution_id)
    return InstitutionDetailResponseSchema(
        institution=to_institution_schema(detail.institution),
        affiliations=[to_affiliation_schema(a) for a in detail.affiliations],
        affiliations_total=detail.affiliations_total,
    )


@router.patch("/institutions/{institution_id}", response_model=InstitutionResponseSchema)
async def update_institution(
    institution_id: UUID,
    body: UpdateInstitutionRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> InstitutionResponseSchema:
    use_case = container.build_update_institution_use_case()
    updated = await use_case.execute(
        UpdateInstitutionInput(
            workspace_id=workspace.id,
            institution_id=institution_id,
            name=_patch_required(body, "name", body.name),
            institution_type=_patch_required(body, "institution_type", body.institution_type),
            location=_patch_required(body, "location", body.location),
        )
    )
    return to_institution_schema(updated)


@router.delete("/institutions/{institution_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_institution(
    institution_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> Response:
    use_case = container.build_delete_institution_use_case()
    await use_case.execute(workspace_id=workspace.id, institution_id=institution_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ==============================================================================
# Affiliations
# ==============================================================================


@router.get("/affiliations", response_model=PaginatedResponseSchema[AffiliationResponseSchema])
async def list_affiliations(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    person_id: UUID | None = None,
    institution_id: UUID | None = None,
    document_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponseSchema[AffiliationResponseSchema]:
    use_case = container.build_list_affiliations_use_case()
    page = await use_case.execute(
        ListAffiliationsQuery(
            workspace_id=workspace.id,
            person_id=person_id,
            institution_id=institution_id,
            document_id=document_id,
            limit=limit,
            offset=offset,
        )
    )
    return PaginatedResponseSchema(
        items=[to_affiliation_schema(a) for a in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/affiliations",
    response_model=AffiliationResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_affiliation(
    body: CreateAffiliationRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> AffiliationResponseSchema:
    use_case = container.build_create_affiliation_use_case()
    created = await use_case.execute(
        CreateAffiliationInput(
            workspace_id=workspace.id,
            person_id=body.person_id,
            institution_id=body.institution_id,
            document_id=body.document_id,
            role_title=body.role_title,
            start_year=body.start_year,
            end_year=body.end_year,
            weight=body.weight,
        )
    )
    return to_affiliation_schema(created)


@router.patch("/affiliations/{affiliation_id}", response_model=AffiliationResponseSchema)
async def update_affiliation(
    affiliation_id: UUID,
    body: UpdateAffiliationRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> AffiliationResponseSchema:
    use_case = container.build_update_affiliation_use_case()
    updated = await use_case.execute(
        UpdateAffiliationInput(
            workspace_id=workspace.id,
            affiliation_id=affiliation_id,
            role_title=_patch_required(body, "role_title", body.role_title),
            start_year=_patch_nullable(body, "start_year", body.start_year),
            end_year=_patch_nullable(body, "end_year", body.end_year),
            weight=_patch_required(body, "weight", body.weight),
        )
    )
    return to_affiliation_schema(updated)


@router.delete("/affiliations/{affiliation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_affiliation(
    affiliation_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> Response:
    use_case = container.build_delete_affiliation_use_case()
    await use_case.execute(workspace_id=workspace.id, affiliation_id=affiliation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ==============================================================================
# Factoids
# ==============================================================================


@router.get("/factoids", response_model=PaginatedResponseSchema[FactoidResponseSchema])
async def list_factoids(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    document_id: UUID | None = None,
    person_id: UUID | None = None,
    institution_id: UUID | None = None,
    factoid_type: Annotated[str | None, Query(max_length=100)] = None,
    year_from: Annotated[int | None, Query(ge=-3000, le=2100)] = None,
    year_to: Annotated[int | None, Query(ge=-3000, le=2100)] = None,
    min_confidence: Annotated[float | None, Query(ge=0.0, le=1.0)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponseSchema[FactoidResponseSchema]:
    use_case = container.build_list_factoids_use_case()
    page = await use_case.execute(
        ListFactoidsQuery(
            workspace_id=workspace.id,
            document_id=document_id,
            person_id=person_id,
            institution_id=institution_id,
            factoid_type=factoid_type,
            year_from=year_from,
            year_to=year_to,
            min_confidence=min_confidence,
            limit=limit,
            offset=offset,
        )
    )
    return PaginatedResponseSchema(
        items=[to_factoid_schema(f) for f in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/factoids",
    response_model=FactoidDetailResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_factoid(
    body: CreateFactoidRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> FactoidDetailResponseSchema:
    use_case = container.build_create_factoid_use_case()
    created = await use_case.execute(
        CreateFactoidInput(
            workspace_id=workspace.id,
            document_id=body.document_id,
            factoid_type=body.factoid_type,
            summary=body.summary,
            person_id=body.person_id,
            institution_id=body.institution_id,
            year_start=body.year_start,
            year_end=body.year_end,
            confidence=body.confidence,
            attributes=body.attributes,
            provenance_spans=tuple(
                ManualProvenanceSpanInput(
                    quote_text=s.quote_text,
                    char_start=s.char_start,
                    char_end=s.char_end,
                    chunk_id=s.chunk_id,
                    edit_distance=s.edit_distance,
                    similarity=s.similarity,
                )
                for s in body.provenance_spans
            ),
        )
    )
    return to_factoid_detail_schema(created)


@router.get("/factoids/{factoid_id}", response_model=FactoidDetailResponseSchema)
async def get_factoid(
    factoid_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> FactoidDetailResponseSchema:
    use_case = container.build_get_factoid_detail_use_case()
    detail = await use_case.execute(workspace_id=workspace.id, factoid_id=factoid_id)
    return to_factoid_detail_schema(detail)


@router.patch("/factoids/{factoid_id}", response_model=FactoidResponseSchema)
async def update_factoid(
    factoid_id: UUID,
    body: UpdateFactoidRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> FactoidResponseSchema:
    use_case = container.build_update_factoid_use_case()
    updated = await use_case.execute(
        UpdateFactoidInput(
            workspace_id=workspace.id,
            factoid_id=factoid_id,
            factoid_type=_patch_required(body, "factoid_type", body.factoid_type),
            summary=_patch_required(body, "summary", body.summary),
            person_id=_patch_nullable(body, "person_id", body.person_id),
            institution_id=_patch_nullable(body, "institution_id", body.institution_id),
            year_start=_patch_nullable(body, "year_start", body.year_start),
            year_end=_patch_nullable(body, "year_end", body.year_end),
            confidence=_patch_required(body, "confidence", body.confidence),
            attributes=_patch_required(body, "attributes", body.attributes),
        )
    )
    return to_factoid_schema(updated)


@router.delete("/factoids/{factoid_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_factoid(
    factoid_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> Response:
    use_case = container.build_delete_factoid_use_case()
    await use_case.execute(workspace_id=workspace.id, factoid_id=factoid_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ==============================================================================
# Interpersonal Relations
# ==============================================================================


@router.get("/relations", response_model=PaginatedResponseSchema[RelationResponseSchema])
async def list_relations(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    person_id: UUID | None = None,
    relation_type: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponseSchema[RelationResponseSchema]:
    use_case = container.build_list_relations_use_case()
    page = await use_case.execute(
        ListRelationsQuery(
            workspace_id=workspace.id,
            person_id=person_id,
            relation_type=relation_type,
            limit=limit,
            offset=offset,
        )
    )
    return PaginatedResponseSchema(
        items=[to_relation_schema(r) for r in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/relations",
    response_model=RelationResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_relation(
    body: CreateRelationRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> RelationResponseSchema:
    use_case = container.build_create_relation_use_case()
    created = await use_case.execute(
        CreateRelationInput(
            workspace_id=workspace.id,
            source_person_id=body.source_person_id,
            target_person_id=body.target_person_id,
            relation_type=body.relation_type,
            weight=body.weight,
            factoid_id=body.factoid_id,
        )
    )
    return to_relation_schema(created)


@router.patch("/relations/{relation_id}", response_model=RelationResponseSchema)
async def update_relation(
    relation_id: UUID,
    body: UpdateRelationRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> RelationResponseSchema:
    use_case = container.build_update_relation_use_case()
    updated = await use_case.execute(
        UpdateRelationInput(
            workspace_id=workspace.id,
            relation_id=relation_id,
            relation_type=_patch_required(body, "relation_type", body.relation_type),
            weight=_patch_required(body, "weight", body.weight),
        )
    )
    return to_relation_schema(updated)


@router.delete("/relations/{relation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_relation(
    relation_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> Response:
    use_case = container.build_delete_relation_use_case()
    await use_case.execute(workspace_id=workspace.id, relation_id=relation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
