import math
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.exceptions import ValidationError
from app.domain.value_objects.common import ERCandidateStatus, ERDecision
from app.presentation.api.v1.schemas.prosopography import (
    PaginatedResponseSchema,
    PersonResponseSchema,
)


class _ERRequestSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


_Threshold = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]
_Weight = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]


def _contains_nonfinite(value: object) -> bool:
    if isinstance(value, dict):
        return any(_contains_nonfinite(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_nonfinite(item) for item in value)
    return isinstance(value, float) and not math.isfinite(value)


class RunEntityResolutionRequestSchema(_ERRequestSchema):
    auto_merge_threshold: _Threshold | None = None
    hitl_threshold: _Threshold | None = None
    chrono_window_years: Annotated[int, Field(strict=True, ge=0, le=32767)] | None = None
    weight_name: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)] | None = None
    weight_date: _Weight | None = None
    weight_context: _Weight | None = None
    min_surname_jw: _Threshold | None = None
    apply_auto_merges: bool = Field(default=True, strict=True)

    @model_validator(mode="before")
    @classmethod
    def reject_nonfinite_numbers(cls, data: object) -> object:
        # FastAPI echoes invalid inputs in its validation response, which cannot encode infinity.
        if _contains_nonfinite(data):
            raise ValidationError("ER parameters must be finite", code="invalid_er_config")
        return data


class ERRunSummaryResponseSchema(BaseModel):
    persons_evaluated: int
    candidates_upserted: int
    auto_merged_count: int
    hitl_pending_count: int
    skipped_auto_merges: int
    merge_event_ids: list[UUID]


class RejectERCandidateResponseSchema(BaseModel):
    id: UUID
    workspace_id: UUID
    left_person_id: UUID
    right_person_id: UUID
    total_score: float
    name_score: float
    date_score: float | None
    context_score: float | None
    decision: ERDecision
    status: ERCandidateStatus
    reviewed_by: UUID | None
    reviewed_at: datetime | None
    created_at: datetime | None


class ERCandidateResponseSchema(RejectERCandidateResponseSchema):
    left_person: PersonResponseSchema
    right_person: PersonResponseSchema


class ERCandidateListResponseSchema(PaginatedResponseSchema[ERCandidateResponseSchema]):
    pass


class ApproveERCandidateRequestSchema(_ERRequestSchema):
    target_person_id: UUID | None = None


class MergePersonsRequestSchema(_ERRequestSchema):
    source_person_id: UUID
    target_person_id: UUID


class PersonMergeEventResponseSchema(BaseModel):
    id: UUID
    workspace_id: UUID
    source_person_id: UUID
    target_person_id: UUID
    candidate_id: UUID | None
    reassigned_refs: dict[str, Any]
    performed_by: UUID | None
    is_reverted: bool
    reverted_at: datetime | None
    created_at: datetime | None


class PersonMergeEventListResponseSchema(PaginatedResponseSchema[PersonMergeEventResponseSchema]):
    pass
