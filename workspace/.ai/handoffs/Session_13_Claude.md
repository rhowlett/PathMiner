# Session 13 — AI Handoff

- Status: READY_FOR_REVIEW
- AI / model / speed / effort: Claude / claude-opus-4-8 / not-applicable / extra
- Branch / worktree: `ai/session-13-claude-headless-runner`
- Base commit: `26cef13dc54f7a343b0e0e261b8e91fc665bb4fb`
- Final commit: `a2c90ee75a99080abf37920d8a0d19e7b92feda1`
- Patch or commit checksum: n/a (two local commits on the session branch: implementation `a2c90ee`, then this handoff)

## Objective

Build GUI-independent orchestration with cancellable jobs, graph/factorization
reuse, and model-selection metadata. Deliverables: headless analysis service,
factorization cache keyed by effective model, progress/cancellation contract,
selection-reason metadata.

## Implementation note (written before coding)

The Session 09 contracts already laid out the shape: `models.job.JobState` is the
pure immutable job snapshot ("execution and scheduling belong to the
analysis/CLI layers"); `models.result.AnalysisResult` is the canonical result;
`core.network.ResistorNetwork`/`TwoTerminalResult` the network and solve;
`analysis.model_selection.ModelChoice` (Session 07) the explainable selection.
Session 13 therefore composes rather than re-implements:

- **ARCH-007** is purely a *reuse* improvement. v0.13's `analyse_net` already
  built one graph per `(zone_model, pitch)` but re-ran a full `network_resistance`
  solve per pair. `FactorizedNetwork` factors each connected component **once**
  and back-solves each pair cheaply. Effective resistance is ground-independent,
  so one factorization against a fixed ground answers every pair.
- **Numerical fidelity** comes from reusing `core.solver._prepare` for component
  restriction, validation, and `sorted(component, key=str)` node ordering, so the
  factorized answer and every error match the per-pair dispatcher.

## Punch-list status

| ID | Role | Status | Evidence |
|---|---|---|---|
| ARCH-007 | closure owner | verified | Factor once per component (dense LU / SciPy splu / CG fallback), back-solve each pair. Benchmark: 630 pairs on a 36-node net — per-pair 233.1 ms vs factorized 18.6 ms (**12.6×**), `factor_count=1`, `reuse_count=629`, max rel err **3.85e-15**. `tests/test_factorization_reuse.py` (36 tests) asserts factor-once/reuse, one `_build_factor` per component (monkeypatched), and parity with `core.solver.two_terminal_resistance` across series/parallel/bridge/ladder/grid and dense/scipy/cg. Left `verified` (not `closed`) — only the coordinator closes. |
| PWR-002 | contributor (runner slice) | implemented | `resistance_result`/`make_resistance_analysis` carry the `ModelChoice` reason + retained warnings into the runner's `AnalysisResult` (assumptions/warnings) and drop confidence to LOW on a warned model. PWR-002 stays **open** (closure in Session 21; GUI reason/override in Sessions 18–19). Selection policy itself unchanged. |

## Changes

- Files added: `pathminer/analysis/resistance.py`, `pathminer/analysis/runner.py`,
  `pathminer/analysis/jobs.py`, `tests/test_factorization_reuse.py`,
  `tests/test_runner.py`, `tests/test_jobs.py`
- Files modified: none
- Files removed: none
- Public APIs changed (all additive, new modules):
  - `analysis.resistance`: `RESISTANCE_ANALYSIS_TYPE`, `FactorizedNetwork`
    (`.resistance`, `.solve_pairs`, `factor_count`/`solve_count`/`reuse_count`),
    `FactorizationCache` (`.factorized`, `hits`/`misses`), `effective_model_key`,
    `PairResistance`, `resistance_result`, `make_resistance_analysis`.
  - `analysis.jobs`: `JobCancelled`, `Cancellation`, `Progress`, `Job`, `Work`,
    `ProgressObserver`.
  - `analysis.runner`: `RunnerError`, `AnalysisRunner` (`register`/`unregister`/
    `registered`/`analysis_for`/`create_job`/`run`).
- Schemas/migrations changed: none
- Compatibility consequences: additive only; no existing API/schema/default/unit/
  tolerance/numerical behavior changed. `FactorizedNetwork` reuses
  `core.solver._prepare` (a `_`-prefixed helper) for exact parity; **no core files
  modified** (out of scope).

## Verification

| Command | Exit | Result/counts | Runtime | Notes |
|---|---:|---|---:|---|
| `python3 -m pytest -q tests/test_runner.py tests/test_factorization_reuse.py tests/test_jobs.py` | 0 | 57 passed (fact 36, jobs 21, runner 17) | ~0.4s | required command; 2 scipy-only tests ran (scipy present) |
| `python3 -m pytest -q` | 0 | 1030 passed, 1 warning | ~12.9s | baseline 973; +57; 0 regressions. Warning = pre-existing zipfile dup-name in test_bundle.py |
| `python3 tools/pcb_trace_resistance.py --selftest` | 0 | 118/118 checks passed | — | v0.13 numerical behavior preserved |

## Decisions and assumptions

- Per-component lazy factorization via `core.solver._prepare` → exact validation,
  ordering, and error parity with the per-pair solver (parity measured 3.85e-15).
- Dense factorization = pure-Python LU with partial pivoting (ADR-003 path keeps
  factorization reuse with no NumPy); raises the same `singular network matrix`
  message as `solve_dense`. Sparse regime = SciPy `splu`; CG has no reusable
  factor (edge list cached, each pair re-solves — documented fallback).
- Runner is generic over `work(scenario, progress) -> AnalysisResult`; the real
  board→result wiring belongs to Sessions 14/18/20.
- `Job` advances by producing **new** `JobState` snapshots (never mutating),
  enforcing `ALLOWED_TRANSITIONS` via `JobState.advance`.
- Cancellation is cooperative + thread-safe; cancel-before-start → CANCELLED
  without running; cancel observed before commit wins over success.
- `resistance_result` default verdict PASS = "computed without error" (resistance
  analysis has no power/voltage verdict in v0.13; overridable). Confidence MEDIUM,
  LOW when the selection carried a warning.
- Assumes `core.solver._prepare` stays the dispatcher's validation/ordering helper;
  SciPy/NumPy remain optional accelerators.

## Deviations, known failures, or incomplete work

- ARCH-007 punch status `verified` (Done-when demonstrated), not `closed` —
  coordinator closes at integration.
- No `documents/change_log.md`/docs edits: outside this session's owned write scope.
- CG fallback reuses only the component edge list, not a factorization (not
  reachable here — scipy installed). `FactorizedNetwork` reports the factored
  component's node/edge counts (differs from whole-graph counts only with islands).

## Impact on dependent sessions

- **Session 15 (CLI):** `AnalysisRunner.run(scenario) -> JobState` is the headless
  entry; map `JobStatus` to exit codes. `make_resistance_analysis` builds the
  registered resistance analysis.
- **Session 18 (Analysis config/path unification):** build the real
  `build_network` from BoardSource + builders + resolved overrides; key the
  `FactorizationCache` with `effective_model_key(net, choice, pitch)` for
  per-(net, model, pitch) reuse across what-if sweeps; register on `AnalysisRunner`.
- **Session 21 (Resistance v1 / PWR-002 closure):** selection reason/warnings now
  reach `AnalysisResult`; wire the GUI reason/override and close PWR-002; revisit
  resistance verdict semantics when power verdicts land.
- **`core.solver` owning session:** consider promoting `_prepare` to public or
  adding a factor/back-solve API; `FactorizedNetwork` would adopt it unchanged.
- No breaking changes to any existing API or schema.

## Recommended next action

Coordinator integration review. 6 added files, 1030 passing tests (baseline 973,
+57, 0 regressions), legacy selftest 118/118, ARCH-007 Done-when demonstrated.
Optional paired-model read-only review of the factorization math and cancellation
semantics. Do not mark INTEGRATED — coordinator only.
