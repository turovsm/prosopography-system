#pragma once

#include <cstdint>
#include <span>
#include <string>
#include <string_view>
#include <vector>

namespace prosopo {

inline constexpr int16_t kYearUnknown = -32768;

struct ERConfig {
    double auto_merge_threshold = 0.90;
    double hitl_threshold = 0.65;
    int16_t chrono_window_years = 15;
    double weight_name = 0.55;
    double weight_date = 0.25;
    double weight_context = 0.20;
    double min_surname_jw = 0.80;
    uint32_t num_threads = 0;
};

struct EntityRecord {
    uint64_t entity_id = 0;
    std::string surname;
    std::string given_name;
    std::string patronymic;
    std::string surname_phonetic;
    int16_t birth_min = kYearUnknown;
    int16_t birth_max = kYearUnknown;
    int16_t death_min = kYearUnknown;
    int16_t death_max = kYearUnknown;
    std::vector<uint64_t> context_hashes;
    bool is_new = true;
};

enum class MatchDecision : uint8_t {
    HitlReview = 1,
    AutoMerge = 2,
};

struct ERMatch {
    uint64_t left_id = 0;
    uint64_t right_id = 0;
    double total_score = 0.0;
    double name_score = 0.0;
    double date_score = -1.0;
    double context_score = -1.0;
    MatchDecision decision = MatchDecision::HitlReview;
};

[[nodiscard]] double jaro_winkler_u32(std::u32string_view a, std::u32string_view b,
                                      double prefix_scale = 0.1);

[[nodiscard]] double score_person_names(const EntityRecord& a, const EntityRecord& b,
                                        double min_surname_jw = 0.80);

[[nodiscard]] std::vector<ERMatch> run_entity_resolution(std::span<const EntityRecord> records,
                                                         const ERConfig& config = {});

} // namespace prosopo