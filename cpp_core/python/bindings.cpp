// clang-format off
#include <nanobind/nanobind.h>
// clang-format on

#include "prosopography/entity_resolution.h"
#include "prosopography/graph_analytics.h"
#include "prosopography/text_norm.h"

#include <cstdint>
#include <nanobind/stl/optional.h>
#include <nanobind/stl/string.h>
#include <nanobind/stl/string_view.h>
#include <nanobind/stl/vector.h>
#include <new>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace nb = nanobind;
using namespace nb::literals;

namespace {

void bind_text_norm(nb::module_& m) {
    nb::class_<prosopo::NormalizedText>(m, "NormalizedText")
        .def_prop_ro(
            "text",
            [](const prosopo::NormalizedText& self) { return prosopo::utf32_to_utf8(self.text); })
        .def_ro("norm_to_orig", &prosopo::NormalizedText::norm_to_orig);

    nb::class_<prosopo::OffsetMatch>(m, "OffsetMatch")
        .def_ro("char_start", &prosopo::OffsetMatch::char_start)
        .def_ro("char_end", &prosopo::OffsetMatch::char_end)
        .def_ro("edit_distance", &prosopo::OffsetMatch::edit_distance)
        .def_ro("similarity", &prosopo::OffsetMatch::similarity);

    m.def("normalize_historical_ru", &prosopo::normalize_historical_ru, "text"_a);
    m.def("normalize_historical_ru_with_map", &prosopo::normalize_historical_ru_with_map, "text"_a);
    m.def("phonetic_code_ru", &prosopo::phonetic_code_ru, "surname"_a);

    m.def("find_quote_offset", &prosopo::find_quote_offset, "chunk"_a, "quote"_a,
          "chunk_base_u32_offset"_a = 0, "max_error_ratio"_a = 0.25,
          nb::call_guard<nb::gil_scoped_release>());

    m.def(
        "find_quote_offsets_batch",
        [](const std::string_view chunk, const std::vector<std::string>& quotes,
           const int32_t chunk_base_u32_offset, const double max_error_ratio,
           const uint32_t num_threads) {
            return prosopo::find_quote_offsets_batch(chunk, quotes, chunk_base_u32_offset,
                                                     max_error_ratio, num_threads);
        },
        "chunk"_a, "quotes"_a, "chunk_base_u32_offset"_a = 0, "max_error_ratio"_a = 0.25,
        "num_threads"_a = 0, nb::call_guard<nb::gil_scoped_release>());
}

void bind_entity_resolution(nb::module_& m) {
    m.attr("YEAR_UNKNOWN") = prosopo::kYearUnknown;

    nb::enum_<prosopo::MatchDecision>(m, "MatchDecision")
        .value("HitlReview", prosopo::MatchDecision::HitlReview)
        .value("AutoMerge", prosopo::MatchDecision::AutoMerge);

    nb::class_<prosopo::ERConfig>(m, "ERConfig")
        .def(
            "__init__",
            [](prosopo::ERConfig* self, const double auto_merge_threshold,
               const double hitl_threshold, const int16_t chrono_window_years,
               const double weight_name, const double weight_date, const double weight_context,
               const double min_surname_jw, const uint32_t num_threads) {
                new (self) prosopo::ERConfig{
                    .auto_merge_threshold = auto_merge_threshold,
                    .hitl_threshold = hitl_threshold,
                    .chrono_window_years = chrono_window_years,
                    .weight_name = weight_name,
                    .weight_date = weight_date,
                    .weight_context = weight_context,
                    .min_surname_jw = min_surname_jw,
                    .num_threads = num_threads,
                };
            },
            "auto_merge_threshold"_a = 0.90, "hitl_threshold"_a = 0.65,
            "chrono_window_years"_a = 15, "weight_name"_a = 0.55, "weight_date"_a = 0.25,
            "weight_context"_a = 0.20, "min_surname_jw"_a = 0.80, "num_threads"_a = 0)
        .def_rw("auto_merge_threshold", &prosopo::ERConfig::auto_merge_threshold)
        .def_rw("hitl_threshold", &prosopo::ERConfig::hitl_threshold)
        .def_rw("chrono_window_years", &prosopo::ERConfig::chrono_window_years)
        .def_rw("weight_name", &prosopo::ERConfig::weight_name)
        .def_rw("weight_date", &prosopo::ERConfig::weight_date)
        .def_rw("weight_context", &prosopo::ERConfig::weight_context)
        .def_rw("min_surname_jw", &prosopo::ERConfig::min_surname_jw)
        .def_rw("num_threads", &prosopo::ERConfig::num_threads);

    nb::class_<prosopo::EntityRecord>(m, "EntityRecord")
        .def(
            "__init__",
            [](prosopo::EntityRecord* self, const uint64_t entity_id, std::string surname,
               std::string given_name, std::string patronymic, std::string surname_phonetic,
               const int16_t birth_min, const int16_t birth_max, const int16_t death_min,
               const int16_t death_max, std::vector<uint64_t> context_hashes, const bool is_new) {
                new (self) prosopo::EntityRecord{
                    .entity_id = entity_id,
                    .surname = std::move(surname),
                    .given_name = std::move(given_name),
                    .patronymic = std::move(patronymic),
                    .surname_phonetic = std::move(surname_phonetic),
                    .birth_min = birth_min,
                    .birth_max = birth_max,
                    .death_min = death_min,
                    .death_max = death_max,
                    .context_hashes = std::move(context_hashes),
                    .is_new = is_new,
                };
            },
            "entity_id"_a = 0, "surname"_a = "", "given_name"_a = "", "patronymic"_a = "",
            "surname_phonetic"_a = "", "birth_min"_a = prosopo::kYearUnknown,
            "birth_max"_a = prosopo::kYearUnknown, "death_min"_a = prosopo::kYearUnknown,
            "death_max"_a = prosopo::kYearUnknown, "context_hashes"_a = std::vector<uint64_t>{},
            "is_new"_a = true)
        .def_rw("entity_id", &prosopo::EntityRecord::entity_id)
        .def_rw("surname", &prosopo::EntityRecord::surname)
        .def_rw("given_name", &prosopo::EntityRecord::given_name)
        .def_rw("patronymic", &prosopo::EntityRecord::patronymic)
        .def_rw("surname_phonetic", &prosopo::EntityRecord::surname_phonetic)
        .def_rw("birth_min", &prosopo::EntityRecord::birth_min)
        .def_rw("birth_max", &prosopo::EntityRecord::birth_max)
        .def_rw("death_min", &prosopo::EntityRecord::death_min)
        .def_rw("death_max", &prosopo::EntityRecord::death_max)
        .def_rw("context_hashes", &prosopo::EntityRecord::context_hashes)
        .def_rw("is_new", &prosopo::EntityRecord::is_new);

    nb::class_<prosopo::ERMatch>(m, "ERMatch")
        .def_ro("left_id", &prosopo::ERMatch::left_id)
        .def_ro("right_id", &prosopo::ERMatch::right_id)
        .def_ro("total_score", &prosopo::ERMatch::total_score)
        .def_ro("name_score", &prosopo::ERMatch::name_score)
        .def_ro("date_score", &prosopo::ERMatch::date_score)
        .def_ro("context_score", &prosopo::ERMatch::context_score)
        .def_ro("decision", &prosopo::ERMatch::decision);

    m.def(
        "jaro_winkler",
        [](const std::string_view a, const std::string_view b, const double prefix_scale) {
            return prosopo::jaro_winkler_u32(prosopo::utf8_to_utf32(a), prosopo::utf8_to_utf32(b),
                                             prefix_scale);
        },
        "a"_a, "b"_a, "prefix_scale"_a = 0.1);

    m.def("score_person_names", &prosopo::score_person_names, "a"_a, "b"_a,
          "min_surname_jw"_a = 0.80);

    m.def(
        "run_entity_resolution",
        [](const std::vector<prosopo::EntityRecord>& records, const prosopo::ERConfig& config) {
            const prosopo::ERConfig config_snapshot = config;
            const nb::gil_scoped_release release;
            return prosopo::run_entity_resolution(records, config_snapshot);
        },
        "records"_a, "config"_a = prosopo::ERConfig{});
}

void bind_graph_analytics(nb::module_& m) {
    m.attr("GRAPH_YEAR_UNKNOWN") = prosopo::kGraphYearUnknown;

    nb::class_<prosopo::WeightedEdge>(m, "WeightedEdge")
        .def(
            "__init__",
            [](prosopo::WeightedEdge* self, const uint64_t u, const uint64_t v,
               const double weight) {
                new (self) prosopo::WeightedEdge{.u = u, .v = v, .weight = weight};
            },
            "u"_a = 0, "v"_a = 0, "weight"_a = 1.0)
        .def_rw("u", &prosopo::WeightedEdge::u)
        .def_rw("v", &prosopo::WeightedEdge::v)
        .def_rw("weight", &prosopo::WeightedEdge::weight);

    nb::class_<prosopo::AffiliationRecord>(m, "AffiliationRecord")
        .def(
            "__init__",
            [](prosopo::AffiliationRecord* self, const uint64_t person_id,
               const uint64_t institution_id, const int16_t start_year, const int16_t end_year,
               const double weight) {
                new (self) prosopo::AffiliationRecord{
                    .person_id = person_id,
                    .institution_id = institution_id,
                    .start_year = start_year,
                    .end_year = end_year,
                    .weight = weight,
                };
            },
            "person_id"_a = 0, "institution_id"_a = 0, "start_year"_a = prosopo::kGraphYearUnknown,
            "end_year"_a = prosopo::kGraphYearUnknown, "weight"_a = 1.0)
        .def_rw("person_id", &prosopo::AffiliationRecord::person_id)
        .def_rw("institution_id", &prosopo::AffiliationRecord::institution_id)
        .def_rw("start_year", &prosopo::AffiliationRecord::start_year)
        .def_rw("end_year", &prosopo::AffiliationRecord::end_year)
        .def_rw("weight", &prosopo::AffiliationRecord::weight);

    nb::class_<prosopo::GraphBuildConfig>(m, "GraphBuildConfig")
        .def(
            "__init__",
            [](prosopo::GraphBuildConfig* self, const double projection_weight,
               const bool normalize_projection_by_size, const int16_t overlap_tolerance_years,
               const std::size_t max_institution_members) {
                new (self) prosopo::GraphBuildConfig{
                    .projection_weight = projection_weight,
                    .normalize_projection_by_size = normalize_projection_by_size,
                    .overlap_tolerance_years = overlap_tolerance_years,
                    .max_institution_members = max_institution_members,
                };
            },
            "projection_weight"_a = 0.5, "normalize_projection_by_size"_a = true,
            "overlap_tolerance_years"_a = 0, "max_institution_members"_a = 500)
        .def_rw("projection_weight", &prosopo::GraphBuildConfig::projection_weight)
        .def_rw("normalize_projection_by_size",
                &prosopo::GraphBuildConfig::normalize_projection_by_size)
        .def_rw("overlap_tolerance_years", &prosopo::GraphBuildConfig::overlap_tolerance_years)
        .def_rw("max_institution_members", &prosopo::GraphBuildConfig::max_institution_members);

    nb::class_<prosopo::CSRGraph>(m, "CSRGraph")
        .def(nb::init<>())
        .def_rw("index_to_id", &prosopo::CSRGraph::index_to_id)
        .def_rw("row_ptr", &prosopo::CSRGraph::row_ptr)
        .def_rw("col_idx", &prosopo::CSRGraph::col_idx)
        .def_rw("weights", &prosopo::CSRGraph::weights)
        .def_rw("total_weight", &prosopo::CSRGraph::total_weight)
        .def_prop_ro("node_count", &prosopo::CSRGraph::node_count)
        .def_prop_ro("edge_count", &prosopo::CSRGraph::edge_count);

    nb::class_<prosopo::PageRankConfig>(m, "PageRankConfig")
        .def(
            "__init__",
            [](prosopo::PageRankConfig* self, const double damping, const double tolerance,
               const uint32_t max_iterations) {
                new (self) prosopo::PageRankConfig{
                    .damping = damping,
                    .tolerance = tolerance,
                    .max_iterations = max_iterations,
                };
            },
            "damping"_a = 0.85, "tolerance"_a = 1e-6, "max_iterations"_a = 100)
        .def_rw("damping", &prosopo::PageRankConfig::damping)
        .def_rw("tolerance", &prosopo::PageRankConfig::tolerance)
        .def_rw("max_iterations", &prosopo::PageRankConfig::max_iterations);

    nb::class_<prosopo::BetweennessConfig>(m, "BetweennessConfig")
        .def(
            "__init__",
            [](prosopo::BetweennessConfig* self, const bool normalized,
               const uint32_t num_threads) {
                new (self) prosopo::BetweennessConfig{
                    .normalized = normalized,
                    .num_threads = num_threads,
                };
            },
            "normalized"_a = true, "num_threads"_a = 0)
        .def_rw("normalized", &prosopo::BetweennessConfig::normalized)
        .def_rw("num_threads", &prosopo::BetweennessConfig::num_threads);

    nb::class_<prosopo::LouvainConfig>(m, "LouvainConfig")
        .def(
            "__init__",
            [](prosopo::LouvainConfig* self, const double min_modularity_gain,
               const uint32_t max_levels, const uint32_t max_local_passes) {
                new (self) prosopo::LouvainConfig{
                    .min_modularity_gain = min_modularity_gain,
                    .max_levels = max_levels,
                    .max_local_passes = max_local_passes,
                };
            },
            "min_modularity_gain"_a = 1e-6, "max_levels"_a = 20, "max_local_passes"_a = 50)
        .def_rw("min_modularity_gain", &prosopo::LouvainConfig::min_modularity_gain)
        .def_rw("max_levels", &prosopo::LouvainConfig::max_levels)
        .def_rw("max_local_passes", &prosopo::LouvainConfig::max_local_passes);

    nb::class_<prosopo::LouvainResult>(m, "LouvainResult")
        .def_ro("community_ids", &prosopo::LouvainResult::community_ids)
        .def_ro("num_communities", &prosopo::LouvainResult::num_communities)
        .def_ro("modularity", &prosopo::LouvainResult::modularity);

    nb::class_<prosopo::GraphAnalyticsResult>(m, "GraphAnalyticsResult")
        .def_ro("node_ids", &prosopo::GraphAnalyticsResult::node_ids)
        .def_ro("pagerank", &prosopo::GraphAnalyticsResult::pagerank)
        .def_ro("betweenness", &prosopo::GraphAnalyticsResult::betweenness)
        .def_ro("community_ids", &prosopo::GraphAnalyticsResult::community_ids)
        .def_ro("num_communities", &prosopo::GraphAnalyticsResult::num_communities)
        .def_ro("modularity", &prosopo::GraphAnalyticsResult::modularity);

    m.def(
        "build_csr_graph",
        [](const std::vector<prosopo::WeightedEdge>& direct_edges,
           const std::vector<prosopo::AffiliationRecord>& affiliations,
           const prosopo::GraphBuildConfig& config, const std::vector<uint64_t>& extra_node_ids) {
            const prosopo::GraphBuildConfig config_snapshot = config;
            const nb::gil_scoped_release release;
            return prosopo::build_csr_graph(direct_edges, affiliations, config_snapshot,
                                            extra_node_ids);
        },
        "direct_edges"_a, "affiliations"_a = std::vector<prosopo::AffiliationRecord>{},
        "config"_a = prosopo::GraphBuildConfig{}, "extra_node_ids"_a = std::vector<uint64_t>{});

    m.def(
        "compute_pagerank",
        [](const prosopo::CSRGraph& graph, const prosopo::PageRankConfig& config) {
            const prosopo::CSRGraph graph_snapshot = graph;
            const prosopo::PageRankConfig config_snapshot = config;
            const nb::gil_scoped_release release;
            return prosopo::compute_pagerank(graph_snapshot, config_snapshot);
        },
        "graph"_a, "config"_a = prosopo::PageRankConfig{});

    m.def(
        "compute_betweenness_centrality",
        [](const prosopo::CSRGraph& graph, const prosopo::BetweennessConfig& config) {
            const prosopo::CSRGraph graph_snapshot = graph;
            const prosopo::BetweennessConfig config_snapshot = config;
            const nb::gil_scoped_release release;
            return prosopo::compute_betweenness_centrality(graph_snapshot, config_snapshot);
        },
        "graph"_a, "config"_a = prosopo::BetweennessConfig{});

    m.def(
        "detect_communities_louvain",
        [](const prosopo::CSRGraph& graph, const prosopo::LouvainConfig& config) {
            const prosopo::CSRGraph graph_snapshot = graph;
            const prosopo::LouvainConfig config_snapshot = config;
            const nb::gil_scoped_release release;
            return prosopo::detect_communities_louvain(graph_snapshot, config_snapshot);
        },
        "graph"_a, "config"_a = prosopo::LouvainConfig{});

    m.def(
        "compute_graph_analytics",
        [](const prosopo::CSRGraph& graph, const prosopo::PageRankConfig& pr_config,
           const prosopo::BetweennessConfig& bc_config,
           const prosopo::LouvainConfig& louvain_config) {
            const prosopo::CSRGraph graph_snapshot = graph;
            const prosopo::PageRankConfig pr_snapshot = pr_config;
            const prosopo::BetweennessConfig bc_snapshot = bc_config;
            const prosopo::LouvainConfig louvain_snapshot = louvain_config;
            const nb::gil_scoped_release release;
            return prosopo::compute_graph_analytics(graph_snapshot, pr_snapshot, bc_snapshot,
                                                    louvain_snapshot);
        },
        "graph"_a, "pr_config"_a = prosopo::PageRankConfig{},
        "bc_config"_a = prosopo::BetweennessConfig{},
        "louvain_config"_a = prosopo::LouvainConfig{});
}

} // namespace

NB_MODULE(prosopo_core, m) {
    m.doc() = "C++20 computational core for the historical Russian prosopography system";
    bind_text_norm(m);
    bind_entity_resolution(m);
    bind_graph_analytics(m);
}
