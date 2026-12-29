import pytest

import prosopo_core as pc


def test_text_norm_and_sellers_bindings() -> None:
    assert (
        pc.normalize_historical_ru("Ивановъ Петръ Сергѣевичъ")
        == "иванов петр сергеевич"
    )

    mapped = pc.normalize_historical_ru_with_map("  Въ  Москвѣ  ")
    assert mapped.text == "в москве"
    assert len(mapped.text) == len(mapped.norm_to_orig)
    assert mapped.norm_to_orig == [2, 4, 6, 7, 8, 9, 10, 11]

    assert pc.phonetic_code_ru("Ѳедоровъ") == pc.phonetic_code_ru("Фёдоров")

    chunk = "Ивановъ Петръ родился въ 1802 г. въ Москвѣ."
    match = pc.find_quote_offset(chunk, "родился в 1802 г. в Москве")
    assert match is not None
    assert match.edit_distance == 0
    assert match.similarity == pytest.approx(1.0)
    assert chunk[match.char_start : match.char_end] == "родился въ 1802 г. въ Москвѣ"

    batch = pc.find_quote_offsets_batch(
        chunk,
        ["родился в 1802 г.", "отсутствующая фраза", "Петр", "Москве"],
        num_threads=2,
    )
    assert len(batch) == 4
    assert batch[0] is not None
    assert batch[1] is None
    assert batch[2] is not None
    assert batch[3] is not None

    with pytest.raises(ValueError):
        pc.find_quote_offset(chunk, "Петр", chunk_base_u32_offset=-1)


def test_entity_resolution_bindings() -> None:
    assert pc.jaro_winkler("волконский", "валконский") == pytest.approx(0.89, abs=1e-9)

    records = [
        pc.EntityRecord(
            entity_id=1,
            surname="Ивановъ",
            given_name="Петръ",
            patronymic="Сергѣевичъ",
            birth_min=1795,
            birth_max=1797,
            context_hashes=[100, 200],
        ),
        pc.EntityRecord(
            entity_id=2,
            surname="Иванов",
            given_name="П.",
            patronymic="С.",
            birth_min=1796,
            birth_max=1796,
            context_hashes=[100, 200, 300],
        ),
    ]

    matches = pc.run_entity_resolution(records, pc.ERConfig(num_threads=2))
    assert len(matches) == 1
    assert matches[0].left_id == 1
    assert matches[0].right_id == 2
    assert matches[0].decision == pc.MatchDecision.AutoMerge
    assert matches[0].date_score == pytest.approx(1.0)
    assert matches[0].context_score == pytest.approx(2.0 / 3.0)

    with pytest.raises(ValueError):
        pc.run_entity_resolution(records, pc.ERConfig(weight_name=0.0))


def test_graph_analytics_bindings() -> None:
    edges = [
        pc.WeightedEdge(u=1, v=2, weight=2.0),
        pc.WeightedEdge(u=2, v=3, weight=2.0),
        pc.WeightedEdge(u=1, v=3, weight=2.0),
        pc.WeightedEdge(u=4, v=5, weight=2.0),
        pc.WeightedEdge(u=5, v=6, weight=2.0),
        pc.WeightedEdge(u=4, v=6, weight=2.0),
        pc.WeightedEdge(u=3, v=4, weight=0.5),
    ]
    affiliations = [
        pc.AffiliationRecord(
            person_id=1, institution_id=100, start_year=1815, end_year=1820
        ),
        pc.AffiliationRecord(
            person_id=2, institution_id=100, start_year=1818, end_year=1825
        ),
    ]

    graph = pc.build_csr_graph(
        edges, affiliations, pc.GraphBuildConfig(projection_weight=0.5)
    )
    assert graph.node_count == 6
    assert graph.edge_count == 7

    analytics = pc.compute_graph_analytics(
        graph,
        bc_config=pc.BetweennessConfig(normalized=True, num_threads=2),
    )
    assert analytics.node_ids == [1, 2, 3, 4, 5, 6]
    assert sum(analytics.pagerank) == pytest.approx(1.0, abs=1e-6)
    assert analytics.betweenness[2] > analytics.betweenness[0]
    assert analytics.num_communities == 2
    assert analytics.modularity > 0.3
