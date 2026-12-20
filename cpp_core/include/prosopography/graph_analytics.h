#pragma once

#include <cstddef>
#include <cstdint>
#include <span>
#include <vector>

namespace prosopo {

inline constexpr int16_t kGraphYearUnknown = -32768;

struct WeightedEdge {
    uint64_t u = 0;
    uint64_t v = 0;
    double weight = 1.0;
};

struct AffiliationRecord {
    uint64_t person_id = 0;
    uint64_t institution_id = 0;
    int16_t start_year = kGraphYearUnknown;
    int16_t end_year = kGraphYearUnknown;
    double weight = 1.0;
};

struct GraphBuildConfig {
    double projection_weight = 0.5;
    bool normalize_projection_by_size = true;
    int16_t overlap_tolerance_years = 0;
    std::size_t max_institution_members = 500;
};

// Symmetric (undirected) weighted CSR graph.
// Analytics functions require reciprocal (u, v, w) and (v, u, w) entries,
// which build_csr_graph() guarantees automatically.
struct CSRGraph {
    std::vector<uint64_t> index_to_id;
    std::vector<uint32_t> row_ptr;
    std::vector<uint32_t> col_idx;
    std::vector<double> weights;
    double total_weight = 0.0;

    [[nodiscard]] uint32_t node_count() const noexcept {
        return static_cast<uint32_t>(index_to_id.size());
    }

    [[nodiscard]] std::size_t edge_count() const noexcept {
        return col_idx.size() / 2U;
    }
};

struct PageRankConfig {
    double damping = 0.85;
    double tolerance = 1e-6;
    uint32_t max_iterations = 100;
};

struct BetweennessConfig {
    bool normalized = true;
    uint32_t num_threads = 0;
};

struct LouvainConfig {
    double min_modularity_gain = 1e-6;
    uint32_t max_levels = 20;
    uint32_t max_local_passes = 50;
};

struct LouvainResult {
    std::vector<uint32_t> community_ids;
    uint32_t num_communities = 0;
    double modularity = 0.0;
};

struct GraphAnalyticsResult {
    std::vector<uint64_t> node_ids;
    std::vector<double> pagerank;
    std::vector<double> betweenness;
    std::vector<uint32_t> community_ids;
    uint32_t num_communities = 0;
    double modularity = 0.0;
};

[[nodiscard]] CSRGraph build_csr_graph(std::span<const WeightedEdge> direct_edges,
                                       std::span<const AffiliationRecord> affiliations = {},
                                       const GraphBuildConfig& config = {},
                                       std::span<const uint64_t> extra_node_ids = {});

[[nodiscard]] std::vector<double> compute_pagerank(const CSRGraph& graph,
                                                   const PageRankConfig& config = {});

[[nodiscard]] std::vector<double>
compute_betweenness_centrality(const CSRGraph& graph, const BetweennessConfig& config = {});

[[nodiscard]] LouvainResult detect_communities_louvain(const CSRGraph& graph,
                                                       const LouvainConfig& config = {});

[[nodiscard]] GraphAnalyticsResult
compute_graph_analytics(const CSRGraph& graph, const PageRankConfig& pr_config = {},
                        const BetweennessConfig& bc_config = {},
                        const LouvainConfig& louvain_config = {});

} // namespace prosopo
