from app.domain.services.chunking import ChunkingConfig, chunk_document_text
from app.domain.value_objects.common import ChunkingStrategy


def _config(*, size: int = 200, overlap: int = 30) -> ChunkingConfig:
    return ChunkingConfig(
        chunk_size_chars=size,
        chunk_overlap_chars=overlap,
        auto_min_paragraphs=3,
        auto_max_median_paragraph_chars=1200,
        auto_entry_header_min_ratio=0.35,
    )


def test_auto_strategy_detects_biographical_dictionary_and_preserves_offsets() -> None:
    dictionary_text = (
        "Волконский С. Г. (1788–1865) — генерал-майор, участник Отечественной войны 1812 года.\n\n"
        "Трубецкой С. П. (1790–1860) — полковник лейб-гвардии Преображенского полка.\n\n"
        "Пестель П. И. (1793–1826) — полковник Вятского пехотного полка, глава Южного общества."
    )

    result = chunk_document_text(
        dictionary_text,
        strategy=ChunkingStrategy.AUTO,
        config=_config(size=120, overlap=20),
    )

    assert result.resolved_strategy is ChunkingStrategy.PARAGRAPH
    assert len(result.chunks) == 3
    for chunk in result.chunks:
        assert dictionary_text[chunk.span.char_start : chunk.span.char_end] == chunk.text


def test_auto_strategy_detects_continuous_prose_and_applies_overlap() -> None:
    prose = (
        "Зимой тысяча восемьсот двадцать пятого года в Петербурге сложилась напряжённая "
        "политическая обстановка. После известия о кончине императора Александра Первого "
        "в столице началось междуцарствие, которое продолжалось более двух недель. "
        "Офицеры гвардейских полков собирались на квартирах и обсуждали дальнейшие действия. "
        "Многие из них прошли заграничные походы и стремились к конституционным реформам."
    )

    result = chunk_document_text(
        prose,
        strategy=ChunkingStrategy.AUTO,
        config=_config(size=160, overlap=30),
    )

    assert result.resolved_strategy is ChunkingStrategy.SLIDING_WINDOW
    assert len(result.chunks) >= 3
    for chunk in result.chunks:
        assert prose[chunk.span.char_start : chunk.span.char_end] == chunk.text
    # Consecutive chunks overlap in character coordinates.
    assert result.chunks[1].span.char_start < result.chunks[0].span.char_end


def test_explicit_strategy_override_is_respected() -> None:
    text = "Первый абзац текста.\n\nВторой абзац текста.\n\nТретий абзац текста."
    result = chunk_document_text(
        text,
        strategy=ChunkingStrategy.PARAGRAPH,
        config=_config(size=500, overlap=20),
    )
    assert result.resolved_strategy is ChunkingStrategy.PARAGRAPH
    assert len(result.chunks) == 1
    assert text[result.chunks[0].span.char_start : result.chunks[0].span.char_end] == text
