#include "prosopography/graph_analytics.h"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstddef>
#include <exception>
#include <limits>
#include <mutex>
#include <ranges>
#include <stdexcept>
#include <stop_token>
#include <thread>
#include <unordered_map>

namespace prosopo {
namespace {

constexpr uint32_t kMinParallelBrandesNodes = 8;
constexpr double kLocalMoveEpsFactor = 1e-12;

struct RawArc {
    uint32_t u = 0;
    uint32_t v = 0;
    double weight = 0.0;
};

struct YearSpan {
    int32_t start = 0;
    int32_t end = 0;
    bool known = false;
};

struct MemberEntry {
    uint32_t node_idx = 0;
    YearSpan span;
    double weight = 0.0;
};

struct LouvainLevel {
    uint32_t n = 0;
    std::vector<uint32_t> row_ptr;
    std::vector<uint32_t> col_idx;
    std::vector<double> weights;
    std::vector<double> self_loops;
    std::vector<double> degree;
    double two_m = 0.0;
};

void validate_positive_finite(const double value, const char* message) {
    if (!std::isfinite(value) || value <= 0.0) {
        throw std::invalid_argument(message);
    }
}

void validate_build_config(const GraphBuildConfig& config) {
    if (!std::isfinite(config.projection_weight) || config.projection_weight < 0.0) {
        throw std::invalid_argument("projection_weight must be finite and non-negative");
    }
    if (config.overlap_tolerance_years < 0) {
        throw std::invalid_argument("overlap_tolerance_years must be non-negative");
    }
}

void validate_csr_structure(const CSRGraph& graph) {
    const std::size_t n = graph.index_to_id.size();
    if (graph.row_ptr.size() != n + 1U) {
        throw std::invalid_argument("CSRGraph row_ptr size must equal node_count + 1");
    }
    if (graph.col_idx.size() != graph.weights.size()) {
        throw std::invalid_argument("CSRGraph col_idx and weights sizes must match");
    }
    if (graph.row_ptr.front() != 0U) {
        throw std::invalid_argument("CSRGraph row_ptr.front() must be zero");
    }
    if (graph.row_ptr.back() != graph.col_idx.size()) {
        throw std::invalid_argument("CSRGraph row_ptr.back() must equal col_idx.size()");
    }
    for (std::size_t u = 0; u < n; ++u) {
        if (graph.row_ptr[u] > graph.row_ptr[u + 1U]) {
            throw std::invalid_argument("CSRGraph row_ptr must be non-decreasing");
        }
    }
    for (const uint32_t v : graph.col_idx) {
        if (v >= n) {
            throw std::invalid_argument("CSRGraph col_idx must be below node_count");
        }
    }
    for (const double w : graph.weights) {
        validate_positive_finite(w, "CSRGraph weights must be finite and positive");
    }
}

[[nodiscard]] YearSpan make_year_span(const int16_t raw_start, const int16_t raw_end) noexcept {
    const bool has_start = raw_start != kGraphYearUnknown;
    const bool has_end = raw_end != kGraphYearUnknown;
    if (!has_start && !has_end) {
        return {};
    }
    const int32_t lo = has_start ? static_cast<int32_t>(raw_start) : static_cast<int32_t>(raw_end);
    const int32_t hi = has_end ? static_cast<int32_t>(raw_end) : static_cast<int32_t>(raw_start);
    return YearSpan{.start = std::min(lo, hi), .end = std::max(lo, hi), .known = true};
}

[[nodiscard]] constexpr bool spans_overlap(const YearSpan& a, const YearSpan& b,
                                           const int32_t tolerance) noexcept {
    if (!a.known || !b.known) {
        return true;
    }
    return (a.start - tolerance) <= b.end && (b.start - tolerance) <= a.end;
}

[[nodiscard]] std::vector<uint64_t>
collect_sorted_node_ids(const std::span<const WeightedEdge> direct_edges,
                        const std::span<const AffiliationRecord> affiliations,
                        const std::span<const uint64_t> extra_node_ids) {
    std::vector<uint64_t> ids;
    ids.reserve((direct_edges.size() * 2U) + affiliations.size() + extra_node_ids.size());

    for (const uint64_t id : extra_node_ids) {
        ids.push_back(id);
    }
    for (const auto& edge : direct_edges) {
        validate_positive_finite(edge.weight, "Edge weight must be finite and positive");
        ids.push_back(edge.u);
        ids.push_back(edge.v);
    }
    for (const auto& aff : affiliations) {
        validate_positive_finite(aff.weight, "Affiliation weight must be finite and positive");
        ids.push_back(aff.person_id);
    }

    std::ranges::sort(ids);
    const auto [first, last] = std::ranges::unique(ids);
    ids.erase(first, last);

    if (ids.size() > static_cast<std::size_t>(std::numeric_limits<uint32_t>::max())) {
        throw std::length_error("Graph node count exceeds uint32_t capacity");
    }
    return ids;
}

[[nodiscard]] std::size_t count_unique_sorted_members(const std::span<const MemberEntry> members) {
    if (members.empty()) {
        return 0U;
    }
    std::size_t count = 1U;
    for (std::size_t i = 1; i < members.size(); ++i) {
        if (members[i].node_idx != members[i - 1U].node_idx) {
            ++count;
        }
    }
    return count;
}

// Computes (a * b) / denom without intermediate overflow or premature subnormal underflow.
[[nodiscard]] double scaled_product(const double a, const double b, const double denom) noexcept {
    if (a == 0.0 || b == 0.0) {
        return 0.0;
    }
    if (denom == 1.0) {
        return a * b;
    }
    if constexpr (std::numeric_limits<long double>::digits > std::numeric_limits<double>::digits &&
                  std::numeric_limits<long double>::max_exponent >=
                      (2 * std::numeric_limits<double>::max_exponent)) {
        const long double exact = (static_cast<long double>(a) * static_cast<long double>(b)) /
                                  static_cast<long double>(denom);
        return static_cast<double>(exact);
    } else {
        int exp_a = 0;
        int exp_b = 0;
        int exp_d = 0;
        const double mant_a = std::frexp(a, &exp_a);
        const double mant_b = std::frexp(b, &exp_b);
        const double mant_d = std::frexp(denom, &exp_d);
        return std::ldexp((mant_a * mant_b) / mant_d, (exp_a + exp_b) - exp_d);
    }
}

void project_single_institution(std::vector<MemberEntry>& members, const GraphBuildConfig& config,
                                std::vector<RawArc>& arcs) {
    std::ranges::sort(members, [](const MemberEntry& a, const MemberEntry& b) {
        if (a.node_idx != b.node_idx) {
            return a.node_idx < b.node_idx;
        }
        if (a.span.known != b.span.known) {
            return a.span.known < b.span.known;
        }
        if (a.span.start != b.span.start) {
            return a.span.start < b.span.start;
        }
        if (a.span.end != b.span.end) {
            return a.span.end < b.span.end;
        }
        return a.weight < b.weight;
    });

    const std::size_t unique_count = count_unique_sorted_members(members);
    if (unique_count < 2U ||
        (config.max_institution_members > 0U && unique_count > config.max_institution_members)) {
        return;
    }

    const auto tol = static_cast<int32_t>(config.overlap_tolerance_years);
    const double denom =
        config.normalize_projection_by_size ? static_cast<double>(unique_count - 1U) : 1.0;

    std::unordered_map<uint64_t, double> pair_weights;
    for (std::size_t i = 0; i < members.size(); ++i) {
        for (std::size_t j = i + 1U; j < members.size(); ++j) {
            if (members[i].node_idx == members[j].node_idx ||
                !spans_overlap(members[i].span, members[j].span, tol)) {
                continue;
            }
            const double w = scaled_product(config.projection_weight,
                                            std::min(members[i].weight, members[j].weight), denom);
            if (!std::isfinite(w)) {
                throw std::overflow_error("Projection edge weight overflowed double");
            }
            if (w <= 0.0) {
                continue;
            }
            // members is sorted by node_idx, so members[i].node_idx < members[j].node_idx
            const uint64_t key = (static_cast<uint64_t>(members[i].node_idx) << 32U) |
                                 static_cast<uint64_t>(members[j].node_idx);
            double& acc = pair_weights[key];
            acc += w;
            if (!std::isfinite(acc)) {
                throw std::overflow_error("Aggregated projection weight overflowed double");
            }
        }
    }

    for (const auto& [key, weight] : pair_weights) {
        arcs.push_back(RawArc{
            .u = static_cast<uint32_t>(key >> 32U),
            .v = static_cast<uint32_t>(key & 0xFFFFFFFFULL),
            .weight = weight,
        });
    }
}

void append_institution_projections(const std::span<const AffiliationRecord> affiliations,
                                    const std::unordered_map<uint64_t, uint32_t>& id_to_idx,
                                    const GraphBuildConfig& config, std::vector<RawArc>& arcs) {
    if (affiliations.empty() || config.projection_weight == 0.0) {
        return;
    }

    std::unordered_map<uint64_t, std::vector<MemberEntry>> by_institution;
    by_institution.reserve(affiliations.size());
    for (const auto& aff : affiliations) {
        by_institution[aff.institution_id].push_back(MemberEntry{
            .node_idx = id_to_idx.at(aff.person_id),
            .span = make_year_span(aff.start_year, aff.end_year),
            .weight = aff.weight,
        });
    }

    for (auto& members : std::views::values(by_institution)) {
        project_single_institution(members, config, arcs);
    }
}

[[nodiscard]] std::vector<RawArc> merge_undirected_arcs(std::vector<RawArc> arcs) {
    if (arcs.empty()) {
        return arcs;
    }

    std::ranges::sort(arcs, [](const RawArc& a, const RawArc& b) {
        if (a.u != b.u) {
            return a.u < b.u;
        }
        if (a.v != b.v) {
            return a.v < b.v;
        }
        return a.weight < b.weight;
    });

    std::vector<RawArc> merged;
    merged.reserve(arcs.size());
    for (const auto& arc : arcs) {
        if (!merged.empty() && merged.back().u == arc.u && merged.back().v == arc.v) {
            merged.back().weight += arc.weight;
            if (!std::isfinite(merged.back().weight)) {
                throw std::overflow_error("Merged edge weight overflowed double");
            }
        } else {
            merged.push_back(arc);
        }
    }
    return merged;
}

void populate_symmetric_csr(const uint32_t n, const std::span<const RawArc> merged_arcs,
                            std::vector<uint32_t>& row_ptr, std::vector<uint32_t>& col_idx,
                            std::vector<double>& weights, double& total_weight) {
    if (merged_arcs.size() >
        (static_cast<std::size_t>(std::numeric_limits<uint32_t>::max()) / 2U)) {
        throw std::length_error("CSR edge count exceeds uint32_t capacity");
    }

    row_ptr.assign(static_cast<std::size_t>(n) + 1U, 0U);
    total_weight = 0.0;
    for (const auto& arc : merged_arcs) {
        ++row_ptr[static_cast<std::size_t>(arc.u) + 1U];
        ++row_ptr[static_cast<std::size_t>(arc.v) + 1U];
        total_weight += arc.weight;
    }
    if (!std::isfinite(total_weight)) {
        throw std::overflow_error("Total graph weight overflowed double");
    }

    for (std::size_t i = 0; i < n; ++i) {
        row_ptr[i + 1U] += row_ptr[i];
    }

    const std::size_t nnz = row_ptr.back();
    col_idx.resize(nnz);
    weights.resize(nnz);
    std::vector<uint32_t> cursor = row_ptr;

    for (const auto& arc : merged_arcs) {
        const uint32_t pos_u = cursor[arc.u]++;
        col_idx[pos_u] = arc.v;
        weights[pos_u] = arc.weight;

        const uint32_t pos_v = cursor[arc.v]++;
        col_idx[pos_v] = arc.u;
        weights[pos_v] = arc.weight;
    }
}

struct BrandesScratch {
    std::vector<int32_t> dist;
    std::vector<double> sigma;
    std::vector<double> delta;
    std::vector<std::vector<uint32_t>> pred;
    std::vector<uint32_t> stack;
    std::vector<uint32_t> queue;

    explicit BrandesScratch(const uint32_t n) : dist(n, -1), sigma(n, 0.0), delta(n, 0.0), pred(n) {
        stack.reserve(n);
        queue.reserve(n);
    }
};

void brandes_accumulate_source(const CSRGraph& graph, const uint32_t source,
                               BrandesScratch& scratch, std::vector<double>& local_cb) {
    scratch.stack.clear();
    scratch.queue.clear();

    scratch.dist[source] = 0;
    scratch.sigma[source] = 1.0;
    scratch.queue.push_back(source);

    std::size_t head = 0;
    while (head < scratch.queue.size()) {
        const uint32_t v = scratch.queue[head++];
        scratch.stack.push_back(v);
        const int32_t next_dist = scratch.dist[v] + 1;

        for (uint32_t e = graph.row_ptr[v]; e < graph.row_ptr[v + 1U]; ++e) {
            const uint32_t w = graph.col_idx[e];
            if (scratch.dist[w] < 0) {
                scratch.dist[w] = next_dist;
                scratch.queue.push_back(w);
            }
            if (scratch.dist[w] == next_dist) {
                scratch.sigma[w] += scratch.sigma[v];
                if (!std::isfinite(scratch.sigma[w])) {
                    throw std::overflow_error("Brandes shortest-path count overflowed double");
                }
                scratch.pred[w].push_back(v);
            }
        }
    }

    for (auto it = scratch.stack.rbegin(); it != scratch.stack.rend(); ++it) {
        const uint32_t w = *it;
        const double coeff = (1.0 + scratch.delta[w]) / scratch.sigma[w];
        for (const uint32_t v : scratch.pred[w]) {
            scratch.delta[v] += scratch.sigma[v] * coeff;
        }
        if (w != source) {
            local_cb[w] += scratch.delta[w];
        }
    }

    // Reset only visited vertices to keep sparse/disconnected BFS work
    for (const uint32_t v : scratch.stack) {
        scratch.dist[v] = -1;
        scratch.sigma[v] = 0.0;
        scratch.delta[v] = 0.0;
        scratch.pred[v].clear();
    }
}

struct BrandesWorkerContext {
    const CSRGraph& graph;
    std::vector<std::vector<double>>& thread_cb;
    std::atomic<std::size_t> next_source{0};
    std::atomic<bool> failed{false};
    std::mutex exc_mutex;
    std::exception_ptr first_exception;

    BrandesWorkerContext(const CSRGraph& graph_ref,
                         std::vector<std::vector<double>>& thread_cb_ref) noexcept
        : graph(graph_ref), thread_cb(thread_cb_ref) {}
};

void run_brandes_worker(BrandesWorkerContext& ctx, const std::size_t worker_id,
                        const std::stop_token& stop_token) noexcept {
    const uint32_t n = ctx.graph.node_count();
    try {
        BrandesScratch scratch(n);
        std::vector<double>& local_cb = ctx.thread_cb[worker_id];
        while (!stop_token.stop_requested() && !ctx.failed.load()) {
            const std::size_t source = ctx.next_source.fetch_add(1U);
            if (source >= n) {
                break;
            }
            brandes_accumulate_source(ctx.graph, static_cast<uint32_t>(source), scratch, local_cb);
        }
    } catch (...) {
        const std::scoped_lock lock(ctx.exc_mutex);
        if (!ctx.first_exception) {
            ctx.first_exception = std::current_exception();
        }
        ctx.failed.store(true);
    }
}

[[nodiscard]] LouvainLevel make_initial_louvain_level(const CSRGraph& graph) {
    LouvainLevel level;
    level.n = graph.node_count();
    level.row_ptr = graph.row_ptr;
    level.col_idx = graph.col_idx;
    level.weights.resize(graph.weights.size());
    level.self_loops.assign(level.n, 0.0);
    level.degree.assign(level.n, 0.0);

    // Uniformly scale weights by 1/max_w to keep degrees and two_m well-conditioned
    // across extreme finite weights (e.g., 1e-310 or 1e308). Modularity is invariant.
    const double max_w = graph.weights.empty() ? 1.0 : *std::ranges::max_element(graph.weights);
    for (std::size_t e = 0; e < graph.weights.size(); ++e) {
        level.weights[e] = graph.weights[e] / max_w;
    }

    for (uint32_t u = 0; u < level.n; ++u) {
        double deg = 0.0;
        for (uint32_t e = level.row_ptr[u]; e < level.row_ptr[u + 1U]; ++e) {
            deg += level.weights[e];
        }
        level.degree[u] = deg;
        level.two_m += deg;
    }
    return level;
}

[[nodiscard]] double compute_level_modularity(const LouvainLevel& level,
                                              const std::span<const uint32_t> comm) {
    if (level.two_m <= 0.0) {
        return 0.0;
    }

    std::vector<double> sigma_in(level.n, 0.0);
    std::vector<double> sigma_tot(level.n, 0.0);

    for (uint32_t u = 0; u < level.n; ++u) {
        const uint32_t cu = comm[u];
        sigma_tot[cu] += level.degree[u];
        sigma_in[cu] += level.self_loops[u];
        for (uint32_t e = level.row_ptr[u]; e < level.row_ptr[u + 1U]; ++e) {
            if (comm[level.col_idx[e]] == cu) {
                sigma_in[cu] += level.weights[e];
            }
        }
    }

    double q = 0.0;
    for (uint32_t c = 0; c < level.n; ++c) {
        if (sigma_tot[c] > 0.0) {
            const double ratio = sigma_tot[c] / level.two_m;
            q += (sigma_in[c] / level.two_m) - (ratio * ratio);
        }
    }
    return q;
}

[[nodiscard]] bool louvain_local_move_pass(const LouvainLevel& level, std::vector<uint32_t>& comm,
                                           std::vector<double>& sigma_tot,
                                           std::vector<double>& comm_weights,
                                           std::vector<uint32_t>& touched_comms) {
    bool moved = false;
    const double eps = kLocalMoveEpsFactor * level.two_m;

    for (uint32_t u = 0; u < level.n; ++u) {
        const double k_u = level.degree[u];
        if (k_u <= 0.0) {
            continue;
        }

        const uint32_t old_c = comm[u];
        for (uint32_t e = level.row_ptr[u]; e < level.row_ptr[u + 1U]; ++e) {
            const uint32_t nbr_c = comm[level.col_idx[e]];
            if (comm_weights[nbr_c] == 0.0) {
                touched_comms.push_back(nbr_c);
            }
            comm_weights[nbr_c] += level.weights[e];
        }

        sigma_tot[old_c] -= k_u;
        const double old_gain = comm_weights[old_c] - ((k_u * sigma_tot[old_c]) / level.two_m);
        uint32_t best_c = old_c;
        double best_gain = old_gain;

        for (const uint32_t cand_c : touched_comms) {
            const double gain = comm_weights[cand_c] - ((k_u * sigma_tot[cand_c]) / level.two_m);
            const bool strictly_better = gain > (best_gain + eps);
            const bool tied_smaller_id =
                (std::abs(gain - best_gain) <= eps) && (cand_c < best_c) && (best_c != old_c);
            if (strictly_better || tied_smaller_id) {
                best_gain = gain;
                best_c = cand_c;
            }
        }

        if (best_c != old_c && (best_gain - old_gain) > eps) {
            comm[u] = best_c;
            sigma_tot[best_c] += k_u;
            moved = true;
        } else {
            sigma_tot[old_c] += k_u;
        }

        for (const uint32_t c : touched_comms) {
            comm_weights[c] = 0.0;
        }
        touched_comms.clear();
    }

    return moved;
}

[[nodiscard]] bool run_louvain_phase1(const LouvainLevel& level, const uint32_t max_local_passes,
                                      std::vector<uint32_t>& comm) {
    comm.resize(level.n);
    std::vector<double> sigma_tot(level.degree);
    for (uint32_t u = 0; u < level.n; ++u) {
        comm[u] = u;
    }

    std::vector<double> comm_weights(level.n, 0.0);
    std::vector<uint32_t> touched_comms;
    touched_comms.reserve(level.n);

    bool any_moved = false;
    for (uint32_t pass = 0; pass < max_local_passes; ++pass) {
        if (!louvain_local_move_pass(level, comm, sigma_tot, comm_weights, touched_comms)) {
            break;
        }
        any_moved = true;
    }
    return any_moved;
}

[[nodiscard]] uint32_t renumber_communities_densely(std::vector<uint32_t>& comm) {
    constexpr uint32_t kUnassigned = std::numeric_limits<uint32_t>::max();
    std::vector<uint32_t> remap(comm.size(), kUnassigned);
    uint32_t next_id = 0;

    for (uint32_t& c : comm) {
        if (remap[c] == kUnassigned) {
            remap[c] = next_id++;
        }
        c = remap[c];
    }
    return next_id;
}

[[nodiscard]] LouvainLevel coarsen_louvain_level(const LouvainLevel& prev,
                                                 const std::span<const uint32_t> dense_comm,
                                                 const uint32_t num_comms) {
    LouvainLevel next;
    next.n = num_comms;
    next.self_loops.assign(num_comms, 0.0);
    next.degree.assign(num_comms, 0.0);
    next.two_m = prev.two_m;

    std::vector<RawArc> super_arcs;
    super_arcs.reserve(prev.col_idx.size() / 2U);

    for (uint32_t u = 0; u < prev.n; ++u) {
        const uint32_t cu = dense_comm[u];
        next.self_loops[cu] += prev.self_loops[u];
        next.degree[cu] += prev.degree[u];

        for (uint32_t e = prev.row_ptr[u]; e < prev.row_ptr[u + 1U]; ++e) {
            const uint32_t v = prev.col_idx[e];
            const uint32_t cv = dense_comm[v];
            if (cu == cv) {
                // Both (u, v) and (v, u) are visited, preserving 2 * w_internal in self_loops
                next.self_loops[cu] += prev.weights[e];
            } else if (cu < cv) {
                super_arcs.push_back(RawArc{.u = cu, .v = cv, .weight = prev.weights[e]});
            }
        }
    }

    const std::vector<RawArc> merged = merge_undirected_arcs(std::move(super_arcs));
    double off_diag_total = 0.0;
    populate_symmetric_csr(num_comms, merged, next.row_ptr, next.col_idx, next.weights,
                           off_diag_total);
    return next;
}

} // namespace

CSRGraph build_csr_graph(const std::span<const WeightedEdge> direct_edges,
                         const std::span<const AffiliationRecord> affiliations,
                         const GraphBuildConfig& config,
                         const std::span<const uint64_t> extra_node_ids) {
    validate_build_config(config);

    CSRGraph graph;
    graph.index_to_id = collect_sorted_node_ids(direct_edges, affiliations, extra_node_ids);
    const uint32_t n = graph.node_count();
    if (n == 0U) {
        graph.row_ptr.assign(1U, 0U);
        return graph;
    }

    std::unordered_map<uint64_t, uint32_t> id_to_idx;
    id_to_idx.reserve(n);
    for (uint32_t i = 0; i < n; ++i) {
        id_to_idx.emplace(graph.index_to_id[i], i);
    }

    std::vector<RawArc> raw_arcs;
    raw_arcs.reserve(direct_edges.size());
    for (const auto& edge : direct_edges) {
        if (edge.u == edge.v) {
            continue;
        }
        const uint32_t idx_u = id_to_idx.at(edge.u);
        const uint32_t idx_v = id_to_idx.at(edge.v);
        raw_arcs.push_back(RawArc{
            .u = std::min(idx_u, idx_v),
            .v = std::max(idx_u, idx_v),
            .weight = edge.weight,
        });
    }

    append_institution_projections(affiliations, id_to_idx, config, raw_arcs);

    const std::vector<RawArc> merged = merge_undirected_arcs(std::move(raw_arcs));
    populate_symmetric_csr(n, merged, graph.row_ptr, graph.col_idx, graph.weights,
                           graph.total_weight);
    return graph;
}

std::vector<double> compute_pagerank(const CSRGraph& graph, const PageRankConfig& config) {
    validate_csr_structure(graph);
    if (!std::isfinite(config.damping) || config.damping <= 0.0 || config.damping >= 1.0) {
        throw std::invalid_argument("PageRank damping must be finite and in (0, 1)");
    }
    if (!std::isfinite(config.tolerance) || config.tolerance <= 0.0) {
        throw std::invalid_argument("PageRank tolerance must be finite and positive");
    }
    if (config.max_iterations == 0U) {
        throw std::invalid_argument("PageRank max_iterations must be positive");
    }

    const uint32_t n = graph.node_count();
    if (n == 0U) {
        return {};
    }

    // Precompute row-normalized transition probabilities using per-row max scaling
    // so both subnormal (1e-310) and near-DBL_MAX (1e308) weights stay finite and exact.
    std::vector<double> transition_probs(graph.weights.size(), 0.0);
    std::vector<uint8_t> is_dangling(n, 0U);
    for (uint32_t u = 0; u < n; ++u) {
        const uint32_t start = graph.row_ptr[u];
        const uint32_t end = graph.row_ptr[u + 1U];
        if (start == end) {
            is_dangling[u] = 1U;
            continue;
        }
        double row_max = 0.0;
        for (uint32_t e = start; e < end; ++e) {
            row_max = std::max(row_max, graph.weights[e]);
        }
        double scaled_sum = 0.0;
        for (uint32_t e = start; e < end; ++e) {
            transition_probs[e] = graph.weights[e] / row_max;
            scaled_sum += transition_probs[e];
        }
        for (uint32_t e = start; e < end; ++e) {
            transition_probs[e] /= scaled_sum;
        }
    }

    const auto n_double = static_cast<double>(n);
    std::vector<double> rank(n, 1.0 / n_double);
    std::vector<double> next_rank(n, 0.0);

    for (uint32_t iter = 0; iter < config.max_iterations; ++iter) {
        double dangling_sum = 0.0;
        for (uint32_t u = 0; u < n; ++u) {
            if (is_dangling[u] != 0U) {
                dangling_sum += rank[u];
            }
        }

        const double base = ((1.0 - config.damping) + (config.damping * dangling_sum)) / n_double;
        std::ranges::fill(next_rank, base);

        for (uint32_t u = 0; u < n; ++u) {
            if (is_dangling[u] != 0U) {
                continue;
            }
            const double scaled_rank = config.damping * rank[u];
            for (uint32_t e = graph.row_ptr[u]; e < graph.row_ptr[u + 1U]; ++e) {
                next_rank[graph.col_idx[e]] += scaled_rank * transition_probs[e];
            }
        }

        double l1_diff = 0.0;
        for (uint32_t u = 0; u < n; ++u) {
            l1_diff += std::abs(next_rank[u] - rank[u]);
        }

        rank.swap(next_rank);
        if (l1_diff < config.tolerance) {
            break;
        }
    }

    return rank;
}

std::vector<double> compute_betweenness_centrality(const CSRGraph& graph,
                                                   const BetweennessConfig& config) {
    validate_csr_structure(graph);

    const uint32_t n = graph.node_count();
    std::vector<double> cb(n, 0.0);
    if (n <= 2U || graph.col_idx.empty()) {
        return cb;
    }

    uint32_t worker_count = config.num_threads;
    if (worker_count == 0U) {
        worker_count = std::thread::hardware_concurrency();
        if (worker_count == 0U) {
            worker_count = 1U;
        }
    }
    worker_count = std::min(worker_count, n);

    if (n < kMinParallelBrandesNodes || worker_count <= 1U) {
        BrandesScratch scratch(n);
        for (uint32_t s = 0; s < n; ++s) {
            brandes_accumulate_source(graph, s, scratch, cb);
        }
    } else {
        std::vector<std::vector<double>> thread_cb(worker_count, std::vector<double>(n, 0.0));
        BrandesWorkerContext ctx(graph, thread_cb);
        {
            std::vector<std::jthread> workers;
            workers.reserve(worker_count);
            try {
                for (uint32_t t = 0; t < worker_count; ++t) {
                    workers.emplace_back([&ctx, t](const std::stop_token& stop_token) {
                        run_brandes_worker(ctx, t, stop_token);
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

        for (const auto& local : thread_cb) {
            for (uint32_t v = 0; v < n; ++v) {
                cb[v] += local[v];
            }
        }
    }

    // Undirected graph counts each (s, t) pair twice; optional normalization divides by
    // (n-1)(n-2)/2.
    double scale = 0.5;
    if (config.normalized) {
        const auto denom = static_cast<double>(n - 1U) * static_cast<double>(n - 2U);
        scale = 1.0 / denom;
    }
    for (double& val : cb) {
        val *= scale;
    }

    return cb;
}

LouvainResult detect_communities_louvain(const CSRGraph& graph, const LouvainConfig& config) {
    validate_csr_structure(graph);
    if (!std::isfinite(config.min_modularity_gain) || config.min_modularity_gain < 0.0) {
        throw std::invalid_argument("Louvain min_modularity_gain must be finite and non-negative");
    }
    if (config.max_levels == 0U || config.max_local_passes == 0U) {
        throw std::invalid_argument("Louvain max_levels and max_local_passes must be positive");
    }

    const uint32_t n = graph.node_count();
    LouvainResult result;
    result.community_ids.resize(n);
    for (uint32_t u = 0; u < n; ++u) {
        result.community_ids[u] = u;
    }
    result.num_communities = n;

    if (n == 0U || graph.col_idx.empty()) {
        return result;
    }

    const LouvainLevel base_level = make_initial_louvain_level(graph);
    LouvainLevel current_level = base_level;
    double best_q = compute_level_modularity(base_level, result.community_ids);

    for (uint32_t lvl = 0; lvl < config.max_levels; ++lvl) {
        std::vector<uint32_t> level_comm;
        const bool moved = run_louvain_phase1(current_level, config.max_local_passes, level_comm);
        if (!moved) {
            break;
        }

        const double new_q = compute_level_modularity(current_level, level_comm);
        if ((new_q - best_q) <= config.min_modularity_gain) {
            break;
        }
        best_q = new_q;

        const uint32_t num_comms = renumber_communities_densely(level_comm);
        for (uint32_t& orig_c : result.community_ids) {
            orig_c = level_comm[orig_c];
        }

        if (num_comms == current_level.n || num_comms <= 1U) {
            break;
        }
        current_level = coarsen_louvain_level(current_level, level_comm, num_comms);
    }

    result.num_communities = renumber_communities_densely(result.community_ids);
    result.modularity = compute_level_modularity(base_level, result.community_ids);
    return result;
}

GraphAnalyticsResult compute_graph_analytics(const CSRGraph& graph, const PageRankConfig& pr_config,
                                             const BetweennessConfig& bc_config,
                                             const LouvainConfig& louvain_config) {
    validate_csr_structure(graph);

    GraphAnalyticsResult out;
    out.node_ids = graph.index_to_id;
    out.pagerank = compute_pagerank(graph, pr_config);
    out.betweenness = compute_betweenness_centrality(graph, bc_config);

    LouvainResult louvain = detect_communities_louvain(graph, louvain_config);
    out.community_ids = std::move(louvain.community_ids);
    out.num_communities = louvain.num_communities;
    out.modularity = louvain.modularity;
    return out;
}

} // namespace prosopo
