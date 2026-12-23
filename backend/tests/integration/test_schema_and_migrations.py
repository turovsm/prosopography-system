from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.domain.value_objects.common import (
    DocumentStatus,
    ERDecision,
    FactoidType,
    InstitutionType,
)
from app.infrastructure.db.models import (
    AffiliationModel,
    DocumentChunkModel,
    DocumentModel,
    ERCandidateModel,
    FactoidModel,
    InstitutionModel,
    PersonModel,
    ProjectModel,
    ProvenanceSpanModel,
)
from app.infrastructure.db.session import DatabaseSessionManager
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

EXPECTED_TABLES = frozenset(
    {
        "users",
        "projects",
        "project_memberships",
        "documents",
        "document_chunks",
        "persons",
        "institutions",
        "affiliations",
        "factoids",
        "provenance_spans",
        "person_relations",
        "er_candidates",
        "graph_snapshots",
    }
)


@pytest_asyncio.fixture
async def db_manager() -> AsyncIterator[DatabaseSessionManager]:
    settings = get_settings()
    manager = DatabaseSessionManager(settings.db)
    manager.init()
    try:
        yield manager
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_all_expected_tables_exist(db_manager: DatabaseSessionManager) -> None:
    async with db_manager.engine.connect() as conn:
        table_names = await conn.run_sync(
            lambda sync_conn: set(inspect(sync_conn).get_table_names())
        )
    assert EXPECTED_TABLES.issubset(table_names)


@pytest.mark.asyncio
async def test_tenant_composite_fk_blocks_cross_tenant_affiliation(
    db_manager: DatabaseSessionManager,
) -> None:
    project_a_id = uuid4()
    project_b_id = uuid4()
    person_a_id = uuid4()
    inst_b_id = uuid4()

    try:
        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            uow.session.add_all(
                [
                    ProjectModel(id=project_a_id, slug=f"proj-a-{project_a_id.hex[:8]}", name="A"),
                    ProjectModel(id=project_b_id, slug=f"proj-b-{project_b_id.hex[:8]}", name="B"),
                ]
            )
            await uow.session.flush()
            uow.session.add_all(
                [
                    PersonModel(
                        id=person_a_id,
                        project_id=project_a_id,
                        surname="Иванов",
                        surname_normalized="иванов",
                        surname_phonetic="IFANAF",
                    ),
                    InstitutionModel(
                        id=inst_b_id,
                        project_id=project_b_id,
                        name="Московский университет",
                        name_normalized="московский университет",
                        institution_type=InstitutionType.UNIVERSITY,
                    ),
                ]
            )
            await uow.commit()

        # Linking Person (Project A) with Institution (Project B) must fail at DB level.
        with pytest.raises(IntegrityError):
            async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
                uow.session.add(
                    AffiliationModel(
                        project_id=project_a_id,
                        person_id=person_a_id,
                        institution_id=inst_b_id,
                        weight=1.0,
                    )
                )
                await uow.commit()
    finally:
        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            await uow.session.execute(
                delete(ProjectModel).where(ProjectModel.id.in_([project_a_id, project_b_id]))
            )
            await uow.commit()


@pytest.mark.asyncio
async def test_identity_core_ids_check_constraints_and_cascade_delete(
    db_manager: DatabaseSessionManager,
) -> None:
    project_id = uuid4()
    doc_id = uuid4()
    chunk_id = uuid4()
    factoid_id = uuid4()
    id_a, id_b = sorted([uuid4(), uuid4()])

    try:
        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            uow.session.add(
                ProjectModel(id=project_id, slug=f"proj-{project_id.hex[:8]}", name="Decembrists")
            )
            await uow.session.flush()

            p1 = PersonModel(
                id=id_a,
                project_id=project_id,
                surname="Волконский",
                surname_normalized="волконский",
                surname_phonetic="FALKANSKI",
                birth_year_min=1788,
                birth_year_max=1788,
            )
            p2 = PersonModel(
                id=id_b,
                project_id=project_id,
                surname="Трубецкой",
                surname_normalized="трубецкой",
                surname_phonetic="TRUPICKA",
            )
            doc = DocumentModel(
                id=doc_id,
                project_id=project_id,
                title="Алфавит Боровкова",
                mime_type="text/plain",
                content_sha256="a" * 64,
                raw_text="Волконский родился в 1788 году.",
                char_count=31,
                status=DocumentStatus.COMPLETED,
            )
            uow.session.add_all([p1, p2, doc])
            await uow.session.flush()

            chunk = DocumentChunkModel(
                id=chunk_id,
                project_id=project_id,
                document_id=doc_id,
                chunk_index=0,
                char_start=0,
                char_end=31,
                text="Волконский родился в 1788 году.",
            )
            factoid = FactoidModel(
                id=factoid_id,
                project_id=project_id,
                document_id=doc_id,
                person_id=id_a,
                factoid_type=FactoidType.BIRTH,
                summary="Родился в 1788 году",
                year_start=1788,
                year_end=1788,
                confidence=0.95,
            )
            uow.session.add_all([chunk, factoid])
            await uow.session.flush()

            uow.session.add_all(
                [
                    ProvenanceSpanModel(
                        project_id=project_id,
                        factoid_id=factoid_id,
                        document_id=doc_id,
                        chunk_id=chunk_id,
                        quote_text="родился в 1788 году",
                        char_start=11,
                        char_end=30,
                        edit_distance=0,
                        similarity=1.0,
                    ),
                    ERCandidateModel(
                        project_id=project_id,
                        left_person_id=id_a,
                        right_person_id=id_b,
                        total_score=0.72,
                        name_score=0.72,
                        decision=ERDecision.HITL_REVIEW,
                    ),
                ]
            )
            await uow.commit()

        # Verify DB-generated BIGINT core_id values are assigned and distinct.
        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            rows = (
                await uow.session.scalars(
                    select(PersonModel).where(PersonModel.project_id == project_id)
                )
            ).all()
            assert len(rows) == 2
            assert all(row.core_id > 0 for row in rows)
            assert rows[0].core_id != rows[1].core_id

        # Non-canonical ER pair ordering (left > right) must fail check constraint.
        with pytest.raises(IntegrityError):
            async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
                uow.session.add(
                    ERCandidateModel(
                        project_id=project_id,
                        left_person_id=id_b,
                        right_person_id=id_a,
                        total_score=0.80,
                        name_score=0.80,
                        decision=ERDecision.HITL_REVIEW,
                    )
                )
                await uow.commit()
    finally:
        # Deleting the project must cascade cleanly across deferred FKs too.
        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            await uow.session.execute(delete(ProjectModel).where(ProjectModel.id == project_id))
            await uow.commit()
