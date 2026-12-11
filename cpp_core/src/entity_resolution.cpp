#include "prosopography/entity_resolution.h"

#include "prosopography/text_norm.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstddef>
#include <exception>
#include <mutex>
#include <optional>
#include <ranges>
#include <stdexcept>
#include <stop_token>
#include <thread>
#include <unordered_map>

namespace prosopo {
namespace {

constexpr std::size_t kStackBufferLimit = 64;
constexpr std::size_t kMaxWinklerPrefix = 4;
constexpr double kInitialMatchScore = 0.95;
constexpr double kSurnameWeight = 0.55;
constexpr double kGivenNameWeight = 0.25;
constexpr double kPatronymicWeight = 0.20;
constexpr double kMinRelativeNameWeight = 1e-9;
constexpr int32_t kDateDecayYears = 5;
constexpr int32_t kDateVetoYears = 10;
constexpr double kAutoMergeDateGuard = 0.80;
constexpr std::size_t kMinParallelBlocks = 2;

struct YearInterval {
    int32_t min_year = 0;
    int32_t max_year = 0;
    bool known = false;
};

struct PreparedRecord {
    uint64_t entity_id = 0;
    std::u32string surname;
    std::u32string given_name;
    std::u32string patronymic;
    std::string surname_phonetic;
    YearInterval birth;
    YearInterval death;
    std::vector<uint64_t> context_hashes;
    bool is_new = true;
};

struct NameScoreResult {
    double score = 0.0;
    bool full_given_compared = false;
    bool used_initial = false;
};

struct DateScoreResult {
    double score = -1.0;
    bool vetoed = false;
};

struct PhoneticBlock {
    std::vector<std::size_t> new_indices;
    std::vector<std::size_t> existing_indices;

    [[nodiscard]] std::size_t pair_count() const noexcept {
        const std::size_t n = new_indices.size();
        return ((n * (n - 1U)) / 2U) + (n * existing_indices.size());
    }
};

[[nodiscard]] constexpr bool is_unit_interval(const double v) noexcept {
    return std::isfinite(v) && v >= 0.0 && v <= 1.0;
}

void validate_config(const ERConfig& config) {
    if (!is_unit_interval(config.auto_merge_threshold) ||
        !is_unit_interval(config.hitl_threshold) || !is_unit_interval(config.min_surname_jw)) {
        throw std::invalid_argument("ER thresholds must be finite values in [0, 1]");
    }
    if (config.hitl_threshold > config.auto_merge_threshold) {
        throw std::invalid_argument("hitl_threshold cannot exceed auto_merge_threshold");
    }
    if (config.chrono_window_years < 0) {
        throw std::invalid_argument("chrono_window_years must be non-negative");
    }
    if (!std::isfinite(config.weight_name) || !std::isfinite(config.weight_date) ||
        !std::isfinite(config.weight_context) || config.weight_name <= 0.0 ||
        config.weight_date < 0.0 || config.weight_context < 0.0) {
        throw std::invalid_argument("ER weights must be finite with weight_name > 0");
    }
    if (const double max_w =
            std::max({config.weight_name, config.weight_date, config.weight_context});
        (config.weight_name / max_w) < kMinRelativeNameWeight) {
        throw std::invalid_argument("weight_name is too small relative to other ER weights");
    }
}

[[nodiscard]] YearInterval make_interval(const int16_t raw_min, const int16_t raw_max) noexcept {
    const bool has_min = raw_min != kYearUnknown;
    const bool has_max = raw_max != kYearUnknown;
    if (!has_min && !has_max) {
        return {};
    }

    const int32_t lo = has_min ? static_cast<int32_t>(raw_min) : static_cast<int32_t>(raw_max);
    const int32_t hi = has_max ? static_cast<int32_t>(raw_max) : static_cast<int32_t>(raw_min);
    return YearInterval{
        .min_year = std::min(lo, hi),
        .max_year = std::max(lo, hi),
        .known = true,
    };
}

// Normalizes a name token and strips trailing dots/spaces so initials like "П." become "п".
[[nodiscard]] std::u32string normalize_name_token(const std::string_view raw_utf8) {
    if (raw_utf8.empty()) {
        return {};
    }
    std::u32string token = normalize_historical_ru_with_map(raw_utf8).text;
    while (!token.empty() && (token.back() == U'.' || token.back() == U' ')) {
        token.pop_back();
    }
    return token;
}

[[nodiscard]] PreparedRecord prepare_record(const EntityRecord& rec) {
    PreparedRecord out;
    out.entity_id = rec.entity_id;
    out.surname = normalize_name_token(rec.surname);
    out.given_name = normalize_name_token(rec.given_name);
    out.patronymic = normalize_name_token(rec.patronymic);
    out.surname_phonetic =
        rec.surname_phonetic.empty() ? phonetic_code_ru(rec.surname) : rec.surname_phonetic;
    out.birth = make_interval(rec.birth_min, rec.birth_max);
    out.death = make_interval(rec.death_min, rec.death_max);
    out.is_new = rec.is_new;

    if (!rec.context_hashes.empty()) {
        out.context_hashes = rec.context_hashes;
        if (!std::ranges::is_sorted(out.context_hashes)) {
            std::ranges::sort(out.context_hashes);
        }
        const auto [first, last] = std::ranges::unique(out.context_hashes);
        out.context_hashes.erase(first, last);
    }

    return out;
}

[[nodiscard]] double compute_jaro_impl(const std::u32string_view a, const std::u32string_view b,
                                       const std::span<uint8_t> a_matched,
                                       const std::span<uint8_t> b_matched) noexcept {
    const std::size_t len_a = a.size();
    const std::size_t len_b = b.size();
    const std::size_t max_len = std::max(len_a, len_b);
    const std::size_t match_dist = (max_len >= 2U) ? ((max_len / 2U) - 1U) : 0U;

    std::size_t matches = 0;
    for (std::size_t i = 0; i < len_a; ++i) {
        const std::size_t start = (i > match_dist) ? (i - match_dist) : 0U;
        const std::size_t end = std::min(i + match_dist + 1U, len_b);
        for (std::size_t j = start; j < end; ++j) {
            if (b_matched[j] == 0U && a[i] == b[j]) {
                a_matched[i] = 1U;
                b_matched[j] = 1U;
                ++matches;
                break;
            }
        }
    }

    if (matches == 0U) {
        return 0.0;
    }

    std::size_t transpositions = 0;
    std::size_t k = 0;
    for (std::size_t i = 0; i < len_a; ++i) {
        if (a_matched[i] == 0U) {
            continue;
        }
        while (b_matched[k] == 0U) {
            ++k;
        }
        if (a[i] != b[k]) {
            ++transpositions;
        }
        ++k;
    }

    const auto m = static_cast<double>(matches);
    const double t = static_cast<double>(transpositions) / 2.0;
    return ((m / static_cast<double>(len_a)) + (m / static_cast<double>(len_b)) + ((m - t) / m)) /
           3.0;
}

[[nodiscard]] double score_optional_token(const std::u32string_view a, const std::u32string_view b,
                                          bool& used_initial) {
    if (a.size() == 1U || b.size() == 1U) {
        used_initial = true;
        return (a[0] == b[0]) ? kInitialMatchScore : 0.0;
    }
    return jaro_winkler_u32(a, b);
}

[[nodiscard]] NameScoreResult score_prepared_names(const PreparedRecord& a, const PreparedRecord& b,
                                                   const double min_surname_jw) {
    if (a.surname.empty() || b.surname.empty()) {
        return {};
    }

    const double sur_jw = jaro_winkler_u32(a.surname, b.surname);
    if (sur_jw < min_surname_jw) {
        return {};
    }

    double weighted_sum = kSurnameWeight * sur_jw;
    double active_weight = kSurnameWeight;
    bool used_initial = false;
    bool full_given_compared = false;

    if (!a.given_name.empty() && !b.given_name.empty()) {
        bool given_initial = false;
        const double given_score = score_optional_token(a.given_name, b.given_name, given_initial);
        weighted_sum += kGivenNameWeight * given_score;
        active_weight += kGivenNameWeight;
        used_initial = given_initial;
        full_given_compared = !given_initial;
    }

    if (!a.patronymic.empty() && !b.patronymic.empty()) {
        bool pat_initial = false;
        const double pat_score = score_optional_token(a.patronymic, b.patronymic, pat_initial);
        weighted_sum += kPatronymicWeight * pat_score;
        active_weight += kPatronymicWeight;
        used_initial = used_initial || pat_initial;
    }

    return NameScoreResult{
        .score = weighted_sum / active_weight,
        .full_given_compared = full_given_compared,
        .used_initial = used_initial,
    };
}

[[nodiscard]] constexpr bool passes_chrono_window(const YearInterval& a, const YearInterval& b,
                                                  const int32_t window) noexcept {
    if (!a.known || !b.known) {
        return true;
    }
    return (a.min_year - window) <= b.max_year && (b.min_year - window) <= a.max_year;
}

[[nodiscard]] DateScoreResult score_single_interval(const YearInterval& a,
                                                    const YearInterval& b) noexcept {
    if (!a.known || !b.known) {
        return {};
    }

    const int32_t gap =
        std::max(0, std::max(a.min_year, b.min_year) - std::min(a.max_year, b.max_year));
    if (gap > kDateVetoYears) {
        return DateScoreResult{.score = 0.0, .vetoed = true};
    }
    if (gap == 0) {
        return DateScoreResult{.score = 1.0, .vetoed = false};
    }
    if (gap <= kDateDecayYears) {
        const double ratio = static_cast<double>(gap) / static_cast<double>(kDateDecayYears);
        return DateScoreResult{.score = 1.0 - ratio, .vetoed = false};
    }
    return DateScoreResult{.score = 0.0, .vetoed = false};
}

[[nodiscard]] DateScoreResult score_dates(const PreparedRecord& a,
                                          const PreparedRecord& b) noexcept {
    const DateScoreResult birth = score_single_interval(a.birth, b.birth);
    if (birth.vetoed) {
        return birth;
    }

    const DateScoreResult death = score_single_interval(a.death, b.death);
    if (death.vetoed) {
        return death;
    }

    const bool has_birth = birth.score >= 0.0;
    const bool has_death = death.score >= 0.0;
    if (has_birth && has_death) {
        return DateScoreResult{.score = (birth.score + death.score) / 2.0, .vetoed = false};
    }
    if (has_birth) {
        return birth;
    }
    if (has_death) {
        return death;
    }
    return {};
}

[[nodiscard]] double jaccard_sorted(const std::span<const uint64_t> a,
                                    const std::span<const uint64_t> b) noexcept {
    if (a.empty() || b.empty()) {
        return -1.0;
    }

    std::size_t i = 0;
    std::size_t j = 0;
    std::size_t intersection = 0;

    while (i < a.size() && j < b.size()) {
        if (a[i] == b[j]) {
            ++intersection;
            ++i;
            ++j;
        } else if (a[i] < b[j]) {
            ++i;
        } else {
            ++j;
        }
    }

    const std::size_t union_size = a.size() + b.size() - intersection;
    return static_cast<double>(intersection) / static_cast<double>(union_size);
}

[[nodiscard]] double compute_total_score(const double name_score, const double date_score,
                                         const double ctx_score, const ERConfig& config) noexcept {
    const bool use_date = (date_score >= 0.0) && (config.weight_date > 0.0);
    const bool use_ctx = (ctx_score >= 0.0) && (config.weight_context > 0.0);

    if (!use_date && !use_ctx) {
        return name_score;
    }

    double max_w = config.weight_name;
    if (use_date) {
        max_w = std::max(max_w, config.weight_date);
    }
    if (use_ctx) {
        max_w = std::max(max_w, config.weight_context);
    }

    const double w_name = config.weight_name / max_w;
    const double w_date = use_date ? (config.weight_date / max_w) : 0.0;
    const double w_ctx = use_ctx ? (config.weight_context / max_w) : 0.0;

    double weighted_sum = w_name * name_score;
    if (use_date) {
        weighted_sum += w_date * date_score;
    }
    if (use_ctx) {
        weighted_sum += w_ctx * ctx_score;
    }

    return weighted_sum / (w_name + w_date + w_ctx);
}

[[nodiscard]] std::optional<ERMatch> evaluate_pair(const PreparedRecord& a, const PreparedRecord& b,
                                                   const ERConfig& config) {
    if ((!a.is_new && !b.is_new) || a.entity_id == b.entity_id) {
        return std::nullopt;
    }

    if (!passes_chrono_window(a.birth, b.birth, config.chrono_window_years)) {
        return std::nullopt;
    }

    const NameScoreResult name_res = score_prepared_names(a, b, config.min_surname_jw);
    if (name_res.score <= 0.0) {
        return std::nullopt;
    }

    const DateScoreResult date_res = score_dates(a, b);
    if (date_res.vetoed) {
        return std::nullopt;
    }

    const double ctx_score = jaccard_sorted(a.context_hashes, b.context_hashes);
    const double total_score =
        compute_total_score(name_res.score, date_res.score, ctx_score, config);
    if (total_score < config.hitl_threshold) {
        return std::nullopt;
    }

    // Auto-Merge Guard: initials or missing given names require date or context corroboration.
    const bool full_name_confirmed = name_res.full_given_compared && !name_res.used_initial;
    const bool corroborated = (date_res.score >= kAutoMergeDateGuard) || (ctx_score > 0.0);
    const bool allow_auto_merge =
        (total_score >= config.auto_merge_threshold) && (full_name_confirmed || corroborated);

    return ERMatch{
        .left_id = std::min(a.entity_id, b.entity_id),
        .right_id = std::max(a.entity_id, b.entity_id),
        .total_score = total_score,
        .name_score = name_res.score,
        .date_score = date_res.score,
        .context_score = ctx_score,
        .decision = allow_auto_merge ? MatchDecision::AutoMerge : MatchDecision::HitlReview,
    };
}

void process_block(const std::span<const PreparedRecord> prepared, const PhoneticBlock& block,
                   const ERConfig& config, std::vector<ERMatch>& out) {
    for (std::size_t i = 0; i < block.new_indices.size(); ++i) {
        const PreparedRecord& rec_a = prepared[block.new_indices[i]];
        for (std::size_t j = i + 1; j < block.new_indices.size(); ++j) {
            if (auto match = evaluate_pair(rec_a, prepared[block.new_indices[j]], config);
                match.has_value()) {
                out.push_back(*match);
            }
        }
        for (const std::size_t existing_idx : block.existing_indices) {
            if (auto match = evaluate_pair(rec_a, prepared[existing_idx], config);
                match.has_value()) {
                out.push_back(*match);
            }
        }
    }
}

struct ERWorkerContext {
    std::span<const PreparedRecord> prepared;
    std::span<const PhoneticBlock> blocks;
    const ERConfig& config;
    std::vector<std::vector<ERMatch>>& thread_outputs;
    std::atomic<std::size_t> next_block{0};
    std::atomic<bool> failed{false};
    std::mutex exc_mutex;
    std::exception_ptr first_exception;

    ERWorkerContext(const std::span<const PreparedRecord> prepared_ref,
                    const std::span<const PhoneticBlock> blocks_ref, const ERConfig& config_ref,
                    std::vector<std::vector<ERMatch>>& outputs_ref) noexcept
        : prepared(prepared_ref), blocks(blocks_ref), config(config_ref),
          thread_outputs(outputs_ref) {}
};

void run_er_worker(ERWorkerContext& ctx, const std::size_t worker_id,
                   const std::stop_token& stop_token) noexcept {
    std::vector<ERMatch>& local_out = ctx.thread_outputs[worker_id];
    while (!stop_token.stop_requested() && !ctx.failed.load()) {
        const std::size_t block_idx = ctx.next_block.fetch_add(1);
        if (block_idx >= ctx.blocks.size()) {
            break;
        }
        try {
            process_block(ctx.prepared, ctx.blocks[block_idx], ctx.config, local_out);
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

void sort_matches_deterministically(std::vector<ERMatch>& matches) {
    std::ranges::sort(matches, [](const ERMatch& lhs, const ERMatch& rhs) {
        if (lhs.total_score != rhs.total_score) {
            return lhs.total_score > rhs.total_score;
        }
        if (lhs.left_id != rhs.left_id) {
            return lhs.left_id < rhs.left_id;
        }
        return lhs.right_id < rhs.right_id;
    });
}

} // namespace

double jaro_winkler_u32(const std::u32string_view a, const std::u32string_view b,
                        const double prefix_scale) {
    if (!std::isfinite(prefix_scale) || prefix_scale < 0.0 || prefix_scale > 0.25) {
        throw std::invalid_argument("prefix_scale must be finite and in [0.0, 0.25]");
    }
    if (a.empty() && b.empty()) {
        return 1.0;
    }
    if (a.empty() || b.empty()) {
        return 0.0;
    }
    if (a == b) {
        return 1.0;
    }

    double jaro = 0.0;
    if (a.size() <= kStackBufferLimit && b.size() <= kStackBufferLimit) {
        std::array<uint8_t, kStackBufferLimit> a_buf{};
        std::array<uint8_t, kStackBufferLimit> b_buf{};
        jaro = compute_jaro_impl(a, b, std::span(a_buf).first(a.size()),
                                 std::span(b_buf).first(b.size()));
    } else {
        std::vector<uint8_t> a_buf(a.size(), 0U);
        std::vector<uint8_t> b_buf(b.size(), 0U);
        jaro = compute_jaro_impl(a, b, a_buf, b_buf);
    }

    if (jaro == 0.0) {
        return 0.0;
    }

    const std::size_t prefix_cap = std::min({a.size(), b.size(), kMaxWinklerPrefix});
    std::size_t prefix_len = 0;
    while (prefix_len < prefix_cap && a[prefix_len] == b[prefix_len]) {
        ++prefix_len;
    }

    return jaro + (static_cast<double>(prefix_len) * prefix_scale * (1.0 - jaro));
}

double score_person_names(const EntityRecord& a, const EntityRecord& b,
                          const double min_surname_jw) {
    if (!is_unit_interval(min_surname_jw)) {
        throw std::invalid_argument("min_surname_jw must be finite and in [0, 1]");
    }
    const PreparedRecord prep_a = prepare_record(a);
    const PreparedRecord prep_b = prepare_record(b);
    return score_prepared_names(prep_a, prep_b, min_surname_jw).score;
}

std::vector<ERMatch> run_entity_resolution(const std::span<const EntityRecord> records,
                                           const ERConfig& config) {
    validate_config(config);

    if (records.size() < 2U) {
        return {};
    }

    std::vector<PreparedRecord> prepared;
    prepared.reserve(records.size());
    std::unordered_map<std::string, PhoneticBlock> block_map;
    block_map.reserve(records.size());

    for (std::size_t i = 0; i < records.size(); ++i) {
        prepared.push_back(prepare_record(records[i]));
        if (!prepared.back().surname_phonetic.empty()) {
            PhoneticBlock& block = block_map[prepared.back().surname_phonetic];
            if (prepared.back().is_new) {
                block.new_indices.push_back(i);
            } else {
                block.existing_indices.push_back(i);
            }
        }
    }

    std::vector<PhoneticBlock> blocks;
    blocks.reserve(block_map.size());
    for (auto& block : std::views::values(block_map)) {
        if (!block.new_indices.empty() &&
            (block.new_indices.size() + block.existing_indices.size() >= 2U)) {
            blocks.push_back(std::move(block));
        }
    }

    if (blocks.empty()) {
        return {};
    }

    // LPT scheduling: process blocks with the largest pair workload first.
    std::ranges::sort(blocks, [](const PhoneticBlock& lhs, const PhoneticBlock& rhs) {
        return lhs.pair_count() > rhs.pair_count();
    });

    uint32_t worker_count = config.num_threads;
    if (worker_count == 0U) {
        worker_count = std::thread::hardware_concurrency();
        if (worker_count == 0U) {
            worker_count = 1U;
        }
    }
    worker_count = static_cast<uint32_t>(std::min<std::size_t>(worker_count, blocks.size()));

    std::vector<ERMatch> matches;
    if (blocks.size() < kMinParallelBlocks || worker_count <= 1U) {
        for (const auto& block : blocks) {
            process_block(prepared, block, config, matches);
        }
        sort_matches_deterministically(matches);
        return matches;
    }

    std::vector<std::vector<ERMatch>> thread_outputs(worker_count);
    ERWorkerContext ctx(prepared, blocks, config, thread_outputs);
    {
        std::vector<std::jthread> workers;
        workers.reserve(worker_count);
        try {
            for (uint32_t t = 0; t < worker_count; ++t) {
                workers.emplace_back([&ctx, t](const std::stop_token& stop_token) {
                    run_er_worker(ctx, t, stop_token);
                });
            }
        } catch (...) {
            ctx.failed.store(true);
            throw;
        }
        for (auto& worker : workers) {
            worker.join();
        }
    }

    if (ctx.first_exception) {
        std::rethrow_exception(ctx.first_exception);
    }

    std::size_t total_matches = 0;
    for (const auto& local : thread_outputs) {
        total_matches += local.size();
    }
    matches.reserve(total_matches);
    for (const auto& local : thread_outputs) {
        matches.insert(matches.end(), local.begin(), local.end());
    }

    sort_matches_deterministically(matches);
    return matches;
}

} // namespace prosopo