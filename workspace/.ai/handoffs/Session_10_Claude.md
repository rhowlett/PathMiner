# Session 10 — Schemas, defaults and migration

- **AI / model / effort:** Claude / Sonnet-5 / high
- **Branch:** `ai/session-10-claude-schemas-migration`
- **Base commit:** `c6ee0d321c5977ec15318c2b487730e47e285f53` (the branch HEAD at start; the only difference from the ledger's `51f577a` is one metadata-only `SESSION_STATUS.csv` commit that integrated Session 09 and assigned Session 10)
- **Final commit:** `94bb00f698e91a49db41cd025185fe59ffa1a5f2` (repair round on top of the original `b8954b7` implementation and `8e755b2` handoff commits)
- **Status:** `READY_FOR_REVIEW`

## Objective

Define versioned schemas, derive defaults from them, and migrate v0.13
selections without loss (DATA-002, DATA-003, QA-002; ARCH-009 schema-layer
slice). This handoff has been repaired against a coordinator review of the
original submission (reviewed tip `8e755b2`); full rationale for both the
original work and this repair round is in `documents/adr/ADR-004.md`.

## Preflight (corrected)

- Base commit confirmed as the branch's starting point; `git show --stat` on
  the one commit since the Session 09 merge (`c6ee0d3`) touches only
  `SESSION_STATUS.csv`.
- Session 09 (prerequisite) is `INTEGRATED` per `SESSION_STATUS.csv`.
- No other writer is active on this session's owned paths.
- **Correction:** no separate pre-change test run was executed immediately
  before this repair round's edits. The pre-change baseline relied upon is
  the *original* Session 10 handoff's recorded run at commit `8e755b2`
  (688 passed full-suite / 40 passed focused / 118-118 selftest / 48 passed
  import-boundary, all exit 0) — a real prior run, not derived backward from
  the post-change numbers below. `git log` confirms no commit landed between
  `8e755b2` and the first edit of this round, so that recorded run is an
  accurate starting point. (The original handoff's preflight section made
  the same mistake the coordinator flagged: citing a post-change run as if
  it also proved a pre-change state, without a distinct pre-change run
  having actually been executed. This section is the correction.)

## Coordinator review repair round (reviewed tip `8e755b2`)

The coordinator independently built a wheel from this package and ran direct
probes against `validate`/`validate_document`, finding five issues the
existing tests did not cover. Each is fixed below with new regression tests
(`tests/test_schema.py`, `tests/test_migration.py`); full detail is in
`documents/adr/ADR-004.md`'s "Repair round" section.

| # | Finding | Fix |
|---|---|---|
| 1 | A wheel built from `pyproject.toml` shipped zero `*.schema.json` files; `SCHEMA_DIR` assumed the source-tree layout unconditionally and raised `SchemaError` once installed. | `schema/` ships as a PEP 420 namespace package (`pyproject.toml`: `packages.find` with `namespaces = true` + `package-data`) — the coordinator's packaging-only scope amendment. `SCHEMA_DIR` now tries the source-tree path first, then `importlib.resources.files("schema")`. Proven against a real wheel installed into an isolated venv outside this source tree. |
| 2 | `validate_document` never checked whether a schema/`_meta.version` was one this build actually *supports* (only `migrate_net_selection` did, and only for net-selection); `str.lstrip("v")` stripped every leading `"v"`, so `"vv0.1"` silently normalized to `"0.1"`. | `schema.py` now owns `CURRENT_SCHEMA_VERSIONS`/`SUPPORTED_SCHEMA_VERSIONS` (every kind) and the net-selection constants (`migration.py` re-exports, no longer duplicates); `validate_document` checks every kind's version; `normalize_version()` requires at most one leading `"v"`, rejecting `"vv0.1"` before any supported-version lookup. |
| 3 | A "result" document's embedded `scenario.selection`/`.profile` were untyped placeholders; `verdict`/`solver`/`effective_inputs` carried no real shape or bounds, so an empty or `PASS`+`FAIL` verdict, a negative `representative_ohms`/solver count, and a malformed effective-input entry all validated. | Embedded `selection`/`profile` now validate against the *same* canonical `net_selection`/`analysis_profile` schemas with only their standalone-file-envelope `required` keys dropped (`_embedded_schema()`) — not a second schema. Once structurally clean, `_result_semantic_errors()` builds the real `AnalysisResult`/`AnalysisScenario`/`Verdict`/`SolverReport`/`EffectiveInput` objects from the document and reuses *their* invariants (verdict exclusivity, non-negative counts, `analysis_type` agreement) instead of restating them in JSON Schema. |
| 4 | The validator accepted `NaN`/`Infinity`; skipped numeric bounds whenever `"type"` was a list (e.g. `["number", "null"]`); let an `"enum"` check bypass the type/bounds checks after it; treated `True == 1` for `"enum"` membership. | `_types_of()` normalizes `"type"` once; bounds now apply whenever `"number"`/`"integer"` is in that list; `math.isfinite()` rejects non-finite numbers; the `"enum"` check records its result and falls through instead of returning; `_json_equal()`/`_enum_ok()` keep `bool` distinct from `int`/`float`. |
| 5 | `project.schema.json` said paths are relative to `project.json`; spec S9.3 says relative to the KiCad project directory regardless of file. The specification's own S9.5/9.7/9.8/9.10 worked examples open with a top-level `"$schema"` field that `additionalProperties: false` rejected. | Corrected the two path descriptions to match S9.3 verbatim. Added an optional `"$schema"` string property to `project`/`captured_path`/`component_model`/`signal_channels` only — `analysis_profile`'s S9.6 example also has `"$schema"`, but its other field-naming mismatches are a separate, already-logged deviation, so it was deliberately left out of this fix. |

## What was built (original + repair round)

| Area | File(s) | Notes |
|---|---|---|
| New versioned schemas | `schema/project.schema.json`, `schema/analysis_profile.schema.json`, `schema/result.schema.json`, `schema/run_manifest.schema.json`, `schema/captured_path.schema.json`, `schema/component_model.schema.json`, `schema/signal_channels.schema.json` | Draft-07, each required `schema_version`. `project`/`captured_path`/`component_model`/`signal_channels` now also permit `$schema` (repair finding 5B). |
| Existing schema | `schema/pcb_net_selection.schema.json` | **Unmodified** (zero diff). Reused, not duplicated. |
| Packaging | `pyproject.toml` | `schema/` namespace package + package-data (repair finding 1; coordinator-authorized scope amendment). |
| Schema loader / validator / defaults / bindings | `pathminer/storage/schema.py` | Original exports, plus `CURRENT_SCHEMA_VERSIONS`, `SUPPORTED_SCHEMA_VERSIONS`, `normalize_version`, `analysis_profile_from_document`; `validate`/`validate_document` repaired per findings 2-4. |
| Migration | `pathminer/storage/migration.py` | Version constants now re-exported from `schema.py`; malformed-version handling fixed (finding 2). |
| Tests | `tests/test_schema.py`, `tests/test_migration.py` | 40 original + 41 new repair-round tests = 81. |
| ADR | `documents/adr/ADR-004.md` | Original 7 decisions, plus a "Repair round" section covering all five findings and the DATA-003/QA-002 reassessment. |

## Key decisions

See `documents/adr/ADR-004.md` for full rationale on both the original
session and this repair round. Briefly, unchanged from the original
submission: independent hand-rolled validator (no new runtime dependency);
schema-derived defaults as the single `SCHEMA_DEFAULT` source; `schema/`
naming convention; no new "selection" schema; net-selection version bump as
a version-tag-only migration; no file I/O in `finalize_migration`;
`captured_path`/`component_model`/`signal_channels` schema-only. New this
round: the five fixes in the table above.

## Contradictions and deviations logged

- **ARCH-009 and DATA-002 remain `implemented`, not `closed`** — unchanged by
  this round. Their exact Done-when clauses need files outside this
  session's owned write scope (`tools/pcb_trace_resistance.py`,
  `pathminer/models/scenario.py`, `pathminer/analysis/builders/mesh.py` for
  ARCH-009; an actual save/load path for DATA-002, Session 11/13/14 scope).
- **`DATA-003` and `QA-002` remain `closed`**, reassessed against the
  repaired behavior: the version-syntax bug fixed in finding 2 was a bug in
  the same migration mechanism these items already depended on; round-trip
  coverage is now stronger (the whole combined document, not only the
  `SelectionModel` half), not weaker or newly in question.
- **Spec-vs-integrated-contract naming conflict** (`length_convention` vs.
  the spec's `barrel_length`): unchanged, still logged, still resolved in
  favor of the integrated contract.
- **`$schema` added to 4 of 5 relevant schemas, not `analysis_profile`**:
  logged in the table above and in ADR-004 — intentional, not an oversight.
- No CLI migration command, no net-level operating override: unchanged from
  the original submission.

## Tests

All commands run in the shared root venv
`/Users/Richard.Howlett/Documents/GitHub/.venv` (Python 3.12.13, pytest
9.1.1). The installed-wheel test additionally used `pip` 26.3 and, inside its
own PEP517 build-isolation environment, `setuptools` 84.2.1.

| Command | Exit | Result | Runtime |
|---|---|---|---|
| `python3 -m pytest tests/test_schema.py tests/test_migration.py` | 0 | **81 passed** (40 original + 41 repair-round), 0 failed, 0 errors | 6.17s |
| `python3 -m pytest` (full suite) | 0 | **729 passed**, 0 failed, 0 errors (648 baseline + 40 original + 41 repair-round) | 10.70s |
| `python3 tools/pcb_trace_resistance.py --selftest` | 0 | 118/118 checks passed | — |
| `python3 -m pytest -q tests/test_import_boundaries.py` | 0 | 48 passed (storage modules still respect the layer contract after the repair) | — |
| `python3 -m pytest tests/test_schema.py::test_installed_wheel_loads_every_schema_and_derives_defaults -v` | 0 | **1 passed** — builds a real wheel, installs it into a fresh venv (`--no-index --no-deps`), and loads every schema kind from a process with cwd outside this source tree and no `PYTHONPATH` back to it | 7.36s |

The handoff JSON (`.ai/handoffs/Session_10_Claude.json`) was re-validated
against `.ai/coordination/HANDOFF_SCHEMA.json` with the `jsonschema` package
(4.26.0; dev-only check, not a runtime dependency of the package) — `VALID`.

## Known issues / dependent-session impact

- `pathminer.storage.schema` / `pathminer.storage.migration` still have **no
  production consumer** — unchanged by this round; closing ARCH-009 needs
  that wiring.
- `captured_path` / `component_model` / `signal_channels` still have no
  domain contract or migration logic — schema-only, but now also validated
  against the specification's own `$schema`-bearing worked examples.
- **Session 11** (project storage, atomic writes): the same guidance as
  before, plus: `validate_document` now also rejects unsupported/malformed
  versions (not only wrong shapes), and `kicad_project`/`default_profile`
  resolve relative to the **KiCad project directory**, not to `project.json`
  (finding 5A correction) — resolve paths accordingly.
- **Session 13/14** (runner, reports): `validate_document("result", ...)` is
  now substantially stricter (embedded documents + semantic invariants), so
  a document that passes is more trustworthy than before this round.

## Recommended next action

Coordinator review of this repaired handoff and the diff on
`ai/session-10-claude-schemas-migration` (base `c6ee0d3`, final `94bb00f` —
the repair-round commit on top of the original `b8954b7`/`8e755b2`). All five
findings are fixed and regression-tested; DATA-003/QA-002 remain closed on
strengthened evidence; ARCH-009/DATA-002 remain implemented-not-closed
(unchanged). No merge, push, rebase, or scope expansion was performed; only
this session is marked `READY_FOR_REVIEW` — integration status is the
coordinator's call.
