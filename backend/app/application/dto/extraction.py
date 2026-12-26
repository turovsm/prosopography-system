from dataclasses import dataclass
from uuid import UUID

from app.domain.entities.corpus import Document
from app.domain.value_objects.common import DocumentStatus


@dataclass(frozen=True, slots=True)
class EnqueueExtractionOutput:
    document_id: UUID
    task_id: str
    queue_name: str
    status: DocumentStatus


@dataclass(frozen=True, slots=True)
class ExtractionSummaryDTO:
    document_id: UUID
    status: DocumentStatus
    persons_created: int
    institutions_linked: int
    affiliations_created: int
    factoids_created: int
    provenance_spans_created: int
    relations_created: int
    chunks_processed: int


@dataclass(frozen=True, slots=True)
class ImportTabularDocumentInput:
    workspace_id: UUID
    actor_user_id: UUID
    filename: str
    mime_type: str
    content: bytes
    title: str | None = None
    source_citation: str = ""
    publication_year: int | None = None


@dataclass(frozen=True, slots=True)
class ImportTabularDocumentDTO:
    document: Document
    extraction: ExtractionSummaryDTO
    tabular_row_count: int
