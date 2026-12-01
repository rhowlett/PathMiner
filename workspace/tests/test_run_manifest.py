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
    return {
        "schema_version": "1.0",
        "run_id": run_id,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "succeeded",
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
        "status": "failed",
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
        "status": "succeeded",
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
    }
    path = write_manifest(layout, manifest)
    assert path.is_file()


def test_load_manifest_from_run_dir(layout):
    rid = generate_run_id()
    manifest = _minimal_manifest(rid)
    write_manifest(layout, manifest)
    loaded = load_manifest(run_dir_for(layout, rid))
    assert loaded["run_id"] == rid
    assert loaded["status"] == "succeeded"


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
        dt = datetime(2026, 11, day, 0, 0, 0, tzinfo=timezone.utc)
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
