from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status

from app.application.dto.documents import UploadDocumentInput
from app.application.dto.extraction import ImportTabularDocumentInput
from app.core.container import AppContainer
from app.domain.entities.corpus import Document
from app.domain.entities.identity import User, Workspace
from app.domain.exceptions import ValidationError
from app.domain.value_objects.common import ChunkingStrategy
from app.presentation.api.dependencies import (
    get_authorized_workspace,
    get_container,
    get_current_user,
)
from app.presentation.api.v1.endpoints.prosopography import (
    to_factoid_schema,
    to_provenance_span_schema,
)
from app.presentation.api.v1.schemas.documents import (
    DocumentChunkResponseSchema,
    DocumentDetailResponseSchema,
    DocumentSummaryResponseSchema,
    DocumentUploadResponseSchema,
    EnqueueExtractionResponseSchema,
    ExtractionSummaryResponseSchema,
    ImportTabularDocumentResponseSchema,
    TriggerExtractionRequestSchema,
)
from app.presentation.api.v1.schemas.prosopography import (
    DocumentProvenanceEntryResponseSchema,
    DocumentProvenanceResponseSchema,
)

router = APIRouter(prefix="/workspaces/{workspace_id}/documents", tags=["documents"])


def _to_summary_schema(doc: Document) -> DocumentSummaryResponseSchema:
    return DocumentSummaryResponseSchema(
        id=doc.id,
        workspace_id=doc.workspace_id,
        title=doc.title,
        source_citation=doc.source_citation,
        publication_year=doc.publication_year,
        mime_type=doc.mime_type,
        content_sha256=doc.content_sha256,
        char_count=doc.char_count,
        status=doc.status,
        error_message=doc.error_message,
        created_by=doc.created_by,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


@router.post(
    "",
    response_model=DocumentUploadResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document(
    file: Annotated[UploadFile, File(...)],
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    current_user: Annotated[User, Depends(get_current_user)],
    container: Annotated[AppContainer, Depends(get_container)],
    title: Annotated[str | None, Form(max_length=500)] = None,
    source_citation: Annotated[str, Form(max_length=4000)] = "",
    publication_year: Annotated[int | None, Form(ge=-3000, le=2100)] = None,
    chunking_strategy: Annotated[ChunkingStrategy | None, Form()] = None,
) -> DocumentUploadResponseSchema:
    max_bytes = container.settings.ingestion.max_upload_size_mb * 1024 * 1024
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValidationError(
            f"File exceeds maximum allowed upload size ({max_bytes} bytes)",
            code="file_too_large",
        )

    effective_strategy = chunking_strategy or ChunkingStrategy(
        container.settings.ingestion.default_chunking_strategy
    )
    use_case = container.build_upload_document_use_case()
    result = await use_case.execute(
        UploadDocumentInput(
            workspace_id=workspace.id,
            actor_user_id=current_user.id,
            filename=file.filename or "upload.txt",
            mime_type=file.content_type or "application/octet-stream",
            content=content,
            title=title,
            source_citation=source_citation,
            publication_year=publication_year,
            chunking_strategy=effective_strategy,
        )
    )
    doc = result.document
    return DocumentUploadResponseSchema(
        **_to_summary_schema(doc).model_dump(),
        resolved_chunking_strategy=result.resolved_chunking_strategy,
        chunk_count=result.chunk_count,
        tabular_row_count=result.tabular_row_count,
    )


@router.post(
    "/import-tabular",
    response_model=ImportTabularDocumentResponseSchema,
    status_code=status.HTTP_201_CREATED,
)
async def import_tabular_document(
    file: Annotated[UploadFile, File(...)],
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    current_user: Annotated[User, Depends(get_current_user)],
    container: Annotated[AppContainer, Depends(get_container)],
    title: Annotated[str | None, Form(max_length=500)] = None,
    source_citation: Annotated[str, Form(max_length=4000)] = "",
    publication_year: Annotated[int | None, Form(ge=-3000, le=2100)] = None,
) -> ImportTabularDocumentResponseSchema:
    max_bytes = container.settings.ingestion.max_upload_size_mb * 1024 * 1024
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValidationError(
            f"File exceeds maximum allowed upload size ({max_bytes} bytes)",
            code="file_too_large",
        )

    use_case = container.build_import_tabular_document_use_case()
    result = await use_case.execute(
        ImportTabularDocumentInput(
            workspace_id=workspace.id,
            actor_user_id=current_user.id,
            filename=file.filename or "dataset.csv",
            mime_type=file.content_type or "application/octet-stream",
            content=content,
            title=title,
            source_citation=source_citation,
            publication_year=publication_year,
        )
    )
    ext = result.extraction
    return ImportTabularDocumentResponseSchema(
        document=_to_summary_schema(result.document),
        extraction=ExtractionSummaryResponseSchema(
            document_id=ext.document_id,
            status=ext.status,
            persons_created=ext.persons_created,
            institutions_linked=ext.institutions_linked,
            affiliations_created=ext.affiliations_created,
            factoids_created=ext.factoids_created,
            provenance_spans_created=ext.provenance_spans_created,
            relations_created=ext.relations_created,
            chunks_processed=ext.chunks_processed,
        ),
        tabular_row_count=result.tabular_row_count,
    )


@router.get("", response_model=list[DocumentSummaryResponseSchema])
async def list_documents(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[DocumentSummaryResponseSchema]:
    use_case = container.build_list_workspace_documents_use_case()
    docs = await use_case.execute(workspace_id=workspace.id, limit=limit, offset=offset)
    return [_to_summary_schema(doc) for doc in docs]


@router.get("/{document_id}", response_model=DocumentDetailResponseSchema)
async def get_document(
    document_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> DocumentDetailResponseSchema:
    use_case = container.build_get_workspace_document_use_case()
    detail = await use_case.execute(workspace_id=workspace.id, document_id=document_id)
    return DocumentDetailResponseSchema(
        **_to_summary_schema(detail.document).model_dump(),
        raw_text=detail.document.raw_text,
        chunks=[
            DocumentChunkResponseSchema(
                id=chunk.id,
                chunk_index=chunk.chunk_index,
                char_start=chunk.span.char_start,
                char_end=chunk.span.char_end,
                text=chunk.text,
            )
            for chunk in detail.chunks
        ],
    )


@router.get("/{document_id}/provenance", response_model=DocumentProvenanceResponseSchema)
async def get_document_provenance(
    document_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> DocumentProvenanceResponseSchema:
    use_case = container.build_get_document_provenance_use_case()
    provenance = await use_case.execute(workspace_id=workspace.id, document_id=document_id)
    return DocumentProvenanceResponseSchema(
        document=_to_summary_schema(provenance.document),
        raw_text=provenance.document.raw_text,
        entries=[
            DocumentProvenanceEntryResponseSchema(
                span=to_provenance_span_schema(entry.span),
                factoid=to_factoid_schema(entry.factoid),
            )
            for entry in provenance.entries
        ],
    )


@router.post(
    "/{document_id}/extract",
    response_model=EnqueueExtractionResponseSchema,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_document_extraction(
    document_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    current_user: Annotated[User, Depends(get_current_user)],
    container: Annotated[AppContainer, Depends(get_container)],
    body: TriggerExtractionRequestSchema | None = None,
) -> EnqueueExtractionResponseSchema:
    reprocess = body.reprocess if body is not None else False
    use_case = container.build_enqueue_document_extraction_use_case()
    queued = await use_case.execute(
        workspace_id=workspace.id,
        document_id=document_id,
        actor=current_user,
        reprocess=reprocess,
    )
    return EnqueueExtractionResponseSchema(
        document_id=queued.document_id,
        task_id=queued.task_id,
        queue_name=queued.queue_name,
        status=queued.status,
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: UUID,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> Response:
    use_case = container.build_delete_workspace_document_use_case()
    await use_case.execute(workspace_id=workspace.id, document_id=document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
