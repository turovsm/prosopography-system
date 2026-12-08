#include "prosopography/text_norm.h"

#include <gtest/gtest.h>

#include <array>
#include <string>
#include <string_view>
#include <vector>

namespace prosopo {
namespace {

TEST(TextNormTest, Utf8ToUtf32_ValidSequencesAndBoundaries) {
    EXPECT_TRUE(utf8_to_utf32("").empty());
    EXPECT_EQ(utf8_to_utf32("Hello, 1825!"), U"Hello, 1825!");

    // Embedded NUL byte (U+0000) and upper ASCII boundary (U+007F)
    constexpr std::string_view with_nul("\x00\x7F", 2);
    const std::u32string nul_res = utf8_to_utf32(with_nul);
    ASSERT_EQ(nul_res.size(), 2U);
    EXPECT_EQ(nul_res[0], 0x0000U);
    EXPECT_EQ(nul_res[1], 0x007FU);

    // 2-byte sequences (U+0080..U+07FF): boundaries + Cyrillic, guillemets, yat
    EXPECT_EQ(utf8_to_utf32("\xC2\x80"), std::u32string(1, 0x0080U));
    EXPECT_EQ(utf8_to_utf32("\xDF\xBF"), std::u32string(1, 0x07FFU));
    const std::u32string two_byte = utf8_to_utf32("Ивановъ «ѣ»");
    EXPECT_EQ(two_byte, U"Ивановъ «ѣ»");
    EXPECT_EQ(two_byte.size(), 11U);

    // 3-byte sequences (U+0800..U+FFFF): boundaries + em-dash, numero, ruble
    EXPECT_EQ(utf8_to_utf32("\xE0\xA0\x80"), std::u32string(1, 0x0800U));
    EXPECT_EQ(utf8_to_utf32("\xED\x9F\xBF"), std::u32string(1, 0xD7FFU));
    EXPECT_EQ(utf8_to_utf32("\xEE\x80\x80"), std::u32string(1, 0xE000U));
    EXPECT_EQ(utf8_to_utf32("\xEF\xBF\xBF"), std::u32string(1, 0xFFFFU));

    const std::u32string three_byte = utf8_to_utf32("— № ₽");
    ASSERT_EQ(three_byte.size(), 5U);
    EXPECT_EQ(three_byte[0], 0x2014U);
    EXPECT_EQ(three_byte[2], 0x2116U);
    EXPECT_EQ(three_byte[4], 0x20BDU);

    // 4-byte sequences (U+10000..U+10FFFF): boundaries + scroll emoji (U+1F4DC)
    EXPECT_EQ(utf8_to_utf32("\xF0\x90\x80\x80"), std::u32string(1, 0x10000U));
    EXPECT_EQ(utf8_to_utf32("\xF4\x8F\xBF\xBF"), std::u32string(1, 0x10FFFFU));
    EXPECT_EQ(utf8_to_utf32("\xF0\x9F\x93\x9C"), std::u32string(1, 0x1F4DCU));
}

TEST(TextNormTest, Utf8ToUtf32_MalformedInput) {
    // Truncated multi-byte sequences at EOF
    EXPECT_EQ(utf8_to_utf32("\xD0"), U"\uFFFD");
    EXPECT_EQ(utf8_to_utf32("\xE2\x80"), U"\uFFFD\uFFFD");
    EXPECT_EQ(utf8_to_utf32("\xF0\x9F\x93"), U"\uFFFD\uFFFD\uFFFD");

    // Lone continuation bytes and invalid leading bytes
    EXPECT_EQ(utf8_to_utf32("\x80\xBF"), U"\uFFFD\uFFFD");
    EXPECT_EQ(utf8_to_utf32("\xF8\xFF"), U"\uFFFD\uFFFD");

    // Bad continuation byte mid-sequence (ASCII byte after error must survive)
    EXPECT_EQ(utf8_to_utf32("\xD0\x20"), U"\uFFFD ");
    EXPECT_EQ(utf8_to_utf32("\xE2\x80\x20"), U"\uFFFD\uFFFD ");
    EXPECT_EQ(utf8_to_utf32("\xF0\x9F\x20\x9C"), U"\uFFFD\uFFFD \uFFFD");

    // Overlong encodings (2, 3, and 4 bytes)
    EXPECT_EQ(utf8_to_utf32("\xC0\xAF"), U"\uFFFD\uFFFD");
    EXPECT_EQ(utf8_to_utf32("\xE0\x80\xAF"), U"\uFFFD\uFFFD\uFFFD");
    EXPECT_EQ(utf8_to_utf32("\xF0\x80\x80\xAF"), U"\uFFFD\uFFFD\uFFFD\uFFFD");

    // UTF-16 surrogates (U+D800 and U+DFFF)
    EXPECT_EQ(utf8_to_utf32("\xED\xA0\x80"), U"\uFFFD\uFFFD\uFFFD");
    EXPECT_EQ(utf8_to_utf32("\xED\xBF\xBF"), U"\uFFFD\uFFFD\uFFFD");

    // Above U+10FFFF (U+110000)
    EXPECT_EQ(utf8_to_utf32("\xF4\x90\x80\x80"), U"\uFFFD\uFFFD\uFFFD\uFFFD");

    // Resync to valid multi-byte Cyrillic immediately after invalid byte
    EXPECT_EQ(utf8_to_utf32("\xFF" "АБ"), U"\uFFFDАБ");
}

TEST(TextNormTest, Utf32ToUtf8_ValidBoundariesAndInvalidCodepoints) {
    EXPECT_TRUE(utf32_to_utf8(U"").empty());

    const std::string original = "Ивановъ — № 12 ₽ \xF0\x9F\x93\x9C";
    EXPECT_EQ(utf32_to_utf8(utf8_to_utf32(original)), original);

    // Exact encoding boundaries
    const std::u32string boundaries = {
        0x0000U, 0x007FU, 0x0080U, 0x07FFU, 0x0800U,
        0xD7FFU, 0xE000U, 0xFFFFU, 0x10000U, 0x10FFFFU
    };
    EXPECT_EQ(utf8_to_utf32(utf32_to_utf8(boundaries)), boundaries);

    // Invalid codepoints (surrogate boundaries and > U+10FFFF) become U+FFFD
    const std::u32string invalid = {0xD800U, 0xDFFFU, 0x110000U, 0xFFFFFFFFU};
    EXPECT_EQ(utf32_to_utf8(invalid), "\xEF\xBF\xBD\xEF\xBF\xBD\xEF\xBF\xBD\xEF\xBF\xBD");
}

TEST(TextNormTest, NormalizeHistoricalRu_PreReformLettersAndCase) {
    EXPECT_EQ(
        normalize_historical_ru_with_map("Ивановъ Петръ Сергѣевичъ").text,
        U"иванов петр сергеевич"
    );
    EXPECT_EQ(
        normalize_historical_ru_with_map("ИВАНОВЪ ПЕТРЪ СЕРГѢЕВИЧЪ").text,
        U"иванов петр сергеевич"
    );
    EXPECT_EQ(
        normalize_historical_ru_with_map("Ѳедоръ и ѳедоръ").text,
        U"федор и федор"
    );
    EXPECT_EQ(
        normalize_historical_ru_with_map("Іванъ, Їисусъ, Сѵнодъ").text,
        U"иван, иисус, синод"
    );
    EXPECT_EQ(
        normalize_historical_ru_with_map("Ёлка и ёжикъ").text,
        U"елка и ежик"
    );
    EXPECT_EQ(
        normalize_historical_ru_with_map("St. Petersburg, 1825!").text,
        U"st. petersburg, 1825!"
    );
}

TEST(TextNormTest, NormalizeHistoricalRu_HardSignEdgeCases) {
    // Medial hard sign preserved; final stripped before space, comma, hyphen, and period
    EXPECT_EQ(
        normalize_historical_ru_with_map(
            "Объявленіе о съѣздѣ въ Москвѣ, изъ-за непогоды."
        ).text,
        U"объявление о съезде в москве, из-за непогоды."
    );
    // Uppercase medial 'Ъ' lowercased and preserved; uppercase final 'Ъ' stripped
    EXPECT_EQ(
        normalize_historical_ru_with_map("ОБЪЯВЛЕНІЕ О СЪѢЗДѢ ВЪ МОСКВѢ").text,
        U"объявление о съезде в москве"
    );
    // Final hard sign before quotes/parentheses/semicolon
    EXPECT_EQ(
        normalize_historical_ru_with_map("(Петръ); «Иванъ»!").text,
        U"(петр); «иван»!"
    );
    // Single-character inputs and isolated hard signs
    EXPECT_TRUE(normalize_historical_ru_with_map("ъ").text.empty());
    EXPECT_TRUE(normalize_historical_ru_with_map("Ъ").text.empty());
    EXPECT_EQ(normalize_historical_ru_with_map("Ѣ").text, U"е");
    EXPECT_EQ(normalize_historical_ru_with_map("а ъ б").text, U"а б");
    EXPECT_EQ(normalize_historical_ru_with_map("ъ а").text, U"а");
    EXPECT_EQ(normalize_historical_ru_with_map("а ъ").text, U"а");
}

TEST(TextNormTest, NormalizeHistoricalRu_WhitespaceCollapsing) {
    // ASCII whitespace + NBSP (U+00A0) + Thin Space (U+2009) + Narrow NBSP (U+202F) + Ideographic (U+3000)
    const NormalizedText res = normalize_historical_ru_with_map(
        "  \tПетръ\r\n\xC2\xA0\xE2\x80\x89\xE2\x80\xAF\xE3\x80\x80Ивановъ  "
    );
    EXPECT_EQ(res.text, U"петр иванов");
    EXPECT_EQ(res.text.size(), res.norm_to_orig.size());

    const NormalizedText empty_res = normalize_historical_ru_with_map("");
    EXPECT_TRUE(empty_res.text.empty());
    EXPECT_TRUE(empty_res.norm_to_orig.empty());

    const NormalizedText only_spaces =
        normalize_historical_ru_with_map("   \t\r\n\xC2\xA0\xE2\x80\x89  ");
    EXPECT_TRUE(only_spaces.text.empty());
    EXPECT_TRUE(only_spaces.norm_to_orig.empty());
}

TEST(TextNormTest, NormalizeHistoricalRu_OffsetMapAccuracy) {
    // UTF-32 indices of "  Въ  Москвѣ  ":
    // 0:' ', 1:' ', 2:'В', 3:'ъ', 4:' ', 5:' ', 6:'М', 7:'о', 8:'с', 9:'к', 10:'в', 11:'ѣ', 12:' ', 13:' '
    const NormalizedText res = normalize_historical_ru_with_map("  Въ  Москвѣ  ");

    EXPECT_EQ(res.text, U"в москве");
    ASSERT_EQ(res.norm_to_orig.size(), res.text.size());

    const std::vector<int32_t> expected_offsets = {2, 4, 6, 7, 8, 9, 10, 11};
    EXPECT_EQ(res.norm_to_orig, expected_offsets);
}

TEST(TextNormTest, NormalizeHistoricalRu_MalformedUtf8DoesNotCrash) {
    const NormalizedText res = normalize_historical_ru_with_map("Петръ \xFF\xFE Ивановъ");
    EXPECT_EQ(res.text, U"петр \uFFFD\uFFFD иванов");
    ASSERT_EQ(res.norm_to_orig.size(), res.text.size());
    EXPECT_EQ(res.norm_to_orig.front(), 0);
    EXPECT_EQ(res.norm_to_orig.back(), 14);
}

TEST(TextNormTest, NormalizeHistoricalRu_Utf8MatchesWithMap) {
    constexpr std::array<std::string_view, 7> samples = {
        "",
        "   ",
        "ъ",
        "ИВАНОВЪ Петръ Сергѣевичъ",
        "Объявленіе о съѣздѣ въ Москвѣ, изъ-за непогоды.",
        "  \tѲедоръ\xC2\xA0  Сѵнодъ  ",
        "а ъ б"
    };

    for (const std::string_view sample : samples) {
        const NormalizedText mapped = normalize_historical_ru_with_map(sample);
        EXPECT_EQ(normalize_historical_ru(sample), utf32_to_utf8(mapped.text));
    }
}

} // namespace
} // namespace prosopo