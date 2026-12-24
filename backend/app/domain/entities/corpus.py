from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.domain.value_objects.common import DocumentStatus, TextSpan


@dataclass(slots=True)
class Document:
    id: UUID
    workspace_id: UUID
    title: str
    mime_type: str
    content_sha256: str
    raw_text: str
    char_count: int
    source_citation: str = ""
    publication_year: int | None = None
    status: DocumentStatus = DocumentStatus.PENDING
    error_message: str | None = None
    created_by: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class DocumentChunk:
    id: UUID
    workspace_id: UUID
    document_id: UUID
    chunk_index: int
    span: TextSpan
    text: str
    created_at: datetime | None = None
