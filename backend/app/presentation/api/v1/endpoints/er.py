import copy
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.application.dto.er import (
    ApproveERCandidateInput,
    ERCandidateDetailDTO,
    ERRunSummaryDTO,
    ListERCandidatesQuery,
    ListMergeEventsQuery,
    MergePersonsInput,
    RejectERCandidateInput,
    RevertPersonMergeInput,
    RunEntityResolutionInput,
)
from app.core.container import AppContainer
from app.domain.entities.identity import User, Workspace
from app.domain.entities.prosopography import ERCandidate, PersonMergeEvent
from app.domain.value_objects.common import ERCandidateStatus, ERDecision
from app.presentation.api.dependencies import (
    get_authorized_workspace,
    get_container,
    get_current_user,
)
from app.presentation.api.v1.endpoints.prosopography import to_person_schema
from app.presentation.api.v1.schemas.er import (
    ApproveERCandidateRequestSchema,
    ERCandidateListResponseSchema,
    ERCandidateResponseSchema,
    ERRunSummaryResponseSchema,
    MergePersonsRequestSchema,
    PersonMergeEventListResponseSchema,
    PersonMergeEventResponseSchema,
    RejectERCandidateResponseSchema,
    RunEntityResolutionRequestSchema,
)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["entity-resolution"])


def to_er_run_summary_schema(summary: ERRunSummaryDTO) -> ERRunSummaryResponseSchema:
    return ERRunSummaryResponseSchema(
        persons_evaluated=summary.persons_evaluated,
        candidates_upserted=summary.candidates_upserted,
        auto_merged_count=summary.auto_merged_count,
        hitl_pending_count=summary.hitl_pending_count,
        skipped_auto_merges=summary.skipped_auto_merges,
        merge_event_ids=list(summary.merge_event_ids),
    )


def to_er_candidate_summary_schema(candidate: ERCandidate) -> RejectERCandidateResponseSchema:
    return RejectERCandidateResponseSchema(
        id=candidate.id,
        workspace_id=candidate.workspace_id,
        left_person_id=candidate.left_person_id,
        right_person_id=candidate.right_person_id,
        total_score=candidate.total_score,
        name_score=candidate.name_score,
        date_score=candidate.date_score,
        context_score=candidate.context_score,
        decision=candidate.decision,
        status=candidate.status,
        reviewed_by=candidate.reviewed_by,
        reviewed_at=candidate.reviewed_at,
        created_at=candidate.created_at,
    )


def to_er_candidate_schema(detail: ERCandidateDetailDTO) -> ERCandidateResponseSchema:
    return ERCandidateResponseSchema(
        **to_er_candidate_summary_schema(detail.candidate).model_dump(),
        left_person=to_person_schema(detail.left_person),
        right_person=to_person_schema(detail.right_person),
    )


def to_person_merge_event_schema(event: PersonMergeEvent) -> PersonMergeEventResponseSchema:
    return PersonMergeEventResponseSchema(
        id=event.id,
        workspace_id=event.workspace_id,
        source_person_id=event.source_person_id,
        target_person_id=event.target_person_id,
        candidate_id=event.candidate_id,
        performed_by=event.performed_by,
        is_reverted=event.is_reverted,
        reverted_at=event.reverted_at,
        created_at=event.created_at,
        reassigned_refs=copy.deepcopy(event.reassigned_refs),
    )


@router.post("/er/run", response_model=ERRunSummaryResponseSchema)
async def run_entity_resolution(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    current_user: Annotated[User, Depends(get_current_user)],
    payload: RunEntityResolutionRequestSchema | None = None,
) -> ERRunSummaryResponseSchema:
    body = payload if payload is not None else RunEntityResolutionRequestSchema()
    use_case = container.build_run_entity_resolution_use_case()
    summary = await use_case.execute(
        RunEntityResolutionInput(
            workspace_id=workspace.id,
            actor_user_id=current_user.id,
            auto_merge_threshold=body.auto_merge_threshold,
            hitl_threshold=body.hitl_threshold,
            chrono_window_years=body.chrono_window_years,
            weight_name=body.weight_name,
            weight_date=body.weight_date,
            weight_context=body.weight_context,
            min_surname_jw=body.min_surname_jw,
            apply_auto_merges=body.apply_auto_merges,
        )
    )
    return to_er_run_summary_schema(summary)


@router.get("/er/candidates", response_model=ERCandidateListResponseSchema)
async def list_er_candidates(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    status: ERCandidateStatus | None = None,
    decision: ERDecision | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ERCandidateListResponseSchema:
    use_case = container.build_list_er_candidates_use_case()
    page = await use_case.execute(
        ListERCandidatesQuery(
            workspace_id=workspace.id, status=status, decision=decision, limit=limit, offset=offset
        )
    )
    return ERCandidateListResponseSchema(
        items=[to_er_candidate_schema(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/er/candidates/{candidate_id}", response_model=ERCandidateResponseSchema)
async def get_er_candidate(
    candidate_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> ERCandidateResponseSchema:
    use_case = container.build_get_er_candidate_detail_use_case()
    detail = await use_case.execute(workspace_id=workspace.id, candidate_id=candidate_id)
    return to_er_candidate_schema(detail)


@router.post("/er/candidates/{candidate_id}/approve", response_model=PersonMergeEventResponseSchema)
async def approve_er_candidate(
    candidate_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    current_user: Annotated[User, Depends(get_current_user)],
    payload: ApproveERCandidateRequestSchema | None = None,
) -> PersonMergeEventResponseSchema:
    body = payload if payload is not None else ApproveERCandidateRequestSchema()
    use_case = container.build_approve_er_candidate_use_case()
    event = await use_case.execute(
        ApproveERCandidateInput(
            workspace_id=workspace.id,
            actor_user_id=current_user.id,
            candidate_id=candidate_id,
            target_person_id=body.target_person_id,
        )
    )
    return to_person_merge_event_schema(event)


@router.post("/er/candidates/{candidate_id}/reject", response_model=RejectERCandidateResponseSchema)
async def reject_er_candidate(
    candidate_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> RejectERCandidateResponseSchema:
    use_case = container.build_reject_er_candidate_use_case()
    candidate = await use_case.execute(
        RejectERCandidateInput(
            workspace_id=workspace.id,
            actor_user_id=current_user.id,
            candidate_id=candidate_id,
        )
    )
    return to_er_candidate_summary_schema(candidate)


@router.post("/persons/merge", response_model=PersonMergeEventResponseSchema)
async def merge_persons(
    body: MergePersonsRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> PersonMergeEventResponseSchema:
    use_case = container.build_merge_persons_use_case()
    event = await use_case.execute(
        MergePersonsInput(
            workspace_id=workspace.id,
            actor_user_id=current_user.id,
            source_person_id=body.source_person_id,
            target_person_id=body.target_person_id,
        )
    )
    return to_person_merge_event_schema(event)


@router.get("/merges", response_model=PersonMergeEventListResponseSchema)
async def list_merge_events(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    is_reverted: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PersonMergeEventListResponseSchema:
    use_case = container.build_list_merge_events_use_case()
    page = await use_case.execute(
        ListMergeEventsQuery(
            workspace_id=workspace.id, is_reverted=is_reverted, limit=limit, offset=offset
        )
    )
    return PersonMergeEventListResponseSchema(
        items=[to_person_merge_event_schema(event) for event in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("/merges/{event_id}/revert", response_model=PersonMergeEventResponseSchema)
async def revert_person_merge(
    event_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> PersonMergeEventResponseSchema:
    use_case = container.build_revert_person_merge_use_case()
    event = await use_case.execute(
        RevertPersonMergeInput(
            workspace_id=workspace.id,
            actor_user_id=current_user.id,
            event_id=event_id,
        )
    )
    return to_person_merge_event_schema(event)
