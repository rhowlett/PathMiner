# Session 10 — Schemas, defaults and migration

- **AI / model / effort:** Claude / Sonnet-5 / high
- **Branch:** `ai/session-10-claude-schemas-migration`
- **Base commit:** `c6ee0d321c5977ec15318c2b487730e47e285f53` (the branch HEAD at start; the only difference from the ledger's `51f577a` is one metadata-only `SESSION_STATUS.csv` commit that integrated Session 09 and assigned Session 10)
- **Final commit:** `50112e5` (repair round 3 on top of round 2's `8c2c1d7` implementation / `4b28fe7` handoff, on top of round 1's `94bb00f` implementation / `4888004` handoff, on top of the original `b8954b7` implementation / `8e755b2` handoff commits)
- **Status:** `READY_FOR_REVIEW`

## Objective

Define versioned schemas, derive defaults from them, and migrate v0.13
selections without loss (DATA-002, DATA-003, QA-002; ARCH-009 schema-layer
slice). This handoff has been repaired three times against coordinator
reviews of the original submission (reviewed tips `8e755b2`, then `4888004`,
then `4b28fe7`); full rationale for the original work and all three repair
rounds is in `documents/adr/ADR-004.md`.

## Preflight (corrected)

- Base commit confirmed as the branch's starting point; `git show --stat` on
  the one commit since the Session 09 merge (`c6ee0d3`) touches only
  `SESSION_STATUS.csv`.
- Session 09 (prerequisite) is `INTEGRATED` per `SESSION_STATUS.csv`.
- No other writer is active on this session's owned paths.
- **Correction (applies to all three repair rounds):** no separate
  pre-change test run was executed immediately before any round's edits.
  Round 1's pre-change baseline was the *original* Session 10 handoff's
  recorded run at commit `8e755b2` (688 passed full-suite / 40 passed
  focused / 118-118 selftest / 48 passed import-boundary, all exit 0).
  Round 2's pre-change baseline is round 1's own recorded run at commit
  `4888004` (729 passed full-suite / 81 passed focused / 118-118 selftest /
  48 passed import-boundary / installed-wheel test passing, all exit 0 —
  also independently reproduced by the coordinator's re-review). Round 3's
  pre-change baseline is round 2's own recorded run at commit `4b28fe7` (760
  passed full-suite / 112 passed focused / 118-118 selftest / 48 passed
  import-boundary / installed-wheel test passing, all exit 0 — also
  independently reproduced by the coordinator's re-review: 760 passing
  tests, 118/118 self-tests). `git log` confirms no commit landed between
  any baseline commit and the first edit of the following round, so each
  recorded run is an accurate starting point. (The original handoff's
  preflight section made the mistake the coordinator first flagged: citing
  a post-change run as if it also proved a pre-change state, without a
  distinct pre-change run having actually been executed. This section,
  carried forward, is the correction.)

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
| 5 | `project.schema.json` said paths are relative to `project.json`; spec S9.3 says relative to the KiCad project directory regardless of file. The specification's own S9.5/9.7/9.8/9.10 worked examples open with a top-level `"$schema"` field that `additionalProperties: false` rejected. | Corrected the two path descriptions to match S9.3 verbatim. Added an optional `"$schema"` string property to `project`/`captured_path`/`component_model`/`signal_channels` — `analysis_profile` was deliberately left out of this round's fix (see round 2 below, which corrected that). |

## Coordinator re-review repair round 2 (reviewed tip `4888004`)

The coordinator independently reproduced round 1 (729 tests including the
installed-wheel check, 118/118 self-tests, valid bundle/handoff/ancestry) and
found four further issues by probing the round-1 code more directly. None
reopen round 1's work.

| # | Finding | Fix |
|---|---|---|
| 1 | `_analysis_profile_from_nested_dict` (behind `default_analysis_profile`/`analysis_profile_from_document`) silently dropped `name`, `fabrication_ref`, `solver_backend`, `thresholds`, and `min_confidence` — a document declaring any of them validated, but the resulting `AnalysisProfile` reverted each to its dataclass default. | All five domain fields are now read. Storage-envelope keys (`schema_version`/`id`/`$schema`) are still not read here — they were never `AnalysisProfile` fields, and remain out of this mapping by design. |
| 2 | `validate_document`'s version-boundary check ran on the top-level document only; `scenario.profile = {"schema_version": "999.0"}` or `scenario.selection = {"_meta": {"version": "999.0"}}` validated anyway. | `_check_supported_version` is now also called on each embedded sub-document, with its own path prefix. An *absent* embedded version is still optional (unchanged); a *present* one is checked for syntax and support exactly like a standalone document's. |
| 3 | `effective_inputs` items were still bare `{"type": "object"}`; a `pair` of `[]`/`{}`/`false`/`0` was coerced to `None` by a truthiness check in the semantic pass; unknown keys in an entry or its nested `"effective"` object were ignored; `NaN`/`Infinity` passed inside `scenario.overrides`, `maps`, `breakdown`, and `effective_inputs[].effective.value` — all open-ended positions no typed schema node covered. | `result.schema.json`'s `effective_inputs` items now have a closed shape (`additionalProperties: false` at both levels; `"pair": ["string", "null"]`, rejecting `[]`/`{}`/`false`/`0` by *type*, not truthiness); the semantic pass's truthiness check became an explicit `is not None` check (defense in depth). A new recursive `_find_nonfinite()` helper rejects a non-finite float anywhere inside the four open-ended positions above, while leaving legitimate `False`/`0`/`[]`/`{}`/`None`/`""` untouched. |
| 4 | `analysis_profile.schema.json` still rejected `"$schema"` — round 1 had reasoned that the S9.6 example's other field-naming differences would stop it validating anyway. | The coordinator's point stands independently: `"$schema"` is its own, unrelated optional field. Added the same property used elsewhere; the field-naming deviation itself is unchanged. |

## Coordinator re-review repair round 3 (reviewed tip `4b28fe7`)

The coordinator independently verified round 2 (760 passing tests including
the installed-wheel test, 118/118 self-tests) and found one further code
issue plus a documentation overstatement. Neither reopens round 1 or round
2's work.

| # | Finding | Fix |
|---|---|---|
| 1 | Round 2's `_find_nonfinite` scan visited four *named* "result" positions, each assuming its contents already had the expected shape. `effective_inputs = 1` (or `True`/`1.5`) is `or []`-truthy, so `enumerate(doc.get("effective_inputs") or [])` ran `enumerate(1)` unconditionally and raised a raw `TypeError` instead of the `ValidationError` the schema's own `"type": "array"` check should have produced; and `scenario.extra = {"n": nan}` (an unlisted key the `scenario` schema permits as an additional property) was never visited, since only `scenario.overrides` was scanned by name. | `validate_document` now calls `_find_nonfinite(doc, "$")` exactly once, over the whole document, for every schema kind. `_find_nonfinite` checks `isinstance` before recursing and is a no-op on anything else (an `int`, a `str`, …), so a malformed `effective_inputs` no longer crashes — the structural `ValidationError` surfaces correctly instead. The four now-redundant field-specific call sites were removed; semantic conversion still runs only once schema-shape, version, and the (now single) non-finite check all pass. |
| 2 | Documentation: the round-2 handoff stated `"$schema"` was added to "all seven new schemas." Only five permit it (`result`/`run_manifest` do not — nothing asked for it on those two). | Corrected the statement in this handoff (both tables and the deviations list) and in `documents/adr/ADR-004.md`; no schema behavior was changed to match the earlier mistaken statement. |

## What was built (original + all three repair rounds)

| Area | File(s) | Notes |
|---|---|---|
| New versioned schemas | `schema/project.schema.json`, `schema/analysis_profile.schema.json`, `schema/result.schema.json`, `schema/run_manifest.schema.json`, `schema/captured_path.schema.json`, `schema/component_model.schema.json`, `schema/signal_channels.schema.json` | Draft-07, each required `schema_version`. Five of the seven (`project`, `analysis_profile`, `captured_path`, `component_model`, `signal_channels`) also permit `$schema` (round 1 for four of them, round 2 added `analysis_profile`); `result` and `run_manifest` do not. `result.schema.json`'s `effective_inputs` items gained a closed shape in round 2. |
| Existing schema | `schema/pcb_net_selection.schema.json` | **Unmodified** (zero diff). Reused, not duplicated. |
| Packaging | `pyproject.toml` | `schema/` namespace package + package-data (round 1; coordinator-authorized scope amendment). Unchanged by round 2. |
| Schema loader / validator / defaults / bindings | `pathminer/storage/schema.py` | Original exports, plus `CURRENT_SCHEMA_VERSIONS`, `SUPPORTED_SCHEMA_VERSIONS`, `normalize_version`, `analysis_profile_from_document` (round 1); `validate`/`validate_document` repaired per round 1 findings 2-4, round 2 findings 1-3 (embedded version checks, `_find_nonfinite`, complete profile-field mapping), and round 3 finding 1 (`_find_nonfinite` now a single whole-document scan for every kind, replacing the four named-position scans). |
| Migration | `pathminer/storage/migration.py` | Version constants re-exported from `schema.py`; malformed-version handling fixed (round 1). Unchanged by rounds 2 and 3. |
| Tests | `tests/test_schema.py`, `tests/test_migration.py` | 40 original + 41 round-1 + 31 round-2 + 9 round-3 = 121. |
| ADR | `documents/adr/ADR-004.md` | Original 7 decisions, plus "Repair round" (round 1, five findings), "Repair round 2" (four findings), and "Repair round 3" (one code finding, one documentation correction) sections, plus all three rounds' DATA-003/QA-002 reassessments. |

## Key decisions

See `documents/adr/ADR-004.md` for full rationale on the original session and
all three repair rounds. Briefly, unchanged from the original submission:
independent hand-rolled validator (no new runtime dependency); schema-derived
defaults as the single `SCHEMA_DEFAULT` source; `schema/` naming convention;
no new "selection" schema; net-selection version bump as a version-tag-only
migration; no file I/O in `finalize_migration`;
`captured_path`/`component_model`/`signal_channels` schema-only. Round 1: the
five fixes in its table above. Round 2: the four fixes in its table above.
Round 3: the whole-document, every-kind non-finite scan in its table above —
all three rounds are correctness fixes to validation this session already
claimed, not new scope.

## Contradictions and deviations logged

- **ARCH-009 and DATA-002 remain `implemented`, not `closed`** — unchanged by
  any repair round. Their exact Done-when clauses need files outside this
  session's owned write scope (`tools/pcb_trace_resistance.py`,
  `pathminer/models/scenario.py`, `pathminer/analysis/builders/mesh.py` for
  ARCH-009; an actual save/load path for DATA-002, Session 11/13/14 scope).
- **`DATA-003` and `QA-002` remain `closed`**, reassessed against all three
  repaired rounds of behavior: the version-syntax bug fixed in round 1 was a
  bug in the same migration mechanism these items already depended on;
  round-trip coverage is stronger (the whole combined document, not only the
  `SelectionModel` half), not weaker or newly in question. Rounds 2 and 3's
  findings do not touch this evidence.
- **Spec-vs-integrated-contract naming conflict** (`length_convention` vs.
  the spec's `barrel_length`): unchanged, still logged, still resolved in
  favor of the integrated contract.
- **`$schema` now added to five of the seven new schemas** (`project`,
  `captured_path`, `component_model`, `signal_channels` in round 1;
  `analysis_profile` in round 2, correcting round 1's reasoning for
  excluding it). `result.schema.json` and `run_manifest.schema.json` do not
  permit `$schema` — nothing asked for it on those two, and no schema
  behavior was widened merely to match the handoff's earlier, mistaken "all
  seven" statement — logged in both repair-round tables and in ADR-004.
- No CLI migration command, no net-level operating override: unchanged from
  the original submission.

## Tests

All commands run in the shared root venv
`/Users/Richard.Howlett/Documents/GitHub/.venv` (Python 3.12.13, pytest
9.1.1). The installed-wheel test additionally used `pip` 26.3 and, inside its
own PEP517 build-isolation environment, `setuptools` 84.2.1.

| Command | Exit | Result | Runtime |
|---|---|---|---|
| `python3 -m pytest tests/test_schema.py tests/test_migration.py` | 0 | **121 passed** (40 original + 41 round-1 + 31 round-2 + 9 round-3), 0 failed, 0 errors | 7.91s |
| `python3 -m pytest` (full suite) | 0 | **769 passed**, 0 failed, 0 errors (648 baseline + 40 original + 41 round-1 + 31 round-2 + 9 round-3) | 11.50s |
| `python3 tools/pcb_trace_resistance.py --selftest` | 0 | 118/118 checks passed | — |
| `python3 -m pytest tests/test_import_boundaries.py` | 0 | 48 passed (storage modules still respect the layer contract after all three repair rounds) | 0.42s |
| `python3 -m pytest tests/test_schema.py::test_installed_wheel_loads_every_schema_and_derives_defaults -v` | 0 | **1 passed** (included in both runs above; re-run standalone to confirm round 3's validator-scoping change doesn't affect round 1's packaging fix) | 6.80s |

The handoff JSON (`.ai/handoffs/Session_10_Claude.json`) was re-validated
against `.ai/coordination/HANDOFF_SCHEMA.json` with the `jsonschema` package
(4.26.0; dev-only check, not a runtime dependency of the package) — `VALID`.

## Known issues / dependent-session impact

- `pathminer.storage.schema` / `pathminer.storage.migration` still have **no
  production consumer** — unchanged by any repair round; closing ARCH-009
  needs that wiring.
- `captured_path` / `component_model` / `signal_channels` still have no
  domain contract or migration logic — schema-only, but validated against
  the specification's own `$schema`-bearing worked examples.
- **Session 11** (project storage, atomic writes): the same guidance as
  before, plus: `validate_document` now also rejects unsupported/malformed
  versions (not only wrong shapes), and `kicad_project`/`default_profile`
  resolve relative to the **KiCad project directory**, not to `project.json`
  (round-1 finding 5A correction) — resolve paths accordingly.
- **Session 13/14** (runner, reports): `validate_document("result", ...)` is
  now substantially stricter (embedded documents + their own version check,
  verdict/solver/effective-input semantics, non-finite-number rejection
  throughout the open-ended positions) than before either round. When
  building an `AnalysisProfile` from a document, `analysis_profile_from_document`
  / `default_analysis_profile` now both carry every domain field, including
  `name`/`fabrication_ref`/`solver_backend`/`thresholds`/`min_confidence`.

## Recommended next action

Coordinator review of this three-times-repaired handoff and the diff on
`ai/session-10-claude-schemas-migration` (base `c6ee0d3`, final `50112e5` —
repair round 3 on top of round 2's `8c2c1d7`/`4b28fe7`, on top of round 1's
`94bb00f`/`4888004`, on top of the original `b8954b7`/`8e755b2`). All five
round-1 findings, all four round-2 findings, and both round-3 findings (the
whole-document non-finite scan and the `$schema`-count documentation
correction) are fixed/corrected and regression-tested where applicable;
DATA-003/QA-002 remain closed on strengthened evidence; ARCH-009/DATA-002
remain implemented-not-closed (unchanged by any round). No merge, push,
rebase, or scope expansion was performed; only this session is marked
`READY_FOR_REVIEW` — integration status is the coordinator's call.
