import io
import zipfile

import docx
import openpyxl
import pytest

from app.core.config import CppCoreSettings
from app.domain.exceptions import ValidationError
from app.infrastructure.parsers.document_parsers import CompositeDocumentParser
from app.integrations.cpp_core.text_adapter import CppTextProcessorAdapter

_ALL_MIMES = {
    "text/plain",
    "text/markdown",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/csv",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/json",
}


def test_parse_txt_utf8_and_cp1251() -> None:
    parser = CompositeDocumentParser(allowed_mime_types=_ALL_MIMES, max_tabular_rows=100)

    utf8_doc = parser.parse(
        "Ивановъ Петръ".encode(),
        mime_type="text/plain",
        filename="notes.txt",
    )
    assert utf8_doc.raw_text == "Ивановъ Петръ"

    cp1251_doc = parser.parse(
        "Волконский Сергей".encode("cp1251"),
        mime_type="application/octet-stream",
        filename="archive.txt",
    )
    assert cp1251_doc.raw_text == "Волконский Сергей"
    assert cp1251_doc.detected_mime_type == "text/plain"


def test_parse_docx_and_xlsx_and_csv_row_limit() -> None:
    parser = CompositeDocumentParser(allowed_mime_types=_ALL_MIMES, max_tabular_rows=2)

    # DOCX
    doc = docx.Document()
    doc.add_paragraph("Трубецкой С. П. (1790–1860)")
    doc.add_paragraph("Волконский С. Г. (1788–1865)")
    docx_buf = io.BytesIO()
    doc.save(docx_buf)
    parsed_docx = parser.parse(
        docx_buf.getvalue(),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename="bios.docx",
    )
    assert "Трубецкой" in parsed_docx.raw_text
    assert "Волконский" in parsed_docx.raw_text

    # XLSX
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["surname", "birth_year"])
    ws.append(["Пестель", 1793])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)
    parsed_xlsx = parser.parse(
        xlsx_buf.getvalue(),
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="roster.xlsx",
    )
    assert parsed_xlsx.tabular_rows == ({"surname": "Пестель", "birth_year": "1793"},)

    # CSV exceeding max_tabular_rows must fail
    csv_bytes = "surname,year\nА,1800\nБ,1801\nВ,1802\n".encode()
    with pytest.raises(ValidationError):
        parser.parse(csv_bytes, mime_type="text/csv", filename="too_many.csv")


def test_docx_preserves_body_order_and_mixed_json_is_lossless() -> None:
    parser = CompositeDocumentParser(allowed_mime_types=_ALL_MIMES, max_tabular_rows=10)

    doc = docx.Document()
    doc.add_paragraph("Параграф А")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Таблица Б1"
    table.cell(0, 1).text = "Таблица Б2"
    doc.add_paragraph("Параграф В")
    buf = io.BytesIO()
    doc.save(buf)

    parsed_docx = parser.parse(
        buf.getvalue(),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename="ordered.docx",
    )
    assert parsed_docx.raw_text == "Параграф А\n\nТаблица Б1 | Таблица Б2\n\nПараграф В"

    mixed_json = b'[{"name": "A"}, "B"]'
    parsed_json = parser.parse(mixed_json, mime_type="application/json", filename="mixed.json")
    assert parsed_json.tabular_rows is None
    assert parsed_json.raw_text == '[{"name": "A"}, "B"]'


def test_xlsx_enforces_scanned_cell_budget_and_archive_preflight() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["a", "b", "c"])
    ws.append(["1", "2", "3"])
    ws.append(["4", "5", "6"])
    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()

    tight_cells = CompositeDocumentParser(
        allowed_mime_types=_ALL_MIMES,
        max_tabular_rows=100,
        max_tabular_cells=5,
    )
    with pytest.raises(ValidationError):
        tight_cells.parse(
            xlsx_bytes,
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename="cells.xlsx",
        )

    tight_zip = CompositeDocumentParser(
        allowed_mime_types=_ALL_MIMES,
        max_tabular_rows=100,
        max_archive_uncompressed_bytes=128,
    )
    with pytest.raises(ValidationError):
        tight_zip.parse(
            xlsx_bytes,
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename="zip.xlsx",
        )


def test_csv_duplicate_headers_json_cell_budget_and_unsupported_zip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parser = CompositeDocumentParser(
        allowed_mime_types=_ALL_MIMES,
        max_tabular_rows=100,
        max_tabular_cells=5,
    )

    # Duplicate headers still charge raw field count (3 header + 3 data = 6 > 5)
    dup_header_csv = b"a,a,a\n1,2,3\n"
    with pytest.raises(ValidationError) as csv_exc:
        parser.parse(dup_header_csv, mime_type="text/csv", filename="dup.csv")
    assert csv_exc.value.code == "tabular_cell_limit_exceeded"

    # All-dict JSON array exceeding max_tabular_cells (6 > 5)
    wide_json = b'[{"a": 1, "b": 2, "c": 3, "d": 4, "e": 5, "f": 6}]'
    with pytest.raises(ValidationError) as json_exc:
        parser.parse(wide_json, mime_type="application/json", filename="wide.json")
    assert json_exc.value.code == "tabular_cell_limit_exceeded"

    # Unsupported ZIP extract version raises NotImplementedError -> ValidationError
    def _raise_unsupported(*_args: object, **_kwargs: object) -> object:
        raise NotImplementedError("zip file version 25.5")

    monkeypatch.setattr(zipfile, "ZipFile", _raise_unsupported)
    with pytest.raises(ValidationError) as zip_exc:
        parser.parse(
            b"PK\x03\x04fake",
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename="unsupported.xlsx",
        )
    assert zip_exc.value.code == "invalid_xlsx"


def test_cpp_text_adapter_enforces_budgets() -> None:
    adapter = CppTextProcessorAdapter(
        CppCoreSettings(max_chunk_chars=100, max_quote_chars=10, max_quotes_per_batch=2)
    )
    assert adapter.normalize_historical_ru("Петръ") == "петр"

    mapped = adapter.normalize_historical_ru_with_map("Петръ")
    assert mapped.normalized == "петр"
    assert len(mapped.offset_map) == len(mapped.normalized)

    matches = adapter.find_quotes_batch("Волконский родился в 1788 году.", ["1788 году"])
    assert len(matches) == 1
    assert matches[0].found is True

    with pytest.raises(ValidationError):
        adapter.normalize_historical_ru("x" * 101)

    with pytest.raises(ValidationError):
        adapter.encode_phonetic_ru("x" * 101)

    with pytest.raises(ValidationError):
        adapter.find_quotes_batch("x" * 101, ["abc"])

    with pytest.raises(ValidationError):
        adapter.find_quotes_batch("short text", ["a", "b", "c"])

    with pytest.raises(ValidationError):
        adapter.find_quotes_batch("short text", ["y" * 11])
