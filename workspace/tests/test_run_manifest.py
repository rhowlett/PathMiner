"""Tests for pathminer.storage.runs — DATA-011 immutable run manifests.

Coverage:
- generate_run_id: format, uniqueness, sortability, deterministic override.
- hash_file / hash_bytes: known SHA-256 vectors.
- run_dir_for: pure path arithmetic.
- create_run_dir: idempotent directory creation.
- write_manifest: happy path, schema validation, immutability guard.
- load_manifest: accepts run-dir or manifest-file path.
- list_run_ids: returns only dirs with manifest.json, sorted.
- Failure cases: missing run_id, invalid manifest schema fields.

Regression tests (repair round — Groups 2 & 4):
- Group 2: run_id traversal, absolute, separator injection rejected.
- Group 4: run_id kwarg/field mismatch; absolute board_path/input_hash keys;
  succeeded/failed manifests missing required provenance fields; settings field
  accepted without schema rejection.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pathminer.storage.json_store import ConflictError
from pathminer.storage.project import init_project
from pathminer.storage.runs import (
    MANIFEST_FILE_NAME,
    RunStorageError,
    create_run_dir,
    generate_run_id,
    hash_bytes,
    hash_file,
    list_run_ids,
    load_manifest,
    run_dir_for,
    write_manifest,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def kicad_pro(tmp_path: Path) -> Path:
    p = tmp_path / "Board.kicad_pro"
    p.write_text("{}")
    return p


@pytest.fixture()
def layout(kicad_pro: Path):
    from pathminer.storage.project import init_project

    return init_project(kicad_pro)


def _minimal_manifest(run_id: str) -> dict:
    # Uses "cancelled" because that status has no extra provenance requirements.
    # (Group 4 repair: "succeeded" now requires board_hash, result_hash, tool_version;
    #  "failed" requires board_hash, tool_version.  Using "cancelled" keeps helper
    #  fixtures minimal and unambiguous.)
    return {
        "schema_version": "1.0",
        "run_id": run_id,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "cancelled",
    }


def _succeeded_manifest(run_id: str) -> dict:
    """Minimal valid manifest for a completed 'succeeded' run (round 4: adds
    package_version and solver_version to the round-3 required fields)."""
    return {
        "schema_version": "1.0",
        "run_id": run_id,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "succeeded",
        "board_path": "board/MyBoard.kicad_pcb",
        "board_hash": "abc123",
        "result_hash": "def456",
        "tool_version": "0.14.0",
        "backend": "dense",
        "package_version": "0.14.0",
        "input_hashes": {},
        "schema_versions": {"run_manifest": "1.0"},
        "settings": {},
        "runtime_s": 1.23,
        "solver_version": "",
    }


# ---------------------------------------------------------------------------
# generate_run_id
# ---------------------------------------------------------------------------


_RUN_ID_PATTERN = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-[0-9a-f]{8}$"
)


def test_generate_run_id_format():
    rid = generate_run_id()
    assert _RUN_ID_PATTERN.match(rid), f"unexpected format: {rid!r}"


def test_generate_run_id_uniqueness():
    ids = {generate_run_id() for _ in range(50)}
    # Practically all 50 must be unique; the 8-hex suffix makes collision
    # negligibly unlikely within the same UTC second.
    assert len(ids) == 50


def test_generate_run_id_sortable():
    dt1 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    dt2 = datetime(2026, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
    # With an injected fixed _now the timestamp portion is identical between
    # calls; UUIDs alone may not sort correctly, so we just verify that two
    # IDs from strictly earlier/later times sort correctly.
    rid1 = generate_run_id(_now=dt1)
    rid2 = generate_run_id(_now=dt2)
    assert rid1 < rid2


def test_generate_run_id_deterministic_override():
    dt = datetime(2026, 11, 30, 12, 34, 56, tzinfo=timezone.utc)
    rid = generate_run_id(_now=dt)
    assert rid.startswith("2026-11-30T12-34-56-"), rid


# ---------------------------------------------------------------------------
# hash_file / hash_bytes
# ---------------------------------------------------------------------------


def test_hash_bytes_known_vector():
    # sha256("") = e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
    assert hash_bytes(b"") == hashlib.sha256(b"").hexdigest()


def test_hash_bytes_content():
    data = b"hello, PathMiner"
    assert hash_bytes(data) == hashlib.sha256(data).hexdigest()


def test_hash_file_matches_bytes(tmp_path: Path):
    f = tmp_path / "data.bin"
    f.write_bytes(b"test content")
    assert hash_file(f) == hash_bytes(b"test content")


def test_hash_file_missing_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        hash_file(tmp_path / "nonexistent.bin")


# ---------------------------------------------------------------------------
# run_dir_for
# ---------------------------------------------------------------------------


def test_run_dir_for_pure_path_arithmetic(layout):
    rid = "2026-11-30T00-00-00-deadbeef"
    expected = layout.results_dir / rid
    assert run_dir_for(layout, rid) == expected


# ---------------------------------------------------------------------------
# create_run_dir
# ---------------------------------------------------------------------------


def test_create_run_dir_creates_directory(layout):
    rid = generate_run_id()
    d = create_run_dir(layout, rid)
    assert d.is_dir()


def test_create_run_dir_idempotent(layout):
    rid = generate_run_id()
    d1 = create_run_dir(layout, rid)
    d2 = create_run_dir(layout, rid)  # second call must not raise
    assert d1 == d2
    assert d1.is_dir()


# ---------------------------------------------------------------------------
# write_manifest / load_manifest
# ---------------------------------------------------------------------------


def test_write_manifest_happy_path(layout):
    rid = generate_run_id()
    manifest = _minimal_manifest(rid)
    path = write_manifest(layout, manifest)
    assert path.is_file()
    assert path.name == MANIFEST_FILE_NAME
    assert path.parent.name == rid


def test_write_manifest_returns_correct_path(layout):
    rid = generate_run_id()
    manifest = _minimal_manifest(rid)
    path = write_manifest(layout, manifest)
    assert path == run_dir_for(layout, rid) / MANIFEST_FILE_NAME


def test_write_manifest_explicit_run_id_override(layout):
    """run_id may be passed explicitly even when manifest lacks the field."""
    rid = generate_run_id()
    manifest = {
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "cancelled",
    }
    path = write_manifest(layout, manifest, run_id=rid)
    assert path.is_file()


def test_write_manifest_immutability_guard(layout):
    """A second write_manifest call for the same run_id must raise ConflictError."""
    rid = generate_run_id()
    manifest = _minimal_manifest(rid)
    write_manifest(layout, manifest)
    with pytest.raises(ConflictError):
        write_manifest(layout, manifest)


def test_write_manifest_missing_run_id_raises(layout):
    manifest = {
        "schema_version": "1.0",
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "cancelled",
        # run_id intentionally omitted
    }
    with pytest.raises(RunStorageError, match="run_id"):
        write_manifest(layout, manifest)


def test_write_manifest_invalid_status_raises(layout):
    """A manifest with an invalid 'status' value must fail schema validation."""
    rid = generate_run_id()
    manifest = {
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "invalid_status_value",
    }
    from pathminer.storage.schema import ValidationError

    with pytest.raises(ValidationError):
        write_manifest(layout, manifest)


def test_write_manifest_all_optional_fields(layout):
    """A manifest with all optional fields must pass schema validation."""
    rid = generate_run_id()
    manifest = {
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "succeeded",
        "board_path": "board/MyBoard.kicad_pcb",
        "board_hash": "abc123",
        "input_hashes": {"profiles/default.json": "def456"},
        "tool_version": "0.14.0",
        "package_version": "0.14.0",
        "schema_versions": {"run_manifest": "1.0"},
        "solver_version": "1.0",
        "host": "laptop-local",
        "backend": "dense",
        "selection_id": "sel-001",
        "scenario_id": "scen-001",
        "runtime_s": 1.23,
        "result_hash": "fedcba",
        "settings": {"max_iterations": 100},
    }
    path = write_manifest(layout, manifest)
    assert path.is_file()


def test_load_manifest_from_run_dir(layout):
    rid = generate_run_id()
    manifest = _minimal_manifest(rid)
    write_manifest(layout, manifest)
    loaded = load_manifest(run_dir_for(layout, rid))
    assert loaded["run_id"] == rid
    assert loaded["status"] == "cancelled"


def test_load_manifest_from_manifest_file(layout):
    rid = generate_run_id()
    manifest = _minimal_manifest(rid)
    path = write_manifest(layout, manifest)
    loaded = load_manifest(path)
    assert loaded["run_id"] == rid


def test_load_manifest_validates_on_read(tmp_path: Path):
    """load_manifest must reject a manifest with invalid JSON structure."""
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text('{"run_id": "x", "status": "bad_value"}\n')
    from pathminer.storage.schema import ValidationError

    with pytest.raises((ValidationError, Exception)):
        load_manifest(manifest_file)


# ---------------------------------------------------------------------------
# list_run_ids
# ---------------------------------------------------------------------------


def test_list_run_ids_empty_when_no_results(layout):
    assert list_run_ids(layout) == []


def test_list_run_ids_excludes_no_manifest_dirs(layout):
    # Create a directory without manifest.json — simulates a crashed run.
    partial = layout.results_dir / "2026-01-01T00-00-00-ffffffff"
    partial.mkdir(parents=True, exist_ok=True)
    assert list_run_ids(layout) == []


def test_list_run_ids_sorted(layout):
    ids = []
    # Write three runs with controlled timestamps via _now override.
    for day in (3, 1, 2):
        rid = f"2026-11-0{day}T00-00-00-{day:08x}"
        # Create the dir and manifest manually so the ID is predictable.
        run_dir = layout.results_dir / rid
        run_dir.mkdir(parents=True, exist_ok=True)
        manifest = _minimal_manifest(rid)
        write_manifest(layout, manifest, run_id=rid)
        ids.append(rid)

    result = list_run_ids(layout)
    assert result == sorted(ids)


def test_list_run_ids_includes_only_completed(layout):
    # One complete run.
    rid_ok = "2026-11-30T00-00-00-aabbccdd"
    run_dir_ok = layout.results_dir / rid_ok
    run_dir_ok.mkdir(parents=True, exist_ok=True)
    write_manifest(layout, _minimal_manifest(rid_ok), run_id=rid_ok)

    # One partial (no manifest.json).
    rid_bad = "2026-11-30T00-00-01-11223344"
    (layout.results_dir / rid_bad).mkdir(parents=True, exist_ok=True)

    result = list_run_ids(layout)
    assert result == [rid_ok]


def test_list_run_ids_no_results_dir(tmp_path: Path):
    """list_run_ids must return [] when results_dir does not exist."""
    kicad_pro = tmp_path / "P.kicad_pro"
    kicad_pro.write_text("{}")
    layout = init_project(kicad_pro)
    # Remove results/ to simulate a fresh project before any run.
    import shutil

    shutil.rmtree(layout.results_dir)
    assert list_run_ids(layout) == []


# ---------------------------------------------------------------------------
# Regression tests — Group 2 (run_id path safety)
# ---------------------------------------------------------------------------


def test_regression_run_id_traversal_rejected(layout):
    """'../../evil' as a run_id must be rejected BEFORE any directory is created.

    Defect (pre-repair): run_dir_for joined the traversal string directly onto
    results_dir with no validation, allowing a crafted run_id to escape the
    .pathminer/results/ subtree.
    """
    evil_id = "../../escaped"
    with pytest.raises(RunStorageError, match="separator"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": evil_id,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
        })
    # Verify no run directory was created for the traversal id.
    assert not (layout.results_dir / evil_id.replace("/", "_")).exists()


def test_regression_run_id_with_slash_rejected(layout):
    """A run_id containing a forward slash is a path traversal and must be rejected."""
    with pytest.raises(RunStorageError, match="separator"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": "good/evil",
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
        })


def test_regression_run_id_with_backslash_rejected(layout):
    """A run_id containing a backslash (Windows separator) must be rejected."""
    with pytest.raises(RunStorageError, match="separator"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": "good\\evil",
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
        })


def test_regression_run_id_empty_rejected(layout):
    """An empty run_id must be rejected."""
    with pytest.raises(RunStorageError, match="run_id"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": "",
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
        })


def test_regression_run_id_dotdot_rejected(layout):
    """The literal '..' run_id must be rejected as a traversal component."""
    with pytest.raises(RunStorageError, match="traversal"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": "..",
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
        })


def test_regression_run_dir_for_validates_run_id(layout):
    """run_dir_for must validate the run_id before computing the path."""
    with pytest.raises(RunStorageError):
        run_dir_for(layout, "../escape")


# ---------------------------------------------------------------------------
# Regression tests — Group 4 (run identity / metadata)
# ---------------------------------------------------------------------------


def test_regression_run_id_kwarg_mismatch_rejected(layout):
    """If run_id kwarg differs from manifest['run_id'], write_manifest must raise.

    Defect (pre-repair): the kwarg was used as the directory name but the
    manifest field was stored verbatim — a file for run_id='A' could contain
    run_id='B', permanently corrupting the association.
    """
    rid_a = generate_run_id()
    rid_b = generate_run_id()
    with pytest.raises(RunStorageError, match="match"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid_b,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
        }, run_id=rid_a)


def test_regression_absolute_board_path_rejected(layout):
    """An absolute board_path must be rejected (machine-specific, breaks portability).

    Defect (pre-repair): absolute board paths were silently stored in the
    manifest, breaking bundle portability on another machine.
    """
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="absolute"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
            "board_path": "/home/user/boards/MyBoard.kicad_pcb",
        })


def test_regression_windows_absolute_board_path_rejected(layout):
    """A Windows-style absolute board_path must also be rejected on POSIX."""
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="absolute"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
            "board_path": "C:\\Users\\user\\boards\\MyBoard.kicad_pcb",
        })


def test_regression_absolute_input_hash_key_rejected(layout):
    """An absolute path as an input_hashes key must be rejected.

    Defect (pre-repair): absolute keys were stored verbatim, making the
    manifest non-portable and preventing reproducibility checks.
    """
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="absolute"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
            "input_hashes": {"/home/user/profiles/default.json": "abc123"},
        })


def test_regression_succeeded_without_provenance_rejected(layout):
    """A 'succeeded' manifest missing board_hash, result_hash, tool_version must
    be rejected.

    Defect (pre-repair): a minimal four-field manifest was accepted for status
    'succeeded', leaving DATA-011 Done-when undemonstrable — no report could
    identify which run produced it.
    """
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="board_hash|result_hash|tool_version"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "succeeded",
        })


def test_regression_failed_without_provenance_rejected(layout):
    """A 'failed' manifest missing board_hash, tool_version must be rejected."""
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="board_hash|tool_version"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "failed",
        })


def test_regression_succeeded_with_provenance_accepted(layout):
    """A 'succeeded' manifest WITH all required provenance fields must be accepted."""
    rid = generate_run_id()
    path = write_manifest(layout, _succeeded_manifest(rid))
    assert path.is_file()


def test_regression_settings_field_accepted(layout):
    """The 'settings' field must be accepted without schema rejection.

    Defect (pre-repair): the run_manifest schema had additionalProperties:false
    without 'settings' in its properties, so any manifest carrying settings was
    rejected by validate_document.
    """
    rid = generate_run_id()
    path = write_manifest(layout, {
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "cancelled",
        "settings": {"max_iterations": 100, "tolerance": 0.001},
    })
    assert path.is_file()
    loaded = load_manifest(path)
    assert loaded["settings"]["max_iterations"] == 100


# ---------------------------------------------------------------------------
# Regression tests — round 2 (Group 4 continued + read-side validation)
# ---------------------------------------------------------------------------


def test_regression_no_filesystem_mutation_on_schema_failure(layout):
    """write_manifest with an invalid schema must not create any directory.

    Defect (pre-repair): _check_manifest_before_write did not call
    validate_document; schema validation happened inside atomic_write_json
    AFTER create_run_dir had already created the results/<run-id>/ directory.
    A schema-invalid manifest left an empty directory on disk.
    """
    rid = generate_run_id()
    with pytest.raises(Exception):  # ValidationError from invalid status
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "INVALID_STATUS",
        })
    assert not (layout.results_dir / rid).exists()


def test_regression_load_manifest_rejects_identity_mismatch(tmp_path: Path):
    """load_manifest must raise when the manifest run_id differs from the dir name.

    Defect (pre-repair): load_manifest only schema-validated the document; it
    did not compare the manifest's run_id field against the containing directory
    name, so a tampered or mis-placed manifest went undetected.
    """
    import json

    dir_name = "2026-11-30T00-00-00-aaaabbbb"
    run_dir = tmp_path / dir_name
    run_dir.mkdir()
    # Write a manifest whose run_id DIFFERS from the directory name.
    manifest_file = run_dir / "manifest.json"
    manifest_file.write_text(json.dumps({
        "schema_version": "1.0",
        "run_id": "2026-11-30T00-00-00-ccccdddd",  # valid format, wrong name
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "cancelled",
    }))
    with pytest.raises(RunStorageError, match="match|mismatch|identity"):
        load_manifest(run_dir)


def test_regression_load_manifest_rejects_absolute_board_path(tmp_path: Path):
    """load_manifest must raise when the manifest has an absolute board_path.

    Defect (pre-repair): absolute board paths were only checked on write; a
    manifest written directly to disk (bypassing write_manifest) could be loaded
    with an absolute board_path, undermining portability enforcement.
    """
    import json

    dir_name = "2026-11-30T00-00-00-aaaabbbb"
    run_dir = tmp_path / dir_name
    run_dir.mkdir()
    manifest_file = run_dir / "manifest.json"
    manifest_file.write_text(json.dumps({
        "schema_version": "1.0",
        "run_id": dir_name,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "cancelled",
        "board_path": "/home/user/boards/MyBoard.kicad_pcb",
    }))
    with pytest.raises(RunStorageError, match="absolute"):
        load_manifest(run_dir)


def test_regression_load_manifest_rejects_missing_provenance(tmp_path: Path):
    """load_manifest must raise for a 'succeeded' manifest missing provenance.

    Defect (pre-repair): provenance enforcement was only on write; a manifest
    written directly to disk without required fields could be loaded silently.
    """
    import json

    dir_name = "2026-11-30T00-00-00-aaaabbbb"
    run_dir = tmp_path / dir_name
    run_dir.mkdir()
    manifest_file = run_dir / "manifest.json"
    manifest_file.write_text(json.dumps({
        "schema_version": "1.0",
        "run_id": dir_name,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "succeeded",
        # Intentionally missing board_hash, result_hash, tool_version, etc.
    }))
    with pytest.raises(RunStorageError, match="board_hash|provenance|non-empty"):
        load_manifest(run_dir)


def test_regression_succeeded_requires_backend(layout):
    """A 'succeeded' manifest missing 'backend' must be rejected."""
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="backend"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "succeeded",
            "board_hash": "abc123",
            "result_hash": "def456",
            "tool_version": "0.14.0",
            # backend intentionally omitted
            "input_hashes": {},
            "schema_versions": {"run_manifest": "1.0"},
            "settings": {},
            "runtime_s": 1.23,
        })


def test_regression_succeeded_requires_input_hashes(layout):
    """A 'succeeded' manifest missing 'input_hashes' key must be rejected."""
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="input_hashes"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "succeeded",
            "board_path": "board/MyBoard.kicad_pcb",
            "board_hash": "abc123",
            "result_hash": "def456",
            "tool_version": "0.14.0",
            "backend": "dense",
            "package_version": "0.14.0",
            # input_hashes intentionally omitted
            "schema_versions": {"run_manifest": "1.0"},
            "settings": {},
            "runtime_s": 1.23,
            "solver_version": "",
        })


def test_regression_succeeded_requires_schema_versions(layout):
    """A 'succeeded' manifest missing 'schema_versions' key must be rejected."""
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="schema_versions"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "succeeded",
            "board_path": "board/MyBoard.kicad_pcb",
            "board_hash": "abc123",
            "result_hash": "def456",
            "tool_version": "0.14.0",
            "backend": "dense",
            "package_version": "0.14.0",
            "input_hashes": {},
            # schema_versions intentionally omitted
            "settings": {},
            "runtime_s": 1.23,
            "solver_version": "",
        })


def test_regression_succeeded_requires_settings(layout):
    """A 'succeeded' manifest missing the 'settings' key must be rejected."""
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="settings"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "succeeded",
            "board_path": "board/MyBoard.kicad_pcb",
            "board_hash": "abc123",
            "result_hash": "def456",
            "tool_version": "0.14.0",
            "backend": "dense",
            "package_version": "0.14.0",
            "input_hashes": {},
            "schema_versions": {"run_manifest": "1.0"},
            # settings intentionally omitted
            "runtime_s": 1.23,
            "solver_version": "",
        })


def test_regression_succeeded_requires_runtime_s(layout):
    """A 'succeeded' manifest missing 'runtime_s' key must be rejected."""
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="runtime_s"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "succeeded",
            "board_path": "board/MyBoard.kicad_pcb",
            "board_hash": "abc123",
            "result_hash": "def456",
            "tool_version": "0.14.0",
            "backend": "dense",
            "package_version": "0.14.0",
            "input_hashes": {},
            "schema_versions": {"run_manifest": "1.0"},
            "settings": {},
            # runtime_s intentionally omitted
            "solver_version": "",
        })


def test_regression_create_run_dir_symlink_escape_rejected(layout, tmp_path: Path):
    """create_run_dir must raise when the run directory is a symlink outside results/.

    Defect (pre-repair): create_run_dir used mkdir with exist_ok=True but did not
    verify the resolved path after creation; a pre-existing symlink at
    results/<run-id> pointing outside the project escaped undetected.
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    # Pre-create the run directory as a symlink to outside the project.
    layout.results_dir.mkdir(parents=True, exist_ok=True)
    rid = "2026-11-30T00-00-00-evilaaaa"
    evil_link = layout.results_dir / rid
    evil_link.symlink_to(outside)
    with pytest.raises(RunStorageError, match="outside|escape|symlink"):
        create_run_dir(layout, rid)


# ---------------------------------------------------------------------------
# Regression tests — round 3 (Areas 2 & 3)
# ---------------------------------------------------------------------------


def test_regression_succeeded_requires_board_path(layout):
    """A 'succeeded' manifest missing 'board_path' must be rejected.

    Defect (pre-repair): _REQUIRED_NON_EMPTY['succeeded'] did not list
    'board_path'; a succeeded manifest with board_hash but no board_path was
    silently accepted even though no report could identify which board was
    analysed (DATA-011 / S9.11 provenance).
    """
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="board_path"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "succeeded",
            # board_path intentionally omitted
            "board_hash": "abc123",
            "result_hash": "def456",
            "tool_version": "0.14.0",
            "backend": "dense",
            "input_hashes": {},
            "schema_versions": {"run_manifest": "1.0"},
            "settings": {},
            "runtime_s": 1.23,
        })


def test_regression_load_manifest_rejects_missing_board_path(tmp_path: Path):
    """load_manifest must raise when a succeeded manifest lacks board_path.

    Defect (pre-repair): provenance enforcement was only on write; a manifest
    written directly to disk without board_path could be loaded silently, making
    the run non-reproducible without raising an error.
    """
    import json

    dir_name = "2026-11-30T00-00-00-aaaabbbb"
    run_dir = tmp_path / dir_name
    run_dir.mkdir()
    manifest_file = run_dir / "manifest.json"
    manifest_file.write_text(json.dumps({
        "schema_version": "1.0",
        "run_id": dir_name,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "succeeded",
        # board_path intentionally omitted
        "board_hash": "abc123",
        "result_hash": "def456",
        "tool_version": "0.14.0",
        "backend": "dense",
        "input_hashes": {},
        "schema_versions": {"run_manifest": "1.0"},
        "settings": {},
        "runtime_s": 1.23,
    }))
    with pytest.raises(RunStorageError, match="board_path"):
        load_manifest(run_dir)


def test_regression_results_dir_symlink_escapes_project_root_rejected(
    layout, tmp_path: Path
):
    """create_run_dir must raise when results/ itself is a symlink outside the project root.

    Defect (pre-repair): only the resolved run_dir was checked against
    results_dir.resolve(); if results_dir was a symlink to outside, runs were
    written outside the project with no error.
    """
    import shutil

    # Replace results/ with a symlink to an external directory.
    outside = tmp_path / "outside_results"
    outside.mkdir()
    shutil.rmtree(layout.results_dir, ignore_errors=True)
    layout.results_dir.symlink_to(outside)

    rid = "2026-11-30T00-00-00-escapeee"
    with pytest.raises(RunStorageError, match="outside|escape|project root"):
        create_run_dir(layout, rid)


def test_regression_run_alias_inside_results_rejected(layout, tmp_path: Path):
    """create_run_dir must raise when results/<run_id> is a symlink to another run dir.

    Defect (pre-repair): containment check only verified results/<run_id>
    resolved inside results/; a symlink results/<a> → results/<b> would pass
    (resolved IS inside results/) but write data under <b>'s name, corrupting
    the run identity association.
    """
    layout.results_dir.mkdir(parents=True, exist_ok=True)
    # Create the actual target directory first.
    actual_rid = "2026-11-30T00-00-00-actualid"
    actual_dir = layout.results_dir / actual_rid
    actual_dir.mkdir()
    # Create an alias: results/alias_id → results/actual_id
    alias_rid = "2026-11-30T00-00-00-aliasrid"
    alias_link = layout.results_dir / alias_rid
    alias_link.symlink_to(actual_dir)

    with pytest.raises(RunStorageError, match="alias|name.*expected|resolve"):
        create_run_dir(layout, alias_rid)


# ---------------------------------------------------------------------------
# Regression tests — round 4 (Areas 1-3: provenance, input-ref aliases)
# ---------------------------------------------------------------------------


def test_regression_succeeded_requires_package_version(layout):
    """A 'succeeded' manifest missing 'package_version' must be rejected (round 4).

    Defect (pre-repair): 'package_version' was absent from _REQUIRED_NON_EMPTY
    for 'succeeded' status; a succeeded manifest with no package provenance passed
    write_manifest, leaving S9.11's package-version requirement unenforceable.
    """
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="package_version"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "succeeded",
            "board_path": "board/MyBoard.kicad_pcb",
            "board_hash": "abc123",
            "result_hash": "def456",
            "tool_version": "0.14.0",
            "backend": "dense",
            # package_version intentionally omitted
            "input_hashes": {},
            "schema_versions": {"run_manifest": "1.0"},
            "settings": {},
            "runtime_s": 1.23,
            "solver_version": "",
        })


def test_regression_succeeded_requires_solver_version(layout):
    """A 'succeeded' manifest missing the 'solver_version' key must be rejected (round 4).

    Defect (pre-repair): 'solver_version' was not in _REQUIRED_PRESENT for
    'succeeded'; the field could be omitted entirely rather than explicitly
    set to '' for backends without an external solver, leaving the policy undocumented.
    """
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match="solver_version"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "succeeded",
            "board_path": "board/MyBoard.kicad_pcb",
            "board_hash": "abc123",
            "result_hash": "def456",
            "tool_version": "0.14.0",
            "backend": "dense",
            "package_version": "0.14.0",
            "input_hashes": {},
            "schema_versions": {"run_manifest": "1.0"},
            "settings": {},
            "runtime_s": 1.23,
            # solver_version intentionally omitted
        })


def test_regression_load_manifest_rejects_missing_package_version(tmp_path: Path):
    """load_manifest must raise for a 'succeeded' manifest missing 'package_version' (round 4).

    Defect (pre-repair): package_version enforcement was missing on both write and
    read; a manifest written directly to disk without it was loaded silently.
    """
    import json

    dir_name = "2026-11-30T00-00-00-aaaabbbb"
    run_dir = tmp_path / dir_name
    run_dir.mkdir()
    manifest_file = run_dir / "manifest.json"
    manifest_file.write_text(json.dumps({
        "schema_version": "1.0",
        "run_id": dir_name,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "succeeded",
        "board_path": "board/MyBoard.kicad_pcb",
        "board_hash": "abc123",
        "result_hash": "def456",
        "tool_version": "0.14.0",
        "backend": "dense",
        # package_version intentionally omitted
        "input_hashes": {},
        "schema_versions": {"run_manifest": "1.0"},
        "settings": {},
        "runtime_s": 1.23,
        "solver_version": "",
    }))
    with pytest.raises(RunStorageError, match="package_version"):
        load_manifest(run_dir)


def test_regression_input_hash_key_dot_prefix_rejected(layout):
    """An input_hashes key with a leading './' must be rejected at write time (round 4).

    Defect (pre-repair): only absolute keys were rejected; './profiles/absent.json'
    was stored verbatim and the bundle dependency check's startswith('profiles/')
    comparison silently skipped the aliased path, leaving a missing bundled file
    undetected at verify_bundle time.
    """
    rid = generate_run_id()
    with pytest.raises(RunStorageError, match=r"\./|dot|canonical|components"):
        write_manifest(layout, {
            "schema_version": "1.0",
            "run_id": rid,
            "timestamp": "2026-11-30T00:00:00Z",
            "status": "cancelled",
            "input_hashes": {"./profiles/absent.json": "a" * 64},
        })
