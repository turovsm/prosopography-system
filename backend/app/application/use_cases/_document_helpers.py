import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from app.domain.entities.corpus import Document, DocumentChunk
from app.domain.exceptions import ConflictError, ValidationError
from app.domain.ports.parsers import DocumentParserPort, ParsedDocument
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.services.chunking import TextChunkSlice
from app.domain.value_objects.common import DocumentStatus

_MAX_DOCUMENT_TITLE_CHARS = 500


@dataclass(frozen=True, slots=True)
class PreparedUpload:
    parsed: ParsedDocument
    raw_text: str
    content_sha256: str
    title: str


def validate_and_parse_upload(
    *,
    content: bytes,
    max_upload_bytes: int,
    parser: DocumentParserPort,
    mime_type: str,
    filename: str,
    explicit_title: str | None,
    default_title: str,
) -> PreparedUpload:
    if not content:
        raise ValidationError("Uploaded file is empty", code="empty_document")
    if len(content) > max_upload_bytes:
        raise ValidationError(
            f"File exceeds maximum allowed upload size ({max_upload_bytes} bytes)",
            code="file_too_large",
        )

    parsed = parser.parse(content, mime_type=mime_type, filename=filename)
    raw_text = parsed.raw_text.replace("\r\n", "\n")
    if not raw_text.strip():
        raise ValidationError(
            "Document contains no extractable text",
            code="empty_document_text",
        )

    content_sha256 = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    title = (explicit_title or Path(filename).stem or default_title).strip() or default_title
    if len(title) > _MAX_DOCUMENT_TITLE_CHARS:
        raise ValidationError(
            f"Document title must not exceed {_MAX_DOCUMENT_TITLE_CHARS} characters",
            code="title_too_long",
        )

    return PreparedUpload(
        parsed=parsed,
        raw_text=raw_text,
        content_sha256=content_sha256,
        title=title,
    )


async def persist_document_with_chunks(
    *,
    uow: UnitOfWorkPort,
    workspace_id: UUID,
    actor_user_id: UUID,
    prepared: PreparedUpload,
    source_citation: str,
    publication_year: int | None,
    status: DocumentStatus,
    chunks: Sequence[TextChunkSlice],
) -> tuple[Document, list[DocumentChunk]]:
    if await uow.documents.get_by_sha256(workspace_id, prepared.content_sha256) is not None:
        raise ConflictError(
            "A document with identical content already exists in this workspace",
            code="duplicate_document",
        )

    document = await uow.documents.add(
        Document(
            id=uuid4(),
            workspace_id=workspace_id,
            title=prepared.title,
            source_citation=source_citation.strip(),
            publication_year=publication_year,
            mime_type=prepared.parsed.detected_mime_type,
            content_sha256=prepared.content_sha256,
            raw_text=prepared.raw_text,
            char_count=len(prepared.raw_text),
            status=status,
            created_by=actor_user_id,
        )
    )
    chunk_entities = [
        DocumentChunk(
            id=uuid4(),
            workspace_id=workspace_id,
            document_id=document.id,
            chunk_index=item.chunk_index,
            span=item.span,
            text=item.text,
        )
        for item in chunks
    ]
    persisted_chunks = await uow.documents.replace_chunks(
        workspace_id,
        document.id,
        chunk_entities,
    )
    return document, persisted_chunks
