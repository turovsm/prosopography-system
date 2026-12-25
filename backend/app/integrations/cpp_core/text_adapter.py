from collections.abc import Sequence

import prosopo_core

from app.core.config import CppCoreSettings
from app.domain.exceptions import ValidationError
from app.domain.ports.compute import NormalizedTextWithMap, QuoteMatchResult


class CppTextProcessorAdapter:
    """Adapter around prosopo_core enforcing CppCoreSettings work budgets."""

    def __init__(self, settings: CppCoreSettings) -> None:
        self._settings = settings

    def normalize_historical_ru(self, text: str) -> str:
        return str(prosopo_core.normalize_historical_ru(text))

    def normalize_historical_ru_with_map(self, text: str) -> NormalizedTextWithMap:
        if len(text) > self._settings.max_chunk_chars:
            raise ValidationError(
                f"Text length ({len(text)}) exceeds CPP__MAX_CHUNK_CHARS "
                f"({self._settings.max_chunk_chars})",
                code="cpp_chunk_budget_exceeded",
            )
        result = prosopo_core.normalize_historical_ru_with_map(text)
        return NormalizedTextWithMap(
            normalized=str(result.normalized),
            offset_map=tuple(int(idx) for idx in result.offset_map),
        )

    def encode_phonetic_ru(self, text: str) -> str:
        return str(prosopo_core.phonetic_code_ru(text))

    def find_quotes_batch(
        self,
        chunk_text: str,
        quotes: Sequence[str],
        *,
        max_error_ratio: float | None = None,
    ) -> list[QuoteMatchResult]:
        if len(chunk_text) > self._settings.max_chunk_chars:
            raise ValidationError(
                f"Chunk length ({len(chunk_text)}) exceeds CPP__MAX_CHUNK_CHARS "
                f"({self._settings.max_chunk_chars})",
                code="cpp_chunk_budget_exceeded",
            )
        if len(quotes) > self._settings.max_quotes_per_batch:
            raise ValidationError(
                f"Quote batch size ({len(quotes)}) exceeds CPP__MAX_QUOTES_PER_BATCH "
                f"({self._settings.max_quotes_per_batch})",
                code="cpp_quote_batch_budget_exceeded",
            )
        for quote in quotes:
            if len(quote) > self._settings.max_quote_chars:
                raise ValidationError(
                    f"Quote length ({len(quote)}) exceeds CPP__MAX_QUOTE_CHARS "
                    f"({self._settings.max_quote_chars})",
                    code="cpp_quote_length_budget_exceeded",
                )

        if not quotes:
            return []

        ratio = (
            self._settings.default_quote_error_ratio if max_error_ratio is None else max_error_ratio
        )
        raw_matches = prosopo_core.find_quote_offsets_batch(
            chunk_text,
            list(quotes),
            chunk_base_u32_offset=0,
            max_error_ratio=ratio,
            num_threads=self._settings.max_workers,
        )
        results: list[QuoteMatchResult] = []
        for match in raw_matches:
            if match is None:
                results.append(
                    QuoteMatchResult(
                        found=False,
                        char_start=0,
                        char_end=0,
                        edit_distance=0,
                        similarity=0.0,
                    )
                )
            else:
                results.append(
                    QuoteMatchResult(
                        found=True,
                        char_start=int(match.char_start),
                        char_end=int(match.char_end),
                        edit_distance=int(match.edit_distance),
                        similarity=float(match.similarity),
                    )
                )
        return results
