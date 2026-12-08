#include "prosopography/text_norm.h"

#include <array>
#include <gtest/gtest.h>
#include <limits>
#include <stdexcept>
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
    EXPECT_EQ(utf8_to_utf32("\xFF"
                            "АБ"),
              U"\uFFFDАБ");
}

TEST(TextNormTest, Utf32ToUtf8_ValidBoundariesAndInvalidCodepoints) {
    EXPECT_TRUE(utf32_to_utf8(U"").empty());

    const std::string original = "Ивановъ — № 12 ₽ \xF0\x9F\x93\x9C";
    EXPECT_EQ(utf32_to_utf8(utf8_to_utf32(original)), original);

    // Exact encoding boundaries
    const std::u32string boundaries = {0x0000U, 0x007FU, 0x0080U, 0x07FFU,  0x0800U,
                                       0xD7FFU, 0xE000U, 0xFFFFU, 0x10000U, 0x10FFFFU};
    EXPECT_EQ(utf8_to_utf32(utf32_to_utf8(boundaries)), boundaries);

    // Invalid codepoints (surrogate boundaries and > U+10FFFF) become U+FFFD
    const std::u32string invalid = {0xD800U, 0xDFFFU, 0x110000U, 0xFFFFFFFFU};
    EXPECT_EQ(utf32_to_utf8(invalid), "\xEF\xBF\xBD\xEF\xBF\xBD\xEF\xBF\xBD\xEF\xBF\xBD");
}

TEST(TextNormTest, NormalizeHistoricalRu_PreReformLettersAndCase) {
    EXPECT_EQ(normalize_historical_ru_with_map("Ивановъ Петръ Сергѣевичъ").text,
              U"иванов петр сергеевич");
    EXPECT_EQ(normalize_historical_ru_with_map("ИВАНОВЪ ПЕТРЪ СЕРГѢЕВИЧЪ").text,
              U"иванов петр сергеевич");
    EXPECT_EQ(normalize_historical_ru_with_map("Ѳедоръ и ѳедоръ").text, U"федор и федор");
    EXPECT_EQ(normalize_historical_ru_with_map("Іванъ, Їисусъ, Сѵнодъ").text,
              U"иван, иисус, синод");
    EXPECT_EQ(normalize_historical_ru_with_map("Ёлка и ёжикъ").text, U"елка и ежик");
    EXPECT_EQ(normalize_historical_ru_with_map("St. Petersburg, 1825!").text,
              U"st. petersburg, 1825!");
}

TEST(TextNormTest, NormalizeHistoricalRu_HardSignEdgeCases) {
    // Medial hard sign preserved; final stripped before space, comma, hyphen, and period
    EXPECT_EQ(
        normalize_historical_ru_with_map("Объявленіе о съѣздѣ въ Москвѣ, изъ-за непогоды.").text,
        U"объявление о съезде в москве, из-за непогоды.");
    // Uppercase medial 'Ъ' lowercased and preserved; uppercase final 'Ъ' stripped
    EXPECT_EQ(normalize_historical_ru_with_map("ОБЪЯВЛЕНІЕ О СЪѢЗДѢ ВЪ МОСКВѢ").text,
              U"объявление о съезде в москве");
    // Final hard sign before quotes/parentheses/semicolon
    EXPECT_EQ(normalize_historical_ru_with_map("(Петръ); «Иванъ»!").text, U"(петр); «иван»!");
    // Single-character inputs and isolated hard signs
    EXPECT_TRUE(normalize_historical_ru_with_map("ъ").text.empty());
    EXPECT_TRUE(normalize_historical_ru_with_map("Ъ").text.empty());
    EXPECT_EQ(normalize_historical_ru_with_map("Ѣ").text, U"е");
    EXPECT_EQ(normalize_historical_ru_with_map("а ъ б").text, U"а б");
    EXPECT_EQ(normalize_historical_ru_with_map("ъ а").text, U"а");
    EXPECT_EQ(normalize_historical_ru_with_map("а ъ").text, U"а");
}

TEST(TextNormTest, NormalizeHistoricalRu_WhitespaceCollapsing) {
    // ASCII whitespace + NBSP (U+00A0) + Thin Space (U+2009) + Narrow NBSP (U+202F) + Ideographic
    // (U+3000)
    const NormalizedText res = normalize_historical_ru_with_map(
        "  \tПетръ\r\n\xC2\xA0\xE2\x80\x89\xE2\x80\xAF\xE3\x80\x80Ивановъ  ");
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
    // 0:' ', 1:' ', 2:'В', 3:'ъ', 4:' ', 5:' ', 6:'М', 7:'о', 8:'с', 9:'к', 10:'в', 11:'ѣ', 12:' ',
    // 13:' '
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
        "а ъ б"};

    for (const std::string_view sample : samples) {
        const NormalizedText mapped = normalize_historical_ru_with_map(sample);
        EXPECT_EQ(normalize_historical_ru(sample), utf32_to_utf8(mapped.text));
    }
}

TEST(PhoneticCodeTest, PreReformAndOrthographicVariantsCollide) {
    EXPECT_EQ(phonetic_code_ru("Ивановъ"), phonetic_code_ru("Івановъ"));
    EXPECT_EQ(phonetic_code_ru("Ивановъ"), phonetic_code_ru("Иванов"));
    EXPECT_EQ(phonetic_code_ru("Ивановъ"), phonetic_code_ru("Иваноффъ"));

    EXPECT_EQ(phonetic_code_ru("Ѳедоровъ"), phonetic_code_ru("Фёдоров"));
    EXPECT_EQ(phonetic_code_ru("Филипповъ"), phonetic_code_ru("Филипов"));
    EXPECT_EQ(phonetic_code_ru("Шмидтъ"), phonetic_code_ru("Шмитъ"));
    EXPECT_EQ(phonetic_code_ru("Горчаковъ"), phonetic_code_ru("Гарчаков"));
    EXPECT_EQ(phonetic_code_ru("Бергъ"), phonetic_code_ru("Беркъ"));
    EXPECT_EQ(phonetic_code_ru("Бѣляевъ"), phonetic_code_ru("Беляев"));
    EXPECT_EQ(phonetic_code_ru("Caesar"), phonetic_code_ru("Kaesar"));
}

TEST(PhoneticCodeTest, DistinctSurnamesStayDistinct) {
    EXPECT_NE(phonetic_code_ru("Иванов"), phonetic_code_ru("Петров"));
    EXPECT_NE(phonetic_code_ru("Смирнов"), phonetic_code_ru("Шмидт"));
    EXPECT_NE(phonetic_code_ru("Хомяков"), phonetic_code_ru("Комяков"));
    EXPECT_NE(phonetic_code_ru("Цветаев"), phonetic_code_ru("Светаев"));
}

TEST(PhoneticCodeTest, EdgeCases) {
    EXPECT_TRUE(phonetic_code_ru("").empty());
    EXPECT_TRUE(phonetic_code_ru("   --- 1825!").empty());
    EXPECT_TRUE(phonetic_code_ru("ъьЪЬ").empty());
    EXPECT_EQ(phonetic_code_ru("  ИВАНОВЪ-ПЕТРОВЪ  "), phonetic_code_ru("Иванов Петров"));
}

TEST(SellersOffsetTest, ExactMatchAcrossPreReformOrthography) {
    constexpr std::string_view chunk = "Ивановъ Петръ родился въ 1802 г. въ Москвѣ.";
    constexpr std::string_view quote = "родился в 1802 г. в Москве";

    const auto match = find_quote_offset(chunk, quote);
    ASSERT_TRUE(match.has_value());
    EXPECT_EQ(match->edit_distance, 0);
    EXPECT_DOUBLE_EQ(match->similarity, 1.0);

    const std::u32string u32_chunk = utf8_to_utf32(chunk);
    const std::u32string extracted =
        u32_chunk.substr(static_cast<std::size_t>(match->char_start),
                         static_cast<std::size_t>(match->char_end - match->char_start));
    EXPECT_EQ(extracted, U"родился въ 1802 г. въ Москвѣ");
}

TEST(SellersOffsetTest, FuzzyMatchWithPunctuationTyposAndInsertions) {
    constexpr std::string_view chunk =
        "Окончилъ Императорскій Московскій университетъ въ 1824 году, служилъ въ гвардіи.";
    // Dropped word "Императорский" partial typo + missing comma
    constexpr std::string_view quote = "окончил императорский московский уневерситет в 1824 г";

    const auto match = find_quote_offset(chunk, quote, 0, 0.25);
    ASSERT_TRUE(match.has_value());
    EXPECT_GT(match->edit_distance, 0);
    EXPECT_GE(match->similarity, 0.75);

    const std::u32string u32_chunk = utf8_to_utf32(chunk);
    const std::u32string extracted =
        u32_chunk.substr(static_cast<std::size_t>(match->char_start),
                         static_cast<std::size_t>(match->char_end - match->char_start));
    EXPECT_EQ(extracted, U"Окончилъ Императорскій Московскій университетъ въ 1824 г");
}

TEST(SellersOffsetTest, AppliesChunkBaseOffsetAndUtf32Indexing) {
    // 3-byte em-dash (U+2014) and 4-byte scroll (U+1F4DC) precede the match
    constexpr std::string_view chunk = "— \xF0\x9F\x93\x9C Петръ Ивановъ";
    constexpr std::string_view quote = "Петр Иванов";
    constexpr int32_t base_offset = 1000;

    const auto match = find_quote_offset(chunk, quote, base_offset);
    ASSERT_TRUE(match.has_value());
    EXPECT_EQ(match->edit_distance, 0);
    // U+2014 (0), ' ' (1), U+1F4DC (2), ' ' (3), 'П' (4) .. 'в' (15), 'ъ' (16)
    EXPECT_EQ(match->char_start, base_offset + 4);
    EXPECT_EQ(match->char_end, base_offset + 16);
}

TEST(SellersOffsetTest, NegativeAndBoundaryCases) {
    constexpr std::string_view chunk = "Служилъ въ Семеновскомъ полку съ 1818 года.";

    // Absent quote
    EXPECT_FALSE(find_quote_offset(chunk, "профессор казанского университета").has_value());

    // Strict threshold rejects 1-character typo
    EXPECT_FALSE(find_quote_offset(chunk, "служил в семенвском полку", 0, 0.0).has_value());

    // Negative / NaN error ratio
    EXPECT_FALSE(find_quote_offset(chunk, "Семеновском", 0, -0.1).has_value());
    EXPECT_FALSE(
        find_quote_offset(chunk, "Семеновском", 0, std::numeric_limits<double>::quiet_NaN())
            .has_value());

    // Out-of-range and non-finite error ratios (> 1.0, +inf, -inf)
    EXPECT_FALSE(find_quote_offset("a", "b", 0, 1e10).has_value());
    EXPECT_FALSE(
        find_quote_offset("a", "b", 0, std::numeric_limits<double>::infinity()).has_value());
    EXPECT_FALSE(
        find_quote_offset("a", "b", 0, -std::numeric_limits<double>::infinity()).has_value());

    // Empty / whitespace-only inputs
    EXPECT_FALSE(find_quote_offset("", "тест").has_value());
    EXPECT_FALSE(find_quote_offset(chunk, "").has_value());
    EXPECT_FALSE(find_quote_offset(chunk, "   \t\n").has_value());

    // Quote at exact start and exact end of chunk
    const auto start_match = find_quote_offset("Начало текста и конец", "Начало");
    ASSERT_TRUE(start_match.has_value());
    EXPECT_EQ(start_match->char_start, 0);
    EXPECT_EQ(start_match->char_end, 6);

    const auto end_match = find_quote_offset("Начало текста и конец", "конец");
    ASSERT_TRUE(end_match.has_value());
    EXPECT_EQ(end_match->char_start, 16);
    EXPECT_EQ(end_match->char_end, 21);

    // Negative base offset throws
    EXPECT_THROW((void)find_quote_offset(chunk, "полку", -1), std::invalid_argument);
}

TEST(SellersOffsetTest, BatchMatchesSingleThreadedAcrossThreads) {
    constexpr std::string_view chunk =
        "Трубецкой Сергѣй Петровичъ (1790—1860) — князь, полковникъ гвардіи, "
        "участникъ Отечественной войны 1812 года и декабристскаго движенія.";
    constexpr int32_t base_offset = 500;

    const std::vector<std::string> quotes = {"Трубецкой Сергей Петрович",
                                             "полковник гвардии",
                                             "Отечественной войн 1812 года",
                                             "несуществующая цитата в тексте",
                                             "декабристского движения",
                                             "1790—1860",
                                             "князь, полковник",
                                             ""};

    const auto batch_1 = find_quote_offsets_batch(chunk, quotes, base_offset, 0.25, 1);
    const auto batch_4 = find_quote_offsets_batch(chunk, quotes, base_offset, 0.25, 4);

    ASSERT_EQ(batch_1.size(), quotes.size());
    ASSERT_EQ(batch_4.size(), quotes.size());

    for (std::size_t i = 0; i < quotes.size(); ++i) {
        const auto single = find_quote_offset(chunk, quotes[i], base_offset, 0.25);
        ASSERT_EQ(batch_1[i].has_value(), single.has_value());
        ASSERT_EQ(batch_4[i].has_value(), single.has_value());

        if (single.has_value()) {
            EXPECT_EQ(batch_1[i]->char_start, single->char_start);
            EXPECT_EQ(batch_1[i]->char_end, single->char_end);
            EXPECT_EQ(batch_1[i]->edit_distance, single->edit_distance);
            EXPECT_EQ(batch_4[i]->char_start, single->char_start);
            EXPECT_EQ(batch_4[i]->char_end, single->char_end);
            EXPECT_EQ(batch_4[i]->edit_distance, single->edit_distance);
        }
    }

    EXPECT_TRUE(find_quote_offsets_batch(chunk, {}, base_offset).empty());
    EXPECT_THROW((void)find_quote_offsets_batch(chunk, quotes, -5), std::invalid_argument);
}

TEST(SellersOffsetTest, BatchPropagatesWorkerExceptionsWithoutTerminate) {
    const std::vector<std::string> quotes = {"a", "a", "a", "a"};
    constexpr int32_t overflow_base = std::numeric_limits<int32_t>::max();

    EXPECT_THROW((void)find_quote_offsets_batch("a", quotes, overflow_base, 0.25, 1),
                 std::overflow_error);
    EXPECT_THROW((void)find_quote_offsets_batch("a", quotes, overflow_base, 0.25, 2),
                 std::overflow_error);
}

} // namespace
} // namespace prosopo
