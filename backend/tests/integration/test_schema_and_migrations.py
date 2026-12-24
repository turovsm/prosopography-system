from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.domain.value_objects.common import DocumentStatus, ERDecision, UserRole
from app.infrastructure.db.models import (
    AffiliationModel,
    AuditLogModel,
    DocumentChunkModel,
    DocumentModel,
    ERCandidateModel,
    FactoidModel,
    InstitutionModel,
    PersonMergeEventModel,
    PersonModel,
    ProvenanceSpanModel,
    SchemaPresetModel,
    UserModel,
    WorkspaceModel,
)
from app.infrastructure.db.session import DatabaseSessionManager
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

EXPECTED_TABLES = frozenset(
    {
        "users",
        "schema_presets",
        "workspaces",
        "audit_logs",
        "documents",
        "document_chunks",
        "persons",
        "institutions",
        "affiliations",
        "factoids",
        "provenance_spans",
        "person_relations",
        "er_candidates",
        "person_merge_events",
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
async def test_workspace_composite_fk_blocks_cross_workspace_affiliation(
    db_manager: DatabaseSessionManager,
) -> None:
    owner_a_id = uuid4()
    owner_b_id = uuid4()
    ws_a_id = uuid4()
    ws_b_id = uuid4()
    person_a_id = uuid4()
    inst_b_id = uuid4()

    try:
        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            uow.session.add_all(
                [
                    UserModel(
                        id=owner_a_id,
                        email=f"a-{owner_a_id.hex[:8]}@example.com",
                        password_hash="hash",
                        full_name="Researcher A",
                        role=UserRole.FREE,
                    ),
                    UserModel(
                        id=owner_b_id,
                        email=f"b-{owner_b_id.hex[:8]}@example.com",
                        password_hash="hash",
                        full_name="Researcher B",
                        role=UserRole.PRO,
                    ),
                ]
            )
            await uow.session.flush()
            uow.session.add_all(
                [
                    WorkspaceModel(id=ws_a_id, owner_id=owner_a_id, slug="decembrists", name="A"),
                    WorkspaceModel(id=ws_b_id, owner_id=owner_b_id, slug="decembrists", name="B"),
                ]
            )
            await uow.session.flush()
            uow.session.add_all(
                [
                    PersonModel(
                        id=person_a_id,
                        workspace_id=ws_a_id,
                        surname="Иванов",
                        surname_normalized="иванов",
                        surname_phonetic="IFANAF",
                    ),
                    InstitutionModel(
                        id=inst_b_id,
                        workspace_id=ws_b_id,
                        name="Московский университет",
                        name_normalized="московский университет",
                        institution_type="university",
                    ),
                ]
            )
            await uow.commit()

        with pytest.raises(IntegrityError):
            async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
                uow.session.add(
                    AffiliationModel(
                        workspace_id=ws_a_id,
                        person_id=person_a_id,
                        institution_id=inst_b_id,
                        weight=1.0,
                    )
                )
                await uow.commit()
    finally:
        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            await uow.session.execute(
                delete(UserModel).where(UserModel.id.in_([owner_a_id, owner_b_id]))
            )
            await uow.commit()


@pytest.mark.asyncio
async def test_core_ids_reversible_merge_constraints_and_cascade_delete(
    db_manager: DatabaseSessionManager,
) -> None:
    user_id = uuid4()
    preset_id = uuid4()
    ws_id = uuid4()
    doc_id = uuid4()
    chunk_id = uuid4()
    factoid_id = uuid4()
    candidate_id = uuid4()
    id_a, id_b = sorted([uuid4(), uuid4()])

    try:
        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            uow.session.add(
                UserModel(
                    id=user_id,
                    email=f"owner-{user_id.hex[:8]}@example.com",
                    password_hash="hash",
                    full_name="Историк",
                    role=UserRole.ADMIN,
                )
            )
            await uow.session.flush()

            uow.session.add(
                SchemaPresetModel(
                    id=preset_id,
                    slug=f"decembrists-{preset_id.hex[:8]}",
                    name="Декабристы",
                    schema_definition_json={"attributes": ["estate", "rank"]},
                    created_by=user_id,
                )
            )
            await uow.session.flush()

            uow.session.add(
                WorkspaceModel(
                    id=ws_id,
                    owner_id=user_id,
                    preset_id=preset_id,
                    slug=f"ws-{ws_id.hex[:8]}",
                    name="Декабристы 1825",
                    schema_config_json={"custom_events": ["exile"]},
                )
            )
            await uow.session.flush()

            p1 = PersonModel(
                id=id_a,
                workspace_id=ws_id,
                surname="Волконский",
                surname_normalized="волконский",
                surname_phonetic="FALKANSKI",
                birth_year_min=1788,
                birth_year_max=1788,
                attributes_json={"estate": "дворянство"},
            )
            p2 = PersonModel(
                id=id_b,
                workspace_id=ws_id,
                surname="Трубецкой",
                surname_normalized="трубецкой",
                surname_phonetic="TRUPICKA",
            )
            doc = DocumentModel(
                id=doc_id,
                workspace_id=ws_id,
                title="Алфавит Боровкова",
                mime_type="text/plain",
                content_sha256="a" * 64,
                raw_text="Волконский родился в 1788 году.",
                char_count=31,
                status=DocumentStatus.COMPLETED,
                created_by=user_id,
            )
            uow.session.add_all([p1, p2, doc])
            await uow.session.flush()

            chunk = DocumentChunkModel(
                id=chunk_id,
                workspace_id=ws_id,
                document_id=doc_id,
                chunk_index=0,
                char_start=0,
                char_end=31,
                text="Волконский родился в 1788 году.",
            )
            factoid = FactoidModel(
                id=factoid_id,
                workspace_id=ws_id,
                document_id=doc_id,
                person_id=id_a,
                original_person_id=id_a,
                factoid_type="exile",
                summary="Родился в 1788 году",
                year_start=1788,
                year_end=1788,
                confidence=0.95,
            )
            candidate = ERCandidateModel(
                id=candidate_id,
                workspace_id=ws_id,
                left_person_id=id_a,
                right_person_id=id_b,
                total_score=0.72,
                name_score=0.72,
                decision=ERDecision.HITL_REVIEW,
            )
            uow.session.add_all([chunk, factoid, candidate])
            await uow.session.flush()

            uow.session.add_all(
                [
                    ProvenanceSpanModel(
                        workspace_id=ws_id,
                        factoid_id=factoid_id,
                        document_id=doc_id,
                        chunk_id=chunk_id,
                        quote_text="родился в 1788 году",
                        char_start=11,
                        char_end=30,
                        edit_distance=0,
                        similarity=1.0,
                    ),
                    PersonMergeEventModel(
                        workspace_id=ws_id,
                        source_person_id=id_b,
                        target_person_id=id_a,
                        candidate_id=candidate_id,
                        reassigned_refs_json={"factoids": []},
                        performed_by=user_id,
                    ),
                    AuditLogModel(
                        actor_user_id=user_id,
                        workspace_id=ws_id,
                        action="person.merged",
                        target_type="person",
                        target_id=id_a,
                    ),
                ]
            )
            await uow.commit()

        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            rows = (
                await uow.session.scalars(
                    select(PersonModel).where(PersonModel.workspace_id == ws_id)
                )
            ).all()
            assert len(rows) == 2
            assert all(row.core_id > 0 for row in rows)
            assert rows[0].core_id != rows[1].core_id

        with pytest.raises(IntegrityError):
            async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
                uow.session.add(
                    ERCandidateModel(
                        workspace_id=ws_id,
                        left_person_id=id_b,
                        right_person_id=id_a,
                        total_score=0.80,
                        name_score=0.80,
                        decision=ERDecision.HITL_REVIEW,
                    )
                )
                await uow.commit()
    finally:
        async with SqlAlchemyUnitOfWork(db_manager.sessionmaker) as uow:
            await uow.session.execute(delete(WorkspaceModel).where(WorkspaceModel.id == ws_id))
            await uow.session.execute(
                delete(SchemaPresetModel).where(SchemaPresetModel.id == preset_id)
            )
            await uow.session.execute(
                delete(AuditLogModel).where(AuditLogModel.actor_user_id == user_id)
            )
            await uow.session.execute(delete(UserModel).where(UserModel.id == user_id))
            await uow.commit()
