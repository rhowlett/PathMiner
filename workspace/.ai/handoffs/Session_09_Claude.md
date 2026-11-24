# Session 09 — Shared domain contracts (ARCH-005)

- **AI / model / effort:** Claude / Opus-4.8 (initial, `09ad206`) and Opus-5.5 (repair round 1, `b32ef84`) / high. The model change needs logging as a substitution; see Deviations.
- **Branch:** `ai/session-09-claude-domain-contracts`
- **Base commit:** `bd1bfc88be6596a6511469cc7384716ae458eb44` (kept unchanged). This was the branch HEAD at start. The ledger `base_commit` is `792c180`; the only difference is one metadata-only `SESSION_STATUS.csv` commit that integrated Session 08 and assigned Session 09.
- **Commits:** `09ad206` initial implementation, `0e4a1ba` initial handoff. After review: `b32ef846b1b6745218bad537578c1bbfcd82df8a` repair round 1 (= `final_commit`), then a separate commit with these handoffs.
- **Status:** `READY_FOR_REVIEW`

## Objective

Define the immutable shared contracts used by storage, headless analysis, the
CLI, reports, and the UI (punch item ARCH-005). Deliverables: `ProjectContext`,
`SelectionModel`, `AnalysisProfile`, `AnalysisScenario`, `AnalysisResult`,
`Verdict`, `JobState`; invariants that don't depend on any serialization
format; contract tests.

## Repair round 1: coordinator review of `0e4a1ba` (CHANGES REQUESTED)

| # | Request | Resolution |
|---|---|---|
| 1 | Shared snapshots must be truly immutable | Every container field is copied and frozen in `__post_init__`: lists and tuples become `tuple`, mappings become `FrozenMap`, sets become `frozenset`, all recursively. `FrozenMap` is an immutable, hashable mapping built from a **private copy** of the input, not a read-only view of the caller's dict. Nested values must be scalars, enums, frozen contracts, sequences, sets, or string-keyed mappings; anything else (arrays, mutable dataclasses, plain objects) raises the module's named error. A bare `str` where a sequence is expected also raises. This covers selection globs, nets, explicit pairs, pair overrides, thresholds, scenario overrides, `EffectiveValue.value`, and result metrics, margins, units, breakdown, maps and effective inputs. Tests check two things: changing a caller-owned list or dict after construction does not reach the contract, and writing through the published object raises `TypeError`. |
| 2 | Keep existing selection semantics; give per-pair overrides and legacy options explicit homes | New `OperatingOverride` (`voltage_v`, `current_a`, `zone_model`, `mesh_pitch_mm`; `None` means not overridden) lives in `NetSelection.pair_overrides`, keyed by the exact `"A>B"` text. `override_for()` copies v0.13's lookup: forward key first, then the reversed key. `AnalysisProfile` gains `fabrication` (`FabricationSettings`), `report` (`ReportSections`), `default_pair_rule` and `max_pairs_warn`. The full mapping table is in ADR-002 §2 and the module docstrings. The `0e4a1ba` docstring wrongly said net and pair overrides already lived in `SelectionModel`; that is now corrected and true. Test `test_canonical_selection_file_settings_are_representable` loads the canonical `net_selection_PACK.json` into the contracts, reads every `select`/`ignore`/`options`/`nets` value back unchanged, and checks the distinct currents (2 / 8 / 0.0001 A), voltages, the per-pair mesh zone model and pitch, fabrication settings and report sections. The JSON migration itself stays in Session 10. |
| 3 | Complete the `AnalysisResult` payload | Added `margins` (analysis-specific), `units`, `effective_inputs` (`EffectiveInput`: name + `EffectiveValue`, scoped to the run, a net, or a pair), `tool_hash` and `schema_hash`, plus an `effective()` lookup. Each §7.5 bullet now maps to a named field (docstring and ADR-002 §3). The old docstring referred to a `margins` field that didn't exist; it does now. |
| 4 | Strengthen invariants | `Verdict.reasons` is converted to a tuple, must be non-empty with no repeats, and `PASS` must stand alone. `Verdict([PASS]).passed` is now `True`. `AnalysisResult.analysis_type` must equal its scenario's. A `SUCCEEDED` job's `result.scenario` must equal the job's scenario. `ALLOWED_TRANSITIONS` is enforced: `RUNNING → PENDING` and `PENDING → SUCCEEDED` are rejected. Physical inputs must be finite real numbers (bool, str, NaN and ±inf are rejected) within their domain bounds. Graph counts must be non-negative `int` (2.5, 2.0 and `True` are rejected). |

**Semantics deliberately loosened (they rejected valid v0.13 files).**
`0e4a1ba` rejected three things that `pcb_net_selection.schema.json` accepts
and v0.13 `analyse_net` handles:

- `from-source` without a `source`: v0.13 uses the first terminal.
- `explicit` with an empty list: v0.13 selects no pairs.
- `source` or `explicit_pairs` set under a different rule: v0.13 ignores them.

Rejecting these breaks plan M2 ("import v0.13 net-selection JSON without loss"),
so all three are now accepted and the tests were rewritten. `NetSelection.pairs`
defaults to `None` (inherit the profile's `default_pair_rule`) instead of `ALL`,
matching v0.13's `over.get("pairs", opts["pairs"])`.

## What was built (cumulative)

| File | Contracts |
|---|---|
| `pathminer/models/project.py` | `ProjectContext` (+ `ProjectContextError`) |
| `pathminer/models/selection.py` | `SelectionModel`, `NetSelection`, `OperatingOverride`, `PairRef`, `PairRule`, `ZoneModel`, shared `FrozenMap` / `freeze` helpers (+ `SelectionError`) |
| `pathminer/models/scenario.py` | `AnalysisProfile`, `AnalysisScenario`, `FabricationSettings`, `ReportSections`, `HoleConvention`, `LengthConvention`, `OverrideLevel`, `EffectiveValue` (+ `ScenarioError`) |
| `pathminer/models/result.py` | `AnalysisResult`, `Verdict`, `ReasonCode`, `Confidence`, `SolverReport`, `EffectiveInput` (+ `ResultError`) |
| `pathminer/models/job.py` | `JobState`, `JobStatus`, `ALLOWED_TRANSITIONS` (+ `JobError`) |
| `tests/test_domain_contracts.py` | 171 contract tests (60 initial, 111 from repair round 1) |
| `documents/adr/ADR-002.md` | API-shape decision record, with selection mapping, result payload and lifecycle sections |

The modules still import only the standard library and their sibling contracts.
The AST guard still passes: no JSON, schema or file I/O. The shared freeze
helpers live in `selection.py` because it is the lowest-level owned module and
no new module is in this session's scope.

## Where each override level lives

| Level | Location |
|---|---|
| `SCHEMA_DEFAULT` / `PROJECT_DEFAULT` | Schema and storage layers (Sessions 10–11); not stored in the contracts |
| `PROFILE` | `AnalysisProfile` (v0.13 `options`) |
| `NET_OVERRIDE` | `NetSelection.pairs` / `source` / `explicit_pairs` |
| `PAIR_OVERRIDE` | `NetSelection.pair_overrides` → `OperatingOverride` |
| `RUN_OVERRIDE` | `AnalysisScenario.overrides` |

## Contradictions and deviations logged

- **ARCH-005 is `implemented`, not `closed`, even though this session is its named closure owner.** Its exact Done-when is *"UI tabs exchange these objects rather than copying widget state."* No UI tabs exist yet: `pathminer/ui/` is a stub, and the UI comes in Sessions 16–19. Recommend closing it at the first UI session that exchanges these objects.
- **The top-level convenience API is deferred.** Re-exporting from `pathminer/models/__init__.py` means editing a reserved export hub, which only an integration session may do.
- **There is no net-level operating override.** v0.13 can't set current, voltage or zone per net, so `NET_OVERRIDE` covers only selection rules. A net-level operating slot would need a schema change, so none was invented; it is flagged for Session 10.
- **Model substitution.** Repair round 1 was run by Opus-5.5; the session was assigned to Opus-4.8. The coordinator should record this under Rules §10.

## Tests

| Command | Exit | Result | Runtime |
|---|---|---|---|
| `python -m pytest tests/test_domain_contracts.py` (Python 3.12.13 scratch venv: pytest 8.4.2, numpy, scipy, PySide6) | 0 | 171 passed | 0.07s |
| `python -m pytest` (same venv) | 0 | **642 passed**, 0 failed, 0 errors; base `bd1bfc8` in the same venv gives 471 passed | 3.8s |
| `python tools/pcb_trace_resistance.py --selftest` (same venv) | 0 | 118/118 checks passed | — |
| `python3 -m pytest --continue-on-collection-errors` (system Python 3.9.6) | 1 | 522 passed, 2 collection errors in `test_kicad_sexpr.py` and `test_stackup.py`. Both come from the pytest `classmethod`-fixture problem on Python 3.9; the cause is the environment, the errors exist at base, and the files are untouched here. | 6.15s |

**Environment note.** The Python 3.12 + pytest interpreter used by earlier
sessions is no longer installed on this machine, so I built a scratch venv.
Before PySide6 was installed, head and base produced **identical** failure and
error sets, under both pytest 9.2.0 (48 fixture errors + 2 failures) and pytest
8.4.2 (7 errors + 2 failures from `test_compatibility` selftests that need
PySide6). This session introduced no new failures.

## Dependent-session impact

- **Session 10:** bind these contracts to versioned schemas. Implement the v0.13 selection migration following the ADR-002 §2 table. Persist `_meta` and `_available_nets` in the storage envelope. Serialize `AnalysisResult`, including `effective_inputs`, `margins` and `units`. Decide whether to add a net-level operating override to the schema.
- **Session 11:** persist `ProjectContext` and `.pathminer/` discovery, run IDs, provenance and atomic writes.
- **Session 13:** drive `JobState.advance()` within `ALLOWED_TRANSITIONS`; record `effective_inputs` for each run, net and pair scope.
- **Session 14:** render `AnalysisResult` and `Verdict` (reports consume immutable results, ADR-008).
- **Sessions 16–19:** exchange these objects between UI tabs. ARCH-005's Done-when can be demonstrated there, so close it there.
- **Session 25:** may extend `ReasonCode`.

## Recommended next action

Coordinator re-review of repair round 1 (`b32ef846`) and this handoff. On
approval, integrate and open Session 10, carrying ARCH-005 as
implemented-not-closed.
