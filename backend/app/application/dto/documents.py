from dataclasses import dataclass
from uuid import UUID

from app.domain.entities.corpus import Document, DocumentChunk
from app.domain.value_objects.common import ChunkingStrategy


@dataclass(frozen=True, slots=True)
class UploadDocumentInput:
    workspace_id: UUID
    actor_user_id: UUID
    filename: str
    mime_type: str
    content: bytes
    title: str | None = None
    source_citation: str = ""
    publication_year: int | None = None
    chunking_strategy: ChunkingStrategy = ChunkingStrategy.AUTO


@dataclass(frozen=True, slots=True)
class UploadedDocumentDTO:
    document: Document
    resolved_chunking_strategy: ChunkingStrategy
    chunk_count: int
    tabular_row_count: int | None = None


@dataclass(frozen=True, slots=True)
class DocumentDetailDTO:
    document: Document
    chunks: tuple[DocumentChunk, ...]
