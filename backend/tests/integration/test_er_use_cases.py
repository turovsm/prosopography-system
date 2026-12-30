import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, event, func, select

from app.application.dto.er import (
    ApproveERCandidateInput,
    ERRunSummaryDTO,
    ListERCandidatesQuery,
    ListMergeEventsQuery,
    MergePersonsInput,
    RejectERCandidateInput,
    RevertPersonMergeInput,
    RunEntityResolutionInput,
)
from app.core.config import EntityResolutionSettings, get_settings
from app.core.container import AppContainer
from app.domain.entities.corpus import Document
from app.domain.entities.identity import AuditLog, User, Workspace
from app.domain.entities.prosopography import (
    Affiliation,
    Factoid,
    Institution,
    Person,
    PersonMergeEvent,
)
from app.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.domain.ports.compute import ERInputRecord, ERMatchResult, ERRunConfig
from app.domain.ports.repositories import ERPersonInput
from app.domain.value_objects.common import ERCandidateStatus as Status
from app.domain.value_objects.common import ERDecision, YearRange
from app.infrastructure.db.models import AffiliationModel, AuditLogModel
from app.infrastructure.db.repositories.er import SqlAlchemyEntityResolutionRepository
from app.infrastructure.db.repositories.identity import SqlAlchemyAuditLogRepository
from tests.integration.helpers import cleanup_users_and_workspaces


@dataclass(frozen=True, slots=True)
class WorkspaceER:
    container: AppContainer
    user: UUID
    ws: UUID
    other: UUID
    outsider: UUID

    async def run(self, *, auto: bool = True) -> ERRunSummaryDTO:
        return await self.container.build_run_entity_resolution_use_case().execute(
            RunEntityResolutionInput(self.ws, self.user, apply_auto_merges=auto)
        )

    async def audits(self) -> Sequence[AuditLogModel]:
        async with self.container.db_manager.sessionmaker() as session:
            return (
                await session.scalars(
                    select(AuditLogModel)
                    .where(AuditLogModel.workspace_id.in_([self.ws, self.other]))
                    .order_by(AuditLogModel.created_at, AuditLogModel.id)
                )
            ).all()


def _person(workspace_id: UUID, *, initial: bool = False) -> Person:
    surname = "Петров" if initial else "Иванов"
    given = "П." if initial else "Иван"
    return Person(
        id=uuid4(),
        workspace_id=workspace_id,
        surname=surname,
        surname_normalized=surname.lower(),
        surname_phonetic="PTR" if initial else "IVN",
        given_name=given,
        given_name_normalized=given.lower(),
        patronymic="Петрович" if initial else "Иванович",
        birth=YearRange() if initial else YearRange(1800, 1800),
        death=YearRange() if initial else YearRange(1860, 1861),
    )


@pytest_asyncio.fixture
async def db() -> AsyncIterator[WorkspaceER]:
    settings = get_settings()
    container = AppContainer(
        settings.model_copy(
            update={
                "er": EntityResolutionSettings(),
                "cpp": settings.cpp.model_copy(update={"max_er_batch_size": 100}),
            }
        )
    )
    await container.startup()
    ws, other, user = uuid4(), uuid4(), uuid4()
    try:
        async with container.create_uow() as uow:
            await uow.users.add(User(user, f"{user}@example.com", "unused", "ER reviewer"))
            for workspace_id in (ws, other):
                await uow.workspaces.add(Workspace(workspace_id, user, f"er-{workspace_id}", "ER"))
            outsider = await uow.prosopography.add_person(_person(other))
            await uow.commit()
        yield WorkspaceER(container, user, ws, other, outsider.id)
    finally:
        try:
            # Workspace/user deletion sets the audit foreign keys to NULL.
            async with container.db_manager.sessionmaker() as session:
                await session.execute(
                    delete(AuditLogModel).where(AuditLogModel.workspace_id.in_([ws, other]))
                )
                await session.commit()
            await cleanup_users_and_workspaces(container.db_manager.sessionmaker, user_ids=[user])
        finally:
            await container.shutdown()


async def _seed(db: WorkspaceER) -> list[Person]:
    async with db.container.create_uow() as uow:
        repo = uow.prosopography
        people = [await repo.add_person(_person(db.ws, initial=i >= 2)) for i in range(4)]
        inst = await repo.add_institution(Institution(uuid4(), db.ws, "School", "school"))
        doc = await uow.documents.add(
            Document(uuid4(), db.ws, "doc", "text/plain", "a" * 64, "a", 1)
        )
        for p in people[:2]:
            for role in ("student", "teacher"):
                await repo.add_affiliation(Affiliation(uuid4(), db.ws, p.id, inst.id, doc.id, role))
        await repo.link_document_persons(db.ws, doc.id, [p.id for p in people[:2]])
        await uow.commit()
        return people


async def _add_job_factoid(db: WorkspaceER, person_id: UUID) -> tuple[UUID, Factoid]:
    async with db.container.create_uow() as uow:
        doc_id = (await uow.er.load_er_inputs(db.ws, max_persons=4))[0].document_ids[0]
        fact = await uow.prosopography.add_factoid(
            Factoid(uuid4(), db.ws, doc_id, "job", "teacher", person_id, person_id)
        )
        await uow.commit()
        return doc_id, fact


@contextmanager
def _queries(container: AppContainer) -> Iterator[list[str]]:
    statements: list[str] = []

    def collect(_connection: object, _cursor: object, statement: str, *_args: object) -> None:
        if statement.lstrip().startswith("SELECT"):
            statements.append(statement)

    engine = container.db_manager.engine.sync_engine
    event.listen(engine, "before_cursor_execute", collect)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", collect)


async def test_bulk_inputs_and_pair_lookup(db: WorkspaceER) -> None:
    people = await _seed(db)
    a, b, c, d = [p.id for p in people]
    async with db.container.create_uow() as uow:
        with _queries(db.container) as statements:
            inputs = await uow.er.load_er_inputs(db.ws, max_persons=4)
        assert len(statements) == 3
        assert await uow.er.load_er_inputs(db.ws, max_persons=4, for_update=True) == inputs
        assert [p.person_id for p in inputs] == [a, b, c, d]
        assert [p.core_id for p in inputs] == [p.core_id for p in people]
        assert len(inputs[0].institution_ids) == len(inputs[0].document_ids) == 1
        assert inputs[0].institution_ids == inputs[1].institution_ids
        assert inputs[2].institution_ids == inputs[2].document_ids == ()
        assert (
            inputs[0].birth_min,
            inputs[0].birth_max,
            inputs[0].death_min,
            inputs[0].death_max,
        ) == (1800, 1800, 1860, 1861)
        with _queries(db.container) as statements:
            assert (
                await uow.er.load_er_inputs(db.ws, max_persons=4, person_ids=[a, db.outsider])
                == inputs[:1]
            )
        assert len(statements) == 3
        with _queries(db.container) as statements:
            assert len(await uow.er.load_er_inputs(db.ws, max_persons=2)) == 3
        assert len(statements) == 1
        assert await uow.er.list_persons_by_ids(db.other, [a, b]) == []
    await db.run(auto=False)
    async with db.container.create_uow() as uow:
        assert await uow.er.list_candidates_by_pairs(db.other, [(a, b)]) == []
        assert await uow.er.list_candidates_by_pairs(db.ws, [(a, d), (c, b)]) == []
        pairs = [(a, b), (b, a), *((UUID(int=i), UUID(int=i + 1)) for i in range(3000))]
        with _queries(db.container) as statements:
            result = await uow.er.list_candidates_by_pairs(db.ws, pairs)
        assert len(statements) == 2 and len(result) == 1
        assert {result[0].left_person_id, result[0].right_person_id} == {a, b}


async def test_run_native_er_and_review_history(db: WorkspaceER) -> None:
    a, b, c, d = await _seed(db)
    app = db.container
    summary = await db.run()
    assert len(summary.merge_event_ids) == 1
    assert summary == ERRunSummaryDTO(4, 2, 1, 1, 0, summary.merge_event_ids)
    with _queries(app) as statements:
        page = await app.build_list_er_candidates_use_case().execute(ListERCandidatesQuery(db.ws))
    assert len(statements) == 3
    assert page.total == len(page.items) == 2
    merged = next(item for item in page.items if item.candidate.status == Status.AUTO_MERGED)
    assert merged.candidate.decision == ERDecision.AUTO_MERGE
    assert merged.candidate.context_score == 1
    assert {p.id for p in (merged.left_person, merged.right_person) if p.is_merged} == {b.id}
    details = await app.build_get_er_candidate_detail_use_case().execute(
        workspace_id=db.ws, candidate_id=merged.candidate.id
    )
    assert details == merged
    async with app.create_uow() as uow:
        inputs = await uow.er.load_er_inputs(db.ws, max_persons=4)
        assert [p.person_id for p in inputs] == [a.id, c.id, d.id]
    events = await app.build_list_merge_events_use_case().execute(
        ListMergeEventsQuery(db.ws, is_reverted=False)
    )
    assert events.total == 1 and events.items[0].id == summary.merge_event_ids[0]
    assert events.items[0].target_person_id == a.id and events.items[0].performed_by == db.user
    pending = await app.build_list_er_candidates_use_case().execute(
        ListERCandidatesQuery(
            db.ws, status=Status.PENDING, decision=ERDecision.HITL_REVIEW, limit=1
        )
    )
    assert pending.total == 1 and pending.limit == 1
    candidate = pending.items[0].candidate
    assert {candidate.left_person_id, candidate.right_person_id} == {c.id, d.id}
    assert candidate.context_score is None
    approve = app.build_approve_er_candidate_use_case()
    data = ApproveERCandidateInput(db.ws, db.user, candidate.id)
    with pytest.raises(ValidationError):
        await approve.execute(replace(data, target_person_id=a.id))
    approved = await approve.execute(data)
    assert approved.target_person_id == candidate.left_person_id
    assert approved.source_person_id == candidate.right_person_id
    with pytest.raises(ConflictError):
        await approve.execute(data)
    audits = await db.audits()
    assert [entry.action for entry in audits] == ["er.run", "er.candidate_approved"]
    assert all(entry.actor_user_id == db.user and entry.workspace_id == db.ws for entry in audits)
    assert audits[0].target_id == db.ws and audits[0].target_type == "workspace"
    assert audits[0].details_json["merge_event_ids"] == [str(events.items[0].id)]
    assert audits[0].details_json["config"]["auto_merge_threshold"] == 0.9
    assert audits[1].target_id == candidate.id
    assert audits[1].details_json["merge_event_id"] == str(approved.id)


async def test_rerun_uses_existing_id_and_preserves_rejection(db: WorkspaceER) -> None:
    await _seed(db)
    app = db.container
    assert await db.run(auto=False) == ERRunSummaryDTO(4, 2, 0, 1, 0, ())
    page = await app.build_list_er_candidates_use_case().execute(ListERCandidatesQuery(db.ws))
    auto = next(i.candidate for i in page.items if i.candidate.decision == ERDecision.AUTO_MERGE)
    hitl = next(i.candidate for i in page.items if i.candidate.decision == ERDecision.HITL_REVIEW)
    reject = app.build_reject_er_candidate_use_case()
    data = RejectERCandidateInput(db.ws, db.user, hitl.id)
    rejected = await reject.execute(data)
    assert rejected.reviewed_by == db.user and rejected.reviewed_at is not None
    with pytest.raises(ConflictError):
        await reject.execute(data)
    summary = await db.run()
    assert summary.candidates_upserted == summary.auto_merged_count == 1
    assert summary.hitl_pending_count == 0
    async with app.create_uow() as uow:
        assert await uow.er.get_candidate_by_id(db.ws, hitl.id) == rejected
        merged = await uow.er.get_merge_event_by_id(db.ws, summary.merge_event_ids[0])
        assert merged and merged.candidate_id == auto.id
    audits = await db.audits()
    assert [a.action for a in audits] == ["er.run", "er.candidate_rejected", "er.run"]
    assert audits[1].target_id == hitl.id


async def test_explicit_target_and_cross_workspace_guards(db: WorkspaceER) -> None:
    a, b, *_ = await _seed(db)
    await db.run(auto=False)
    app = db.container
    listing = app.build_list_er_candidates_use_case()
    assert (await listing.execute(ListERCandidatesQuery(db.other))).total == 0
    page = await listing.execute(ListERCandidatesQuery(db.ws, decision=ERDecision.AUTO_MERGE))
    pair = page.items[0].candidate
    with pytest.raises(NotFoundError):
        await app.build_get_er_candidate_detail_use_case().execute(
            workspace_id=db.other, candidate_id=pair.id
        )
    with pytest.raises(NotFoundError):
        await app.build_reject_er_candidate_use_case().execute(
            RejectERCandidateInput(db.other, db.user, pair.id)
        )
    with pytest.raises(NotFoundError):
        await app.build_merge_persons_use_case().execute(
            MergePersonsInput(db.ws, db.user, a.id, db.outsider)
        )
    approve = app.build_approve_er_candidate_use_case()
    data = ApproveERCandidateInput(db.ws, db.user, pair.id, pair.right_person_id)
    with pytest.raises(NotFoundError):
        await approve.execute(replace(data, workspace_id=db.other))
    merged = await approve.execute(data)
    assert merged.target_person_id == max(a.id, b.id)
    assert (
        await app.build_list_merge_events_use_case().execute(ListMergeEventsQuery(db.other))
    ).total == 0
    with pytest.raises(NotFoundError):
        await app.build_revert_person_merge_use_case().execute(
            RevertPersonMergeInput(db.other, db.user, merged.id)
        )
    assert [a.action for a in await db.audits()] == ["er.run", "er.candidate_approved"]


@pytest.mark.parametrize("reject_first", [True, False])
async def test_manual_merge_and_reversal(db: WorkspaceER, reject_first: bool) -> None:
    a, b, *_ = await _seed(db)
    app = db.container
    await db.run(auto=False)
    page = await app.build_list_er_candidates_use_case().execute(
        ListERCandidatesQuery(db.ws, decision=ERDecision.AUTO_MERGE)
    )
    pair = page.items[0].candidate
    if reject_first:
        pair = await app.build_reject_er_candidate_use_case().execute(
            RejectERCandidateInput(db.ws, db.user, pair.id)
        )
        summary = await db.run()
        assert summary.skipped_auto_merges == 1 and summary.auto_merged_count == 0
    doc_id, fact = await _add_job_factoid(db, a.id)
    merged = await app.build_merge_persons_use_case().execute(
        MergePersonsInput(db.ws, db.user, a.id, b.id)
    )
    assert merged.candidate_id == (None if reject_first else pair.id)
    async with app.create_uow() as uow:
        moved = await uow.prosopography.get_factoid_by_id(db.ws, fact.id)
        assert moved and moved.person_id == b.id and moved.original_person_id == a.id
    revert = app.build_revert_person_merge_use_case()
    data = RevertPersonMergeInput(db.ws, db.user, merged.id)
    reverted = await revert.execute(data)
    assert reverted.is_reverted and reverted.performed_by == db.user
    with pytest.raises(ConflictError):
        await revert.execute(data)
    async with app.create_uow() as uow:
        assert await uow.er.get_candidate_by_id(db.ws, pair.id) == pair
        assert await uow.prosopography.get_factoid_by_id(db.ws, fact.id) == fact
        assert (await uow.er.load_er_inputs(db.ws, max_persons=4))[0].document_ids == (doc_id,)
    events = app.build_list_merge_events_use_case()
    page_events = await events.execute(ListMergeEventsQuery(db.ws, is_reverted=True))
    assert page_events.items == (reverted,)
    assert not (await events.execute(ListMergeEventsQuery(db.ws, offset=1))).items
    audits = await db.audits()
    assert [a.action for a in audits[-2:]] == ["er.persons_merged", "er.merge_reverted"]
    assert all(a.target_id == merged.id and a.actor_user_id == db.user for a in audits[-2:])


async def test_native_transitive_auto_merge_with_context_change(db: WorkspaceER) -> None:
    async with db.container.create_uow() as uow:
        a, b, c = [await uow.prosopography.add_person(_person(db.ws)) for _ in range(3)]
        doc = await uow.documents.add(
            Document(uuid4(), db.ws, "doc", "text/plain", "b" * 64, "b", 1)
        )
        await uow.prosopography.link_document_persons(db.ws, doc.id, [b.id])
        await uow.commit()
    result = await db.run()
    assert result == ERRunSummaryDTO(3, 3, 2, 0, 1, result.merge_event_ids)
    async with db.container.create_uow() as uow:
        inputs = await uow.er.load_er_inputs(db.ws, max_persons=3)
        assert (
            len(inputs) == 1 and inputs[0].person_id == a.id and inputs[0].document_ids == (doc.id,)
        )
        events = [await uow.er.get_merge_event_by_id(db.ws, eid) for eid in result.merge_event_ids]
        assert [e.source_person_id for e in events if isinstance(e, PersonMergeEvent)] == [
            b.id,
            c.id,
        ]


async def test_changed_input_during_native_run(
    db: WorkspaceER, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, *_ = await _seed(db)
    native = db.container.cpp_entity_resolution.run_entity_resolution

    async def change(
        records: Sequence[ERInputRecord], *, config: ERRunConfig
    ) -> list[ERMatchResult]:
        results = await native(records, config=config)
        async with db.container.create_uow() as uow:
            await uow.prosopography.update_person(replace(a, birth=YearRange(1700, 1700)))
            await uow.commit()
        return results

    monkeypatch.setattr(db.container.cpp_entity_resolution, "run_entity_resolution", change)
    assert await db.run() == ERRunSummaryDTO(4, 2, 0, 1, 1, ())


async def test_empty_singleton_and_oversize(db: WorkspaceER) -> None:
    assert await db.run() == ERRunSummaryDTO(0, 0, 0, 0, 0, ())
    async with db.container.create_uow() as uow:
        await uow.prosopography.add_person(_person(db.ws))
        await uow.commit()
    assert await db.run() == ERRunSummaryDTO(1, 0, 0, 0, 0, ())
    await _seed(db)
    db.container.settings.cpp.max_er_batch_size = 2
    with pytest.raises(ValidationError) as err:
        await db.run()
    assert err.value.code == "cpp_er_batch_budget_exceeded"
    assert len(await db.audits()) == 2


async def test_audit_failure_rolls_back_run(
    db: WorkspaceER, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(db)
    original_add = SqlAlchemyAuditLogRepository.__dict__["add"]

    async def fail_after_flush(repo: SqlAlchemyAuditLogRepository, entry: AuditLog) -> AuditLog:
        assert entry.details["auto_merged_count"] == 1
        await original_add(repo, entry)
        raise RuntimeError("audit failure")

    monkeypatch.setattr(SqlAlchemyAuditLogRepository, "add", fail_after_flush)
    with pytest.raises(RuntimeError, match="audit failure"):
        await db.run()
    async with db.container.create_uow() as uow:
        assert await uow.prosopography.count_active_persons(db.ws) == 4
        assert await uow.er.list_candidates(db.ws) == ([], 0)
        assert await uow.er.list_merge_events(db.ws) == ([], 0)
    assert not await db.audits()


@pytest.mark.parametrize("delete_first", [True, False])
async def test_auto_merge_serializes_affiliation_delete(
    db: WorkspaceER, monkeypatch: pytest.MonkeyPatch, delete_first: bool
) -> None:
    survivor, *_ = await _seed(db)
    sessions = db.container.db_manager.sessionmaker
    load = SqlAlchemyEntityResolutionRepository.__dict__["load_er_inputs"]
    start_delete = asyncio.Event()
    committed = asyncio.Event()

    async with sessions() as writer:
        pid = await writer.scalar(select(func.pg_backend_pid()))

        async def delete_context() -> None:
            await start_delete.wait()
            # Both roles refer to the same institution. Remove the entire context token.
            await writer.execute(
                delete(AffiliationModel).where(
                    AffiliationModel.workspace_id == db.ws,
                    AffiliationModel.person_id == survivor.id,
                )
            )
            if not delete_first:
                # The audit becomes visible only after the Phase 3 transaction commits.
                assert await writer.scalar(
                    select(AuditLogModel.id).where(
                        AuditLogModel.workspace_id == db.ws,
                        AuditLogModel.action == "er.run",
                    )
                )
            await writer.commit()
            committed.set()

        async def recheck(
            repo: SqlAlchemyEntityResolutionRepository,
            workspace_id: UUID,
            *,
            max_persons: int,
            person_ids: Sequence[UUID] | None = None,
            for_update: bool = False,
        ) -> list[ERPersonInput]:
            if for_update and delete_first:
                start_delete.set()
                await committed.wait()
            inputs: list[ERPersonInput] = await load(
                repo,
                workspace_id,
                max_persons=max_persons,
                person_ids=person_ids,
                for_update=for_update,
            )
            if for_update and not delete_first:
                start_delete.set()
                # Observe a real PostgreSQL wait before allowing the merge to proceed.
                async with sessions() as observer:
                    while True:
                        if await observer.scalar(select(func.pg_blocking_pids(pid))):
                            break
                        await asyncio.sleep(0.01)
            return inputs

        monkeypatch.setattr(SqlAlchemyEntityResolutionRepository, "load_er_inputs", recheck)
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            group.create_task(delete_context())
            result = await db.run()
    assert committed.is_set()
    assert result.auto_merged_count == int(not delete_first)
    assert result.skipped_auto_merges == int(delete_first)


async def test_document_links_reject_merged_persons(db: WorkspaceER) -> None:
    source, target, other, _ = await _seed(db)
    async with db.container.create_uow() as uow:
        document_id = (await uow.er.load_er_inputs(db.ws, max_persons=4))[0].document_ids[0]
        await uow.er.merge_persons(db.ws, source_person_id=source.id, target_person_id=target.id)
        with pytest.raises(ConflictError) as err:
            await uow.prosopography.link_document_persons(db.ws, document_id, [other.id, source.id])
        assert err.value.code == "person_is_merged"
        inputs = await uow.er.load_er_inputs(db.ws, max_persons=4, person_ids=[other.id])
        assert inputs[0].document_ids == ()


async def test_summary_edit_preserves_concurrent_merge(db: WorkspaceER) -> None:
    source, target, *_ = await _seed(db)
    _, fact = await _add_job_factoid(db, source.id)

    async with db.container.create_uow() as editor:
        stale = await editor.prosopography.get_factoid_by_id(db.ws, fact.id)
        assert stale is not None
        await db.container.build_merge_persons_use_case().execute(
            MergePersonsInput(db.ws, db.user, source.id, target.id)
        )
        edited = await editor.prosopography.update_factoid(
            replace(stale, summary="head teacher"), update_person_id=False
        )
        assert edited.summary == "head teacher"
        assert edited.person_id == target.id and edited.original_person_id == source.id
