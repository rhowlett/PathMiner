# Session 11 handoff — Claude (Sonnet-5, high)

**Branch:** `ai/session-11-claude-project-storage`
**Base commit:** `ed3dea1beb5ad0d263052de8ce70b5764cd3b878`
**Final commit:** `ccd1003aa522542e1c37205b68e0a64eedcc32d2`
**Status:** `READY_FOR_REVIEW`

## Recovery note (this handoff was originally written on a resumed turn)

The first turn completed preflight only — it reported the base commit,
owned scope, and prerequisite state, but no implementation was committed
and no handoff files existed (packaging correctly failed: no
`Session_11_Claude.json`). The second turn inspected the branch (`git
status` clean, `git log` showing no Session 11 commits beyond `ed3dea1`, no
stash, no other worktree holding uncommitted Session 11 work) and confirmed
no prior implementation existed anywhere to recover. The base commit is
therefore still the original `ed3dea1` (the branch's actual history, not
replaced with a later HEAD); that turn's implementation was committed as
`d5433aae18434b801d659fd8e9686f909352c885`.

## Repair round (this turn)

The coordinator reviewed `d5433aae18434b801d659fd8e9686f909352c885`,
independently reproduced the full suite (805 passed) and self-test
(118/118), and returned `CHANGES REQUESTED` with five groups of defects —
three of them real, reproducible bugs (an `IndexError` from
`context_from_project` handing a `.kicad_pro` path to `FileBoardSource`; an
uncaught `AmbiguousPadError` escaping `resolve_captured_paths` and hiding
the rest of a path's diagnostics; a `TypeError` from
`assumption_to_document` handing `canonical_json` an unserializable frozen
value) plus two hardening requests (validation-skippable persistence
boundaries; two expected-hash race conditions). This turn repaired all five
groups against the **same, unchanged base** (`ed3dea1`), committed the
repair as `ccd1003aa522542e1c37205b68e0a64eedcc32d2`, and is updating both
handoffs to reference that commit. See `documents/adr/ADR-005.md`'s "Repair
round" section for the full account of each fix, and the `punch_items`
below and in the JSON handoff for per-clause evidence.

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

Modified (this repair round, all within the same owned write scope):

- `pathminer/storage/project.py`
- `pathminer/storage/json_store.py`
- `pathminer/storage/provenance.py`
- `tests/test_project_storage.py`
- `tests/test_atomic_write.py`
- `documents/adr/ADR-005.md`

Removed: none.

## Punch items

| ID | Role | Status | Summary |
|---|---|---|---|
| DATA-001 | closure owner | **closed** | `.pathminer/` discovered beside the nearest `.kicad_pro`; `init_project` creates the S9.1 layout idempotently without touching the `.kicad_pro` file or any `.pretty` library. Repair round: `find_kicad_project` honors an explicit file and raises a named `AmbiguousKicadProjectError` for an ambiguous directory instead of guessing; `save_project_document`/`load_project_document` enforce the relative-path policy; a moved project directory is proven portable. |
| DATA-004 | closure owner | **closed** | `resolve_captured_paths` resolves a persisted document's REF.PAD/recorded-net identifiers against a live `BoardSource`; a rerouted board yields a named `PathDriftError` naming every broken/drifted reference. Repair round fixed two real bugs the coordinator reproduced: `context_from_project`'s `board_path` is now the derived `.kicad_pcb` path (not the `.kicad_pro` reference, which crashed `FileBoardSource` with an `IndexError`), proven against a real `FileBoardSource`; `AmbiguousPadError` is now caught and aggregated alongside the other two failure modes, proven against the real `board_ambiguous_pad.kicad_pcb` fixture. |
| DATA-007 | closure owner | **implemented**, not closed | `ProvenanceSource`/`Provenance`/`EffectiveAssumption` tag a stored assumption with its origin and render a human-readable "value (origin)" string; no result/report *view* exists yet to consume it (Session 14/16 scope). Repair round fixed a real bug: `assumption_to_document` now actually produces JSON-serializable output (previously raised a bare `TypeError` on any mapping/list value) — proven through a real `canonical_json` → `json.loads` round trip, not just passing Python objects between the two conversion functions. |
| DATA-008 | closure owner | **closed** | `atomic_write_json`/`atomic_write_text` validate before writing and write through a temp-sibling + fsync + `os.replace`; two independent interrupted-write fault points each leave the previous valid file untouched. Repair round: `schema_kind` is now required (no more silent-skip default; `atomic_write_json_unvalidated`/`read_json_unvalidated` are the separately-named escape hatch), `canonical_json` rejects NaN/Infinity unconditionally, and `expected_hash` now distinguishes "no guard" from "expected absent" and is rechecked immediately before the final rename (closing a race during the write's own `fsync`). |
| DATA-009 | closure owner | **closed** | `recommended_gitignore_fragment()` + `init_project()` write a `.pathminer/.gitignore` matching S9.2's commit/ignore split; `documents/version_control_policy.md` documents it. Not affected by the repair round. |

See the JSON handoff's `punch_items[].evidence` for exact test names per
clause, and ADR-005's "Repair round" section for the full reasoning behind
each of the five fixes.

## Tests

```
python3 -m pytest -q tests/test_project_storage.py tests/test_atomic_write.py
  -> 63 passed, 0 failed, 0 errors (exit 0)
     (36 pre-repair + 27 new this round: 38 in test_project_storage.py,
     25 in test_atomic_write.py)

python3 -m pytest
  -> 832 passed, 0 failed, 0 errors (exit 0)
     (805 pre-repair baseline + 27 new)

python3 tools/pcb_trace_resistance.py --selftest
  -> 118/118 checks passed (exit 0)

python3 -m pytest tests/test_import_boundaries.py
  -> 48 passed (exit 0) -- the three storage modules still respect the
     ARCH-002 layer contract (no Qt/wx/pathminer.ui; storage may import
     models/core/kicad/analysis contracts)
```

Environment: Python 3.12.13, pytest 9.1.1, shared root venv
(`/Users/Richard.Howlett/Documents/GitHub/.venv`). No unrun test is
reported as passing; no fixture or dependency was unavailable.

## Decisions (see ADR-005 for full reasoning, including the "Repair round" section)

1. `json_store.py` is the one place `.pathminer/` files touch disk:
   validate (in memory) -> temp sibling -> flush -> `fsync` -> recheck ->
   `os.replace`. No new third-party dependency (matches ADR-004 §1's
   reasoning).
2. `.pathminer/` discovery walks up from a start path looking for the
   nearest `*.kicad_pro`, honoring an explicit file and raising a named
   `AmbiguousKicadProjectError` for an ambiguous bare directory;
   `init_project` only needs the `.kicad_pro` path and is idempotent.
3. `context_from_project` derives `ProjectContext.board_path` from
   `kicad_project` by the standard KiCad convention (same stem,
   `.kicad_pcb` suffix, same directory) — never `kicad_project` itself,
   which names the `.kicad_pro` project file, not a board. The KiCad
   project directory and `project.json`'s own directory (`.pathminer/`)
   are **not** the same directory (corrects the original, wrong claim).
4. DATA-004's bridge delegates to Session 06's `BoardSource.resolve`;
   it does not reimplement drift comparison. Every reference in a path is
   checked before raising (now including an ambiguous-identity failure),
   so a path with three broken references reports all three.
5. DATA-007's `ProvenanceSource` is a distinct, five-member taxonomy from
   `OverrideLevel`, matching the punch item's own wording exactly; its
   document conversion recursively normalizes to the JSON-native
   vocabulary instead of trusting the frozen in-memory shape.
6. `.pathminer/schemas/` is created empty; populating it with a
   project-local schema copy is S9.13/DATA-010 (Session 12) scope.
7. `expected_hash`-based conflict detection (S9.12) distinguishes `NO_GUARD`
   (the default — no guard requested) from an explicit `expected_hash=None`
   ("must not exist yet"), rechecks immediately before the final rename,
   and is backed by an advisory same-directory `.lock` file for cooperating
   writers — a best-effort guard, not an unconditional cross-process
   compare-and-swap; an external editor that bypasses this module is
   explicitly out of scope.
8. `atomic_write_json`/`read_json` require `schema_kind`;
   `atomic_write_json_unvalidated`/`read_json_unvalidated` are the
   separately, clearly-named escape hatch so nothing reaches unvalidated
   persistence by accident.

## Assumptions

- "A rerouted board" (DATA-004 Done-when) is exercised against both a
  minimal test double implementing the `BoardSource` protocol's `resolve`/
  `pad`/`check_drift` surface (`_FakeBoardSource`) for the drift/not-found
  cases, and a real `FileBoardSource` against real `.kicad_pcb` fixtures
  (`board_min.kicad_pcb`, `board_ambiguous_pad.kicad_pcb`) specifically for
  the board-path-derivation and ambiguous-pad-aggregation repairs, since
  those two were integration bugs the fake double could not have caught.
- DATA-007's "result and report views can show..." is read as: the data
  model and a ready-to-render string (`EffectiveAssumption.describe()`)
  exist, are tested, and are now actually serializable end-to-end through
  real JSON text (same reading Session 09 applied to ARCH-005, Session 10
  to DATA-002: "implemented" is claimed, "closed" is not, when the exact
  Done-when needs a consumer outside this session's scope).
- `init_project`'s `kicad_pro_path` is validated only by its `.kicad_pro`
  suffix, not by the file's existence or parseable content — a project can
  be initialized for a `.kicad_pro` KiCad has not yet saved.
- The relative-path policy (`ApplicationPathPolicyError`) checks both
  POSIX and Windows absolute-path conventions on every platform this runs
  on, since S9.3's whole purpose is a project directory portable across
  machines/OSes, not just the one that wrote it.

## Deviations

- DATA-007 left `implemented`, not `closed` (see Punch items table and
  ADR-005 §"Deviations" for the exact reasoning and what a future
  report-registry/application-shell session needs to close it).
- No `pathminer.models` contract for `captured_path` was added; Session 10
  already logged this as a later-session gap, and this session's bridge
  reads the schema-validated dict shape directly rather than introducing an
  interim contract a later session would have to reconcile.
- The `.lock`-file serialization added for the expected-hash repair is
  documented as best-effort among cooperating callers only; it cannot and
  does not claim to serialize against a writer that bypasses
  `pathminer.storage.json_store` entirely (e.g. a text editor's own direct
  save). Recorded in the module docstring and in ADR-005's repair-round
  note, not silently assumed away.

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
- The `.lock`-file mechanism uses a fixed 10-second timeout and raises
  `JsonStoreError` rather than blocking forever if a previous writer
  crashed while holding it; this has not been exercised under real
  multi-process contention, only via unit tests exercising the
  sentinel/recheck logic directly.

## Dependent-session impact

- **Session 12** (immutable runs and portable analysis bundles, DATA-010/
  011): `json_store.atomic_write_json`/`read_json` (both now require
  `schema_kind`) are the write/read primitives a run manifest and result
  document should use; `ProjectLayout.results_dir` names where a run
  directory belongs. DATA-010's bundle export is expected to populate
  `.pathminer/schemas/` (left empty by this session — see Decisions §6).
- **Session 13** (headless runner, jobs): build `AnalysisScenario`/
  `AnalysisResult` from a `ProjectContext` produced by
  `project.context_from_project` — `board_path` is now the real
  `.kicad_pcb` path, safe to hand directly to `FileBoardSource`; validate
  run manifests/results via `pathminer.storage.schema.validate_document`
  before writing them with `json_store.atomic_write_json`.
- **Session 14** (report registry/renderers, ARCH-008): consume
  `provenance.EffectiveAssumption.describe()`/`.label` (now confirmed to
  survive a real JSON round trip) to close DATA-007's "report views can
  show..." Done-when — this is the first place that clause becomes
  demonstrable.
- **Session 16** (application shell, Project destination, UI-001..004):
  call `project.discover_project`/`init_project` from the GUI's Project
  destination — be ready to catch `AmbiguousKicadProjectError` and
  `ApplicationPathPolicyError` and surface them to the user rather than
  letting them crash; use `json_store.file_hash` + `expected_hash` to
  detect an external edit before an interactive save (S9.12), noting
  `expected_hash=None` now specifically means "must not already exist."
- **Session 22** (component sidecar/snapshots, DATA-005/006): the
  `LIBRARY_DERIVED`/`BOARD_DERIVED` `ProvenanceSource` members this session
  defines are named for exactly that session's component-model resolution
  (S9.9); no code there yet constructs one.

## Recommended next action

Coordinator review of this handoff and the diff on
`ai/session-11-claude-project-storage` (original base
`ed3dea1beb5ad0d263052de8ce70b5764cd3b878`, unchanged; final
`ccd1003aa522542e1c37205b68e0a64eedcc32d2`, repairing
`d5433aae18434b801d659fd8e9686f909352c885` per the coordinator's five-group
review). DATA-001/004/008/009 are closed on direct, now-repaired test
evidence; DATA-007 is implemented-not-closed pending a result/report-view
consumer (Session 14/16). No merge, push, rebase, or scope expansion was
performed; only this session is marked `READY_FOR_REVIEW`; the coordinator
ledger was not touched.
