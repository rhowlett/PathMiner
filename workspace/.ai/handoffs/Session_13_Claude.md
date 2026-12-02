# Session 13 — AI Handoff

- Status: READY_FOR_REVIEW (repair round 2 applied)
- AI / model / speed / effort: Claude / claude-opus-4-8 / not-applicable / extra
- Branch / worktree: `ai/session-13-claude-headless-runner`
- Base commit: `26cef13dc54f7a343b0e0e261b8e91fc665bb4fb` (unchanged)
- Final commit: `53edabd7c32a7487c59771c8961bddfd2e8e0fe3`
- Patch or commit checksum: n/a (commits on the session branch: impl `a2c90ee`, handoffs `4189842`, repair r1 `221d0e6`, handoffs r1 `e66ac61`, repair r2 `53edabd`, then this handoff update)

## Objective

GUI-independent orchestration with cancellable jobs, graph/factorization reuse,
and model-selection metadata. Deliverables: headless analysis service,
factorization cache keyed by effective model, progress/cancellation contract,
selection-reason metadata.

## Repair round 2 (coordinator REPAIRS REQUIRED) — two remaining gaps closed

Groups 1 (job lifecycle) and 3 (empty analysis) were accepted at round 1 and are
preserved unchanged. Both round-2 gaps are in `resistance.py`; failing-first
regressions (including a runner-level cached analysis) were written for each.

1. **Cache identity did not cover all resolution state.** `network_fingerprint`
   hashed only edges, so two networks with identical topology but different
   **terminal mappings** or different **merge-alias resolution** collided on one
   cache key and could reuse a stale analysis. Fix: the fingerprint now digests
   edges **+ terminal name→canonical mappings + non-identity aliases**
   (`_identity_digest`). Reuse for *truly* unchanged inputs is retained (identity
   aliases are excluded, so a merge-free network still matches its raw edge-list
   fingerprint). Reproductions (terminals variant; alias variant expecting 3Ω/2Ω)
   now key distinctly.
2. **Snapshot dropped valid merge-only aliases.** `FactorizedNetwork` captured
   canonicalization only from edge endpoints and terminals, so an alias created
   by `merge(...)` that appears in neither raised `ValueError` on lookup while
   `network.two_terminal(...)` resolved it. Fix: `_canonical_snapshot` walks the
   union-find (`network._parent`, read defensively via `getattr`) plus edges and
   terminals, capturing **every** construction-time alias — merge-only, chained,
   and stable after later source merges.

Private `_parent` read is the only in-scope way to capture merge-only aliases
(no public accessor); documented with a getattr fallback and a recommendation to
add a public canonical-map API. No core files or schemas touched.

## Repair round 1 (coordinator REPAIRS REQUIRED) — all three groups addressed

Failing regression tests were written first for each defect (each reproduced on
the pre-repair code), then the fix applied.

1. **Cache validity + snapshot coherence** (`resistance.py`).
   - `effective_model_key(..., *, revision, pitch=None)` — **`revision` is now a
     required** immutable electrical-input token folded into the key (4-tuple
     `(net, model, pitch, revision)`); `None` raises. Reuse is valid only when
     topology AND edge values are unchanged (S8.18). `network_fingerprint(net)`
     derives a revision from a built network. Reuse for unchanged inputs is
     preserved — caching is not disabled.
   - `FactorizedNetwork` is now a coherent **immutable snapshot**: it snapshots
     the equipotential canonicalization at construction instead of holding a live
     `network.canonical`, so a later `source.merge(...)` can no longer mix
     snapshot edges with new node identity. Exposes `.fingerprint`.
2. **Job lifecycle** (`jobs.py`).
   - Observer callbacks are isolated (`Job.observer_errors`) and run outside the
     state lock, so a raising observer never strands a job in RUNNING.
   - The `PENDING → RUNNING` claim is **atomic** under the lock, so two concurrent
     `run()` callers execute the work at most once (loser raises `JobError`).
3. **Empty analysis** (`resistance.py`).
   - `resistance_result` and `make_resistance_analysis` reject empty `pairs` with
     a named `ValueError` instead of reporting PASS/`converged=True` for zero
     solves.

Also corrected the handoff test counts (prior `36+21+17` was inconsistent),
kept PWR-002 as a contribution (not closed), and added an explicit non-claim on
DATA-010 cross-machine reproduction.

## Punch-list status

| ID | Role | Status | Evidence |
|---|---|---|---|
| ARCH-007 | closure owner | verified | Factor once per component (dense LU / SciPy splu / CG fallback), back-solve each pair. Benchmark: 630 pairs on a 36-node net — 233.1 ms per-pair vs 18.6 ms factorized (**12.6×**), `factor_count=1`, `reuse_count=629`, max rel err **3.85e-15**. `tests/test_factorization_reuse.py` (41) covers factor-once/reuse, one `_build_factor` per component, parity across series/parallel/bridge/ladder/grid and dense/scipy/cg, the immutable-snapshot repair, **and** round-2 cache-identity (terminals + alias resolution) and merge-only/chained-alias snapshot coverage. `verified` not `closed` — coordinator closes. |
| PWR-002 | contributor (runner slice) | implemented | Runner result carries the `ModelChoice` reason + warnings (assumptions/warnings), confidence→LOW on a warned model. PWR-002 stays **open** (closes Session 21; GUI reason/override Sessions 18–19). Selection policy unchanged. |

## Changes

- Files added: `pathminer/analysis/resistance.py`, `pathminer/analysis/runner.py`,
  `pathminer/analysis/jobs.py`, `tests/test_factorization_reuse.py`,
  `tests/test_runner.py`, `tests/test_jobs.py`
- Files modified: none (repair rounds 1–2 edited the added files in place)
- Files removed: none
- Public APIs changed (all additive, new modules):
  - `analysis.resistance`: `RESISTANCE_ANALYSIS_TYPE`, `FactorizedNetwork`
    (`.resistance`, `.solve_pairs`, `.fingerprint` = full identity digest, counters),
    `network_fingerprint` (round 2: digests edges **+ terminals + non-identity
    aliases**, not edges alone), `FactorizationCache`,
    `effective_model_key(net, choice, *, revision, pitch=None)` (revision required;
    4-tuple), `PairResistance`, `resistance_result` (rejects empty),
    `make_resistance_analysis` (rejects empty / cache without key).
  - `analysis.jobs`: `JobCancelled`, `Cancellation`, `Progress`, `Job`
    (`.observer_errors`, atomic claim, isolated observers), `Work`, `ProgressObserver`.
  - `analysis.runner`: `RunnerError`, `AnalysisRunner`.
- Schemas/migrations changed: none
- Compatibility consequences: additive only; no existing/integrated API, schema,
  default, unit, tolerance, or numerical behavior changed. Repair round 1's
  signature change (`effective_model_key` revision) affects only Session-13-owned
  APIs not yet consumed by an integrated session. `FactorizedNetwork` reuses
  `core.solver._prepare` for exact parity; **no core files modified**.

## Verification

| Command | Exit | Result/counts | Runtime | Notes |
|---|---:|---|---:|---|
| `python3 -m pytest -q tests/test_runner.py tests/test_factorization_reuse.py tests/test_jobs.py` | 0 | 84 passed (fact 41, jobs 21, runner 22) | ~0.4s | required command; 2 scipy-only tests ran |
| `python3 -m pytest -q` | 0 | 1057 passed, 1 warning | ~14.4s | baseline 973; +84; 0 regressions. Warning = pre-existing zipfile dup-name in test_bundle.py |
| `python3 tools/pcb_trace_resistance.py --selftest` | 0 | 118/118 checks passed | — | v0.13 numerical behavior preserved |

## Decisions and assumptions

- Per-component lazy factorization via `core.solver._prepare` → exact validation,
  ordering, and error parity with the per-pair solver (parity measured 3.85e-15).
- Dense factorization = pure-Python LU (ADR-003 path keeps reuse without NumPy),
  same `singular network matrix` error as `solve_dense`; sparse = SciPy `splu`;
  CG caches the component edge list but re-solves each pair (documented fallback).
- Cache validity (S8.18): key carries a required immutable `revision`; the cache
  trusts the key (it cannot inspect a network it did not build), so the revision
  is mandatory. `network_fingerprint` is the fallback revision source, and (round
  2) now digests edges + terminal mappings + non-identity aliases so a change in
  endpoint resolution — not just topology — produces a distinct key.
- Snapshot coherence: `FactorizedNetwork` snapshots canonicalization at
  construction; source mutation cannot change its answers. Round 2: the snapshot
  walks the full union-find so merge-only and chained aliases (absent from edges
  and terminals) resolve exactly as `network.two_terminal` would at build time.
- Job: atomic PENDING→RUNNING claim (one work execution under contention);
  observers isolated and outside the lock.
- Empty analysis rejected with a named error; non-empty result still `converged=True`.
- Runner generic over `work(scenario, progress)`; board/report wiring is later.
- Verdict default PASS = "computed"; confidence LOW when selection warned.
- Assumes downstream can produce an immutable per-net input revision; SciPy/NumPy
  optional; `_prepare` stays the dispatcher's helper.

## Deviations, known failures, or incomplete work

- ARCH-007 punch status `verified`, not `closed` — coordinator closes at integration.
- Repair round 1 changed a Session-13-owned signature (`effective_model_key`
  revision) — acceptable as the fix for the S8.18 defect; no integrated consumer yet.
- No `documents/change_log.md`/docs edits (outside owned scope).
- Round 2 reads `ResistorNetwork._parent` (private union-find) to capture
  merge-only aliases — no public canonical-map accessor exists. Guarded with
  `getattr(..., {})`; recommend the `core.network` owner add a public API.
- CG fallback reuses only the edge list, not a factorization (not reachable here).
- **No DATA-010 claim:** this generic runner does not demonstrate Session 12's
  cross-machine bundle reproduction; that is unrelated and not asserted.

## Impact on dependent sessions

- **Session 15 (CLI):** `AnalysisRunner.run(scenario) -> JobState` is the headless
  entry; map `JobStatus` to exit codes.
- **Session 18 (Analysis config):** build the real `build_network`; key the
  `FactorizationCache` with `effective_model_key(net, choice,
  revision=<board/override fingerprint or network_fingerprint(net)>, pitch=pitch)`.
  The required `revision` is the S8.18 reuse guard — it must change when topology,
  any edge value, the terminal mapping, **or** merge-alias resolution changes.
  Prefer `network_fingerprint(net)` (round 2: it now covers all four) over an
  edges-only token, or combine a board hash with it.
- **Session 21 (Resistance v1 / PWR-002 closure):** selection reason/warnings now
  reach `AnalysisResult`; wire the GUI reason/override and close PWR-002.
- **`core.solver` owning session:** consider promoting `_prepare` to public or
  adding a factor/back-solve API; `FactorizedNetwork` would adopt it unchanged.
- No breaking changes to any integrated API or schema.

## Recommended next action

Coordinator integration review of repair round 2. 6 added files, 1057 passing
tests (baseline 973, +84, 0 regressions), legacy selftest 118/118, ARCH-007
Done-when demonstrated. Round-2 gaps (cache identity over terminals + alias
resolution; merge-only/chained-alias snapshot) fixed with failing-first
regressions including a runner-level cached analysis; rounds-1 fixes (job
lifecycle, empty analysis) preserved. Do not mark INTEGRATED — coordinator only.
