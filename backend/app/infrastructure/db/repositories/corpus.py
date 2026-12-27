from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.entities.corpus import Document, DocumentChunk
from app.domain.exceptions import ConflictError, NotFoundError
from app.domain.value_objects.common import DocumentStatus
from app.infrastructure.db.mappers.corpus import chunk_to_domain, document_to_domain
from app.infrastructure.db.models.corpus import DocumentChunkModel, DocumentModel


class SqlAlchemyDocumentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, workspace_id: UUID, document_id: UUID) -> Document | None:
        stmt = select(DocumentModel).where(
            DocumentModel.workspace_id == workspace_id,
            DocumentModel.id == document_id,
        )
        model: DocumentModel | None = await self._session.scalar(stmt)
        return document_to_domain(model) if model is not None else None

    async def get_by_sha256(self, workspace_id: UUID, content_sha256: str) -> Document | None:
        stmt = select(DocumentModel).where(
            DocumentModel.workspace_id == workspace_id,
            DocumentModel.content_sha256 == content_sha256,
        )
        model: DocumentModel | None = await self._session.scalar(stmt)
        return document_to_domain(model) if model is not None else None

    async def list_for_workspace(
        self,
        workspace_id: UUID,
        *,
        limit: int,
        offset: int,
    ) -> list[Document]:
        stmt = (
            select(DocumentModel)
            .where(DocumentModel.workspace_id == workspace_id)
            .order_by(DocumentModel.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.scalars(stmt)).all()
        return [document_to_domain(row) for row in rows]

    async def add(self, document: Document) -> Document:
        model = DocumentModel(
            id=document.id,
            workspace_id=document.workspace_id,
            title=document.title,
            source_citation=document.source_citation,
            publication_year=document.publication_year,
            mime_type=document.mime_type,
            content_sha256=document.content_sha256,
            raw_text=document.raw_text,
            char_count=document.char_count,
            status=document.status,
            error_message=document.error_message,
            created_by=document.created_by,
        )
        self._session.add(model)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            orig = getattr(exc.orig, "__cause__", exc.orig)
            constraint_name = getattr(orig, "constraint_name", None)
            err_text = str(exc.orig)
            if (
                constraint_name == "uq_documents_workspace_sha256"
                or "uq_documents_workspace_sha256" in err_text
            ):
                raise ConflictError(
                    "A document with identical content already exists in this workspace",
                    code="duplicate_document",
                ) from exc
            if (
                constraint_name == "fk_documents_workspace_id_workspaces"
                or "fk_documents_workspace_id_workspaces" in err_text
            ):
                raise NotFoundError("Workspace not found", code="workspace_not_found") from exc
            raise
        await self._session.refresh(model)
        return document_to_domain(model)

    async def update_status(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        status: DocumentStatus,
        error_message: str | None = None,
    ) -> Document:
        stmt = select(DocumentModel).where(
            DocumentModel.workspace_id == workspace_id,
            DocumentModel.id == document_id,
        )
        model: DocumentModel | None = await self._session.scalar(stmt)
        if model is None:
            raise NotFoundError("Document not found", code="document_not_found")
        model.status = status
        model.error_message = error_message
        await self._session.flush()
        await self._session.refresh(model)
        return document_to_domain(model)

    async def mark_pending_for_extraction(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        reprocess: bool,
    ) -> Document:
        stmt = (
            select(DocumentModel)
            .where(
                DocumentModel.workspace_id == workspace_id,
                DocumentModel.id == document_id,
            )
            .with_for_update()
        )
        model: DocumentModel | None = await self._session.scalar(stmt)
        if model is None:
            raise NotFoundError("Document not found", code="document_not_found")
        if model.status is DocumentStatus.COMPLETED and not reprocess:
            raise ConflictError(
                "Document has already been extracted; pass reprocess=true to re-run",
                code="document_already_completed",
            )
        if model.status is DocumentStatus.EXTRACTING and not reprocess:
            raise ConflictError(
                "Document extraction is already in progress",
                code="document_already_extracting",
            )
        model.status = DocumentStatus.PENDING
        model.error_message = None
        await self._session.flush()
        await self._session.refresh(model)
        return document_to_domain(model)

    async def claim_for_extraction(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        reprocess: bool,
        stale_after_seconds: int,
    ) -> tuple[Document, datetime] | None:
        stmt = (
            select(DocumentModel)
            .where(
                DocumentModel.workspace_id == workspace_id,
                DocumentModel.id == document_id,
            )
            .with_for_update()
        )
        model: DocumentModel | None = await self._session.scalar(stmt)
        if model is None:
            raise NotFoundError("Document not found", code="document_not_found")

        now = datetime.now(UTC)
        if model.status is DocumentStatus.COMPLETED and not reprocess:
            return None
        if model.status is DocumentStatus.EXTRACTING:
            stale_cutoff = now - timedelta(seconds=stale_after_seconds)
            if model.updated_at is not None and model.updated_at > stale_cutoff:
                raise ConflictError(
                    "Document extraction is already in progress",
                    code="document_already_extracting",
                )

        claim_token = now
        if model.updated_at is not None and claim_token <= model.updated_at:
            claim_token = model.updated_at + timedelta(microseconds=1)

        model.status = DocumentStatus.EXTRACTING
        model.error_message = None
        model.updated_at = claim_token
        await self._session.flush()
        await self._session.refresh(model)
        return document_to_domain(model), claim_token

    async def verify_extraction_claim(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        claim_token: datetime,
    ) -> bool:
        stmt = (
            select(DocumentModel)
            .where(
                DocumentModel.workspace_id == workspace_id,
                DocumentModel.id == document_id,
            )
            .with_for_update()
        )
        model: DocumentModel | None = await self._session.scalar(stmt)
        if model is None:
            return False
        return model.status is DocumentStatus.EXTRACTING and model.updated_at == claim_token

    async def fail_claimed_extraction(
        self,
        workspace_id: UUID,
        document_id: UUID,
        *,
        claim_token: datetime,
        error_message: str,
    ) -> bool:
        stmt = (
            select(DocumentModel)
            .where(
                DocumentModel.workspace_id == workspace_id,
                DocumentModel.id == document_id,
            )
            .with_for_update()
        )
        model: DocumentModel | None = await self._session.scalar(stmt)
        if model is None:
            return False
        if model.status is not DocumentStatus.EXTRACTING or model.updated_at != claim_token:
            return False
        model.status = DocumentStatus.FAILED
        model.error_message = error_message
        model.updated_at = datetime.now(UTC)
        await self._session.flush()
        return True

    async def delete(self, workspace_id: UUID, document_id: UUID) -> None:
        await self._session.execute(
            delete(DocumentModel).where(
                DocumentModel.workspace_id == workspace_id,
                DocumentModel.id == document_id,
            )
        )

    async def replace_chunks(
        self,
        workspace_id: UUID,
        document_id: UUID,
        chunks: Sequence[DocumentChunk],
    ) -> list[DocumentChunk]:
        await self._session.execute(
            delete(DocumentChunkModel).where(
                DocumentChunkModel.workspace_id == workspace_id,
                DocumentChunkModel.document_id == document_id,
            )
        )
        models = [
            DocumentChunkModel(
                id=chunk.id,
                workspace_id=chunk.workspace_id,
                document_id=chunk.document_id,
                chunk_index=chunk.chunk_index,
                char_start=chunk.span.char_start,
                char_end=chunk.span.char_end,
                text=chunk.text,
            )
            for chunk in chunks
        ]
        self._session.add_all(models)
        await self._session.flush()
        return [chunk_to_domain(m) for m in models]

    async def list_chunks(self, workspace_id: UUID, document_id: UUID) -> list[DocumentChunk]:
        stmt = (
            select(DocumentChunkModel)
            .where(
                DocumentChunkModel.workspace_id == workspace_id,
                DocumentChunkModel.document_id == document_id,
            )
            .order_by(DocumentChunkModel.chunk_index.asc())
        )
        rows = (await self._session.scalars(stmt)).all()
        return [chunk_to_domain(row) for row in rows]
