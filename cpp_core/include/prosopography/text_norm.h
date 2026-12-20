#pragma once

#include <cstdint>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <vector>

namespace prosopo {

struct NormalizedText {
    std::u32string text;
    std::vector<int32_t> norm_to_orig;
};

struct OffsetMatch {
    int32_t char_start;
    int32_t char_end;
    int32_t edit_distance;
    double similarity;
};

[[nodiscard]] std::u32string utf8_to_utf32(std::string_view utf8);

[[nodiscard]] std::string utf32_to_utf8(std::u32string_view utf32);

[[nodiscard]] NormalizedText normalize_historical_ru_with_map(std::string_view utf8_text);

[[nodiscard]] std::string normalize_historical_ru(std::string_view utf8_text);

[[nodiscard]] std::string phonetic_code_ru(std::string_view surname_utf8);

[[nodiscard]] std::optional<OffsetMatch> find_quote_offset(std::string_view chunk_utf8,
                                                           std::string_view quote_utf8,
                                                           int32_t chunk_base_u32_offset = 0,
                                                           double max_error_ratio = 0.25);

[[nodiscard]] std::vector<std::optional<OffsetMatch>>
find_quote_offsets_batch(std::string_view chunk_utf8, std::span<const std::string> quotes_utf8,
                         int32_t chunk_base_u32_offset = 0, double max_error_ratio = 0.25,
                         uint32_t num_threads = 0);

} // namespace prosopo
