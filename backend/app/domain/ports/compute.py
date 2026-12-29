from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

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
