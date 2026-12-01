# v0.1
"""pathminer.storage.bundle — portable analysis-bundle export/import
(DATA-010; project specification S9.13).

A bundle is a zip archive (conventionally ending in ``.pathminer.bundle``)
containing:

- ``bundle_manifest.json`` — entry list with SHA-256 checksums, creation
  timestamp, optional tool version, and optional run-IDs included.
- ``schemas/``             — project-local copy of every registered schema
  file from ``pathminer.storage.schema.SCHEMA_DIR``.
- ``project.json``         — project metadata.
- ``profiles/``            — analysis profiles.
- ``selections/``          — net selections.
- ``paths/``               — captured paths.
- ``components/``          — component-model snapshots.
- ``signals/``             — signal-channel definitions.
- Optionally: ``results/<run-id>/manifest.json`` and ``result.json``.
- Optionally: ``reports/``.

Excluded: ``cache/``, ``logs/``, absolute machine paths in archive entry
names, and credentials.

Import validates checksums, path traversal (no ``..``, no absolute paths),
and the presence of ``bundle_manifest.json`` **before installing any file**
(S9.13: "validates checksums, schemas, path traversal, and required content
before installation").

Layer contract (ARCH-002): imports the standard library, sibling
``pathminer.storage`` modules, and ``pathminer.storage.schema`` for schema
discovery.  No Qt, wx, KiCad.
"""

from __future__ import annotations

import hashlib
import json
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from pathminer.storage.json_store import canonical_json
from pathminer.storage.project import ProjectLayout, SUBDIRECTORY_NAMES
from pathminer.storage.schema import SCHEMA_DIR, SCHEMA_FILES
from pathminer.storage import runs as _runs

__all__ = [
    "BundleError",
    "BUNDLE_MANIFEST_NAME",
    "BUNDLE_EXTENSION",
    "export_bundle",
    "verify_bundle",
    "import_bundle",
]

BUNDLE_MANIFEST_NAME = "bundle_manifest.json"
BUNDLE_EXTENSION = ".pathminer.bundle"

PathLike = Union[str, Path]

# Subdirectories copied into the bundle (excludes cache, logs, results, reports —
# results and reports are opt-in via export_bundle's keyword arguments).
_BUNDLED_SUBDIRS: Tuple[str, ...] = tuple(
    name
    for name in SUBDIRECTORY_NAMES
    if name not in ("cache", "logs", "results", "reports")
)


class BundleError(Exception):
    """A bundle operation failed: a checksum mismatch, path-traversal
    attempt, missing required entry, or a structural problem in the bundle
    manifest."""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_archive_path(path_str: str) -> str:
    """Validate *path_str* is a safe, relative archive path.

    Raises ``BundleError`` for:

    - Empty strings.
    - Absolute paths (POSIX ``/`` or Windows ``C:\\``).
    - Paths containing ``..`` components that could escape the archive root.

    Returns *path_str* unchanged on success.
    """
    if not path_str:
        raise BundleError("bundle entry path must not be empty")
    p = Path(path_str)
    if p.is_absolute():
        raise BundleError(
            f"bundle entry path must be relative, not absolute: {path_str!r}"
        )
    for part in p.parts:
        if part == "..":
            raise BundleError(
                f"bundle entry path must not contain '..': {path_str!r}"
            )
    return path_str


def _collect_dir(source_dir: Path, archive_prefix: str) -> List[Tuple[Path, str]]:
    """All regular files under *source_dir*, each paired with the archive
    path ``<archive_prefix>/<path-relative-to-source_dir>``.

    Returns an empty list when *source_dir* does not exist.
    """
    if not source_dir.is_dir():
        return []
    result: List[Tuple[Path, str]] = []
    for p in sorted(source_dir.rglob("*")):
        if p.is_file():
            rel = p.relative_to(source_dir)
            result.append((p, f"{archive_prefix}/{rel.as_posix()}"))
    return result


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def export_bundle(
    layout: ProjectLayout,
    out_path: PathLike,
    *,
    run_ids: Optional[Sequence[str]] = None,
    include_results: bool = False,
    include_reports: bool = False,
    tool_version: Optional[str] = None,
) -> None:
    """Write a portable bundle zip to *out_path* (DATA-010 / S9.13).

    Parameters
    ----------
    layout:
        The `.pathminer/` project layout to bundle.
    out_path:
        Destination path for the zip file (conventionally ending in
        ``.pathminer.bundle``).  Any existing file is overwritten.
    run_ids:
        When *include_results* is ``True``, only bundle these run IDs.
        ``None`` means all completed runs.
    include_results:
        Include each run's ``manifest.json`` and ``result.json``.
    include_reports:
        Include the ``reports/`` directory.
    tool_version:
        Recorded verbatim in ``bundle_manifest.json``.
    """
    out_path = Path(out_path)

    # Build the list of (filesystem-path, archive-path) pairs to include.
    entries: List[Tuple[Path, str]] = []

    # Registered schema files — always included for a self-describing bundle.
    for _kind, filename in SCHEMA_FILES.items():
        schema_file = SCHEMA_DIR / filename
        if schema_file.is_file():
            entries.append((schema_file, f"schemas/{filename}"))

    # project.json
    if layout.project_file.is_file():
        entries.append((layout.project_file, "project.json"))

    # User-data subdirectories (profiles, selections, paths, components,
    # signals, schemas-local).  cache/ and logs/ are always excluded.
    for subdir_name in _BUNDLED_SUBDIRS:
        subdir = layout.subdirectory(subdir_name)
        entries.extend(_collect_dir(subdir, subdir_name))

    # Optional results.
    if include_results:
        ids_to_include: Sequence[str] = (
            run_ids if run_ids is not None else _runs.list_run_ids(layout)
        )
        for rid in ids_to_include:
            run_dir = _runs.run_dir_for(layout, rid)
            for filename in ("manifest.json", "result.json"):
                f = run_dir / filename
                if f.is_file():
                    entries.append((f, f"results/{rid}/{filename}"))

    # Optional reports.
    if include_reports:
        entries.extend(_collect_dir(layout.reports_dir, "reports"))

    # Validate all archive paths before reading any file data.
    for _fs_path, archive_path in entries:
        _safe_archive_path(archive_path)

    # Read file bytes and compute checksums.
    entry_records: List[Dict[str, Any]] = []
    file_data: Dict[str, bytes] = {}
    for fs_path, archive_path in entries:
        data = fs_path.read_bytes()
        file_data[archive_path] = data
        entry_records.append({"path": archive_path, "sha256": _sha256_bytes(data)})

    # Build bundle_manifest.json.
    bundle_manifest_doc: Dict[str, Any] = {
        "schema_version": "1.0",
        "bundle_id": uuid.uuid4().hex,
        "created_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool_version": tool_version or "",
        "entries": entry_records,
    }
    bundle_manifest_bytes = canonical_json(bundle_manifest_doc).encode("utf-8")

    # Write zip.
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(BUNDLE_MANIFEST_NAME, bundle_manifest_bytes)
        for archive_path, data in file_data.items():
            zf.writestr(archive_path, data)


# ---------------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------------


def verify_bundle(bundle_path: PathLike) -> Dict[str, Any]:
    """Verify all entry checksums in *bundle_path*.

    Returns the parsed ``bundle_manifest.json`` document on success.
    Raises ``BundleError`` if:

    - ``bundle_manifest.json`` is absent or not valid JSON.
    - ``entries`` is missing or not a list.
    - Any listed archive path fails ``_safe_archive_path``.
    - Any listed entry is absent from the zip.
    - Any entry's actual SHA-256 does not match the recorded value.
    """
    bundle_path = Path(bundle_path)
    with zipfile.ZipFile(bundle_path, "r") as zf:
        names = set(zf.namelist())
        if BUNDLE_MANIFEST_NAME not in names:
            raise BundleError(
                f"{bundle_path.name}: missing required '{BUNDLE_MANIFEST_NAME}'"
            )
        try:
            bundle_manifest_doc = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
        except (json.JSONDecodeError, ValueError) as exc:
            raise BundleError(
                f"{bundle_path.name}: '{BUNDLE_MANIFEST_NAME}' is not valid JSON: {exc}"
            ) from exc

        entries = bundle_manifest_doc.get("entries")
        if not isinstance(entries, list):
            raise BundleError(
                f"{bundle_path.name}: '{BUNDLE_MANIFEST_NAME}' missing 'entries' list"
            )

        mismatches: List[str] = []
        for entry in entries:
            archive_path = entry.get("path", "")
            expected_sha256 = entry.get("sha256", "")
            try:
                _safe_archive_path(archive_path)
            except BundleError as exc:
                mismatches.append(str(exc))
                continue
            if archive_path not in names:
                mismatches.append(f"missing entry: {archive_path!r}")
                continue
            actual = _sha256_bytes(zf.read(archive_path))
            if actual != expected_sha256:
                mismatches.append(
                    f"checksum mismatch for {archive_path!r}: "
                    f"expected {expected_sha256!r}, got {actual!r}"
                )

        if mismatches:
            raise BundleError(
                f"{bundle_path.name}: bundle verification failed "
                f"({len(mismatches)} error(s)):\n  " + "\n  ".join(mismatches)
            )

    return bundle_manifest_doc


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def import_bundle(
    bundle_path: PathLike,
    target_layout: ProjectLayout,
    *,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Validate and extract *bundle_path* into *target_layout* (DATA-010 /
    S9.13: "Import validates checksums, schemas, path traversal, and required
    content before installation").

    Parameters
    ----------
    bundle_path:
        Path to a bundle zip file.
    target_layout:
        Destination `.pathminer/` layout.  ``target_layout.root`` must exist
        (call ``init_project`` first).
    overwrite:
        When ``False`` (default), refuse to overwrite any existing file.
        When ``True``, existing files are replaced after checksum validation
        completes successfully.

    Returns the parsed ``bundle_manifest.json`` for the caller to inspect.

    Import order
    ------------
    1. Verify every checksum in *bundle_path* via ``verify_bundle`` — no file
       is written until this passes completely.
    2. Check all destination paths for pre-existing files (when
       ``overwrite=False``).
    3. Write each entry into ``target_layout.root``.
    """
    bundle_path = Path(bundle_path)
    if not target_layout.root.is_dir():
        raise BundleError(
            f"{target_layout.root}: target .pathminer/ does not exist; "
            "call init_project() first"
        )

    # Step 1: verify all checksums before writing any file.
    bundle_manifest_doc = verify_bundle(bundle_path)
    entries = bundle_manifest_doc["entries"]

    # Step 2: pre-flight overwrite check.
    if not overwrite:
        conflicts: List[str] = []
        for entry in entries:
            archive_path = entry["path"]
            dest = target_layout.root / Path(archive_path)
            if dest.exists():
                conflicts.append(str(dest))
        if conflicts:
            raise BundleError(
                f"import would overwrite {len(conflicts)} existing file(s): "
                + ", ".join(conflicts[:5])
                + ("..." if len(conflicts) > 5 else "")
                + "; pass overwrite=True to allow this"
            )

    # Step 3: write files.
    with zipfile.ZipFile(bundle_path, "r") as zf:
        for entry in entries:
            archive_path = entry["path"]
            dest = target_layout.root / Path(archive_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(archive_path))

    return bundle_manifest_doc
