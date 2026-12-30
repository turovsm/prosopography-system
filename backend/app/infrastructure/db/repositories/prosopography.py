from collections.abc import Sequence
from itertools import batched
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, union
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.entities.prosopography import (
    Affiliation,
    Factoid,
    Institution,
    Person,
    PersonRelation,
    ProvenanceSpan,
)
from app.domain.exceptions import ConflictError, NotFoundError
from app.infrastructure.db.mappers.prosopography import (
    affiliation_to_domain,
    factoid_to_domain,
    institution_to_domain,
    person_relation_to_domain,
    person_to_domain,
    provenance_span_to_domain,
)
from app.infrastructure.db.models.prosopography import (
    AffiliationModel,
    DocumentPersonModel,
    FactoidModel,
    InstitutionModel,
    PersonModel,
    PersonRelationModel,
    ProvenanceSpanModel,
)
from app.infrastructure.db.repositories._helpers import (
    _PG_FOREIGN_KEY_VIOLATION,
    _PG_UNIQUE_VIOLATION,
    _extract_pg_sqlstate,
    _paginate,
)

_DOCUMENT_PERSON_LINK_BATCH_SIZE = 5000


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_entity_ref_filters(
    model_cls: type[AffiliationModel] | type[FactoidModel],
    workspace_id: UUID,
    *,
    person_id: UUID | None = None,
    institution_id: UUID | None = None,
    document_id: UUID | None = None,
) -> list[Any]:
    filters: list[Any] = [model_cls.workspace_id == workspace_id]
    if document_id is not None:
        filters.append(model_cls.document_id == document_id)
    if person_id is not None:
        filters.append(model_cls.person_id == person_id)
    if institution_id is not None:
        filters.append(model_cls.institution_id == institution_id)
    return filters


class SqlAlchemyProsopographyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _delete_guarded(
        self,
        model_cls: type[PersonModel] | type[InstitutionModel] | type[FactoidModel],
        *,
        workspace_id: UUID,
        entity_id: UUID,
        conflict_message: str,
        conflict_code: str,
    ) -> None:
        try:
            async with self._session.begin_nested():
                await self._session.execute(
                    delete(model_cls).where(
                        model_cls.workspace_id == workspace_id,
                        model_cls.id == entity_id,
                    )
                )
                await self._session.flush()
        except IntegrityError as exc:
            if _extract_pg_sqlstate(exc) == _PG_FOREIGN_KEY_VIOLATION:
                raise ConflictError(conflict_message, code=conflict_code) from exc
            raise

    async def count_active_persons(self, workspace_id: UUID) -> int:
        stmt = select(func.count(PersonModel.id)).where(
            PersonModel.workspace_id == workspace_id,
            PersonModel.is_merged.is_(False),
        )
        count = await self._session.scalar(stmt)
        return int(count or 0)

    async def list_persons_for_document(
        self,
        workspace_id: UUID,
        document_id: UUID,
    ) -> list[Person]:
        doc_factoid_ids = (
            select(FactoidModel.id)
            .where(
                FactoidModel.workspace_id == workspace_id,
                FactoidModel.document_id == document_id,
            )
            .scalar_subquery()
        )
        person_ids_union = union(
            select(DocumentPersonModel.person_id).where(
                DocumentPersonModel.workspace_id == workspace_id,
                DocumentPersonModel.document_id == document_id,
            ),
            select(FactoidModel.person_id).where(
                FactoidModel.workspace_id == workspace_id,
                FactoidModel.document_id == document_id,
                FactoidModel.person_id.is_not(None),
            ),
            select(AffiliationModel.person_id).where(
                AffiliationModel.workspace_id == workspace_id,
                AffiliationModel.document_id == document_id,
            ),
            select(PersonRelationModel.source_person_id).where(
                PersonRelationModel.workspace_id == workspace_id,
                PersonRelationModel.factoid_id.in_(doc_factoid_ids),
            ),
            select(PersonRelationModel.target_person_id).where(
                PersonRelationModel.workspace_id == workspace_id,
                PersonRelationModel.factoid_id.in_(doc_factoid_ids),
            ),
        ).subquery()

        stmt = select(PersonModel).where(
            PersonModel.workspace_id == workspace_id,
            PersonModel.is_merged.is_(False),
            PersonModel.id.in_(select(person_ids_union.c.person_id)),
        )
        rows = (await self._session.scalars(stmt)).all()
        return [person_to_domain(row) for row in rows]

    async def lock_persons_for_reference(
        self, workspace_id: UUID, person_ids: Sequence[UUID]
    ) -> dict[UUID, Person]:
        persons: dict[UUID, Person] = {}
        # Preserve a global lock order even across batches of extraction results.
        ids = sorted(set(person_ids))
        for batch in batched(ids, _DOCUMENT_PERSON_LINK_BATCH_SIZE):
            stmt = (
                select(PersonModel)
                .where(PersonModel.workspace_id == workspace_id, PersonModel.id.in_(batch))
                .order_by(PersonModel.id.asc())
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
            for row in await self._session.scalars(stmt):
                persons[row.id] = person_to_domain(row)
        return persons

    async def link_document_persons(
        self,
        workspace_id: UUID,
        document_id: UUID,
        person_ids: Sequence[UUID],
    ) -> None:
        unique_ids = list(dict.fromkeys(person_ids))
        if not unique_ids:
            return
        persons = await self.lock_persons_for_reference(workspace_id, unique_ids)
        if len(persons) != len(unique_ids):
            raise NotFoundError("Person not found", code="person_not_found")
        if any(person.is_merged for person in persons.values()):
            raise ConflictError("Cannot link documents to a merged person", code="person_is_merged")
        for batch in batched(unique_ids, _DOCUMENT_PERSON_LINK_BATCH_SIZE):
            stmt = (
                pg_insert(DocumentPersonModel)
                .values(
                    [
                        {
                            "workspace_id": workspace_id,
                            "document_id": document_id,
                            "person_id": pid,
                        }
                        for pid in batch
                    ]
                )
                .on_conflict_do_nothing(index_elements=["workspace_id", "document_id", "person_id"])
            )
            await self._session.execute(stmt)
        await self._session.flush()

    async def get_person_by_id(self, workspace_id: UUID, person_id: UUID) -> Person | None:
        stmt = select(PersonModel).where(
            PersonModel.workspace_id == workspace_id,
            PersonModel.id == person_id,
        )
        model: PersonModel | None = await self._session.scalar(stmt)
        return person_to_domain(model) if model is not None else None

    async def list_persons(
        self,
        workspace_id: UUID,
        *,
        query_normalized: str | None = None,
        include_merged: bool = False,
        birth_year_from: int | None = None,
        birth_year_to: int | None = None,
        death_year_from: int | None = None,
        death_year_to: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Person], int]:
        filters: list[Any] = [PersonModel.workspace_id == workspace_id]
        if not include_merged:
            filters.append(PersonModel.is_merged.is_(False))
        if query_normalized:
            pattern = f"%{_escape_like(query_normalized)}%"
            filters.append(
                or_(
                    PersonModel.surname_normalized.ilike(pattern, escape="\\"),
                    PersonModel.given_name_normalized.ilike(pattern, escape="\\"),
                    PersonModel.patronymic_normalized.ilike(pattern, escape="\\"),
                )
            )
        if birth_year_from is not None:
            filters.append(
                func.coalesce(PersonModel.birth_year_max, PersonModel.birth_year_min)
                >= birth_year_from
            )
        if birth_year_to is not None:
            filters.append(
                func.coalesce(PersonModel.birth_year_min, PersonModel.birth_year_max)
                <= birth_year_to
            )
        if death_year_from is not None:
            filters.append(
                func.coalesce(PersonModel.death_year_max, PersonModel.death_year_min)
                >= death_year_from
            )
        if death_year_to is not None:
            filters.append(
                func.coalesce(PersonModel.death_year_min, PersonModel.death_year_max)
                <= death_year_to
            )

        return await _paginate(
            self._session,
            PersonModel,
            filters=filters,
            order_by=(PersonModel.core_id.asc(), PersonModel.id.asc()),
            limit=limit,
            offset=offset,
            mapper=person_to_domain,
        )

    async def add_person(self, person: Person) -> Person:
        model = PersonModel(
            id=person.id,
            workspace_id=person.workspace_id,
            surname=person.surname,
            given_name=person.given_name,
            patronymic=person.patronymic,
            given_name_normalized=person.given_name_normalized,
            surname_normalized=person.surname_normalized,
            patronymic_normalized=person.patronymic_normalized,
            surname_phonetic=person.surname_phonetic,
            birth_year_min=person.birth.min_year,
            birth_year_max=person.birth.max_year,
            death_year_min=person.death.min_year,
            death_year_max=person.death.max_year,
            attributes_json=dict(person.attributes),
            is_merged=person.is_merged,
            merged_into_id=person.merged_into_id,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return person_to_domain(model)

    async def update_person(self, person: Person) -> Person:
        stmt = select(PersonModel).where(
            PersonModel.workspace_id == person.workspace_id,
            PersonModel.id == person.id,
        )
        model: PersonModel | None = await self._session.scalar(stmt)
        if model is None:
            raise NotFoundError("Person not found", code="person_not_found")
        model.surname = person.surname
        model.given_name = person.given_name
        model.patronymic = person.patronymic
        model.given_name_normalized = person.given_name_normalized
        model.surname_normalized = person.surname_normalized
        model.patronymic_normalized = person.patronymic_normalized
        model.surname_phonetic = person.surname_phonetic
        model.birth_year_min = person.birth.min_year
        model.birth_year_max = person.birth.max_year
        model.death_year_min = person.death.min_year
        model.death_year_max = person.death.max_year
        model.attributes_json = dict(person.attributes)
        await self._session.flush()
        await self._session.refresh(model)
        return person_to_domain(model)

    async def delete_person(self, workspace_id: UUID, person_id: UUID) -> None:
        await self._delete_guarded(
            PersonModel,
            workspace_id=workspace_id,
            entity_id=person_id,
            conflict_message=(
                "Cannot delete person while factoids or merge events still reference them"
            ),
            conflict_code="person_in_use",
        )

    async def get_institution_by_id(
        self,
        workspace_id: UUID,
        institution_id: UUID,
    ) -> Institution | None:
        stmt = select(InstitutionModel).where(
            InstitutionModel.workspace_id == workspace_id,
            InstitutionModel.id == institution_id,
        )
        model: InstitutionModel | None = await self._session.scalar(stmt)
        return institution_to_domain(model) if model is not None else None

    async def get_institution_by_normalized_name(
        self,
        workspace_id: UUID,
        name_normalized: str,
    ) -> Institution | None:
        stmt = select(InstitutionModel).where(
            InstitutionModel.workspace_id == workspace_id,
            InstitutionModel.name_normalized == name_normalized,
        )
        model: InstitutionModel | None = await self._session.scalar(stmt)
        return institution_to_domain(model) if model is not None else None

    async def list_institutions(
        self,
        workspace_id: UUID,
        *,
        query_normalized: str | None = None,
        institution_type: str | None = None,
        location: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Institution], int]:
        filters: list[Any] = [InstitutionModel.workspace_id == workspace_id]
        if query_normalized:
            pattern = f"%{_escape_like(query_normalized)}%"
            filters.append(
                or_(
                    InstitutionModel.name_normalized.ilike(pattern, escape="\\"),
                    InstitutionModel.name.ilike(pattern, escape="\\"),
                )
            )
        if institution_type:
            filters.append(InstitutionModel.institution_type == institution_type)
        if location:
            loc_pattern = f"%{_escape_like(location)}%"
            filters.append(InstitutionModel.location.ilike(loc_pattern, escape="\\"))

        return await _paginate(
            self._session,
            InstitutionModel,
            filters=filters,
            order_by=(InstitutionModel.core_id.asc(), InstitutionModel.id.asc()),
            limit=limit,
            offset=offset,
            mapper=institution_to_domain,
        )

    async def add_institution(self, institution: Institution) -> Institution:
        model = InstitutionModel(
            id=institution.id,
            workspace_id=institution.workspace_id,
            name=institution.name,
            name_normalized=institution.name_normalized,
            institution_type=institution.institution_type,
            location=institution.location,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(model)
                await self._session.flush()
        except IntegrityError as exc:
            if _extract_pg_sqlstate(exc) == _PG_UNIQUE_VIOLATION:
                raise ConflictError(
                    "An institution with this name already exists in this workspace",
                    code="duplicate_institution",
                ) from exc
            raise
        await self._session.refresh(model)
        return institution_to_domain(model)

    async def get_or_create_institution(self, institution: Institution) -> Institution:
        existing = await self.get_institution_by_normalized_name(
            institution.workspace_id,
            institution.name_normalized,
        )
        if existing is not None:
            return existing

        model = InstitutionModel(
            id=institution.id,
            workspace_id=institution.workspace_id,
            name=institution.name,
            name_normalized=institution.name_normalized,
            institution_type=institution.institution_type,
            location=institution.location,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(model)
                await self._session.flush()
        except IntegrityError:
            raced = await self.get_institution_by_normalized_name(
                institution.workspace_id,
                institution.name_normalized,
            )
            if raced is not None:
                return raced
            raise

        await self._session.refresh(model)
        return institution_to_domain(model)

    async def update_institution(self, institution: Institution) -> Institution:
        stmt = select(InstitutionModel).where(
            InstitutionModel.workspace_id == institution.workspace_id,
            InstitutionModel.id == institution.id,
        )
        model: InstitutionModel | None = await self._session.scalar(stmt)
        if model is None:
            raise NotFoundError("Institution not found", code="institution_not_found")
        model.name = institution.name
        model.name_normalized = institution.name_normalized
        model.institution_type = institution.institution_type
        model.location = institution.location
        try:
            async with self._session.begin_nested():
                await self._session.flush()
        except IntegrityError as exc:
            if _extract_pg_sqlstate(exc) == _PG_UNIQUE_VIOLATION:
                raise ConflictError(
                    "An institution with this name already exists in this workspace",
                    code="duplicate_institution",
                ) from exc
            raise
        await self._session.refresh(model)
        return institution_to_domain(model)

    async def delete_institution(self, workspace_id: UUID, institution_id: UUID) -> None:
        await self._delete_guarded(
            InstitutionModel,
            workspace_id=workspace_id,
            entity_id=institution_id,
            conflict_message="Cannot delete institution while factoids still reference it",
            conflict_code="institution_in_use",
        )

    async def get_affiliation_by_id(
        self,
        workspace_id: UUID,
        affiliation_id: UUID,
    ) -> Affiliation | None:
        stmt = select(AffiliationModel).where(
            AffiliationModel.workspace_id == workspace_id,
            AffiliationModel.id == affiliation_id,
        )
        model: AffiliationModel | None = await self._session.scalar(stmt)
        return affiliation_to_domain(model) if model is not None else None

    async def list_affiliations(
        self,
        workspace_id: UUID,
        *,
        person_id: UUID | None = None,
        institution_id: UUID | None = None,
        document_id: UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Affiliation], int]:
        filters = _build_entity_ref_filters(
            AffiliationModel,
            workspace_id,
            person_id=person_id,
            institution_id=institution_id,
            document_id=document_id,
        )
        return await _paginate(
            self._session,
            AffiliationModel,
            filters=filters,
            order_by=(AffiliationModel.created_at.desc(), AffiliationModel.id.asc()),
            limit=limit,
            offset=offset,
            mapper=affiliation_to_domain,
        )

    async def add_affiliation(self, affiliation: Affiliation) -> Affiliation:
        model = AffiliationModel(
            id=affiliation.id,
            workspace_id=affiliation.workspace_id,
            person_id=affiliation.person_id,
            institution_id=affiliation.institution_id,
            document_id=affiliation.document_id,
            role_title=affiliation.role_title,
            start_year=affiliation.period.min_year,
            end_year=affiliation.period.max_year,
            weight=affiliation.weight,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return affiliation_to_domain(model)

    async def update_affiliation(self, affiliation: Affiliation) -> Affiliation:
        stmt = select(AffiliationModel).where(
            AffiliationModel.workspace_id == affiliation.workspace_id,
            AffiliationModel.id == affiliation.id,
        )
        model: AffiliationModel | None = await self._session.scalar(stmt)
        if model is None:
            raise NotFoundError("Affiliation not found", code="affiliation_not_found")
        model.role_title = affiliation.role_title
        model.start_year = affiliation.period.min_year
        model.end_year = affiliation.period.max_year
        model.weight = affiliation.weight
        await self._session.flush()
        await self._session.refresh(model)
        return affiliation_to_domain(model)

    async def delete_affiliation(self, workspace_id: UUID, affiliation_id: UUID) -> None:
        await self._session.execute(
            delete(AffiliationModel).where(
                AffiliationModel.workspace_id == workspace_id,
                AffiliationModel.id == affiliation_id,
            )
        )
        await self._session.flush()

    async def get_factoid_by_id(self, workspace_id: UUID, factoid_id: UUID) -> Factoid | None:
        stmt = select(FactoidModel).where(
            FactoidModel.workspace_id == workspace_id,
            FactoidModel.id == factoid_id,
        )
        model: FactoidModel | None = await self._session.scalar(stmt)
        return factoid_to_domain(model) if model is not None else None

    async def list_factoids(
        self,
        workspace_id: UUID,
        *,
        document_id: UUID | None = None,
        person_id: UUID | None = None,
        institution_id: UUID | None = None,
        factoid_type: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        min_confidence: float | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Factoid], int]:
        filters = _build_entity_ref_filters(
            FactoidModel,
            workspace_id,
            person_id=person_id,
            institution_id=institution_id,
            document_id=document_id,
        )
        if factoid_type:
            filters.append(FactoidModel.factoid_type == factoid_type)
        if year_from is not None:
            filters.append(
                func.coalesce(FactoidModel.year_end, FactoidModel.year_start) >= year_from
            )
        if year_to is not None:
            filters.append(func.coalesce(FactoidModel.year_start, FactoidModel.year_end) <= year_to)
        if min_confidence is not None:
            filters.append(FactoidModel.confidence >= min_confidence)

        return await _paginate(
            self._session,
            FactoidModel,
            filters=filters,
            order_by=(FactoidModel.created_at.desc(), FactoidModel.id.asc()),
            limit=limit,
            offset=offset,
            mapper=factoid_to_domain,
        )

    async def list_factoids_by_ids(
        self,
        workspace_id: UUID,
        factoid_ids: Sequence[UUID],
    ) -> list[Factoid]:
        unique_ids = list(dict.fromkeys(factoid_ids))
        if not unique_ids:
            return []
        results: list[Factoid] = []
        for start in range(0, len(unique_ids), _DOCUMENT_PERSON_LINK_BATCH_SIZE):
            batch = unique_ids[start : start + _DOCUMENT_PERSON_LINK_BATCH_SIZE]
            stmt = select(FactoidModel).where(
                FactoidModel.workspace_id == workspace_id,
                FactoidModel.id.in_(batch),
            )
            rows = (await self._session.scalars(stmt)).all()
            results.extend(factoid_to_domain(row) for row in rows)
        return results

    async def add_factoid(self, factoid: Factoid) -> Factoid:
        model = FactoidModel(
            id=factoid.id,
            workspace_id=factoid.workspace_id,
            document_id=factoid.document_id,
            person_id=factoid.person_id,
            original_person_id=factoid.original_person_id,
            institution_id=factoid.institution_id,
            factoid_type=factoid.factoid_type,
            summary=factoid.summary,
            attributes_json=dict(factoid.attributes),
            year_start=factoid.period.min_year,
            year_end=factoid.period.max_year,
            confidence=factoid.confidence,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return factoid_to_domain(model)

    async def update_factoid(self, factoid: Factoid, *, update_person_id: bool = True) -> Factoid:
        stmt = select(FactoidModel).where(
            FactoidModel.workspace_id == factoid.workspace_id,
            FactoidModel.id == factoid.id,
        )
        model: FactoidModel | None = await self._session.scalar(stmt)
        if model is None:
            raise NotFoundError("Factoid not found", code="factoid_not_found")
        if update_person_id:
            model.person_id = factoid.person_id
        model.institution_id = factoid.institution_id
        model.factoid_type = factoid.factoid_type
        model.summary = factoid.summary
        model.attributes_json = dict(factoid.attributes)
        model.year_start = factoid.period.min_year
        model.year_end = factoid.period.max_year
        model.confidence = factoid.confidence
        await self._session.flush()
        await self._session.refresh(model)
        return factoid_to_domain(model)

    async def delete_factoid(self, workspace_id: UUID, factoid_id: UUID) -> None:
        await self._delete_guarded(
            FactoidModel,
            workspace_id=workspace_id,
            entity_id=factoid_id,
            conflict_message="Cannot delete factoid while person relations still reference it",
            conflict_code="factoid_in_use",
        )

    async def list_provenance_spans_for_factoids(
        self,
        workspace_id: UUID,
        factoid_ids: Sequence[UUID],
    ) -> list[ProvenanceSpan]:
        if not factoid_ids:
            return []
        stmt = (
            select(ProvenanceSpanModel)
            .where(
                ProvenanceSpanModel.workspace_id == workspace_id,
                ProvenanceSpanModel.factoid_id.in_(factoid_ids),
            )
            .order_by(
                ProvenanceSpanModel.char_start.asc(),
                ProvenanceSpanModel.char_end.asc(),
                ProvenanceSpanModel.id.asc(),
            )
        )
        rows = (await self._session.scalars(stmt)).all()
        return [provenance_span_to_domain(row) for row in rows]

    async def list_provenance_spans_for_document(
        self,
        workspace_id: UUID,
        document_id: UUID,
    ) -> list[ProvenanceSpan]:
        stmt = (
            select(ProvenanceSpanModel)
            .where(
                ProvenanceSpanModel.workspace_id == workspace_id,
                ProvenanceSpanModel.document_id == document_id,
            )
            .order_by(
                ProvenanceSpanModel.char_start.asc(),
                ProvenanceSpanModel.char_end.asc(),
                ProvenanceSpanModel.id.asc(),
            )
        )
        rows = (await self._session.scalars(stmt)).all()
        return [provenance_span_to_domain(row) for row in rows]

    async def add_provenance_spans(
        self,
        spans: Sequence[ProvenanceSpan],
    ) -> list[ProvenanceSpan]:
        if not spans:
            return []
        models = [
            ProvenanceSpanModel(
                id=item.id,
                workspace_id=item.workspace_id,
                factoid_id=item.factoid_id,
                document_id=item.document_id,
                chunk_id=item.chunk_id,
                quote_text=item.quote_text,
                char_start=item.span.char_start,
                char_end=item.span.char_end,
                edit_distance=item.edit_distance,
                similarity=item.similarity,
            )
            for item in spans
        ]
        self._session.add_all(models)
        await self._session.flush()
        return [provenance_span_to_domain(m) for m in models]

    async def get_relation_by_id(
        self,
        workspace_id: UUID,
        relation_id: UUID,
    ) -> PersonRelation | None:
        stmt = select(PersonRelationModel).where(
            PersonRelationModel.workspace_id == workspace_id,
            PersonRelationModel.id == relation_id,
        )
        model: PersonRelationModel | None = await self._session.scalar(stmt)
        return person_relation_to_domain(model) if model is not None else None

    async def list_relations(
        self,
        workspace_id: UUID,
        *,
        person_id: UUID | None = None,
        relation_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[PersonRelation], int]:
        filters: list[Any] = [PersonRelationModel.workspace_id == workspace_id]
        if person_id is not None:
            filters.append(
                or_(
                    PersonRelationModel.source_person_id == person_id,
                    PersonRelationModel.target_person_id == person_id,
                )
            )
        if relation_type:
            filters.append(PersonRelationModel.relation_type == relation_type)

        return await _paginate(
            self._session,
            PersonRelationModel,
            filters=filters,
            order_by=(PersonRelationModel.created_at.desc(), PersonRelationModel.id.asc()),
            limit=limit,
            offset=offset,
            mapper=person_relation_to_domain,
        )

    async def add_relation(self, relation: PersonRelation) -> PersonRelation:
        model = PersonRelationModel(
            id=relation.id,
            workspace_id=relation.workspace_id,
            source_person_id=relation.source_person_id,
            target_person_id=relation.target_person_id,
            relation_type=relation.relation_type,
            weight=relation.weight,
            factoid_id=relation.factoid_id,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return person_relation_to_domain(model)

    async def update_relation(self, relation: PersonRelation) -> PersonRelation:
        stmt = select(PersonRelationModel).where(
            PersonRelationModel.workspace_id == relation.workspace_id,
            PersonRelationModel.id == relation.id,
        )
        model: PersonRelationModel | None = await self._session.scalar(stmt)
        if model is None:
            raise NotFoundError("Relation not found", code="relation_not_found")
        model.relation_type = relation.relation_type
        model.weight = relation.weight
        await self._session.flush()
        await self._session.refresh(model)
        return person_relation_to_domain(model)

    async def delete_relation(self, workspace_id: UUID, relation_id: UUID) -> None:
        await self._session.execute(
            delete(PersonRelationModel).where(
                PersonRelationModel.workspace_id == workspace_id,
                PersonRelationModel.id == relation_id,
            )
        )
        await self._session.flush()

    async def delete_document_extractions(
        self,
        workspace_id: UUID,
        document_id: UUID,
    ) -> None:
        factoid_ids_subq = (
            select(FactoidModel.id)
            .where(
                FactoidModel.workspace_id == workspace_id,
                FactoidModel.document_id == document_id,
            )
            .scalar_subquery()
        )
        # Delete relations referencing this document's factoids first (RESTRICT FK).
        await self._session.execute(
            delete(PersonRelationModel).where(
                PersonRelationModel.workspace_id == workspace_id,
                PersonRelationModel.factoid_id.in_(factoid_ids_subq),
            )
        )
        await self._session.execute(
            delete(ProvenanceSpanModel).where(
                ProvenanceSpanModel.workspace_id == workspace_id,
                ProvenanceSpanModel.document_id == document_id,
            )
        )
        await self._session.execute(
            delete(FactoidModel).where(
                FactoidModel.workspace_id == workspace_id,
                FactoidModel.document_id == document_id,
            )
        )
        await self._session.execute(
            delete(AffiliationModel).where(
                AffiliationModel.workspace_id == workspace_id,
                AffiliationModel.document_id == document_id,
            )
        )
        await self._session.execute(
            delete(DocumentPersonModel).where(
                DocumentPersonModel.workspace_id == workspace_id,
                DocumentPersonModel.document_id == document_id,
            )
        )
        await self._session.flush()
