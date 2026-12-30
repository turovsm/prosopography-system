import math
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from itertools import batched
from uuid import UUID, uuid4

from sqlalchemy import Select, any_, cast, delete, insert, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from sqlalchemy.sql.elements import CollectionAggregate, ColumnElement

from app.domain.entities.prosopography import ERCandidate, PersonMergeEvent
from app.domain.entities.prosopography import Person as DomainPerson
from app.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.domain.ports.repositories import ERPersonInput
from app.domain.value_objects.common import ERCandidateStatus as Status
from app.domain.value_objects.common import ERDecision
from app.infrastructure.db.mappers.prosopography import (
    er_candidate_to_domain,
    person_merge_event_to_domain,
    person_to_domain,
)
from app.infrastructure.db.models import AffiliationModel as Affiliation
from app.infrastructure.db.models import DocumentPersonModel as Link
from app.infrastructure.db.models import ERCandidateModel as Candidate
from app.infrastructure.db.models import FactoidModel as Factoid
from app.infrastructure.db.models import PersonMergeEventModel as Event
from app.infrastructure.db.models import PersonModel as Person
from app.infrastructure.db.models import PersonRelationModel as Relation
from app.infrastructure.db.models import WorkspaceModel
from app.infrastructure.db.repositories._er_snapshot import (
    Assignment,
    CandidateChange,
    DocumentLink,
    Endpoints,
    FactoidAssignment,
    MergeSnapshot,
    RemovedRelation,
    Review,
    Source,
    parse_snapshot,
    serialize_snapshot,
)
from app.infrastructure.db.repositories._helpers import (
    _PG_FOREIGN_KEY_VIOLATION,
    _PG_UNIQUE_VIOLATION,
    _extract_pg_sqlstate,
    _paginate,
)

# Ten binds per candidate, eight per restored relation. Keep headroom under 32,767.
_BATCH_SIZE = 3000


def _ids(values: Sequence[UUID]) -> CollectionAggregate[bool]:
    """Bind one PostgreSQL array even for large snapshots."""
    return any_(cast(list(values), ARRAY(PG_UUID(as_uuid=True))))


def _valid_score(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0.0 <= value <= 1.0
        and math.isfinite(value)
    )


def _check(condition: bool, code: str = "er_merge_reference_changed") -> None:
    if not condition:
        raise ConflictError("Merge state has changed", code=code)


class SqlAlchemyEntityResolutionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @asynccontextmanager
    async def _mutation(self, workspace_id: UUID) -> AsyncIterator[None]:
        try:
            async with self._session.begin_nested():
                # PostgreSQL FOR NO KEY UPDATE serializes ER writers within this tenant.
                workspace: UUID | None = await self._session.scalar(
                    select(WorkspaceModel.id)
                    .where(WorkspaceModel.id == workspace_id)
                    .with_for_update(key_share=True)
                )
                if workspace is None:
                    raise NotFoundError("Workspace not found", code="workspace_not_found")
                yield
                await self._session.flush()
        except IntegrityError as exc:
            if _extract_pg_sqlstate(exc) in (_PG_FOREIGN_KEY_VIOLATION, _PG_UNIQUE_VIOLATION):
                raise ConflictError(
                    "Conflicting ER references", code="er_reference_conflict"
                ) from exc
            raise

    # noinspection PyTypeHints
    async def _lock[T](self, stmt: Select[T]) -> Sequence[T]:
        return (
            await self._session.scalars(
                stmt.execution_options(populate_existing=True).with_for_update()
            )
        ).all()

    async def _persons(self, workspace_id: UUID, ids: Sequence[UUID]) -> dict[UUID, Person]:
        rows = await self._lock(
            select(Person)
            .options(load_only(Person.id, Person.is_merged, Person.merged_into_id))
            .where(Person.workspace_id == workspace_id, Person.id == _ids(ids))
            .order_by(Person.id)
        )
        if len(rows) != len(ids):
            raise NotFoundError("Person not found", code="person_not_found")
        return {p.id: p for p in rows}

    async def load_er_inputs(
        self,
        workspace_id: UUID,
        *,
        max_persons: int,
        person_ids: Sequence[UUID] | None = None,
        for_update: bool = False,
    ) -> list[ERPersonInput]:
        stmt = select(
            Person.id,
            Person.core_id,
            Person.surname,
            Person.given_name,
            Person.patronymic,
            Person.surname_phonetic,
            Person.birth_year_min,
            Person.birth_year_max,
            Person.death_year_min,
            Person.death_year_max,
        ).where(Person.workspace_id == workspace_id, Person.is_merged.is_(False))
        if person_ids is not None:
            if not person_ids:
                return []
            stmt = stmt.where(Person.id == _ids(person_ids))
        if for_update:
            stmt = stmt.order_by(Person.id).with_for_update()
        else:
            stmt = stmt.order_by(Person.core_id, Person.id)
        rows = (await self._session.execute(stmt.limit(max_persons + 1))).all()
        institutions: dict[UUID, set[UUID]] = {}
        documents: dict[UUID, list[UUID]] = {}
        # A caller detecting overflow needs only the length, never the context joins.
        if 0 < len(rows) <= max_persons:
            ids = _ids([row.id for row in rows])
            affiliations = select(Affiliation.person_id, Affiliation.institution_id).where(
                Affiliation.workspace_id == workspace_id, Affiliation.person_id == ids
            )
            links = select(Link.person_id, Link.document_id).where(
                Link.workspace_id == workspace_id, Link.person_id == ids
            )
            if for_update:
                # PostgreSQL disallows DISTINCT with FOR UPDATE. Lock in merge order.
                affiliations = affiliations.order_by(Affiliation.id).with_for_update()
                links = links.order_by(Link.document_id, Link.person_id).with_for_update()
            else:
                affiliations = affiliations.distinct()
                links = links.order_by(Link.person_id, Link.document_id)
            for person_id, institution_id in await self._session.execute(affiliations):
                institutions.setdefault(person_id, set()).add(institution_id)
            for person_id, document_id in await self._session.execute(links):
                documents.setdefault(person_id, []).append(document_id)
        inputs = [
            ERPersonInput(
                person_id=row.id,
                core_id=row.core_id,
                surname=row.surname,
                given_name=row.given_name,
                patronymic=row.patronymic,
                surname_phonetic=row.surname_phonetic,
                birth_min=row.birth_year_min,
                birth_max=row.birth_year_max,
                death_min=row.death_year_min,
                death_max=row.death_year_max,
                institution_ids=tuple(sorted(institutions.get(row.id, ()))),
                document_ids=tuple(documents.get(row.id, ())),
            )
            for row in rows
        ]

        if for_update:
            inputs.sort(key=lambda item: (item.core_id, item.person_id))
        return inputs

    async def list_persons_by_ids(
        self, workspace_id: UUID, person_ids: Sequence[UUID]
    ) -> list[DomainPerson]:
        if not person_ids:
            return []
        # Historical reviewed candidates can reference merged persons.
        stmt = (
            select(Person)
            .where(Person.workspace_id == workspace_id, Person.id == _ids(sorted(set(person_ids))))
            .order_by(Person.id)
        )
        return [person_to_domain(row) for row in await self._session.scalars(stmt)]

    async def list_candidates_by_pairs(
        self, workspace_id: UUID, pairs: Sequence[tuple[UUID, UUID]]
    ) -> list[ERCandidate]:
        canonical = sorted({(min(a, b), max(a, b)) for a, b in pairs})
        result: list[ERCandidate] = []
        for batch in batched(canonical, _BATCH_SIZE):
            stmt = (
                select(Candidate)
                .where(
                    Candidate.workspace_id == workspace_id,
                    tuple_(Candidate.left_person_id, Candidate.right_person_id).in_(batch),
                )
                .order_by(Candidate.left_person_id, Candidate.right_person_id)
                .execution_options(populate_existing=True)
            )
            result.extend(er_candidate_to_domain(row) for row in await self._session.scalars(stmt))
        return result

    async def upsert_candidates(self, workspace_id: UUID, candidates: Sequence[ERCandidate]) -> int:
        pairs: dict[tuple[UUID, UUID], ERCandidate] = {}
        for c in candidates:
            if (
                c.workspace_id != workspace_id
                or c.status != Status.PENDING
                or (c.reviewed_by is not None or c.reviewed_at is not None)
            ):
                raise ValidationError(
                    "Expected unreviewed workspace candidate", code="invalid_er_candidate"
                )
            if not (
                _valid_score(c.total_score)
                and _valid_score(c.name_score)
                and (c.date_score is None or _valid_score(c.date_score))
                and (c.context_score is None or _valid_score(c.context_score))
            ):
                raise ValidationError(
                    "ER scores must be finite numbers in [0, 1]", code="invalid_er_score"
                )
            left, right = sorted((c.left_person_id, c.right_person_id))
            if left == right:
                raise ValidationError("Identical candidate persons", code="er_self_pair")
            if (left, right) in pairs:
                raise ValidationError("Duplicate candidate pair", code="er_duplicate_pair")
            pairs[left, right] = c
        if not pairs:
            return 0
        count = 0
        async with self._mutation(workspace_id):
            persons = await self._persons(workspace_id, sorted({p for pair in pairs for p in pair}))
            rows = (
                dict(
                    id=c.id,
                    workspace_id=workspace_id,
                    left_person_id=left,
                    right_person_id=right,
                    total_score=c.total_score,
                    name_score=c.name_score,
                    date_score=c.date_score,
                    context_score=c.context_score,
                    decision=c.decision,
                    status=Status.PENDING,
                )
                for (left, right), c in pairs.items()
                if not persons[left].is_merged and not persons[right].is_merged
            )
            for batch in batched(rows, _BATCH_SIZE):
                stmt = pg_insert(Candidate).values(list(batch))
                refresh = stmt.on_conflict_do_update(
                    constraint="uq_er_candidates_workspace_pair",
                    set_={
                        field: stmt.excluded[field]
                        for field in (
                            "total_score",
                            "name_score",
                            "date_score",
                            "context_score",
                            "decision",
                        )
                    },
                    where=(Candidate.workspace_id == workspace_id)
                    & (Candidate.status == Status.PENDING),
                ).returning(Candidate.id)
                count += len((await self._session.scalars(refresh)).all())
        return count

    async def list_candidates(
        self,
        workspace_id: UUID,
        *,
        status: Status | None = None,
        decision: ERDecision | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ERCandidate], int]:
        filters = [Candidate.workspace_id == workspace_id]
        if status is not None:
            filters.append(Candidate.status == status)
        if decision is not None:
            filters.append(Candidate.decision == decision)
        return await _paginate(
            self._session,
            Candidate,
            filters=filters,
            order_by=[
                Candidate.total_score.desc(),
                Candidate.left_person_id,
                Candidate.right_person_id,
            ],
            limit=limit,
            offset=offset,
            mapper=er_candidate_to_domain,
        )

    async def get_candidate_by_id(
        self, workspace_id: UUID, candidate_id: UUID
    ) -> ERCandidate | None:
        row: Candidate | None = await self._session.scalar(
            select(Candidate)
            .where(Candidate.workspace_id == workspace_id, Candidate.id == candidate_id)
            .execution_options(populate_existing=True)
        )
        return er_candidate_to_domain(row) if row else None

    async def update_candidate_status(
        self, workspace_id: UUID, candidate_id: UUID, *, status: Status, reviewed_by: UUID | None
    ) -> ERCandidate:
        if status != Status.REJECTED:
            raise ValidationError(
                "Only rejection is allowed outside merge", code="er_invalid_status"
            )
        async with self._mutation(workspace_id):
            rows = await self._lock(
                select(Candidate).where(
                    Candidate.workspace_id == workspace_id, Candidate.id == candidate_id
                )
            )
            if not rows:
                raise NotFoundError("Candidate not found", code="er_candidate_not_found")
            _check(rows[0].status == Status.PENDING, "er_candidate_reviewed")
            row = (
                await self._session.scalars(
                    update(Candidate)
                    .where(Candidate.workspace_id == workspace_id, Candidate.id == candidate_id)
                    .values(status=status, reviewed_by=reviewed_by, reviewed_at=datetime.now(UTC))
                    .returning(Candidate)
                    .execution_options(populate_existing=True)
                )
            ).one()
            return er_candidate_to_domain(row)

    async def list_merge_events(
        self,
        workspace_id: UUID,
        *,
        is_reverted: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[PersonMergeEvent], int]:
        filters = [Event.workspace_id == workspace_id]
        if is_reverted is not None:
            filters.append(Event.is_reverted.is_(is_reverted))
        return await _paginate(
            self._session,
            Event,
            filters=filters,
            order_by=[Event.created_at.desc(), Event.id.desc()],
            limit=limit,
            offset=offset,
            mapper=person_merge_event_to_domain,
        )

    async def get_merge_event_by_id(
        self, workspace_id: UUID, event_id: UUID
    ) -> PersonMergeEvent | None:
        row: Event | None = await self._session.scalar(
            select(Event)
            .where(Event.workspace_id == workspace_id, Event.id == event_id)
            .execution_options(populate_existing=True)
        )
        return person_merge_event_to_domain(row) if row else None

    async def _links(
        self,
        workspace_id: UUID,
        source: UUID,
        target: UUID,
        documents: Sequence[UUID] | None = None,
    ) -> dict[tuple[UUID, UUID], Link]:
        stmt = select(Link).where(
            Link.workspace_id == workspace_id, Link.person_id.in_([source, target])
        )
        if documents is None:
            stmt = stmt.where(
                Link.document_id.in_(
                    select(Link.document_id).where(
                        Link.workspace_id == workspace_id, Link.person_id == source
                    )
                )
            )
        else:
            stmt = stmt.where(Link.document_id == _ids(documents))
        links = await self._lock(stmt.order_by(Link.document_id, Link.person_id))
        return {(r.document_id, r.person_id): r for r in links}

    async def _capture(
        self,
        workspace_id: UUID,
        source: UUID,
        target: UUID,
        changes: list[CandidateChange],
        history: Sequence[Event],
    ) -> MergeSnapshot:
        relations = await self._lock(
            select(Relation)
            .where(
                Relation.workspace_id == workspace_id,
                or_(Relation.source_person_id == source, Relation.target_person_id == source),
            )
            .order_by(Relation.id)
        )
        removed, moved = [], []
        for row in relations:
            if target in (row.source_person_id, row.target_person_id):
                removed.append(RemovedRelation.model_validate(row))
            else:
                moved.append(Endpoints.model_validate(row))
        facts = await self._lock(
            select(Factoid)
            .where(Factoid.workspace_id == workspace_id, Factoid.person_id == source)
            .order_by(Factoid.id)
        )
        affiliations = await self._lock(
            select(Affiliation)
            .where(Affiliation.workspace_id == workspace_id, Affiliation.person_id == source)
            .order_by(Affiliation.id)
        )
        links = await self._links(workspace_id, source, target)
        docs = [
            DocumentLink(
                document_id=doc,
                source_created_at=link.created_at,
                target_preexisting=(doc, target) in links,
                target_created_at=links.get((doc, target), link).created_at,
            )
            for (doc, pid), link in links.items()
            if pid == source
        ]
        shared = {d.document_id for d in docs if d.target_preexisting}
        dependencies = [
            e.id
            for e in history
            if e.target_person_id == source
            or (
                shared
                and any(
                    not d.target_preexisting and d.document_id in shared
                    for d in parse_snapshot(e).document_persons
                )
            )
        ]
        return MergeSnapshot(
            version=1,
            source=Source(is_merged=False, merged_into_id=None),
            factoids=[FactoidAssignment.model_validate(f) for f in facts],
            affiliations=[Assignment.model_validate(a) for a in affiliations],
            relations_repointed=moved,
            relations_removed=removed,
            document_persons=docs,
            candidates=changes,
            depends_on_event_ids=dependencies,
        )

    async def _candidate_changes(
        self,
        workspace_id: UUID,
        source: UUID,
        target: UUID,
        candidate_id: UUID | None,
        performed_by: UUID | None,
        auto_merge: bool,
    ) -> tuple[UUID | None, list[CandidateChange]]:
        predicate: ColumnElement[bool] = (Candidate.status == Status.PENDING) & or_(
            Candidate.left_person_id == source, Candidate.right_person_id == source
        )
        if candidate_id is not None:
            predicate = or_(predicate, Candidate.id == candidate_id)
        rows = await self._lock(
            select(Candidate)
            .where(Candidate.workspace_id == workspace_id, predicate)
            .order_by(Candidate.id)
        )
        if candidate_id is not None and not any(c.id == candidate_id for c in rows):
            raise NotFoundError("Candidate not found", code="er_candidate_not_found")
        changes = []
        now = datetime.now(UTC)
        for c in rows:
            initiating = {c.left_person_id, c.right_person_id} == {source, target}
            if c.id == candidate_id:
                _check(initiating, "er_candidate_pair_mismatch")
                _check(c.status == Status.PENDING, "er_candidate_reviewed")
                _check(
                    not auto_merge or c.decision == ERDecision.AUTO_MERGE, "er_candidate_not_auto"
                )
            _check(c.reviewed_at is None and c.reviewed_by is None, "er_candidate_state_invalid")
            status = Status.REJECTED
            if initiating:
                _check(candidate_id in (None, c.id), "er_candidate_pair_mismatch")
                candidate_id = c.id
                status = Status.AUTO_MERGED if auto_merge else Status.APPROVED
            changes.append(
                CandidateChange(
                    id=c.id,
                    left_person_id=c.left_person_id,
                    right_person_id=c.right_person_id,
                    reason="initiating" if initiating else "source_retired",
                    before=Review.model_validate(c),
                    after=Review(
                        status=status,
                        reviewed_by=performed_by if initiating else None,
                        reviewed_at=now,
                    ),
                )
            )
        return candidate_id, changes

    async def merge_persons(
        self,
        workspace_id: UUID,
        *,
        source_person_id: UUID,
        target_person_id: UUID,
        candidate_id: UUID | None = None,
        performed_by: UUID | None = None,
        auto_merge: bool = False,
    ) -> PersonMergeEvent:
        source, target = source_person_id, target_person_id
        if source == target:
            raise ValidationError("Cannot merge a person into itself", code="er_self_merge")
        if auto_merge and candidate_id is None:
            raise ValidationError("Automatic merge needs a candidate", code="er_candidate_required")
        async with self._mutation(workspace_id):
            persons = await self._persons(workspace_id, [source, target])
            _check(
                all(not p.is_merged and p.merged_into_id is None for p in persons.values()),
                "person_is_merged",
            )
            # Keep lock order identical on both paths: persons, events, candidates,
            # relations, factoids, affiliations, then document links.
            history = await self._lock(
                select(Event)
                .where(
                    Event.workspace_id == workspace_id,
                    Event.is_reverted.is_(False),
                    Event.target_person_id.in_([target, source]),
                )
                .order_by(Event.id)
            )
            initiating, changes = await self._candidate_changes(
                workspace_id, source, target, candidate_id, performed_by, auto_merge
            )
            snapshot = await self._capture(workspace_id, source, target, changes, history)
            await self._apply(workspace_id, source, target, snapshot, revert=False)
            event = Event(
                id=uuid4(),
                workspace_id=workspace_id,
                source_person_id=source,
                target_person_id=target,
                candidate_id=initiating,
                performed_by=performed_by,
                reassigned_refs_json=serialize_snapshot(snapshot),
            )
            self._session.add(event)
            await self._session.flush()
            await self._session.refresh(event)
            return person_merge_event_to_domain(event)

    async def _apply(
        self,
        workspace_id: UUID,
        source: UUID,
        target: UUID,
        snapshot: MergeSnapshot,
        *,
        revert: bool,
    ) -> None:
        old, new = (target, source) if revert else (source, target)
        execute = self._session.execute
        await execute(
            update(Person)
            .where(Person.workspace_id == workspace_id, Person.id == source)
            .values(is_merged=not revert, merged_into_id=None if revert else target)
        )
        for model, ids in (
            (Factoid, [f.id for f in snapshot.factoids]),
            (Affiliation, [a.id for a in snapshot.affiliations]),
        ):
            if ids:
                await execute(
                    update(model)
                    .where(
                        model.workspace_id == workspace_id,
                        model.id == _ids(ids),
                        model.person_id == old,
                    )
                    .values(person_id=new)
                )
        if not revert and snapshot.relations_removed:
            await execute(
                delete(Relation).where(
                    Relation.workspace_id == workspace_id,
                    Relation.id == _ids([r.id for r in snapshot.relations_removed]),
                )
            )
        for field in ("source_person_id", "target_person_id"):
            ids = [r.id for r in snapshot.relations_repointed if getattr(r, field) == source]
            if ids:
                await execute(
                    update(Relation)
                    .where(Relation.workspace_id == workspace_id, Relation.id == _ids(ids))
                    .values({field: new})
                )
        if revert:
            for batch in batched(snapshot.relations_removed, _BATCH_SIZE):
                await execute(insert(Relation).values([r.model_dump() for r in batch]))
        moved = [d.document_id for d in snapshot.document_persons if not d.target_preexisting]
        shared = [d for d in snapshot.document_persons if d.target_preexisting]
        if moved:
            await execute(
                update(Link)
                .where(
                    Link.workspace_id == workspace_id,
                    Link.document_id == _ids(moved),
                    Link.person_id == old,
                )
                .values(person_id=new)
            )
        if revert:
            for links in batched(shared, _BATCH_SIZE):
                await execute(
                    insert(Link).values(
                        [
                            dict(
                                workspace_id=workspace_id,
                                document_id=d.document_id,
                                person_id=source,
                                created_at=d.source_created_at,
                            )
                            for d in links
                        ]
                    )
                )
        elif shared:
            await execute(
                delete(Link).where(
                    Link.workspace_id == workspace_id,
                    Link.document_id == _ids([d.document_id for d in shared]),
                    Link.person_id == source,
                )
            )
        # Each group shares one review timestamp and actor. Before merge all were pending.
        for reason in ("initiating", "source_retired"):
            changes = [c for c in snapshot.candidates if c.reason == reason]
            if changes:
                state = changes[0].before if revert else changes[0].after
                await execute(
                    update(Candidate)
                    .where(
                        Candidate.workspace_id == workspace_id,
                        Candidate.id == _ids([c.id for c in changes]),
                    )
                    .values(**state.model_dump())
                )

    async def _preflight(self, event: Event, snapshot: MergeSnapshot) -> None:
        workspace_id, source, target = (
            event.workspace_id,
            event.source_person_id,
            event.target_person_id,
        )
        if snapshot.candidates:
            candidates = await self._lock(
                select(Candidate)
                .where(
                    Candidate.workspace_id == workspace_id,
                    Candidate.id == _ids([c.id for c in snapshot.candidates]),
                )
                .order_by(Candidate.id)
            )
            expected = {c.id: c for c in snapshot.candidates}
            _check(len(candidates) == len(expected), "er_merge_candidate_state_changed")
            for c in candidates:
                change = expected[c.id]
                _check(
                    (c.left_person_id, c.right_person_id)
                    == (change.left_person_id, change.right_person_id)
                    and Review.model_validate(c) == change.after,
                    "er_merge_candidate_state_changed",
                )
            others = sorted(
                {
                    pid
                    for c in candidates
                    for pid in (c.left_person_id, c.right_person_id)
                    if pid != source
                }
            )
            if others:
                active = await self._session.scalars(
                    select(Person.id).where(
                        Person.workspace_id == workspace_id,
                        Person.id == _ids(others),
                        Person.is_merged.is_(False),
                        Person.merged_into_id.is_(None),
                    )
                )
                _check(len(active.all()) == len(others), "er_merge_candidate_state_changed")

        endpoints = {r.id: r.moved(source, target) for r in snapshot.relations_repointed}
        relation_ids = [*endpoints, *(r.id for r in snapshot.relations_removed)]
        if relation_ids:
            relations = await self._lock(
                select(Relation)
                .where(Relation.workspace_id == workspace_id, Relation.id == _ids(relation_ids))
                .order_by(Relation.id)
            )
            _check(
                {r.id: (r.source_person_id, r.target_person_id) for r in relations} == endpoints,
                "er_merge_relation_conflict",
            )
        provenance = {f.id: f.original_person_id for f in snapshot.factoids}
        fact_ids = sorted(
            provenance.keys()
            | {r.factoid_id for r in snapshot.relations_removed if r.factoid_id is not None}
        )
        if fact_ids:
            facts = await self._lock(
                select(Factoid)
                .where(Factoid.workspace_id == workspace_id, Factoid.id == _ids(fact_ids))
                .order_by(Factoid.id)
            )
            _check(
                len(facts) == len(fact_ids)
                and all(
                    f.person_id == target and f.original_person_id == provenance[f.id]
                    for f in facts
                    if f.id in provenance
                )
            )
        if snapshot.affiliations:
            affiliations = await self._lock(
                select(Affiliation)
                .where(
                    Affiliation.workspace_id == workspace_id,
                    Affiliation.id == _ids([a.id for a in snapshot.affiliations]),
                )
                .order_by(Affiliation.id)
            )
            _check(
                len(affiliations) == len(snapshot.affiliations)
                and all(a.person_id == target for a in affiliations)
            )
        if snapshot.document_persons:
            links = await self._links(
                workspace_id, source, target, [d.document_id for d in snapshot.document_persons]
            )
            _check(
                {key: link.created_at for key, link in links.items()}
                == {
                    (d.document_id, target): d.target_created_at for d in snapshot.document_persons
                },
                "er_merge_document_link_conflict",
            )

    async def revert_merge_event(self, workspace_id: UUID, event_id: UUID) -> PersonMergeEvent:
        async with self._mutation(workspace_id):
            initial = await self.get_merge_event_by_id(workspace_id, event_id)
            if initial is None:
                raise NotFoundError("Merge event not found", code="er_merge_event_not_found")
            source, target = initial.source_person_id, initial.target_person_id
            persons = await self._persons(workspace_id, [source, target])
            events = await self._lock(
                select(Event)
                .where(
                    Event.workspace_id == workspace_id,
                    or_(
                        Event.id == event_id,
                        Event.is_reverted.is_(False)
                        & Event.reassigned_refs_json["depends_on_event_ids"].contains(
                            [str(event_id)]
                        ),
                    ),
                )
                .order_by(Event.id)
            )
            event = next((e for e in events if e.id == event_id), None)
            if not isinstance(event, Event):
                raise NotFoundError("Merge event not found", code="er_merge_event_not_found")
            _check(not event.is_reverted, "er_merge_already_reverted")
            _check(
                persons[source].is_merged and persons[source].merged_into_id == target,
                "er_merge_source_state_changed",
            )
            _check(
                not persons[target].is_merged and persons[target].merged_into_id is None,
                "er_merge_target_merged",
            )
            _check(len(events) == 1, "er_merge_has_dependencies")
            snapshot = parse_snapshot(event)
            await self._preflight(event, snapshot)
            await self._apply(workspace_id, source, target, snapshot, revert=True)
            result = (
                await self._session.scalars(
                    update(Event)
                    .where(Event.workspace_id == workspace_id, Event.id == event_id)
                    .values(is_reverted=True, reverted_at=datetime.now(UTC))
                    .returning(Event)
                    .execution_options(populate_existing=True)
                )
            ).one()
            return person_merge_event_to_domain(result)
