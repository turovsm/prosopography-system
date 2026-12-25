from app.domain.entities.corpus import Document, DocumentChunk
from app.domain.value_objects.common import TextSpan
from app.infrastructure.db.models.corpus import DocumentChunkModel, DocumentModel


def document_to_domain(model: DocumentModel) -> Document:
    return Document(
        id=model.id,
        workspace_id=model.workspace_id,
        title=model.title,
        source_citation=model.source_citation,
        publication_year=model.publication_year,
        mime_type=model.mime_type,
        content_sha256=model.content_sha256,
        raw_text=model.raw_text,
        char_count=model.char_count,
        status=model.status,
        error_message=model.error_message,
        created_by=model.created_by,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def chunk_to_domain(model: DocumentChunkModel) -> DocumentChunk:
    return DocumentChunk(
        id=model.id,
        workspace_id=model.workspace_id,
        document_id=model.document_id,
        chunk_index=model.chunk_index,
        span=TextSpan(char_start=model.char_start, char_end=model.char_end),
        text=model.text,
        created_at=model.created_at,
    )
