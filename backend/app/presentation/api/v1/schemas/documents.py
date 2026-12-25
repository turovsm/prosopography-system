from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.domain.value_objects.common import ChunkingStrategy, DocumentStatus


class DocumentSummaryResponseSchema(BaseModel):
    id: UUID
    workspace_id: UUID
    title: str
    source_citation: str
    publication_year: int | None = None
    mime_type: str
    content_sha256: str
    char_count: int
    status: DocumentStatus
    error_message: str | None = None
    created_by: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class DocumentUploadResponseSchema(DocumentSummaryResponseSchema):
    resolved_chunking_strategy: ChunkingStrategy
    chunk_count: int
    tabular_row_count: int | None = None


class DocumentChunkResponseSchema(BaseModel):
    id: UUID
    chunk_index: int
    char_start: int
    char_end: int
    text: str


class DocumentDetailResponseSchema(DocumentSummaryResponseSchema):
    raw_text: str
    chunks: list[DocumentChunkResponseSchema]
