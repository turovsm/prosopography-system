from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.domain.entities.corpus import Document, DocumentChunk
from app.domain.entities.identity import AuditLog, SchemaPreset, User, Workspace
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
from app.domain.value_objects.common import DocumentStatus, ERCandidateStatus, ERDecision


class UserRepositoryPort(Protocol):
    async def get_by_id(self, user_id: UUID) -> User | None: ...

    async def get_by_id_for_update(self, user_id: UUID) -> User | None: ...

    async def get_by_email(self, email: str) -> User | None: ...

    async def list_all(self, *, limit: int, offset: int) -> list[User]: ...

    async def add(self, user: User) -> User: ...

    async def update(self, user: User) -> User: ...


class WorkspaceRepositoryPort(Protocol):
    async def get_by_id(self, workspace_id: UUID) -> Workspace | None: ...

    async def get_by_owner_and_slug(self, owner_id: UUID, slug: str) -> Workspace | None: ...

    async def list_for_owner(self, owner_id: UUID) -> list[Workspace]: ...

    async def count_for_owner(self, owner_id: UUID) -> int: ...

    async def add(self, workspace: Workspace) -> Workspace: ...

    async def update(self, workspace: Workspace) -> Workspace: ...

    async def delete(self, workspace_id: UUID) -> None: ...


class SchemaPresetRepositoryPort(Protocol):
    async def get_by_id(self, preset_id: UUID) -> SchemaPreset | None: ...

    async def get_by_slug(self, slug: str) -> SchemaPreset | None: ...

    async def list_all(self) -> list[SchemaPreset]: ...

    async def add(self, preset: SchemaPreset) -> SchemaPreset: ...

    async def update(self, preset: SchemaPreset) -> SchemaPreset: ...

    async def delete(self, preset_id: UUID) -> None: ...


class AuditLogRepositoryPort(Protocol):
    async def add(self, entry: AuditLog) -> AuditLog: ...

    async def list_recent(self, *, limit: int, offset: int) -> list[AuditLog]: ...


class DocumentRepositoryPort(Protocol):
    async def get_by_id(self, workspace_id: UUID, document_id: UUID) -> Document | None: ...

    async def get_by_sha256(self, workspace_id: UUID, content_sha256: str) -> Document | None: ...

    async def list_for_workspace(
        self,
        workspace_id: UUID,
        *,
        limit: int,
        offset: int,
    ) -> list[Document]: ...

    async def add(self, document: Document) -> Document: ...

    async def update_status(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        status: DocumentStatus,
        error_message: str | None = None,
    ) -> Document: ...

    async def mark_pending_for_extraction(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        reprocess: bool,
    ) -> Document:
        """Atomically lock the document, validate status, and transition to PENDING."""
        ...

    async def claim_for_extraction(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        reprocess: bool,
        stale_after_seconds: int,
    ) -> tuple[Document, datetime] | None:
        """Atomically lock & claim a document for extraction, returning (doc, claim_token)."""
        ...

    async def verify_extraction_claim(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        claim_token: datetime,
    ) -> bool:
        """Lock the document row and verify this run still owns the active EXTRACTING claim."""
        ...

    async def fail_claimed_extraction(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        claim_token: datetime,
        error_message: str,
    ) -> bool:
        """Mark the document FAILED only if this run still owns the active EXTRACTING claim."""
        ...

    async def delete(self, workspace_id: UUID, document_id: UUID) -> None: ...

    async def replace_chunks(
        self,
        workspace_id: UUID,
        document_id: UUID,
        chunks: Sequence[DocumentChunk],
    ) -> list[DocumentChunk]: ...

    async def list_chunks(self, workspace_id: UUID, document_id: UUID) -> list[DocumentChunk]: ...


class ProsopographyRepositoryPort(Protocol):
    async def count_active_persons(self, workspace_id: UUID) -> int: ...

    async def list_persons_for_document(
        self,
        workspace_id: UUID,
        document_id: UUID,
    ) -> list[Person]: ...

    async def lock_persons_for_reference(
        self, workspace_id: UUID, person_ids: Sequence[UUID]
    ) -> dict[UUID, Person]: ...

    async def link_document_persons(
        self,
        workspace_id: UUID,
        document_id: UUID,
        person_ids: Sequence[UUID],
    ) -> None: ...

    async def get_person_by_id(self, workspace_id: UUID, person_id: UUID) -> Person | None: ...

    async def list_persons(
        self,
        workspace_id: UUID,
        *,
        query_normalized: str | None = None,
        include_merged: bool = False,
        birth_year_from: int | None = None,
        birth_year_to: int | None = None,
        death_year_from: int | None = None,
        death_year_to: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Person], int]: ...

    async def add_person(self, person: Person) -> Person: ...

    async def update_person(self, person: Person) -> Person: ...

    async def delete_person(self, workspace_id: UUID, person_id: UUID) -> None: ...

    async def get_institution_by_id(
        self,
        workspace_id: UUID,
        institution_id: UUID,
    ) -> Institution | None: ...

    async def get_institution_by_normalized_name(
        self,
        workspace_id: UUID,
        name_normalized: str,
    ) -> Institution | None: ...

    async def list_institutions(
        self,
        workspace_id: UUID,
        *,
        query_normalized: str | None = None,
        institution_type: str | None = None,
        location: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Institution], int]: ...

    async def add_institution(self, institution: Institution) -> Institution: ...

    async def get_or_create_institution(self, institution: Institution) -> Institution: ...

    async def update_institution(self, institution: Institution) -> Institution: ...

    async def delete_institution(self, workspace_id: UUID, institution_id: UUID) -> None: ...

    async def get_affiliation_by_id(
        self,
        workspace_id: UUID,
        affiliation_id: UUID,
    ) -> Affiliation | None: ...

    async def list_affiliations(
        self,
        workspace_id: UUID,
        *,
        person_id: UUID | None = None,
        institution_id: UUID | None = None,
        document_id: UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Affiliation], int]: ...

    async def add_affiliation(self, affiliation: Affiliation) -> Affiliation: ...

    async def update_affiliation(self, affiliation: Affiliation) -> Affiliation: ...

    async def delete_affiliation(self, workspace_id: UUID, affiliation_id: UUID) -> None: ...

    async def get_factoid_by_id(self, workspace_id: UUID, factoid_id: UUID) -> Factoid | None: ...

    async def list_factoids(
        self,
        workspace_id: UUID,
        *,
        document_id: UUID | None = None,
        person_id: UUID | None = None,
        institution_id: UUID | None = None,
        factoid_type: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        min_confidence: float | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Factoid], int]: ...

    async def list_factoids_by_ids(
        self,
        workspace_id: UUID,
        factoid_ids: Sequence[UUID],
    ) -> list[Factoid]: ...

    async def add_factoid(self, factoid: Factoid) -> Factoid: ...

    async def update_factoid(
        self, factoid: Factoid, *, update_person_id: bool = True
    ) -> Factoid: ...

    async def delete_factoid(self, workspace_id: UUID, factoid_id: UUID) -> None: ...

    async def list_provenance_spans_for_factoids(
        self,
        workspace_id: UUID,
        factoid_ids: Sequence[UUID],
    ) -> list[ProvenanceSpan]: ...

    async def list_provenance_spans_for_document(
        self,
        workspace_id: UUID,
        document_id: UUID,
    ) -> list[ProvenanceSpan]: ...

    async def add_provenance_spans(
        self,
        spans: Sequence[ProvenanceSpan],
    ) -> list[ProvenanceSpan]: ...

    async def get_relation_by_id(
        self,
        workspace_id: UUID,
        relation_id: UUID,
    ) -> PersonRelation | None: ...

    async def list_relations(
        self,
        workspace_id: UUID,
        *,
        person_id: UUID | None = None,
        relation_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[PersonRelation], int]: ...

    async def add_relation(self, relation: PersonRelation) -> PersonRelation: ...

    async def update_relation(self, relation: PersonRelation) -> PersonRelation: ...

    async def delete_relation(self, workspace_id: UUID, relation_id: UUID) -> None: ...

    async def delete_document_extractions(
        self,
        workspace_id: UUID,
        document_id: UUID,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class ERPersonInput:
    person_id: UUID
    core_id: int
    surname: str
    given_name: str
    patronymic: str
    surname_phonetic: str
    birth_min: int | None
    birth_max: int | None
    death_min: int | None
    death_max: int | None
    institution_ids: tuple[UUID, ...]
    document_ids: tuple[UUID, ...]


class EntityResolutionRepositoryPort(Protocol):
    async def load_er_inputs(
        self,
        workspace_id: UUID,
        *,
        max_persons: int,
        person_ids: Sequence[UUID] | None = None,
        for_update: bool = False,
    ) -> list[ERPersonInput]:
        """Return at most max_persons + 1 rows. Overflow rows omit context."""
        ...

    async def list_persons_by_ids(
        self, workspace_id: UUID, person_ids: Sequence[UUID]
    ) -> list[Person]: ...

    async def list_candidates_by_pairs(
        self, workspace_id: UUID, pairs: Sequence[tuple[UUID, UUID]]
    ) -> list[ERCandidate]: ...

    async def upsert_candidates(
        self, workspace_id: UUID, candidates: Sequence[ERCandidate]
    ) -> int: ...

    async def get_candidate_by_id(
        self, workspace_id: UUID, candidate_id: UUID
    ) -> ERCandidate | None: ...

    async def list_candidates(
        self,
        workspace_id: UUID,
        *,
        status: ERCandidateStatus | None = None,
        decision: ERDecision | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ERCandidate], int]: ...

    async def update_candidate_status(
        self,
        workspace_id: UUID,
        candidate_id: UUID,
        *,
        status: ERCandidateStatus,
        reviewed_by: UUID | None,
    ) -> ERCandidate: ...

    async def merge_persons(
        self,
        workspace_id: UUID,
        *,
        source_person_id: UUID,
        target_person_id: UUID,
        candidate_id: UUID | None = None,
        performed_by: UUID | None = None,
        auto_merge: bool = False,
    ) -> PersonMergeEvent: ...

    async def revert_merge_event(self, workspace_id: UUID, event_id: UUID) -> PersonMergeEvent: ...

    async def get_merge_event_by_id(
        self, workspace_id: UUID, event_id: UUID
    ) -> PersonMergeEvent | None: ...

    async def list_merge_events(
        self,
        workspace_id: UUID,
        *,
        is_reverted: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[PersonMergeEvent], int]: ...
