# Session 12 Handoff — Immutable Runs and Portable Analysis Bundles

**Session:** 12
**AI:** Claude
**Model:** claude-sonnet-4-6
**Effort:** high
**Branch:** `ai/session-12-claude-runs-bundles`
**Base commit:** `fc71f7129f8b0dc49b2c2fc0e94f0e183f62bc30`
**Final commit:** `b928cf9aa23636d7b01445903646dedc04f70f56`
**Status:** READY_FOR_REVIEW

---

## Implementation Note (§1 of prompt)

**DATA-011** (`pathminer/storage/runs.py`) needed: sortable immutable run IDs, SHA-256 hashing of board/input/result files, path arithmetic for the `results/<run-id>/` layout, atomic manifest write (using `expected_hash=None` to enforce one-write-only immutability per S9.12), schema-validated read, and a listing function that excludes partial (no-manifest) run directories.

**DATA-010** (`pathminer/storage/bundle.py`) needed: zip-based export with checksums and path-traversal validation on every entry, verify-before-install import semantics, and proper exclusion of cache/logs.

---

## Punch-Item Status

| ID | Role | Status | Evidence |
|----|------|--------|----------|
| DATA-010 | Closure owner | implemented | `export_bundle`/`verify_bundle`/`import_bundle` implemented; 83 tests in `tests/test_bundle.py` all pass (77 through round-5 + 6 round-6 regression); round-trip test exports a populated layout and reproduces files byte-for-byte on import; path-traversal test confirms `BundleError` for `..` entries. Full Done-when ("reproduces the recorded run on another machine") depends on the headless runner (Session 13) for live execution; infrastructure complete. |
| DATA-011 | Closure owner | implemented | `generate_run_id`, `hash_file`, `hash_bytes`, `write_manifest`, `load_manifest`, `list_run_ids` implemented; 58 tests in `tests/test_run_manifest.py` all pass (54 through round-3 + 4 round-4 regression); immutability test confirms `ConflictError` on second write; schema validation tested for valid and invalid `status` values. Full Done-when ("a report can identify exactly which run produced it") depends on the report consumer (Session 20); infrastructure complete. |

**Status note:** `implemented` rather than `verified` because the Done-when clauses for both items require components from later sessions:
- DATA-010: "an imported bundle validates and reproduces the recorded run on another machine" — requires the headless runner (Session 13) to produce actual run artefacts for end-to-end proof.
- DATA-011: "a report can identify exactly which run produced it" — requires the report consumer (Session 20) to demonstrate round-trip identity.

The storage layer itself is complete and fully tested.

---

## Repair Round 6 (Coordinator Re-Review)

Three related defects in the alternate-case collision detection, all from the same root: the round-5 check used `lower_dest != dest and lower_dest.exists()`, which missed cases where the incoming path was already all-lowercase (so `lower_dest == dest` and the guard never fires).

**Defect 1 — Incoming lowercase / existing mixed-case:** `profiles/myprofile.json` incoming when `profiles/MyProfile.json` exists. `comparison_key == archive_path` so `lower_dest == dest` → check skipped. On Linux a second file was created.

**Defect 2 — Parent-directory aliases:** `Profiles/NewProfile.json` incoming when `profiles/` exists. The round-5 check only inspected the FINAL filename via `os.listdir(lower_dest.parent)`; parent-directory components were not checked. On Linux `lower_dest.exists()` was False (the directory path didn't match case-sensitively), so the check didn't fire.

**Defect 3 — Run ID lowercase alias:** `results/2026-12-01t07.../manifest.json` incoming when `results/2026-12-01T07.../` already existed. Same as Defect 1 — archive path already all-lowercase.

**Fix:** Replaced the `os.listdir(lower_dest.parent)` filename-only check with `_check_alternate_case_collision()`, a new helper that walks every POSIX path component from `target_root` downwards using `os.listdir()` at each level to retrieve ACTUAL on-disk entry names. Rejects when any existing entry matches case-insensitively but not exactly — regardless of which direction the case difference goes (incoming mixed / existing lower, or incoming lower / existing mixed) and regardless of which component differs (filename, subdirectory, or top-level directory). Works symmetrically on case-sensitive (Linux) and case-insensitive (macOS) hosts without relying on `lower_dest.exists()` or `samefile()`.

**Regression tests:** `test_regression_round6_incoming_mixed_case_existing_lowercase_rejected`, `test_regression_round6_incoming_lowercase_existing_mixed_case_rejected`, `test_regression_round6_incoming_alt_mixed_case_existing_mixed_case_rejected`, `test_regression_round6_parent_directory_alias_rejected`, `test_regression_round6_run_id_lowercase_alias_rejected`, `test_regression_round6_exact_case_reimport_mixed_case_profile_succeeds`. All rejection tests assert destination unchanged using `os.listdir()` for actual on-disk names.

---

## Repair Round 5 (Coordinator Re-Review)

Two case-handling defects introduced or exposed by round 4. Regression tests added before each fix.

### Defect 1 — import_bundle lowercased destination paths

**Root cause:** Round 4 installed every archive entry to `archive_path.lower()` destinations so that run IDs with uppercase `T` separators (e.g. `2026-12-01T07-07-58-abc12345`) were installed as `2026-12-01t07-07-58-abc12345`, causing `load_manifest` to fail on round-trip because the on-disk directory name differed from `manifest["run_id"]`.

**Fix:** Use original `archive_path` for the installation destination. Use `comparison_key = archive_path.lower()` only for classification and collision detection (never as the destination path). Extract `run_id_in_archive` from the original `archive_path` parts, not the lowercased parts.

### Defect 2 — endswith(".json") missed uppercase extensions

**Root cause:** `_verify_zip` only parsed JSON for entries where `archive_path.endswith(".json")` (lowercase), so `RESULTS/run/MANIFEST.JSON` bypassed JSON parsing, schema classification, and schema validation. An entry containing `{}` passed `verify_bundle` without error.

**Fix:** Use `archive_path.lower().endswith(".json")` so all case variants of `.json` extensions receive identical parsing and schema validation.

### Alternate-case collision detection (new, round 5)

Added pre-flight check in `import_bundle` using `os.listdir()` on the parent directory to get the ACTUAL on-disk filename. If the existing on-disk filename differs in case from the archive entry filename, the import is rejected. `os.listdir()` is used rather than `Path.exists()`/`samefile()` because on macOS (case-insensitive FS) both return True for any case variant of an existing file, making them unable to distinguish a reimport of the same file from a genuine case collision.

**Regression tests:** `test_regression_round5_run_import_preserves_run_id_case`, `test_regression_round5_identical_reimport_preserves_run_id`, `test_regression_round5_mixed_case_profile_survives_import`, `test_regression_round5_alternate_case_existing_profile_rejected`, `test_regression_round5_alternate_case_completed_run_path_rejected`, `test_regression_round5_uppercase_json_extension_rejected`

---

## Repair Round 4 (Coordinator Re-Review)

Three areas repaired. Regression tests added for each before fixing.

### Area 1 — Case-insensitive archive aliases

**Defects fixed:**
- `_classify_archive_path` compared archive paths with exact-case equality; `RESULTS/rid/manifest.json` returned `None` and was never schema-validated → now normalises `archive_path` to lowercase before all comparisons; `results/rid/manifest.json` is correctly classified as `"run_manifest"` regardless of case
- Case-insensitive duplicates (e.g. `project.json` + `PROJECT.JSON`) were not detected; on case-insensitive filesystems one would silently overwrite the other → `_verify_zip` now builds a `lowercase_seen` set alongside the existing exact-duplicate check; any entry whose lowercased name is already in the set raises `BundleError`
- Application-policy check (`archive_path == "project.json"`) was case-sensitive → changed to `archive_path.lower() == "project.json"`
- Lowercasing `archive_path` for `dir_run_id` extraction broke run-ID identity: `2026-12-01T07-07-58-…` became `2026-12-01t07-07-58-…` → `dir_run_id` is now extracted from the ORIGINAL `archive_path`; lowercase is used only for classification and policy comparisons
- `bundled_checksums` now keyed by `entry["path"].lower()` for case-insensitive lookup; `import_bundle` installs to `archive_path.lower()` destinations for consistent on-disk layout

**Regression tests:** `test_regression_case_insensitive_archive_duplicate_rejected`, `test_regression_uppercase_results_manifest_classified`

### Area 2 — Input-reference aliases before dependency checks

**Defects fixed:**
- Input-hash dependency check used `startswith("profiles/")` on the raw key; `"./profiles/absent.json"` did not match and the missing bundled file was silently accepted → introduced `_canonicalize_input_ref(key)` which strips empty and `.` components, rejects `..` traversal, backslashes, and absolute paths, then joins the remaining parts; the check is now applied to the canonicalised, lowercased form
- `_validate_run_manifest` rejected backslashes in `input_hashes` keys but not `.` path components (including leading `./` prefix) → validation now also rejects any component equal to `"."`

**Regression tests:** `test_regression_input_hash_dot_prefix_bypasses_dependency_check`

### Area 3 — Package/solver provenance

**Defects fixed:**
- A succeeded manifest without `package_version` was accepted; S9.11 requires tool, package, schema, and solver versions → `package_version` added to `_REQUIRED_NON_EMPTY["succeeded"]` (must be a non-empty string)
- `solver_version` was not required at all; S9.11 requires solver version (may be empty when solver is not version-controlled) → `solver_version` added to `_REQUIRED_PRESENT["succeeded"]` (must be present, may be `""`)
- Both checks are enforced by `_validate_run_manifest`, so they apply on write, read, and bundle verification

**Regression tests:** `test_regression_run_manifest_missing_package_version_rejected_by_verify`, plus 3 additional tests in `test_run_manifest.py` covering write/load paths

---

## Repair Round 3 (Coordinator Re-Review)

Three areas repaired. Regression tests added for each.

### Area 1 — Apply shared application validation during bundle verification

**Defects fixed:**
- `_verify_zip` only checked run manifest identity (run_id vs dir name); other application rules (absolute board_path, missing provenance, board_path required) were not enforced → replaced hand-written identity check with `_runs._validate_run_manifest(doc, dir_run_id=...)`, which applies the full shared validation path (identity + path safety + provenance)
- `_verify_zip` only checked `kicad_project` in `project.json`; `default_profile` was not checked → expanded to check all `_PROJECT_APP_PATH_FIELDS` (`kicad_project`, `default_profile`)
- `_verify_zip` did not verify input-hash dependencies; a bundle could list a profile file in `input_hashes` that was absent from the bundle → added input-hash dependency check: for each run manifest, project-local files in `input_hashes` (profiles/, selections/, paths/, components/, signals/) must be present in the bundle with matching checksums

**Regression tests:** `test_regression_run_manifest_app_validation_in_verify`, `test_regression_run_manifest_missing_board_path_rejected_by_verify`, `test_regression_project_default_profile_absolute_rejected`, `test_regression_input_hash_missing_bundled_file_rejected`, `test_regression_input_hash_bundled_file_hash_mismatch_rejected`

### Area 2 — Complete portable path handling

**Defects fixed:**
- `_safe_archive_path` split on backslashes but did not reject them; `profiles\default.json` passed silently → now rejects any path containing a backslash (the canonical archive format uses POSIX forward slashes only)
- `_safe_archive_path` did not detect Windows drive-relative paths like `C:relative.json`; `ntpath.isabs` returns False for these → now explicitly rejected (len >= 2, `path[1] == ':'`, `path[0].isalpha()`)
- `create_run_dir` only checked run directory containment inside `results/`; if `results/` itself was a symlink outside the project, runs were written outside the project → now checks `results_dir.resolve()` is within `layout.root.resolve()` BEFORE mkdir
- `create_run_dir` did not detect symlink aliases inside `results/` (e.g. `results/alias` → `results/actual`); the resolved path was inside `results/` but the name differed → after mkdir, now verifies `resolved.parent == results_resolved` AND `resolved.name == run_id`

**Regression tests:** `test_regression_safe_archive_path_rejects_backslash`, `test_regression_safe_archive_path_rejects_drive_relative`, `test_regression_results_dir_symlink_escapes_project_root_rejected`, `test_regression_run_alias_inside_results_rejected`

### Area 3 — Finish provenance contract

**Defects fixed:**
- `board_path` was not in `_REQUIRED_NON_EMPTY['succeeded']`; a succeeded manifest with `board_hash` but no `board_path` was silently accepted → `board_path` added to `_REQUIRED_NON_EMPTY['succeeded']`; enforced on both write and read

**Regression tests:** `test_regression_succeeded_requires_board_path`, `test_regression_load_manifest_rejects_missing_board_path`

---

## Repair Round 2 (Coordinator Re-Review)

Four defect groups were repaired. Regression tests added for each.

### Group 1 — Import failure recovery

**Defects fixed:**
- `staged = []` before rename loop cleared cleanup list; temp files left on disk if `os.replace` failed → removed the clear; `renamed_count` tracked during rename loop so except handler cleans unfinished temps
- No restoration of overwritten destinations on partial failure → prior content captured before staging; atomically restored on failure via temp-file rename

**Regression tests:** `test_regression_rename_failure_cleans_temps_and_restores`

### Group 2 — Canonical paths + symlink containment

**Defects fixed:**
- `_safe_archive_path` did not reject `.` components → now rejects them (blocks `./project.json` aliasing `project.json`)
- Added `_canonical_archive_path`: superset of `_safe_archive_path`; also rejects empty components from redundant slashes; used in `_verify_zip`
- `create_run_dir` did not check resolved path after `mkdir` → now checks `run_dir.resolve().is_relative_to(layout.results_dir.resolve())`
- `export_bundle` only checked direct symlinks; a regular file inside a symlinked parent directory escaped → now checks ALL files via `resolve().is_relative_to(layout_root)`

**Regression tests:** `test_regression_noncanonical_path_alias_rejected`, `test_regression_create_run_dir_symlink_escape_rejected`, `test_regression_export_symlinked_parent_directory_rejected`

### Group 3 — Bundle content policy

**Defects fixed:**
- `_verify_zip` did not require `project.json` or schema files → required-entries check added after per-entry loop
- `results/*/result.json` was not classified for schema validation → added `"result"` to `_classify_archive_path`
- `project.json`'s `kicad_project` field not checked for absolute paths in bundle → added check in `_verify_zip`
- Run manifest `run_id` not verified against archive directory name → identity check added in `_verify_zip`
- Whole-run immutability only protected `manifest.json`; other run files could be modified → ALL files in `results/<run-id>/` now protected once `manifest.json` exists on disk

**Regression tests:** `test_regression_empty_entries_requires_project_and_schemas`, `test_regression_result_json_empty_object_rejected`, `test_regression_project_absolute_kicad_project_rejected`, `test_regression_run_manifest_identity_mismatch_rejected`, `test_regression_new_file_addition_to_completed_run_rejected`, `test_regression_different_content_in_completed_run_rejected`

### Group 4 — Shared validation path

**Defects fixed:**
- `write_manifest` validated schema inside `atomic_write_json` AFTER `create_run_dir`; schema failures left empty directories on disk → added `_validate_run_manifest()` called from `_check_manifest_before_write` BEFORE directory creation
- `load_manifest` only schema-validated; tampered manifests with wrong `run_id`, absolute paths, or missing provenance were silently loaded → `_validate_run_manifest(doc, dir_run_id=dir_run_id)` now called on read
- `succeeded` provenance requirements incomplete; missing: `backend` (non-empty), `input_hashes`, `schema_versions`, `settings`, `runtime_s` (must be present) → `_REQUIRED_FOR_STATUS` replaced with `_REQUIRED_NON_EMPTY` + `_REQUIRED_PRESENT`

**Regression tests:** `test_regression_no_filesystem_mutation_on_schema_failure`, `test_regression_load_manifest_rejects_identity_mismatch`, `test_regression_load_manifest_rejects_absolute_board_path`, `test_regression_load_manifest_rejects_missing_provenance`, `test_regression_succeeded_requires_backend`, `test_regression_succeeded_requires_input_hashes`, `test_regression_succeeded_requires_schema_versions`, `test_regression_succeeded_requires_settings`, `test_regression_succeeded_requires_runtime_s`

---

## Repair Round 1 (Coordinator Review)

Five defect groups were repaired. Regression tests added for each.

### Group 1 — Bundle content validation (bundle.py)

**Defects fixed:**
- `verify_bundle` accepted malformed JSON entries with correct checksums → now rejects with `BundleError("invalid JSON in ...")`
- `verify_bundle` accepted `bundle_manifest.json` with unsupported `schema_version` → new `_validate_bundle_manifest_shape` checks version and rejects unknowns
- `verify_bundle` did not validate enclosed `.json` entries against their registered schemas → `_classify_archive_path` + `validate_document` now called per entry
- Duplicate zip entry names were not detected → checked before checksum verification

**Regression tests:** `test_regression_malformed_json_entry_valid_checksum_rejected`, `test_regression_unsupported_bundle_manifest_version_rejected`, `test_regression_enclosed_json_fails_schema_rejected`, `test_regression_duplicate_zip_entry_names_rejected`

### Group 2 — Path containment (runs.py + bundle.py)

**Defects fixed (runs.py):**
- `run_dir_for` / `create_run_dir` performed no run_id validation → `_validate_run_id` now called first; rejects empty, separator-containing, absolute, and `..`/`.` IDs

**Defects fixed (bundle.py):**
- `_safe_archive_path` used `Path(path_str).is_absolute()` which misses Windows absolute paths on POSIX → now uses `posixpath.isabs` + `ntpath.isabs`; also splits on `\\` to catch backslash-traversal sequences
- `import_bundle` did not check destination containment after symlink resolution → `dest.resolve()` checked against `target_layout.root.resolve()`

**Regression tests:** `test_regression_run_id_traversal_rejected`, `test_regression_run_id_with_slash_rejected`, `test_regression_run_id_with_backslash_rejected`, `test_regression_run_id_empty_rejected`, `test_regression_run_id_dotdot_rejected`, `test_regression_run_dir_for_validates_run_id`, `test_regression_safe_archive_path_rejects_windows_absolute`, `test_regression_safe_archive_path_rejects_backslash_traversal`, `test_regression_safe_archive_path_rejects_nested_backslash_traversal`, `test_regression_import_bundle_symlink_escape_rejected`

### Group 3 — Atomic import, immutable manifests (bundle.py)

**Defects fixed:**
- `import_bundle` reopened the zip after `verify_bundle` (TOCTOU) → now opens zip once, verifies, reads all bytes into memory, closes zip; installation uses only in-memory bytes
- `import_bundle` with `overwrite=True` could replace `results/*/manifest.json` with different content → immutable manifest guard added: identical content silently skipped; different content raises `BundleError`
- `import_bundle` wrote directly with `dest.write_bytes()` (not atomic) → staged to temp siblings via `mkstemp` + `fsync`, then `os.replace`; temp files cleaned on failure

**Regression tests:** `test_regression_import_refuses_different_manifest_replacement`, `test_regression_import_allows_identical_manifest_reimport`

### Group 4 — Run identity / metadata (runs.py + schema)

**Defects fixed:**
- `write_manifest` accepted `run_id` kwarg + mismatched `manifest["run_id"]` → `_check_manifest_before_write` enforces consistency before filesystem access
- `write_manifest` accepted absolute `board_path` → rejected via `_is_absolute_path` (checks both POSIX and Windows forms)
- `write_manifest` accepted absolute `input_hashes` keys → same check per key
- `write_manifest` accepted a minimal four-field `succeeded` manifest → `_REQUIRED_FOR_STATUS` enforces `board_hash`, `result_hash`, `tool_version` for `succeeded`; `board_hash`, `tool_version` for `failed`
- `settings` field rejected by `additionalProperties: false` → added to `schema/run_manifest.schema.json`

**Regression tests:** `test_regression_run_id_kwarg_mismatch_rejected`, `test_regression_absolute_board_path_rejected`, `test_regression_windows_absolute_board_path_rejected`, `test_regression_absolute_input_hash_key_rejected`, `test_regression_succeeded_without_provenance_rejected`, `test_regression_failed_without_provenance_rejected`, `test_regression_succeeded_with_provenance_accepted`, `test_regression_settings_field_accepted`

### Group 5 — Export consistency (bundle.py)

**Defects fixed:**
- `"schemas"` was in `_BUNDLED_SUBDIRS`, causing duplicate archive paths when a project-local `.pathminer/schemas/` was present → removed from `_BUNDLED_SUBDIRS`; canonical `SCHEMA_DIR` schemas are always used
- Export collected only `manifest.json` + `result.json` from run dirs → `_collect_dir(run_dir, ...)` now collects all files recursively (maps/, diagnostics, etc.)
- Source symlinks escaping `layout.root` during export were silently included → now rejected with `BundleError`

**Regression tests:** `test_regression_no_duplicate_archive_paths_on_export`, `test_regression_export_import_reexport_roundtrip_valid`, `test_regression_export_includes_all_run_files`

---

## Files Changed

**Added:**

- `pathminer/storage/runs.py` — DATA-011 implementation (v0.5 — repair round 4)
- `pathminer/storage/bundle.py` — DATA-010 implementation (v0.7 — repair round 6)
- `tests/test_run_manifest.py` — 58 tests (54 through round-3 + 4 round-4 regression)
- `tests/test_bundle.py` — 83 tests (77 through round-5 + 6 round-6 regression)

**Modified:**

- `schema/run_manifest.schema.json` — added `settings` property (Group 4 repair)

---

## APIs and Schemas Changed

**Public APIs (`pathminer.storage.runs`):**
- `RunStorageError`, `MANIFEST_FILE_NAME`
- `generate_run_id(*, _now=None) -> str`
- `hash_file(path) -> str`
- `hash_bytes(data: bytes) -> str`
- `run_dir_for(layout, run_id) -> Path` — now validates run_id before path arithmetic
- `create_run_dir(layout, run_id) -> Path` — round 3: project-root containment + alias check
- `write_manifest(layout, manifest, *, run_id=None) -> Path` — now enforces run_id consistency, relative paths, completed-run provenance including board_path
- `load_manifest(run_dir) -> Dict`
- `list_run_ids(layout) -> List[str]`

**Public APIs (`pathminer.storage.bundle`):**
- `BundleError`, `BUNDLE_MANIFEST_NAME`, `BUNDLE_EXTENSION`
- `export_bundle(layout, out_path, *, run_ids, include_results, include_reports, tool_version)` — no duplicate paths; all run-dir files collected
- `verify_bundle(bundle_path) -> Dict` — now validates bundle_manifest shape/version, enclosed JSON, registered schemas; round 3: full application rules via `_validate_run_manifest`, all app-path fields in project.json, input-hash dependency check, backslash/drive-relative path rejection; round 4: case-insensitive duplicate detection, `_classify_archive_path` lowercase normalisation, `_canonicalize_input_ref` for input-hash dependency check; round 5: `lower().endswith(".json")` so uppercase extensions (e.g. `.JSON`) receive schema validation
- `import_bundle(bundle_path, target_layout, *, overwrite=False) -> Dict` — single-open, staged atomic writes, immutable manifest guard, symlink containment; round 5: destination is original `archive_path` (preserves run ID case); `comparison_key = archive_path.lower()` for classification only; round 6: component-by-component alternate-case collision detection via `_check_alternate_case_collision()` (new helper using `os.listdir()` per level, symmetric in both directions, catches parent-directory aliases and run-ID aliases)

**Schemas changed:**
- `schema/run_manifest.schema.json` — added `settings` object property (Group 4 repair). Round 4: no schema changes — `package_version` and `solver_version` were already in the schema; only the Python validation code was tightened to require them for `succeeded` runs.

---

## Tests

| Command | Exit code | Result | Runtime |
|---------|-----------|--------|---------|
| `python3.12 -m pytest -q tests/test_run_manifest.py tests/test_bundle.py` | 0 | 141 passed, 1 warning in 2.22s (58 test_run_manifest.py + 83 test_bundle.py; round 6 +6) | 2.22s |
| `python3.12 -m pytest` | 0 | 973 passed, 1 warning in 24.69s | 24.69s |
| `python3.12 tools/pcb_trace_resistance.py --selftest` | 0 | 118/118 checks passed | — |

**Baseline (pre-change):** 896 tests passed. **Post round 1:** 923 passed (+27). **Post round 2:** 942 passed (+19). **Post round 3:** 953 passed (+11). **Post round 4:** 961 passed (+8). **Post round 5:** 967 passed (+6). **Post round 6:** 973 passed (+6, 0 regressions).

**Warning:** `zipfile: UserWarning: Duplicate name: 'project.json'` — raised by Python's zipfile module when the regression test deliberately writes a duplicate entry to validate detection. Expected; not a product warning.

---

## Decisions

1. **Run ID format:** `YYYY-MM-DDTHH-MM-SS-<uuid4[:8]>` — sortable chronologically; 8-hex suffix provides adequate collision resistance at single-workstation scale.
2. **Immutability enforcement:** `atomic_write_json(..., expected_hash=None)` asserts "must not already exist". Reuses the existing `ConflictError` path rather than adding a new exception type.
3. **Bundle manifest validated programmatically:** `bundle_manifest.json` is an internal zip document, not a `.pathminer/` persisted file. Validated in `_validate_bundle_manifest_shape` and `_verify_zip` rather than via the schema registry (which would require modifying `schema.py`, outside this session's write scope). `canonical_json` used for deterministic serialisation.
4. **`_safe_archive_path` on both export and import:** validated on export (before reading file data) and again inside `_verify_zip` on import — defense-in-depth.
5. **`schemas/` excluded from `_BUNDLED_SUBDIRS`:** canonical `SCHEMA_DIR` schemas are always exported, so the project-local `.pathminer/schemas/` copy would create duplicates on re-export (Group 5 repair).
6. **`include_results=False` by default:** Results/reports can be voluminous and may contain machine-specific paths in result content. Callers opt in explicitly.
7. **Single-open import:** The zip is opened once; `_verify_zip` verifies and all bytes are read into memory before the archive is closed. Installation uses only the verified in-memory bytes, eliminating TOCTOU between verify and install (Group 3 repair).

---

## Assumptions

- `pathminer.storage.schema.SCHEMA_DIR` and `SCHEMA_FILES` correctly locate all registered schema files; `bundle.py` imports these to populate the `schemas/` archive entry.
- `result.json` (a future session's deliverable) is included in bundle exports only if it exists in the run directory; the import side is agnostic to its absence.
- The `maps/` subdirectory (S9.11) is not yet produced by any session; `_collect_dir` picks it up automatically when it exists.

---

## Deviations

- `schema/run_manifest.schema.json` was modified (Group 4 repair) to add the `settings` field. This is listed as "modified" rather than "none"; it is within the Session 12 write scope as specified in the coordinator repair instruction.

---

## Known Issues

None introduced by this session. The pre-existing excluded tests are not present under Python 3.12 / pytest 9.x (all 923 tests pass with no exclusions needed).

---

## Dependent-Session Impact

- **Session 13 (Headless runner):** `write_manifest` and `generate_run_id` from `pathminer.storage.runs` are the intended integration points. For a succeeded run, `write_manifest` requires: `board_path` (non-empty relative path), `board_hash`, `result_hash`, `tool_version`, `backend`, `package_version` (all non-empty), `solver_version` (may be `""`), plus `input_hashes`, `schema_versions`, `settings`, `runtime_s` (must be present). `input_hashes` keys must be canonical relative POSIX paths — no leading `./`, no `..` components, no backslashes, not absolute.
- **Session 20 (Reports/Diagnostics/diagnostic bundles):** `export_bundle` / `import_bundle` are the intended CLI-layer entry points for `pathminer bundle export/import` (AUTO-001). `verify_bundle` is standalone.
- **No breaking changes** to any existing API or schema.

---

## Recommended Next Action

Coordinator integration review. 4 changed files (runs.py, bundle.py, both test files), 973 clean passing tests, 0 regressions, legacy selftest 118/118.
