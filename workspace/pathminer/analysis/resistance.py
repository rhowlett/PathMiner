# v0.1
"""pathminer.analysis.resistance — headless resistance service with
factorization reuse (ARCH-007) and model-selection metadata (PWR-002 slice).

Session 13. This module is the GUI-independent resistance compute primitive the
headless runner (``pathminer.analysis.runner``) orchestrates. It adds three
things over the per-pair solve the network layer already offers:

1. **Factorization reuse (ARCH-007).** :class:`FactorizedNetwork` factors a
   resistor network *once* per connected component and then back-solves each
   terminal pair from that single factorization, instead of re-assembling and
   re-solving the whole nodal system for every pair the way v0.13's
   ``analyse_net`` did (it reused the *graph* but re-ran ``network_resistance``
   per pair). ARCH-007 Done-when: "batch runtime scales primarily with graph
   construction plus inexpensive pair solves." A batch of ``P`` pairs on one net
   costs one O(n^3) factorization plus ``P`` inexpensive back-solves
   (O(n^2) dense, one sparse triangular pair of solves with SciPy), not ``P``
   full solves.

2. **A factorization cache keyed by the effective model.**
   :class:`FactorizationCache` keeps one :class:`FactorizedNetwork` per
   ``(net, effective-model, pitch)`` key (:func:`effective_model_key`), so a
   what-if sweep or a re-run with the same resolved model reuses the built and
   factored graph. v0.13 kept "one graph per distinct zone model, reused across
   every pair using it"; this caches the *factorization* too.

3. **Selection-reason metadata (PWR-002 runner slice).**
   :func:`resistance_result` assembles the canonical
   :class:`~pathminer.models.result.AnalysisResult` a runner returns, surfacing
   the :class:`~pathminer.analysis.model_selection.ModelChoice` reason and every
   retained warning (the "show the reason and allow an override" half of
   PWR-002), each pair's resistance with its unit (Ω), the solver backend and
   graph size, and a confidence label derived from whether the model carried
   warnings. The *automatic selection policy itself* lives in
   ``pathminer.analysis.model_selection`` (Session 07); this module only carries
   its decision into a result so the CLI/GUI/reports read one source.

Numerical fidelity
------------------
Effective resistance is independent of which node is grounded, so factoring once
against a fixed ground and reading ``R(a,b) = x_a - x_b`` (with
``x = L_r^{-1}(e_a - e_b)`` over the ground-reduced conductance matrix) returns
the same two-terminal resistance as the network layer's per-pair solve, to
solver precision. To keep the numbers bit-aligned with
``pathminer.core.solver``, this module reuses that module's component
restriction / validation / node ordering (``_prepare``) rather than
re-deriving them: a bad pair (``src == dst``, a missing endpoint, disconnected
endpoints) raises the *same* named ``ValueError`` as a per-pair solve, and the
dense factorization grounds ``sorted(component, key=str)[0]`` — the same node
set and ordering the dense per-pair solve uses. The dense/sparse crossover and
backend names mirror the dispatcher (``DENSE_NODE_LIMIT``, ``HAVE_SCIPY``).

Layer contract (ARCH-002): analysis layer — imports ``pathminer.core``,
``pathminer.models``, and sibling analysis modules only. No Qt, no wx, no file
I/O. NumPy/SciPy stay optional accelerators (ADR-003 pure-Python fallback).
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import (
    Any,
    Callable,
    Dict,
    Hashable,
    List,
    Optional,
    Sequence,
    Tuple,
)

from pathminer.core.network import ResistorNetwork, TwoTerminalResult
from pathminer.core.solver import (
    DENSE_NODE_LIMIT,
    HAVE_SCIPY,
    _prepare,
    two_terminal_resistance,
)
from pathminer.models.result import (
    AnalysisResult,
    Confidence,
    ReasonCode,
    SolverReport,
    Verdict,
)
from pathminer.models.scenario import AnalysisScenario
from pathminer.models.selection import PairRef

from .model_selection import ModelChoice

__all__ = [
    "RESISTANCE_ANALYSIS_TYPE",
    "FactorizedNetwork",
    "FactorizationCache",
    "PairResistance",
    "network_fingerprint",
    "effective_model_key",
    "resistance_result",
    "make_resistance_analysis",
]


# The analysis-type token a resistance scenario/result carries. It must match the
# ``AnalysisScenario.analysis_type`` a runner is handed (AnalysisResult enforces
# ``analysis_type == scenario.analysis_type``).
RESISTANCE_ANALYSIS_TYPE = "resistance"


# ---------------------------------------------------------------------------
# Pure-Python dense LU factor / back-solve (ADR-003 fallback, no NumPy needed)
# ---------------------------------------------------------------------------


def _lu_factor(matrix: List[List[float]]) -> Tuple[List[List[float]], List[int]]:
    """LU-factor a square matrix in place (Doolittle, partial pivoting).

    Returns ``(lu, piv)`` where *lu* holds the unit-lower ``L`` (below the
    diagonal) and ``U`` (on/above it), and *piv* is the row permutation. Raises
    ``ValueError('singular network matrix')`` on a zero pivot — the *same*
    message ``pathminer.core.solver.solve_dense`` raises — so a build→solve on a
    singular system fails identically to the per-pair dense path. The factor is
    computed once; :func:`_lu_solve` back-solves each pair's right-hand side.
    """
    n = len(matrix)
    lu = [[float(x) for x in row] for row in matrix]
    piv = list(range(n))
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(lu[r][c]))
        if abs(lu[p][c]) < 1e-18:
            raise ValueError("singular network matrix")
        if p != c:
            lu[c], lu[p] = lu[p], lu[c]
            piv[c], piv[p] = piv[p], piv[c]
        pivot = lu[c][c]
        for r in range(c + 1, n):
            f = lu[r][c] / pivot
            lu[r][c] = f
            if f:
                row_r = lu[r]
                row_c = lu[c]
                for k in range(c + 1, n):
                    row_r[k] -= f * row_c[k]
    return lu, piv


def _lu_solve(lu: List[List[float]], piv: List[int], b: Sequence[float]) -> List[float]:
    """Back-solve ``A x = b`` from an :func:`_lu_factor` result. O(n^2)."""
    n = len(b)
    x = [b[piv[i]] for i in range(n)]
    for i in range(1, n):            # forward substitution (unit lower)
        row = lu[i]
        s = x[i]
        for j in range(i):
            s -= row[j] * x[j]
        x[i] = s
    for i in range(n - 1, -1, -1):   # back substitution (upper)
        row = lu[i]
        s = x[i]
        for j in range(i + 1, n):
            s -= row[j] * x[j]
        x[i] = s / row[i]
    return x


# ---------------------------------------------------------------------------
# Typed per-pair record
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PairResistance:
    """One solved terminal pair and whether it reused an existing factorization.

    ``pair`` is the requested terminal pair (a :class:`PairRef` when the caller
    addresses terminals by name, else ``None``); ``result`` is the shared
    :class:`~pathminer.core.network.TwoTerminalResult` (resistance in ohms plus
    solver metadata); ``reused`` is ``True`` when the pair was back-solved from a
    factorization built for an earlier pair on the same component (ARCH-007
    evidence).
    """

    pair: Optional[PairRef]
    result: TwoTerminalResult
    reused: bool


# ---------------------------------------------------------------------------
# Factorization reuse (ARCH-007)
# ---------------------------------------------------------------------------


class FactorizedNetwork:
    """Factor a resistor network once; back-solve each terminal pair cheaply.

    Build from a :class:`~pathminer.core.network.ResistorNetwork` (the common
    builder output) or a raw ``[(u, v, r), ...]`` edge list. The first pair that
    touches a connected component triggers the component's factorization; every
    later pair on that component is an inexpensive back-solve. ``factor_count``
    and ``solve_count`` expose the scaling ARCH-007 requires (one factorization
    per component, N cheap pair solves).

    ``backend`` selects the factorization and mirrors the core dispatcher:

        ``"auto"``   dense when the component has at most ``dense_limit`` nodes,
                     otherwise SciPy ``splu`` if available, else the
                     pure-Python CG fallback;
        ``"dense"``  pure-Python LU factorization (reused across pairs);
        ``"scipy"``  SciPy sparse ``splu`` factorization (reused across pairs);
        ``"cg"``     the iterative CG solver — it has no reusable factorization,
                     so the component's edge list is cached and reused but each
                     pair re-solves (the always-available ADR-003 fallback).
    """

    def __init__(
        self,
        network: Any,
        *,
        backend: str = "auto",
        dense_limit: int = DENSE_NODE_LIMIT,
        name: str = "",
    ) -> None:
        if isinstance(network, ResistorNetwork):
            # A coherent IMMUTABLE snapshot: the collapsed edges, the terminal
            # map, and the COMPLETE node canonicalization (including merge-only
            # aliases that appear in no edge or terminal — Session 13 repair
            # round 2, group 2). Snapshotting resolution rather than holding a
            # live ``network.canonical`` means a later ``network.merge(...)``
            # cannot change this object's answers or mix snapshot edges with new
            # node identity (round 1, group 1).
            self._edges: List[Tuple[Hashable, Hashable, float]] = network.edge_list()
            self.terminals: Dict[str, Hashable] = dict(network.terminals)
            self._canon: Dict[Hashable, Hashable] = _canonical_snapshot(network)
            self._canonical: Callable[[Hashable], Hashable] = \
                lambda n: self._canon.get(n, n)
            self.notes: List[str] = list(network.notes)
            self.name = name or network.name
        else:
            self._edges = [(u, v, float(r)) for (u, v, r) in network]
            self._canon = {}
            self._canonical = lambda n: self._canon.get(n, n)
            self.terminals = {}
            self.notes = []
            self.name = name
        # A deterministic fingerprint of everything this snapshot resolves with —
        # collapsed edges AND terminal/alias resolution — so the cache identity
        # (via network_fingerprint used as the effective-model revision) can never
        # reuse a factorization whose edges, terminals, or aliases differ (S8.18).
        self.fingerprint = _identity_digest(self._edges, self.terminals, self._canon)
        self.backend = backend
        self.dense_limit = dense_limit
        self._factors: Dict[Hashable, Dict[str, Any]] = {}
        self._node_comp: Dict[Hashable, Hashable] = {}
        self.factor_count = 0   # distinct components factored (graph construction)
        self.solve_count = 0    # total pair back-solves performed
        self.reuse_count = 0    # pair solves served by an already-built factor

    # -- backend resolution (mirrors pathminer.core.solver) -----------------

    def _resolve_backend(self, node_count: int) -> str:
        b = self.backend
        if b not in ("auto", "dense", "cg", "scipy"):
            raise ValueError(f"unknown solver backend: {b!r}")
        if b == "auto":
            if node_count <= self.dense_limit:
                return "dense"
            return "scipy" if HAVE_SCIPY else "cg"
        if b == "scipy" and not HAVE_SCIPY:
            raise RuntimeError(
                "SciPy backend requested but scipy/numpy are not installed"
            )
        return b

    # -- component lookup + lazy factorization ------------------------------

    def _factor_for_pair(self, ca: Hashable, cb: Hashable) -> Dict[str, Any]:
        """Return the factorization of the component holding *ca* (== *cb*'s).

        Validation and errors match a per-pair solve (``src == dst``, missing
        endpoint, disconnected endpoints) by routing first-touch through
        ``pathminer.core.solver._prepare``.
        """
        if ca == cb:
            raise ValueError("source and sink are the same node")
        key = self._node_comp.get(ca)
        if key is not None:
            kb = self._node_comp.get(cb)
            if kb is None:
                # cb is in a not-yet-seen component or not in the graph at all;
                # _prepare raises the correct named error (endpoint not in graph
                # / endpoints are not connected).
                _prepare(self._edges, ca, cb)
                kb = key  # unreachable: _prepare would have raised
            if kb != key:
                raise ValueError("endpoints are not connected")
            self.reuse_count += 1
            return self._factors[key]
        # First pair to touch ca's component: validate + restrict + order once.
        sub, nodes = _prepare(self._edges, ca, cb)
        comp_key = nodes[0]
        factor = self._build_factor(sub, nodes)
        for n in nodes:
            self._node_comp[n] = comp_key
        self._factors[comp_key] = factor
        self.factor_count += 1
        return factor

    def _build_factor(
        self, sub: List[Tuple[Hashable, Hashable, float]], nodes: List[Hashable]
    ) -> Dict[str, Any]:
        node_count = len(nodes)
        backend = self._resolve_backend(node_count)
        reduced = nodes[1:]                       # ground = nodes[0], excluded
        idx = {n: i for i, n in enumerate(reduced)}
        m = len(reduced)

        if backend == "cg":
            return {
                "kind": "cg", "backend": "cg", "sub": sub,
                "node_count": node_count, "edge_count": len(sub),
            }

        if backend == "dense":
            g_mat = [[0.0] * m for _ in range(m)]
            for u, v, r in sub:
                g = 1.0 / r
                iu = idx.get(u)
                iv = idx.get(v)
                if iu is not None:
                    g_mat[iu][iu] += g
                if iv is not None:
                    g_mat[iv][iv] += g
                if iu is not None and iv is not None:
                    g_mat[iu][iv] -= g
                    g_mat[iv][iu] -= g
            lu, piv = _lu_factor(g_mat)
            return {
                "kind": "dense", "backend": "dense", "idx": idx, "m": m,
                "lu": lu, "piv": piv,
                "node_count": node_count, "edge_count": len(sub),
            }

        # backend == "scipy"
        import numpy as _np  # noqa: F401  (imported for symmetry / error parity)
        import scipy.sparse as _sp
        import scipy.sparse.linalg as _spl

        rows: List[int] = []
        cols: List[int] = []
        vals: List[float] = []
        for u, v, r in sub:
            g = 1.0 / r
            iu = idx.get(u)
            iv = idx.get(v)
            if iu is not None:
                rows.append(iu); cols.append(iu); vals.append(g)
            if iv is not None:
                rows.append(iv); cols.append(iv); vals.append(g)
            if iu is not None and iv is not None:
                rows += [iu, iv]; cols += [iv, iu]; vals += [-g, -g]
        laplacian = _sp.coo_matrix((vals, (rows, cols)), shape=(m, m)).tocsc()
        lu = _spl.splu(laplacian)
        return {
            "kind": "scipy", "backend": "scipy", "idx": idx, "m": m, "lu": lu,
            "node_count": node_count, "edge_count": len(sub),
        }

    # -- solve ---------------------------------------------------------------

    def resistance(self, source: Hashable, sink: Hashable) -> TwoTerminalResult:
        """Two-terminal resistance between *source* and *sink*.

        Endpoints are mapped through the source network's equipotential
        ``canonical`` first, so a pre-merge node key resolves to the right
        electrical node (as ``ResistorNetwork.two_terminal`` does). Returns the
        shared :class:`~pathminer.core.network.TwoTerminalResult`.
        """
        ca = self._canonical(source)
        cb = self._canonical(sink)
        was_reuse_before = self.reuse_count
        factor = self._factor_for_pair(ca, cb)
        self.solve_count += 1
        reused = self.reuse_count > was_reuse_before

        if factor["kind"] == "cg":
            r = two_terminal_resistance(factor["sub"], ca, cb, backend="cg")
            return TwoTerminalResult(
                resistance=r, source=ca, sink=cb, backend="cg",
                node_count=factor["node_count"], edge_count=factor["edge_count"],
            )

        idx = factor["idx"]
        m = factor["m"]
        if factor["kind"] == "dense":
            b = [0.0] * m
            if ca in idx:
                b[idx[ca]] += 1.0
            if cb in idx:
                b[idx[cb]] -= 1.0
            x = _lu_solve(factor["lu"], factor["piv"], b) if m else []
            xa = x[idx[ca]] if ca in idx else 0.0
            xb = x[idx[cb]] if cb in idx else 0.0
            r = xa - xb
        else:  # scipy
            import numpy as _np
            bb = _np.zeros(m)
            if ca in idx:
                bb[idx[ca]] += 1.0
            if cb in idx:
                bb[idx[cb]] -= 1.0
            x = factor["lu"].solve(bb)
            xa = float(x[idx[ca]]) if ca in idx else 0.0
            xb = float(x[idx[cb]]) if cb in idx else 0.0
            r = xa - xb

        return TwoTerminalResult(
            resistance=r, source=ca, sink=cb, backend=factor["backend"],
            node_count=factor["node_count"], edge_count=factor["edge_count"],
        )

    def solve_pairs(
        self, pairs: Sequence[PairRef]
    ) -> List[PairResistance]:
        """Back-solve a batch of named terminal *pairs*, reusing factorizations.

        Each :class:`PairRef` endpoint is resolved through ``terminals`` (a
        builder maps terminal names to node keys); an unmapped name is used as a
        node key directly. The whole batch builds/factors each component once.
        """
        out: List[PairResistance] = []
        for pair in pairs:
            src = self.terminals.get(pair.source, pair.source)
            dst = self.terminals.get(pair.sink, pair.sink)
            before = self.factor_count
            result = self.resistance(src, dst)
            reused = self.factor_count == before
            out.append(PairResistance(pair=pair, result=result, reused=reused))
        return out


# ---------------------------------------------------------------------------
# Factorization cache keyed by the effective model
#
# Cache-validity contract (S8.18): a factorization may be reused ONLY when the
# topology AND every edge value are unchanged. Because the cache stores a whole
# FactorizedNetwork — which resolves pairs through its terminal map and its node
# canonicalization (merge aliases) — "unchanged" must also cover the terminal
# mappings and alias resolution, not just the collapsed edges: the same edges
# with a terminal pointing at a different node, or a merge alias resolving to a
# different node, give a different result (Session 13 repair round 2). A key of
# net/model/pitch alone is not sufficient — the same net name can be rebuilt from
# a different board, different per-pair/zone overrides, edited copper, or
# different terminal/alias resolution. The key therefore also carries an
# immutable *revision*: a token the caller supplies that changes whenever any
# such input changes (board identity/hash, resolved overrides, graph-affecting
# settings). :func:`network_fingerprint` derives a complete one from the built
# network (edges + terminals + aliases) and equals the reused object's
# ``.fingerprint``. A changed revision is a cache miss and rebuilds; an unchanged
# revision reuses (reuse for unchanged inputs is preserved, never disabled).
# ---------------------------------------------------------------------------


def _canonical_snapshot(network: ResistorNetwork) -> Dict[Hashable, Hashable]:
    """A complete, immutable copy of a network's node canonicalization.

    Maps every node the network can resolve — including **merge-only aliases**
    that appear in no edge and no terminal (e.g. a ``merge("alias", "A")`` where
    ``"alias"`` is never an edge endpoint) — to its canonical representative at
    this instant. A :class:`FactorizedNetwork` built from this snapshot resolves
    exactly the same solve inputs as the live ``network.two_terminal`` did at
    construction, and keeps doing so after the source network is mutated
    (Session 13 repair round 2, coordinator group 2).

    The merge aliases live only in the network's union-find, which has no public
    accessor, so this reads ``network._parent`` defensively (``getattr``) in
    addition to the public edge/terminal/edge_list node sets. A future public
    "all known nodes" accessor on ``ResistorNetwork`` would let this drop the
    private read without changing behaviour.
    """
    canon: Dict[Hashable, Hashable] = {}
    for node in getattr(network, "_parent", {}):          # union-find: all aliases
        canon.setdefault(node, network.canonical(node))
    for e in network.edges:                               # pre-merge endpoints
        canon.setdefault(e.u, network.canonical(e.u))
        canon.setdefault(e.v, network.canonical(e.v))
    for node in network.terminals.values():               # terminal targets
        canon.setdefault(node, network.canonical(node))
    for u, v, _r in network.edge_list():                  # post-merge canonical keys
        canon.setdefault(u, u)
        canon.setdefault(v, v)
    return canon


def _identity_digest(
    edges: Sequence[Tuple[Hashable, Hashable, float]],
    terminals: Mapping[str, Hashable],
    canon: Mapping[Hashable, Hashable],
) -> str:
    """A deterministic digest of everything a :class:`FactorizedNetwork` uses.

    Covers the three pieces of resolution state a cached factorization depends
    on, so two networks that would produce a different solve result never share
    a digest (Session 13 repair round 2, coordinator group 1):

    - the equipotential-collapsed *edges* (topology + values), independent of
      edge and endpoint order;
    - the *terminals* name→resolved-node mapping (a terminal name pointing at a
      different electrical node changes results);
    - the *canon* alias resolution (how every known key maps to its canonical
      node — a merged ``"alias"`` resolving to ``A`` vs ``B`` changes results).

    Pure — no I/O.
    """
    canon_edges = sorted(
        (tuple(sorted((repr(u), repr(v)))), repr(float(r))) for u, v, r in edges
    )
    term_items = sorted(
        (repr(name), repr(canon.get(node, node)))
        for name, node in terminals.items()
    )
    # Only NON-identity aliases matter — a node that is its own canonical adds no
    # resolution state, so omitting it keeps a merge-free network's fingerprint
    # equal to its raw edge-list fingerprint while genuine aliases still differ.
    alias_items = sorted((repr(k), repr(v)) for k, v in canon.items() if k != v)
    digest = hashlib.sha256()
    digest.update(b"EDGES\x00")
    for (end_a, end_b), value in canon_edges:
        digest.update(end_a.encode("utf-8")); digest.update(b"\x1f")
        digest.update(end_b.encode("utf-8")); digest.update(b"\x1f")
        digest.update(value.encode("utf-8")); digest.update(b"\x1e")
    digest.update(b"TERMINALS\x00")
    for name, node in term_items:
        digest.update(name.encode("utf-8")); digest.update(b"\x1f")
        digest.update(node.encode("utf-8")); digest.update(b"\x1e")
    digest.update(b"ALIASES\x00")
    for key, value in alias_items:
        digest.update(key.encode("utf-8")); digest.update(b"\x1f")
        digest.update(value.encode("utf-8")); digest.update(b"\x1e")
    return digest.hexdigest()


def network_fingerprint(network: Any) -> str:
    """A deterministic fingerprint of everything a factorization would reuse.

    Accepts a :class:`~pathminer.core.network.ResistorNetwork` or a raw
    ``[(u, v, r), ...]`` edge list, and returns a stable hex digest that changes
    when any resistance, edge, **terminal mapping, or merge-alias resolution**
    changes, but is independent of edge/endpoint order. It therefore equals the
    :attr:`FactorizedNetwork.fingerprint` of a factorization built from the same
    network, and is a complete *revision* for :func:`effective_model_key`: using
    it as the revision cannot reuse a factorization whose edges, terminals, or
    aliases differ (Session 13 repair round 2). Pure — no I/O.

    (A raw edge list carries no terminals or aliases, so for one the fingerprint
    reduces to its topology and values.)
    """
    if isinstance(network, ResistorNetwork):
        return _identity_digest(
            network.edge_list(), network.terminals, _canonical_snapshot(network)
        )
    edges = [(u, v, float(r)) for (u, v, r) in network]
    return _identity_digest(edges, {}, {})


def effective_model_key(
    net_name: str, choice: Any, *, revision: Any, pitch: Optional[float] = None
) -> Tuple[str, str, Optional[float], Any]:
    """A hashable cache key for a net's *effective* resistance model.

    The key is ``(net_name, model, pitch, revision)``:

    - *model* is the resolved model (``choice.model`` for a :class:`ModelChoice`,
      honouring an override, or a plain model string);
    - *pitch* is the mesh pitch in mm for a meshed pour (rounded to 6 dp to match
      v0.13's ``round(pitch, 6)`` keying), else ``None``;
    - *revision* (**required**) is an immutable, hashable token identifying the
      electrical-input state behind the graph — a board hash, a resolved-override
      fingerprint, or :func:`network_fingerprint` of the built network. It MUST
      change whenever the topology, any edge value, the terminal mapping, or the
      merge-alias resolution changes (S8.18) — ``network_fingerprint`` covers all
      of these. Omitting it or reusing a stale one would reuse a factorization
      built from different copper (or different endpoint resolution) and return a
      wrong resistance, so it has no default.

    Two analyses share one factorization only when all four components match.
    """
    if revision is None:
        raise ValueError(
            "effective_model_key requires a non-None revision token identifying "
            "the electrical inputs (S8.18); use network_fingerprint() if you have "
            "no cheaper immutable token"
        )
    model = choice.model if isinstance(choice, ModelChoice) else str(choice)
    pk = round(float(pitch), 6) if pitch is not None else None
    return (str(net_name), model, pk, revision)


class FactorizationCache:
    """Cache of :class:`FactorizedNetwork` keyed by effective model + revision.

    ``factorized(key, build)`` returns the cached factorization for *key*, or
    builds it on a miss by calling *build* (a zero-argument callable returning a
    :class:`~pathminer.core.network.ResistorNetwork`) and factoring it. The graph
    is built lazily — only on a miss — so a batch or what-if sweep that revisits
    the same effective model reuses both the construction and the factorization.
    ``hits`` / ``misses`` expose the reuse.

    *key* MUST encode the electrical-input revision (build it with
    :func:`effective_model_key`, whose required *revision* satisfies the S8.18
    validity contract above). A key that changes when, and only when, the inputs
    change gives correct reuse: unchanged inputs hit (``build`` is not called),
    changed inputs miss and rebuild. The cache trusts the key — it cannot inspect
    a network it did not build — so a key that fails to reflect an input change
    would serve a stale factorization; that responsibility lives in the key.
    """

    def __init__(
        self, *, backend: str = "auto", dense_limit: int = DENSE_NODE_LIMIT
    ) -> None:
        self.backend = backend
        self.dense_limit = dense_limit
        self._cache: Dict[Hashable, FactorizedNetwork] = {}
        self.hits = 0
        self.misses = 0

    def factorized(
        self, key: Hashable, build: Callable[[], Any]
    ) -> FactorizedNetwork:
        cached = self._cache.get(key)
        if cached is not None:
            self.hits += 1
            return cached
        self.misses += 1
        fn = FactorizedNetwork(
            build(), backend=self.backend, dense_limit=self.dense_limit
        )
        self._cache[key] = fn
        return fn

    def __contains__(self, key: Hashable) -> bool:
        return key in self._cache

    def __len__(self) -> int:
        return len(self._cache)

    def clear(self) -> None:
        self._cache.clear()


# ---------------------------------------------------------------------------
# Selection-reason metadata → canonical result (PWR-002 runner slice)
# ---------------------------------------------------------------------------


def _confidence_for(choice: Any) -> Confidence:
    """Model confidence from the selection: warnings lower it to LOW.

    A clean automatic choice (a strip-like ladder, a simple series chain) is
    MEDIUM; any retained warning (an escalated/unknown-geometry mesh, a complex
    pour, an override that kept a caveat) drops it to LOW. HIGH is reserved for
    field-solver-correlated results in later sessions.
    """
    if isinstance(choice, ModelChoice) and choice.warnings:
        return Confidence.LOW
    return Confidence.MEDIUM


def resistance_result(
    scenario: AnalysisScenario,
    run_id: str,
    choice: Any,
    pairs: Sequence[Tuple[Optional[PairRef], TwoTerminalResult]],
    *,
    confidence: Optional[Confidence] = None,
    verdict: Optional[Verdict] = None,
    extra_warnings: Sequence[str] = (),
) -> AnalysisResult:
    """Assemble the canonical :class:`AnalysisResult` for a resistance analysis.

    Carries the model-selection reason and warnings (PWR-002 "show the reason"),
    each pair's resistance as a metric in ohms (``units`` → ``"Ω"``), a per-pair
    ``breakdown`` with the solver backend and graph size, a
    :class:`~pathminer.models.result.SolverReport`, and a confidence label. The
    verdict defaults to ``PASS`` — a resistance-only analysis has no
    power/voltage failure concept in v0.13 (those verdicts are assigned by the
    later power sessions); ``PASS`` here means "computed without error". Pass
    *verdict* to override.

    ``scenario.analysis_type`` must be :data:`RESISTANCE_ANALYSIS_TYPE`
    (``AnalysisResult`` enforces ``analysis_type == scenario.analysis_type``).

    Raises ``ValueError`` when *pairs* is empty: a result with no solved pair
    cannot honestly claim ``PASS`` / ``converged=True`` for zero solves (Session
    13 repair, coordinator group 3).
    """
    pairs = list(pairs)
    if not pairs:
        raise ValueError(
            "resistance_result requires at least one solved pair; a zero-solve "
            "analysis must not be reported as PASS/converged (S7.5)"
        )
    metrics: Dict[str, float] = {}
    units: Dict[str, str] = {}
    breakdown: List[Dict[str, Any]] = []
    node_count = 0
    edge_count = 0
    backend: Optional[str] = None
    representative: Optional[float] = None

    for pair, res in pairs:
        label = f"R[{pair}]" if pair is not None else f"R[{res.source}>{res.sink}]"
        metrics[label] = res.resistance
        units[label] = "Ω"
        breakdown.append({
            "pair": str(pair) if pair is not None else f"{res.source}>{res.sink}",
            "resistance_ohm": res.resistance,
            "backend": res.backend,
            "node_count": res.node_count,
            "edge_count": res.edge_count,
        })
        node_count = max(node_count, res.node_count)
        edge_count = max(edge_count, res.edge_count)
        backend = res.backend
        if representative is None:
            representative = res.resistance

    solver = SolverReport(
        backend=backend,
        node_count=node_count or None,
        edge_count=edge_count or None,
        converged=True,
    )

    if isinstance(choice, ModelChoice):
        assumptions: Tuple[str, ...] = (f"model {choice.model}: {choice.reason}",)
        warnings: Tuple[str, ...] = tuple(choice.warnings)
    else:
        assumptions = ()
        warnings = ()
    warnings = warnings + tuple(extra_warnings)

    return AnalysisResult(
        run_id=run_id,
        analysis_type=RESISTANCE_ANALYSIS_TYPE,
        scenario=scenario,
        verdict=verdict if verdict is not None else Verdict((ReasonCode.PASS,)),
        metrics=metrics,
        units=units,
        breakdown=tuple(breakdown),
        representative_ohms=representative,
        assumptions=assumptions,
        warnings=warnings,
        confidence=confidence if confidence is not None else _confidence_for(choice),
        solver=solver,
    )


def make_resistance_analysis(
    build_network: Callable[[], Any],
    pairs: Sequence[PairRef],
    choice: Any,
    *,
    cache: Optional[FactorizationCache] = None,
    cache_key: Optional[Hashable] = None,
    backend: str = "auto",
    run_id: Optional[str] = None,
    confidence: Optional[Confidence] = None,
) -> Callable[[AnalysisScenario, Any], AnalysisResult]:
    """Build a runner *analysis function* that factors once and solves each pair.

    The returned callable has the runner's ``work(scenario, progress)`` shape
    (see :class:`pathminer.analysis.runner.AnalysisRunner`). When run it:

    1. builds and factors the net once — through *cache* (keyed by *cache_key*,
       an :func:`effective_model_key`) when one is given, so repeated runs reuse
       the factorization — otherwise directly via :class:`FactorizedNetwork`;
    2. back-solves every pair, checking the progress/cancellation contract at
       each pair so a long batch is cancellable;
    3. returns a :func:`resistance_result` carrying the selection reason.

    *build_network* is a zero-argument callable returning a
    :class:`~pathminer.core.network.ResistorNetwork`. *pairs* are the terminal
    pairs to solve; their names are resolved through the network's ``terminals``.

    Raises ``ValueError`` when *pairs* is empty (an analysis with nothing to
    solve is rejected, never reported as a solved PASS — Session 13 repair,
    coordinator group 3), or when a *cache* is given without a *cache_key* (a
    cache needs a key that encodes the electrical-input revision; see
    :func:`effective_model_key` and the S8.18 validity contract).
    """
    pairs = tuple(pairs)
    if not pairs:
        raise ValueError(
            "make_resistance_analysis requires at least one terminal pair to "
            "solve; refusing to build a zero-solve analysis"
        )
    if cache is not None and cache_key is None:
        raise ValueError(
            "a FactorizationCache requires a cache_key that encodes the "
            "electrical-input revision (build it with effective_model_key)"
        )

    def work(scenario: AnalysisScenario, progress: Any) -> AnalysisResult:
        model_name = choice.model if isinstance(choice, ModelChoice) else str(choice)
        progress.update(0.05, f"selecting model: {model_name}")
        if cache is not None and cache_key is not None:
            fn = cache.factorized(cache_key, build_network)
        else:
            fn = FactorizedNetwork(build_network(), backend=backend)
        progress.update(0.2, f"graph built ({fn.name or 'net'})")

        solved: List[Tuple[Optional[PairRef], TwoTerminalResult]] = []
        total = max(len(pairs), 1)
        for i, pair in enumerate(pairs, start=1):
            progress.raise_if_cancelled()
            src = fn.terminals.get(pair.source, pair.source)
            dst = fn.terminals.get(pair.sink, pair.sink)
            res = fn.resistance(src, dst)
            solved.append((pair, res))
            progress.update(0.2 + 0.8 * i / total, f"solved {pair}")

        rid = run_id or uuid.uuid4().hex
        return resistance_result(scenario, rid, choice, solved, confidence=confidence)

    return work
