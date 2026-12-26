from app.domain.services.schema_builder import build_extraction_schema


def test_default_schema_has_strict_objects_and_no_empty_attributes() -> None:
    spec = build_extraction_schema({})

    assert spec.schema_name == "prosopography_chunk_extraction"
    root = spec.json_schema
    assert root["additionalProperties"] is False
    assert set(root["required"]) == {
        "persons",
        "institutions",
        "affiliations",
        "factoids",
        "relations",
    }

    person_schema = root["properties"]["persons"]["items"]
    assert person_schema["additionalProperties"] is False
    assert "attributes" not in person_schema["properties"]
    assert set(person_schema["required"]) == set(person_schema["properties"].keys())


def test_custom_attributes_events_and_prompt_hint_are_compiled() -> None:
    spec = build_extraction_schema(
        {
            "attributes": [
                "estate",
                {
                    "name": "rank",
                    "type": "string",
                    "enum": ["генерал-майор", "полковник"],
                    "description": "Воинский чин",
                },
                {"name": "serfs_count", "type": "integer"},
                "bad.key",
                "",
            ],
            "custom_events": ["exile", "arrest"],
            "institution_types": ["secret_society"],
            "relation_types": ["co_conspirator"],
            "system_prompt_hint": "Фокус на декабристах 1825 года.",
        }
    )

    assert spec.custom_attribute_names == ("estate", "rank", "serfs_count")
    assert "exile" in spec.factoid_types
    assert "arrest" in spec.factoid_types
    assert "secret_society" in spec.institution_types
    assert "co_conspirator" in spec.relation_types
    assert "Фокус на декабристах 1825 года." in spec.system_prompt

    person_schema = spec.json_schema["properties"]["persons"]["items"]
    attrs_schema = person_schema["properties"]["attributes"]
    assert attrs_schema["additionalProperties"] is False
    assert set(attrs_schema["required"]) == {"estate", "rank", "serfs_count"}
    assert attrs_schema["properties"]["rank"]["anyOf"][0]["enum"] == [
        "генерал-майор",
        "полковник",
    ]
    assert attrs_schema["properties"]["serfs_count"]["anyOf"][0]["type"] == "integer"
