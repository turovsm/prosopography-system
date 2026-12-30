import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from typing import Any
from uuid import UUID, uuid4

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
from app.application.dto.prosopography import PaginatedResult
from app.application.use_cases._er_helpers import (
    build_context_hashes,
    build_er_candidates,
    build_er_input_records,
    resolve_er_config,
)
from app.domain.entities.identity import AuditLog
from app.domain.entities.prosopography import ERCandidate, PersonMergeEvent
from app.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.domain.ports.compute import EntityResolutionPort, ERRunConfig
from app.domain.ports.repositories import ERPersonInput
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.value_objects.common import ERCandidateStatus, ERDecision

__all__ = [
    "ApproveERCandidateUseCase",
    "GetERCandidateDetailUseCase",
    "ListERCandidatesUseCase",
    "ListMergeEventsUseCase",
    "MergePersonsUseCase",
    "RejectERCandidateUseCase",
    "RevertPersonMergeUseCase",
    "RunEntityResolutionUseCase",
    "build_context_hashes",
    "build_er_candidates",
    "build_er_input_records",
    "resolve_er_config",
]

type _Pair = tuple[UUID, UUID]
type _UoWFactory = Callable[[], UnitOfWorkPort]


async def _record_er_audit(
    uow: UnitOfWorkPort,
    *,
    workspace_id: UUID,
    actor_user_id: UUID,
    action: str,
    target_type: str,
    target_id: UUID,
    details: dict[str, Any],
) -> None:
    await uow.audit_logs.add(
        AuditLog(
            id=uuid4(),
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            details=details,
        )
    )


async def _require_workspace(uow: UnitOfWorkPort, workspace_id: UUID) -> None:
    if await uow.workspaces.get_by_id(workspace_id) is None:
        raise NotFoundError("Workspace not found", code="workspace_not_found")


async def _candidate_map(
    uow: UnitOfWorkPort,
    workspace_id: UUID,
    pairs: Sequence[_Pair],
) -> dict[_Pair, ERCandidate]:
    if not pairs:
        return {}
    rows = await uow.er.list_candidates_by_pairs(workspace_id, pairs)
    return {(row.left_person_id, row.right_person_id): row for row in rows}


class RunEntityResolutionUseCase:
    def __init__(
        self,
        *,
        uow_factory: _UoWFactory,
        entity_resolution: EntityResolutionPort,
        default_config: ERRunConfig,
        max_er_batch_size: int,
    ) -> None:
        self._uow_factory = uow_factory
        self._entity_resolution = entity_resolution
        self._default_config = default_config
        self._max_er_batch_size = max_er_batch_size

    async def execute(self, data: RunEntityResolutionInput) -> ERRunSummaryDTO:
        config = resolve_er_config(data, self._default_config)
        workspace_id = data.workspace_id

        # Phase 1: take a bounded, detached snapshot.
        async with self._uow_factory() as uow:
            await _require_workspace(uow, workspace_id)
            persons = await uow.er.load_er_inputs(workspace_id, max_persons=self._max_er_batch_size)
            if len(persons) > self._max_er_batch_size:
                raise ValidationError(
                    f"ER batch exceeds CPP__MAX_ER_BATCH_SIZE ({self._max_er_batch_size})",
                    code="cpp_er_batch_budget_exceeded",
                )

        # Phase 2: hash context, score and map identities without a database transaction.
        records, identities = await asyncio.to_thread(build_er_input_records, persons)
        matches = await self._entity_resolution.run_entity_resolution(records, config=config)
        candidates = await asyncio.to_thread(build_er_candidates, workspace_id, matches, identities)
        pairs: list[_Pair] = []
        auto_pairs: list[_Pair] = []
        hitl_pairs: list[_Pair] = []
        for candidate in candidates:
            pair = (candidate.left_person_id, candidate.right_person_id)
            pairs.append(pair)
            if candidate.decision == ERDecision.HITL_REVIEW:
                hitl_pairs.append(pair)
            elif candidate.decision == ERDecision.AUTO_MERGE and data.apply_auto_merges:
                auto_pairs.append(pair)

        # Phase 3: upsert takes the workspace and person locks until the outer commit.
        async with self._uow_factory() as uow:
            await _require_workspace(uow, workspace_id)
            count = await uow.er.upsert_candidates(workspace_id, candidates)
            # On conflict PostgreSQL retains the existing candidate's UUID.
            persisted = await _candidate_map(uow, workspace_id, pairs)
            event_ids = await self._auto_merge(uow, data, auto_pairs, persisted, persons)
            if event_ids and hitl_pairs:
                # A retired source invalidates its other pending candidates.
                persisted = await _candidate_map(uow, workspace_id, hitl_pairs)
            pending = sum(
                1
                for pair in hitl_pairs
                if (row := persisted.get(pair)) is not None
                and row.status == ERCandidateStatus.PENDING
                and row.decision == ERDecision.HITL_REVIEW
            )
            summary = ERRunSummaryDTO(
                persons_evaluated=len(persons),
                candidates_upserted=count,
                auto_merged_count=len(event_ids),
                hitl_pending_count=pending,
                skipped_auto_merges=len(auto_pairs) - len(event_ids),
                merge_event_ids=event_ids,
            )
            await _record_er_audit(
                uow,
                workspace_id=workspace_id,
                actor_user_id=data.actor_user_id,
                action="er.run",
                target_type="workspace",
                target_id=workspace_id,
                details={
                    **asdict(summary),
                    "merge_event_ids": [str(i) for i in event_ids],
                    "apply_auto_merges": data.apply_auto_merges,
                    "config": asdict(config),
                },
            )
            await uow.commit()
            return summary

    async def _auto_merge(
        self,
        uow: UnitOfWorkPort,
        data: RunEntityResolutionInput,
        pairs: Sequence[_Pair],
        persisted: Mapping[_Pair, ERCandidate],
        persons: Sequence[ERPersonInput],
    ) -> tuple[UUID, ...]:
        if not pairs:
            return ()
        participants = sorted({pid for pair in pairs for pid in pair})
        # Compare once, before this run changes the surviving persons' own context.
        current = await uow.er.load_er_inputs(
            data.workspace_id,
            max_persons=self._max_er_batch_size,
            person_ids=participants,
            for_update=True,
        )
        original = {p.person_id: p for p in persons}
        eligible = {p.person_id for p in current if original.get(p.person_id) == p}
        events = []
        for pair in pairs:
            candidate = persisted.get(pair)
            if (
                candidate is None
                or candidate.status != ERCandidateStatus.PENDING
                or candidate.decision != ERDecision.AUTO_MERGE
                or not eligible.issuperset(pair)
            ):
                continue
            target, source = sorted(pair, key=lambda pid: original[pid].core_id)
            try:
                event = await uow.er.merge_persons(
                    data.workspace_id,
                    source_person_id=source,
                    target_person_id=target,
                    candidate_id=candidate.id,
                    performed_by=data.actor_user_id,
                    auto_merge=True,
                )
            except ConflictError as exc:
                if exc.code not in (
                    "person_is_merged",
                    "er_candidate_reviewed",
                    "er_candidate_not_auto",
                ):
                    raise
                continue
            eligible.remove(source)
            events.append(event.id)
        return tuple(events)


def _validate_page(limit: int, offset: int) -> None:
    if type(limit) is not int or type(offset) is not int or limit < 1 or offset < 0:
        raise ValidationError("Expected limit >= 1 and offset >= 0", code="invalid_pagination")


async def _require_candidate(
    uow: UnitOfWorkPort, workspace_id: UUID, candidate_id: UUID
) -> ERCandidate:
    candidate = await uow.er.get_candidate_by_id(workspace_id, candidate_id)
    if candidate is None:
        raise NotFoundError("Candidate not found", code="er_candidate_not_found")
    return candidate


async def _build_candidate_details(
    uow: UnitOfWorkPort, workspace_id: UUID, candidates: Sequence[ERCandidate]
) -> tuple[ERCandidateDetailDTO, ...]:
    if not candidates:
        return ()
    ids = sorted({pid for c in candidates for pid in (c.left_person_id, c.right_person_id)})
    persons = {p.id: p for p in await uow.er.list_persons_by_ids(workspace_id, ids)}
    if any(pid not in persons for pid in ids):
        raise NotFoundError("Candidate person not found", code="person_not_found")
    return tuple(
        ERCandidateDetailDTO(c, persons[c.left_person_id], persons[c.right_person_id])
        for c in candidates
    )


class ListERCandidatesUseCase:
    def __init__(self, uow_factory: _UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def execute(self, query: ListERCandidatesQuery) -> PaginatedResult[ERCandidateDetailDTO]:
        _validate_page(query.limit, query.offset)
        async with self._uow_factory() as uow:
            rows, total = await uow.er.list_candidates(
                query.workspace_id,
                status=query.status,
                decision=query.decision,
                limit=query.limit,
                offset=query.offset,
            )
            items = await _build_candidate_details(uow, query.workspace_id, rows)
            return PaginatedResult(items, total, query.limit, query.offset)


class GetERCandidateDetailUseCase:
    def __init__(self, uow_factory: _UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, candidate_id: UUID) -> ERCandidateDetailDTO:
        async with self._uow_factory() as uow:
            candidate = await _require_candidate(uow, workspace_id, candidate_id)
            return (await _build_candidate_details(uow, workspace_id, [candidate]))[0]


class ApproveERCandidateUseCase:
    def __init__(self, uow_factory: _UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: ApproveERCandidateInput) -> PersonMergeEvent:
        async with self._uow_factory() as uow:
            candidate = await _require_candidate(uow, data.workspace_id, data.candidate_id)
            if candidate.status != ERCandidateStatus.PENDING:
                raise ConflictError("Candidate already reviewed", code="er_candidate_reviewed")
            left, right = candidate.left_person_id, candidate.right_person_id
            target = data.target_person_id if data.target_person_id is not None else left
            if target not in (left, right):
                raise ValidationError(
                    "Target must belong to this candidate", code="er_invalid_merge_target"
                )
            source = right if target == left else left
            event = await uow.er.merge_persons(
                data.workspace_id,
                source_person_id=source,
                target_person_id=target,
                candidate_id=candidate.id,
                performed_by=data.actor_user_id,
                auto_merge=False,
            )
            await _record_er_audit(
                uow,
                workspace_id=data.workspace_id,
                actor_user_id=data.actor_user_id,
                action="er.candidate_approved",
                target_type="er_candidate",
                target_id=candidate.id,
                details={
                    "source_person_id": str(source),
                    "target_person_id": str(target),
                    "merge_event_id": str(event.id),
                },
            )
            await uow.commit()
            return event


class RejectERCandidateUseCase:
    def __init__(self, uow_factory: _UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: RejectERCandidateInput) -> ERCandidate:
        async with self._uow_factory() as uow:
            candidate = await uow.er.update_candidate_status(
                data.workspace_id,
                data.candidate_id,
                status=ERCandidateStatus.REJECTED,
                reviewed_by=data.actor_user_id,
            )
            await _record_er_audit(
                uow,
                workspace_id=data.workspace_id,
                actor_user_id=data.actor_user_id,
                action="er.candidate_rejected",
                target_type="er_candidate",
                target_id=candidate.id,
                details={
                    "left_person_id": str(candidate.left_person_id),
                    "right_person_id": str(candidate.right_person_id),
                },
            )
            await uow.commit()
            return candidate


async def _audit_merge_event(
    uow: UnitOfWorkPort,
    event: PersonMergeEvent,
    actor_user_id: UUID,
    action: str,
) -> None:
    await _record_er_audit(
        uow,
        workspace_id=event.workspace_id,
        actor_user_id=actor_user_id,
        action=action,
        target_type="person_merge_event",
        target_id=event.id,
        details={
            "source_person_id": str(event.source_person_id),
            "target_person_id": str(event.target_person_id),
            "candidate_id": str(event.candidate_id) if event.candidate_id else None,
        },
    )


class MergePersonsUseCase:
    def __init__(self, uow_factory: _UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: MergePersonsInput) -> PersonMergeEvent:
        async with self._uow_factory() as uow:
            event = await uow.er.merge_persons(
                data.workspace_id,
                source_person_id=data.source_person_id,
                target_person_id=data.target_person_id,
                candidate_id=None,
                performed_by=data.actor_user_id,
                auto_merge=False,
            )
            await _audit_merge_event(uow, event, data.actor_user_id, "er.persons_merged")
            await uow.commit()
            return event


class RevertPersonMergeUseCase:
    def __init__(self, uow_factory: _UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def execute(self, data: RevertPersonMergeInput) -> PersonMergeEvent:
        async with self._uow_factory() as uow:
            event = await uow.er.revert_merge_event(data.workspace_id, data.event_id)
            await _audit_merge_event(uow, event, data.actor_user_id, "er.merge_reverted")
            await uow.commit()
            return event


class ListMergeEventsUseCase:
    def __init__(self, uow_factory: _UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def execute(self, query: ListMergeEventsQuery) -> PaginatedResult[PersonMergeEvent]:
        _validate_page(query.limit, query.offset)
        async with self._uow_factory() as uow:
            rows, total = await uow.er.list_merge_events(
                query.workspace_id,
                is_reverted=query.is_reverted,
                limit=query.limit,
                offset=query.offset,
            )
            return PaginatedResult(tuple(rows), total, query.limit, query.offset)
