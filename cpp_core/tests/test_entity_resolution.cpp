#include "prosopography/entity_resolution.h"

#include <gtest/gtest.h>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

namespace prosopo {
namespace {

TEST(EntityResolutionTest, JaroWinkler_KnownValuesAndEdgeCases) {
    EXPECT_DOUBLE_EQ(jaro_winkler_u32(U"", U""), 1.0);
    EXPECT_DOUBLE_EQ(jaro_winkler_u32(U"иванов", U""), 0.0);
    EXPECT_DOUBLE_EQ(jaro_winkler_u32(U"", U"иванов"), 0.0);
    EXPECT_DOUBLE_EQ(jaro_winkler_u32(U"иванов", U"иванов"), 1.0);
    EXPECT_DOUBLE_EQ(jaro_winkler_u32(U"а", U"а"), 1.0);
    EXPECT_DOUBLE_EQ(jaro_winkler_u32(U"а", U"б"), 0.0);

    // Classic Winkler reference pair: MARTHA vs MARHTA (~0.9611)
    EXPECT_NEAR(jaro_winkler_u32(U"martha", U"marhta"), 0.961111, 1e-5);

    // Cyrillic transposition and prefix boost
    // Cyrillic substitution with repeated 'о' inside match window: exact JW = 0.89
    EXPECT_NEAR(jaro_winkler_u32(U"волконский", U"валконский"), 0.89, 1e-9);

    // Strings longer than 64 codepoints exercise the heap fallback buffer
    const std::u32string long_a(80, U'а');
    std::u32string long_b = long_a;
    long_b[79] = U'б';
    const double long_score = jaro_winkler_u32(long_a, long_b);
    EXPECT_GT(long_score, 0.98);
    EXPECT_LT(long_score, 1.0);

    // Invalid prefix_scale throws
    EXPECT_THROW((void)jaro_winkler_u32(U"а", U"а", -0.1), std::invalid_argument);
    EXPECT_THROW((void)jaro_winkler_u32(U"а", U"а", 0.30), std::invalid_argument);
    EXPECT_THROW((void)jaro_winkler_u32(U"а", U"а", std::numeric_limits<double>::quiet_NaN()),
                 std::invalid_argument);
}

TEST(EntityResolutionTest, ScorePersonNames_PreReformAndInitials) {
    const EntityRecord full_prereform{
        .entity_id = 1,
        .surname = "Ивановъ",
        .given_name = "Петръ",
        .patronymic = "Сергѣевичъ",
    };
    const EntityRecord full_modern{
        .entity_id = 2,
        .surname = "Иванов",
        .given_name = "Петр",
        .patronymic = "Сергеевич",
    };
    EXPECT_DOUBLE_EQ(score_person_names(full_prereform, full_modern), 1.0);

    // Initials with trailing dots match full name at high score (< 1.0)
    const EntityRecord initials{
        .entity_id = 3,
        .surname = "Иванов",
        .given_name = "П.",
        .patronymic = "С.",
    };
    const double init_score = score_person_names(full_prereform, initials);
    EXPECT_NEAR(init_score, 0.55 + (0.25 * 0.95) + (0.20 * 0.95), 1e-9);

    // Mismatched initial drops given_name component to 0.0
    const EntityRecord wrong_initial{
        .entity_id = 4,
        .surname = "Иванов",
        .given_name = "А.",
        .patronymic = "С.",
    };
    EXPECT_LT(score_person_names(full_prereform, wrong_initial), init_score);

    // Dissimilar surname triggers early cutoff (0.0)
    const EntityRecord other_surname{
        .entity_id = 5,
        .surname = "Петров",
        .given_name = "Петр",
        .patronymic = "Сергеевич",
    };
    EXPECT_DOUBLE_EQ(score_person_names(full_modern, other_surname), 0.0);

    EXPECT_THROW((void)score_person_names(full_modern, full_prereform, 1.5), std::invalid_argument);
}

TEST(EntityResolutionTest, AutoMergeGuardProtectsInitialsWithoutCorroboration) {
    // Initials without dates or context: high total_score (>= 0.90) but downgraded to HitlReview
    const std::vector<EntityRecord> no_context = {
        EntityRecord{.entity_id = 10,
                     .surname = "Ивановъ",
                     .given_name = "Петръ",
                     .patronymic = "Сергѣевичъ"},
        EntityRecord{.entity_id = 20, .surname = "Иванов", .given_name = "П.", .patronymic = "С."},
    };
    const auto guarded = run_entity_resolution(no_context);
    ASSERT_EQ(guarded.size(), 1U);
    EXPECT_GE(guarded[0].total_score, 0.90);
    EXPECT_EQ(guarded[0].decision, MatchDecision::HitlReview);
    EXPECT_DOUBLE_EQ(guarded[0].date_score, -1.0);
    EXPECT_DOUBLE_EQ(guarded[0].context_score, -1.0);

    // Adding matching birth dates corroborates the initial match -> AutoMerge
    auto with_dates = no_context;
    with_dates[0].birth_min = 1795;
    with_dates[0].birth_max = 1797;
    with_dates[1].birth_min = 1796;
    with_dates[1].birth_max = 1796;
    const auto corroborated = run_entity_resolution(with_dates);
    ASSERT_EQ(corroborated.size(), 1U);
    EXPECT_EQ(corroborated[0].decision, MatchDecision::AutoMerge);
    EXPECT_DOUBLE_EQ(corroborated[0].date_score, 1.0);
}

TEST(EntityResolutionTest, DateHardVetoAndJaccardContextScoring) {
    // Same full name, but birth years differ by 12 years (> 10 hard veto) -> rejected
    const std::vector<EntityRecord> veto_records = {
        EntityRecord{.entity_id = 1,
                     .surname = "Трубецкой",
                     .given_name = "Сергей",
                     .patronymic = "Петрович",
                     .birth_min = 1790,
                     .birth_max = 1790},
        EntityRecord{.entity_id = 2,
                     .surname = "Трубецкой",
                     .given_name = "Сергей",
                     .patronymic = "Петрович",
                     .birth_min = 1802,
                     .birth_max = 1802},
    };
    EXPECT_TRUE(run_entity_resolution(veto_records).empty());

    // Unsorted duplicate context hashes are normalized internally; Jaccard = 2 / 3
    const std::vector<EntityRecord> ctx_records = {
        EntityRecord{.entity_id = 100,
                     .surname = "Волконскій",
                     .given_name = "Сергѣй",
                     .context_hashes = {300ULL, 100ULL, 100ULL}},
        EntityRecord{.entity_id = 50,
                     .surname = "Волконский",
                     .given_name = "Сергей",
                     .context_hashes = {100ULL, 300ULL, 999ULL}},
    };
    const auto matches = run_entity_resolution(ctx_records);
    ASSERT_EQ(matches.size(), 1U);
    EXPECT_EQ(matches[0].left_id, 50ULL);
    EXPECT_EQ(matches[0].right_id, 100ULL);
    EXPECT_NEAR(matches[0].context_score, 2.0 / 3.0, 1e-9);
    EXPECT_EQ(matches[0].decision, MatchDecision::AutoMerge);
}

TEST(EntityResolutionTest, IncrementalFlagSkipsExistingExistingPairs) {
    const std::vector<EntityRecord> records = {
        EntityRecord{.entity_id = 1, .surname = "Орлов", .given_name = "Михаил", .is_new = false},
        EntityRecord{.entity_id = 2, .surname = "Орлов", .given_name = "Михаил", .is_new = false},
        EntityRecord{.entity_id = 3, .surname = "Орлов", .given_name = "Михаил", .is_new = true},
    };

    const auto matches = run_entity_resolution(records);
    ASSERT_EQ(matches.size(), 2U);
    for (const auto& m : matches) {
        EXPECT_TRUE(m.left_id == 3ULL || m.right_id == 3ULL);
    }
}

TEST(EntityResolutionTest, MultithreadedMatchesSingleThreadedDeterministically) {
    std::vector<EntityRecord> records;
    const std::vector<std::string> surnames = {"Иванов",   "Петров", "Сидоров",
                                               "Кузнецов", "Орлов",  "Волков"};
    for (std::size_t i = 0; i < surnames.size(); ++i) {
        const auto base_id = static_cast<uint64_t>((2U * i) + 1U);
        records.push_back(EntityRecord{
            .entity_id = base_id,
            .surname = surnames[i] + "ъ",
            .given_name = "Александръ",
            .birth_min = 1800,
            .birth_max = 1802,
            .context_hashes = {10ULL, 20ULL},
        });
        records.push_back(EntityRecord{
            .entity_id = base_id + 1U,
            .surname = surnames[i],
            .given_name = "Александр",
            .birth_min = 1801,
            .birth_max = 1801,
            .context_hashes = {10ULL, 30ULL},
        });
    }

    ERConfig single_cfg;
    single_cfg.num_threads = 1;
    ERConfig multi_cfg;
    multi_cfg.num_threads = 4;

    const auto single_res = run_entity_resolution(records, single_cfg);
    const auto multi_res = run_entity_resolution(records, multi_cfg);

    ASSERT_EQ(single_res.size(), surnames.size());
    ASSERT_EQ(single_res.size(), multi_res.size());

    for (std::size_t i = 0; i < single_res.size(); ++i) {
        EXPECT_EQ(single_res[i].left_id, multi_res[i].left_id);
        EXPECT_EQ(single_res[i].right_id, multi_res[i].right_id);
        EXPECT_DOUBLE_EQ(single_res[i].total_score, multi_res[i].total_score);
        EXPECT_EQ(single_res[i].decision, multi_res[i].decision);
    }
}

TEST(EntityResolutionTest, EmptyAndInvalidConfigEdgeCases) {
    EXPECT_TRUE(run_entity_resolution({}).empty());
    EXPECT_TRUE(
        run_entity_resolution(std::vector<EntityRecord>{EntityRecord{.entity_id = 1}}).empty());

    ERConfig bad_thresholds;
    bad_thresholds.hitl_threshold = 0.95;
    bad_thresholds.auto_merge_threshold = 0.90;
    EXPECT_THROW((void)run_entity_resolution({}, bad_thresholds), std::invalid_argument);

    ERConfig bad_weight;
    bad_weight.weight_name = 0.0;
    EXPECT_THROW((void)run_entity_resolution({}, bad_weight), std::invalid_argument);

    ERConfig bad_window;
    bad_window.chrono_window_years = -1;
    EXPECT_THROW((void)run_entity_resolution({}, bad_window), std::invalid_argument);
}

TEST(EntityResolutionTest, ExtremeWeightsPreservePerPairScoresWithoutOverflowOrSubnormalBias) {
    // Active weights both at DBL_MAX must not overflow to NaN
    const std::vector<EntityRecord> same_records = {
        EntityRecord{.entity_id = 1,
                     .surname = "Иванов",
                     .given_name = "Петр",
                     .birth_min = 1800,
                     .birth_max = 1800},
        EntityRecord{.entity_id = 2,
                     .surname = "Иванов",
                     .given_name = "Петр",
                     .birth_min = 1800,
                     .birth_max = 1800},
    };

    ERConfig extreme_cfg;
    extreme_cfg.weight_name = std::numeric_limits<double>::max();
    extreme_cfg.weight_date = std::numeric_limits<double>::max();
    extreme_cfg.weight_context = 0.0;

    const auto same_matches = run_entity_resolution(same_records, extreme_cfg);
    ASSERT_EQ(same_matches.size(), 1U);
    EXPECT_DOUBLE_EQ(same_matches[0].total_score, 1.0);
    EXPECT_EQ(same_matches[0].decision, MatchDecision::AutoMerge);

    // Inactive DBL_MAX date weight must not collapse name_score (0.8546875) to 1.0 via subnormals
    const std::vector<EntityRecord> name_only_records = {
        EntityRecord{.entity_id = 1, .surname = "Иванов", .given_name = "Петр"},
        EntityRecord{.entity_id = 2, .surname = "Иванов", .given_name = "Павел"},
    };

    ERConfig skewed_cfg;
    skewed_cfg.weight_name = 1e-15;
    skewed_cfg.weight_date = std::numeric_limits<double>::max();
    skewed_cfg.weight_context = 0.0;

    const auto skewed_matches = run_entity_resolution(name_only_records, skewed_cfg);
    ASSERT_EQ(skewed_matches.size(), 1U);
    EXPECT_NEAR(skewed_matches[0].total_score, 0.8546875, 1e-9);
    EXPECT_EQ(skewed_matches[0].decision, MatchDecision::HitlReview);
}

} // namespace
} // namespace prosopo