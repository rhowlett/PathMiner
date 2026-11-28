# Session 11 handoff — Claude (Sonnet-5, high)

**Branch:** `ai/session-11-claude-project-storage`
**Base commit:** `ed3dea1beb5ad0d263052de8ce70b5764cd3b878`
**Final commit:** `d5433aae18434b801d659fd8e9686f909352c885`
**Status:** `READY_FOR_REVIEW`

## Recovery note (this handoff was written on a resumed turn)

The prior turn completed preflight only — it reported the base commit,
owned scope, and prerequisite state, but no implementation was committed
and no handoff files existed (packaging correctly failed: no
`Session_11_Claude.json`). This turn inspected the branch (`git status`
clean, `git log` showing no Session 11 commits beyond `ed3dea1`, no stash,
no other worktree holding uncommitted Session 11 work) and confirmed no
prior implementation existed anywhere to recover. The base commit is
therefore still the original `ed3dea1` (the branch's actual history, not
replaced with a later HEAD); this handoff documents the implementation
done in this turn, committed as `d5433aae18434b801d659fd8e9686f909352c885`.

## Implementation note (required before coding, item 1 of "Required work")

Read, in source-of-truth order: this session prompt; Refactor & Development
Plan §2/3/7/9/11/15 and the M2 row; Project Specification §9 (storage,
schemas, sharing) in full, plus §7 (domain model) and §11/§15 context;
Punch List DATA-001/004/007/008/009 exact Done-when clauses;
`pathminer/models/project.py` (`ProjectContext`, inert, explicitly deferring
discovery/init/atomic-writes to this session), `pathminer/models/board.py`
(`BoardSource.resolve`/`check_drift`, `NetDriftError`, `PadNotFoundError`,
`PadDrift` — Session 06/ARCH-003 already implements REF.PAD resolution and
drift diagnostics against a live board), `pathminer/models/scenario.py`
(`OverrideLevel`/`EffectiveValue`, explicitly marking `PROJECT_DEFAULT` as
"owned by project storage (S10-11)"), `pathminer/storage/schema.py`
(`validate_document`, `SCHEMA_FILES` incl. `"project"`/`"captured_path"`,
`CURRENT_SCHEMA_VERSIONS`), `schema/project.schema.json` and
`schema/captured_path.schema.json` (both already exist from Session 10),
and Session 10's handoff `dependent_session_impact` notes naming exactly
what this session was expected to do (call `validate_document` before every
save; resolve `kicad_project` relative to the KiCad project directory per
the corrected schema description).

Finding: Session 06 already fully implements DATA-004's resolution/drift
*mechanics* (`BoardSource.resolve`, `check_drift`, the two named error
types). This session's DATA-004 job is therefore the storage-layer *bridge*
— taking a persisted `captured_path` document and resolving its REF.PAD
references against a live board — not re-implementing resolution from
scratch. Similarly, DATA-007's five-category wording ("board-derived,
project default, library-derived, user override, run override") does not
match Session 09's `OverrideLevel` six-rung scheme 1:1 (`OverrideLevel` has
no "board-derived" or "library-derived" rung at all — see ADR-005 §5), so a
new, separate `ProvenanceSource` taxonomy was defined rather than reusing or
modifying `scenario.py` (out of this session's write scope regardless).

## Files

Added (all within owned write scope; nothing outside it touched):

- `pathminer/storage/json_store.py`
- `pathminer/storage/project.py`
- `pathminer/storage/provenance.py`
- `tests/test_project_storage.py`
- `tests/test_atomic_write.py`
- `documents/adr/ADR-005.md`
- `documents/version_control_policy.md`

Modified: none. Removed: none.

## Punch items

| ID | Role | Status | Summary |
|---|---|---|---|
| DATA-001 | closure owner | **closed** | `.pathminer/` discovered beside the nearest `.kicad_pro`; `init_project` creates the S9.1 layout idempotently without touching the `.kicad_pro` file or any `.pretty` library. |
| DATA-004 | closure owner | **closed** | `resolve_captured_paths` resolves a persisted document's REF.PAD/recorded-net identifiers against a live `BoardSource`; a rerouted board yields a named `PathDriftError` naming every broken/drifted reference. |
| DATA-007 | closure owner | **implemented**, not closed | `ProvenanceSource`/`Provenance`/`EffectiveAssumption` tag a stored assumption with its origin and render a human-readable "value (origin)" string; no result/report *view* exists yet to consume it (Session 14/16 scope). |
| DATA-008 | closure owner | **closed** | `atomic_write_json`/`atomic_write_text` validate before writing and write through a temp-sibling + fsync + `os.replace`; two independent interrupted-write fault points each leave the previous valid file untouched. |
| DATA-009 | closure owner | **closed** | `recommended_gitignore_fragment()` + `init_project()` write a `.pathminer/.gitignore` matching S9.2's commit/ignore split; `documents/version_control_policy.md` documents it. |

See the JSON handoff's `punch_items[].evidence` for exact test names per
clause, and ADR-005 for the full reasoning (including the DATA-007 scope
boundary and the DATA-004/Session-06 delegation decision).

## Tests

```
python3 -m pytest -q tests/test_project_storage.py tests/test_atomic_write.py
  -> 36 passed, 0 failed, 0 errors (exit 0)

python3 -m pytest
  -> 805 passed, 0 failed, 0 errors (exit 0)
     (769 pre-Session-11 baseline + 36 new)

python3 tools/pcb_trace_resistance.py --selftest
  -> 118/118 checks passed (exit 0)

python3 -m pytest tests/test_import_boundaries.py
  -> 48 passed (exit 0) -- the three new storage modules respect the
     ARCH-002 layer contract (no Qt/wx/pathminer.ui; storage may import
     models/core/kicad/analysis contracts)
```

No unrun test is reported as passing; no fixture or dependency was
unavailable.

## Decisions (see ADR-005 for full reasoning)

1. `json_store.py` is the one place `.pathminer/` files touch disk:
   validate (in memory) -> temp sibling -> flush -> `fsync` -> `os.replace`.
   No new third-party dependency (matches ADR-004 §1's reasoning).
2. `.pathminer/` discovery walks up from a start path looking for the
   nearest `*.kicad_pro`; `init_project` only needs the `.kicad_pro` path
   and is idempotent (never overwrites an existing `project.json` or
   `.gitignore`).
3. `context_from_project` resolves `kicad_project` relative to
   `ProjectLayout.kicad_project_dir`, not `project.json`'s own directory,
   honoring the corrected S9.3 path-base rule Session 10 flagged.
4. DATA-004's bridge delegates to Session 06's `BoardSource.resolve`;
   it does not reimplement drift comparison. Every reference in a path is
   checked before raising, so a path with three broken references reports
   all three, not just the first.
5. DATA-007's `ProvenanceSource` is a distinct, five-member taxonomy from
   `OverrideLevel`, matching the punch item's own wording exactly
   (`BOARD_DERIVED`/`LIBRARY_DERIVED` have no `OverrideLevel` rung).
6. `.pathminer/schemas/` is created empty; populating it with a
   project-local schema copy is S9.13/DATA-010 (Session 12) scope.
7. `expected_hash`-based conflict detection (S9.12) is opt-in, not
   mandatory, on every write function — most callers have no prior read to
   compare against.

## Assumptions

- "A rerouted board" (DATA-004 Done-when) is exercised against a minimal
  test double implementing the `BoardSource` protocol's `resolve`/`pad`/
  `check_drift` surface (`_FakeBoardSource` in `tests/test_project_storage
  .py`), not a real `.kicad_pcb` fixture — `FileBoardSource` (Session 06)
  already has its own fixture-backed test suite (`tests/test_board_source
  .py`); duplicating a real-board fixture here would test Session 06's
  parser, not this session's storage-layer bridge.
- DATA-007's "result and report views can show..." is read as: the data
  model and a ready-to-render string (`EffectiveAssumption.describe()`)
  exist and are tested, since no result/report view exists in this
  session's owned write scope to literally show anything in (same reading
  Session 09 applied to ARCH-005, Session 10 to DATA-002: "implemented" is
  claimed, "closed" is not, when the exact Done-when needs a consumer
  outside this session's scope).
- `init_project`'s `kicad_pro_path` is validated only by its `.kicad_pro`
  suffix, not by the file's existence or parseable content — a project can
  be initialized for a `.kicad_pro` KiCad has not yet saved, matching
  `ProjectContext.board_path` (Session 09) likewise never opening the file
  it names.

## Deviations

- DATA-007 left `implemented`, not `closed` (see Punch items table and
  ADR-005 §"Deviations" for the exact reasoning and what a future
  report-registry/application-shell session needs to close it).
- No `pathminer.models` contract for `captured_path` was added; Session 10
  already logged this as a later-session gap, and this session's bridge
  reads the schema-validated dict shape directly rather than introducing an
  interim contract a later session would have to reconcile.

## Known issues

- `pathminer/storage/__init__.py`'s docstring still lists planned modules
  `project.py`/`atomic.py`/`migrate.py`; this session added `project.py`,
  `json_store.py`, and `provenance.py` (closer names, same intent, matching
  how Session 10 named `schema.py`/`migration.py` instead of
  `migrate.py`). The docstring was not edited — `__init__.py` is not in
  this session's owned write scope.
- No production (CLI/GUI/runner) code calls `init_project`/
  `resolve_captured_paths`/`atomic_write_json` yet; wiring them in is later
  sessions' scope (13, 14, 16+), named below.
- `.pathminer/schemas/` is created empty (see Decisions §6 / ADR-005 §2).

## Dependent-session impact

- **Session 12** (immutable runs and portable analysis bundles, DATA-010/
  011): `json_store.atomic_write_json`/`read_json` are the write/read
  primitives a run manifest and result document should use; `ProjectLayout
  .results_dir` names where a run directory belongs. DATA-010's bundle
  export is expected to populate `.pathminer/schemas/` (left empty by this
  session — see Decisions §6).
- **Session 13** (headless runner, jobs): build `AnalysisScenario`/
  `AnalysisResult` from a `ProjectContext` produced by
  `project.context_from_project`; validate run manifests/results via
  `pathminer.storage.schema.validate_document` before writing them with
  `json_store.atomic_write_json`.
- **Session 14** (report registry/renderers, ARCH-008): consume
  `provenance.EffectiveAssumption.describe()`/`.label` to close DATA-007's
  "report views can show..." Done-when — this is the first place that
  clause becomes demonstrable.
- **Session 16** (application shell, Project destination, UI-001..004):
  call `project.discover_project`/`init_project` from the GUI's Project
  destination; use `json_store.file_hash` + `expected_hash` to detect an
  external edit before an interactive save (S9.12).
- **Session 22** (component sidecar/snapshots, DATA-005/006): the
  `LIBRARY_DERIVED`/`BOARD_DERIVED` `ProvenanceSource` members this session
  defines are named for exactly that session's component-model resolution
  (S9.9); no code there yet constructs one.

## Recommended next action

Coordinator review of this handoff and the diff on
`ai/session-11-claude-project-storage` (base `ed3dea1beb5ad0d263052de8ce70b5764cd3b878`,
final `d5433aae18434b801d659fd8e9686f909352c885`). DATA-001/004/008/009 are
closed on direct test evidence; DATA-007 is implemented-not-closed pending a
result/report-view consumer (Session 14/16). No merge, push, rebase, or
scope expansion was performed; only this session is marked
`READY_FOR_REVIEW`.
