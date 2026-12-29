from copy import deepcopy

from app.domain.entities.prosopography import (
    Affiliation,
    ERCandidate,
    Factoid,
    Institution,
    Person,
    PersonMergeEvent,
    PersonRelation,
    ProvenanceSpan,
)
from app.domain.value_objects.common import TextSpan, YearRange
from app.infrastructure.db.models.prosopography import (
    AffiliationModel,
    ERCandidateModel,
    FactoidModel,
    InstitutionModel,
    PersonMergeEventModel,
    PersonModel,
    PersonRelationModel,
    ProvenanceSpanModel,
)


def person_to_domain(model: PersonModel) -> Person:
    return Person(
        id=model.id,
        workspace_id=model.workspace_id,
        core_id=model.core_id,
        surname=model.surname,
        given_name=model.given_name,
        patronymic=model.patronymic,
        given_name_normalized=model.given_name_normalized,
        surname_normalized=model.surname_normalized,
        patronymic_normalized=model.patronymic_normalized,
        surname_phonetic=model.surname_phonetic,
        birth=YearRange(min_year=model.birth_year_min, max_year=model.birth_year_max),
        death=YearRange(min_year=model.death_year_min, max_year=model.death_year_max),
        attributes=dict(model.attributes_json),
        is_merged=model.is_merged,
        merged_into_id=model.merged_into_id,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def institution_to_domain(model: InstitutionModel) -> Institution:
    return Institution(
        id=model.id,
        workspace_id=model.workspace_id,
        core_id=model.core_id,
        name=model.name,
        name_normalized=model.name_normalized,
        institution_type=model.institution_type,
        location=model.location,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def affiliation_to_domain(model: AffiliationModel) -> Affiliation:
    return Affiliation(
        id=model.id,
        workspace_id=model.workspace_id,
        person_id=model.person_id,
        institution_id=model.institution_id,
        document_id=model.document_id,
        role_title=model.role_title,
        period=YearRange(min_year=model.start_year, max_year=model.end_year),
        weight=model.weight,
        created_at=model.created_at,
    )


def factoid_to_domain(model: FactoidModel) -> Factoid:
    return Factoid(
        id=model.id,
        workspace_id=model.workspace_id,
        document_id=model.document_id,
        person_id=model.person_id,
        original_person_id=model.original_person_id,
        institution_id=model.institution_id,
        factoid_type=model.factoid_type,
        summary=model.summary,
        attributes=dict(model.attributes_json),
        period=YearRange(min_year=model.year_start, max_year=model.year_end),
        confidence=model.confidence,
        created_at=model.created_at,
    )


def provenance_span_to_domain(model: ProvenanceSpanModel) -> ProvenanceSpan:
    return ProvenanceSpan(
        id=model.id,
        workspace_id=model.workspace_id,
        factoid_id=model.factoid_id,
        document_id=model.document_id,
        chunk_id=model.chunk_id,
        quote_text=model.quote_text,
        span=TextSpan(char_start=model.char_start, char_end=model.char_end),
        edit_distance=model.edit_distance,
        similarity=model.similarity,
        created_at=model.created_at,
    )


def person_relation_to_domain(model: PersonRelationModel) -> PersonRelation:
    return PersonRelation(
        id=model.id,
        workspace_id=model.workspace_id,
        source_person_id=model.source_person_id,
        target_person_id=model.target_person_id,
        relation_type=model.relation_type,
        weight=model.weight,
        factoid_id=model.factoid_id,
        created_at=model.created_at,
    )


def er_candidate_to_domain(model: ERCandidateModel) -> ERCandidate:
    return ERCandidate(
        id=model.id,
        workspace_id=model.workspace_id,
        left_person_id=model.left_person_id,
        right_person_id=model.right_person_id,
        total_score=model.total_score,
        name_score=model.name_score,
        date_score=model.date_score,
        context_score=model.context_score,
        decision=model.decision,
        status=model.status,
        reviewed_by=model.reviewed_by,
        reviewed_at=model.reviewed_at,
        created_at=model.created_at,
    )


def person_merge_event_to_domain(model: PersonMergeEventModel) -> PersonMergeEvent:
    return PersonMergeEvent(
        id=model.id,
        workspace_id=model.workspace_id,
        source_person_id=model.source_person_id,
        target_person_id=model.target_person_id,
        candidate_id=model.candidate_id,
        performed_by=model.performed_by,
        reassigned_refs=deepcopy(model.reassigned_refs_json),
        is_reverted=model.is_reverted,
        reverted_at=model.reverted_at,
        created_at=model.created_at,
    )
