#include "prosopography/text_norm.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstddef>
#include <exception>
#include <limits>
#include <mutex>
#include <numeric>
#include <stdexcept>
#include <stop_token>
#include <thread>

namespace prosopo {
namespace {

constexpr char32_t kReplacementChar = U'\uFFFD';
constexpr char32_t kMaxUnicodeCodepoint = 0x10FFFFU;
constexpr char32_t kCyrillicHardSignLower = 0x044AU; // 'ъ'
constexpr std::size_t kMinBatchParallelSize = 4;

// Direct lookup tables for Russian phonetic blocking (Cyrillic а..я and ASCII a..z).
// Vowels: а/о -> A, е/и/й/ы/э/я -> I, у/ю -> U. Paired consonants merge to voiceless.
constexpr std::array<char, 32> kCyrillicPhonetic = {
    'A', 'P', 'F',  'K', 'T',  'I', 'J', 'S', // а б в г д е ж з
    'I', 'I', 'K',  'L', 'M',  'N', 'A', 'P', // и й к л м н о п
    'R', 'S', 'T',  'U', 'F',  'H', 'C', 'C', // р с т у ф х ц ч
    'J', 'J', '\0', 'I', '\0', 'I', 'U', 'I', // ш щ ъ ы ь э ю я
};

constexpr std::array<char, 26> kAsciiPhonetic = {
    'A', 'P', 'K', 'T', 'I', 'F', 'K', 'H', 'I', 'J', 'K', 'L', 'M',
    'N', 'A', 'P', 'K', 'R', 'S', 'T', 'U', 'F', 'F', 'S', 'I', 'S',
};

struct StreamState {
    bool emitted_any = false;
    bool pending_space = false;
    std::size_t pending_space_orig_idx = 0;
};

struct EmittedChars {
    std::array<char32_t, 2> chars{};
    std::array<std::size_t, 2> indices{};
    std::size_t count = 0;
};

struct ForwardPassResult {
    int32_t best_dist = 0;
    std::size_t best_end_norm = 0;
};

[[nodiscard]] constexpr bool is_continuation_byte(const std::byte b) noexcept {
    return (b & std::byte{0xC0}) == std::byte{0x80};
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

[[nodiscard]] constexpr char map_to_phonetic_ascii(const char32_t norm_cp) noexcept {
    if (norm_cp >= 0x0430U && norm_cp <= 0x044FU) {
        return kCyrillicPhonetic[norm_cp - 0x0430U];
    }
    if (norm_cp >= U'a' && norm_cp <= U'z') {
        return kAsciiPhonetic[norm_cp - U'a'];
    }
    return '\0';
}

[[nodiscard]] char32_t decode_multibyte(const std::string_view utf8, std::size_t& pos,
                                        const std::size_t seq_len, const std::byte lead_mask,
                                        const char32_t min_cp) noexcept {
    if (pos + seq_len > utf8.size()) {
        ++pos;
        return kReplacementChar;
    }

    auto cp = std::to_integer<char32_t>(static_cast<std::byte>(utf8[pos]) & lead_mask);
    for (std::size_t k = 1; k < seq_len; ++k) {
        const auto cont = static_cast<std::byte>(utf8[pos + k]);
        if (!is_continuation_byte(cont)) {
            ++pos;
            return kReplacementChar;
        }
        cp = (cp << 6U) | std::to_integer<char32_t>(cont & std::byte{0x3F});
    }

    if (cp < min_cp || cp > kMaxUnicodeCodepoint || is_surrogate(cp)) {
        ++pos;
        return kReplacementChar;
    }

    pos += seq_len;
    return cp;
}

// Decodes one RFC 3629 UTF-8 codepoint starting at `pos` and advances `pos`.
// On malformed input, advances by 1 byte and returns U+FFFD to preserve resync.
[[nodiscard]] char32_t decode_next_utf8(const std::string_view utf8, std::size_t& pos) noexcept {
    const auto b0 = static_cast<std::byte>(utf8[pos]);

    if ((b0 & std::byte{0x80}) == std::byte{0x00}) {
        ++pos;
        return std::to_integer<char32_t>(b0);
    }
    if ((b0 & std::byte{0xE0}) == std::byte{0xC0}) {
        return decode_multibyte(utf8, pos, 2, std::byte{0x1F}, 0x80U);
    }
    if ((b0 & std::byte{0xF0}) == std::byte{0xE0}) {
        return decode_multibyte(utf8, pos, 3, std::byte{0x0F}, 0x800U);
    }
    if ((b0 & std::byte{0xF8}) == std::byte{0xF0}) {
        return decode_multibyte(utf8, pos, 4, std::byte{0x07}, 0x10000U);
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
        out.push_back(static_cast<char>(0xC0U | (cp >> 6U)));
        out.push_back(static_cast<char>(0x80U | (cp & 0x3FU)));
    } else if (cp <= 0xFFFFU) {
        out.push_back(static_cast<char>(0xE0U | (cp >> 12U)));
        out.push_back(static_cast<char>(0x80U | ((cp >> 6U) & 0x3FU)));
        out.push_back(static_cast<char>(0x80U | (cp & 0x3FU)));
    } else {
        out.push_back(static_cast<char>(0xF0U | (cp >> 18U)));
        out.push_back(static_cast<char>(0x80U | ((cp >> 12U) & 0x3FU)));
        out.push_back(static_cast<char>(0x80U | ((cp >> 6U) & 0x3FU)));
        out.push_back(static_cast<char>(0x80U | (cp & 0x3FU)));
    }
}

[[nodiscard]] EmittedChars step_normalizer(const char32_t curr_cp, const std::size_t curr_u32_idx,
                                           const bool has_next, const char32_t next_cp,
                                           StreamState& state) noexcept {
    EmittedChars out;
    if (is_whitespace(curr_cp)) {
        if (state.emitted_any && !state.pending_space) {
            state.pending_space = true;
            state.pending_space_orig_idx = curr_u32_idx;
        }
        return out;
    }

    const char32_t norm_cp = normalize_char(curr_cp);

    // Drop word-final hard sign before flushing pending_space so an isolated 'ъ'
    // between spaces never emits duplicate or trailing spaces.
    if (norm_cp == kCyrillicHardSignLower && (!has_next || !is_letter(next_cp))) {
        return out;
    }

    if (state.pending_space) {
        out.chars[out.count] = U' ';
        out.indices[out.count] = state.pending_space_orig_idx;
        ++out.count;
        state.pending_space = false;
    }

    out.chars[out.count] = norm_cp;
    out.indices[out.count] = curr_u32_idx;
    ++out.count;
    state.emitted_any = true;
    return out;
}

// Single-pass UTF-8 streaming normalizer with 1-codepoint lookahead to avoid
// intermediate UTF-32 buffer allocations.
template <typename EmitFn>
void normalize_stream(const std::string_view utf8_text, const EmitFn& emit) {
    if (utf8_text.empty()) {
        return;
    }

    std::size_t pos = 0;
    char32_t curr_cp = decode_next_utf8(utf8_text, pos);
    std::size_t curr_u32_idx = 0;

    bool has_next = (pos < utf8_text.size());
    char32_t next_cp = has_next ? decode_next_utf8(utf8_text, pos) : 0;
    StreamState state;

    while (true) {
        const EmittedChars emitted =
            step_normalizer(curr_cp, curr_u32_idx, has_next, next_cp, state);
        for (std::size_t k = 0; k < emitted.count; ++k) {
            emit(emitted.chars[k], emitted.indices[k]);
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

[[nodiscard]] OffsetMatch make_offset_match(const NormalizedText& chunk_norm,
                                            const std::size_t norm_start,
                                            const std::size_t norm_end, const int32_t edit_distance,
                                            const std::size_t quote_len,
                                            const int32_t chunk_base_u32_offset) {
    const int64_t start_64 =
        static_cast<int64_t>(chunk_norm.norm_to_orig[norm_start]) + chunk_base_u32_offset;
    const int64_t end_64 =
        static_cast<int64_t>(chunk_norm.norm_to_orig[norm_end - 1]) + 1 + chunk_base_u32_offset;

    if (end_64 > std::numeric_limits<int32_t>::max()) {
        throw std::overflow_error("Offset addition exceeds int32_t capacity");
    }

    const double error_rate = static_cast<double>(edit_distance) / static_cast<double>(quote_len);
    const double similarity = std::max(0.0, 1.0 - error_rate);

    return OffsetMatch{
        .char_start = static_cast<int32_t>(start_64),
        .char_end = static_cast<int32_t>(end_64),
        .edit_distance = edit_distance,
        .similarity = similarity,
    };
}

[[nodiscard]] ForwardPassResult sellers_forward_pass(const std::u32string_view chunk_text,
                                                     const std::u32string_view quote_norm,
                                                     std::vector<int32_t>& prev,
                                                     std::vector<int32_t>& curr) {
    const std::size_t m = quote_norm.size();
    const std::size_t n = chunk_text.size();

    prev.resize(m + 1);
    curr.resize(m + 1);
    std::iota(prev.begin(), prev.end(), 0);

    ForwardPassResult result{.best_dist = static_cast<int32_t>(m) + 1, .best_end_norm = 0};

    for (std::size_t j = 1; j <= n; ++j) {
        curr[0] = 0;
        const char32_t ch = chunk_text[j - 1];

        for (std::size_t i = 1; i <= m; ++i) {
            const int32_t sub_cost = prev[i - 1] + (quote_norm[i - 1] == ch ? 0 : 1);
            const int32_t del_cost = curr[i - 1] + 1;
            const int32_t ins_cost = prev[i] + 1;
            curr[i] = std::min({sub_cost, del_cost, ins_cost});
        }

        if (curr[m] < result.best_dist) {
            result.best_dist = curr[m];
            result.best_end_norm = j;
        }
        std::swap(prev, curr);
    }

    return result;
}

[[nodiscard]] std::size_t sellers_reverse_pass(const std::u32string_view chunk_text,
                                               const std::u32string_view quote_norm,
                                               const std::size_t best_end_norm,
                                               const int32_t best_dist, std::vector<int32_t>& prev,
                                               std::vector<int32_t>& curr) {
    const std::size_t m = quote_norm.size();
    // Any alignment of length-m quote with `best_dist` edits spans at most m + best_dist chars
    const std::size_t win_len = std::min(best_end_norm, m + static_cast<std::size_t>(best_dist));
    std::iota(prev.begin(), prev.end(), 0);

    int32_t rev_best_dist = static_cast<int32_t>(m) + 1;
    std::size_t best_len = 0;

    for (std::size_t k = 1; k <= win_len; ++k) {
        curr[0] = static_cast<int32_t>(k);
        const char32_t ch = chunk_text[best_end_norm - k];

        for (std::size_t i = 1; i <= m; ++i) {
            const int32_t sub_cost = prev[i - 1] + (quote_norm[m - i] == ch ? 0 : 1);
            const int32_t del_cost = curr[i - 1] + 1;
            const int32_t ins_cost = prev[i] + 1;
            curr[i] = std::min({sub_cost, del_cost, ins_cost});
        }

        if (curr[m] < rev_best_dist) {
            rev_best_dist = curr[m];
            best_len = k;
        }
        std::swap(prev, curr);
    }

    return best_len;
}

[[nodiscard]] constexpr bool is_valid_error_ratio(const double ratio) noexcept {
    return std::isfinite(ratio) && ratio >= 0.0 && ratio <= 1.0;
}

[[nodiscard]] std::optional<OffsetMatch>
find_quote_offset_precomputed(const NormalizedText& chunk_norm, const std::string_view quote_utf8,
                              const int32_t chunk_base_u32_offset, const double max_error_ratio,
                              std::vector<int32_t>& prev, std::vector<int32_t>& curr) {
    if (chunk_norm.text.empty() || !is_valid_error_ratio(max_error_ratio)) {
        return std::nullopt;
    }

    std::u32string quote_norm;
    quote_norm.reserve(quote_utf8.size());
    normalize_stream(quote_utf8,
                     [&quote_norm](const char32_t cp, std::size_t) { quote_norm.push_back(cp); });

    if (quote_norm.empty()) {
        return std::nullopt;
    }

    const std::size_t m = quote_norm.size();
    if (m >= static_cast<std::size_t>(std::numeric_limits<int32_t>::max())) {
        throw std::length_error("Quote exceeds int32_t capacity");
    }

    if (const std::size_t exact_pos = chunk_norm.text.find(quote_norm);
        exact_pos != std::u32string::npos) {
        return make_offset_match(chunk_norm, exact_pos, exact_pos + m, 0, m, chunk_base_u32_offset);
    }

    const auto max_edits =
        static_cast<int32_t>(std::floor(max_error_ratio * static_cast<double>(m)));
    if (max_edits <= 0) {
        return std::nullopt;
    }

    const ForwardPassResult fwd = sellers_forward_pass(chunk_norm.text, quote_norm, prev, curr);
    if (fwd.best_dist > max_edits || fwd.best_end_norm == 0) {
        return std::nullopt;
    }

    const std::size_t best_len = sellers_reverse_pass(chunk_norm.text, quote_norm,
                                                      fwd.best_end_norm, fwd.best_dist, prev, curr);
    if (best_len == 0) {
        return std::nullopt;
    }

    return make_offset_match(chunk_norm, fwd.best_end_norm - best_len, fwd.best_end_norm,
                             fwd.best_dist, m, chunk_base_u32_offset);
}

struct BatchContext {
    const NormalizedText& chunk_norm;
    std::span<const std::string> quotes_utf8;
    std::vector<std::optional<OffsetMatch>>& results;
    int32_t chunk_base_u32_offset;
    double max_error_ratio;
    std::atomic<std::size_t> next_idx{0};
    std::atomic<bool> failed{false};
    std::mutex exc_mutex;
    std::exception_ptr first_exception;

    BatchContext(const NormalizedText& chunk_norm_ref, const std::span<const std::string> quotes,
                 std::vector<std::optional<OffsetMatch>>& results_ref, const int32_t base_offset,
                 const double error_ratio) noexcept
        : chunk_norm(chunk_norm_ref), quotes_utf8(quotes), results(results_ref),
          chunk_base_u32_offset(base_offset), max_error_ratio(error_ratio) {}
};

void run_batch_worker(BatchContext& ctx, const std::stop_token& stop_token) noexcept {
    std::vector<int32_t> prev;
    std::vector<int32_t> curr;
    while (!stop_token.stop_requested() && !ctx.failed.load()) {
        const std::size_t idx = ctx.next_idx.fetch_add(1);
        if (idx >= ctx.quotes_utf8.size()) {
            break;
        }
        try {
            ctx.results[idx] = find_quote_offset_precomputed(ctx.chunk_norm, ctx.quotes_utf8[idx],
                                                             ctx.chunk_base_u32_offset,
                                                             ctx.max_error_ratio, prev, curr);
        } catch (...) {
            const std::scoped_lock lock(ctx.exc_mutex);
            if (!ctx.first_exception) {
                ctx.first_exception = std::current_exception();
            }
            ctx.failed.store(true);
            return;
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

    normalize_stream(utf8_text, [&out](const char32_t cp, std::size_t) { append_utf8(out, cp); });

    return out;
}

std::string phonetic_code_ru(const std::string_view surname_utf8) {
    std::string code;
    code.reserve(surname_utf8.size());

    normalize_stream(surname_utf8, [&code](const char32_t norm_cp, std::size_t) {
        const char ch = map_to_phonetic_ascii(norm_cp);
        if (ch != '\0' && (code.empty() || code.back() != ch)) {
            code.push_back(ch);
        }
    });

    return code;
}

std::optional<OffsetMatch> find_quote_offset(const std::string_view chunk_utf8,
                                             const std::string_view quote_utf8,
                                             const int32_t chunk_base_u32_offset,
                                             const double max_error_ratio) {
    if (chunk_base_u32_offset < 0) {
        throw std::invalid_argument("chunk_base_u32_offset must be non-negative");
    }

    if (chunk_utf8.empty() || quote_utf8.empty() || !is_valid_error_ratio(max_error_ratio)) {
        return std::nullopt;
    }

    const NormalizedText chunk_norm = normalize_historical_ru_with_map(chunk_utf8);
    std::vector<int32_t> prev;
    std::vector<int32_t> curr;

    return find_quote_offset_precomputed(chunk_norm, quote_utf8, chunk_base_u32_offset,
                                         max_error_ratio, prev, curr);
}

std::vector<std::optional<OffsetMatch>> find_quote_offsets_batch(
    const std::string_view chunk_utf8, const std::span<const std::string> quotes_utf8,
    const int32_t chunk_base_u32_offset, const double max_error_ratio, const uint32_t num_threads) {
    if (chunk_base_u32_offset < 0) {
        throw std::invalid_argument("chunk_base_u32_offset must be non-negative");
    }

    std::vector<std::optional<OffsetMatch>> results(quotes_utf8.size());
    if (quotes_utf8.empty() || chunk_utf8.empty() || !is_valid_error_ratio(max_error_ratio)) {
        return results;
    }

    const NormalizedText chunk_norm = normalize_historical_ru_with_map(chunk_utf8);
    if (chunk_norm.text.empty()) {
        return results;
    }

    uint32_t worker_count = num_threads;
    if (worker_count == 0) {
        worker_count = std::thread::hardware_concurrency();
        if (worker_count == 0) {
            worker_count = 1;
        }
    }
    worker_count = static_cast<uint32_t>(std::min<std::size_t>(worker_count, quotes_utf8.size()));

    if (quotes_utf8.size() < kMinBatchParallelSize || worker_count <= 1) {
        std::vector<int32_t> prev;
        std::vector<int32_t> curr;
        for (std::size_t i = 0; i < quotes_utf8.size(); ++i) {
            results[i] = find_quote_offset_precomputed(
                chunk_norm, quotes_utf8[i], chunk_base_u32_offset, max_error_ratio, prev, curr);
        }
        return results;
    }

    BatchContext ctx(chunk_norm, quotes_utf8, results, chunk_base_u32_offset, max_error_ratio);
    {
        // Enclosing scope guarantees all jthreads join before inspecting exceptions or returning
        std::vector<std::jthread> workers;
        workers.reserve(worker_count);
        try {
            for (uint32_t t = 0; t < worker_count; ++t) {
                workers.emplace_back([&ctx](const std::stop_token& stop_token) {
                    run_batch_worker(ctx, stop_token);
                });
            }
        } catch (...) {
            ctx.failed.store(true);
            throw;
        }

        // Explicit join to prevent jthread from calling request_stop() on normal completion
        for (auto& worker : workers) {
            worker.join();
        }
    }

    if (ctx.first_exception) {
        std::rethrow_exception(ctx.first_exception);
    }

    return results;
}

} // namespace prosopo
