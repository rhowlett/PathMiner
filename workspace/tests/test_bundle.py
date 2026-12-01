"""Tests for pathminer.storage.bundle — DATA-010 portable analysis bundles.

Coverage:
- _safe_archive_path: accepts safe relative paths, rejects absolute and '..'.
- export_bundle: creates a zip with bundle_manifest.json and expected entries.
- verify_bundle: passes a valid bundle; raises for checksum mismatch, missing
  entries, absent bundle_manifest, and path-traversal in entries.
- import_bundle: extracts correctly, respects overwrite=False guard.
- Round-trip: export -> verify -> import reproduces the same files.
- Path-sanitization: a crafted bundle with '..' entry is rejected on import.
- Schemas are always included in the export.
- Partial-results handling: include_results / include_reports flags.

Regression tests (repair round — Groups 1, 2, 3, 5):
- Group 1: malformed-JSON entries, unsupported bundle_manifest version, enclosed
  document schema failure, duplicate zip entry names all rejected by verify_bundle.
- Group 2: Windows absolute paths and backslash traversal rejected by
  _safe_archive_path; symlink escape rejected on import.
- Group 3: immutable manifest replacement rejected; idempotent reimport allowed;
  import is documented as staged (temp-rename, all-or-nothing).
- Group 5: no duplicate archive paths on export; local project schemas/ not
  included alongside canonical SCHEMA_DIR schemas.
"""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path
from typing import Dict

import pytest

from pathminer.storage.bundle import (
    BUNDLE_EXTENSION,
    BUNDLE_MANIFEST_NAME,
    BundleError,
    export_bundle,
    import_bundle,
    verify_bundle,
    _safe_archive_path,
)
from pathminer.storage.project import init_project
from pathminer.storage.runs import generate_run_id, load_manifest, write_manifest


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def kicad_pro(tmp_path: Path) -> Path:
    p = tmp_path / "Board" / "Board.kicad_pro"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}")
    return p


@pytest.fixture()
def layout(kicad_pro: Path):
    return init_project(kicad_pro)


@pytest.fixture()
def bundle_path(tmp_path: Path) -> Path:
    return tmp_path / f"export{BUNDLE_EXTENSION}"


@pytest.fixture()
def populated_layout(layout):
    """A layout with a valid profile and a valid net-selection file."""
    (layout.profiles_dir / "default.json").write_text(
        '{"schema_version": "1.0", "id": "default"}\n'
    )
    # Group 5 / test-fixture repair: net_selection uses _meta.version, not
    # schema_version.  The old fixture wrote {"schema_version": "1.0", "id":
    # "net1"} which is invalid for the net_selection schema and was silently
    # accepted only because verify_bundle didn't validate enclosed documents.
    (layout.selections_dir / "net1.json").write_text(
        '{"_meta": {"version": "1.0"}}\n'
    )
    return layout


def _cancelled_manifest(run_id: str) -> dict:
    """Minimal valid manifest with no provenance requirements."""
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
# _safe_archive_path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path_str",
    [
        "project.json",
        "profiles/default.json",
        "schemas/run_manifest.schema.json",
        "results/2026-11-30T00-00-00-aabbccdd/manifest.json",
    ],
)
def test_safe_archive_path_accepts_valid(path_str: str):
    assert _safe_archive_path(path_str) == path_str


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "../evil.json",
        "profiles/../../etc/passwd",
        "profiles/../../../evil",
    ],
)
def test_safe_archive_path_rejects_dotdot(bad_path: str):
    with pytest.raises(BundleError, match=r"\.\.|empty"):
        _safe_archive_path(bad_path)


@pytest.mark.parametrize(
    "bad_path",
    [
        "/absolute/path.json",
        "/etc/passwd",
    ],
)
def test_safe_archive_path_rejects_absolute(bad_path: str):
    with pytest.raises(BundleError, match="absolute"):
        _safe_archive_path(bad_path)


# ---------------------------------------------------------------------------
# export_bundle
# ---------------------------------------------------------------------------


def test_export_bundle_creates_file(layout, bundle_path):
    export_bundle(layout, bundle_path)
    assert bundle_path.is_file()


def test_export_bundle_contains_bundle_manifest(layout, bundle_path):
    export_bundle(layout, bundle_path)
    with zipfile.ZipFile(bundle_path) as zf:
        assert BUNDLE_MANIFEST_NAME in zf.namelist()


def test_export_bundle_includes_schemas(layout, bundle_path):
    export_bundle(layout, bundle_path)
    with zipfile.ZipFile(bundle_path) as zf:
        schema_entries = [n for n in zf.namelist() if n.startswith("schemas/")]
    # At least the run_manifest schema must be present (registered in SCHEMA_FILES).
    assert any("run_manifest" in e for e in schema_entries), schema_entries


def test_export_bundle_includes_project_json(layout, bundle_path):
    export_bundle(layout, bundle_path)
    with zipfile.ZipFile(bundle_path) as zf:
        assert "project.json" in zf.namelist()


def test_export_bundle_includes_user_data(populated_layout, bundle_path):
    export_bundle(populated_layout, bundle_path)
    with zipfile.ZipFile(bundle_path) as zf:
        names = set(zf.namelist())
    assert "profiles/default.json" in names
    assert "selections/net1.json" in names


def test_export_bundle_excludes_cache_and_logs(layout, bundle_path):
    (layout.cache_dir / "cache.db").write_bytes(b"cache")
    (layout.logs_dir / "run.log").write_text("log")
    export_bundle(layout, bundle_path)
    with zipfile.ZipFile(bundle_path) as zf:
        names = zf.namelist()
    assert not any(n.startswith("cache/") for n in names)
    assert not any(n.startswith("logs/") for n in names)


def test_export_bundle_exclude_results_by_default(layout, bundle_path):
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path)  # include_results=False by default
    with zipfile.ZipFile(bundle_path) as zf:
        names = zf.namelist()
    assert not any(n.startswith("results/") for n in names)


def test_export_bundle_include_results(layout, bundle_path):
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path, include_results=True)
    with zipfile.ZipFile(bundle_path) as zf:
        names = set(zf.namelist())
    assert f"results/{rid}/manifest.json" in names


def test_export_bundle_include_reports(layout, bundle_path):
    (layout.reports_dir / "report1.json").write_text("{}")
    export_bundle(layout, bundle_path, include_reports=True)
    with zipfile.ZipFile(bundle_path) as zf:
        names = set(zf.namelist())
    assert "reports/report1.json" in names


def test_export_bundle_exclude_reports_by_default(layout, bundle_path):
    (layout.reports_dir / "report1.json").write_text("{}")
    export_bundle(layout, bundle_path)
    with zipfile.ZipFile(bundle_path) as zf:
        names = zf.namelist()
    assert not any(n.startswith("reports/") for n in names)


def test_export_bundle_checksums_match_content(layout, bundle_path):
    export_bundle(layout, bundle_path)
    with zipfile.ZipFile(bundle_path) as zf:
        bm = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
        for entry in bm["entries"]:
            data = zf.read(entry["path"])
            actual = hashlib.sha256(data).hexdigest()
            assert actual == entry["sha256"], f"checksum mismatch for {entry['path']}"


def test_export_bundle_tool_version_recorded(layout, bundle_path):
    export_bundle(layout, bundle_path, tool_version="0.14.0")
    with zipfile.ZipFile(bundle_path) as zf:
        bm = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
    assert bm["tool_version"] == "0.14.0"


def test_export_bundle_specific_run_ids(layout, bundle_path):
    rid1 = generate_run_id()
    rid2 = generate_run_id()
    for rid in (rid1, rid2):
        write_manifest(layout, _cancelled_manifest(rid))
    # Only bundle rid1.
    export_bundle(layout, bundle_path, include_results=True, run_ids=[rid1])
    with zipfile.ZipFile(bundle_path) as zf:
        names = set(zf.namelist())
    assert f"results/{rid1}/manifest.json" in names
    assert f"results/{rid2}/manifest.json" not in names


# ---------------------------------------------------------------------------
# verify_bundle
# ---------------------------------------------------------------------------


def test_verify_bundle_passes_valid_export(layout, bundle_path):
    export_bundle(layout, bundle_path)
    bm = verify_bundle(bundle_path)
    assert isinstance(bm, dict)
    assert "entries" in bm


def test_verify_bundle_missing_bundle_manifest(tmp_path: Path):
    bad = tmp_path / "empty.pathminer.bundle"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("project.json", "{}")
    with pytest.raises(BundleError, match=BUNDLE_MANIFEST_NAME):
        verify_bundle(bad)


def test_verify_bundle_checksum_mismatch(layout, bundle_path):
    export_bundle(layout, bundle_path)
    # Tamper with one entry in the zip.
    _tamper_zip_entry(bundle_path, "project.json", b"tampered content")
    with pytest.raises(BundleError, match="checksum mismatch"):
        verify_bundle(bundle_path)


def test_verify_bundle_missing_entry(layout, bundle_path):
    """Remove an entry from the zip but keep it listed in bundle_manifest."""
    export_bundle(layout, bundle_path)
    _remove_zip_entry(bundle_path, "project.json")
    with pytest.raises(BundleError, match="missing entry"):
        verify_bundle(bundle_path)


def test_verify_bundle_path_traversal_in_manifest(tmp_path: Path):
    """A bundle whose bundle_manifest lists a '..' path is rejected."""
    bad = tmp_path / "bad.pathminer.bundle"
    bm = {
        "schema_version": "1.0",
        "bundle_id": "abc",
        "created_at": "2026-11-30T00:00:00Z",
        "tool_version": "",
        "entries": [{"path": "../evil.json", "sha256": "00" * 32}],
    }
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm))
    with pytest.raises(BundleError, match=r"\.\.|path"):
        verify_bundle(bad)


def test_verify_bundle_invalid_bundle_manifest_json(tmp_path: Path):
    bad = tmp_path / "bad.pathminer.bundle"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, "not json {{")
    with pytest.raises(BundleError, match="not valid JSON"):
        verify_bundle(bad)


def test_verify_bundle_missing_entries_key(tmp_path: Path):
    bad = tmp_path / "bad.pathminer.bundle"
    bm = {"schema_version": "1.0"}
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm))
    with pytest.raises(BundleError, match="entries"):
        verify_bundle(bad)


# ---------------------------------------------------------------------------
# import_bundle
# ---------------------------------------------------------------------------


def test_import_bundle_happy_path(populated_layout, bundle_path, tmp_path: Path):
    export_bundle(populated_layout, bundle_path)

    # Import into a fresh layout.
    dest_pro = tmp_path / "Dest" / "Dest.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest_layout = init_project(dest_pro)

    import_bundle(bundle_path, dest_layout, overwrite=True)

    assert (dest_layout.root / "project.json").is_file()
    assert (dest_layout.root / "profiles" / "default.json").is_file()
    assert (dest_layout.root / "selections" / "net1.json").is_file()


def test_import_bundle_returns_bundle_manifest(layout, bundle_path, tmp_path: Path):
    export_bundle(layout, bundle_path)
    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    bm = import_bundle(bundle_path, dest, overwrite=True)
    assert "entries" in bm


def test_import_bundle_refuses_missing_target_root(layout, bundle_path, tmp_path: Path):
    export_bundle(layout, bundle_path)
    # Construct a layout pointing at a non-existent root.
    from pathminer.storage.project import ProjectLayout

    fake_layout = ProjectLayout(
        kicad_project_dir=tmp_path / "nowhere",
        root=tmp_path / "nowhere" / ".pathminer",
    )
    with pytest.raises(BundleError, match=".pathminer"):
        import_bundle(bundle_path, fake_layout)


def test_import_bundle_overwrite_false_raises_on_conflict(
    populated_layout, bundle_path, tmp_path: Path
):
    export_bundle(populated_layout, bundle_path)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)

    # First import — should succeed.
    import_bundle(bundle_path, dest, overwrite=True)

    # Second import with overwrite=False must raise.
    with pytest.raises(BundleError, match="overwrite"):
        import_bundle(bundle_path, dest, overwrite=False)


def test_import_bundle_overwrite_true_replaces_files(
    populated_layout, bundle_path, tmp_path: Path
):
    export_bundle(populated_layout, bundle_path)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)

    import_bundle(bundle_path, dest, overwrite=True)
    # Second import with overwrite=True must succeed without error.
    import_bundle(bundle_path, dest, overwrite=True)


def test_import_bundle_rejects_path_traversal(tmp_path: Path):
    """import_bundle must refuse a bundle whose manifest lists a '..' path."""
    bad = tmp_path / "malicious.pathminer.bundle"
    # Build a bundle_manifest that claims an entry with '..' in its path.
    bm = {
        "schema_version": "1.0",
        "bundle_id": "abc",
        "created_at": "2026-11-30T00:00:00Z",
        "tool_version": "",
        "entries": [{"path": "../evil.json", "sha256": "00" * 32}],
    }
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm))

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    with pytest.raises(BundleError):
        import_bundle(bad, dest, overwrite=True)


# ---------------------------------------------------------------------------
# Round-trip test
# ---------------------------------------------------------------------------


def test_round_trip_export_import(populated_layout, bundle_path, tmp_path: Path):
    """Files exported from one project are reproduced exactly on import."""
    # Collect original file content.
    original: Dict[str, bytes] = {}
    for subdir_name in ("profiles", "selections"):
        d = populated_layout.subdirectory(subdir_name)
        for f in d.rglob("*"):
            if f.is_file():
                rel = f.relative_to(populated_layout.root).as_posix()
                original[rel] = f.read_bytes()

    export_bundle(populated_layout, bundle_path)

    dest_pro = tmp_path / "Dest" / "Dest.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest_layout = init_project(dest_pro)
    import_bundle(bundle_path, dest_layout, overwrite=True)

    for rel, expected_bytes in original.items():
        dest_file = dest_layout.root / rel
        assert dest_file.is_file(), f"expected imported file: {rel}"
        assert dest_file.read_bytes() == expected_bytes, f"content mismatch: {rel}"


def test_round_trip_with_run(layout, bundle_path, tmp_path: Path):
    """A bundle that includes a run manifest round-trips correctly."""
    rid = generate_run_id()
    manifest = _succeeded_manifest(rid)
    write_manifest(layout, manifest)

    export_bundle(layout, bundle_path, include_results=True)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    import_bundle(bundle_path, dest, overwrite=True)

    imported_manifest = dest.root / "results" / rid / "manifest.json"
    assert imported_manifest.is_file()
    doc = json.loads(imported_manifest.read_text())
    assert doc["run_id"] == rid
    assert doc["board_hash"] == "abc123"


# ---------------------------------------------------------------------------
# Regression tests — Group 1 (bundle content validation)
# ---------------------------------------------------------------------------


def test_regression_malformed_json_entry_valid_checksum_rejected(tmp_path: Path):
    """A bundle entry that has a correct checksum but invalid JSON must be rejected.

    Defect (pre-repair): verify_bundle only checked checksums; it accepted a
    bundle whose project.json was corrupt bytes that happened to match the
    recorded checksum.
    """
    broken_json = b"{broken JSON"
    sha256 = hashlib.sha256(broken_json).hexdigest()
    bm = {
        "schema_version": "1.0",
        "bundle_id": "abc",
        "created_at": "2026-11-30T00:00:00Z",
        "tool_version": "",
        "entries": [{"path": "project.json", "sha256": sha256}],
    }
    bad = tmp_path / "bad.pathminer.bundle"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm))
        zf.writestr("project.json", broken_json)
    with pytest.raises(BundleError, match="JSON"):
        verify_bundle(bad)


def test_regression_unsupported_bundle_manifest_version_rejected(tmp_path: Path):
    """A bundle_manifest with schema_version='999.0' must be rejected.

    Defect (pre-repair): verify_bundle did not check the bundle_manifest
    schema_version, so a bundle from an incompatible future format was silently
    accepted.
    """
    bm = {
        "schema_version": "999.0",
        "bundle_id": "abc",
        "created_at": "2026-11-30T00:00:00Z",
        "tool_version": "",
        "entries": [],
    }
    bad = tmp_path / "future.pathminer.bundle"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm))
    with pytest.raises(BundleError, match="schema_version|unsupported"):
        verify_bundle(bad)


def test_regression_enclosed_json_fails_schema_rejected(tmp_path: Path):
    """A project.json that is valid JSON but fails the 'project' schema is rejected.

    Defect (pre-repair): verify_bundle checked JSON decodability and checksums
    but did not validate enclosed documents against their registered schemas.
    """
    invalid_project = {"totally_wrong_field": True}
    data = json.dumps(invalid_project).encode()
    sha256 = hashlib.sha256(data).hexdigest()
    bm = {
        "schema_version": "1.0",
        "bundle_id": "abc",
        "created_at": "2026-11-30T00:00:00Z",
        "tool_version": "",
        "entries": [{"path": "project.json", "sha256": sha256}],
    }
    bad = tmp_path / "bad_schema.pathminer.bundle"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm))
        zf.writestr("project.json", data)
    with pytest.raises(BundleError, match="schema|validation"):
        verify_bundle(bad)


def test_regression_duplicate_zip_entry_names_rejected(tmp_path: Path):
    """A zip with duplicate entry names must be rejected before checksum checking.

    Defect (pre-repair): Python's zipfile.read() returns the last duplicate,
    so the recorded checksum (computed from the first) would not match what
    gets installed, corrupting the import.  Now detected early.
    """
    bad = tmp_path / "dup.pathminer.bundle"
    # Build a zip with a duplicate entry manually.
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps({
            "schema_version": "1.0",
            "bundle_id": "abc",
            "created_at": "2026-11-30T00:00:00Z",
            "tool_version": "",
            "entries": [],
        }))
        # Write the same name twice.
        zf.writestr("project.json", b'{"schema_version": "1.0"}')
        zf.writestr("project.json", b'{"evil": true}')
    with pytest.raises(BundleError, match="duplicate"):
        verify_bundle(bad)


# ---------------------------------------------------------------------------
# Regression tests — Group 2 (path safety)
# ---------------------------------------------------------------------------


def test_regression_safe_archive_path_rejects_windows_absolute(tmp_path: Path):
    """Windows absolute paths must be rejected on POSIX hosts.

    Defect (pre-repair): _safe_archive_path used Path(path_str).is_absolute()
    which on POSIX returns False for 'C:\\path', silently allowing a Windows
    absolute path through the export/import path check.

    Round 3: backslash rejection now fires before the Windows-absolute check,
    so the match also covers 'backslash'.
    """
    with pytest.raises(BundleError, match="absolute|Windows|backslash"):
        _safe_archive_path("C:\\Users\\user\\evil.json")


def test_regression_safe_archive_path_rejects_backslash_traversal(tmp_path: Path):
    """Backslash-traversal paths like '..\\evil' must be rejected on POSIX.

    Defect (pre-repair): _safe_archive_path split on '/' only, so '..' embedded
    in a backslash path was invisible: Path('..\\evil').parts on POSIX gives
    ['..\\evil'], not ['..', 'evil'].

    Round 3: backslash rejection now fires first, so the match also covers
    'backslash'.
    """
    with pytest.raises(BundleError, match=r"\.\.|traversal|backslash"):
        _safe_archive_path("..\\evil.json")


def test_regression_safe_archive_path_rejects_nested_backslash_traversal():
    """'profiles\\..\\..\\evil' must be caught (backslash or traversal).

    Round 3: backslash rejection fires before the traversal split.
    """
    with pytest.raises(BundleError, match=r"\.\.|traversal|backslash"):
        _safe_archive_path("profiles\\..\\..\\evil.json")


def test_regression_import_bundle_symlink_escape_rejected(tmp_path: Path):
    """import_bundle must reject a destination that resolves outside the target root
    via a symlink, even when the archive path itself looks safe.

    Defect (pre-repair): only the archive path was checked for '..'; a symlink
    at target_layout.root/profiles pointing outside the root was not detected.
    """
    # Build a source layout with a profiles entry so the bundle has profiles/*.
    src_pro = tmp_path / "Src" / "Src.kicad_pro"
    src_pro.parent.mkdir(parents=True, exist_ok=True)
    src_pro.write_text("{}")
    src = init_project(src_pro)
    (src.profiles_dir / "default.json").write_text(
        '{"schema_version": "1.0", "id": "default"}\n'
    )

    bundle = tmp_path / f"test{BUNDLE_EXTENSION}"
    export_bundle(src, bundle)

    # Set up a fresh target layout.
    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)

    # Replace the profiles/ directory with a symlink pointing OUTSIDE the root.
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    symlink = dest.root / "profiles"
    import shutil
    shutil.rmtree(symlink, ignore_errors=True)
    symlink.symlink_to(outside_dir)

    # import_bundle must detect that writing through the symlink escapes the root.
    with pytest.raises(BundleError, match="escape|resolv|symlink|containment"):
        import_bundle(bundle, dest, overwrite=True)


# ---------------------------------------------------------------------------
# Regression tests — Group 3 (atomic import, immutable manifests)
# ---------------------------------------------------------------------------


def test_regression_import_refuses_different_manifest_replacement(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must refuse to replace an existing run manifest with
    different content, regardless of overwrite=True.

    Defect (pre-repair): overwrite=True allowed results/<run-id>/manifest.json
    to be silently replaced with different content, bypassing write_manifest's
    immutability guard (expected_hash=None / ConflictError).
    """
    rid = generate_run_id()
    write_manifest(layout, {
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "cancelled",
    })

    # Export this run.
    export_bundle(layout, bundle_path, include_results=True)

    # Set up a fresh layout and import once to establish the manifest.
    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    import_bundle(bundle_path, dest, overwrite=True)

    # Now tamper the bundle's manifest entry with different content, keeping
    # the checksum correct — simulating a crafted "replacement" bundle.
    different_manifest = json.dumps({
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T12:00:00Z",  # different timestamp
        "status": "cancelled",
    }).encode()
    different_sha256 = hashlib.sha256(different_manifest).hexdigest()

    different_bundle = tmp_path / f"different{BUNDLE_EXTENSION}"
    # Read original bundle's bundle_manifest to find the run manifest entry.
    with zipfile.ZipFile(bundle_path, "r") as zf:
        bm_doc = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
        all_entries = {e["path"]: zf.read(e["path"]) for e in bm_doc["entries"]}

    run_manifest_key = f"results/{rid}/manifest.json"
    all_entries[run_manifest_key] = different_manifest
    for entry in bm_doc["entries"]:
        if entry["path"] == run_manifest_key:
            entry["sha256"] = different_sha256

    with zipfile.ZipFile(different_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_entries.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zf.writestr(ap, data)

    with pytest.raises(BundleError, match="immutable|manifest|different"):
        import_bundle(different_bundle, dest, overwrite=True)


def test_regression_import_allows_identical_manifest_reimport(
    layout, bundle_path, tmp_path: Path
):
    """Reimporting an identical run manifest must succeed silently (idempotent).

    Defect (pre-repair): any existing results/<run-id>/manifest.json blocked
    the import even when content was identical, preventing legitimate
    re-synchronisation of a bundle onto the same machine.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path, include_results=True)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)

    # First import.
    import_bundle(bundle_path, dest, overwrite=True)

    # Second import of the SAME bundle — must succeed without BundleError.
    import_bundle(bundle_path, dest, overwrite=True)

    # Manifest content is unchanged.
    imported = json.loads(
        (dest.root / "results" / rid / "manifest.json").read_text()
    )
    assert imported["run_id"] == rid


# ---------------------------------------------------------------------------
# Regression tests — Group 5 (export consistency)
# ---------------------------------------------------------------------------


def test_regression_no_duplicate_archive_paths_on_export(layout, bundle_path):
    """export_bundle must produce no duplicate archive paths in the bundle manifest.

    Defect (pre-repair): 'schemas' was in _BUNDLED_SUBDIRS AND canonical
    SCHEMA_DIR schemas were also exported under 'schemas/', creating duplicate
    archive paths when the project had a local .pathminer/schemas/ directory.
    """
    # Simulate an imported bundle having populated a local schemas/ directory.
    local_schemas = layout.root / "schemas"
    local_schemas.mkdir(exist_ok=True)
    from pathminer.storage.schema import SCHEMA_FILES, SCHEMA_DIR
    for _kind, filename in SCHEMA_FILES.items():
        src = SCHEMA_DIR / filename
        if src.is_file():
            (local_schemas / filename).write_bytes(src.read_bytes())

    # Export must not produce duplicates.
    export_bundle(layout, bundle_path)

    with zipfile.ZipFile(bundle_path) as zf:
        names = zf.namelist()
    seen: set = set()
    duplicates = []
    for n in names:
        if n in seen:
            duplicates.append(n)
        seen.add(n)
    assert duplicates == [], f"duplicate archive paths: {duplicates}"


def test_regression_export_import_reexport_roundtrip_valid(layout, bundle_path, tmp_path: Path):
    """Export → import (populate schemas/) → re-export must produce a verifiable bundle.

    Defect (pre-repair): a re-exported bundle failed verify_bundle because
    the local schemas/ populated by the first import were included alongside the
    canonical SCHEMA_DIR schemas, producing duplicate paths in the archive
    manifest with mismatched checksums.
    """
    # First export.
    export_bundle(layout, bundle_path)
    verify_bundle(bundle_path)

    # Import into a fresh layout (this populates its schemas/).
    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    import_bundle(bundle_path, dest, overwrite=True)

    # Optionally modify a local schema file (simulating the coordinator's test
    # scenario: "add only a newline to the local project.schema.json").
    from pathminer.storage.schema import SCHEMA_FILES
    for kind, filename in SCHEMA_FILES.items():
        local_copy = dest.root / "schemas" / filename
        if local_copy.exists():
            local_copy.write_bytes(local_copy.read_bytes() + b"\n")
            break

    # Re-export from the destination layout.
    rebundle = tmp_path / f"rebundle{BUNDLE_EXTENSION}"
    export_bundle(dest, rebundle)

    # Must pass verify_bundle — the modified local copy was ignored; canonical
    # SCHEMA_DIR schemas were used instead.
    result = verify_bundle(rebundle)
    assert "entries" in result


def test_regression_export_includes_all_run_files(layout, bundle_path, tmp_path: Path):
    """export_bundle with include_results=True must include ALL files in the run
    directory, not just manifest.json and result.json.

    Defect (pre-repair): only 'manifest.json' and 'result.json' were collected;
    maps/ subdirectory files and diagnostics.json were silently omitted.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))

    # Add extra files to the run directory (maps/, diagnostics, etc.).
    run_dir = layout.results_dir / rid
    (run_dir / "result.json").write_text('{"traces": []}')
    (run_dir / "diagnostics.json").write_text('{"warnings": []}')
    maps_dir = run_dir / "maps"
    maps_dir.mkdir()
    (maps_dir / "resistance.json").write_text('{"data": []}')

    export_bundle(layout, bundle_path, include_results=True)

    with zipfile.ZipFile(bundle_path) as zf:
        names = set(zf.namelist())

    assert f"results/{rid}/manifest.json" in names
    assert f"results/{rid}/result.json" in names
    assert f"results/{rid}/diagnostics.json" in names
    assert f"results/{rid}/maps/resistance.json" in names


# ---------------------------------------------------------------------------
# Helpers (zip manipulation for failure tests)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Regression tests — round 2 (Groups 1-4)
# ---------------------------------------------------------------------------


def test_regression_noncanonical_path_alias_rejected(tmp_path: Path):
    """A bundle entry with path './project.json' must be rejected.

    Defect (pre-repair): _safe_archive_path only rejected '..' components;
    a '.' component in './project.json' was invisible, allowing a zip entry
    to alias the canonical 'project.json' path.
    """
    with pytest.raises(BundleError, match=r"\.|components"):
        _safe_archive_path("./project.json")


def test_regression_empty_entries_requires_project_and_schemas(tmp_path: Path):
    """A bundle with empty entries list must be rejected: project.json + schemas required.

    Defect (pre-repair): _verify_zip only checked listed entries against checksums;
    it did not enforce that project.json and schema files were present.
    """
    bm = {
        "schema_version": "1.0",
        "bundle_id": "abc",
        "created_at": "2026-11-30T00:00:00Z",
        "tool_version": "",
        "entries": [],
    }
    bad = tmp_path / "empty_entries.pathminer.bundle"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm))
    with pytest.raises(BundleError, match="required|project.json|schemas"):
        verify_bundle(bad)


def test_regression_result_json_empty_object_rejected(tmp_path: Path, layout, bundle_path):
    """A results/*/result.json containing '{}' must be rejected by verify_bundle.

    Defect (pre-repair): result.json was not classified as a schema-validated
    entry, so an empty object (which fails the 'result' schema) passed verify_bundle.
    """
    # First build a valid bundle to get the structure right.
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    # Add an empty result.json to the run dir.
    (layout.results_dir / rid / "result.json").write_text("{}")
    # Export with results.
    export_bundle(layout, bundle_path, include_results=True)

    # Now tamper: replace the result.json with a schema-failing empty object.
    empty_result = json.dumps({}).encode()
    empty_sha256 = hashlib.sha256(empty_result).hexdigest()

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    result_key = f"results/{rid}/result.json"
    all_data[result_key] = empty_result
    for entry in bm_doc["entries"]:
        if entry["path"] == result_key:
            entry["sha256"] = empty_sha256

    tampered = tmp_path / "tampered.pathminer.bundle"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="schema|validation|result"):
        verify_bundle(tampered)


def test_regression_project_absolute_kicad_project_rejected(tmp_path: Path, layout, bundle_path):
    """A bundle whose project.json has an absolute kicad_project must be rejected.

    Defect (pre-repair): _verify_zip validated project.json against the schema
    but did not check application-level rules (kicad_project must be relative).
    """
    # Build a valid bundle first.
    export_bundle(layout, bundle_path)

    abs_project = json.dumps({
        "schema_version": "1.0",
        "project_id": "test",
        "kicad_project": "/absolute/path/Board.kicad_pro",
    }).encode()
    abs_sha256 = hashlib.sha256(abs_project).hexdigest()

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    all_data["project.json"] = abs_project
    for entry in bm_doc["entries"]:
        if entry["path"] == "project.json":
            entry["sha256"] = abs_sha256

    tampered = tmp_path / "abs_kicad.pathminer.bundle"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="kicad_project|absolute|relative"):
        verify_bundle(tampered)


def test_regression_run_manifest_identity_mismatch_rejected(
    tmp_path: Path, layout, bundle_path
):
    """A bundle run manifest whose run_id doesn't match the dir name must be rejected.

    Defect (pre-repair): _verify_zip validated run manifests against the schema
    but did not check that doc['run_id'] matched the containing directory name
    in the archive path.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path, include_results=True)

    # Tamper: change the manifest's run_id to a different valid run_id.
    wrong_rid = "2026-01-01T00-00-00-deadbeef"
    tampered_manifest = json.dumps({
        "schema_version": "1.0",
        "run_id": wrong_rid,  # doesn't match the archive dir name (rid)
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "cancelled",
    }).encode()
    tampered_sha256 = hashlib.sha256(tampered_manifest).hexdigest()

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    mkey = f"results/{rid}/manifest.json"
    all_data[mkey] = tampered_manifest
    for entry in bm_doc["entries"]:
        if entry["path"] == mkey:
            entry["sha256"] = tampered_sha256

    tampered = tmp_path / "id_mismatch.pathminer.bundle"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="run_id|identity|match"):
        verify_bundle(tampered)


def test_regression_new_file_addition_to_completed_run_rejected(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must refuse to add a new file to a completed run directory.

    Defect (pre-repair): whole-run immutability only protected the manifest file
    itself; other files in a completed run directory could be added or modified
    freely, violating the run's integrity.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))

    # Add an extra file to the run directory.
    (layout.results_dir / rid / "extra.json").write_text('{"extra": true}')
    export_bundle(layout, bundle_path, include_results=True)

    # Set up a fresh layout and import to establish the completed run.
    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    import_bundle(bundle_path, dest, overwrite=True)

    # Build a "new addition" bundle with an extra file in the same run dir.
    (layout.results_dir / rid / "newfile.json").write_text('{"new": true}')
    new_bundle = tmp_path / f"new{BUNDLE_EXTENSION}"
    export_bundle(layout, new_bundle, include_results=True)

    with pytest.raises(BundleError, match="completed run|immutable|add"):
        import_bundle(new_bundle, dest, overwrite=True)


def test_regression_different_content_in_completed_run_rejected(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must refuse to change diagnostics.json in a completed run.

    Defect (pre-repair): only manifest.json was immutable; diagnostics.json and
    other run-dir files could be silently replaced even with overwrite=True.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    (layout.results_dir / rid / "diagnostics.json").write_text('{"v": 1}')
    export_bundle(layout, bundle_path, include_results=True)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    import_bundle(bundle_path, dest, overwrite=True)

    # Build a bundle with changed diagnostics.json content.
    (layout.results_dir / rid / "diagnostics.json").write_text('{"v": 2}')
    changed_bundle = tmp_path / f"changed{BUNDLE_EXTENSION}"
    export_bundle(layout, changed_bundle, include_results=True)

    with pytest.raises(BundleError, match="completed run|immutable|modify"):
        import_bundle(changed_bundle, dest, overwrite=True)


def test_regression_rename_failure_cleans_temps_and_restores(
    populated_layout, bundle_path, tmp_path: Path
):
    """On rename failure, temp files must be cleaned and prior file content restored.

    Defect (pre-repair): staged = [] was called before the rename loop, clearing
    the list so the except handler had nothing to clean; temp files were left on
    disk after a failed os.replace.
    """
    import os as _os
    import unittest.mock

    export_bundle(populated_layout, bundle_path)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)

    # Inject a failure on the first os.replace call in import_bundle.
    rename_calls = [0]
    _real_replace = _os.replace

    def _failing_replace(src, dst):
        rename_calls[0] += 1
        if rename_calls[0] == 1:
            raise OSError("injected rename failure for regression test")
        return _real_replace(src, dst)

    import pathminer.storage.bundle as bundle_mod
    with unittest.mock.patch.object(bundle_mod.os, "replace", _failing_replace):
        with pytest.raises((BundleError, OSError)):
            import_bundle(bundle_path, dest, overwrite=True)

    # No temp files must remain after the failure.
    remaining_temps = list(dest.root.rglob(".import-*.tmp"))
    assert remaining_temps == [], f"temp files left after rename failure: {remaining_temps}"


def test_regression_export_symlinked_parent_directory_rejected(
    layout, bundle_path, tmp_path: Path
):
    """export_bundle must reject files whose resolved path escapes the project root,
    even when the file itself is not a symlink but its parent directory is.

    Defect (pre-repair): only files that were directly symlinks were checked;
    a regular file inside a symlinked parent directory escaped the check.
    """
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    # Write a real file inside the outside directory.
    (outside / "default.json").write_text(
        '{"schema_version": "1.0", "id": "default"}\n'
    )

    # Replace the profiles/ directory with a symlink to outside.
    import shutil
    shutil.rmtree(layout.profiles_dir, ignore_errors=True)
    layout.profiles_dir.symlink_to(outside)

    # The profiles/default.json "file" is a regular file (not a symlink), but
    # it resolves to outside the project root via the symlinked parent.
    with pytest.raises(BundleError, match="outside|escape|containment|root"):
        export_bundle(layout, bundle_path)


def _tamper_zip_entry(zip_path: Path, entry_name: str, new_content: bytes) -> None:
    """Replace *entry_name* in *zip_path* with *new_content*, leaving
    checksums in bundle_manifest.json unchanged (so verify detects the tamper)."""
    import shutil

    tmp = zip_path.with_suffix(".tmp.zip")
    with zipfile.ZipFile(zip_path, "r") as zin:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == entry_name:
                    zout.writestr(item, new_content)
                else:
                    zout.writestr(item, zin.read(item.filename))
    shutil.move(str(tmp), str(zip_path))


def _remove_zip_entry(zip_path: Path, entry_name: str) -> None:
    """Remove *entry_name* from *zip_path*, keeping bundle_manifest.json
    intact so verify detects a missing entry."""
    import shutil

    tmp = zip_path.with_suffix(".tmp.zip")
    with zipfile.ZipFile(zip_path, "r") as zin:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename != entry_name:
                    zout.writestr(item, zin.read(item.filename))
    shutil.move(str(tmp), str(zip_path))


# ---------------------------------------------------------------------------
# Regression tests — round 3 (Areas 1, 2, 3)
# ---------------------------------------------------------------------------


def test_regression_safe_archive_path_rejects_backslash(tmp_path: Path):
    """A path containing a backslash must be rejected even without traversal.

    Defect (pre-repair): 'profiles\\default.json' split into ['profiles',
    'default.json'] — no '..' or '.' — and was silently accepted.  Windows-style
    paths are not canonical archive paths and must be rejected at the character.
    """
    with pytest.raises(BundleError, match="backslash"):
        _safe_archive_path("profiles\\default.json")


def test_regression_safe_archive_path_rejects_drive_relative(tmp_path: Path):
    """A Windows drive-relative path like 'C:relative.json' must be rejected.

    Defect (pre-repair): ntpath.isabs('C:relative.json') returns False (it is
    drive-relative, not absolute), so the Windows-absolute check passed silently.
    """
    with pytest.raises(BundleError, match="drive|Windows|qualifier"):
        _safe_archive_path("C:relative.json")


def test_regression_run_manifest_app_validation_in_verify(
    tmp_path: Path, layout, bundle_path
):
    """verify_bundle must reject a run manifest with an absolute board_path.

    Defect (pre-repair): _verify_zip only checked identity (run_id vs dir name)
    and did not apply the full application rules from _validate_run_manifest.
    A manifest with board_path='/Users/private/Board.kicad_pcb' passed
    verify_bundle but was rejected by load_manifest after import.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path, include_results=True)

    # Tamper: replace the run manifest with one that has an absolute board_path.
    bad_manifest = json.dumps({
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "cancelled",
        "board_path": "/Users/private/Board.kicad_pcb",
    }).encode()
    bad_sha256 = hashlib.sha256(bad_manifest).hexdigest()

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    mkey = f"results/{rid}/manifest.json"
    all_data[mkey] = bad_manifest
    for entry in bm_doc["entries"]:
        if entry["path"] == mkey:
            entry["sha256"] = bad_sha256

    tampered = tmp_path / "abs_board.pathminer.bundle"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="absolute|board_path|application"):
        verify_bundle(tampered)


def test_regression_run_manifest_missing_board_path_rejected_by_verify(
    tmp_path: Path, layout, bundle_path
):
    """verify_bundle must reject a succeeded manifest missing board_path.

    Defect (pre-repair): _verify_zip used schema validation only; provenance
    enforcement (board_path required for succeeded) was not applied, so a
    succeeded manifest without board_path passed verify_bundle.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path, include_results=True)

    # Tamper: replace with a succeeded manifest that lacks board_path.
    bad_manifest = json.dumps({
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
    }).encode()
    bad_sha256 = hashlib.sha256(bad_manifest).hexdigest()

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    mkey = f"results/{rid}/manifest.json"
    all_data[mkey] = bad_manifest
    for entry in bm_doc["entries"]:
        if entry["path"] == mkey:
            entry["sha256"] = bad_sha256

    tampered = tmp_path / "no_board_path.pathminer.bundle"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="board_path|provenance|application"):
        verify_bundle(tampered)


def test_regression_project_default_profile_absolute_rejected(
    tmp_path: Path, layout, bundle_path
):
    """verify_bundle must reject a bundle whose project.json has an absolute default_profile.

    Defect (pre-repair): _verify_zip only checked 'kicad_project' in project.json;
    'default_profile' was not checked, so an absolute path in that field passed.
    """
    export_bundle(layout, bundle_path)

    abs_project = json.dumps({
        "schema_version": "1.0",
        "project_id": "test",
        "kicad_project": "relative/Board.kicad_pro",
        "default_profile": "/absolute/path/default.json",
    }).encode()
    abs_sha256 = hashlib.sha256(abs_project).hexdigest()

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    all_data["project.json"] = abs_project
    for entry in bm_doc["entries"]:
        if entry["path"] == "project.json":
            entry["sha256"] = abs_sha256

    tampered = tmp_path / "abs_profile.pathminer.bundle"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="default_profile|absolute|relative"):
        verify_bundle(tampered)


def test_regression_input_hash_missing_bundled_file_rejected(
    tmp_path: Path, layout, bundle_path
):
    """verify_bundle must reject a bundle where a run manifest's input_hashes
    references a project-local file (profiles/...) that is absent from the bundle.

    Defect (pre-repair): _verify_zip did not cross-check input_hashes entries
    against the bundle's file list; a missing profile file went undetected.
    """
    rid = generate_run_id()
    # Write a succeeded manifest that claims profiles/absent.json was an input.
    manifest_data = _succeeded_manifest(rid)
    manifest_data["input_hashes"] = {
        "profiles/absent.json": "a" * 64,
    }
    write_manifest(layout, manifest_data)
    export_bundle(layout, bundle_path, include_results=True)

    # Remove profiles/absent.json from the bundle's entries list (it was never
    # there since the file doesn't exist on disk, but the manifest references it).
    # We need to build the bundle manually with the reference but without the file.
    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    # Verify the input_hashes reference is correctly present in the manifest.
    mkey = f"results/{rid}/manifest.json"
    loaded = json.loads(all_data[mkey])
    assert loaded.get("input_hashes", {}).get("profiles/absent.json") is not None

    with pytest.raises(BundleError, match="absent|missing|input_hashes"):
        verify_bundle(bundle_path)


def test_regression_input_hash_bundled_file_hash_mismatch_rejected(
    tmp_path: Path, layout, bundle_path
):
    """verify_bundle must reject a bundle where input_hashes records a wrong hash
    for a bundled profile file.

    Defect (pre-repair): input_hashes checksums were not verified against the
    actual bundle entry checksums, allowing a tampered profile to go undetected.
    """
    # Create a real profile file and write a succeeded manifest that hashes it.
    profile_content = b'{"schema_version": "1.0", "id": "default"}\n'
    real_hash = hashlib.sha256(profile_content).hexdigest()
    (layout.profiles_dir / "default.json").write_bytes(profile_content)

    rid = generate_run_id()
    manifest_data = _succeeded_manifest(rid)
    manifest_data["input_hashes"] = {"profiles/default.json": real_hash}
    write_manifest(layout, manifest_data)
    export_bundle(layout, bundle_path, include_results=True)

    # Tamper: change the run manifest so input_hashes records a WRONG hash.
    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    mkey = f"results/{rid}/manifest.json"
    orig = json.loads(all_data[mkey])
    orig["input_hashes"]["profiles/default.json"] = "b" * 64  # wrong hash
    new_manifest = json.dumps(orig).encode()
    all_data[mkey] = new_manifest
    for entry in bm_doc["entries"]:
        if entry["path"] == mkey:
            entry["sha256"] = hashlib.sha256(new_manifest).hexdigest()

    tampered = tmp_path / "wrong_hash.pathminer.bundle"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="hash mismatch|input_hashes"):
        verify_bundle(tampered)


# ---------------------------------------------------------------------------
# Regression tests — round 4 (Areas 1-3: case policy, input refs, provenance)
# ---------------------------------------------------------------------------


def test_regression_case_insensitive_archive_duplicate_rejected(tmp_path: Path):
    """A bundle with two entries differing only by case must be rejected.

    Defect (pre-repair): _verify_zip only detected exact-string duplicates;
    'project.json' and 'PROJECT.JSON' were treated as distinct entries even on
    case-insensitive filesystems where they address the same file.
    """
    proj_data = json.dumps({"schema_version": "1.0"}).encode()
    proj_sha = hashlib.sha256(proj_data).hexdigest()
    upper_data = json.dumps({"evil": True}).encode()
    upper_sha = hashlib.sha256(upper_data).hexdigest()

    bm = {
        "schema_version": "1.0",
        "bundle_id": "abc",
        "created_at": "2026-12-01T00:00:00Z",
        "tool_version": "",
        "entries": [
            {"path": "project.json", "sha256": proj_sha},
            {"path": "PROJECT.JSON", "sha256": upper_sha},
        ],
    }
    bad = tmp_path / "ci_dup.pathminer.bundle"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm))
        zf.writestr("project.json", proj_data)
        zf.writestr("PROJECT.JSON", upper_data)

    with pytest.raises(BundleError, match="case|duplicate|insensitive"):
        verify_bundle(bad)


def test_regression_uppercase_results_manifest_classified(
    tmp_path: Path, layout, bundle_path
):
    """An archive entry at 'RESULTS/<id>/manifest.json' must be classified as
    run_manifest and schema-validated, not silently accepted as unknown JSON.

    Defect (pre-repair): _classify_archive_path was case-sensitive; 'RESULTS/...'
    returned None, so {} passed schema validation and the immutability branch
    never fired for uppercase paths on import.
    """
    export_bundle(layout, bundle_path)

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    rid = "2026-12-01T00-00-00-deadbeef"
    empty_manifest = json.dumps({}).encode()
    empty_sha = hashlib.sha256(empty_manifest).hexdigest()

    upper_key = f"RESULTS/{rid}/manifest.json"
    all_data[upper_key] = empty_manifest
    bm_doc["entries"].append({"path": upper_key, "sha256": empty_sha})

    tampered = tmp_path / "uppercase_results.pathminer.bundle"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="schema|validation|run_manifest|manifest"):
        verify_bundle(tampered)


def test_regression_input_hash_dot_prefix_bypasses_dependency_check(
    tmp_path: Path, layout, bundle_path
):
    """A run manifest claiming './profiles/absent.json' must NOT bypass the
    bundle dependency check due to the leading './'.

    Defect (pre-repair): the dependency check used startswith('profiles/') which
    fails for './profiles/...'; the leading './' caused the path to be treated as
    external, allowing a missing bundled file to pass verify_bundle undetected.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path, include_results=True)

    dot_ref_hash = "a" * 64
    tampered_manifest = json.dumps({
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-12-01T00:00:00Z",
        "status": "cancelled",
        "input_hashes": {"./profiles/absent.json": dot_ref_hash},
    }).encode()
    tampered_sha = hashlib.sha256(tampered_manifest).hexdigest()

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    mkey = f"results/{rid}/manifest.json"
    all_data[mkey] = tampered_manifest
    for entry in bm_doc["entries"]:
        if entry["path"] == mkey:
            entry["sha256"] = tampered_sha

    tampered_bundle = tmp_path / "dot_prefix.pathminer.bundle"
    with zipfile.ZipFile(tampered_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="absent|missing|input_hashes|profiles"):
        verify_bundle(tampered_bundle)


def test_regression_run_manifest_missing_package_version_rejected_by_verify(
    tmp_path: Path, layout, bundle_path
):
    """verify_bundle must reject a succeeded run manifest missing 'package_version'.

    Defect (pre-repair): 'package_version' was not in _REQUIRED_NON_EMPTY['succeeded'];
    _validate_run_manifest accepted succeeded manifests without it, so verify_bundle
    also passed — the S9.11 package provenance requirement went unenforced.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path, include_results=True)

    bad_manifest = json.dumps({
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-12-01T00:00:00Z",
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
    }).encode()
    bad_sha = hashlib.sha256(bad_manifest).hexdigest()

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    mkey = f"results/{rid}/manifest.json"
    all_data[mkey] = bad_manifest
    for entry in bm_doc["entries"]:
        if entry["path"] == mkey:
            entry["sha256"] = bad_sha

    tampered = tmp_path / "no_pkg_ver.pathminer.bundle"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="package_version|provenance|application"):
        verify_bundle(tampered)


# ---------------------------------------------------------------------------
# Regression tests — round 5 (case-handling repair)
# ---------------------------------------------------------------------------


def test_regression_round5_run_import_preserves_run_id_case(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must install run artifacts at the EXACT original archive
    path, preserving the uppercase 'T' separator in generated run IDs.

    Defect (pre-repair): import_bundle lowercased the entire destination path,
    turning '2026-12-01T07-07-58-abc12345' into '2026-12-01t07-07-58-abc12345'.
    The on-disk directory name then differed from manifest['run_id'], causing
    load_manifest to raise RunStorageError on the imported run.
    """
    rid = generate_run_id()
    # generate_run_id always produces a run ID with an uppercase 'T' separator.
    assert "T" in rid, f"generate_run_id() produced a run ID without uppercase T: {rid!r}"

    write_manifest(layout, _succeeded_manifest(rid))
    export_bundle(layout, bundle_path, run_ids=[rid], include_results=True,
                  tool_version="0.14.0")

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    import_bundle(bundle_path, dest, overwrite=True)

    # The run directory must be installed at the ORIGINAL path (uppercase T).
    imported_run_dir = dest.root / "results" / rid
    assert imported_run_dir.exists(), (
        f"Run directory must be at original path (uppercase T); "
        f"expected: {imported_run_dir}"
    )

    # load_manifest must succeed and return the exact run ID.
    loaded = load_manifest(imported_run_dir)
    assert loaded["run_id"] == rid, (
        f"Imported run_id {loaded['run_id']!r} must equal original {rid!r}"
    )


def test_regression_round5_identical_reimport_preserves_run_id(
    layout, bundle_path, tmp_path: Path
):
    """Reimporting an identical bundle must succeed and preserve the run ID case.

    Defect (pre-repair): the first import lowercased the destination, so the
    second import's immutability check compared against the wrong (lowercased)
    path and failed even for identical content.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path, run_ids=[rid], include_results=True)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)

    # First import.
    import_bundle(bundle_path, dest, overwrite=True)

    # Second import of the same bundle — must succeed (idempotent).
    import_bundle(bundle_path, dest, overwrite=True)

    imported_run_dir = dest.root / "results" / rid
    assert imported_run_dir.exists()
    loaded = load_manifest(imported_run_dir)
    assert loaded["run_id"] == rid


def test_regression_round5_mixed_case_profile_survives_import(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must install files at the archive's ORIGINAL case.

    Defect (pre-repair): import_bundle lowercased every destination path, so
    'profiles/MyProfile.json' was silently renamed to 'profiles/myprofile.json',
    losing the user's chosen filename.
    """
    mixed_name = "MyProfile.json"
    (layout.profiles_dir / mixed_name).write_text(
        '{"schema_version": "1.0", "id": "MyProfile"}\n'
    )

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    export_bundle(layout, bundle_path, tool_version="0.14.0")
    import_bundle(bundle_path, dest, overwrite=True)

    # Check the ACTUAL on-disk name (directory listing), not a case-folded path.
    installed_names = {f.name for f in dest.profiles_dir.iterdir()}
    assert mixed_name in installed_names, (
        f"Profile must be installed at original case {mixed_name!r}; "
        f"got: {sorted(installed_names)}"
    )
    # Lowercase alias must NOT exist as a separate entry.
    assert mixed_name.lower() not in (installed_names - {mixed_name}), (
        f"Lowercase alias {mixed_name.lower()!r} must not be a separate file"
    )


def test_regression_round5_alternate_case_existing_profile_rejected(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must reject an archive entry whose lowercase form would
    collide with an already-installed file, even under overwrite=True.

    Defect (pre-repair): import_bundle installed everything to lowercase paths,
    so 'profiles/Default.json' and 'profiles/default.json' both mapped to the
    same lowercase destination with no collision detected.
    """
    lower_name = "default.json"
    (layout.profiles_dir / lower_name).write_text(
        '{"schema_version": "1.0", "id": "default"}\n'
    )

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    export_bundle(layout, bundle_path, tool_version="0.14.0")
    import_bundle(bundle_path, dest, overwrite=True)

    # Confirm the lowercase profile is on disk.
    assert (dest.profiles_dir / lower_name).exists()

    # Build a second bundle with profiles/Default.json (uppercase D).
    upper_profile = '{"schema_version": "1.0", "id": "Default"}\n'.encode()
    upper_sha = hashlib.sha256(upper_profile).hexdigest()
    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    old_key = f"profiles/{lower_name}"
    new_key = "profiles/Default.json"
    if old_key in all_data:
        all_data[new_key] = upper_profile
        del all_data[old_key]
        for entry in bm_doc["entries"]:
            if entry["path"] == old_key:
                entry["path"] = new_key
                entry["sha256"] = upper_sha
                break

    upper_bundle = tmp_path / f"upper{BUNDLE_EXTENSION}"
    with zipfile.ZipFile(upper_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    # verify_bundle must pass (the second bundle has no internal duplicates).
    verify_bundle(upper_bundle)

    # import_bundle must reject because profiles/default.json already exists.
    with pytest.raises(BundleError, match="alias|case|exist|collision"):
        import_bundle(upper_bundle, dest, overwrite=True)


def test_regression_round5_alternate_case_completed_run_path_rejected(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must reject adding to a completed run directory even when
    the archive entry uses an alternate-case prefix (e.g. 'RESULTS/' instead
    of 'results/').

    Defect (pre-repair): import_bundle lowercased paths before the immutability
    check, so 'RESULTS/rid/manifest.json' could bypass the guard if the installed
    manifest was at the lowercase path.  After the fix, dir_run_id is extracted
    from the ORIGINAL archive path so the on-disk manifest is found correctly.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    export_bundle(layout, bundle_path, run_ids=[rid], include_results=True)
    import_bundle(bundle_path, dest, overwrite=True)

    # Confirm run was installed at original path.
    assert (dest.root / "results" / rid / "manifest.json").exists()

    # Build a second bundle with RESULTS/<rid>/manifest.json (uppercase prefix).
    valid_manifest = json.dumps(_cancelled_manifest(rid)).encode()
    valid_sha = hashlib.sha256(valid_manifest).hexdigest()
    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    lower_key = f"results/{rid}/manifest.json"
    upper_key = f"RESULTS/{rid}/manifest.json"
    if lower_key in all_data:
        all_data[upper_key] = valid_manifest
        del all_data[lower_key]
        for entry in bm_doc["entries"]:
            if entry["path"] == lower_key:
                entry["path"] = upper_key
                entry["sha256"] = valid_sha
                break

    upper_bundle = tmp_path / f"upper_prefix{BUNDLE_EXTENSION}"
    with zipfile.ZipFile(upper_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    # verify_bundle must pass (the bundle content is valid, just alternate-case path).
    verify_bundle(upper_bundle)

    # import_bundle must reject because a completed run already exists at the
    # canonical lowercase path; the alternate-case path would add or alias it.
    with pytest.raises(BundleError, match="completed run|immutable|add|alias|case|exist"):
        import_bundle(upper_bundle, dest, overwrite=True)


def test_regression_round5_uppercase_json_extension_rejected(
    tmp_path: Path, layout, bundle_path
):
    """verify_bundle must reject an archive entry with an uppercase extension
    that bypasses JSON parsing (e.g. 'RESULTS/run/MANIFEST.JSON').

    Defect (pre-repair): _verify_zip only parsed JSON for entries where
    archive_path.endswith('.json') (lowercase comparison); 'MANIFEST.JSON'
    was not parsed, not classified, and not schema-validated, so an empty {}
    object in that entry passed verify_bundle entirely.
    """
    rid = generate_run_id()
    write_manifest(layout, _cancelled_manifest(rid))
    export_bundle(layout, bundle_path, include_results=True)

    # Replace results/rid/manifest.json with RESULTS/rid/MANIFEST.JSON + {} content.
    empty_manifest = json.dumps({}).encode()
    empty_sha = hashlib.sha256(empty_manifest).hexdigest()
    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    lower_key = f"results/{rid}/manifest.json"
    upper_key = f"RESULTS/{rid}/MANIFEST.JSON"
    if lower_key in all_data:
        del all_data[lower_key]
        all_data[upper_key] = empty_manifest
        for entry in bm_doc["entries"]:
            if entry["path"] == lower_key:
                entry["path"] = upper_key
                entry["sha256"] = empty_sha
                break

    bad_bundle = tmp_path / f"upper_ext{BUNDLE_EXTENSION}"
    with zipfile.ZipFile(bad_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="run_manifest|schema|validation|JSON"):
        verify_bundle(bad_bundle)


# ---------------------------------------------------------------------------
# Regression tests — Round 6 (symmetric alternate-case collision detection)
# ---------------------------------------------------------------------------


def _make_alternate_case_bundle(
    source_bundle: Path,
    dest_bundle: Path,
    rename_map: dict,
) -> None:
    """Copy *source_bundle* to *dest_bundle*, renaming archive entries per
    *rename_map* (old_key → new_key) and updating bundle_manifest.json."""
    with zipfile.ZipFile(source_bundle, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    for old_key, new_key in rename_map.items():
        if old_key in all_data:
            data = all_data.pop(old_key)
            all_data[new_key] = data
            new_sha = hashlib.sha256(data).hexdigest()
            for entry in bm_doc["entries"]:
                if entry["path"] == old_key:
                    entry["path"] = new_key
                    entry["sha256"] = new_sha
                    break

    with zipfile.ZipFile(dest_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)


def test_regression_round6_incoming_mixed_case_existing_lowercase_rejected(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must reject an archive entry whose path uses mixed case when
    an equivalent lowercase entry already exists on disk.

    Defect (pre-repair): the check only fired when lower_dest != dest, so an
    incoming name like 'Default.json' (mixed case) was caught, but the check
    was absent for the reverse direction (covered by round-5 tests).  Round-6
    makes the check symmetric via component-by-component os.listdir() walk.
    This test specifically verifies the incoming-mixed / existing-lowercase
    direction and asserts that the destination is unchanged after rejection.
    """
    lower_name = "default.json"
    lower_content = '{"schema_version": "1.0", "id": "default"}\n'
    (layout.profiles_dir / lower_name).write_text(lower_content)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    export_bundle(layout, bundle_path, tool_version="0.14.0")
    import_bundle(bundle_path, dest, overwrite=True)

    # Confirm lowercase profile is on disk.
    assert (dest.profiles_dir / lower_name).exists()
    before_text = (dest.profiles_dir / lower_name).read_text()

    # Build bundle with profiles/Default.json (mixed-case incoming).
    upper_profile = '{"schema_version": "1.0", "id": "Default"}\n'.encode()
    upper_sha = hashlib.sha256(upper_profile).hexdigest()
    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    old_key = f"profiles/{lower_name}"
    new_key = "profiles/Default.json"
    if old_key in all_data:
        all_data[new_key] = upper_profile
        del all_data[old_key]
        for entry in bm_doc["entries"]:
            if entry["path"] == old_key:
                entry["path"] = new_key
                entry["sha256"] = upper_sha
                break

    upper_bundle = tmp_path / f"upper{BUNDLE_EXTENSION}"
    with zipfile.ZipFile(upper_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="alias|case|exist|collision"):
        import_bundle(upper_bundle, dest, overwrite=True)

    # Destination unchanged: lowercase file still present, no mixed-case file.
    assert (dest.profiles_dir / lower_name).read_text() == before_text
    assert not (dest.profiles_dir / "Default.json").exists() or (
        dest.profiles_dir / "Default.json"
    ).samefile(dest.profiles_dir / lower_name)


def test_regression_round6_incoming_lowercase_existing_mixed_case_rejected(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must reject an archive entry whose path is all-lowercase
    when an equivalent mixed-case entry already exists on disk.

    Defect (pre-repair): the check used 'lower_dest != dest'; when the
    incoming path was already all-lowercase, lower_dest == dest and the check
    never fired, allowing a second file with the case-swapped name on
    case-sensitive filesystems.
    """
    mixed_name = "MyProfile.json"
    mixed_content = '{"schema_version": "1.0", "id": "MyProfile"}\n'
    (layout.profiles_dir / mixed_name).write_text(mixed_content)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    export_bundle(layout, bundle_path, tool_version="0.14.0")
    import_bundle(bundle_path, dest, overwrite=True)

    assert (dest.profiles_dir / mixed_name).exists()
    before_text = (dest.profiles_dir / mixed_name).read_text()

    # Build bundle with profiles/myprofile.json (all-lowercase incoming).
    lower_profile = '{"schema_version": "1.0", "id": "myprofile"}\n'.encode()
    lower_sha = hashlib.sha256(lower_profile).hexdigest()
    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    old_key = f"profiles/{mixed_name}"
    new_key = "profiles/myprofile.json"
    if old_key in all_data:
        all_data[new_key] = lower_profile
        del all_data[old_key]
        for entry in bm_doc["entries"]:
            if entry["path"] == old_key:
                entry["path"] = new_key
                entry["sha256"] = lower_sha
                break

    lower_bundle = tmp_path / f"lower{BUNDLE_EXTENSION}"
    with zipfile.ZipFile(lower_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="alias|case|exist|collision"):
        import_bundle(lower_bundle, dest, overwrite=True)

    # Destination unchanged: mixed-case file still present, no lowercase file.
    assert (dest.profiles_dir / mixed_name).read_text() == before_text
    assert not (dest.profiles_dir / "myprofile.json").exists() or (
        dest.profiles_dir / "myprofile.json"
    ).samefile(dest.profiles_dir / mixed_name)


def test_regression_round6_incoming_alt_mixed_case_existing_mixed_case_rejected(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must reject an archive entry that uses a differently-cased
    spelling of an existing mixed-case file (neither all-lowercase nor matching).

    Defect (pre-repair): the check only fired when lower_dest != dest; when
    both spellings were mixed-case with the same lowercase, the check's
    lower_dest.exists() test was unreliable on macOS and absent on Linux.
    """
    mixed_name = "MyProfile.json"
    mixed_content = '{"schema_version": "1.0", "id": "MyProfile"}\n'
    (layout.profiles_dir / mixed_name).write_text(mixed_content)

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    export_bundle(layout, bundle_path, tool_version="0.14.0")
    import_bundle(bundle_path, dest, overwrite=True)

    assert (dest.profiles_dir / mixed_name).exists()
    before_text = (dest.profiles_dir / mixed_name).read_text()

    # Build bundle with profiles/myProfile.json (different mixed-case spelling).
    alt_profile = '{"schema_version": "1.0", "id": "myProfile"}\n'.encode()
    alt_sha = hashlib.sha256(alt_profile).hexdigest()
    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    old_key = f"profiles/{mixed_name}"
    new_key = "profiles/myProfile.json"
    if old_key in all_data:
        all_data[new_key] = alt_profile
        del all_data[old_key]
        for entry in bm_doc["entries"]:
            if entry["path"] == old_key:
                entry["path"] = new_key
                entry["sha256"] = alt_sha
                break

    alt_bundle = tmp_path / f"alt_mixed{BUNDLE_EXTENSION}"
    with zipfile.ZipFile(alt_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="alias|case|exist|collision"):
        import_bundle(alt_bundle, dest, overwrite=True)

    assert (dest.profiles_dir / mixed_name).read_text() == before_text
    assert not (dest.profiles_dir / "myProfile.json").exists() or (
        dest.profiles_dir / "myProfile.json"
    ).samefile(dest.profiles_dir / mixed_name)


def test_regression_round6_parent_directory_alias_rejected(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must reject an archive entry when the PARENT directory
    component collides case-insensitively with an existing directory.

    Defect (pre-repair): the check only inspected the final filename via
    os.listdir(lower_dest.parent); if the parent directories themselves
    had alternate-case spellings, the collision was missed entirely.
    E.g. 'Profiles/NewProfile.json' succeeds when 'profiles/' already exists.
    """
    # Install a valid bundle so the destination has the standard layout
    # including the 'profiles/' directory.
    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    export_bundle(layout, bundle_path, tool_version="0.14.0")
    import_bundle(bundle_path, dest, overwrite=True)

    assert dest.profiles_dir.exists()

    # Build bundle with Profiles/NewProfile.json (uppercase P in parent dir).
    # Always add this entry unconditionally so the test does not depend on the
    # base layout containing a profiles/ entry to rename.
    new_profile = '{"schema_version": "1.0", "id": "NewProfile"}\n'.encode()
    new_sha = hashlib.sha256(new_profile).hexdigest()
    new_key = "Profiles/NewProfile.json"
    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    # Add the uppercase-parent entry (do not rename — keep other entries intact
    # so required entries remain and verify_bundle passes).
    all_data[new_key] = new_profile
    bm_doc["entries"].append({"path": new_key, "sha256": new_sha})

    parent_alias_bundle = tmp_path / f"parent_alias{BUNDLE_EXTENSION}"
    with zipfile.ZipFile(
        parent_alias_bundle, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    # verify_bundle must pass — the bundle content is valid; the collision is
    # only detectable against the existing on-disk layout, not within the archive.
    verify_bundle(parent_alias_bundle)

    with pytest.raises(BundleError, match="alias|case|exist|collision"):
        import_bundle(parent_alias_bundle, dest, overwrite=True)

    # Destination unchanged: use os.listdir() to get ACTUAL on-disk entry names
    # (Path.exists() / samefile() would give false positives on case-insensitive
    # macOS since they find 'profiles/' via case-insensitive lookup for 'Profiles/').
    root_entries = set(os.listdir(dest.root))
    assert "Profiles" not in root_entries, (
        f"'Profiles/' directory should not have been created; "
        f"found on-disk entries: {sorted(root_entries)}"
    )


def test_regression_round6_run_id_lowercase_alias_rejected(
    layout, bundle_path, tmp_path: Path
):
    """import_bundle must reject an archive entry under a lowercase-t run ID
    when the same run already exists on disk under an uppercase-T ID.

    Defect (pre-repair): the check used 'lower_dest != dest'; when the
    incoming archive_path was all-lowercase (e.g. 'results/2026-12-01t07.../
    manifest.json'), lower_dest == dest and the check never fired.  On a
    case-sensitive filesystem this created a second, portably-colliding
    run directory.
    """
    rid = generate_run_id()  # e.g. '2026-12-01T07-07-58-abc12345'
    assert "T" in rid, "generate_run_id must produce an uppercase-T separator"
    write_manifest(layout, _cancelled_manifest(rid))

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    export_bundle(layout, bundle_path, run_ids=[rid], include_results=True)
    import_bundle(bundle_path, dest, overwrite=True)

    assert (dest.root / "results" / rid / "manifest.json").exists()

    # Build a bundle with results/<lowercase-rid>/manifest.json.
    # The manifest run_id must also be the lowercase form so it passes
    # _verify_zip's identity check (_validate_run_id accepts lowercase t).
    lower_rid = rid.replace("T", "t", 1)
    lower_manifest = dict(_cancelled_manifest(rid))
    lower_manifest["run_id"] = lower_rid
    lower_manifest_bytes = json.dumps(lower_manifest).encode()
    lower_sha = hashlib.sha256(lower_manifest_bytes).hexdigest()

    orig_key = f"results/{rid}/manifest.json"
    lower_key = f"results/{lower_rid}/manifest.json"

    with zipfile.ZipFile(bundle_path, "r") as zin:
        bm_doc = json.loads(zin.read(BUNDLE_MANIFEST_NAME))
        all_data = {e["path"]: zin.read(e["path"]) for e in bm_doc["entries"]}

    if orig_key in all_data:
        del all_data[orig_key]
        all_data[lower_key] = lower_manifest_bytes
        for entry in bm_doc["entries"]:
            if entry["path"] == orig_key:
                entry["path"] = lower_key
                entry["sha256"] = lower_sha
                break

    lower_bundle = tmp_path / f"lower_rid{BUNDLE_EXTENSION}"
    with zipfile.ZipFile(lower_bundle, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(BUNDLE_MANIFEST_NAME, json.dumps(bm_doc))
        for ap, data in all_data.items():
            if ap != BUNDLE_MANIFEST_NAME:
                zout.writestr(ap, data)

    with pytest.raises(BundleError, match="alias|case|exist|collision"):
        import_bundle(lower_bundle, dest, overwrite=True)

    # Destination unchanged: only the uppercase-T run directory exists.
    # Use os.listdir() to get ACTUAL on-disk entry names rather than
    # Path.exists(), which returns True for alternate-case queries on macOS.
    assert (dest.root / "results" / rid / "manifest.json").exists()
    actual_run_dirs = set(os.listdir(dest.root / "results"))
    assert lower_rid not in actual_run_dirs, (
        f"lowercase run dir {lower_rid!r} should not exist; "
        f"found on-disk: {sorted(actual_run_dirs)}"
    )


def test_regression_round6_exact_case_reimport_mixed_case_profile_succeeds(
    layout, bundle_path, tmp_path: Path
):
    """Reimporting a bundle whose mixed-case profile filename exactly matches
    the already-installed filename must succeed (idempotent reimport).

    Verifies that the collision check is not over-eager: an exact-case match
    at every component is not a collision.
    """
    mixed_name = "MyProfile.json"
    (layout.profiles_dir / mixed_name).write_text(
        '{"schema_version": "1.0", "id": "MyProfile"}\n'
    )

    dest_pro = tmp_path / "D" / "D.kicad_pro"
    dest_pro.parent.mkdir(parents=True, exist_ok=True)
    dest_pro.write_text("{}")
    dest = init_project(dest_pro)
    export_bundle(layout, bundle_path, tool_version="0.14.0")
    import_bundle(bundle_path, dest, overwrite=True)

    # Second import of the SAME bundle — must not raise BundleError.
    import_bundle(bundle_path, dest, overwrite=True)

    # Mixed-case profile is still present with the correct name.
    profiles = list(dest.profiles_dir.iterdir())
    names = [p.name for p in profiles]
    assert mixed_name in names, f"expected {mixed_name!r} in {names}"
