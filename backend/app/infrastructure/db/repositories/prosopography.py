from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, func, select, union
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
from app.domain.exceptions import NotFoundError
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

_DOCUMENT_PERSON_LINK_BATCH_SIZE = 5000


class SqlAlchemyProsopographyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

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

    async def link_document_persons(
        self,
        workspace_id: UUID,
        document_id: UUID,
        person_ids: Sequence[UUID],
    ) -> None:
        unique_ids = list(dict.fromkeys(person_ids))
        if not unique_ids:
            return
        for start in range(0, len(unique_ids), _DOCUMENT_PERSON_LINK_BATCH_SIZE):
            batch = unique_ids[start : start + _DOCUMENT_PERSON_LINK_BATCH_SIZE]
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

    async def add_person(self, person: Person) -> Person:
        model = PersonModel(
            id=person.id,
            workspace_id=person.workspace_id,
            surname=person.surname,
            given_name=person.given_name,
            patronymic=person.patronymic,
            surname_normalized=person.surname_normalized,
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
        model.given_name = person.given_name
        model.patronymic = person.patronymic
        model.birth_year_min = person.birth.min_year
        model.birth_year_max = person.birth.max_year
        model.death_year_min = person.death.min_year
        model.death_year_max = person.death.max_year
        model.attributes_json = dict(person.attributes)
        await self._session.flush()
        await self._session.refresh(model)
        return person_to_domain(model)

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
