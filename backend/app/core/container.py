from app.application.use_cases.auth import (
    GetCurrentUserUseCase,
    ListAuditLogsAdminUseCase,
    ListUsersAdminUseCase,
    LoginUserUseCase,
    RefreshTokenUseCase,
    RegisterUserUseCase,
    UpdateUserAdminUseCase,
)
from app.application.use_cases.documents import (
    DeleteWorkspaceDocumentUseCase,
    GetWorkspaceDocumentUseCase,
    ListWorkspaceDocumentsUseCase,
    UploadDocumentUseCase,
)
from app.application.use_cases.er import (
    ApproveERCandidateUseCase,
    GetERCandidateDetailUseCase,
    ListERCandidatesUseCase,
    ListMergeEventsUseCase,
    MergePersonsUseCase,
    RejectERCandidateUseCase,
    RevertPersonMergeUseCase,
    RunEntityResolutionUseCase,
)
from app.application.use_cases.extraction import (
    EnqueueDocumentExtractionUseCase,
    GetQueueStatsAdminUseCase,
    ImportTabularDocumentUseCase,
    ProcessDocumentExtractionUseCase,
)
from app.application.use_cases.health import HealthCheckUseCase
from app.application.use_cases.prosopography import (
    CreateAffiliationUseCase,
    CreateFactoidUseCase,
    CreateInstitutionUseCase,
    CreatePersonUseCase,
    CreateRelationUseCase,
    DeleteAffiliationUseCase,
    DeleteFactoidUseCase,
    DeleteInstitutionUseCase,
    DeletePersonUseCase,
    DeleteRelationUseCase,
    GetDocumentProvenanceUseCase,
    GetFactoidDetailUseCase,
    GetInstitutionDetailUseCase,
    GetPersonDetailUseCase,
    ListAffiliationsUseCase,
    ListFactoidsUseCase,
    ListInstitutionsUseCase,
    ListPersonsUseCase,
    ListRelationsUseCase,
    UpdateAffiliationUseCase,
    UpdateFactoidUseCase,
    UpdateInstitutionUseCase,
    UpdatePersonUseCase,
    UpdateRelationUseCase,
)
from app.application.use_cases.workspaces import (
    AuthorizeWorkspaceAccessUseCase,
    CreateSchemaPresetUseCase,
    CreateWorkspaceUseCase,
    DeleteSchemaPresetUseCase,
    DeleteWorkspaceUseCase,
    ListSchemaPresetsUseCase,
    ListUserWorkspacesUseCase,
    UpdateSchemaPresetUseCase,
    UpdateWorkspaceUseCase,
)
from app.core.config import Settings
from app.domain.ports.compute import EntityResolutionPort, ERRunConfig
from app.domain.ports.health import HealthProbePort
from app.domain.ports.messaging import TaskQueuePort
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.services.chunking import ChunkingConfig
from app.infrastructure.cache.redis import RedisClientManager, RedisHealthProbe
from app.infrastructure.db.health import PostgresHealthProbe
from app.infrastructure.db.session import DatabaseSessionManager
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.messaging.celery_app import create_celery_app
from app.infrastructure.messaging.queue_adapter import CeleryTaskQueueAdapter
from app.infrastructure.parsers.document_parsers import CompositeDocumentParser
from app.infrastructure.security.jwt import JwtTokenProvider
from app.infrastructure.security.password import Argon2PasswordHasher
from app.integrations.cpp_core.er_adapter import CppEntityResolutionAdapter
from app.integrations.cpp_core.health import CppCoreHealthProbe
from app.integrations.cpp_core.text_adapter import CppTextProcessorAdapter
from app.integrations.llm.client import UniversalLLMExtractor


class AppContainer:
    """Application composition root wiring infrastructure and integrations into use cases."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db_manager = DatabaseSessionManager(settings.db)
        self.redis_manager = RedisClientManager(settings.redis)
        self.password_hasher = Argon2PasswordHasher(settings.security)
        self.token_provider = JwtTokenProvider(settings.security)
        self._health_probes: tuple[HealthProbePort, ...] = (
            PostgresHealthProbe(self.db_manager, settings.db),
            RedisHealthProbe(self.redis_manager, settings.redis),
            CppCoreHealthProbe(),
        )
        self.document_parser = CompositeDocumentParser(
            allowed_mime_types=set(settings.ingestion.allowed_mime_types),
            max_tabular_rows=settings.ingestion.max_tabular_rows,
            max_tabular_cells=settings.ingestion.max_tabular_cells,
            max_archive_uncompressed_bytes=settings.ingestion.max_archive_uncompressed_mb
            * 1024
            * 1024,
            max_archive_entry_bytes=settings.ingestion.max_archive_entry_mb * 1024 * 1024,
        )
        self.cpp_text_processor = CppTextProcessorAdapter(settings.cpp)
        self.cpp_entity_resolution: EntityResolutionPort = CppEntityResolutionAdapter(settings.cpp)
        self.llm_extractor = UniversalLLMExtractor(settings.llm)
        self.task_queue: TaskQueuePort = CeleryTaskQueueAdapter(
            celery_settings=settings.celery,
            redis_settings=settings.redis,
            celery_app=create_celery_app(settings),
        )

    async def startup(self) -> None:
        self.db_manager.init()
        self.redis_manager.init()
        self.llm_extractor.init()
        if isinstance(self.task_queue, CeleryTaskQueueAdapter):
            self.task_queue.init()

    async def shutdown(self) -> None:
        if isinstance(self.task_queue, CeleryTaskQueueAdapter):
            await self.task_queue.close()
        await self.llm_extractor.close()
        await self.redis_manager.close()
        await self.db_manager.close()

    def create_uow(self) -> UnitOfWorkPort:
        return SqlAlchemyUnitOfWork(self.db_manager.sessionmaker)

    def _build_chunking_config(self) -> ChunkingConfig:
        ing = self.settings.ingestion
        effective_chunk_size = min(ing.chunk_size_chars, self.settings.cpp.max_chunk_chars)
        if effective_chunk_size < ing.chunk_size_chars:
            scaled_overlap = (
                ing.chunk_overlap_chars * effective_chunk_size
            ) // ing.chunk_size_chars
            effective_overlap = min(scaled_overlap, effective_chunk_size // 2)
        else:
            effective_overlap = ing.chunk_overlap_chars
        return ChunkingConfig(
            chunk_size_chars=effective_chunk_size,
            chunk_overlap_chars=effective_overlap,
            auto_min_paragraphs=ing.auto_min_paragraphs,
            auto_max_median_paragraph_chars=ing.auto_max_median_paragraph_chars,
            auto_entry_header_min_ratio=ing.auto_entry_header_min_ratio,
        )

    def build_health_check_use_case(self) -> HealthCheckUseCase:
        return HealthCheckUseCase(
            probes=self._health_probes,
            app_version=self.settings.app.version,
        )

    def build_register_user_use_case(self) -> RegisterUserUseCase:
        return RegisterUserUseCase(
            uow_factory=self.create_uow,
            password_hasher=self.password_hasher,
            password_min_length=self.settings.security.password_min_length,
        )

    def build_login_user_use_case(self) -> LoginUserUseCase:
        return LoginUserUseCase(
            uow_factory=self.create_uow,
            password_hasher=self.password_hasher,
            token_provider=self.token_provider,
        )

    def build_refresh_token_use_case(self) -> RefreshTokenUseCase:
        return RefreshTokenUseCase(
            uow_factory=self.create_uow,
            token_provider=self.token_provider,
        )

    def build_get_current_user_use_case(self) -> GetCurrentUserUseCase:
        return GetCurrentUserUseCase(
            uow_factory=self.create_uow,
            token_provider=self.token_provider,
        )

    def build_list_users_admin_use_case(self) -> ListUsersAdminUseCase:
        return ListUsersAdminUseCase(uow_factory=self.create_uow)

    def build_update_user_admin_use_case(self) -> UpdateUserAdminUseCase:
        return UpdateUserAdminUseCase(uow_factory=self.create_uow)

    def build_list_audit_logs_admin_use_case(self) -> ListAuditLogsAdminUseCase:
        return ListAuditLogsAdminUseCase(uow_factory=self.create_uow)

    def build_get_queue_stats_admin_use_case(self) -> GetQueueStatsAdminUseCase:
        return GetQueueStatsAdminUseCase(task_queue=self.task_queue)

    def build_authorize_workspace_access_use_case(self) -> AuthorizeWorkspaceAccessUseCase:
        return AuthorizeWorkspaceAccessUseCase(uow_factory=self.create_uow)

    def build_create_workspace_use_case(self) -> CreateWorkspaceUseCase:
        return CreateWorkspaceUseCase(
            uow_factory=self.create_uow,
            free_max_workspaces=self.settings.quota.free_max_workspaces,
            pro_max_workspaces=self.settings.quota.pro_max_workspaces,
        )

    def build_list_user_workspaces_use_case(self) -> ListUserWorkspacesUseCase:
        return ListUserWorkspacesUseCase(uow_factory=self.create_uow)

    def build_update_workspace_use_case(self) -> UpdateWorkspaceUseCase:
        return UpdateWorkspaceUseCase(uow_factory=self.create_uow)

    def build_delete_workspace_use_case(self) -> DeleteWorkspaceUseCase:
        return DeleteWorkspaceUseCase(uow_factory=self.create_uow)

    def build_list_schema_presets_use_case(self) -> ListSchemaPresetsUseCase:
        return ListSchemaPresetsUseCase(uow_factory=self.create_uow)

    def build_create_schema_preset_use_case(self) -> CreateSchemaPresetUseCase:
        return CreateSchemaPresetUseCase(uow_factory=self.create_uow)

    def build_update_schema_preset_use_case(self) -> UpdateSchemaPresetUseCase:
        return UpdateSchemaPresetUseCase(uow_factory=self.create_uow)

    def build_delete_schema_preset_use_case(self) -> DeleteSchemaPresetUseCase:
        return DeleteSchemaPresetUseCase(uow_factory=self.create_uow)

    def build_upload_document_use_case(self) -> UploadDocumentUseCase:
        return UploadDocumentUseCase(
            uow_factory=self.create_uow,
            parser=self.document_parser,
            max_upload_bytes=self.settings.ingestion.max_upload_size_mb * 1024 * 1024,
            chunking_config=self._build_chunking_config(),
        )

    def build_list_workspace_documents_use_case(self) -> ListWorkspaceDocumentsUseCase:
        return ListWorkspaceDocumentsUseCase(uow_factory=self.create_uow)

    def build_get_workspace_document_use_case(self) -> GetWorkspaceDocumentUseCase:
        return GetWorkspaceDocumentUseCase(uow_factory=self.create_uow)

    def build_delete_workspace_document_use_case(self) -> DeleteWorkspaceDocumentUseCase:
        return DeleteWorkspaceDocumentUseCase(uow_factory=self.create_uow)

    def build_process_document_extraction_use_case(self) -> ProcessDocumentExtractionUseCase:
        soft_limit = self.settings.celery.task_soft_time_limit_seconds
        extraction_timeout = float(max(1, soft_limit - 15))
        return ProcessDocumentExtractionUseCase(
            uow_factory=self.create_uow,
            llm_extractor=self.llm_extractor,
            text_processor=self.cpp_text_processor,
            free_max_persons=self.settings.quota.free_max_persons_per_workspace,
            pro_max_persons=self.settings.quota.pro_max_persons_per_workspace,
            max_quote_chars=self.settings.cpp.max_quote_chars,
            max_quotes_per_batch=self.settings.cpp.max_quotes_per_batch,
            claim_stale_seconds=self.settings.celery.task_time_limit_seconds,
            extraction_timeout_seconds=extraction_timeout,
        )

    def build_import_tabular_document_use_case(self) -> ImportTabularDocumentUseCase:
        return ImportTabularDocumentUseCase(
            uow_factory=self.create_uow,
            parser=self.document_parser,
            text_processor=self.cpp_text_processor,
            max_upload_bytes=self.settings.ingestion.max_upload_size_mb * 1024 * 1024,
            chunking_config=self._build_chunking_config(),
            free_max_persons=self.settings.quota.free_max_persons_per_workspace,
            pro_max_persons=self.settings.quota.pro_max_persons_per_workspace,
        )

    def build_enqueue_document_extraction_use_case(self) -> EnqueueDocumentExtractionUseCase:
        return EnqueueDocumentExtractionUseCase(
            uow_factory=self.create_uow,
            task_queue=self.task_queue,
        )

    def build_list_persons_use_case(self) -> ListPersonsUseCase:
        return ListPersonsUseCase(
            uow_factory=self.create_uow,
            text_processor=self.cpp_text_processor,
        )

    def build_get_person_detail_use_case(self) -> GetPersonDetailUseCase:
        return GetPersonDetailUseCase(uow_factory=self.create_uow)

    def build_create_person_use_case(self) -> CreatePersonUseCase:
        return CreatePersonUseCase(
            uow_factory=self.create_uow,
            text_processor=self.cpp_text_processor,
            free_max_persons=self.settings.quota.free_max_persons_per_workspace,
            pro_max_persons=self.settings.quota.pro_max_persons_per_workspace,
        )

    def build_update_person_use_case(self) -> UpdatePersonUseCase:
        return UpdatePersonUseCase(
            uow_factory=self.create_uow,
            text_processor=self.cpp_text_processor,
        )

    def build_delete_person_use_case(self) -> DeletePersonUseCase:
        return DeletePersonUseCase(uow_factory=self.create_uow)

    def build_list_institutions_use_case(self) -> ListInstitutionsUseCase:
        return ListInstitutionsUseCase(
            uow_factory=self.create_uow,
            text_processor=self.cpp_text_processor,
        )

    def build_get_institution_detail_use_case(self) -> GetInstitutionDetailUseCase:
        return GetInstitutionDetailUseCase(uow_factory=self.create_uow)

    def build_create_institution_use_case(self) -> CreateInstitutionUseCase:
        return CreateInstitutionUseCase(
            uow_factory=self.create_uow,
            text_processor=self.cpp_text_processor,
        )

    def build_update_institution_use_case(self) -> UpdateInstitutionUseCase:
        return UpdateInstitutionUseCase(
            uow_factory=self.create_uow,
            text_processor=self.cpp_text_processor,
        )

    def build_delete_institution_use_case(self) -> DeleteInstitutionUseCase:
        return DeleteInstitutionUseCase(uow_factory=self.create_uow)

    def build_list_affiliations_use_case(self) -> ListAffiliationsUseCase:
        return ListAffiliationsUseCase(uow_factory=self.create_uow)

    def build_create_affiliation_use_case(self) -> CreateAffiliationUseCase:
        return CreateAffiliationUseCase(uow_factory=self.create_uow)

    def build_update_affiliation_use_case(self) -> UpdateAffiliationUseCase:
        return UpdateAffiliationUseCase(uow_factory=self.create_uow)

    def build_delete_affiliation_use_case(self) -> DeleteAffiliationUseCase:
        return DeleteAffiliationUseCase(uow_factory=self.create_uow)

    def build_list_factoids_use_case(self) -> ListFactoidsUseCase:
        return ListFactoidsUseCase(uow_factory=self.create_uow)

    def build_get_factoid_detail_use_case(self) -> GetFactoidDetailUseCase:
        return GetFactoidDetailUseCase(uow_factory=self.create_uow)

    def build_create_factoid_use_case(self) -> CreateFactoidUseCase:
        return CreateFactoidUseCase(uow_factory=self.create_uow)

    def build_update_factoid_use_case(self) -> UpdateFactoidUseCase:
        return UpdateFactoidUseCase(uow_factory=self.create_uow)

    def build_delete_factoid_use_case(self) -> DeleteFactoidUseCase:
        return DeleteFactoidUseCase(uow_factory=self.create_uow)

    def build_list_relations_use_case(self) -> ListRelationsUseCase:
        return ListRelationsUseCase(uow_factory=self.create_uow)

    def build_create_relation_use_case(self) -> CreateRelationUseCase:
        return CreateRelationUseCase(uow_factory=self.create_uow)

    def build_update_relation_use_case(self) -> UpdateRelationUseCase:
        return UpdateRelationUseCase(uow_factory=self.create_uow)

    def build_delete_relation_use_case(self) -> DeleteRelationUseCase:
        return DeleteRelationUseCase(uow_factory=self.create_uow)

    def build_get_document_provenance_use_case(self) -> GetDocumentProvenanceUseCase:
        return GetDocumentProvenanceUseCase(uow_factory=self.create_uow)

    def build_run_entity_resolution_use_case(self) -> RunEntityResolutionUseCase:
        er = self.settings.er
        return RunEntityResolutionUseCase(
            uow_factory=self.create_uow,
            entity_resolution=self.cpp_entity_resolution,
            default_config=ERRunConfig(
                auto_merge_threshold=er.auto_merge_threshold,
                hitl_threshold=er.hitl_threshold,
                chrono_window_years=er.chrono_window_years,
                weight_name=er.weight_name,
                weight_date=er.weight_date,
                weight_context=er.weight_context,
                min_surname_jw=er.min_surname_jw,
            ),
            max_er_batch_size=self.settings.cpp.max_er_batch_size,
        )

    def build_list_er_candidates_use_case(self) -> ListERCandidatesUseCase:
        return ListERCandidatesUseCase(uow_factory=self.create_uow)

    def build_get_er_candidate_detail_use_case(self) -> GetERCandidateDetailUseCase:
        return GetERCandidateDetailUseCase(uow_factory=self.create_uow)

    def build_approve_er_candidate_use_case(self) -> ApproveERCandidateUseCase:
        return ApproveERCandidateUseCase(uow_factory=self.create_uow)

    def build_reject_er_candidate_use_case(self) -> RejectERCandidateUseCase:
        return RejectERCandidateUseCase(uow_factory=self.create_uow)

    def build_merge_persons_use_case(self) -> MergePersonsUseCase:
        return MergePersonsUseCase(uow_factory=self.create_uow)

    def build_revert_person_merge_use_case(self) -> RevertPersonMergeUseCase:
        return RevertPersonMergeUseCase(uow_factory=self.create_uow)

    def build_list_merge_events_use_case(self) -> ListMergeEventsUseCase:
        return ListMergeEventsUseCase(uow_factory=self.create_uow)
