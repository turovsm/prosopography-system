#pragma once

#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

namespace prosopo {

struct NormalizedText {
    std::u32string text;
    std::vector<int32_t> norm_to_orig;
};

[[nodiscard]] std::u32string utf8_to_utf32(std::string_view utf8);

[[nodiscard]] std::string utf32_to_utf8(std::u32string_view utf32);

[[nodiscard]] NormalizedText normalize_historical_ru_with_map(std::string_view utf8_text);

[[nodiscard]] std::string normalize_historical_ru(std::string_view utf8_text);

} // namespace prosopo