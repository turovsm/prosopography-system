#include "prosopography/graph_analytics.h"

#include <gtest/gtest.h>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <vector>

namespace prosopo {
namespace {

TEST(GraphAnalyticsTest, BuildCsr_MergesDuplicatesFiltersSelfLoopsAndProjectsAffiliations) {
    const std::vector<WeightedEdge> edges = {
        WeightedEdge{.u = 30, .v = 10, .weight = 1.0},
        WeightedEdge{.u = 10, .v = 30, .weight = 2.0}, // Duplicate undirected edge -> weight 3.0
        WeightedEdge{.u = 10, .v = 10, .weight = 5.0}, // Self-loop ignored
    };

    const std::vector<AffiliationRecord> affiliations = {
        // Institution 100: persons 10 and 20 overlap (1815-1820 vs 1818-1825)
        AffiliationRecord{
            .person_id = 10, .institution_id = 100, .start_year = 1815, .end_year = 1820},
        AffiliationRecord{
            .person_id = 20, .institution_id = 100, .start_year = 1818, .end_year = 1825},
        // Person 40 served much later (1850-1855) -> no temporal overlap with 10 or 20
        AffiliationRecord{
            .person_id = 40, .institution_id = 100, .start_year = 1850, .end_year = 1855},
    };

    const std::vector<uint64_t> extra_nodes = {50};

    GraphBuildConfig cfg;
    cfg.projection_weight = 0.6;
    cfg.normalize_projection_by_size = true; // 3 unique members -> scale = 1 / 2 = 0.5 -> w = 0.3

    const CSRGraph graph = build_csr_graph(edges, affiliations, cfg, extra_nodes);

    // Deterministic ascending node ordering: [10, 20, 30, 40, 50]
    const std::vector<uint64_t> expected_ids = {10, 20, 30, 40, 50};
    EXPECT_EQ(graph.index_to_id, expected_ids);
    EXPECT_EQ(graph.node_count(), 5U);
    EXPECT_EQ(graph.edge_count(), 2U); // (10, 30) w=3.0 and (10, 20) w=0.3
    EXPECT_NEAR(graph.total_weight, 3.3, 1e-12);

    // Node 40 (index 3) and Node 50 (index 4) are isolated
    EXPECT_EQ(graph.row_ptr[3], graph.row_ptr[4]);
    EXPECT_EQ(graph.row_ptr[4], graph.row_ptr[5]);
}

TEST(GraphAnalyticsTest, BuildCsr_ValidatesInputsAndCapsHugeInstitutions) {
    EXPECT_THROW((void)build_csr_graph(std::vector<WeightedEdge>{{.u = 1, .v = 2, .weight = 0.0}}),
                 std::invalid_argument);
    EXPECT_THROW((void)build_csr_graph(std::vector<WeightedEdge>{
                     {.u = 1, .v = 2, .weight = std::numeric_limits<double>::quiet_NaN()}}),
                 std::invalid_argument);

    GraphBuildConfig bad_cfg;
    bad_cfg.projection_weight = -1.0;
    EXPECT_THROW((void)build_csr_graph({}, {}, bad_cfg), std::invalid_argument);

    // Institution exceeding max_institution_members is skipped rather than blowing up O(k^2)
    const std::vector<AffiliationRecord> big_group = {
        AffiliationRecord{.person_id = 1, .institution_id = 7},
        AffiliationRecord{.person_id = 2, .institution_id = 7},
        AffiliationRecord{.person_id = 3, .institution_id = 7},
    };
    GraphBuildConfig capped_cfg;
    capped_cfg.max_institution_members = 2;
    const CSRGraph capped = build_csr_graph({}, big_group, capped_cfg);
    EXPECT_EQ(capped.node_count(), 3U);
    EXPECT_EQ(capped.edge_count(), 0U);
}

TEST(GraphAnalyticsTest, PageRank_StarGraphAndDanglingNodeConservation) {
    // Star graph: center 1 connected to leaves 2, 3, 4, 5 + dangling node 6
    const std::vector<WeightedEdge> edges = {
        {.u = 1, .v = 2, .weight = 1.0},
        {.u = 1, .v = 3, .weight = 1.0},
        {.u = 1, .v = 4, .weight = 1.0},
        {.u = 1, .v = 5, .weight = 1.0},
    };
    const CSRGraph graph = build_csr_graph(edges, {}, {}, std::vector<uint64_t>{6});

    const std::vector<double> pr = compute_pagerank(graph);
    ASSERT_EQ(pr.size(), 6U);

    // Probability mass must be strictly conserved (= 1.0) even with dangling node 6
    const double sum = std::accumulate(pr.begin(), pr.end(), 0.0);
    EXPECT_NEAR(sum, 1.0, 1e-6);

    // Hub (index 0) ranks highest, symmetric leaves equal each other, dangling lowest
    EXPECT_GT(pr[0], pr[1]);
    EXPECT_NEAR(pr[1], pr[2], 1e-6);
    EXPECT_NEAR(pr[2], pr[3], 1e-6);
    EXPECT_NEAR(pr[3], pr[4], 1e-6);
    EXPECT_GT(pr[1], pr[5]);

    PageRankConfig bad_damping;
    bad_damping.damping = 1.0;
    EXPECT_THROW((void)compute_pagerank(graph, bad_damping), std::invalid_argument);
}

TEST(GraphAnalyticsTest, Betweenness_ExactValuesOnPathAndStarAndThreadDeterminism) {
    // 5-node star (center 1, leaves 2..5): unnormalized center = 6.0, normalized = 1.0
    const std::vector<WeightedEdge> star_edges = {
        {.u = 1, .v = 2, .weight = 1.0},
        {.u = 1, .v = 3, .weight = 1.0},
        {.u = 1, .v = 4, .weight = 1.0},
        {.u = 1, .v = 5, .weight = 1.0},
    };
    const CSRGraph star = build_csr_graph(star_edges);

    const auto bc_unnorm = compute_betweenness_centrality(star, {.normalized = false});
    ASSERT_EQ(bc_unnorm.size(), 5U);
    EXPECT_DOUBLE_EQ(bc_unnorm[0], 6.0);
    for (std::size_t i = 1; i < 5U; ++i) {
        EXPECT_DOUBLE_EQ(bc_unnorm[i], 0.0);
    }

    const auto bc_norm = compute_betweenness_centrality(star, {.normalized = true});
    EXPECT_DOUBLE_EQ(bc_norm[0], 1.0);

    // 10-node path graph (1 - 2 - ... - 10) exercises parallel Brandes path (>= 8 nodes)
    std::vector<WeightedEdge> path_edges;
    for (uint64_t u = 1; u < 10; ++u) {
        path_edges.push_back({.u = u, .v = u + 1U, .weight = 1.0});
    }
    const CSRGraph path = build_csr_graph(path_edges);

    const auto single =
        compute_betweenness_centrality(path, {.normalized = false, .num_threads = 1});
    const auto multi =
        compute_betweenness_centrality(path, {.normalized = false, .num_threads = 4});
    ASSERT_EQ(single.size(), 10U);
    ASSERT_EQ(multi.size(), 10U);

    // Exact unnormalized betweenness for interior node i (0-based) on N-node path is i * (N - 1 -
    // i)
    for (std::size_t i = 0; i < 10U; ++i) {
        const auto expected = static_cast<double>(i * (9U - i));
        EXPECT_NEAR(single[i], expected, 1e-9);
        EXPECT_NEAR(multi[i], expected, 1e-9);
    }
}

TEST(GraphAnalyticsTest, Louvain_SeparatesTwoCliquesConnectedByWeakBridge) {
    // Two 4-cliques {1,2,3,4} and {5,6,7,8} with weight 2.0, linked by one bridge (4,5) weight 0.5
    std::vector<WeightedEdge> edges;
    for (uint64_t a = 1; a <= 4; ++a) {
        for (uint64_t b = a + 1; b <= 4; ++b) {
            edges.push_back({.u = a, .v = b, .weight = 2.0});
        }
    }
    for (uint64_t a = 5; a <= 8; ++a) {
        for (uint64_t b = a + 1; b <= 8; ++b) {
            edges.push_back({.u = a, .v = b, .weight = 2.0});
        }
    }
    edges.push_back({.u = 4, .v = 5, .weight = 0.5});

    const CSRGraph graph = build_csr_graph(edges);
    const LouvainResult res = detect_communities_louvain(graph);

    ASSERT_EQ(res.community_ids.size(), 8U);
    EXPECT_EQ(res.num_communities, 2U);
    EXPECT_GT(res.modularity, 0.45);

    for (std::size_t i = 1; i < 4U; ++i) {
        EXPECT_EQ(res.community_ids[i], res.community_ids[0]);
    }
    for (std::size_t i = 5; i < 8U; ++i) {
        EXPECT_EQ(res.community_ids[i], res.community_ids[4]);
    }
    EXPECT_NE(res.community_ids[0], res.community_ids[4]);
}

TEST(GraphAnalyticsTest, EmptyGraphAndCombinedAnalyticsEntryPoint) {
    const CSRGraph empty = build_csr_graph({});
    const GraphAnalyticsResult empty_res = compute_graph_analytics(empty);
    EXPECT_TRUE(empty_res.node_ids.empty());
    EXPECT_TRUE(empty_res.pagerank.empty());
    EXPECT_TRUE(empty_res.betweenness.empty());
    EXPECT_TRUE(empty_res.community_ids.empty());
    EXPECT_EQ(empty_res.num_communities, 0U);
    EXPECT_DOUBLE_EQ(empty_res.modularity, 0.0);

    // Combined entry point on a small 3-node path
    const CSRGraph tri_path = build_csr_graph(std::vector<WeightedEdge>{
        {.u = 10, .v = 20, .weight = 1.0},
        {.u = 20, .v = 30, .weight = 1.0},
    });
    const GraphAnalyticsResult full = compute_graph_analytics(tri_path);
    ASSERT_EQ(full.node_ids.size(), 3U);
    EXPECT_GT(full.pagerank[1], full.pagerank[0]);
    EXPECT_DOUBLE_EQ(full.betweenness[1], 1.0);
    EXPECT_EQ(full.community_ids.size(), 3U);
}

TEST(GraphAnalyticsTest, RejectsMalformedManualCsrGraphs) {
    // Out-of-bounds col_idx
    const CSRGraph oob_col{
        .index_to_id = {1, 2, 3},
        .row_ptr = {0, 1, 2, 2},
        .col_idx = {3, 0},
        .weights = {1.0, 1.0},
        .total_weight = 1.0,
    };
    EXPECT_THROW((void)compute_pagerank(oob_col), std::invalid_argument);
    EXPECT_THROW((void)compute_betweenness_centrality(oob_col), std::invalid_argument);
    EXPECT_THROW((void)detect_communities_louvain(oob_col), std::invalid_argument);

    // Non-monotonic row_ptr
    const CSRGraph bad_row_ptr{
        .index_to_id = {1, 2, 3},
        .row_ptr = {0, 5, 2, 2},
        .col_idx = {1, 0},
        .weights = {1.0, 1.0},
        .total_weight = 1.0,
    };
    EXPECT_THROW((void)compute_pagerank(bad_row_ptr), std::invalid_argument);

    // Non-zero row_ptr.front()
    const CSRGraph bad_front{
        .index_to_id = {1, 2},
        .row_ptr = {1, 1, 2},
        .col_idx = {1, 0},
        .weights = {1.0, 1.0},
        .total_weight = 1.0,
    };
    EXPECT_THROW((void)compute_betweenness_centrality(bad_front), std::invalid_argument);
}

TEST(GraphAnalyticsTest, OrderIndependentDuplicateSumsAndExtremeWeights) {
    // Duplicate weights summed in canonical order regardless of input order
    const CSRGraph order_a = build_csr_graph(std::vector<WeightedEdge>{
        {.u = 1, .v = 2, .weight = 1e16},
        {.u = 1, .v = 2, .weight = 1.0},
        {.u = 1, .v = 2, .weight = 1.0},
    });
    const CSRGraph order_b = build_csr_graph(std::vector<WeightedEdge>{
        {.u = 1, .v = 2, .weight = 1.0},
        {.u = 1, .v = 2, .weight = 1.0},
        {.u = 1, .v = 2, .weight = 1e16},
    });
    EXPECT_EQ(order_a.total_weight, order_b.total_weight);
    EXPECT_DOUBLE_EQ(order_a.total_weight, 1e16 + 2.0);

    // Extreme tiny weight (1e-310): PageRank stays finite and conserves mass
    const CSRGraph tiny = build_csr_graph(std::vector<WeightedEdge>{
        {.u = 1, .v = 2, .weight = 1e-310},
    });
    const auto tiny_pr = compute_pagerank(tiny);
    ASSERT_EQ(tiny_pr.size(), 2U);
    EXPECT_NEAR(tiny_pr[0], 0.5, 1e-6);
    EXPECT_NEAR(tiny_pr[1], 0.5, 1e-6);

    // Extreme huge weights (1e200 and 1e308): Louvain scales without overflow and merges the pair
    for (const double huge_w : {1e200, 1e308}) {
        const CSRGraph huge = build_csr_graph(std::vector<WeightedEdge>{
            {.u = 1, .v = 2, .weight = huge_w},
        });
        const LouvainResult res = detect_communities_louvain(huge);
        EXPECT_EQ(res.num_communities, 1U);
        EXPECT_EQ(res.community_ids[0], res.community_ids[1]);
        EXPECT_NEAR(res.modularity, 0.0, 1e-12);
    }
}

TEST(GraphAnalyticsTest, ProjectionOrderingWithUnknownZeroSpansAndSafeNormalizationScaling) {
    // Unknown span vs known [0, 0] span must sort deterministically regardless of input order
    const std::vector<AffiliationRecord> aff_a = {
        {.person_id = 1, .institution_id = 10, .weight = 1e16},
        {.person_id = 1, .institution_id = 10, .start_year = 0, .end_year = 0, .weight = 1e16},
        {.person_id = 2, .institution_id = 10, .start_year = 0, .end_year = 0, .weight = 1.0},
        {.person_id = 2, .institution_id = 10, .start_year = 1, .end_year = 1, .weight = 1e16},
    };
    const std::vector<AffiliationRecord> aff_b = {
        {.person_id = 1, .institution_id = 10, .start_year = 0, .end_year = 0, .weight = 1e16},
        {.person_id = 1, .institution_id = 10, .weight = 1e16},
        {.person_id = 2, .institution_id = 10, .start_year = 0, .end_year = 0, .weight = 1.0},
        {.person_id = 2, .institution_id = 10, .start_year = 1, .end_year = 1, .weight = 1e16},
    };
    GraphBuildConfig det_cfg;
    det_cfg.projection_weight = 1.0;
    const CSRGraph g_a = build_csr_graph({}, aff_a, det_cfg);
    const CSRGraph g_b = build_csr_graph({}, aff_b, det_cfg);
    EXPECT_EQ(g_a.total_weight, g_b.total_weight);

    // projection_weight = 2.0, member weights = 1e308, 3 unique members (denom = 2.0) -> 1e308
    const std::vector<AffiliationRecord> scale_aff = {
        {.person_id = 1,
         .institution_id = 20,
         .start_year = 1800,
         .end_year = 1810,
         .weight = 1e308},
        {.person_id = 2,
         .institution_id = 20,
         .start_year = 1805,
         .end_year = 1815,
         .weight = 1e308},
        {.person_id = 3, .institution_id = 20, .start_year = 1850, .end_year = 1860, .weight = 1.0},
    };
    GraphBuildConfig scale_cfg;
    scale_cfg.projection_weight = 2.0;
    scale_cfg.normalize_projection_by_size = true;
    const CSRGraph g_scaled = build_csr_graph({}, scale_aff, scale_cfg);
    EXPECT_EQ(g_scaled.edge_count(), 1U);
    EXPECT_DOUBLE_EQ(g_scaled.total_weight, 1e308);

    // Subnormal boundary: exact result > 0.5 * denorm_min() must round to denorm_min(), not 0
    const std::vector<AffiliationRecord> subnormal_aff = {
        {.person_id = 1,
         .institution_id = 30,
         .start_year = 1800,
         .end_year = 1810,
         .weight = 0x1.7ffffffffffffp-537},
        {.person_id = 2,
         .institution_id = 30,
         .start_year = 1805,
         .end_year = 1815,
         .weight = 0x1.7ffffffffffffp-537},
        {.person_id = 3, .institution_id = 30, .start_year = 1850, .end_year = 1860, .weight = 1.0},
        {.person_id = 4, .institution_id = 30, .start_year = 1870, .end_year = 1880, .weight = 1.0},
    };
    GraphBuildConfig subnormal_cfg;
    subnormal_cfg.projection_weight = 0x1.0000000000001p-537;
    subnormal_cfg.normalize_projection_by_size = true;
    const CSRGraph g_sub = build_csr_graph({}, subnormal_aff, subnormal_cfg);
    EXPECT_EQ(g_sub.edge_count(), 1U);
    EXPECT_EQ(g_sub.total_weight, std::numeric_limits<double>::denorm_min());
}

} // namespace
} // namespace prosopo
