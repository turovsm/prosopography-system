import hashlib
from collections.abc import Callable
from pathlib import Path
from uuid import UUID, uuid4

from app.application.dto.documents import (
    DocumentDetailDTO,
    UploadDocumentInput,
    UploadedDocumentDTO,
)
from app.domain.entities.corpus import Document, DocumentChunk
from app.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.domain.ports.parsers import DocumentParserPort
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.services.chunking import ChunkingConfig, chunk_document_text
from app.domain.value_objects.common import DocumentStatus

_MAX_DOCUMENT_TITLE_CHARS = 500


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
        if not data.content:
            raise ValidationError("Uploaded file is empty", code="empty_document")
        if len(data.content) > self._max_upload_bytes:
            raise ValidationError(
                f"File exceeds maximum allowed upload size ({self._max_upload_bytes} bytes)",
                code="file_too_large",
            )

        parsed = self._parser.parse(
            data.content,
            mime_type=data.mime_type,
            filename=data.filename,
        )
        raw_text = parsed.raw_text.replace("\r\n", "\n")
        if not raw_text.strip():
            raise ValidationError(
                "Document contains no extractable text",
                code="empty_document_text",
            )

        content_sha256 = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
        title = (data.title or Path(data.filename).stem or "Untitled Document").strip()
        if not title:
            title = "Untitled Document"
        if len(title) > _MAX_DOCUMENT_TITLE_CHARS:
            raise ValidationError(
                f"Document title must not exceed {_MAX_DOCUMENT_TITLE_CHARS} characters",
                code="title_too_long",
            )

        chunking_result = chunk_document_text(
            raw_text,
            strategy=data.chunking_strategy,
            config=self._chunking_config,
        )

        document_id = uuid4()
        async with self._uow_factory() as uow:
            existing = await uow.documents.get_by_sha256(data.workspace_id, content_sha256)
            if existing is not None:
                raise ConflictError(
                    "A document with identical content already exists in this workspace",
                    code="duplicate_document",
                )

            document = await uow.documents.add(
                Document(
                    id=document_id,
                    workspace_id=data.workspace_id,
                    title=title,
                    source_citation=data.source_citation.strip(),
                    publication_year=data.publication_year,
                    mime_type=parsed.detected_mime_type,
                    content_sha256=content_sha256,
                    raw_text=raw_text,
                    char_count=len(raw_text),
                    status=DocumentStatus.CHUNKED,
                    created_by=data.actor_user_id,
                )
            )
            chunk_entities = [
                DocumentChunk(
                    id=uuid4(),
                    workspace_id=data.workspace_id,
                    document_id=document.id,
                    chunk_index=item.chunk_index,
                    span=item.span,
                    text=item.text,
                )
                for item in chunking_result.chunks
            ]
            persisted_chunks = await uow.documents.replace_chunks(
                data.workspace_id,
                document.id,
                chunk_entities,
            )
            await uow.commit()

        return UploadedDocumentDTO(
            document=document,
            resolved_chunking_strategy=chunking_result.resolved_strategy,
            chunk_count=len(persisted_chunks),
            tabular_row_count=(
                len(parsed.tabular_rows) if parsed.tabular_rows is not None else None
            ),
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
