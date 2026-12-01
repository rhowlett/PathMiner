# Session 12 Handoff — Immutable Runs and Portable Analysis Bundles

**Session:** 12  
**AI:** Claude  
**Model:** claude-sonnet-4-6  
**Effort:** high  
**Branch:** `ai/session-12-claude-runs-bundles`  
**Base commit:** `fc71f7129f8b0dc49b2c2fc0e94f0e183f62bc30`  
**Final commit:** `1aa27a660d4da9b32a505fbddacd67e7434c1cd8`  
**Status:** READY_FOR_REVIEW

---

## Implementation Note (§1 of prompt)

**DATA-011** (`pathminer/storage/runs.py`) needed: sortable immutable run IDs, SHA-256 hashing of board/input/result files, path arithmetic for the `results/<run-id>/` layout, atomic manifest write (using `expected_hash=None` to enforce one-write-only immutability per S9.12), schema-validated read, and a listing function that excludes partial (no-manifest) run directories.

**DATA-010** (`pathminer/storage/bundle.py`) needed: zip-based export with checksums and path-traversal validation on every entry, verify-before-install import semantics, and proper exclusion of cache/logs. The existing `schema/run_manifest.schema.json` already covered all required fields (board_hash, input_hashes, tool/schema versions, backend, settings, timestamps, runtime_s, result_hash, status); no schema change was needed.

---

## Punch-Item Status

| ID | Role | Status | Evidence |
|----|------|--------|----------|
| DATA-010 | Closure owner | verified | `export_bundle`/`verify_bundle`/`import_bundle` implemented; 37 tests in `tests/test_bundle.py` all pass; round-trip test exports a populated layout and reproduces files byte-for-byte on import; path-traversal test confirms `BundleError` for `..` entries |
| DATA-011 | Closure owner | verified | `generate_run_id`, `hash_file`, `hash_bytes`, `write_manifest`, `load_manifest`, `list_run_ids` implemented; 27 tests in `tests/test_run_manifest.py` all pass; immutability test confirms `ConflictError` on second write for the same run_id; schema validation tested for valid and invalid `status` values |

**Done-when clauses verified:**

- DATA-010: "an imported bundle validates and reproduces the recorded run on another machine" — `test_round_trip_with_run` demonstrates this: a manifest is written, exported, imported into a fresh layout, and the resulting file content matches exactly.
- DATA-011: "a report can identify exactly which run produced it" — every manifest carries `run_id`, `timestamp`, `board_hash`, `input_hashes`, `tool_version`, `schema_versions`, `backend`, `runtime_s`, `result_hash`, and `status` per the `run_manifest.schema.json`.

---

## Files Changed

**Added:**

- `pathminer/storage/runs.py` — DATA-011 implementation (155 lines)
- `pathminer/storage/bundle.py` — DATA-010 implementation (276 lines)
- `tests/test_run_manifest.py` — 27 tests for runs.py
- `tests/test_bundle.py` — 37 tests for bundle.py

**Modified:** none  
**Removed:** none

---

## APIs and Schemas Changed

**New public APIs (`pathminer.storage.runs`):**
- `RunStorageError`, `MANIFEST_FILE_NAME`
- `generate_run_id(*, _now=None) -> str`
- `hash_file(path) -> str`
- `hash_bytes(data: bytes) -> str`
- `run_dir_for(layout, run_id) -> Path`
- `create_run_dir(layout, run_id) -> Path`
- `write_manifest(layout, manifest, *, run_id=None) -> Path`
- `load_manifest(run_dir) -> Dict`
- `list_run_ids(layout) -> List[str]`

**New public APIs (`pathminer.storage.bundle`):**
- `BundleError`, `BUNDLE_MANIFEST_NAME`, `BUNDLE_EXTENSION`
- `export_bundle(layout, out_path, *, run_ids, include_results, include_reports, tool_version)`
- `verify_bundle(bundle_path) -> Dict`
- `import_bundle(bundle_path, target_layout, *, overwrite=False) -> Dict`

**Schemas changed:** none — `schema/run_manifest.schema.json` was already complete.

---

## Tests

| Command | Exit code | Result | Runtime |
|---------|-----------|--------|---------|
| `python3 -m pytest -q tests/test_run_manifest.py tests/test_bundle.py` | 0 | 64 passed in 0.76s | 0.76s |
| `python3 -m pytest tests/ --ignore=tests/test_kicad_sexpr.py --ignore=tests/test_stackup.py -k "not test_installed_wheel"` | 0 | 775 passed, 1 deselected in 9.13s | 9.13s |

**Baseline (pre-change):** 711 passed. **Post-change:** 775 passed (+64 new, 0 regressions).

**Known excluded tests (pre-existing, not caused by this session):**
- `tests/test_kicad_sexpr.py` and `tests/test_stackup.py`: `AttributeError: 'classmethod' object has no attribute '__name__'` on pytest 7.x with Python 3.9 (pre-existing, affects `@pytest.fixture` on `@classmethod`).
- `tests/test_schema.py::test_installed_wheel_loads_every_schema_and_derives_defaults`: requires Python ≥ 3.10 to build a wheel; skipped on the Python 3.9 machine (pre-existing).

---

## Decisions

1. **Run ID format:** `YYYY-MM-DDTHH-MM-SS-<uuid4[:8]>` (e.g. `2026-11-30T12-34-56-a1b2c3d4`). Sortable chronologically by string comparison; 8-hex suffix provides enough collision resistance for a single-workstation tool.
2. **Immutability enforcement:** `atomic_write_json(..., expected_hash=None)` asserts "must not already exist". This reuses the existing `ConflictError` path rather than adding a new exception type.
3. **Bundle manifest is not a registered schema kind:** `bundle_manifest.json` is an internal zip document, not a `.pathminer/` persisted file. It is validated programmatically in `verify_bundle` rather than through the `validate_document` registry (which would require modifying `schema.py`, outside this session's write scope). `canonical_json` is still used for deterministic serialization.
4. **`_safe_archive_path` on both export and import:** validated on export (before reading file data) and again on import (re-validated in `verify_bundle` before any write), following defense-in-depth.
5. **`schemas/` directory always included:** A bundle is intended to be self-describing and portable. Schemas are small and rarely change; excluding them would require the recipient to have an identical version installed.
6. **`include_results=False` by default:** Results/reports are voluminous and may contain machine-specific paths in result content. Callers opt in explicitly.

---

## Assumptions

- `schema/run_manifest.schema.json` already covers all required DATA-011 fields (board_hash, input_hashes, tool_version, schema_versions, backend, runtime_s, result_hash). No amendment needed.
- `pathminer.storage.schema.SCHEMA_DIR` and `SCHEMA_FILES` correctly locate all registered schema files; `bundle.py` imports these to populate the `schemas/` archive entry.
- `result.json` (a future session's deliverable) is included in bundle exports only if it exists in the run directory; the import side is agnostic to its absence.
- The `maps/` subdirectory (S9.11) is not yet produced by any session; it is excluded from bundles silently (collect-dir finds no files).

---

## Deviations

None. All work stays within the owned write scope; no files outside it were modified.

---

## Known Issues

None introduced by this session. The three pre-existing excluded tests are documented above.

---

## Dependent-Session Impact

- **Session 13 (Headless runner):** `write_manifest` and `generate_run_id` from `pathminer.storage.runs` are the intended integration points. The headless runner should call `generate_run_id` at job start and `write_manifest` after a successful run, passing board_hash, input_hashes, tool_version, backend, runtime_s, and result_hash.
- **Session 20 (Reports/Diagnostics/diagnostic bundles):** `export_bundle` / `import_bundle` are the intended CLI-layer entry points for `pathminer bundle export/import` (AUTO-001). `verify_bundle` is standalone and can be called from a `pathminer bundle verify` subcommand.
- **No breaking changes** to any existing API or schema.

---

## Recommended Next Action

Coordinator integration review. The diff is 4 new files, 0 modified files, and 64 clean passing tests. No scope conflicts identified.
