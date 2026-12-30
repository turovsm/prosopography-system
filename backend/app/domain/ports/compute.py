import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.domain.exceptions import ValidationError
from app.domain.value_objects.common import ERDecision


@dataclass(frozen=True, slots=True)
class NormalizedTextWithMap:
    normalized: str
    offset_map: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class QuoteMatchResult:
    found: bool
    char_start: int
    char_end: int
    edit_distance: int
    similarity: float


class TextProcessorPort(Protocol):
    def normalize_historical_ru(self, text: str) -> str: ...

    def normalize_historical_ru_with_map(self, text: str) -> NormalizedTextWithMap: ...

    def encode_phonetic_ru(self, text: str) -> str: ...

    def find_quotes_batch(
        self,
        chunk_text: str,
        quotes: Sequence[str],
        *,
        max_error_ratio: float | None = None,
    ) -> list[QuoteMatchResult]: ...


@dataclass(frozen=True, slots=True)
class ERInputRecord:
    entity_id: int
    surname: str
    given_name: str = ""
    patronymic: str = ""
    surname_phonetic: str = ""
    birth_min: int | None = None
    birth_max: int | None = None
    death_min: int | None = None
    death_max: int | None = None
    context_hashes: tuple[int, ...] = ()
    is_new: bool = True


@dataclass(frozen=True, slots=True)
class ERRunConfig:
    auto_merge_threshold: float
    hitl_threshold: float
    chrono_window_years: int
    weight_name: float
    weight_date: float
    weight_context: float
    min_surname_jw: float


def validate_er_run_config(config: ERRunConfig) -> None:
    thresholds = (config.auto_merge_threshold, config.hitl_threshold, config.min_surname_jw)
    weights = (config.weight_name, config.weight_date, config.weight_context)
    if not all(
        isinstance(value, (float, int))
        and not isinstance(value, bool)
        and 0 <= value <= sys.float_info.max
        and math.isfinite(value)
        for value in (*thresholds, *weights)
    ):
        raise ValidationError(
            "ER parameters must be finite nonnegative numbers", code="invalid_er_config"
        )
    if max(thresholds) > 1 or config.hitl_threshold > config.auto_merge_threshold:
        raise ValidationError("Invalid ER thresholds", code="invalid_er_config")
    if type(config.chrono_window_years) is not int or not 0 <= config.chrono_window_years <= 32767:
        raise ValidationError("Invalid ER chronological window", code="invalid_er_config")
    if config.weight_name <= 0 or config.weight_name / max(weights) < 1e-9:
        raise ValidationError("Invalid relative ER name weight", code="invalid_er_config")


@dataclass(frozen=True, slots=True)
class ERMatchResult:
    left_id: int
    right_id: int
    total_score: float
    name_score: float
    date_score: float | None
    context_score: float | None
    decision: ERDecision


class EntityResolutionPort(Protocol):
    async def run_entity_resolution(
        self, records: Sequence[ERInputRecord], *, config: ERRunConfig
    ) -> list[ERMatchResult]: ...
