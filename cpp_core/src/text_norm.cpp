#include "prosopography/text_norm.h"

#include <cstddef>
#include <limits>
#include <stdexcept>

namespace prosopo {
namespace {

constexpr char32_t kReplacementChar = U'\uFFFD';
constexpr char32_t kMaxUnicodeCodepoint = 0x10FFFFU;
constexpr char32_t kCyrillicHardSignLower = 0x044AU; // 'ъ'

[[nodiscard]] constexpr bool is_continuation_byte(const uint8_t b) noexcept {
    return (b & 0xC0U) == 0x80U;
}

[[nodiscard]] constexpr bool is_surrogate(const char32_t cp) noexcept {
    return cp >= 0xD800U && cp <= 0xDFFFU;
}

[[nodiscard]] constexpr bool is_whitespace(const char32_t cp) noexcept {
    switch (cp) {
        case U' ':
        case U'\t':
        case U'\n':
        case U'\r':
        case U'\v':
        case U'\f':
        case 0x00A0U: // NO-BREAK SPACE
        case 0x202FU: // NARROW NO-BREAK SPACE
        case 0x3000U: // IDEOGRAPHIC SPACE
            return true;
        default:
            return cp >= 0x2000U && cp <= 0x200AU; // Typographic spaces (en quad .. hair space)
    }
}

[[nodiscard]] constexpr bool is_letter(const char32_t cp) noexcept {
    if ((cp >= U'A' && cp <= U'Z') || (cp >= U'a' && cp <= U'z')) {
        return true;
    }
    // Modern, extended, and historical Cyrillic letters (excluding combining marks >= 0x0483)
    return (cp >= 0x0400U && cp <= 0x045FU) || (cp >= 0x0460U && cp <= 0x0481U);
}

[[nodiscard]] constexpr char32_t normalize_char(const char32_t cp) noexcept {
    if (cp >= U'A' && cp <= U'Z') {
        return cp + 0x20U;
    }
    if (cp >= 0x0410U && cp <= 0x042FU) { // А-Я (includes Ъ -> ъ)
        return cp + 0x20U;
    }

    switch (cp) {
        case 0x0401U: // Ё
        case 0x0451U: // ё
        case 0x0462U: // Ѣ
        case 0x0463U: // ѣ
            return 0x0435U; // е

        case 0x0406U: // І
        case 0x0456U: // і
        case 0x0407U: // Ї
        case 0x0457U: // ї
        case 0x0474U: // Ѵ
        case 0x0475U: // ѵ
            return 0x0438U; // и

        case 0x0472U: // Ѳ
        case 0x0473U: // ѳ
            return 0x0444U; // ф

        default:
            return cp;
    }
}

// Decodes one RFC 3629 UTF-8 codepoint starting at `pos` and advances `pos`.
// On malformed input, advances by 1 byte and returns U+FFFD to preserve resync.
[[nodiscard]] char32_t decode_next_utf8(const std::string_view utf8, std::size_t& pos) noexcept {
    const std::size_t n = utf8.size();
    const auto b0 = static_cast<uint8_t>(utf8[pos]);

    if ((b0 & 0x80U) == 0x00U) {
        ++pos;
        return static_cast<char32_t>(b0);
    }

    if ((b0 & 0xE0U) == 0xC0U) {
        if (pos + 1 < n) {
            const auto b1 = static_cast<uint8_t>(utf8[pos + 1]);
            if (is_continuation_byte(b1)) {
                const char32_t cp =
                    (static_cast<char32_t>(b0 & 0x1FU) << 6) |
                    static_cast<char32_t>(b1 & 0x3FU);
                if (cp >= 0x80U) {
                    pos += 2;
                    return cp;
                }
            }
        }
        ++pos;
        return kReplacementChar;
    }

    if ((b0 & 0xF0U) == 0xE0U) {
        if (pos + 2 < n) {
            const auto b1 = static_cast<uint8_t>(utf8[pos + 1]);
            const auto b2 = static_cast<uint8_t>(utf8[pos + 2]);
            if (is_continuation_byte(b1) && is_continuation_byte(b2)) {
                const char32_t cp =
                    (static_cast<char32_t>(b0 & 0x0FU) << 12) |
                    (static_cast<char32_t>(b1 & 0x3FU) << 6) |
                    static_cast<char32_t>(b2 & 0x3FU);
                if (cp >= 0x800U && !is_surrogate(cp)) {
                    pos += 3;
                    return cp;
                }
            }
        }
        ++pos;
        return kReplacementChar;
    }

    if ((b0 & 0xF8U) == 0xF0U) {
        if (pos + 3 < n) {
            const auto b1 = static_cast<uint8_t>(utf8[pos + 1]);
            const auto b2 = static_cast<uint8_t>(utf8[pos + 2]);
            const auto b3 = static_cast<uint8_t>(utf8[pos + 3]);
            if (is_continuation_byte(b1) && is_continuation_byte(b2) &&
                is_continuation_byte(b3)) {
                const char32_t cp =
                    (static_cast<char32_t>(b0 & 0x07U) << 18) |
                    (static_cast<char32_t>(b1 & 0x3FU) << 12) |
                    (static_cast<char32_t>(b2 & 0x3FU) << 6) |
                    static_cast<char32_t>(b3 & 0x3FU);
                if (cp >= 0x10000U && cp <= kMaxUnicodeCodepoint) {
                    pos += 4;
                    return cp;
                }
            }
        }
        ++pos;
        return kReplacementChar;
    }

    ++pos;
    return kReplacementChar;
}

void append_utf8(std::string& out, char32_t cp) {
    if (cp > kMaxUnicodeCodepoint || is_surrogate(cp)) {
        cp = kReplacementChar;
    }

    if (cp <= 0x7FU) {
        out.push_back(static_cast<char>(cp));
    } else if (cp <= 0x7FFU) {
        out.push_back(static_cast<char>(0xC0U | (cp >> 6)));
        out.push_back(static_cast<char>(0x80U | (cp & 0x3FU)));
    } else if (cp <= 0xFFFFU) {
        out.push_back(static_cast<char>(0xE0U | (cp >> 12)));
        out.push_back(static_cast<char>(0x80U | ((cp >> 6) & 0x3FU)));
        out.push_back(static_cast<char>(0x80U | (cp & 0x3FU)));
    } else {
        out.push_back(static_cast<char>(0xF0U | (cp >> 18)));
        out.push_back(static_cast<char>(0x80U | ((cp >> 12) & 0x3FU)));
        out.push_back(static_cast<char>(0x80U | ((cp >> 6) & 0x3FU)));
        out.push_back(static_cast<char>(0x80U | (cp & 0x3FU)));
    }
}

// Single-pass UTF-8 streaming normalizer with 1-codepoint lookahead to avoid
// intermediate UTF-32 buffer allocations.
template <typename EmitFn>
void normalize_stream(const std::string_view utf8_text, EmitFn&& emit) {
    if (utf8_text.empty()) {
        return;
    }

    std::size_t pos = 0;
    char32_t curr_cp = decode_next_utf8(utf8_text, pos);
    std::size_t curr_u32_idx = 0;

    bool has_next = (pos < utf8_text.size());
    char32_t next_cp = has_next ? decode_next_utf8(utf8_text, pos) : 0;

    bool emitted_any = false;
    bool pending_space = false;
    std::size_t pending_space_orig_idx = 0;

    while (true) {
        if (is_whitespace(curr_cp)) {
            if (emitted_any && !pending_space) {
                pending_space = true;
                pending_space_orig_idx = curr_u32_idx;
            }
        } else {
            const char32_t norm_cp = normalize_char(curr_cp);

            // Drop word-final hard sign before flushing pending_space so an isolated 'ъ'
            // between spaces never emits duplicate or trailing spaces.
            const bool drop_hard_sign =
                (norm_cp == kCyrillicHardSignLower) && (!has_next || !is_letter(next_cp));

            if (!drop_hard_sign) {
                if (pending_space) {
                    emit(U' ', pending_space_orig_idx);
                    pending_space = false;
                }
                emit(norm_cp, curr_u32_idx);
                emitted_any = true;
            }
        }

        if (!has_next) {
            break;
        }

        curr_cp = next_cp;
        ++curr_u32_idx;
        has_next = (pos < utf8_text.size());
        if (has_next) {
            next_cp = decode_next_utf8(utf8_text, pos);
        }
    }
}

} // namespace

std::u32string utf8_to_utf32(const std::string_view utf8) {
    std::u32string out;
    out.reserve(utf8.size());

    std::size_t pos = 0;
    while (pos < utf8.size()) {
        out.push_back(decode_next_utf8(utf8, pos));
    }

    return out;
}

std::string utf32_to_utf8(const std::u32string_view utf32) {
    std::string out;
    out.reserve(utf32.size() * 2);

    for (const char32_t cp : utf32) {
        append_utf8(out, cp);
    }

    return out;
}

NormalizedText normalize_historical_ru_with_map(const std::string_view utf8_text) {
    NormalizedText result;
    result.text.reserve(utf8_text.size());
    result.norm_to_orig.reserve(utf8_text.size());

    normalize_stream(utf8_text, [&result](const char32_t cp, const std::size_t orig_idx) {
        if (orig_idx > static_cast<std::size_t>(std::numeric_limits<int32_t>::max())) {
            throw std::length_error("Input text exceeds int32_t offset capacity");
        }
        result.text.push_back(cp);
        result.norm_to_orig.push_back(static_cast<int32_t>(orig_idx));
    });

    return result;
}

std::string normalize_historical_ru(const std::string_view utf8_text) {
    std::string out;
    out.reserve(utf8_text.size());

    normalize_stream(utf8_text, [&out](const char32_t cp, std::size_t) {
        append_utf8(out, cp);
    });

    return out;
}

} // namespace prosopo