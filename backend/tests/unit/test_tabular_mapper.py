import pytest

from app.domain.exceptions import ValidationError
from app.domain.services.tabular_mapper import map_tabular_rows_to_extraction


def test_map_russian_tabular_rows_with_fio_years_and_typed_attributes() -> None:
    rows = [
        {
            "ФИО": "Волконский Сергей Григорьевич",
            "год_рождения": "ок. 1788",
            "год_смерти": "1865",
            "полк": "Кавалергардский полк",
            "должность": "генерал-майор",
            "годы_службы": "1812–1825",
            "сословие": "дворянство",
            "крестьяне": "1500",
            "событие": "Участник Отечественной войны 1812 года",
            "тип_события": "military",
        },
        {
            "surname": "Пестель",
            "given_name": "Павел",
            "patronymic": "Иванович",
            "birth_year": "1793",
            "death_year": "1826",
            "institution": "Кавалергардский полк",
            "role_title": "полковник",
        },
    ]

    result = map_tabular_rows_to_extraction(
        rows,
        schema_config={
            "attributes": [
                {"name": "сословие", "type": "string"},
                {"name": "крестьяне", "type": "integer"},
            ]
        },
    )

    assert len(result.persons) == 2
    p0 = result.persons[0]
    assert p0.surname == "Волконский"
    assert p0.given_name == "Сергей"
    assert p0.patronymic == "Григорьевич"
    assert (p0.birth_year_min, p0.birth_year_max) == (1788, 1788)
    assert (p0.death_year_min, p0.death_year_max) == (1865, 1865)
    assert p0.attributes == {"сословие": "дворянство", "крестьяне": 1500}

    assert len(result.institutions) == 1
    assert result.institutions[0].name == "Кавалергардский полк"

    assert len(result.affiliations) == 2
    assert result.affiliations[0].person_patronymic == "Григорьевич"
    assert (result.affiliations[0].start_year, result.affiliations[0].end_year) == (1812, 1825)

    assert len(result.factoids) == 2
    assert result.factoids[0].person_patronymic == "Григорьевич"
    assert result.factoids[0].factoid_type == "military"
    assert result.factoids[0].summary == "Участник Отечественной войны 1812 года"
    assert "ФИО: Волконский Сергей Григорьевич" in result.factoids[0].quote
    assert result.factoids[1].factoid_type == "career"


def test_tabular_mapper_alias_precedence_and_crlf_normalization() -> None:
    rows = [
        {
            "notes": "Второстепенная заметка",
            "summary": "Первая строка\r\nВторая строка",
            "surname": "Иванов",
        }
    ]
    result = map_tabular_rows_to_extraction(rows, schema_config={})
    assert len(result.factoids) == 1
    assert result.factoids[0].summary == "Первая строка\nВторая строка"
    assert "\r\n" not in result.factoids[0].quote


@pytest.mark.parametrize(
    ("attr_name", "attr_def", "bad_value"),
    [
        ("serfs", {"name": "serfs", "type": "integer"}, "--1"),
        ("serfs", {"name": "serfs", "type": "integer"}, "²"),
        ("serfs", {"name": "serfs", "type": "integer"}, "1500 чел."),
        ("score", {"name": "score", "type": "number"}, "NaN"),
        ("noble", {"name": "noble", "type": "boolean"}, "maybe"),
        ("estate", {"name": "estate", "type": "string", "enum": ["дворянство"]}, "мещанство"),
    ],
)
def test_tabular_mapper_rejects_invalid_typed_attribute_values(
    attr_name: str,
    attr_def: dict[str, object],
    bad_value: str,
) -> None:
    rows = [{"surname": "Иванов", attr_name: bad_value}]
    with pytest.raises(ValidationError) as exc_info:
        map_tabular_rows_to_extraction(rows, schema_config={"attributes": [attr_def]})
    assert exc_info.value.code == "invalid_tabular_attribute_value"
