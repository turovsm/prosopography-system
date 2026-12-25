from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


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
