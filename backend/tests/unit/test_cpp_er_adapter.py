from dataclasses import FrozenInstanceError, asdict, replace
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import prosopo_core
import pytest

from app.core.config import CppCoreSettings
from app.domain.exceptions import ValidationError
from app.domain.ports.compute import ERInputRecord, ERMatchResult, ERRunConfig
from app.domain.value_objects.common import ERDecision
from app.integrations.cpp_core.er_adapter import CppEntityResolutionAdapter

CONFIG = ERRunConfig(0.90, 0.65, 15, 0.55, 0.25, 0.20, 0.80)
RECORDS = tuple(ERInputRecord(i, "Иванов", "Иван", "Иванович") for i in (3, 1, 2))


async def test_batch_budget_and_shortcuts(monkeypatch: pytest.MonkeyPatch) -> None:
    native = Mock(return_value=[])
    monkeypatch.setattr(prosopo_core, "run_entity_resolution", native)
    adapter = CppEntityResolutionAdapter(CppCoreSettings(max_er_batch_size=2))
    for n in (0, 1):
        assert await adapter.run_entity_resolution(RECORDS[:n], config=CONFIG) == []
    with pytest.raises(ValidationError) as err:
        await adapter.run_entity_resolution(RECORDS, config=CONFIG)
    assert err.value.code == "cpp_er_batch_budget_exceeded"
    native.assert_not_called()
    await adapter.run_entity_resolution(RECORDS[:2], config=CONFIG)
    native.assert_called_once()


@pytest.mark.parametrize("size", [0, 1, 2])
@pytest.mark.parametrize(
    "config",
    [
        replace(CONFIG, chrono_window_years=32768),
        replace(CONFIG, chrono_window_years=-1),
        replace(CONFIG, auto_merge_threshold=0.5),
        replace(CONFIG, hitl_threshold=-1),
        replace(CONFIG, min_surname_jw=float("nan")),
        replace(CONFIG, weight_context=-0.1),
        replace(CONFIG, weight_date=float("inf")),
        replace(CONFIG, weight_name=float("inf")),
        replace(CONFIG, weight_name=1e-20),
    ],
)
async def test_invalid_config_even_on_short_batch(size: int, config: ERRunConfig) -> None:
    with pytest.raises(ValidationError) as err:
        await CppEntityResolutionAdapter(CppCoreSettings()).run_entity_resolution(
            RECORDS[:size], config=config
        )
    assert err.value.code == "invalid_er_config"


@pytest.mark.parametrize(
    "record",
    [
        replace(RECORDS[0], entity_id=-1),
        replace(RECORDS[0], context_hashes=(2**64,)),
        replace(RECORDS[0], birth_min=-32768),
        replace(RECORDS[0], death_max=32768),
        RECORDS[1],
    ],
)
async def test_invalid_record(record: ERInputRecord) -> None:
    with pytest.raises(ValidationError):
        await CppEntityResolutionAdapter(CppCoreSettings()).run_entity_resolution(
            [record, RECORDS[1]], config=CONFIG
        )


async def test_native_mapping_and_worker_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    thread = get_ident()
    config = ERRunConfig(0.85, 0.5, 32767, 1, 0.1, 0.3, 0.75)

    def run(
        rows: list[prosopo_core.EntityRecord], options: prosopo_core.ERConfig
    ) -> list[SimpleNamespace]:
        assert get_ident() != thread
        assert options.num_threads == 3
        assert all(getattr(options, k) == v for k, v in asdict(config).items())
        a, b = rows
        assert (a.birth_min, a.birth_max, a.death_min, a.death_max) == (
            prosopo_core.YEAR_UNKNOWN,
        ) * 4
        assert (b.birth_min, b.birth_max, b.death_min, b.death_max) == (-1, 0, 50, 51)
        assert b.context_hashes == [0, 2**64 - 1] and not b.is_new
        assert b.surname_phonetic == "ABC" and b.entity_id == 1
        return [
            SimpleNamespace(
                left_id=1,
                right_id=3,
                total_score=0.8,
                name_score=0.9,
                date_score=0.0,
                context_score=-2.0,
                decision=prosopo_core.MatchDecision.HitlReview,
            )
        ]

    monkeypatch.setattr(prosopo_core, "run_entity_resolution", run)
    adapter = CppEntityResolutionAdapter(CppCoreSettings(max_workers=3))
    record = replace(
        RECORDS[1],
        birth_min=-1,
        birth_max=0,
        death_min=50,
        death_max=51,
        context_hashes=(0, 2**64 - 1),
        is_new=False,
        surname_phonetic="ABC",
    )
    assert await adapter.run_entity_resolution([RECORDS[0], record], config=config) == [
        ERMatchResult(1, 3, 0.8, 0.9, 0.0, None, ERDecision.HITL_REVIEW)
    ]


async def test_native_matching_decisions_and_order() -> None:
    adapter = CppEntityResolutionAdapter(CppCoreSettings(max_workers=1))
    results = await adapter.run_entity_resolution(RECORDS, config=CONFIG)
    assert [(r.left_id, r.right_id) for r in results] == [(1, 2), (1, 3), (2, 3)]
    assert all(
        r.decision == ERDecision.AUTO_MERGE and r.date_score is None and r.context_score is None
        for r in results
    )
    assert results == await CppEntityResolutionAdapter(
        CppCoreSettings(max_workers=4)
    ).run_entity_resolution(RECORDS, config=CONFIG)
    initials = [replace(r, given_name="И.") for r in RECORDS[:2]]
    matches = await adapter.run_entity_resolution(initials, config=CONFIG)
    assert matches[0].decision == ERDecision.HITL_REVIEW
    assert (
        await adapter.run_entity_resolution(
            [replace(r, is_new=False) for r in RECORDS], config=CONFIG
        )
        == []
    )
    disjoint = [replace(r, context_hashes=(r.entity_id,)) for r in RECORDS[:2]]
    assert (await adapter.run_entity_resolution(disjoint, config=CONFIG))[0].context_score == 0
    for value in (CONFIG, RECORDS[0], results[0]):
        with pytest.raises(FrozenInstanceError):
            value.__setattr__(next(iter(asdict(value))), 0)


async def test_native_validation_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        prosopo_core, "run_entity_resolution", Mock(side_effect=ValueError("invalid"))
    )
    with pytest.raises(ValidationError, match="invalid"):
        await CppEntityResolutionAdapter(CppCoreSettings()).run_entity_resolution(
            RECORDS, config=CONFIG
        )
