from collections.abc import AsyncIterator, Mapping
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select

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
from tests.integration.helpers import cleanup_workspace_and_user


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
                content=raw_text.encode(),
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
                    person_patronymic="Григорьевич",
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
                    person_patronymic="Григорьевич",
                    year_start=1826,
                    year_end=1826,
                    confidence=0.95,
                ),
            ),
            relations=(
                ExtractedRelation(
                    source_surname="Пестель",
                    source_given_name="Павел",
                    source_patronymic="Иванович",
                    target_surname="Волконский",
                    target_given_name="Сергей",
                    target_patronymic="Григорьевич",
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
        assert summary.factoids_created == 2  # 1 exile factoid + 1 social_tie relation factoid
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
            assert len(factoids) == 2
            exile_factoid = next(f for f in factoids if f.factoid_type == "exile")
            assert exile_factoid.person_id is not None
            assert exile_factoid.original_person_id == exile_factoid.person_id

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
            assert relations[0].factoid_id is not None

        # 3. Reprocessing with 0 relations cleans up old relations and reuses persons under quota=2
        reprocess_uc = ProcessDocumentExtractionUseCase(
            uow_factory=live_container.create_uow,
            llm_extractor=_StubLLMExtractor(
                ChunkExtractionResult(
                    persons=stub_result.persons,
                    factoids=stub_result.factoids,
                    relations=(),
                )
            ),
            text_processor=live_container.cpp_text_processor,
            free_max_persons=2,
            pro_max_persons=100,
            max_quote_chars=live_container.settings.cpp.max_quote_chars,
            max_quotes_per_batch=live_container.settings.cpp.max_quotes_per_batch,
        )
        reprocessed = await reprocess_uc.execute(
            workspace_id=ws_id,
            document_id=doc_id,
            reprocess=True,
        )
        assert reprocessed.persons_created == 0
        assert reprocessed.relations_created == 0

        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            remaining_relations = (
                await uow.session.scalars(
                    select(PersonRelationModel).where(PersonRelationModel.workspace_id == ws_id)
                )
            ).all()
            assert len(remaining_relations) == 0

        # 4. Deterministic CSV tabular import with embedded CRLF (adds 1 more person -> total 3)
        csv_bytes = (
            "ФИО,год_рождения,полк,должность,сословие,крестьяне,событие\n"
            '"Трубецкой Сергей Петрович",1790,"Преображенский полк",полковник,князь,800,'
            '"Участник кампании\r\n1812 года"\n'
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

        # 5. Person quota enforcement rejects a new document when limit (3) is already reached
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
        await cleanup_workspace_and_user(
            live_container.db_manager.sessionmaker,
            workspace_id=ws_id,
            user_id=user_id,
        )


@pytest.mark.asyncio
async def test_distinct_patronymics_conflicting_given_names_metadata_merge_and_quote_budget(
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
                    email=f"identity-{suffix}@example.com",
                    password_hash="hash",
                    full_name="Историк",
                    role=UserRole.PRO,
                )
            )
            await uow.session.flush()
            uow.session.add(
                WorkspaceModel(
                    id=ws_id,
                    owner_id=user_id,
                    slug=f"ws-id-{suffix}",
                    name="Идентичность",
                    schema_config_json={"attributes": ["estate"]},
                )
            )
            await uow.commit()

        raw_text = (
            "Иванов Иван Иванович служил в полку. "
            "Иванов Иван Петрович (1792) из дворянства. "
            "Иванов Пётр учился в университете."
        )
        upload_uc = live_container.build_upload_document_use_case()
        uploaded = await upload_uc.execute(
            UploadDocumentInput(
                workspace_id=ws_id,
                actor_user_id=user_id,
                filename="identities.txt",
                mime_type="text/plain",
                content=raw_text.encode(),
            )
        )
        doc_id = uploaded.document.id

        stub_result = ChunkExtractionResult(
            persons=(
                ExtractedPerson(surname="Иванов", given_name="Иван", patronymic="Иванович"),
                ExtractedPerson(surname="Иванов", given_name="Иван", patronymic="Петрович"),
                # Repeated occurrence adds birth year + custom attribute to Иван Петрович
                ExtractedPerson(
                    surname="Иванов",
                    given_name="Иван",
                    patronymic="Петрович",
                    birth_year_min=1792,
                    birth_year_max=1792,
                    attributes={"estate": "дворянство"},
                ),
            ),
            affiliations=(
                # Conflicting given_name ("Пётр") must create a new person, not attach to Иван
                ExtractedAffiliation(
                    person_surname="Иванов",
                    person_given_name="Пётр",
                    institution_name="Московский университет",
                ),
            ),
            factoids=(
                # Quote longer than max_quote_chars=15 must stay unanchored
                ExtractedFactoid(
                    factoid_type="career",
                    summary="Длинная цитата сверх лимита",
                    quote="Иванов Иван Иванович служил в полку.",
                    person_surname="Иванов",
                    person_given_name="Иван",
                    person_patronymic="Иванович",
                ),
            ),
        )

        extract_uc = ProcessDocumentExtractionUseCase(
            uow_factory=live_container.create_uow,
            llm_extractor=_StubLLMExtractor(stub_result),
            text_processor=live_container.cpp_text_processor,
            free_max_persons=10,
            pro_max_persons=100,
            max_quote_chars=15,
            max_quotes_per_batch=10,
        )
        summary = await extract_uc.execute(workspace_id=ws_id, document_id=doc_id)

        assert summary.persons_created == 3
        assert summary.affiliations_created == 1
        assert summary.factoids_created == 1
        assert summary.provenance_spans_created == 0  # Over-budget quote left unanchored

        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            persons = (
                await uow.session.scalars(
                    select(PersonModel).where(PersonModel.workspace_id == ws_id)
                )
            ).all()
            by_name = {(p.surname, p.given_name, p.patronymic): p for p in persons}
            assert ("Иванов", "Иван", "Иванович") in by_name
            assert ("Иванов", "Иван", "Петрович") in by_name
            assert ("Иванов", "Пётр", "") in by_name

            petrovich = by_name[("Иванов", "Иван", "Петрович")]
            assert petrovich.birth_year_min == 1792
            assert petrovich.attributes_json == {"estate": "дворянство"}
    finally:
        await cleanup_workspace_and_user(
            live_container.db_manager.sessionmaker,
            workspace_id=ws_id,
            user_id=user_id,
        )


@pytest.mark.asyncio
async def test_failed_reprocess_retry_replaces_affiliations_and_seeds_relation_targets(
    live_container: AppContainer,
) -> None:
    user_id = uuid4()
    ws_id = uuid4()
    suffix = uuid4().hex[:8]

    class _FailingLLMExtractor:
        async def extract_chunk(
            self,
            chunk_text: str,
            *,
            schema_config: Mapping[str, Any],
            overrides: LLMOverrideConfig | None = None,
        ) -> ChunkExtractionResult:
            _ = (chunk_text, schema_config, overrides)
            raise RuntimeError("transient provider crash")

    try:
        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            uow.session.add(
                UserModel(
                    id=user_id,
                    email=f"reproc-{suffix}@example.com",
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
                    slug=f"ws-reproc-{suffix}",
                    name="Переобработка",
                )
            )
            await uow.commit()

        raw_text = "Пестель был соратником Волконского и служил в Вятском полку."
        upload_uc = live_container.build_upload_document_use_case()
        uploaded = await upload_uc.execute(
            UploadDocumentInput(
                workspace_id=ws_id,
                actor_user_id=user_id,
                filename="relations.txt",
                mime_type="text/plain",
                content=raw_text.encode(),
            )
        )
        doc_id = uploaded.document.id

        # 1. Initial extraction: relation-only target (Волконский) + affiliation (Пестель)
        initial_result = ChunkExtractionResult(
            affiliations=(
                ExtractedAffiliation(
                    person_surname="Пестель",
                    institution_name="Вятский полк",
                    role_title="полковник",
                ),
            ),
            relations=(
                ExtractedRelation(
                    source_surname="Пестель",
                    target_surname="Волконский",
                    relation_type="co_member",
                ),
            ),
        )
        uc_initial = ProcessDocumentExtractionUseCase(
            uow_factory=live_container.create_uow,
            llm_extractor=_StubLLMExtractor(initial_result),
            text_processor=live_container.cpp_text_processor,
            free_max_persons=2,
            pro_max_persons=100,
            max_quote_chars=1000,
            max_quotes_per_batch=10,
        )
        first = await uc_initial.execute(workspace_id=ws_id, document_id=doc_id)
        assert first.persons_created == 2
        assert first.affiliations_created == 1
        assert first.relations_created == 1

        # 2. Failed reprocess leaves document FAILED while retaining previous records
        uc_fail = ProcessDocumentExtractionUseCase(
            uow_factory=live_container.create_uow,
            llm_extractor=_FailingLLMExtractor(),
            text_processor=live_container.cpp_text_processor,
            free_max_persons=2,
            pro_max_persons=100,
            max_quote_chars=1000,
            max_quotes_per_batch=10,
        )
        with pytest.raises(RuntimeError):
            await uc_fail.execute(workspace_id=ws_id, document_id=doc_id, reprocess=True)

        # 3. Ordinary retry (reprocess=False) under tight quota=2 must:
        #    - seed both Пестель and relation-target Волконский (0 new persons created)
        #    - replace old affiliations (no duplicates; removed affiliation is gone)
        retry_result = ChunkExtractionResult(
            relations=(
                ExtractedRelation(
                    source_surname="Пестель",
                    target_surname="Волконский",
                    relation_type="co_member",
                ),
            ),
        )
        uc_retry = ProcessDocumentExtractionUseCase(
            uow_factory=live_container.create_uow,
            llm_extractor=_StubLLMExtractor(retry_result),
            text_processor=live_container.cpp_text_processor,
            free_max_persons=2,
            pro_max_persons=100,
            max_quote_chars=1000,
            max_quotes_per_batch=10,
        )
        retried = await uc_retry.execute(workspace_id=ws_id, document_id=doc_id, reprocess=False)
        assert retried.status is DocumentStatus.COMPLETED
        assert retried.persons_created == 0
        assert retried.affiliations_created == 0
        assert retried.relations_created == 1

        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            affs = (
                await uow.session.scalars(
                    select(AffiliationModel).where(AffiliationModel.workspace_id == ws_id)
                )
            ).all()
            assert len(affs) == 0

            rels = (
                await uow.session.scalars(
                    select(PersonRelationModel).where(PersonRelationModel.workspace_id == ws_id)
                )
            ).all()
            assert len(rels) == 1
    finally:
        await cleanup_workspace_and_user(
            live_container.db_manager.sessionmaker,
            workspace_id=ws_id,
            user_id=user_id,
        )
