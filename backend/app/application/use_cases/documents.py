from collections.abc import Callable
from uuid import UUID

from app.application.dto.documents import (
    DocumentDetailDTO,
    UploadDocumentInput,
    UploadedDocumentDTO,
)
from app.application.use_cases._document_helpers import (
    persist_document_with_chunks,
    validate_and_parse_upload,
)
from app.domain.entities.corpus import Document
from app.domain.exceptions import NotFoundError
from app.domain.ports.parsers import DocumentParserPort
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.services.chunking import ChunkingConfig, chunk_document_text
from app.domain.value_objects.common import DocumentStatus


class UploadDocumentUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        parser: DocumentParserPort,
        *,
        max_upload_bytes: int,
        chunking_config: ChunkingConfig,
    ) -> None:
        self._uow_factory = uow_factory
        self._parser = parser
        self._max_upload_bytes = max_upload_bytes
        self._chunking_config = chunking_config

    async def execute(self, data: UploadDocumentInput) -> UploadedDocumentDTO:
        prepared = validate_and_parse_upload(
            content=data.content,
            max_upload_bytes=self._max_upload_bytes,
            parser=self._parser,
            mime_type=data.mime_type,
            filename=data.filename,
            explicit_title=data.title,
            default_title="Untitled Document",
        )
        chunking_result = chunk_document_text(
            prepared.raw_text,
            strategy=data.chunking_strategy,
            config=self._chunking_config,
        )

        async with self._uow_factory() as uow:
            document, persisted_chunks = await persist_document_with_chunks(
                uow=uow,
                workspace_id=data.workspace_id,
                actor_user_id=data.actor_user_id,
                prepared=prepared,
                source_citation=data.source_citation,
                publication_year=data.publication_year,
                status=DocumentStatus.CHUNKED,
                chunks=chunking_result.chunks,
            )
            await uow.commit()

        tabular_rows = prepared.parsed.tabular_rows
        return UploadedDocumentDTO(
            document=document,
            resolved_chunking_strategy=chunking_result.resolved_strategy,
            chunk_count=len(persisted_chunks),
            tabular_row_count=len(tabular_rows) if tabular_rows is not None else None,
        )


class ListWorkspaceDocumentsUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(
        self,
        *,
        workspace_id: UUID,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Document]:
        async with self._uow_factory() as uow:
            return await uow.documents.list_for_workspace(
                workspace_id,
                limit=limit,
                offset=offset,
            )


class GetWorkspaceDocumentUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, document_id: UUID) -> DocumentDetailDTO:
        async with self._uow_factory() as uow:
            document = await uow.documents.get_by_id(workspace_id, document_id)
            if document is None:
                raise NotFoundError("Document not found", code="document_not_found")
            chunks = await uow.documents.list_chunks(workspace_id, document_id)
        return DocumentDetailDTO(document=document, chunks=tuple(chunks))


class DeleteWorkspaceDocumentUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, document_id: UUID) -> None:
        async with self._uow_factory() as uow:
            if await uow.documents.get_by_id(workspace_id, document_id) is None:
                raise NotFoundError("Document not found", code="document_not_found")
            await uow.documents.delete(workspace_id, document_id)
            await uow.commit()
