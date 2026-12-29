import csv
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import docx
import openpyxl
from docx.table import Table
from docx.text.paragraph import Paragraph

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

_DEFAULT_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
_DEFAULT_MAX_ARCHIVE_ENTRY_BYTES = 50 * 1024 * 1024
_DEFAULT_MAX_TABULAR_CELLS = 250_000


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

    def __init__(
        self,
        *,
        allowed_mime_types: set[str],
        max_tabular_rows: int,
        max_tabular_cells: int = _DEFAULT_MAX_TABULAR_CELLS,
        max_archive_uncompressed_bytes: int = _DEFAULT_MAX_ARCHIVE_UNCOMPRESSED_BYTES,
        max_archive_entry_bytes: int = _DEFAULT_MAX_ARCHIVE_ENTRY_BYTES,
    ) -> None:
        self._allowed_mime_types = frozenset(m.lower() for m in allowed_mime_types)
        self._max_tabular_rows = max_tabular_rows
        self._max_tabular_cells = max_tabular_cells
        self._max_archive_uncompressed_bytes = max_archive_uncompressed_bytes
        self._max_archive_entry_bytes = max_archive_entry_bytes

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

    def _preflight_zip_archive(self, content: bytes, *, invalid_code: str) -> None:
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                total_uncompressed = 0
                for info in zf.infolist():
                    if info.file_size > self._max_archive_entry_bytes:
                        raise ValidationError(
                            f"Archive entry exceeds maximum expanded size "
                            f"({self._max_archive_entry_bytes} bytes)",
                            code="archive_entry_too_large",
                        )
                    total_uncompressed += info.file_size
                    if total_uncompressed > self._max_archive_uncompressed_bytes:
                        raise ValidationError(
                            f"Archive exceeds maximum expanded size "
                            f"({self._max_archive_uncompressed_bytes} bytes)",
                            code="archive_too_large",
                        )
        except ValidationError:
            raise
        except (zipfile.BadZipFile, NotImplementedError, OSError, ValueError) as exc:
            raise ValidationError("Invalid or corrupted archive file", code=invalid_code) from exc

    def _parse_docx(self, content: bytes, mime_type: str) -> ParsedDocument:
        self._preflight_zip_archive(content, invalid_code="invalid_docx")
        try:
            doc = docx.Document(io.BytesIO(content))
            blocks: list[str] = []
            for item in doc.iter_inner_content():
                if isinstance(item, Paragraph):
                    text = item.text.strip()
                    if text:
                        blocks.append(text)
                elif isinstance(item, Table):
                    for row in item.rows:
                        cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                        if cells:
                            blocks.append(" | ".join(cells))
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError("Invalid or corrupted DOCX file", code="invalid_docx") from exc

        return ParsedDocument(raw_text="\n\n".join(blocks), detected_mime_type=mime_type)

    def _parse_csv(self, content: bytes, mime_type: str) -> ParsedDocument:
        text = _decode_text_bytes(content)
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel

        try:
            reader = csv.reader(io.StringIO(text), dialect=dialect)
            header_raw = next(reader, None)
            if header_raw is None:
                raise ValidationError("CSV file has no header row", code="invalid_csv")

            scanned_cells = len(header_raw)
            if scanned_cells > self._max_tabular_cells:
                raise ValidationError(
                    f"CSV scanned cell count exceeds INGESTION__MAX_TABULAR_CELLS "
                    f"({self._max_tabular_cells})",
                    code="tabular_cell_limit_exceeded",
                )

            headers = [col.strip() for col in header_raw]
            if not any(headers):
                raise ValidationError("CSV file has no header row", code="invalid_csv")

            rows: list[dict[str, str]] = []
            for raw_values in reader:
                scanned_cells += max(len(raw_values), 1)
                if scanned_cells > self._max_tabular_cells:
                    raise ValidationError(
                        f"CSV scanned cell count exceeds INGESTION__MAX_TABULAR_CELLS "
                        f"({self._max_tabular_cells})",
                        code="tabular_cell_limit_exceeded",
                    )
                cleaned: dict[str, str] = {}
                for header, val in zip(headers, raw_values, strict=False):
                    if header:
                        text_val = val.strip()
                        if text_val:
                            cleaned[header] = text_val
                if cleaned:
                    if len(rows) >= self._max_tabular_rows:
                        raise ValidationError(
                            f"CSV row count exceeds INGESTION__MAX_TABULAR_ROWS "
                            f"({self._max_tabular_rows})",
                            code="tabular_row_limit_exceeded",
                        )
                    rows.append(cleaned)
        except ValidationError:
            raise
        except csv.Error as exc:
            raise ValidationError("Invalid or malformed CSV file", code="invalid_csv") from exc

        return ParsedDocument(
            raw_text=_rows_to_canonical_text(rows),
            detected_mime_type=mime_type,
            tabular_rows=tuple(rows),
        )

    def _parse_xlsx(self, content: bytes, mime_type: str) -> ParsedDocument:
        self._preflight_zip_archive(content, invalid_code="invalid_xlsx")
        try:
            wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:
            raise ValidationError("Invalid or corrupted XLSX file", code="invalid_xlsx") from exc

        try:
            sheet = wb.active
            if sheet is None:
                raise ValidationError("XLSX workbook has no active sheet", code="invalid_xlsx")
            row_iter = sheet.iter_rows(values_only=True)
            header_raw: tuple[Any, ...] | None = next(row_iter, None)
            if header_raw is None:
                raise ValidationError("XLSX sheet is empty", code="invalid_xlsx")

            scanned_cells = len(header_raw)
            if scanned_cells > self._max_tabular_cells:
                raise ValidationError(
                    f"XLSX scanned cell count exceeds INGESTION__MAX_TABULAR_CELLS "
                    f"({self._max_tabular_cells})",
                    code="tabular_cell_limit_exceeded",
                )

            headers = [str(col).strip() if col is not None else "" for col in header_raw]
            if not any(headers):
                raise ValidationError("XLSX header row is empty", code="invalid_xlsx")

            rows: list[dict[str, str]] = []
            for raw_values in row_iter:
                scanned_cells += max(len(raw_values), 1)
                if scanned_cells > self._max_tabular_cells:
                    raise ValidationError(
                        f"XLSX scanned cell count exceeds INGESTION__MAX_TABULAR_CELLS "
                        f"({self._max_tabular_cells})",
                        code="tabular_cell_limit_exceeded",
                    )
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
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError("Invalid or corrupted XLSX file", code="invalid_xlsx") from exc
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
            if not parsed or not all(isinstance(item, dict) for item in parsed):
                return ParsedDocument(raw_text=raw, detected_mime_type=mime_type)
            scanned_cells = sum(len(item) for item in parsed)
            if scanned_cells > self._max_tabular_cells:
                raise ValidationError(
                    f"JSON scanned cell count exceeds INGESTION__MAX_TABULAR_CELLS "
                    f"({self._max_tabular_cells})",
                    code="tabular_cell_limit_exceeded",
                )
            rows = [
                {str(k).strip(): str(v).strip() for k, v in item.items() if v is not None}
                for item in parsed
            ]
            return ParsedDocument(
                raw_text=_rows_to_canonical_text(rows) if rows else raw,
                detected_mime_type=mime_type,
                tabular_rows=tuple(rows),
            )

        return ParsedDocument(raw_text=raw, detected_mime_type=mime_type)
