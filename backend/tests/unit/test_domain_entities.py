import ast
from pathlib import Path
from uuid import uuid4

import pytest

from app.domain.entities.prosopography import Person
from app.domain.exceptions import ValidationError
from app.domain.value_objects.common import TextSpan, YearRange

_FORBIDDEN_DOMAIN_IMPORTS = frozenset(
    {
        "fastapi",
        "sqlalchemy",
        "pydantic",
        "redis",
        "prosopo_core",
        "alembic",
        "starlette",
        "jwt",
        "argon2",
        "docx",
        "openpyxl",
        "httpx",
        "celery",
    }
)


def test_year_range_validation() -> None:
    assert YearRange(1795, 1797).min_year == 1795
    assert YearRange(1800, 1800).max_year == 1800
    assert YearRange(None, 1825).max_year == 1825

    with pytest.raises(ValidationError):
        YearRange(1820, 1810)


def test_text_span_validation() -> None:
    span = TextSpan(char_start=0, char_end=12)
    assert span.char_start == 0
    assert span.char_end == 12

    with pytest.raises(ValidationError):
        TextSpan(char_start=-1, char_end=5)

    with pytest.raises(ValidationError):
        TextSpan(char_start=5, char_end=5)


def test_person_entity_defaults() -> None:
    person = Person(
        id=uuid4(),
        workspace_id=uuid4(),
        surname="Трубецкой",
        surname_normalized="трубецкой",
        surname_phonetic="TRUPICKA",
    )
    assert person.is_merged is False
    assert person.core_id is None
    assert person.birth == YearRange()


def test_domain_layer_has_no_framework_imports() -> None:
    domain_root = Path(__file__).resolve().parents[2] / "app" / "domain"
    for py_file in domain_root.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_level = alias.name.split(".", maxsplit=1)[0]
                    assert top_level not in _FORBIDDEN_DOMAIN_IMPORTS, (
                        f"Forbidden import '{alias.name}' in {py_file}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level = node.module.split(".", maxsplit=1)[0]
                assert top_level not in _FORBIDDEN_DOMAIN_IMPORTS, (
                    f"Forbidden import '{node.module}' in {py_file}"
                )
