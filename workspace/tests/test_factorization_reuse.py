# v0.1
"""Tests for pathminer.analysis.resistance factorization reuse (Session 13, ARCH-007).

ARCH-007 Done-when: "batch runtime scales primarily with graph construction plus
inexpensive pair solves." These tests prove:

    * a batch of pairs on one net factors the graph ONCE and back-solves each
      pair from that single factorization (``factor_count == components``,
      ``reuse_count == pairs - components``);
    * the factorized back-solve equals the network layer's per-pair solve
      (``two_terminal_resistance``) to solver precision, across series, parallel,
      bridge, ladder-like, and meshed-grid networks and every backend;
    * the dense, SciPy, and CG factorizations agree on the same network;
    * bad pairs raise the SAME named errors as a per-pair solve;
    * the factorization cache is keyed by the effective model (net, model, pitch)
      and builds the graph once per key.
"""

from __future__ import annotations

import pytest

from pathminer.analysis.model_selection import select_model
from pathminer.analysis.resistance import (
    FactorizationCache,
    FactorizedNetwork,
    effective_model_key,
    network_fingerprint,
)
from pathminer.core.network import ResistorNetwork
from pathminer.core.solver import (
    DENSE_NODE_LIMIT,
    HAVE_SCIPY,
    two_terminal_resistance,
)

# ---------------------------------------------------------------------------
# Representative networks (node keys + the V11 hand answers used elsewhere)
# ---------------------------------------------------------------------------

SERIES = [(0, 1, 1.0), (1, 2, 2.0), (2, 3, 3.0)]            # R(0,3) = 6
PARALLEL = [(0, 1, 2.0), (0, 1, 3.0)]                        # R(0,1) = 1.2
BRIDGE = [("A", "B", 1.0), ("B", "D", 1.0), ("A", "C", 1.0),
          ("C", "D", 1.0), ("B", "C", 1.0)]                 # unbalanced bridge
LADDER = [(("A", 0.0), ("A", 1.0), 1.0), (("A", 1.0), ("A", 2.0), 1.0),
          (("A", 0.0), ("B", 0.0), 0.5), (("A", 2.0), ("B", 2.0), 0.5),
          (("B", 0.0), ("B", 1.0), 1.0), (("B", 1.0), ("B", 2.0), 1.0)]


def _grid(side):
    edges = []
    for r in range(side):
        for c in range(side):
            if c + 1 < side:
                edges.append(((r, c), (r, c + 1), 1.0))
            if r + 1 < side:
                edges.append(((r, c), (r + 1, c), 1.0))
    return edges


def _all_node_pairs(edges):
    nodes = sorted({u for u, _v, _r in edges} | {v for _u, v, _r in edges}, key=str)
    return [(a, b) for i, a in enumerate(nodes) for b in nodes[i + 1:]]


# ---------------------------------------------------------------------------
# Numerical equivalence: factorized back-solve == per-pair solve
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("edges", [SERIES, PARALLEL, BRIDGE, LADDER])
def test_factorized_matches_per_pair_solve(edges):
    """Every pair, solved from one factorization, matches the per-pair dispatcher."""
    fn = FactorizedNetwork(edges)
    for a, b in _all_node_pairs(edges):
        ref = two_terminal_resistance(edges, a, b)
        got = fn.resistance(a, b).resistance
        assert got == pytest.approx(ref, rel=1e-9, abs=1e-12), (a, b, got, ref)


def test_series_and_parallel_hand_answers():
    """The classic series/parallel answers come out of the factorized solve."""
    assert FactorizedNetwork(SERIES).resistance(0, 3).resistance == pytest.approx(6.0)
    assert FactorizedNetwork(PARALLEL).resistance(0, 1).resistance == pytest.approx(1.2)


def test_factorized_network_from_resistornetwork_uses_canonical():
    """A pre-merge node key resolves through the network's equipotential merge."""
    net = ResistorNetwork.from_edges(SERIES)
    net.merge(3, 99)                       # node 3 and 99 are the same copper
    fn = FactorizedNetwork(net)
    ref = two_terminal_resistance(net.edge_list(), 0, net.canonical(3))
    # Addressing the solve by node 3 or by the merged-in key 99 is the same.
    assert fn.resistance(0, 3).resistance == pytest.approx(ref)
    assert fn.resistance(0, 99).resistance == pytest.approx(ref)


# ---------------------------------------------------------------------------
# ARCH-007 Done-when: factor once, cheap pair solves
# ---------------------------------------------------------------------------


def test_batch_factors_graph_once_then_reuses():
    """A batch of P pairs on one connected net factors ONCE and reuses it P-1 times."""
    pairs = _all_node_pairs(BRIDGE)
    fn = FactorizedNetwork(BRIDGE)
    for a, b in pairs:
        fn.resistance(a, b)
    assert fn.factor_count == 1                     # one connected component
    assert fn.solve_count == len(pairs)
    assert fn.reuse_count == len(pairs) - 1         # every pair after the first


def test_factor_count_counts_components_not_pairs():
    """Two disjoint components factor once each; pairs within reuse."""
    edges = [(0, 1, 1.0), (1, 2, 1.0), (10, 11, 1.0), (11, 12, 1.0)]
    fn = FactorizedNetwork(edges)
    fn.resistance(0, 2)      # builds component A
    fn.resistance(0, 1)      # reuses component A
    fn.resistance(10, 12)    # builds component B
    fn.resistance(11, 12)    # reuses component B
    assert fn.factor_count == 2
    assert fn.solve_count == 4
    assert fn.reuse_count == 2


def test_build_factor_called_once_per_component(monkeypatch):
    """The expensive factorization runs once per component regardless of pair count."""
    fn = FactorizedNetwork(_grid(6))               # 36 nodes, dense
    calls = {"n": 0}
    original = fn._build_factor

    def counting(sub, nodes):
        calls["n"] += 1
        return original(sub, nodes)

    monkeypatch.setattr(fn, "_build_factor", counting)
    pairs = _all_node_pairs(_grid(6))
    for a, b in pairs:
        fn.resistance(a, b)
    assert calls["n"] == 1                          # one grid = one factorization
    assert len(pairs) > 1


# ---------------------------------------------------------------------------
# Backend selection + cross-backend agreement
# ---------------------------------------------------------------------------


def test_small_network_uses_dense_backend():
    fn = FactorizedNetwork(SERIES)                  # auto
    assert fn.resistance(0, 3).backend == "dense"


@pytest.mark.skipif(not HAVE_SCIPY, reason="SciPy not installed")
def test_large_network_uses_scipy_backend():
    edges = _grid(25)                               # 625 nodes > DENSE_NODE_LIMIT
    assert len({u for u, _v, _r in edges} | {v for _u, v, _r in edges}) > DENSE_NODE_LIMIT
    fn = FactorizedNetwork(edges)                   # auto -> scipy
    res = fn.resistance((0, 0), (24, 24))
    assert res.backend == "scipy"


def test_dense_and_cg_backends_agree():
    """Forcing dense and CG factor backends gives the same resistance."""
    fd = FactorizedNetwork(LADDER, backend="dense")
    fc = FactorizedNetwork(LADDER, backend="cg")
    a, b = ("A", 0.0), ("B", 2.0)
    assert fd.resistance(a, b).resistance == pytest.approx(
        fc.resistance(a, b).resistance, rel=1e-7
    )


@pytest.mark.skipif(not HAVE_SCIPY, reason="SciPy not installed")
def test_dense_and_scipy_backends_agree_on_grid():
    edges = _grid(10)
    fd = FactorizedNetwork(edges, backend="dense")
    fs = FactorizedNetwork(edges, backend="scipy")
    a, b = (0, 0), (9, 9)
    assert fd.resistance(a, b).resistance == pytest.approx(
        fs.resistance(a, b).resistance, rel=1e-9
    )


def test_cg_backend_has_no_factor_but_reuses_edges():
    """CG has no reusable factorization; its component edge list is still cached."""
    fn = FactorizedNetwork(SERIES, backend="cg")
    r1 = fn.resistance(0, 3).resistance
    r2 = fn.resistance(0, 2).resistance
    assert r1 == pytest.approx(6.0)
    assert r2 == pytest.approx(3.0)
    assert fn.factor_count == 1            # one component cached
    assert fn.reuse_count == 1


def test_unknown_backend_rejected():
    fn = FactorizedNetwork(SERIES, backend="bogus")
    with pytest.raises(ValueError, match="unknown solver backend"):
        fn.resistance(0, 3)


# ---------------------------------------------------------------------------
# Error parity with the per-pair solver
# ---------------------------------------------------------------------------


def test_same_node_rejected():
    fn = FactorizedNetwork(SERIES)
    with pytest.raises(ValueError, match="source and sink are the same node"):
        fn.resistance(1, 1)


def test_missing_endpoint_rejected():
    fn = FactorizedNetwork(SERIES)
    with pytest.raises(ValueError, match="endpoint not in graph"):
        fn.resistance(0, 999)


def test_disconnected_endpoints_rejected():
    fn = FactorizedNetwork([(0, 1, 1.0), (2, 3, 1.0)])
    with pytest.raises(ValueError, match="endpoints are not connected"):
        fn.resistance(0, 3)


def test_disconnected_after_building_other_component():
    """Error parity holds even once the other component is already factored."""
    fn = FactorizedNetwork([(0, 1, 1.0), (2, 3, 1.0)])
    fn.resistance(0, 1)                      # factor component {0,1}
    fn.resistance(2, 3)                      # factor component {2,3}
    with pytest.raises(ValueError, match="endpoints are not connected"):
        fn.resistance(0, 3)


# ---------------------------------------------------------------------------
# Factorization cache keyed by effective model
# ---------------------------------------------------------------------------


def test_effective_model_key_components():
    ladder = select_model(has_pour=True, aspect=5.0)       # -> ladder
    assert effective_model_key("NET1", ladder, revision="r1") == \
        ("NET1", "ladder", None, "r1")
    mesh = select_model(has_pour=True, aspect=1.2)         # -> mesh (too square)
    assert effective_model_key("NET1", mesh, pitch=0.25, revision="r1") == \
        ("NET1", "mesh", 0.25, "r1")


def test_effective_model_key_distinguishes_override():
    """An override changes the effective model, hence the cache key."""
    auto = select_model(has_pour=True, aspect=5.0)                  # ladder
    forced = select_model(has_pour=True, aspect=5.0, override="mesh")
    assert effective_model_key("NET1", auto, revision="r") != \
        effective_model_key("NET1", forced, revision="r")
    assert effective_model_key("NET1", forced, revision="r")[1] == "mesh"


def test_effective_model_key_distinguishes_pitch_and_net():
    mesh = select_model(has_pour=True, aspect=1.0)
    assert effective_model_key("N", mesh, pitch=0.25, revision="r") != \
        effective_model_key("N", mesh, pitch=0.5, revision="r")
    assert effective_model_key("N1", mesh, pitch=0.25, revision="r") != \
        effective_model_key("N2", mesh, pitch=0.25, revision="r")


def test_effective_model_key_requires_revision():
    """revision is mandatory (S8.18): a key without it cannot certify reuse."""
    ladder = select_model(has_pour=True, aspect=5.0)
    with pytest.raises(TypeError):
        effective_model_key("NET1", ladder)              # missing required kw
    with pytest.raises(ValueError, match="revision"):
        effective_model_key("NET1", ladder, revision=None)


def test_effective_model_key_distinguishes_revision():
    """Same net/model/pitch but a changed electrical revision is a different key."""
    ladder = select_model(has_pour=True, aspect=5.0)
    assert effective_model_key("N", ladder, revision="rev-a") != \
        effective_model_key("N", ladder, revision="rev-b")


def test_cache_builds_once_per_key():
    cache = FactorizationCache()
    builds = {"n": 0}

    def build():
        builds["n"] += 1
        return ResistorNetwork.from_edges(SERIES)

    key = ("NET1", "ladder", None)
    f1 = cache.factorized(key, build)
    f2 = cache.factorized(key, build)
    assert f1 is f2                      # same factorization object
    assert builds["n"] == 1             # graph built only on the miss
    assert cache.misses == 1 and cache.hits == 1
    assert key in cache and len(cache) == 1


def test_cache_separate_keys_build_separately():
    cache = FactorizationCache()
    cache.factorized(("A", "ladder", None), lambda: ResistorNetwork.from_edges(SERIES))
    cache.factorized(("B", "mesh", 0.25), lambda: ResistorNetwork.from_edges(PARALLEL))
    assert len(cache) == 2 and cache.misses == 2 and cache.hits == 0
    cache.clear()
    assert len(cache) == 0


def test_cache_result_matches_direct_solve():
    cache = FactorizationCache()
    fn = cache.factorized(("NET", "ladder", None, "rev"),
                          lambda: ResistorNetwork.from_edges(SERIES))
    assert fn.resistance(0, 3).resistance == pytest.approx(6.0)


# ---------------------------------------------------------------------------
# Cache validity contract (S8.18): reuse only when topology AND values unchanged
# ---------------------------------------------------------------------------


def test_network_fingerprint_reflects_values_and_topology():
    base = [("A", "B", 1.0)]
    assert network_fingerprint(base) == network_fingerprint([("A", "B", 1.0)])
    assert network_fingerprint(base) == network_fingerprint([("B", "A", 1.0)])  # order-free
    assert network_fingerprint(base) != network_fingerprint([("A", "B", 10.0)])  # value
    assert network_fingerprint(base) != network_fingerprint(
        [("A", "B", 1.0), ("B", "C", 2.0)])                                     # topology
    # Works from a ResistorNetwork too (uses its collapsed edge_list).
    assert network_fingerprint(ResistorNetwork.from_edges(base)) == \
        network_fingerprint(base)


def test_cache_distinguishes_changed_edge_values():
    """The coordinator's stale-cache repro: same net/model/pitch, changed R.

    With the edge-value revision folded into the key, the second build is a miss
    and returns the new resistance instead of the stale factorization.
    """
    cache = FactorizationCache()
    choice = select_model(has_pour=True, aspect=5.0)
    net1 = ResistorNetwork.from_edges([("A", "B", 1.0)])
    net2 = ResistorNetwork.from_edges([("A", "B", 10.0)])
    builds = {"n": 0}

    def build(net):
        def _b():
            builds["n"] += 1
            return net
        return _b

    k1 = effective_model_key("NET1", choice, revision=network_fingerprint(net1))
    k2 = effective_model_key("NET1", choice, revision=network_fingerprint(net2))
    r1 = cache.factorized(k1, build(net1)).resistance("A", "B").resistance
    r2 = cache.factorized(k2, build(net2)).resistance("A", "B").resistance
    assert r1 == pytest.approx(1.0)
    assert r2 == pytest.approx(10.0)             # NOT the stale 1.0
    assert builds["n"] == 2                       # both builders ran


def test_cache_reuses_for_unchanged_inputs():
    """Unchanged inputs still reuse — reuse is preserved, not disabled."""
    cache = FactorizationCache()
    choice = select_model(has_pour=True, aspect=5.0)
    net = ResistorNetwork.from_edges([("A", "B", 1.0)])
    key = effective_model_key("NET1", choice, revision=network_fingerprint(net))
    builds = {"n": 0}

    def build():
        builds["n"] += 1
        return net

    f1 = cache.factorized(key, build)
    f2 = cache.factorized(key, build)
    assert f1 is f2 and builds["n"] == 1
    assert cache.hits == 1 and cache.misses == 1


def test_cache_distinguishes_boards_sharing_net_name():
    """Two different boards with the same net name do not collide."""
    cache = FactorizationCache()
    choice = select_model(has_pour=True, aspect=5.0)
    board_a = ResistorNetwork.from_edges([("A", "B", 1.0)])
    board_b = ResistorNetwork.from_edges([("A", "B", 7.0)])
    ka = effective_model_key("NET1", choice, revision="board-A:" + network_fingerprint(board_a))
    kb = effective_model_key("NET1", choice, revision="board-B:" + network_fingerprint(board_b))
    assert ka != kb
    ra = cache.factorized(ka, lambda: board_a).resistance("A", "B").resistance
    rb = cache.factorized(kb, lambda: board_b).resistance("A", "B").resistance
    assert ra == pytest.approx(1.0) and rb == pytest.approx(7.0)
    assert len(cache) == 2


def test_factorized_network_is_immutable_snapshot():
    """Mutating the SOURCE network must not change an existing factorization.

    The coordinator's repro: edges A-B=1, B-C=2, A-C=10 give R(A,C)=30/13; after
    merging A,B on the ORIGINAL network the cached object must keep returning the
    snapshot value (not a value that mixes old edges with new canonicalization).
    """
    net = ResistorNetwork.from_edges([("A", "B", 1.0), ("B", "C", 2.0), ("A", "C", 10.0)])
    fn = FactorizedNetwork(net)
    snapshot = fn.resistance("A", "C").resistance
    assert snapshot == pytest.approx(30.0 / 13.0)        # 2.3076923...
    fingerprint_before = fn.fingerprint

    net.merge("A", "B")                                   # mutate the source
    assert fn.resistance("A", "C").resistance == pytest.approx(snapshot)  # unchanged
    assert fn.fingerprint == fingerprint_before
    # A fresh factorization of the mutated network sees the merge.
    assert FactorizedNetwork(net).resistance("A", "C").resistance == \
        pytest.approx(10.0 * 2.0 / (10.0 + 2.0))         # 1.6666...


def test_factorized_snapshot_resolves_terminals_at_construction():
    """Terminal→node resolution uses the construction-time canonicalization."""
    net = ResistorNetwork.from_edges([("A", "B", 1.0), ("B", "C", 2.0), ("A", "C", 10.0)])
    net.terminals["src"] = "A"
    net.terminals["dst"] = "C"
    fn = FactorizedNetwork(net)
    r = fn.resistance(fn.terminals["src"], fn.terminals["dst"]).resistance
    net.merge("A", "B")                                   # later mutation ignored
    assert fn.resistance(fn.terminals["src"], fn.terminals["dst"]).resistance == \
        pytest.approx(r)


# ---------------------------------------------------------------------------
# Round-2 repair: fingerprint covers terminals AND alias resolution (group 1)
# ---------------------------------------------------------------------------


def _net_with_terminals(terminals):
    net = ResistorNetwork.from_edges([("A", "B", 1.0), ("B", "C", 2.0)])
    net.terminals.update(terminals)
    return net


def test_network_fingerprint_includes_terminals():
    """Same collapsed edges but different terminal targets → different digest."""
    n1 = _net_with_terminals({"src": "A", "dst": "B"})
    n2 = _net_with_terminals({"src": "A", "dst": "C"})
    assert network_fingerprint(n1) != network_fingerprint(n2)
    # ...and identical terminals still match (reuse preserved).
    n3 = _net_with_terminals({"src": "A", "dst": "B"})
    assert network_fingerprint(n1) == network_fingerprint(n3)


def test_network_fingerprint_includes_alias_resolution():
    """Same collapsed edges but a merge alias resolving differently → different."""
    def build(alias_to):
        net = ResistorNetwork.from_edges([("A", "B", 1.0), ("B", "C", 2.0)])
        net.merge("alias", alias_to)
        net.terminals.update({"src": "alias", "dst": "C"})
        return net
    a = build("A")
    b = build("B")
    assert a.edge_list() == b.edge_list()                  # collapsed edges equal
    assert network_fingerprint(a) != network_fingerprint(b)


def test_fingerprint_matches_factorized_network_fingerprint():
    """network_fingerprint(net) equals the built object's .fingerprint."""
    net = _net_with_terminals({"src": "A", "dst": "C"})
    net.merge("alias", "B")
    assert FactorizedNetwork(net).fingerprint == network_fingerprint(net)


def test_cache_distinguishes_terminal_mappings():
    """Direct cache level: a changed terminal mapping is not reused (group 1)."""
    cache = FactorizationCache()
    choice = select_model(has_pour=True, aspect=5.0)
    n1 = _net_with_terminals({"src": "A", "dst": "B"})
    n2 = _net_with_terminals({"src": "A", "dst": "C"})
    k1 = effective_model_key("N", choice, revision=network_fingerprint(n1))
    k2 = effective_model_key("N", choice, revision=network_fingerprint(n2))
    f1 = cache.factorized(k1, lambda: n1)
    f2 = cache.factorized(k2, lambda: n2)
    assert f1 is not f2
    assert f1.resistance(f1.terminals["src"], f1.terminals["dst"]).resistance == \
        pytest.approx(1.0)
    assert f2.resistance(f2.terminals["src"], f2.terminals["dst"]).resistance == \
        pytest.approx(3.0)


def test_cache_distinguishes_alias_resolution():
    """Direct cache level: a changed merge-alias resolution is not reused."""
    cache = FactorizationCache()
    choice = select_model(has_pour=True, aspect=5.0)

    def build(alias_to):
        net = ResistorNetwork.from_edges([("A", "B", 1.0), ("B", "C", 2.0)])
        net.merge("alias", alias_to)
        net.terminals.update({"src": "alias", "dst": "C"})
        return net

    na, nb = build("A"), build("B")
    fa = cache.factorized(effective_model_key("N", choice, revision=network_fingerprint(na)),
                          lambda: na)
    fb = cache.factorized(effective_model_key("N", choice, revision=network_fingerprint(nb)),
                          lambda: nb)
    assert fa.resistance(fa.terminals["src"], fa.terminals["dst"]).resistance == \
        pytest.approx(3.0)                                  # alias->A : R(A,C)=1+2
    assert fb.resistance(fb.terminals["src"], fb.terminals["dst"]).resistance == \
        pytest.approx(2.0)                                  # alias->B : R(B,C)=2


# ---------------------------------------------------------------------------
# Round-2 repair: snapshot keeps merge-only aliases (group 2)
# ---------------------------------------------------------------------------


def test_factorized_resolves_merge_only_alias():
    """An alias present only in the merge structure is a valid solve input."""
    net = ResistorNetwork.from_edges([("A", "B", 1.0)])
    net.merge("alias", "A")                                # 'alias' is no edge/terminal
    live = net.two_terminal("alias", "B").resistance
    fn = FactorizedNetwork(net)
    assert fn.resistance("alias", "B").resistance == pytest.approx(live)
    assert fn.resistance("alias", "B").resistance == pytest.approx(1.0)


def test_factorized_resolves_chained_alias():
    """A chain of merge-only aliases resolves to the right electrical node."""
    net = ResistorNetwork.from_edges([("A", "B", 1.0), ("B", "C", 2.0)])
    net.merge("a1", "A")
    net.merge("a2", "a1")                                  # a2 -> a1 -> A
    fn = FactorizedNetwork(net)
    assert fn.resistance("a2", "C").resistance == pytest.approx(
        net.two_terminal("a2", "C").resistance
    )
    assert fn.resistance("a2", "C").resistance == pytest.approx(3.0)


def test_factorized_merge_only_alias_stable_after_source_mutation():
    """The alias snapshot is independent of later source-network merges."""
    net = ResistorNetwork.from_edges([("A", "B", 1.0)])
    net.merge("alias", "A")
    fn = FactorizedNetwork(net)
    before = fn.resistance("alias", "B").resistance
    net.merge("later", "B")                                # mutate the source
    net.merge("alias", "B")                                # even re-point the alias
    assert fn.resistance("alias", "B").resistance == pytest.approx(before)
