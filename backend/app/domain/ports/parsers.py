from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    raw_text: str
    detected_mime_type: str
    tabular_rows: tuple[dict[str, str], ...] | None = None


class DocumentParserPort(Protocol):
    def supports(self, mime_type: str, filename: str) -> bool: ...

    def parse(self, content: bytes, *, mime_type: str, filename: str) -> ParsedDocument: ...
