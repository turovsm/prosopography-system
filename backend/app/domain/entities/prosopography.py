from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from app.domain.value_objects.common import (
    ERCandidateStatus,
    ERDecision,
    TextSpan,
    YearRange,
)


@dataclass(slots=True)
class Person:
    id: UUID
    workspace_id: UUID
    surname: str
    surname_normalized: str
    surname_phonetic: str
    core_id: int | None = None
    given_name: str = ""
    patronymic: str = ""
    given_name_normalized: str = ""
    patronymic_normalized: str = ""
    birth: YearRange = field(default_factory=YearRange)
    death: YearRange = field(default_factory=YearRange)
    attributes: dict[str, Any] = field(default_factory=dict)
    is_merged: bool = False
    merged_into_id: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class Institution:
    id: UUID
    workspace_id: UUID
    name: str
    name_normalized: str
    core_id: int | None = None
    institution_type: str = "other"
    location: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class Affiliation:
    id: UUID
    workspace_id: UUID
    person_id: UUID
    institution_id: UUID
    document_id: UUID | None = None
    role_title: str = ""
    period: YearRange = field(default_factory=YearRange)
    weight: float = 1.0
    created_at: datetime | None = None


@dataclass(slots=True)
class Factoid:
    id: UUID
    workspace_id: UUID
    document_id: UUID
    factoid_type: str
    summary: str
    person_id: UUID | None = None
    original_person_id: UUID | None = None
    institution_id: UUID | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    period: YearRange = field(default_factory=YearRange)
    confidence: float = 1.0
    created_at: datetime | None = None


@dataclass(slots=True)
class ProvenanceSpan:
    id: UUID
    workspace_id: UUID
    factoid_id: UUID
    document_id: UUID
    quote_text: str
    span: TextSpan
    edit_distance: int
    similarity: float
    chunk_id: UUID | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class PersonRelation:
    id: UUID
    workspace_id: UUID
    source_person_id: UUID
    target_person_id: UUID
    relation_type: str
    weight: float = 1.0
    factoid_id: UUID | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class ERCandidate:
    id: UUID
    workspace_id: UUID
    left_person_id: UUID
    right_person_id: UUID
    total_score: float
    name_score: float
    decision: ERDecision
    date_score: float | None = None
    context_score: float | None = None
    status: ERCandidateStatus = ERCandidateStatus.PENDING
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class PersonMergeEvent:
    id: UUID
    workspace_id: UUID
    source_person_id: UUID
    target_person_id: UUID
    candidate_id: UUID | None = None
    reassigned_refs: dict[str, Any] = field(default_factory=dict)
    performed_by: UUID | None = None
    is_reverted: bool = False
    reverted_at: datetime | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class GraphSnapshot:
    id: UUID
    workspace_id: UUID
    node_count: int
    edge_count: int
    num_communities: int
    modularity: float
    config: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
