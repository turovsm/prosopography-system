import re
from dataclasses import dataclass
from statistics import median

from app.domain.exceptions import ValidationError
from app.domain.value_objects.common import ChunkingStrategy, TextSpan

_PARAGRAPH_SPLIT_RE = re.compile(r"\r?\n[ \t]*\r?\n+")
_LINE_SPLIT_RE = re.compile(r"\r?\n+")
# Biographical dictionary entry signatures:
# - "Волконский С. Г." / "Волконскій, Сергѣй" / "ТРУБЕЦКОЙ"
# - Lifespan/date near header start: "(1788-1865)" or "род. 1795"
_ENTRY_HEADER_RE = re.compile(
    r"^(?:"
    r"[А-ЯЁІѲѴA-Z]{2,}(?:-[А-ЯЁІѲѴA-Z]{2,})?"
    r"|"
    r"[А-ЯЁІѲѴA-Z][а-яёіїѣѳѵa-z-]+(?:\s+[А-ЯЁІѲѴA-Z]\.|,\s+[А-ЯЁІѲѴA-Z])"
    r")"
)
_LIFESPAN_NEAR_START_RE = re.compile(
    r"(?:\(\s*(?:ок\.\s*)?\d{4}\s*[–—-]\s*(?:ок\.\s*)?\d{4}\s*\)|род\.\s*(?:в\s*)?\d{4})",
    re.IGNORECASE,
)
_SENTENCE_BOUNDARY_RE = re.compile(r"[.!?]\s+")


@dataclass(frozen=True, slots=True)
class ChunkingConfig:
    chunk_size_chars: int
    chunk_overlap_chars: int
    auto_min_paragraphs: int
    auto_max_median_paragraph_chars: int
    auto_entry_header_min_ratio: float

    def __post_init__(self) -> None:
        if self.chunk_size_chars <= 0:
            raise ValidationError("chunk_size_chars must be positive", code="invalid_chunk_config")
        if self.chunk_overlap_chars < 0 or self.chunk_overlap_chars >= self.chunk_size_chars:
            raise ValidationError(
                "chunk_overlap_chars must be in [0, chunk_size_chars)",
                code="invalid_chunk_config",
            )


@dataclass(frozen=True, slots=True)
class TextChunkSlice:
    chunk_index: int
    span: TextSpan
    text: str


@dataclass(frozen=True, slots=True)
class ChunkingResult:
    resolved_strategy: ChunkingStrategy
    chunks: tuple[TextChunkSlice, ...]


def _extract_non_empty_spans(text: str, splitter: re.Pattern[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    cursor = 0
    for match in splitter.finditer(text):
        seg_start, seg_end = _trim_span(text, cursor, match.start())
        if seg_end > seg_start:
            spans.append((seg_start, seg_end))
        cursor = match.end()
    seg_start, seg_end = _trim_span(text, cursor, len(text))
    if seg_end > seg_start:
        spans.append((seg_start, seg_end))
    return spans


def _trim_span(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _split_paragraphs(text: str) -> list[tuple[int, int]]:
    blank_line_spans = _extract_non_empty_spans(text, _PARAGRAPH_SPLIT_RE)
    if len(blank_line_spans) >= 2:
        return blank_line_spans
    # Fall back to single-newline entries if the source has one entry per line.
    line_spans = _extract_non_empty_spans(text, _LINE_SPLIT_RE)
    return line_spans if len(line_spans) > len(blank_line_spans) else blank_line_spans


def detect_chunking_strategy(text: str, config: ChunkingConfig) -> ChunkingStrategy:
    """Fast O(N) heuristic to distinguish dictionary/entry texts from continuous prose."""
    spans = _split_paragraphs(text)
    if len(spans) < config.auto_min_paragraphs:
        return ChunkingStrategy.SLIDING_WINDOW

    lengths = [end - start for start, end in spans]
    med_len = median(lengths)
    if med_len > config.auto_max_median_paragraph_chars:
        return ChunkingStrategy.SLIDING_WINDOW

    header_matches = 0
    for start, end in spans:
        head = text[start : min(end, start + 120)]
        if _ENTRY_HEADER_RE.match(head) or _LIFESPAN_NEAR_START_RE.search(head):
            header_matches += 1

    header_ratio = header_matches / len(spans)
    if header_ratio >= config.auto_entry_header_min_ratio:
        return ChunkingStrategy.PARAGRAPH

    return ChunkingStrategy.SLIDING_WINDOW


def _find_split_end(text: str, start: int, hard_end: int) -> int:
    if hard_end >= len(text):
        return len(text)
    window = text[start:hard_end]
    min_cut = len(window) // 2

    # Prefer cutting after a sentence boundary in the second half of the window.
    last_sentence_end = -1
    for match in _SENTENCE_BOUNDARY_RE.finditer(window):
        if match.end() >= min_cut:
            last_sentence_end = match.end()
    if last_sentence_end > 0:
        return start + last_sentence_end

    # Otherwise cut at the last whitespace in the second half.
    last_space = window.rfind(" ")
    if last_space >= min_cut:
        return start + last_space

    return hard_end


def _sliding_window_spans(
    text: str,
    region_start: int,
    region_end: int,
    config: ChunkingConfig,
) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    pos = region_start
    while pos < region_end:
        while pos < region_end and text[pos].isspace():
            pos += 1
        if pos >= region_end:
            break
        hard_end = min(pos + config.chunk_size_chars, region_end)
        raw_end = _find_split_end(text, pos, hard_end) if hard_end < region_end else region_end
        chunk_start, chunk_end = _trim_span(text, pos, raw_end)
        if chunk_end <= chunk_start:
            chunk_start, chunk_end = _trim_span(text, pos, hard_end)
            if chunk_end <= chunk_start:
                break
        spans.append((chunk_start, chunk_end))
        if chunk_end >= region_end:
            break
        next_pos = max(chunk_start + 1, chunk_end - config.chunk_overlap_chars)
        pos = next_pos
    return spans


def _paragraph_spans(text: str, config: ChunkingConfig) -> list[tuple[int, int]]:
    para_spans = _split_paragraphs(text)
    if not para_spans:
        return []

    packed: list[tuple[int, int]] = []
    cur_start: int | None = None
    cur_end: int | None = None

    for p_start, p_end in para_spans:
        p_len = p_end - p_start
        if p_len > config.chunk_size_chars:
            if cur_start is not None and cur_end is not None:
                packed.append((cur_start, cur_end))
                cur_start = None
                cur_end = None
            packed.extend(_sliding_window_spans(text, p_start, p_end, config))
            continue

        if cur_start is None or cur_end is None:
            cur_start, cur_end = p_start, p_end
        elif (p_end - cur_start) <= config.chunk_size_chars:
            cur_end = p_end
        else:
            packed.append((cur_start, cur_end))
            cur_start, cur_end = p_start, p_end

    if cur_start is not None and cur_end is not None:
        packed.append((cur_start, cur_end))

    return packed


def chunk_document_text(
    text: str,
    *,
    strategy: ChunkingStrategy,
    config: ChunkingConfig,
) -> ChunkingResult:
    if not text.strip():
        return ChunkingResult(
            resolved_strategy=(
                ChunkingStrategy.PARAGRAPH if strategy is ChunkingStrategy.AUTO else strategy
            ),
            chunks=(),
        )

    resolved: ChunkingStrategy = (
        detect_chunking_strategy(text, config) if strategy is ChunkingStrategy.AUTO else strategy
    )

    raw_spans = (
        _paragraph_spans(text, config)
        if resolved is ChunkingStrategy.PARAGRAPH
        else _sliding_window_spans(text, 0, len(text), config)
    )

    chunks = tuple(
        TextChunkSlice(
            chunk_index=idx,
            span=TextSpan(char_start=start, char_end=end),
            text=text[start:end],
        )
        for idx, (start, end) in enumerate(raw_spans)
    )
    return ChunkingResult(resolved_strategy=resolved, chunks=chunks)
