import csv
import io
import json
from pathlib import Path

import docx
import openpyxl

from app.domain.exceptions import ValidationError
from app.domain.ports.parsers import ParsedDocument

_EXTENSION_TO_MIME: dict[str, str] = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".json": "application/json",
}

_TEXT_MIMES = frozenset({"text/plain", "text/markdown"})
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_CSV_MIME = "text/csv"
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_JSON_MIME = "application/json"


def _decode_text_bytes(content: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValidationError(
        "Unable to decode text file as UTF-8 or Windows-1251",
        code="invalid_text_encoding",
    )


def _normalize_mime_type(mime_type: str, filename: str) -> str:
    cleaned = mime_type.split(";", maxsplit=1)[0].strip().lower()
    if cleaned and cleaned != "application/octet-stream":
        return cleaned
    ext = Path(filename).suffix.lower()
    return _EXTENSION_TO_MIME.get(ext, cleaned or "application/octet-stream")


def _rows_to_canonical_text(rows: list[dict[str, str]]) -> str:
    lines: list[str] = []
    for row in rows:
        parts = [f"{k}: {v}" for k, v in row.items() if v]
        if parts:
            lines.append("; ".join(parts))
    return "\n".join(lines)


class CompositeDocumentParser:
    """Stateless parser registry supporting TXT, MD, DOCX, CSV, XLSX, and JSON."""

    def __init__(self, *, allowed_mime_types: set[str], max_tabular_rows: int) -> None:
        self._allowed_mime_types = frozenset(m.lower() for m in allowed_mime_types)
        self._max_tabular_rows = max_tabular_rows

    def supports(self, mime_type: str, filename: str) -> bool:
        resolved = _normalize_mime_type(mime_type, filename)
        return resolved in self._allowed_mime_types

    def parse(self, content: bytes, *, mime_type: str, filename: str) -> ParsedDocument:
        resolved = _normalize_mime_type(mime_type, filename)
        if resolved not in self._allowed_mime_types:
            raise ValidationError(
                f"Unsupported document media type: {resolved}",
                code="unsupported_mime_type",
            )
        if not content:
            raise ValidationError("Uploaded document is empty", code="empty_document")

        if resolved in _TEXT_MIMES:
            return ParsedDocument(raw_text=_decode_text_bytes(content), detected_mime_type=resolved)
        if resolved == _DOCX_MIME:
            return self._parse_docx(content, resolved)
        if resolved == _CSV_MIME:
            return self._parse_csv(content, resolved)
        if resolved == _XLSX_MIME:
            return self._parse_xlsx(content, resolved)
        if resolved == _JSON_MIME:
            return self._parse_json(content, resolved)

        raise ValidationError(
            f"No parser registered for media type: {resolved}",
            code="unsupported_mime_type",
        )

    def _parse_docx(self, content: bytes, mime_type: str) -> ParsedDocument:
        try:
            doc = docx.Document(io.BytesIO(content))
        except Exception as exc:
            raise ValidationError("Invalid or corrupted DOCX file", code="invalid_docx") from exc

        blocks: list[str] = []
        for para in doc.paragraphs:
            text = para.text.strip()
            if text:
                blocks.append(text)
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    blocks.append(" | ".join(cells))

        return ParsedDocument(raw_text="\n\n".join(blocks), detected_mime_type=mime_type)

    def _parse_csv(self, content: bytes, mime_type: str) -> ParsedDocument:
        text = _decode_text_bytes(content)
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel

        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        if not reader.fieldnames:
            raise ValidationError("CSV file has no header row", code="invalid_csv")

        rows: list[dict[str, str]] = []
        for raw_row in reader:
            if len(rows) >= self._max_tabular_rows:
                raise ValidationError(
                    f"CSV row count exceeds INGESTION__MAX_TABULAR_ROWS ({self._max_tabular_rows})",
                    code="tabular_row_limit_exceeded",
                )
            cleaned = {
                str(k).strip(): str(v).strip()
                for k, v in raw_row.items()
                if k is not None and v is not None and str(v).strip()
            }
            if cleaned:
                rows.append(cleaned)

        return ParsedDocument(
            raw_text=_rows_to_canonical_text(rows),
            detected_mime_type=mime_type,
            tabular_rows=tuple(rows),
        )

    def _parse_xlsx(self, content: bytes, mime_type: str) -> ParsedDocument:
        try:
            wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:
            raise ValidationError("Invalid or corrupted XLSX file", code="invalid_xlsx") from exc

        try:
            sheet = wb.active
            if sheet is None:
                raise ValidationError("XLSX workbook has no active sheet", code="invalid_xlsx")
            row_iter = sheet.iter_rows(values_only=True)
            header_raw = next(row_iter, None)
            if header_raw is None:
                raise ValidationError("XLSX sheet is empty", code="invalid_xlsx")

            headers = [str(col).strip() if col is not None else "" for col in header_raw]
            if not any(headers):
                raise ValidationError("XLSX header row is empty", code="invalid_xlsx")

            rows: list[dict[str, str]] = []
            for raw_values in row_iter:
                if len(rows) >= self._max_tabular_rows:
                    raise ValidationError(
                        f"XLSX row count exceeds INGESTION__MAX_TABULAR_ROWS "
                        f"({self._max_tabular_rows})",
                        code="tabular_row_limit_exceeded",
                    )
                cleaned: dict[str, str] = {}
                for header, val in zip(headers, raw_values, strict=False):
                    if header and val is not None:
                        text_val = str(val).strip()
                        if text_val:
                            cleaned[header] = text_val
                if cleaned:
                    rows.append(cleaned)
        finally:
            wb.close()

        return ParsedDocument(
            raw_text=_rows_to_canonical_text(rows),
            detected_mime_type=mime_type,
            tabular_rows=tuple(rows),
        )

    def _parse_json(self, content: bytes, mime_type: str) -> ParsedDocument:
        raw = _decode_text_bytes(content)
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationError("Invalid JSON document", code="invalid_json") from exc

        if isinstance(parsed, list):
            if len(parsed) > self._max_tabular_rows:
                raise ValidationError(
                    f"JSON record count exceeds INGESTION__MAX_TABULAR_ROWS "
                    f"({self._max_tabular_rows})",
                    code="tabular_row_limit_exceeded",
                )
            rows = [
                {str(k).strip(): str(v).strip() for k, v in item.items() if v is not None}
                for item in parsed
                if isinstance(item, dict)
            ]
            return ParsedDocument(
                raw_text=_rows_to_canonical_text(rows) if rows else raw,
                detected_mime_type=mime_type,
                tabular_rows=tuple(rows) if rows else None,
            )

        return ParsedDocument(raw_text=raw, detected_mime_type=mime_type)
