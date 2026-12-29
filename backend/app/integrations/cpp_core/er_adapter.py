import asyncio
import math
from collections.abc import Sequence
from dataclasses import asdict

import prosopo_core
from pydantic import ValidationError as SettingsError

from app.core.config import CppCoreSettings, EntityResolutionSettings
from app.domain.exceptions import ValidationError
from app.domain.ports.compute import ERInputRecord, ERMatchResult, ERRunConfig
from app.domain.value_objects.common import ERDecision

_DECISIONS = {
    prosopo_core.MatchDecision.HitlReview: ERDecision.HITL_REVIEW,
    prosopo_core.MatchDecision.AutoMerge: ERDecision.AUTO_MERGE,
}


def _year(value: int | None) -> int:
    if value is None:
        return int(prosopo_core.YEAR_UNKNOWN)
    if type(value) is not int or not -32767 <= value <= 32767:
        raise ValidationError("Invalid ER year", code="invalid_er_year")
    return value


def _record(record: ERInputRecord) -> prosopo_core.EntityRecord:
    if any(
        type(n) is not int or not 0 <= n < 2**64 for n in (record.entity_id, *record.context_hashes)
    ):
        raise ValidationError("Expected uint64 ER ID or hash", code="invalid_er_record")
    return prosopo_core.EntityRecord(
        entity_id=record.entity_id,
        surname=record.surname,
        given_name=record.given_name,
        patronymic=record.patronymic,
        surname_phonetic=record.surname_phonetic,
        birth_min=_year(record.birth_min),
        birth_max=_year(record.birth_max),
        death_min=_year(record.death_min),
        death_max=_year(record.death_max),
        context_hashes=list(record.context_hashes),
        is_new=record.is_new,
    )


class CppEntityResolutionAdapter:
    def __init__(self, settings: CppCoreSettings) -> None:
        self._settings = settings

    async def run_entity_resolution(
        self, records: Sequence[ERInputRecord], *, config: ERRunConfig
    ) -> list[ERMatchResult]:
        if len(records) > self._settings.max_er_batch_size:
            raise ValidationError(
                f"ER batch exceeds CPP__MAX_ER_BATCH_SIZE ({self._settings.max_er_batch_size})",
                code="cpp_er_batch_budget_exceeded",
            )
        try:
            EntityResolutionSettings.model_validate(asdict(config), strict=True)
        except SettingsError as exc:
            raise ValidationError("Invalid ER configuration", code="invalid_er_config") from exc
        if config.chrono_window_years > 32767 or not all(
            math.isfinite(weight)
            for weight in (config.weight_name, config.weight_date, config.weight_context)
        ):
            raise ValidationError("Invalid ER window or weights", code="invalid_er_config")
        if len(records) < 2:
            return []
        return await asyncio.to_thread(self._run_sync, tuple(records), config)

    def _run_sync(
        self, records: tuple[ERInputRecord, ...], config: ERRunConfig
    ) -> list[ERMatchResult]:
        if len({r.entity_id for r in records}) != len(records):
            raise ValidationError("Duplicate ER entity ID", code="duplicate_er_entity")
        native = [_record(r) for r in records]
        options = prosopo_core.ERConfig(**asdict(config), num_threads=self._settings.max_workers)
        try:
            matches = prosopo_core.run_entity_resolution(native, options)
        except ValueError as exc:
            raise ValidationError(str(exc), code="invalid_er_config") from exc
        return [
            ERMatchResult(
                left_id=m.left_id,
                right_id=m.right_id,
                total_score=m.total_score,
                name_score=m.name_score,
                date_score=None if m.date_score < 0 else m.date_score,
                context_score=None if m.context_score < 0 else m.context_score,
                decision=_DECISIONS[m.decision],
            )
            for m in matches
        ]
