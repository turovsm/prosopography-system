from dataclasses import dataclass
from uuid import UUID

from app.domain.entities.prosopography import ERCandidate, Person
from app.domain.value_objects.common import ERCandidateStatus, ERDecision


@dataclass(frozen=True, slots=True)
class RunEntityResolutionInput:
    workspace_id: UUID
    actor_user_id: UUID
    auto_merge_threshold: float | None = None
    hitl_threshold: float | None = None
    chrono_window_years: int | None = None
    weight_name: float | None = None
    weight_date: float | None = None
    weight_context: float | None = None
    min_surname_jw: float | None = None
    apply_auto_merges: bool = True


@dataclass(frozen=True, slots=True)
class ERRunSummaryDTO:
    persons_evaluated: int
    candidates_upserted: int
    auto_merged_count: int
    hitl_pending_count: int
    skipped_auto_merges: int
    merge_event_ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class ListERCandidatesQuery:
    workspace_id: UUID
    status: ERCandidateStatus | None = None
    decision: ERDecision | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class ERCandidateDetailDTO:
    candidate: ERCandidate
    left_person: Person
    right_person: Person


@dataclass(frozen=True, slots=True)
class ApproveERCandidateInput:
    workspace_id: UUID
    actor_user_id: UUID
    candidate_id: UUID
    target_person_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class RejectERCandidateInput:
    workspace_id: UUID
    actor_user_id: UUID
    candidate_id: UUID


@dataclass(frozen=True, slots=True)
class MergePersonsInput:
    workspace_id: UUID
    actor_user_id: UUID
    source_person_id: UUID
    target_person_id: UUID


@dataclass(frozen=True, slots=True)
class RevertPersonMergeInput:
    workspace_id: UUID
    actor_user_id: UUID
    event_id: UUID


@dataclass(frozen=True, slots=True)
class ListMergeEventsQuery:
    workspace_id: UUID
    is_reverted: bool | None = None
    limit: int = 50
    offset: int = 0
