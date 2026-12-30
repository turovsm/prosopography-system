import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from typing import cast
from unittest.mock import AsyncMock, MagicMock, Mock, call
from uuid import UUID, uuid4

import pytest

from app.application.dto.er import (
    ApproveERCandidateInput,
    ListERCandidatesQuery,
    ListMergeEventsQuery,
    RunEntityResolutionInput,
)
from app.application.use_cases.er import (
    ApproveERCandidateUseCase,
    ListERCandidatesUseCase,
    ListMergeEventsUseCase,
    RunEntityResolutionUseCase,
    build_context_hashes,
    build_er_candidates,
    build_er_input_records,
    resolve_er_config,
)
from app.domain.entities.prosopography import Person, PersonMergeEvent
from app.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.domain.ports.compute import EntityResolutionPort, ERMatchResult, ERRunConfig
from app.domain.ports.repositories import EntityResolutionRepositoryPort, ERPersonInput
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.value_objects.common import ERCandidateStatus, ERDecision

CONFIG = ERRunConfig(0.92, 0.6, 12, 0.5, 0.3, 0.2, 0.75)
RUN = RunEntityResolutionInput(uuid4(), uuid4())
# Reverse UUID order to distinguish core-ID survival from canonical pair order.
A, B, C = (UUID(int=n) for n in (3, 2, 1))
PEOPLE = [
    ERPersonInput(pid, i, "Иванов", "Иван", "", "IV", 1800, None, None, None, (), ())
    for i, pid in enumerate((A, B, C), 1)
]
AB = ERMatchResult(1, 2, 0.99, 1.0, None, None, ERDecision.AUTO_MERGE)
AC = replace(AB, right_id=3)
BC = replace(AC, left_id=2, total_score=0.98)
HITL = replace(BC, decision=ERDecision.HITL_REVIEW, total_score=0.7)


def _as_uow(mock: object) -> UnitOfWorkPort:
    return cast(UnitOfWorkPort, mock)


def _as_er(mock: object) -> EntityResolutionPort:
    return cast(EntityResolutionPort, mock)


def test_typed_context_hash_vectors() -> None:
    ref = UUID(int=1)
    assert build_context_hashes(institution_ids=[], document_ids=[]) == ()
    assert build_context_hashes(institution_ids=[ref], document_ids=[]) == (17983274653228128869,)
    assert build_context_hashes(institution_ids=[ref, ref], document_ids=[ref]) == (
        11841884218259701012,
        17983274653228128869,
    )
    values = build_context_hashes(institution_ids=[A, B], document_ids=[B, C])
    assert values == build_context_hashes(institution_ids=[B, A, B], document_ids=[C, B, C])
    assert all(0 <= value < 2**64 for value in values)


def test_hashes_independent_of_hash_seed() -> None:
    script = (
        "from uuid import UUID; "
        "from app.application.use_cases.er import build_context_hashes; "
        "print(build_context_hashes(institution_ids=[UUID(int=1)], document_ids=[]))"
    )
    for seed in ("1", "42"):
        result = subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "PYTHONHASHSEED": seed},
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.stdout.strip() == "(17983274653228128869,)"


def test_overrides_preserve_defaults_and_zero() -> None:
    assert resolve_er_config(RUN, CONFIG) == CONFIG
    data = replace(RUN, hitl_threshold=0, weight_context=0, chrono_window_years=0, min_surname_jw=0)
    assert resolve_er_config(data, CONFIG) == replace(
        CONFIG, hitl_threshold=0, weight_context=0, chrono_window_years=0, min_surname_jw=0
    )
    assert (
        resolve_er_config(replace(RUN, weight_name=1e-9, weight_date=1), CONFIG).weight_name == 1e-9
    )


@pytest.mark.parametrize(
    "data",
    [
        replace(RUN, auto_merge_threshold=0.5),
        replace(RUN, hitl_threshold=-1),
        replace(RUN, min_surname_jw=1.1),
        replace(RUN, auto_merge_threshold=float("nan")),
        replace(RUN, weight_date=float("inf")),
        replace(RUN, weight_context=-1),
        replace(RUN, weight_name=0),
        replace(RUN, weight_name=1e-12),
        replace(RUN, weight_date=True),
        replace(RUN, auto_merge_threshold=True),
        replace(RUN, chrono_window_years=True),
        replace(RUN, chrono_window_years=-1),
        replace(RUN, chrono_window_years=32768),
    ],
)
async def test_invalid_config_before_database_access(data: RunEntityResolutionInput) -> None:
    factory = Mock()
    run = RunEntityResolutionUseCase(
        uow_factory=cast(Callable[[], UnitOfWorkPort], factory),
        entity_resolution=_as_er(AsyncMock()),
        default_config=CONFIG,
        max_er_batch_size=3,
    )
    with pytest.raises(ValidationError) as err:
        await run.execute(data)
    assert err.value.code == "invalid_er_config"
    factory.assert_not_called()


def test_identity_mapping_and_invalid_matches() -> None:
    records, ids = build_er_input_records(PEOPLE)
    assert records[0].birth_min == 1800 and records[0].death_max is None
    assert all(r.is_new for r in records)
    candidates = build_er_candidates(RUN.workspace_id, [BC, AC, AB], ids)
    assert [(c.left_person_id, c.right_person_id) for c in candidates] == [(B, A), (C, A), (C, B)]
    assert candidates[0].date_score is None
    with pytest.raises(ValidationError):
        build_er_input_records([PEOPLE[0], PEOPLE[0]])
    invalid_ids = {1: A, 2: cast(UUID, cast(object, "not-a-uuid"))}
    with pytest.raises(ValidationError) as err:
        build_er_candidates(RUN.workspace_id, [AB], invalid_ids)
    assert err.value.code == "invalid_er_match"
    for invalid in ([AB, AB], [replace(AB, left_id=999)], [replace(AB, right_id=1)]):
        with pytest.raises(ValidationError):
            build_er_candidates(RUN.workspace_id, invalid, ids)


def _uow() -> MagicMock:
    uow = MagicMock(spec=UnitOfWorkPort)
    uow.__aenter__.return_value = uow
    uow.er = MagicMock(spec=EntityResolutionRepositoryPort)
    uow.workspaces.get_by_id = AsyncMock()
    uow.audit_logs.add = AsyncMock()
    return uow


class RunFixture:
    def __init__(self, matches: list[ERMatchResult]) -> None:
        self.read = _uow()
        self.write = _uow()
        self.factory = Mock(side_effect=[self.read, self.write])
        self.compute = MagicMock(spec=EntityResolutionPort)
        self.read.er.load_er_inputs.return_value = PEOPLE
        self.write.er.load_er_inputs.return_value = PEOPLE
        self.write.er.upsert_candidates.return_value = len(matches)
        self.persisted = build_er_candidates(RUN.workspace_id, matches, {1: A, 2: B, 3: C})
        self.write.er.list_candidates_by_pairs.return_value = self.persisted
        self.compute.run_entity_resolution.return_value = matches
        self.run = RunEntityResolutionUseCase(
            uow_factory=cast(Callable[[], UnitOfWorkPort], self.factory),
            entity_resolution=_as_er(self.compute),
            default_config=CONFIG,
            max_er_batch_size=3,
        )


async def test_phases_and_one_recheck_for_shared_survivor() -> None:
    case = RunFixture([BC, AC, AB])

    def score(*_args: object, **_kwargs: object) -> list[ERMatchResult]:
        case.read.__aexit__.assert_awaited_once()
        case.write.__aenter__.assert_not_awaited()
        return [BC, AC, AB]

    case.compute.run_entity_resolution.side_effect = score
    events = [PersonMergeEvent(uuid4(), RUN.workspace_id, src, A) for src in (B, C)]
    case.write.er.merge_persons.side_effect = events
    summary = await case.run.execute(RUN)
    assert summary.auto_merged_count == 2 and summary.skipped_auto_merges == 1
    assert summary.merge_event_ids == tuple(e.id for e in events)
    case.write.er.load_er_inputs.assert_awaited_once_with(
        RUN.workspace_id, max_persons=3, person_ids=[C, B, A], for_update=True
    )
    assert case.write.er.merge_persons.await_args_list == [
        call(
            RUN.workspace_id,
            source_person_id=src,
            target_person_id=A,
            candidate_id=case.persisted[i].id,
            performed_by=RUN.actor_user_id,
            auto_merge=True,
        )
        for i, src in enumerate((B, C))
    ]
    case.read.commit.assert_not_awaited()
    case.write.audit_logs.add.assert_awaited_once()
    case.write.commit.assert_awaited_once()


async def test_overlap_is_not_redirected_and_hitl_recounted() -> None:
    case = RunFixture([HITL, AB])
    case.write.er.merge_persons.return_value = PersonMergeEvent(uuid4(), RUN.workspace_id, B, A)
    case.write.er.list_candidates_by_pairs.side_effect = [
        case.persisted,
        [replace(case.persisted[1], status=ERCandidateStatus.REJECTED)],
    ]
    summary = await case.run.execute(RUN)
    assert summary.hitl_pending_count == 0
    assert case.write.er.list_candidates_by_pairs.await_args_list[-1] == call(
        RUN.workspace_id, [(C, B)]
    )
    overlapping = RunFixture([BC, AB])
    overlapping.write.er.merge_persons.return_value = PersonMergeEvent(
        uuid4(), RUN.workspace_id, B, A
    )
    result = await overlapping.run.execute(RUN)
    assert result.auto_merged_count == result.skipped_auto_merges == 1
    overlapping.write.er.merge_persons.assert_awaited_once()


@pytest.mark.parametrize(
    "reason", ["name", "context", "inactive", "missing", "reviewed", "disabled"]
)
async def test_ineligible_auto_pairs_and_no_redundant_hitl_query(reason: str) -> None:
    case = RunFixture([AB, HITL])
    repo = case.write.er
    if reason == "name":
        repo.load_er_inputs.return_value = [replace(PEOPLE[0], surname="Другой"), PEOPLE[1]]
    elif reason == "context":
        repo.load_er_inputs.return_value = [replace(PEOPLE[0], document_ids=(uuid4(),)), PEOPLE[1]]
    elif reason == "inactive":
        repo.load_er_inputs.return_value = [PEOPLE[1]]
    elif reason == "missing":
        repo.list_candidates_by_pairs.return_value = case.persisted[1:]
    elif reason == "reviewed":
        case.persisted[0].status = ERCandidateStatus.REJECTED
    summary = await case.run.execute(replace(RUN, apply_auto_merges=reason != "disabled"))
    assert summary.skipped_auto_merges == (0 if reason == "disabled" else 1)
    assert summary.auto_merged_count == 0 and summary.hitl_pending_count == 1
    repo.list_candidates_by_pairs.assert_awaited_once()
    repo.merge_persons.assert_not_awaited()
    if reason == "disabled":
        repo.load_er_inputs.assert_not_awaited()


@pytest.mark.parametrize(
    "code", ["person_is_merged", "er_candidate_reviewed", "er_candidate_not_auto"]
)
async def test_expected_conflicts_continue(code: str) -> None:
    case = RunFixture([AB, AC])
    event = PersonMergeEvent(uuid4(), RUN.workspace_id, C, A)
    case.write.er.merge_persons.side_effect = [ConflictError("review", code=code), event]
    result = await case.run.execute(RUN)
    assert result.skipped_auto_merges == 1 and result.merge_event_ids == (event.id,)
    case.write.commit.assert_awaited_once()


@pytest.mark.parametrize("step", ["compute", "merge", "audit"])
async def test_unexpected_error_never_commits(step: str) -> None:
    case = RunFixture([AB])
    case.write.er.merge_persons.return_value = PersonMergeEvent(uuid4(), RUN.workspace_id, B, A)
    operation = {
        "compute": case.compute.run_entity_resolution,
        "merge": case.write.er.merge_persons,
        "audit": case.write.audit_logs.add,
    }[step]
    operation.side_effect = ConflictError("failure", code="er_reference_conflict")
    with pytest.raises(ConflictError):
        await case.run.execute(RUN)
    if step == "compute":
        case.write.__aenter__.assert_not_awaited()
    case.write.commit.assert_not_awaited()


async def test_budget_and_workspace_failure() -> None:
    case = RunFixture([])
    case.read.er.load_er_inputs.return_value = [*PEOPLE, PEOPLE[0]]
    with pytest.raises(ValidationError) as err:
        await case.run.execute(RUN)
    assert err.value.code == "cpp_er_batch_budget_exceeded"
    case.compute.run_entity_resolution.assert_not_awaited()
    missing = RunFixture([])
    missing.write.workspaces.get_by_id.return_value = None
    with pytest.raises(NotFoundError):
        await missing.run.execute(RUN)
    missing.write.er.upsert_candidates.assert_not_awaited()


@pytest.mark.parametrize("selected", [None, A, B])
async def test_approval_target(selected: UUID | None) -> None:
    uow = _uow()
    candidate = build_er_candidates(RUN.workspace_id, [AB], {1: A, 2: B})[0]
    uow.er.get_candidate_by_id.return_value = candidate
    target = selected if selected is not None else B
    source = B if target == A else A
    event = PersonMergeEvent(uuid4(), RUN.workspace_id, source, target)
    uow.er.merge_persons.return_value = event
    data = ApproveERCandidateInput(RUN.workspace_id, RUN.actor_user_id, candidate.id, selected)
    assert await ApproveERCandidateUseCase(lambda: _as_uow(uow)).execute(data) == event
    uow.er.merge_persons.assert_awaited_once_with(
        RUN.workspace_id,
        source_person_id=source,
        target_person_id=target,
        candidate_id=candidate.id,
        performed_by=RUN.actor_user_id,
        auto_merge=False,
    )
    uow.commit.assert_awaited_once()


async def test_invalid_target_or_reviewed_candidate() -> None:
    uow = _uow()
    candidate = build_er_candidates(RUN.workspace_id, [AB], {1: A, 2: B})[0]
    uow.er.get_candidate_by_id.return_value = candidate
    use_case = ApproveERCandidateUseCase(lambda: _as_uow(uow))
    data = ApproveERCandidateInput(RUN.workspace_id, RUN.actor_user_id, candidate.id, C)
    with pytest.raises(ValidationError) as exc:
        await use_case.execute(data)
    assert exc.value.code == "er_invalid_merge_target"
    candidate.status = ERCandidateStatus.REJECTED
    with pytest.raises(ConflictError):
        await use_case.execute(data)
    uow.er.merge_persons.assert_not_awaited()
    uow.audit_logs.add.assert_not_awaited()
    uow.commit.assert_not_awaited()


@pytest.mark.parametrize(("limit", "offset"), [(0, 0), (-1, 0), (1, -1)])
async def test_invalid_pagination(limit: int, offset: int) -> None:
    factory = Mock()
    uow_factory = cast(Callable[[], UnitOfWorkPort], factory)
    with pytest.raises(ValidationError):
        await ListERCandidatesUseCase(uow_factory).execute(
            ListERCandidatesQuery(RUN.workspace_id, limit=limit, offset=offset)
        )
    with pytest.raises(ValidationError):
        await ListMergeEventsUseCase(uow_factory).execute(
            ListMergeEventsQuery(RUN.workspace_id, limit=limit, offset=offset)
        )
    factory.assert_not_called()


async def test_candidate_hydration_batched() -> None:
    uow = _uow()
    rows = build_er_candidates(RUN.workspace_id, [AB, AC], {1: A, 2: B, 3: C})
    uow.er.list_candidates.return_value = (rows, 2)
    people = [Person(pid, RUN.workspace_id, "Name", "name", "N") for pid in (A, B, C)]
    uow.er.list_persons_by_ids.return_value = people
    query = ListERCandidatesQuery(RUN.workspace_id)
    use_case = ListERCandidatesUseCase(lambda: _as_uow(uow))
    page = await use_case.execute(query)
    assert [item.candidate for item in page.items] == rows
    uow.er.list_persons_by_ids.assert_awaited_once_with(RUN.workspace_id, [C, B, A])
    uow.er.list_candidates.return_value = ([], 2)
    assert not (await use_case.execute(replace(query, offset=2))).items
    uow.er.list_persons_by_ids.assert_awaited_once()
    uow.er.list_candidates.return_value = (rows, 2)
    uow.er.list_persons_by_ids.return_value = people[:2]
    with pytest.raises(NotFoundError):
        await use_case.execute(query)
