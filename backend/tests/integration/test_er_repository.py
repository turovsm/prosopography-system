import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from itertools import combinations
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.domain.entities.corpus import Document
from app.domain.entities.identity import User, Workspace
from app.domain.entities.prosopography import (
    Affiliation,
    ERCandidate,
    Factoid,
    Institution,
    Person,
    PersonRelation,
    ProvenanceSpan,
)
from app.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.domain.value_objects.common import ERCandidateStatus as Status
from app.domain.value_objects.common import ERDecision, TextSpan
from app.infrastructure.db.models import (
    AffiliationModel,
    DocumentPersonModel,
    ERCandidateModel,
    FactoidModel,
    PersonMergeEventModel,
    PersonModel,
    PersonRelationModel,
    ProvenanceSpanModel,
)
from app.infrastructure.db.session import DatabaseSessionManager
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from tests.integration.helpers import cleanup_users_and_workspaces


@dataclass
class Fixture:
    factory: async_sessionmaker[AsyncSession]
    user: UUID
    ws: UUID
    other: UUID
    persons: list[UUID]
    outsider: UUID

    def uow(self) -> SqlAlchemyUnitOfWork:
        return SqlAlchemyUnitOfWork(self.factory)

    def candidate(self, left: int = 0, right: int = 1) -> ERCandidate:
        return ERCandidate(
            uuid4(),
            self.ws,
            self.persons[left],
            self.persons[right],
            0.95,
            0.9,
            ERDecision.AUTO_MERGE,
            0.8,
            0.7,
        )


@pytest_asyncio.fixture
async def db() -> AsyncIterator[Fixture]:
    manager = DatabaseSessionManager(get_settings().db)
    manager.init()
    user, ws, other = uuid4(), uuid4(), uuid4()
    ids = sorted(uuid4() for _ in range(4))
    fixture = Fixture(manager.sessionmaker, user, ws, other, ids, uuid4())
    try:
        async with fixture.uow() as u:
            await u.users.add(User(user, f"{user}@example.com", "unused", "ER"))
            for workspace, persons in ((ws, ids), (other, [fixture.outsider])):
                await u.workspaces.add(Workspace(workspace, user, f"er-{workspace}", "ER"))
                for pid in persons:
                    await u.prosopography.add_person(
                        Person(pid, workspace, "Иванов", "иванов", "IV")
                    )
            await u.commit()
        yield fixture
    finally:
        try:
            await cleanup_users_and_workspaces(manager.sessionmaker, user_ids=[user])
        finally:
            await manager.close()


async def test_upsert_and_review(db: Fixture) -> None:
    ws = db.ws
    first, second, third = db.candidate(1, 0), db.candidate(1, 2), db.candidate(2, 3)
    with pytest.raises(RuntimeError):
        _ = db.uow().er
    async with db.uow() as u:
        repo = u.er
        assert await repo.upsert_candidates(ws, []) == 0
        for invalid in (
            [db.candidate(0, 0)],
            [first, db.candidate()],
            [replace(first, workspace_id=db.other)],
        ):
            with pytest.raises(ValidationError):
                await repo.upsert_candidates(ws, invalid)
        for invalid_score in (
            replace(first, total_score=True),
            replace(first, name_score=-0.01),
            replace(first, date_score=1.01),
            replace(first, context_score=float("nan")),
            replace(first, total_score=float("inf")),
        ):
            with pytest.raises(ValidationError) as invalid_error:
                await repo.upsert_candidates(ws, [second, invalid_score])
            assert invalid_error.value.code == "invalid_er_score"
        for missing in (uuid4(), db.outsider):
            with pytest.raises(NotFoundError):
                await repo.upsert_candidates(ws, [second, replace(first, left_person_id=missing)])
        assert await repo.list_candidates(ws) == ([], 0)
        assert await repo.upsert_candidates(ws, [first, second, third]) == 3
        original = await repo.get_candidate_by_id(ws, first.id)
        assert original and original.left_person_id == db.persons[0]
        fresh = replace(
            db.candidate(),
            total_score=0.8,
            name_score=0.75,
            decision=ERDecision.HITL_REVIEW,
            date_score=None,
            context_score=None,
        )
        assert await repo.upsert_candidates(ws, [fresh]) == 1
        assert await repo.get_candidate_by_id(ws, first.id) == replace(
            fresh, id=first.id, created_at=original.created_at
        )
        assert await repo.get_candidate_by_id(db.other, first.id) is None
        with pytest.raises(NotFoundError):
            await repo.update_candidate_status(
                db.other, first.id, status=Status.REJECTED, reviewed_by=db.user
            )
        for status in (Status.PENDING, Status.APPROVED, Status.AUTO_MERGED):
            with pytest.raises(ValidationError):
                await repo.update_candidate_status(ws, first.id, status=status, reviewed_by=db.user)
        reviewed = await repo.update_candidate_status(
            ws, first.id, status=Status.REJECTED, reviewed_by=db.user
        )
        assert reviewed.reviewed_at and reviewed.reviewed_by == db.user
        with pytest.raises(ConflictError):
            await repo.update_candidate_status(
                ws, first.id, status=Status.REJECTED, reviewed_by=db.user
            )
        assert await repo.upsert_candidates(ws, [first]) == 0
        assert await repo.list_candidates(
            ws, status=Status.REJECTED, decision=ERDecision.HITL_REVIEW
        ) == ([reviewed], 1)
        items, total = await repo.list_candidates(ws, status=Status.PENDING, limit=1, offset=1)
        assert total == 2 and [c.id for c in items] == [third.id]
        assert await repo.list_candidates(db.other) == ([], 0)


async def test_asyncpg_budget(db: Fixture) -> None:
    async with db.uow() as u:
        ids = [uuid4() for _ in range(84)]
        u.session.add_all(
            [
                PersonModel(
                    id=i,
                    workspace_id=db.ws,
                    surname="A",
                    surname_normalized="a",
                    surname_phonetic="A",
                )
                for i in ids
            ]
        )
        await u.session.flush()
        candidates = [
            replace(db.candidate(), left_person_id=a, right_person_id=b)
            for a, b in combinations(ids, 2)
        ]
        assert await u.er.upsert_candidates(db.ws, candidates) == 3486
        assert (await u.er.list_candidates(db.ws))[1] == 3486


@pytest.mark.parametrize("auto", [False, True])
async def test_merge_and_stale_results(db: Fixture, auto: bool) -> None:
    ws = db.ws
    a, b, c, d = db.persons
    pair = db.candidate()
    async with db.uow() as u:
        await u.er.upsert_candidates(ws, [pair])
        event = await u.er.merge_persons(
            ws,
            source_person_id=a,
            target_person_id=b,
            candidate_id=pair.id if auto else None,
            auto_merge=auto,
            performed_by=db.user,
        )
        assert event.created_at is not None
        assert event.candidate_id == pair.id
        merged = await u.er.get_candidate_by_id(ws, pair.id)
        assert merged and merged.status == (Status.AUTO_MERGED if auto else Status.APPROVED)
        assert (
            await u.er.upsert_candidates(
                ws, [db.candidate(), db.candidate(2, 0), db.candidate(2, 3)]
            )
            == 1
        )
        assert await u.er.get_candidate_by_id(ws, pair.id) == merged
        assert (await u.er.list_candidates(ws))[1] == 2
        with pytest.raises(NotFoundError):
            await u.er.upsert_candidates(ws, [replace(pair, right_person_id=db.outsider)])
        for src, dst in [(a, c), (d, a)]:
            with pytest.raises(ConflictError):
                await u.er.merge_persons(ws, source_person_id=src, target_person_id=dst)
        await u.commit()
    async with db.uow() as u:
        assert await u.er.get_merge_event_by_id(db.other, event.id) is None
        with pytest.raises(NotFoundError):
            await u.er.revert_merge_event(db.other, event.id)
        assert await u.er.list_merge_events(ws, is_reverted=False) == ([event], 1)
        reverted = await u.er.revert_merge_event(ws, event.id)
        assert reverted.is_reverted and reverted.reverted_at
        assert await u.er.list_merge_events(ws, is_reverted=True) == ([reverted], 1)
        assert await u.er.list_merge_events(ws, offset=1) == ([], 1)
        with pytest.raises(ConflictError) as exc:
            await u.er.revert_merge_event(ws, event.id)
        assert exc.value.code == "er_merge_already_reverted"
        await u.commit()


async def test_rejected_pair_and_guards(db: Fixture) -> None:
    a, b, c, _ = db.persons
    ws = db.ws
    pair = replace(db.candidate(), decision=ERDecision.HITL_REVIEW)
    async with db.uow() as u:
        await u.er.upsert_candidates(ws, [pair])
        with pytest.raises(ValidationError):
            await u.er.merge_persons(ws, source_person_id=a, target_person_id=a)
        with pytest.raises(NotFoundError):
            await u.er.merge_persons(ws, source_person_id=a, target_person_id=db.outsider)
        with pytest.raises(ConflictError):
            await u.er.merge_persons(
                ws, source_person_id=a, target_person_id=c, candidate_id=pair.id
            )
        with pytest.raises(ConflictError):
            await u.er.merge_persons(
                ws, source_person_id=a, target_person_id=b, candidate_id=pair.id, auto_merge=True
            )
        rejected = await u.er.update_candidate_status(
            ws, pair.id, status=Status.REJECTED, reviewed_by=db.user
        )
        with pytest.raises(ConflictError):
            await u.er.merge_persons(
                ws, source_person_id=a, target_person_id=b, candidate_id=pair.id
            )
        event = await u.er.merge_persons(ws, source_person_id=a, target_person_id=b)
        assert event.candidate_id is None and not event.reassigned_refs["candidates"]
        assert await u.er.get_candidate_by_id(ws, pair.id) == rejected
        await u.er.revert_merge_event(ws, event.id)
        assert await u.er.get_candidate_by_id(ws, pair.id) == rejected


async def _seed(db: Fixture, u: SqlAlchemyUnitOfWork) -> None:
    ws = db.ws
    a, b, c, d = db.persons
    repo = u.prosopography
    docs = [uuid4() for _ in range(3)]
    for doc, people in zip(docs, ([a], [a, b], [b]), strict=True):
        await u.documents.add(Document(doc, ws, "source", "text/plain", doc.hex * 2, "text", 4))
        await repo.link_document_persons(ws, doc, people)
    for person, original in ((a, a), (a, d), (a, None), (b, b)):
        fact = await repo.add_factoid(
            Factoid(uuid4(), ws, docs[0], "job", "work", person, original)
        )
        await repo.add_provenance_spans(
            [ProvenanceSpan(uuid4(), ws, fact.id, docs[0], "text", TextSpan(0, 4), 0, 1.0)]
        )
    inst = await repo.add_institution(Institution(uuid4(), ws, "School", "school"))
    for person in (a, b):
        await repo.add_affiliation(Affiliation(uuid4(), ws, person, inst.id, docs[0], "teacher"))
    for src, dst in ((a, c), (c, a), (a, b), (b, a), (b, c)):
        await repo.add_relation(PersonRelation(uuid4(), ws, src, dst, "colleague", 1.25, fact.id))
    rejected = db.candidate(0, 3)
    await u.er.upsert_candidates(
        ws, [db.candidate(), db.candidate(2, 0), db.candidate(1, 2), rejected]
    )
    await u.er.update_candidate_status(ws, rejected.id, status=Status.REJECTED, reviewed_by=db.user)


async def _state(db: Fixture, u: SqlAlchemyUnitOfWork) -> dict[str, list[str]]:
    result = {}
    for model in (
        FactoidModel,
        AffiliationModel,
        DocumentPersonModel,
        PersonRelationModel,
        ERCandidateModel,
        ProvenanceSpanModel,
        PersonModel,
    ):
        table = model.__table__
        rows = await u.session.execute(select(table).where(table.c.workspace_id == db.ws))
        result[model.__tablename__] = sorted(
            repr({k: v for k, v in row.items() if k != "updated_at"}) for row in rows.mappings()
        )
    return result


async def test_lossless_round_trip(db: Fixture) -> None:
    a, b, c, _ = db.persons
    ws = db.ws
    async with db.uow() as u:
        await _seed(db, u)
        before = await _state(db, u)
        await u.commit()
    async with db.uow() as u:
        event = await u.er.merge_persons(
            ws, source_person_id=a, target_person_id=b, performed_by=db.user
        )
        snapshot = event.reassigned_refs
        assert snapshot["version"] == 1
        assert len(snapshot["relations_removed"]) == len(snapshot["relations_repointed"]) == 2
        assert sorted(d["target_preexisting"] for d in snapshot["document_persons"]) == [
            False,
            True,
        ]
        await u.commit()
    async with db.uow() as u:
        source = await u.prosopography.get_person_by_id(ws, a)
        assert source and source.is_merged and source.merged_into_id == b
        facts, n = await u.prosopography.list_factoids(ws, person_id=b)
        assert n == 4 and {f.original_person_id for f in facts} == {a, b, db.persons[3], None}
        assert (await u.prosopography.list_affiliations(ws, person_id=b))[1] == 2
        relations, n = await u.prosopography.list_relations(ws)
        assert n == 3 and sorted((r.source_person_id, r.target_person_id) for r in relations) == [
            (b, c),
            (b, c),
            (c, b),
        ]
        links = (
            await u.session.scalars(
                select(DocumentPersonModel).where(DocumentPersonModel.workspace_id == ws)
            )
        ).all()
        assert len(links) == 3 and all(link.person_id == b for link in links)
        assert (await u.er.list_candidates(ws, status=Status.REJECTED))[1] == 2
        assert (await u.er.list_candidates(ws, status=Status.PENDING))[1] == 1
        assert (await u.er.list_candidates(ws, status=Status.APPROVED))[1] == 1
        extra = await u.prosopography.add_factoid(
            Factoid(uuid4(), ws, facts[0].document_id, "later", "later", b, b)
        )
        await u.er.revert_merge_event(ws, event.id)
        assert await u.prosopography.get_factoid_by_id(ws, extra.id) == extra
        await u.prosopography.delete_factoid(ws, extra.id)
        await u.commit()
    async with db.uow() as u:
        assert await _state(db, u) == before


@pytest.mark.parametrize("chain", [True, False])
async def test_dependencies(db: Fixture, chain: bool) -> None:
    a, b, c, _ = db.persons
    ws = db.ws
    async with db.uow() as u:
        doc = await u.documents.add(Document(uuid4(), ws, "d", "text/plain", "a" * 64, "a", 1))
        await u.prosopography.link_document_persons(ws, doc.id, [a, c])
        first = await u.er.merge_persons(ws, source_person_id=a, target_person_id=b)
        second = await u.er.merge_persons(
            ws, source_person_id=b if chain else c, target_person_id=c if chain else b
        )
        assert second.reassigned_refs["depends_on_event_ids"] == [str(first.id)]
        with pytest.raises(ConflictError) as err:
            await u.er.revert_merge_event(ws, first.id)
        assert err.value.code == (
            "er_merge_target_merged" if chain else "er_merge_has_dependencies"
        )
        await u.er.revert_merge_event(ws, second.id)
        await u.er.revert_merge_event(ws, first.id)
        again = await u.er.merge_persons(ws, source_person_id=c, target_person_id=b)
        assert again.reassigned_refs["depends_on_event_ids"] == []


@pytest.mark.parametrize(
    "corruption",
    [
        "fact",
        "affiliation",
        "relation",
        "candidate",
        "link",
        "version",
        "workspace",
        "fact_dependency",
    ],
)
async def test_revert_preflight_is_atomic(db: Fixture, corruption: str) -> None:
    a, b, c, _ = db.persons
    ws = db.ws
    async with db.uow() as u:
        await _seed(db, u)
        event = await u.er.merge_persons(ws, source_person_id=a, target_person_id=b)
        snap = event.reassigned_refs
        if corruption == "fact":
            await u.prosopography.delete_factoid(ws, UUID(snap["factoids"][0]["id"]))
        elif corruption == "affiliation":
            await u.session.execute(
                update(AffiliationModel)
                .where(AffiliationModel.workspace_id == ws, AffiliationModel.person_id == b)
                .values(person_id=c)
            )
        elif corruption == "relation":
            await u.session.execute(
                update(PersonRelationModel)
                .where(
                    PersonRelationModel.workspace_id == ws,
                    PersonRelationModel.source_person_id == b,
                )
                .values(source_person_id=db.persons[3])
            )
        elif corruption == "candidate":
            await u.session.execute(
                update(ERCandidateModel)
                .where(
                    ERCandidateModel.workspace_id == ws, ERCandidateModel.id == event.candidate_id
                )
                .values(status=Status.REJECTED)
            )
        elif corruption == "link":
            await u.session.execute(
                delete(DocumentPersonModel).where(DocumentPersonModel.workspace_id == ws)
            )
        elif corruption == "fact_dependency":
            await u.session.execute(
                update(PersonRelationModel)
                .where(PersonRelationModel.workspace_id == ws)
                .values(factoid_id=None)
            )
            await u.prosopography.delete_factoid(
                ws, UUID(snap["relations_removed"][0]["factoid_id"])
            )
        else:
            if corruption == "version":
                snap["version"] = 2
            else:
                snap["relations_removed"][0]["workspace_id"] = str(db.other)
            await u.session.execute(
                update(PersonMergeEventModel)
                .where(
                    PersonMergeEventModel.workspace_id == ws, PersonMergeEventModel.id == event.id
                )
                .values(reassigned_refs_json=snap)
            )
        before = await _state(db, u)
        with pytest.raises(ConflictError):
            await u.er.revert_merge_event(ws, event.id)
        assert await _state(db, u) == before
        unchanged = await u.er.get_merge_event_by_id(ws, event.id)
        assert unchanged and not unchanged.is_reverted


async def test_savepoint_and_outer_rollback(db: Fixture) -> None:
    a, b, *_ = db.persons
    async with db.uow() as u:
        await _seed(db, u)
        await u.commit()
    async with db.uow() as u:
        before = await _state(db, u)
        with pytest.raises(ConflictError):
            await u.er.merge_persons(
                db.ws, source_person_id=a, target_person_id=b, performed_by=uuid4()
            )
        assert await _state(db, u) == before
        await u.er.merge_persons(db.ws, source_person_id=a, target_person_id=b)
        await u.rollback()
    async with db.uow() as u:
        assert await _state(db, u) == before
        event = await u.er.merge_persons(db.ws, source_person_id=a, target_person_id=b)
        await u.commit()
    async with db.uow() as u:
        merged = await _state(db, u)
        await u.er.revert_merge_event(db.ws, event.id)
        await u.rollback()
    async with db.uow() as u:
        assert await _state(db, u) == merged


@pytest.mark.parametrize("opposite", [False, True])
async def test_concurrent_merges_and_reverts(db: Fixture, opposite: bool) -> None:
    a, b, c, _ = db.persons

    async def merge(src: UUID, dst: UUID) -> UUID | None:
        async with db.uow() as u:
            try:
                event = await u.er.merge_persons(db.ws, source_person_id=src, target_person_id=dst)
            except ConflictError as exc:
                assert exc.code == "person_is_merged"
                return None
            await u.commit()
            return event.id

    async def revert(eid: UUID) -> bool:
        async with db.uow() as u:
            try:
                await u.er.revert_merge_event(db.ws, eid)
            except ConflictError as exc:
                assert exc.code == "er_merge_already_reverted"
                return False
            await u.commit()
            return True

    async with asyncio.timeout(10):
        events = await asyncio.gather(merge(a, b), merge(b, a) if opposite else merge(a, c))
        (winner,) = [e for e in events if e is not None]
        assert sorted(await asyncio.gather(revert(winner), revert(winner))) == [False, True]


async def test_concurrent_refresh_preserves_review(db: Fixture) -> None:
    pair = db.candidate()
    async with db.uow() as u:
        await u.er.upsert_candidates(db.ws, [pair])
        await u.commit()

    async def refresh() -> int:
        async with db.uow() as refresh_uow:
            count = await refresh_uow.er.upsert_candidates(db.ws, [replace(pair, total_score=0.1)])
            await refresh_uow.commit()
            return count

    async with asyncio.timeout(10), db.uow() as u:
        reviewed = await u.er.update_candidate_status(
            db.ws, pair.id, status=Status.REJECTED, reviewed_by=db.user
        )
        task = asyncio.create_task(refresh())
        await asyncio.sleep(0)
        await u.commit()
        assert await task == 0
        assert await u.er.get_candidate_by_id(db.ws, pair.id) == reviewed


@pytest.mark.parametrize("status", [Status.APPROVED, Status.AUTO_MERGED])
async def test_conflict_predicate_protects_reviews_even_with_active_people(
    db: Fixture, status: Status
) -> None:
    async with db.uow() as u:
        candidate = db.candidate()
        await u.er.upsert_candidates(db.ws, [candidate])
        await u.session.execute(
            update(ERCandidateModel)
            .where(ERCandidateModel.workspace_id == db.ws, ERCandidateModel.id == candidate.id)
            .values(status=status, reviewed_by=db.user)
        )
        before = await u.er.get_candidate_by_id(db.ws, candidate.id)
        assert before and before.status == status
        assert await u.er.upsert_candidates(db.ws, [replace(db.candidate(), total_score=0.5)]) == 0
        assert await u.er.get_candidate_by_id(db.ws, candidate.id) == before


async def test_restore_collision_rolls_back_partial_revert(db: Fixture) -> None:
    a, b, *_ = db.persons
    async with db.uow() as u:
        await _seed(db, u)
        event = await u.er.merge_persons(db.ws, source_person_id=a, target_person_id=b)
        # A foreign row must remain invisible at preflight. Its global PK causes
        # the reinsertion to fail after the person and factoid updates.
        other = await u.prosopography.add_person(Person(uuid4(), db.other, "X", "x", "X"))
        relation_id = UUID(event.reassigned_refs["relations_removed"][0]["id"])
        await u.prosopography.add_relation(
            PersonRelation(relation_id, db.other, db.outsider, other.id, "friend")
        )
        merged = await _state(db, u)
        with pytest.raises(ConflictError) as err:
            await u.er.revert_merge_event(db.ws, event.id)
        assert err.value.code == "er_reference_conflict"
        assert await _state(db, u) == merged
        assert await u.er.get_merge_event_by_id(db.ws, event.id) == event
