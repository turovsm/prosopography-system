"""Versioned JSONB contract for reversing a person merge."""

import json
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from app.domain.exceptions import ConflictError
from app.domain.value_objects.common import ERCandidateStatus as Status
from app.infrastructure.db.models import PersonMergeEventModel


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True, allow_inf_nan=False)


class Source(_Entry):
    is_merged: Literal[False]
    merged_into_id: None


class Assignment(_Entry):
    id: UUID
    person_id: UUID


class FactoidAssignment(Assignment):
    original_person_id: UUID | None


class Endpoints(_Entry):
    id: UUID
    source_person_id: UUID
    target_person_id: UUID

    def moved(self, source: UUID, target: UUID) -> tuple[UUID, UUID]:
        return (
            target if self.source_person_id == source else self.source_person_id,
            target if self.target_person_id == source else self.target_person_id,
        )


class RemovedRelation(Endpoints):
    workspace_id: UUID
    relation_type: str = Field(max_length=100)
    weight: float = Field(gt=0)
    factoid_id: UUID | None
    created_at: AwareDatetime


class DocumentLink(_Entry):
    document_id: UUID
    source_created_at: AwareDatetime
    target_preexisting: bool
    target_created_at: AwareDatetime


class Review(_Entry):
    status: Status
    reviewed_by: UUID | None
    reviewed_at: AwareDatetime | None


class CandidateChange(_Entry):
    id: UUID
    left_person_id: UUID
    right_person_id: UUID
    reason: Literal["initiating", "source_retired"]
    before: Review
    after: Review


class MergeSnapshot(_Entry):
    version: Literal[1]
    source: Source
    factoids: list[FactoidAssignment]
    affiliations: list[Assignment]
    relations_repointed: list[Endpoints]
    relations_removed: list[RemovedRelation]
    document_persons: list[DocumentLink]
    candidates: list[CandidateChange]
    depends_on_event_ids: list[UUID]


def serialize_snapshot(snapshot: MergeSnapshot) -> dict[str, Any]:
    return snapshot.model_dump(mode="json")


def _require(valid: bool) -> None:
    if not valid:
        raise ConflictError("Inconsistent merge snapshot", code="er_invalid_merge_snapshot")


def parse_snapshot(event: PersonMergeEventModel) -> MergeSnapshot:
    try:
        snap = MergeSnapshot.model_validate_json(
            json.dumps(event.reassigned_refs_json), strict=True
        )
    except ValidationError as exc:
        raise ConflictError("Malformed merge snapshot", code="er_invalid_merge_snapshot") from exc
    source, target = event.source_person_id, event.target_person_id
    pair = {source, target}
    groups = (
        [r.id for r in snap.factoids],
        [r.id for r in snap.affiliations],
        [r.id for r in (*snap.relations_repointed, *snap.relations_removed)],
        [r.document_id for r in snap.document_persons],
        [r.id for r in snap.candidates],
        snap.depends_on_event_ids,
    )
    _require(all(len(ids) == len(set(ids)) for ids in groups))
    _require(event.id not in snap.depends_on_event_ids)
    _require(all(a.person_id == source for a in (*snap.factoids, *snap.affiliations)))
    for removed in snap.relations_removed:
        _require(
            removed.workspace_id == event.workspace_id
            and {removed.source_person_id, removed.target_person_id} == pair
        )
    for relation in snap.relations_repointed:
        ends = {relation.source_person_id, relation.target_person_id}
        _require(len(ends) == 2 and source in ends and target not in ends)
    for link in snap.document_persons:
        _require(link.target_preexisting or link.source_created_at == link.target_created_at)
    initiating = [c.id for c in snap.candidates if c.reason == "initiating"]
    _require(initiating == ([] if event.candidate_id is None else [event.candidate_id]))
    for change in snap.candidates:
        persons = {change.left_person_id, change.right_person_id}
        _require(change.left_person_id < change.right_person_id and source in persons)
        _require(
            change.before.status == Status.PENDING
            and change.before.reviewed_at is None
            and change.before.reviewed_by is None
            and change.after.reviewed_at is not None
        )
        if change.reason == "initiating":
            _require(
                persons == pair and change.after.status in (Status.APPROVED, Status.AUTO_MERGED)
            )
        else:
            _require(
                persons != pair
                and change.after.status == Status.REJECTED
                and change.after.reviewed_by is None
            )
    return snap
