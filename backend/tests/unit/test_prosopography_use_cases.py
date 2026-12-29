import math

import pytest

from app.application.dto.prosopography import UNSET
from app.application.use_cases.prosopography import (
    resolve_unset,
    validate_and_sanitize_attributes,
    validate_confidence,
    validate_positive_weight,
    validate_year_range,
)
from app.domain.exceptions import ValidationError


def test_validate_and_sanitize_attributes_enforces_schema_and_allows_adhoc_scalars() -> None:
    schema_config = {
        "attributes": [
            {"name": "estate", "type": "string", "enum": ["дворянство", "мещанство"]},
            {"name": "serfs", "type": "integer"},
            {"name": "score", "type": "number"},
            {"name": "exiled", "type": "boolean"},
        ]
    }
    cleaned = validate_and_sanitize_attributes(
        {
            "estate": " дворянство ",
            "serfs": 1200,
            "score": 0.85,
            "exiled": True,
            "researcher_note": " Проверено по ГАРФ ",
            "cleared_field": None,
        },
        schema_config=schema_config,
    )
    assert cleaned == {
        "estate": "дворянство",
        "serfs": 1200,
        "score": 0.85,
        "exiled": True,
        "researcher_note": "Проверено по ГАРФ",
    }


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        ({"estate": "купечество"}, "invalid_attribute_value"),
        ({"serfs": True}, "invalid_attribute_value"),
        ({"serfs": "1200"}, "invalid_attribute_value"),
        ({"score": math.nan}, "invalid_attribute_value"),
        ({"exiled": "yes"}, "invalid_attribute_value"),
        ({"adhoc_list": [1, 2, 3]}, "invalid_attribute_value"),
        ({"adhoc_inf": math.inf}, "invalid_attribute_value"),
        ({"": "blank_key"}, "invalid_attribute_key"),
    ],
)
def test_validate_and_sanitize_attributes_rejects_invalid_inputs(
    payload: dict[str, object],
    expected_code: str,
) -> None:
    schema_config = {
        "attributes": [
            {"name": "estate", "type": "string", "enum": ["дворянство"]},
            {"name": "serfs", "type": "integer"},
            {"name": "score", "type": "number"},
            {"name": "exiled", "type": "boolean"},
        ]
    }
    with pytest.raises(ValidationError) as exc_info:
        validate_and_sanitize_attributes(payload, schema_config=schema_config)
    assert exc_info.value.code == expected_code


def test_year_range_weight_confidence_and_unset_helpers() -> None:
    assert validate_year_range(1788, 1865).min_year == 1788
    with pytest.raises(ValidationError) as yr_exc:
        validate_year_range(1865, 1788)
    assert yr_exc.value.code == "invalid_year_range"

    assert validate_positive_weight(1.5) == 1.5
    with pytest.raises(ValidationError):
        validate_positive_weight(0.0)
    with pytest.raises(ValidationError):
        validate_positive_weight(math.nan)

    assert validate_confidence(0.9) == 0.9
    with pytest.raises(ValidationError):
        validate_confidence(1.5)

    assert resolve_unset(UNSET, 1825) == 1825
    assert resolve_unset(None, 1825) is None
    assert resolve_unset(1826, 1825) == 1826


def test_validate_and_sanitize_attributes_falls_back_to_string_for_unsupported_types() -> None:
    schema_config = {
        "attributes": [
            {"name": "event_date", "type": "date", "enum": ["1825-12-14"]},
        ]
    }
    assert validate_and_sanitize_attributes(
        {"event_date": " 1825-12-14 "},
        schema_config=schema_config,
    ) == {"event_date": "1825-12-14"}
    with pytest.raises(ValidationError) as type_exc:
        validate_and_sanitize_attributes({"event_date": 1825}, schema_config=schema_config)
    assert type_exc.value.code == "invalid_attribute_value"
    with pytest.raises(ValidationError) as enum_exc:
        validate_and_sanitize_attributes({"event_date": "1826-01-01"}, schema_config=schema_config)
    assert enum_exc.value.code == "invalid_attribute_value"
