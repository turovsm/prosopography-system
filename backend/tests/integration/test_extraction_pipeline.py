from collections.abc import AsyncIterator, Mapping
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.application.dto.documents import UploadDocumentInput
from app.application.dto.extraction import ImportTabularDocumentInput
from app.application.use_cases.extraction import (
    ImportTabularDocumentUseCase,
    ProcessDocumentExtractionUseCase,
)
from app.core.config import get_settings
from app.core.container import AppContainer
from app.domain.exceptions import ForbiddenError
from app.domain.ports.llm import (
    ChunkExtractionResult,
    ExtractedAffiliation,
    ExtractedFactoid,
    ExtractedInstitution,
    ExtractedPerson,
    ExtractedRelation,
    LLMOverrideConfig,
)
from app.domain.services.chunking import ChunkingConfig
from app.domain.value_objects.common import ChunkingStrategy, DocumentStatus, UserRole
from app.infrastructure.db.models import (
    AffiliationModel,
    DocumentModel,
    FactoidModel,
    InstitutionModel,
    PersonModel,
    PersonRelationModel,
    ProvenanceSpanModel,
    UserModel,
    WorkspaceModel,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork


class _StubLLMExtractor:
    def __init__(self, result: ChunkExtractionResult) -> None:
        self._result = result

    async def extract_chunk(
        self,
        chunk_text: str,
        *,
        schema_config: Mapping[str, Any],
        overrides: LLMOverrideConfig | None = None,
    ) -> ChunkExtractionResult:
        _ = (chunk_text, schema_config, overrides)
        return self._result


@pytest_asyncio.fixture
async def live_container() -> AsyncIterator[AppContainer]:
    settings = get_settings()
    container = AppContainer(settings)
    await container.startup()
    try:
        yield container
    finally:
        await container.shutdown()


@pytest.mark.asyncio
async def test_llm_extraction_sellers_provenance_quota_and_tabular_import(
    live_container: AppContainer,
) -> None:
    user_id = uuid4()
    ws_id = uuid4()
    suffix = uuid4().hex[:8]

    try:
        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            uow.session.add(
                UserModel(
                    id=user_id,
                    email=f"extract-{suffix}@example.com",
                    password_hash="hash",
                    full_name="Историк",
                    role=UserRole.FREE,
                )
            )
            await uow.session.flush()
            uow.session.add(
                WorkspaceModel(
                    id=ws_id,
                    owner_id=user_id,
                    slug=f"ws-extract-{suffix}",
                    name="Декабристы",
                    schema_config_json={
                        "attributes": ["estate", {"name": "serfs", "type": "integer"}],
                        "custom_events": ["exile"],
                    },
                )
            )
            await uow.commit()

        # 1. Upload a Russian biographical text document
        raw_text = (
            "Волконскій Сергѣй Григорьевичъ (1788–1865) — генералъ-майоръ, "
            "членъ Южнаго общества, сосланъ на каторгу въ Сибирь въ 1826 году.\n\n"
            "Пестель Павелъ Ивановичъ (1793–1826) — полковникъ, соратникъ Волконскаго."
        )
        upload_uc = live_container.build_upload_document_use_case()
        uploaded = await upload_uc.execute(
            UploadDocumentInput(
                workspace_id=ws_id,
                actor_user_id=user_id,
                filename="borovkov.txt",
                mime_type="text/plain",
                content=raw_text.encode("utf-8"),
                title="Алфавит Боровкова",
                chunking_strategy=ChunkingStrategy.PARAGRAPH,
            )
        )
        doc_id = uploaded.document.id

        # 2. Run extraction with stubbed LLM + real C++20 Sellers quote matcher
        stub_result = ChunkExtractionResult(
            persons=(
                ExtractedPerson(
                    surname="Волконский",
                    given_name="Сергей",
                    patronymic="Григорьевич",
                    birth_year_min=1788,
                    birth_year_max=1788,
                    death_year_min=1865,
                    death_year_max=1865,
                    attributes={"estate": "дворянство"},
                ),
                ExtractedPerson(
                    surname="Пестель",
                    given_name="Павел",
                    patronymic="Иванович",
                    birth_year_min=1793,
                    birth_year_max=1793,
                    death_year_min=1826,
                    death_year_max=1826,
                ),
            ),
            institutions=(
                ExtractedInstitution(
                    name="Южное общество",
                    institution_type="society",
                    location="Тульчин",
                ),
            ),
            affiliations=(
                ExtractedAffiliation(
                    person_surname="Волконский",
                    person_given_name="Сергей",
                    institution_name="Южное общество",
                    role_title="член",
                    start_year=1820,
                    end_year=1825,
                ),
            ),
            factoids=(
                ExtractedFactoid(
                    factoid_type="exile",
                    summary="Сослан на каторгу в Сибирь",
                    quote="сослан на каторгу в Сибирь в 1826 году",
                    person_surname="Волконский",
                    person_given_name="Сергей",
                    year_start=1826,
                    year_end=1826,
                    confidence=0.95,
                ),
            ),
            relations=(
                ExtractedRelation(
                    source_surname="Пестель",
                    source_given_name="Павел",
                    target_surname="Волконский",
                    target_given_name="Сергей",
                    relation_type="co_member",
                    quote="соратник Волконского",
                    weight=1.0,
                ),
            ),
        )

        extract_uc = ProcessDocumentExtractionUseCase(
            uow_factory=live_container.create_uow,
            llm_extractor=_StubLLMExtractor(stub_result),
            text_processor=live_container.cpp_text_processor,
            free_max_persons=10,
            pro_max_persons=100,
            max_quote_chars=live_container.settings.cpp.max_quote_chars,
            max_quotes_per_batch=live_container.settings.cpp.max_quotes_per_batch,
        )
        summary = await extract_uc.execute(workspace_id=ws_id, document_id=doc_id)

        assert summary.status is DocumentStatus.COMPLETED
        assert summary.persons_created == 2
        assert summary.institutions_linked == 1
        assert summary.affiliations_created == 1
        assert summary.factoids_created == 1
        assert summary.provenance_spans_created == 1
        assert summary.relations_created == 1

        # Verify persisted rows & exact Sellers provenance span coordinates in PostgreSQL
        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            persons = (
                await uow.session.scalars(
                    select(PersonModel).where(PersonModel.workspace_id == ws_id)
                )
            ).all()
            assert len(persons) == 2

            institutions = (
                await uow.session.scalars(
                    select(InstitutionModel).where(InstitutionModel.workspace_id == ws_id)
                )
            ).all()
            assert len(institutions) == 1

            affiliations = (
                await uow.session.scalars(
                    select(AffiliationModel).where(AffiliationModel.workspace_id == ws_id)
                )
            ).all()
            assert len(affiliations) == 1

            factoids = (
                await uow.session.scalars(
                    select(FactoidModel).where(FactoidModel.workspace_id == ws_id)
                )
            ).all()
            assert len(factoids) == 1
            assert factoids[0].person_id is not None
            assert factoids[0].original_person_id == factoids[0].person_id

            spans = (
                await uow.session.scalars(
                    select(ProvenanceSpanModel).where(ProvenanceSpanModel.workspace_id == ws_id)
                )
            ).all()
            assert len(spans) == 1
            anchored_slice = raw_text[spans[0].char_start : spans[0].char_end]
            assert "1826" in anchored_slice
            assert spans[0].similarity >= 0.75

            relations = (
                await uow.session.scalars(
                    select(PersonRelationModel).where(PersonRelationModel.workspace_id == ws_id)
                )
            ).all()
            assert len(relations) == 1

        # 3. Deterministic CSV tabular import (adds 1 more person -> total 3)
        csv_bytes = (
            "ФИО,год_рождения,полк,должность,сословие,крестьяне\n"
            "Трубецкой Сергей Петрович,1790,Преображенский полк,полковник,князь,800\n"
        ).encode()

        tabular_uc = ImportTabularDocumentUseCase(
            uow_factory=live_container.create_uow,
            parser=live_container.document_parser,
            text_processor=live_container.cpp_text_processor,
            max_upload_bytes=5 * 1024 * 1024,
            chunking_config=ChunkingConfig(
                chunk_size_chars=1800,
                chunk_overlap_chars=200,
                auto_min_paragraphs=3,
                auto_max_median_paragraph_chars=1200,
                auto_entry_header_min_ratio=0.35,
            ),
            free_max_persons=10,
            pro_max_persons=100,
        )
        tabular_res = await tabular_uc.execute(
            ImportTabularDocumentInput(
                workspace_id=ws_id,
                actor_user_id=user_id,
                filename="roster.csv",
                mime_type="text/csv",
                content=csv_bytes,
                title="Список офицеров",
            )
        )
        assert tabular_res.tabular_row_count == 1
        assert tabular_res.extraction.persons_created == 1
        assert tabular_res.extraction.provenance_spans_created == 1

        # 4. Person quota enforcement rejects a new document when limit (3) is already reached
        over_quota_csv = "surname,birth_year\nРылеев,1795\n".encode()
        tight_tabular_uc = ImportTabularDocumentUseCase(
            uow_factory=live_container.create_uow,
            parser=live_container.document_parser,
            text_processor=live_container.cpp_text_processor,
            max_upload_bytes=5 * 1024 * 1024,
            chunking_config=ChunkingConfig(
                chunk_size_chars=1800,
                chunk_overlap_chars=200,
                auto_min_paragraphs=3,
                auto_max_median_paragraph_chars=1200,
                auto_entry_header_min_ratio=0.35,
            ),
            free_max_persons=3,
            pro_max_persons=100,
        )
        with pytest.raises(ForbiddenError) as quota_exc:
            await tight_tabular_uc.execute(
                ImportTabularDocumentInput(
                    workspace_id=ws_id,
                    actor_user_id=user_id,
                    filename="over_quota.csv",
                    mime_type="text/csv",
                    content=over_quota_csv,
                )
            )
        assert quota_exc.value.code == "person_quota_exceeded"

        # Verify rolled-back over-quota document was not persisted
        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            docs = (
                await uow.session.scalars(
                    select(DocumentModel).where(DocumentModel.workspace_id == ws_id)
                )
            ).all()
            assert len(docs) == 2
    finally:
        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            await uow.session.execute(delete(WorkspaceModel).where(WorkspaceModel.id == ws_id))
            await uow.session.execute(delete(UserModel).where(UserModel.id == user_id))
            await uow.commit()
