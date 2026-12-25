import io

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


def test_cpp_text_adapter_enforces_budgets() -> None:
    adapter = CppTextProcessorAdapter(
        CppCoreSettings(max_chunk_chars=100, max_quote_chars=10, max_quotes_per_batch=2)
    )
    assert adapter.normalize_historical_ru("Петръ") == "петр"

    matches = adapter.find_quotes_batch("Волконский родился в 1788 году.", ["1788 году"])
    assert len(matches) == 1
    assert matches[0].found is True

    with pytest.raises(ValidationError):
        adapter.find_quotes_batch("x" * 101, ["abc"])

    with pytest.raises(ValidationError):
        adapter.find_quotes_batch("short text", ["a", "b", "c"])

    with pytest.raises(ValidationError):
        adapter.find_quotes_batch("short text", ["y" * 11])
