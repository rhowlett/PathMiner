# Session 09 — Shared domain contracts (ARCH-005)

- **AI / model / effort:** Claude / Opus-4.8 / high
- **Branch:** `ai/session-09-claude-domain-contracts`
- **Base commit:** `bd1bfc88be6596a6511469cc7384716ae458eb44` (branch HEAD at start; ledger `base_commit` is `792c180`, the delta being one metadata-only `SESSION_STATUS.csv` integrate/assign commit — the known benign quirk)
- **Implementation commit:** `09ad206`
- **Status:** `READY_FOR_REVIEW`

## Objective

Define the immutable/shared contracts used by storage, headless analysis, CLI,
reports, and UI (punch item ARCH-005). Deliverables: `ProjectContext`,
`SelectionModel`, `AnalysisProfile`, `AnalysisScenario`, `AnalysisResult`,
`Verdict`, `JobState`; serialization-neutral invariants; contract tests.

## Implementation note (pre-coding)

The seven contracts were mapped to the five owned module files and grouped by
cohesion: `scenario.py` holds `AnalysisProfile`+`AnalysisScenario`, `result.py`
holds `AnalysisResult`+`Verdict`, and each supporting enum/record sits beside
the contract that uses it. Field names and enumerations were taken from the
higher-priority sources: the validated `schema/pcb_net_selection.schema.json`
(selection shape) and specification S7.4/S7.5/S8.11 (profile/scenario, result,
verdict reason codes). No physics or threshold value is re-implemented — the
contracts carry neutral values/mappings only.

## What was built

| File | Contracts |
|---|---|
| `pathminer/models/project.py` | `ProjectContext` (+ `ProjectContextError`) |
| `pathminer/models/selection.py` | `SelectionModel`, `NetSelection`, `PairRef`, `PairRule` (+ `SelectionError`) |
| `pathminer/models/scenario.py` | `AnalysisProfile`, `AnalysisScenario`, `OverrideLevel`, `EffectiveValue` (+ `ScenarioError`) |
| `pathminer/models/result.py` | `AnalysisResult`, `Verdict`, `ReasonCode`, `Confidence`, `SolverReport` (+ `ResultError`) |
| `pathminer/models/job.py` | `JobState`, `JobStatus` (+ `JobError`) |
| `tests/test_domain_contracts.py` | 60 contract tests |
| `documents/adr/ADR-002.md` | API-shape decision record |

Each contract is a `@dataclass(frozen=True)` with `__post_init__` invariants and
a module-specific named error. The modules import only the standard library and
their sibling contracts — no JSON/schema/file I/O.

## Key design decisions

- **Serialization-neutral** by construction; a per-module AST test asserts none
  of the five modules import a serialization/I/O library. Schema/storage binding
  is Session 10/11 (ADR-004/005).
- **Immutable** value objects so GUI/CLI/runner share one instance without
  aliasing; `JobState.advance()` returns a new validated snapshot.
- **`SelectionModel`** mirrors `pcb_net_selection.schema.json` field-for-field
  (`select`/`ignore` globs, per-net `pairs`/`source`/`explicit_pairs`); `PairRule`
  values are the exact schema tokens, so a v0.13 selection maps on without loss.
- **`Verdict`** uses the S8.11 reason codes (`PASS` exclusive; failures ordered
  cause-first) as an extensible enum.
- **`OverrideLevel`** is an ascending `IntEnum` (S7.4 precedence); `EffectiveValue`
  tags a resolved value with the level that supplied it, giving results the
  override-source provenance S7.4 requires.
- **`__init__.py` untouched** — export hubs are reserved for integration
  sessions; consumers import submodule paths for now (see Deviations).

## Contradiction / deviation logged

- **ARCH-005 status = `implemented`, not `closed`, though this session is its
  named closure owner.** Its exact **Done-when** is *"UI tabs exchange these
  objects rather than copying widget state."* No UI tabs exist yet
  (`pathminer/ui/` is a stub; UI is Sessions 16–19). Per Session Execution Rules
  (no closure without evidence for the exact Done-when), this cannot be closed
  here. Recommend closure at the first UI session that exchanges these objects.
- **Top-level convenience API deferred.** ADR-002's "stable top-level convenience
  API" half (a `pathminer.models` re-export facade) requires editing the reserved
  `__init__.py` export hub, which only an integration session may do. This session
  lands the authoritative submodule dataclasses; the facade is deferred.

## Tests

| Command | Exit | Result | Runtime |
|---|---|---|---|
| `python3 -m pytest -q tests/test_domain_contracts.py` | 0 | 60 passed | 0.06s |
| `python3 -m pytest` | 0 | 531 passed (was 471 pre-change; +60) | 4.16s |

No regressions. The import-boundary guard (`tests/test_import_boundaries.py`)
stays green for the new `models/` modules. Tests cover positive construction,
boundary conditions, invariant failures, and two regression guards
(serialization-neutrality, immutability).

## Dependent-session impact

- **Session 10** — bind these contracts to versioned draft-07 schemas; generate
  defaults from schema; round-trip `SelectionModel` ↔ selection JSON; serialize
  `AnalysisResult` (ADR-007).
- **Session 11** — persist `ProjectContext` / `.pathminer/` discovery, run IDs,
  provenance, atomic writes.
- **Session 13** — drive `JobState` via `advance()`; produce `AnalysisResult`
  from an `AnalysisScenario`.
- **Session 14** — render `AnalysisResult`/`Verdict` (reports consume immutable
  results, ADR-008).
- **Sessions 16–19** — exchange these objects between UI tabs → where ARCH-005's
  Done-when is demonstrable; recommend ARCH-005 closure there.
- **Session 25** — may extend `ReasonCode` with additional power-analysis codes.

## Recommended next action

Coordinator review of the diff and this handoff. On approval, integrate and open
Session 10, carrying ARCH-005 as an open (implemented-not-closed) item to be
closed at the first UI session that exchanges these contracts.
