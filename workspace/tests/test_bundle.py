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
"""

from __future__ import annotations

import hashlib
import json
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
from pathminer.storage.runs import generate_run_id, write_manifest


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
    """A layout with a profile and a selection file."""
    (layout.profiles_dir / "default.json").write_text(
        '{"schema_version": "1.0", "id": "default"}\n'
    )
    (layout.selections_dir / "net1.json").write_text(
        '{"schema_version": "1.0", "id": "net1"}\n'
    )
    return layout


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
    manifest = {
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "succeeded",
    }
    write_manifest(layout, manifest)
    export_bundle(layout, bundle_path)  # include_results=False by default
    with zipfile.ZipFile(bundle_path) as zf:
        names = zf.namelist()
    assert not any(n.startswith("results/") for n in names)


def test_export_bundle_include_results(layout, bundle_path):
    rid = generate_run_id()
    manifest = {
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "succeeded",
    }
    write_manifest(layout, manifest)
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
        write_manifest(
            layout,
            {"schema_version": "1.0", "run_id": rid,
             "timestamp": "2026-11-30T00:00:00Z", "status": "succeeded"},
        )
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
    manifest = {
        "schema_version": "1.0",
        "run_id": rid,
        "timestamp": "2026-11-30T00:00:00Z",
        "status": "succeeded",
        "board_hash": "abc123",
        "runtime_s": 0.5,
    }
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
# Helpers (zip manipulation for failure tests)
# ---------------------------------------------------------------------------


def _tamper_zip_entry(zip_path: Path, entry_name: str, new_content: bytes) -> None:
    """Replace *entry_name* in *zip_path* with *new_content*, leaving
    checksums in bundle_manifest.json unchanged (so verify detects the tamper)."""
    import shutil, tempfile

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
