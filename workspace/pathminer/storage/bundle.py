# v0.2
"""pathminer.storage.bundle — portable analysis-bundle export/import
(DATA-010; project specification S9.13).

A bundle is a zip archive (conventionally ending in ``.pathminer.bundle``)
containing:

- ``bundle_manifest.json`` — entry list with SHA-256 checksums, creation
  timestamp, optional tool version.  Format version ``"1.0"``.
- ``schemas/``             — project-local copy of every registered schema
  file from ``pathminer.storage.schema.SCHEMA_DIR`` (canonical source only;
  the ``.pathminer/schemas/`` subdirectory is excluded from bundled user data
  to avoid duplicate archive entries — Group 5 repair).
- ``project.json``         — project metadata.
- ``profiles/``            — analysis profiles.
- ``selections/``          — net selections.
- ``paths/``               — captured paths.
- ``components/``          — component-model snapshots.
- ``signals/``             — signal-channel definitions.
- Optionally: all files under ``results/<run-id>/`` (manifest, result, maps,
  diagnostics — Group 5 repair: previously only manifest.json + result.json).
- Optionally: ``reports/``.

Excluded: ``cache/``, ``logs/``, ``.pathminer/schemas/`` (the local schemas
copy; canonical SCHEMA_DIR schemas are always used instead), and absolute
machine paths in archive entry names.

Security and correctness properties
------------------------------------
``_safe_archive_path`` (Group 2 repair):
  Checks both POSIX (``/``) and Windows (``C:\\``, ``\\\\server``) absolute
  paths regardless of the host OS, and splits on both ``/`` and ``\\`` to
  catch backslash-traversal sequences such as ``..\\evil`` that
  ``Path(str).parts`` misses on POSIX.

``verify_bundle`` / ``_verify_zip`` (Group 1 repair):
  - Checks for duplicate zip entry names before anything else.
  - Validates ``bundle_manifest.json`` shape and supported version.
  - Validates every entry record (non-empty ``path``, 64-hex ``sha256``,
    no duplicate paths).
  - Checks every ``.json`` entry decodes as valid JSON.
  - Validates recognised entries (``project.json``, ``profiles/*.json``,
    ``selections/*.json``, ``results/*/manifest.json``, …) against the
    corresponding registered schema via ``validate_document``.

``import_bundle`` (Groups 1, 2, 3 repair):
  - Opens the zip exactly once: verifies checksums and validates content,
    reads all entry bytes into memory, closes zip.  Later installation uses
    the in-memory bytes, never re-opening the archive (Group 3: same verified
    content is installed, not an unchecked replacement).
  - Validates that every destination path is contained within
    ``target_layout.root`` after symlink resolution (Group 2: symlink escape
    prevention).
  - Immutable manifest guard: a ``results/<run-id>/manifest.json`` that
    already exists and has the SAME content is silently skipped (idempotent
    reimport).  If existing content DIFFERS, the import is rejected regardless
    of ``overwrite`` — an immutable run manifest must not be replaced
    (Group 3: bypassing ``write_manifest``'s immutability guard was possible).
  - Staged installation: every file is first written to a temp sibling, then
    atomically renamed.  On any failure during staging, all temp files are
    cleaned up and the destinations are left intact (Group 3: direct
    ``dest.write_bytes`` was not all-or-nothing).

Export consistency (Group 5 repair):
  - ``"schemas"`` removed from ``_BUNDLED_SUBDIRS``.  SCHEMA_DIR provides
    the canonical set; the project-local copy in ``.pathminer/schemas/``
    would create duplicate archive paths.
  - Run artifact collection now uses ``_collect_dir(run_dir, ...)`` to include
    all present files (maps, diagnostics, etc.) not just a hard-coded list.
  - Source symlinks that resolve outside ``layout.root`` are rejected with
    ``BundleError`` rather than silently included.

Layer contract (ARCH-002): imports the standard library, sibling
``pathminer.storage`` modules, and ``pathminer.storage.schema`` for schema
discovery and validation.  No Qt, wx, KiCad.
"""

from __future__ import annotations

import hashlib
import json
import ntpath
import os
import posixpath
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from pathminer.storage.json_store import canonical_json
from pathminer.storage.project import ProjectLayout, SUBDIRECTORY_NAMES
from pathminer.storage.schema import (
    SCHEMA_DIR,
    SCHEMA_FILES,
    ValidationError,
    validate_document,
)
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

# Version token accepted in bundle_manifest.json.  New versions add here and
# to the reader in ``_validate_bundle_manifest_shape``.
_BUNDLE_MANIFEST_SUPPORTED_VERSIONS = frozenset(["1.0"])

PathLike = Union[str, Path]

# Subdirectories copied into the bundle.  "schemas" is intentionally excluded:
# the canonical SCHEMA_DIR schemas are always exported under schemas/; including
# .pathminer/schemas/ as well creates duplicate archive paths when a bundle is
# imported and then re-exported (Group 5 repair).  "cache", "logs" are excluded
# because they are machine-specific and regenerable.  "results" and "reports"
# are opt-in via export_bundle's keyword arguments.
_BUNDLED_SUBDIRS: Tuple[str, ...] = tuple(
    name
    for name in SUBDIRECTORY_NAMES
    if name not in ("cache", "logs", "results", "reports", "schemas")
)

# Archive-path → schema kind for enclosed-document validation.
# Exact-path matches; pattern matching is in _classify_archive_path.
_EXACT_SCHEMA_KIND: Dict[str, str] = {
    "project.json": "project",
}

# Application-path fields in project.json that must be relative (round 3).
# Mirrors pathminer.storage.project._APPLICATION_PATH_FIELDS.
_PROJECT_APP_PATH_FIELDS: Tuple[str, ...] = ("kicad_project", "default_profile")

# Subdirectory prefixes whose files are always bundled; files in input_hashes
# with these prefixes must be present in the bundle (round 3 input-hash check).
_BUNDLED_PREFIXES: Tuple[str, ...] = (
    "profiles/", "selections/", "paths/", "components/", "signals/",
)


class BundleError(Exception):
    """A bundle operation failed: a checksum mismatch, path-traversal
    attempt, missing required entry, structural problem in the bundle
    manifest, or enclosed document validation failure."""


# ---------------------------------------------------------------------------
# Path safety helpers
# ---------------------------------------------------------------------------


def _safe_archive_path(path_str: str) -> str:
    """Validate *path_str* is a safe, relative archive path.

    Group 2 repair: the previous implementation used ``Path(path_str)`` which
    on POSIX does not detect Windows absolute paths (``C:\\path``) or
    backslash traversal (``..\\evil``).  This version checks both
    independently of the host OS.

    Raises ``BundleError`` for:

    - Empty strings.
    - POSIX-absolute paths (``/...``).
    - Windows-absolute paths (``C:\\...``, ``\\\\server\\...``, ``\\...``).
    - Any component equal to ``..`` when split on ``/`` **or** ``\\``.
    - UNC-style paths starting with ``\\\\``.

    Returns *path_str* unchanged on success.
    """
    if not path_str:
        raise BundleError("bundle entry path must not be empty")

    # Round 3: reject any backslash — the canonical archive format uses POSIX
    # forward slashes only.  Backslash traversal was previously caught by
    # splitting; now the character itself is disallowed so "profiles\default.json"
    # and similar Windows-style paths are rejected before any further analysis.
    if "\\" in path_str:
        raise BundleError(
            f"bundle entry path must not contain backslashes; "
            f"use forward slashes only: {path_str!r}"
        )

    # Round 3: reject Windows drive-relative paths (e.g. "C:relative.json").
    # ntpath.isabs returns False for these (they are drive-relative, not absolute)
    # so they pass the Windows-absolute check below.  Reject them explicitly.
    if len(path_str) >= 2 and path_str[1] == ":" and path_str[0].isalpha():
        raise BundleError(
            f"bundle entry path must not contain a Windows drive qualifier: {path_str!r}"
        )

    # Check absolute — POSIX and Windows forms, regardless of host OS.
    if posixpath.isabs(path_str):
        raise BundleError(
            f"bundle entry path must be relative, not an absolute POSIX path: {path_str!r}"
        )
    if ntpath.isabs(path_str):
        raise BundleError(
            f"bundle entry path must be relative, not an absolute Windows path: {path_str!r}"
        )
    # UNC paths: ntpath.isabs catches \\server\share, but catch \\ prefix
    # explicitly for clarity.
    if path_str.startswith("\\\\"):
        raise BundleError(
            f"bundle entry path must be relative, not a UNC path: {path_str!r}"
        )

    # Check traversal — split on BOTH separators so "..\\evil" is caught on
    # POSIX where Path("..\\evil").parts gives one component ("..\\evil"),
    # not two ("..","evil").  Also reject lone '.' components (round 2:
    # canonical-path enforcement; './project.json' aliases 'project.json').
    components: List[str] = []
    for part in path_str.replace("\\", "/").split("/"):
        components.append(part)
    for component in components:
        if component == "..":
            raise BundleError(
                f"bundle entry path must not contain '..': {path_str!r}"
            )
        if component == ".":
            raise BundleError(
                f"bundle entry path must not contain '.' components: {path_str!r}"
            )

    return path_str


def _canonical_archive_path(path_str: str) -> str:
    """Validate *path_str* is in canonical archive-path form and return it.

    Round 2: a canonical path has no leading ``./``, no ``.`` components, and
    no empty components from redundant slashes.  Calls ``_safe_archive_path``
    first (rejects ``..``, absolute, and ``.`` components), then checks for
    empty components.

    Raises ``BundleError`` for any non-canonical or unsafe input.
    """
    _safe_archive_path(path_str)
    # Also reject empty components (redundant slashes, e.g. "foo//bar").
    for component in path_str.replace("\\", "/").split("/"):
        if component == "":
            raise BundleError(
                f"bundle entry path must not contain empty components "
                f"(redundant slashes): {path_str!r}"
            )
    return path_str


def _classify_archive_path(archive_path: str) -> Optional[str]:
    """Return the registered schema kind for *archive_path*, or ``None`` if
    the path is not a recognised schema-validated document.

    Round 4: normalises *archive_path* to lowercase before all comparisons so
    that alternate-case reserved names (e.g. ``RESULTS/x/manifest.json``) are
    classified the same as their canonical lowercase counterparts.

    Recognised patterns (matched case-insensitively):
    - ``project.json``                       → ``project``
    - ``profiles/<name>.json``               → ``analysis_profile``
    - ``selections/<name>.json``             → ``net_selection``
    - ``paths/<name>.json``                  → ``captured_path``
    - ``components/<name>.json``             → ``component_model``
    - ``signals/<name>.json``                → ``signal_channels``
    - ``results/<run-id>/manifest.json``     → ``run_manifest``
    - ``results/<run-id>/result.json``       → ``result``
    """
    lower = archive_path.lower()
    if lower in _EXACT_SCHEMA_KIND:
        return _EXACT_SCHEMA_KIND[lower]
    parts = tuple(PurePosixPath(lower).parts)
    if len(parts) == 2 and parts[1].endswith(".json"):
        prefix_map: Dict[str, str] = {
            "profiles": "analysis_profile",
            "selections": "net_selection",
            "paths": "captured_path",
            "components": "component_model",
            "signals": "signal_channels",
        }
        return prefix_map.get(parts[0])
    if len(parts) == 3 and parts[0] == "results" and parts[2] == "manifest.json":
        return "run_manifest"
    if len(parts) == 3 and parts[0] == "results" and parts[2] == "result.json":
        return "result"
    return None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonicalize_input_ref(key: str) -> Optional[str]:
    """Normalize an input_hashes key to canonical POSIX form for the bundle
    dependency check (round 4 portable identity policy).

    Returns ``None`` for keys that are invalid (backslash, absolute path, or
    traversal) — these are silently skipped in the dependency check since the
    write-time validator (``_validate_run_manifest``) rejects them before they
    can appear in a legitimately exported bundle.

    For crafted bundles, strips redundant '.' components (including leading './')
    and empty components from redundant separators so that './profiles/x.json'
    and 'profiles//x.json' both resolve to 'profiles/x.json'.
    """
    if "\\" in key:
        return None
    if posixpath.isabs(key) or ntpath.isabs(key):
        return None
    canonical_parts: List[str] = []
    for comp in key.split("/"):
        if comp == "..":
            return None  # traversal — cannot safely normalize
        if comp == "" or comp == ".":
            continue   # skip empty (redundant separator) and dot components
        canonical_parts.append(comp)
    if not canonical_parts:
        return None
    return "/".join(canonical_parts)


def _collect_dir(source_dir: Path, archive_prefix: str) -> List[Tuple[Path, str]]:
    """All regular files under *source_dir*, each paired with the archive
    path ``<archive_prefix>/<path-relative-to-source_dir>``.

    Returns an empty list when *source_dir* does not exist.  Symlinks that
    resolve outside the filesystem are excluded; the caller may further filter
    for containment within a layout root.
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
# Bundle manifest shape validation (Group 1 repair)
# ---------------------------------------------------------------------------


def _check_alternate_case_collision(archive_path: str, target_root: Path) -> None:
    """Raise ``BundleError`` when any component of *archive_path* has an
    alternate-case spelling of an existing entry under *target_root*.

    Walks each POSIX path component from *target_root* downwards, using
    ``os.listdir()`` at each level to retrieve the ACTUAL on-disk entry names.
    If a directory entry matches the incoming component case-insensitively but
    not exactly, the import is rejected before any file is written.

    Stops early (no error) when a component has no existing counterpart — a
    brand-new file or sub-directory introduces no alias ambiguity.

    This works symmetrically regardless of the host filesystem:
    - Case-sensitive (Linux): ``exists()`` is useless for detecting aliases;
      only ``os.listdir()`` surfaces the differently-cased sibling.
    - Case-insensitive (macOS): ``exists()`` / ``samefile()`` conflate
      reimports with collisions; ``os.listdir()`` returns the ACTUAL stored
      name so the two cases are distinguishable.

    Does not depend on ``lower_dest.exists()`` or ``lower_dest != dest``.
    """
    parts = PurePosixPath(archive_path).parts
    current = target_root
    for part in parts:
        try:
            entries = os.listdir(current)
        except OSError:
            return  # Cannot list directory; treat as no existing entries.
        part_lower = part.lower()
        for entry in entries:
            if entry.lower() == part_lower:
                if entry != part:
                    raise BundleError(
                        f"import path {archive_path!r} has an alternate-case alias "
                        f"at component {part!r} (existing on-disk entry: {entry!r}); "
                        f"this would create a filesystem collision on case-sensitive "
                        f"filesystems"
                    )
                # Exact match — descend for the next component.
                current = current / part
                break
        else:
            # No case-insensitive match at this level — path not yet on disk.
            return


def _validate_bundle_manifest_shape(doc: Any, archive_name: str) -> None:
    """Validate the shape, version, and entry records of a parsed
    ``bundle_manifest.json`` document (Group 1 repair).

    Raises ``BundleError`` for:
    - ``doc`` is not a JSON object.
    - Missing required fields (``schema_version``, ``bundle_id``,
      ``created_at``, ``entries``).
    - Unsupported ``schema_version``.
    - ``entries`` is not a list.
    - Any entry is not an object with string ``path`` and 64-hex ``sha256``.
    - Duplicate ``path`` values in ``entries``.
    """
    if not isinstance(doc, dict):
        raise BundleError(
            f"{archive_name}: '{BUNDLE_MANIFEST_NAME}' must be a JSON object, "
            f"got {type(doc).__name__}"
        )
    missing = [
        f for f in ("schema_version", "bundle_id", "created_at", "entries")
        if f not in doc
    ]
    if missing:
        raise BundleError(
            f"{archive_name}: '{BUNDLE_MANIFEST_NAME}' missing required "
            f"field(s): {', '.join(missing)}"
        )
    version = doc.get("schema_version")
    if version not in _BUNDLE_MANIFEST_SUPPORTED_VERSIONS:
        raise BundleError(
            f"{archive_name}: '{BUNDLE_MANIFEST_NAME}' has unsupported "
            f"schema_version {version!r}; supported: "
            f"{', '.join(sorted(_BUNDLE_MANIFEST_SUPPORTED_VERSIONS))}"
        )
    entries = doc["entries"]
    if not isinstance(entries, list):
        raise BundleError(
            f"{archive_name}: '{BUNDLE_MANIFEST_NAME}' 'entries' must be a "
            f"list, got {type(entries).__name__}"
        )
    seen_paths: set = set()
    errors: List[str] = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"entries[{i}]: must be an object, got {type(entry).__name__}")
            continue
        path_val = entry.get("path")
        sha256_val = entry.get("sha256")
        if not isinstance(path_val, str) or not path_val:
            errors.append(f"entries[{i}]: 'path' must be a non-empty string")
        else:
            if path_val in seen_paths:
                errors.append(f"entries[{i}]: duplicate path {path_val!r}")
            seen_paths.add(path_val)
        if not isinstance(sha256_val, str) or len(sha256_val) != 64:
            errors.append(
                f"entries[{i}]: 'sha256' must be a 64-character hex string, "
                f"got {sha256_val!r}"
            )
        elif not all(c in "0123456789abcdefABCDEF" for c in sha256_val):
            errors.append(
                f"entries[{i}]: 'sha256' must contain only hex characters: "
                f"{sha256_val!r}"
            )
    if errors:
        raise BundleError(
            f"{archive_name}: '{BUNDLE_MANIFEST_NAME}' entry validation "
            f"failed ({len(errors)} error(s)):\n  " + "\n  ".join(errors)
        )


# ---------------------------------------------------------------------------
# Internal verification (operates on an already-open ZipFile)
# ---------------------------------------------------------------------------


def _verify_zip(zf: zipfile.ZipFile, archive_name: str) -> Dict[str, Any]:
    """Verify the open zip *zf* and return the parsed bundle manifest.

    Group 1 repair: validates bundle manifest shape/version, entry records,
    enclosed JSON decodability, and registered-schema compliance.

    Group 2 repair: ``_safe_archive_path`` now catches Windows absolute paths
    and backslash traversal.

    Raises ``BundleError`` for any verification failure.
    """
    zip_names = zf.namelist()

    # Duplicate zip entry names are ambiguous — Python's zipfile.read() returns
    # the last one, so checksums computed on export would not match what gets
    # installed.  Reject early.
    zip_name_set = set()
    duplicate_names: List[str] = []
    for name in zip_names:
        if name in zip_name_set:
            duplicate_names.append(name)
        zip_name_set.add(name)
    if duplicate_names:
        raise BundleError(
            f"{archive_name}: zip contains duplicate entry names: "
            + ", ".join(repr(n) for n in duplicate_names[:5])
        )

    # Round 4: case-insensitive collision detection (portable identity policy).
    # On case-insensitive filesystems (macOS HFS+, Windows NTFS) 'project.json'
    # and 'PROJECT.JSON' address the same file, so both cannot coexist in one
    # archive.  Detect this on case-sensitive hosts too so the policy is universal.
    lowercase_seen: set = set()
    ci_duplicates: List[str] = []
    for name in zip_names:
        lower_name = name.lower()
        if lower_name in lowercase_seen:
            ci_duplicates.append(name)
        lowercase_seen.add(lower_name)
    if ci_duplicates:
        raise BundleError(
            f"{archive_name}: zip contains case-insensitive duplicate entries "
            f"(would collide on case-insensitive filesystems): "
            + ", ".join(repr(n) for n in ci_duplicates[:5])
        )

    if BUNDLE_MANIFEST_NAME not in zip_name_set:
        raise BundleError(
            f"{archive_name}: missing required '{BUNDLE_MANIFEST_NAME}'"
        )

    # Parse and validate bundle manifest shape.
    try:
        bundle_manifest_doc = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
    except (json.JSONDecodeError, ValueError) as exc:
        raise BundleError(
            f"{archive_name}: '{BUNDLE_MANIFEST_NAME}' is not valid JSON: {exc}"
        ) from exc
    _validate_bundle_manifest_shape(bundle_manifest_doc, archive_name)

    entries = bundle_manifest_doc["entries"]

    # Verify checksums and validate enclosed documents.
    mismatches: List[str] = []
    run_manifests_collected: List[Dict[str, Any]] = []
    for entry in entries:
        archive_path = entry.get("path", "")
        expected_sha256 = entry.get("sha256", "")

        try:
            _canonical_archive_path(archive_path)
        except BundleError as exc:
            mismatches.append(str(exc))
            continue

        if archive_path not in zip_name_set:
            mismatches.append(f"missing entry: {archive_path!r}")
            continue

        data = zf.read(archive_path)
        actual = _sha256_bytes(data)
        if actual != expected_sha256:
            mismatches.append(
                f"checksum mismatch for {archive_path!r}: "
                f"expected {expected_sha256!r}, got {actual!r}"
            )
            continue  # don't validate JSON of a corrupted entry

        # JSON decodability + schema validation for recognised entries.
        # Round 5: use lower().endswith() so uppercase extensions (e.g. '.JSON')
        # receive the same parsing and schema validation as lowercase '.json'.
        if archive_path.lower().endswith(".json"):
            try:
                doc = json.loads(data)
            except (json.JSONDecodeError, ValueError) as exc:
                mismatches.append(f"invalid JSON in {archive_path!r}: {exc}")
                continue

            kind = _classify_archive_path(archive_path)
            if kind is not None:
                try:
                    validate_document(doc, kind)
                except ValidationError as exc:
                    first_err = exc.errors[0] if exc.errors else str(exc)
                    mismatches.append(
                        f"{archive_path!r} failed {kind!r} schema validation: "
                        f"{first_err}"
                    )
                    continue

            # Application-policy checks for specific entries.
            # Round 4: use archive_path.lower() for identity so uppercase reserved
            # names (e.g. 'PROJECT.JSON') are treated the same as their canonical forms.
            if archive_path.lower() == "project.json" and isinstance(doc, dict):
                # Round 3: check ALL application-path fields (not just kicad_project).
                for _app_field in _PROJECT_APP_PATH_FIELDS:
                    _app_val = doc.get(_app_field)
                    if isinstance(_app_val, str):
                        if posixpath.isabs(_app_val) or ntpath.isabs(_app_val):
                            mismatches.append(
                                f"{archive_path!r}: {_app_field!r} field must be "
                                f"a relative path, not absolute: {_app_val!r}"
                            )

            if kind == "run_manifest" and isinstance(doc, dict):
                # Round 3: delegate full application validation to
                # _validate_run_manifest (identity + path safety + provenance).
                # Round 4: extract dir_run_id from the ORIGINAL (non-lowercased)
                # path so the identity check works correctly — run IDs contain
                # uppercase 'T' separators that must not be lowercased.
                parts_rm = tuple(PurePosixPath(archive_path).parts)
                dir_run_id = parts_rm[1] if len(parts_rm) == 3 else None
                try:
                    _runs._validate_run_manifest(doc, dir_run_id=dir_run_id)
                except (_runs.RunStorageError, ValidationError) as exc:
                    mismatches.append(
                        f"{archive_path!r} failed application validation: {exc}"
                    )
                # Collect even on failure so the input-hash dependency check
                # can surface additional errors from the same manifest.
                run_manifests_collected.append(doc)

    # Required entries: project.json + all registered schema files.
    listed_paths = {entry.get("path", "") for entry in entries}
    required_paths = {"project.json"} | {f"schemas/{fn}" for fn in SCHEMA_FILES.values()}
    missing_required = required_paths - listed_paths
    if missing_required:
        mismatches.extend(
            f"bundle missing required entry: {p!r}"
            for p in sorted(missing_required)
        )

    # Round 3: input-hash dependency check.
    # For each collected run manifest, verify that files in input_hashes whose
    # paths fall under a bundled subdirectory are present in the bundle with
    # matching checksums.  External files (e.g. .kicad_pcb board files that
    # live outside .pathminer/) are not bundled and are exempt from this check.
    # Round 4: build bundled_checksums with lowercase keys (portable identity
    # policy) so that alternate-case archive paths are found correctly.
    bundled_checksums = {
        entry.get("path", "").lower(): entry.get("sha256", "") for entry in entries
    }
    for manifest_doc in run_manifests_collected:
        input_hashes = manifest_doc.get("input_hashes")
        if not isinstance(input_hashes, dict):
            continue
        run_id_str = manifest_doc.get("run_id", "<unknown>")
        for input_path, expected_hash in input_hashes.items():
            if not isinstance(input_path, str):
                continue
            # Round 4: normalize the key to canonical form before the prefix check
            # so that './profiles/x.json' and 'Profiles/x.json' are both detected
            # as references to bundled files.  Invalid keys (backslash, traversal)
            # return None and are skipped — the write-time validator catches them.
            canonical_input = _canonicalize_input_ref(input_path)
            if canonical_input is None:
                continue
            canonical_lower = canonical_input.lower()
            if any(canonical_lower.startswith(prefix) for prefix in _BUNDLED_PREFIXES):
                if canonical_lower not in bundled_checksums:
                    mismatches.append(
                        f"run {run_id_str!r}: input_hashes references bundled "
                        f"file {input_path!r} which is absent from the bundle"
                    )
                elif expected_hash and bundled_checksums[canonical_lower] != expected_hash:
                    mismatches.append(
                        f"run {run_id_str!r}: input_hashes[{input_path!r}] "
                        f"hash mismatch: expected {expected_hash!r}, "
                        f"bundle has {bundled_checksums[canonical_lower]!r}"
                    )

    if mismatches:
        raise BundleError(
            f"{archive_name}: bundle verification failed "
            f"({len(mismatches)} error(s)):\n  " + "\n  ".join(mismatches)
        )

    return bundle_manifest_doc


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
        Include each selected run's entire directory (manifest, result,
        maps, diagnostics — all present files; Group 5 repair).
    include_reports:
        Include the ``reports/`` directory.
    tool_version:
        Recorded verbatim in ``bundle_manifest.json``.

    Schema source policy (Group 5 repair):
        Canonical schema files always come from SCHEMA_DIR.  The project-local
        ``.pathminer/schemas/`` subdirectory is not bundled as user data —
        it is populated on import for reference but would create duplicate
        archive paths if re-exported alongside the SCHEMA_DIR copies.

    Source symlink policy:
        Source files that are symlinks resolving outside ``layout.root`` are
        rejected with ``BundleError`` rather than silently included, to avoid
        accidentally exporting files from outside the project tree.
    """
    out_path = Path(out_path)
    layout_root = layout.root.resolve()

    entries: List[Tuple[Path, str]] = []

    # Registered schema files — always from the canonical SCHEMA_DIR.
    for _kind, filename in SCHEMA_FILES.items():
        schema_file = SCHEMA_DIR / filename
        if schema_file.is_file():
            entries.append((schema_file, f"schemas/{filename}"))

    # project.json
    if layout.project_file.is_file():
        entries.append((layout.project_file, "project.json"))

    # User-data subdirectories (note: "schemas" excluded from _BUNDLED_SUBDIRS
    # to prevent duplicate archive entries — Group 5 repair).
    for subdir_name in _BUNDLED_SUBDIRS:
        subdir = layout.subdirectory(subdir_name)
        entries.extend(_collect_dir(subdir, subdir_name))

    # Optional results — collect all files in each run directory (Group 5 repair:
    # previously only manifest.json + result.json were included; maps/ and
    # diagnostics.json were silently omitted).
    if include_results:
        ids_to_include: Sequence[str] = (
            run_ids if run_ids is not None else _runs.list_run_ids(layout)
        )
        for rid in ids_to_include:
            run_dir = _runs.run_dir_for(layout, rid)
            entries.extend(_collect_dir(run_dir, f"results/{rid}"))

    # Optional reports.
    if include_reports:
        entries.extend(_collect_dir(layout.reports_dir, "reports"))

    # Validate all archive paths before reading file data.
    for _fs_path, archive_path in entries:
        _safe_archive_path(archive_path)

    # Containment check: ALL source files (not just symlinks) must resolve inside
    # the project root (round 2: a symlinked parent directory could previously
    # cause a non-symlink file to escape containment unchecked).
    # Schema files from SCHEMA_DIR are exempt (they live outside the project root
    # by design).
    containment_errors: List[str] = []
    for fs_path, archive_path in entries:
        if archive_path.startswith("schemas/"):
            continue
        resolved = fs_path.resolve()
        if not resolved.is_relative_to(layout_root):
            containment_errors.append(
                f"source file {archive_path!r} resolves outside "
                f"the project root: {resolved}"
            )
    if containment_errors:
        raise BundleError(
            f"export rejected file(s) pointing outside the project root "
            f"({len(containment_errors)}):\n  " + "\n  ".join(containment_errors)
        )

    # Check for duplicate archive paths (should not arise given the _BUNDLED_SUBDIRS
    # exclusion, but guard against accidental overlap in future).
    seen_archive_paths: set = set()
    duplicate_paths: List[str] = []
    for _fs_path, archive_path in entries:
        if archive_path in seen_archive_paths:
            duplicate_paths.append(archive_path)
        seen_archive_paths.add(archive_path)
    if duplicate_paths:
        raise BundleError(
            f"export would produce duplicate archive paths: "
            + ", ".join(repr(p) for p in duplicate_paths[:5])
            + ("; check that project-local schemas/ are not shadowing "
               "canonical SCHEMA_DIR schemas" if any(
                   p.startswith("schemas/") for p in duplicate_paths
               ) else "")
        )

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
# Verify (public — opens zip itself)
# ---------------------------------------------------------------------------


def verify_bundle(bundle_path: PathLike) -> Dict[str, Any]:
    """Verify all entry checksums and enclosed document schemas in *bundle_path*.

    Returns the parsed ``bundle_manifest.json`` document on success.
    Raises ``BundleError`` for any verification failure (see ``_verify_zip``
    for the full list of checks performed).
    """
    bundle_path = Path(bundle_path)
    with zipfile.ZipFile(bundle_path, "r") as zf:
        return _verify_zip(zf, bundle_path.name)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def _is_manifest_archive_path(archive_path: str) -> bool:
    """True when *archive_path* names a run manifest (``results/*/manifest.json``)."""
    parts = tuple(PurePosixPath(archive_path).parts)
    return (
        len(parts) == 3
        and parts[0] == "results"
        and parts[2] == "manifest.json"
    )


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
        When ``False`` (default), refuse to overwrite any existing file
        (other than identical manifest reimports, which are silently skipped).
        When ``True``, existing editable files may be replaced.

    Transaction guarantees:
        - The zip is opened **once**: ``_verify_zip`` validates checksums and
          schema compliance, then all bytes are read into memory.  The zip is
          closed before any file is written.  Installation uses only the
          verified in-memory bytes (Group 3 repair: previously the archive was
          re-opened for extraction, allowing a replacement to be substituted).
        - Files are staged to temp siblings and atomically renamed.  On any
          staging or rename failure all staged temp files are removed and
          destinations are left as they were (Group 3 repair: direct
          ``dest.write_bytes`` was not all-or-nothing).
        - **Immutable manifest protection** (Group 3 repair): a
          ``results/<run-id>/manifest.json`` that already exists and has
          **identical** content is silently skipped (idempotent reimport).
          If existing content differs, the import is rejected with
          ``BundleError`` regardless of ``overwrite`` — an immutable run
          manifest must never be replaced with different content.
        - Destination containment (Group 2 repair): every destination path is
          checked to remain within ``target_layout.root`` after symlink
          resolution.

    Returns the parsed ``bundle_manifest.json`` for the caller to inspect.
    """
    bundle_path = Path(bundle_path)
    if not target_layout.root.is_dir():
        raise BundleError(
            f"{target_layout.root}: target .pathminer/ does not exist; "
            "call init_project() first"
        )

    # Step 1: open the zip once; verify checksums + schema; read all bytes.
    with zipfile.ZipFile(bundle_path, "r") as zf:
        bundle_manifest_doc = _verify_zip(zf, bundle_path.name)
        entries = bundle_manifest_doc["entries"]
        file_bytes: Dict[str, bytes] = {
            entry["path"]: zf.read(entry["path"]) for entry in entries
        }
    # Zip is closed; installation uses only file_bytes.

    target_root = target_layout.root.resolve()

    # Step 2: pre-flight all destination conditions.
    skip_paths: set = set()   # archive paths to skip (identical content, immutable)
    for entry in entries:
        archive_path = entry["path"]
        expected_sha256 = entry["sha256"]

        # Round 5: preserve original archive_path as the destination so run IDs
        # (which contain uppercase 'T') and user-controlled filenames (e.g.
        # 'profiles/MyProfile.json') are installed exactly as named.  Use
        # comparison_key (lowercase) only for classification and collision checks
        # — never as the destination path.
        comparison_key = archive_path.lower()

        # Destination containment check (symlink escape — Group 2 repair).
        dest = target_layout.root / Path(archive_path)
        try:
            if dest.exists():
                dest_resolved = dest.resolve()
            else:
                dest_resolved = dest.parent.resolve() / dest.name
        except OSError:
            dest_resolved = dest.parent.resolve() / dest.name
        if not str(dest_resolved).startswith(str(target_root) + os.sep) and str(
            dest_resolved
        ) != str(target_root):
            raise BundleError(
                f"destination path escapes the target root after symlink "
                f"resolution: {archive_path!r} → {dest_resolved}"
            )

        # Round 6: component-by-component alternate-case collision check.
        # Walks every path component against existing on-disk entries using
        # os.listdir() so collisions are detected symmetrically — incoming
        # mixed-case vs existing lowercase, incoming lowercase vs existing
        # mixed-case, and parent-directory aliases — without depending on
        # lower_dest.exists() (which misses the incoming-lowercase case) or
        # samefile() (which conflates reimports with collisions on macOS).
        _check_alternate_case_collision(archive_path, target_root)

        # Whole-run immutability (round 2): ALL files in a completed run dir
        # are protected once results/<run-id>/manifest.json exists.
        # Round 5: use comparison_key for classification (parts_ap), but extract
        # run_id_in_archive from the ORIGINAL archive_path so that run IDs with
        # uppercase 'T' are looked up correctly on disk.
        parts_ap = tuple(PurePosixPath(comparison_key).parts)
        if len(parts_ap) >= 2 and parts_ap[0] == "results":
            orig_parts = tuple(PurePosixPath(archive_path).parts)
            run_id_in_archive = orig_parts[1] if len(orig_parts) >= 2 else parts_ap[1]
            run_manifest_on_disk = (
                target_layout.root / "results" / run_id_in_archive / "manifest.json"
            )
            if run_manifest_on_disk.exists():
                if dest.exists():
                    existing_sha256 = _sha256_bytes(dest.read_bytes())
                    if existing_sha256 == expected_sha256:
                        skip_paths.add(archive_path)
                        continue
                    else:
                        raise BundleError(
                            f"import would modify a file in a completed run: "
                            f"{archive_path!r}; once a run manifest exists, "
                            "all files in that run directory are immutable"
                        )
                else:
                    raise BundleError(
                        f"import would add a file to a completed run directory: "
                        f"{archive_path!r}; once a run manifest exists, "
                        "all files in that run directory are immutable"
                    )

        if dest.exists() and not overwrite:
            raise BundleError(
                f"import would overwrite existing file: {dest}; "
                "pass overwrite=True to allow this"
            )

    # Step 3: staged installation — write to temp files, then atomic rename.
    # Track (tmp_path, dest, prior_bytes) for failure recovery (round 2).
    staged: List[Tuple[Path, Path, Optional[bytes]]] = []
    renamed_count = 0
    try:
        for entry in entries:
            archive_path = entry["path"]
            if archive_path in skip_paths:
                continue

            data = file_bytes[archive_path]
            # Round 5: install at the ORIGINAL archive path to preserve run ID
            # case (uppercase 'T') and user-controlled filenames exactly.
            dest = target_layout.root / Path(archive_path)
            dest.parent.mkdir(parents=True, exist_ok=True)

            prior: Optional[bytes] = dest.read_bytes() if dest.exists() else None

            fd, tmp_name = tempfile.mkstemp(
                prefix=f".import-{dest.name}.",
                suffix=".tmp",
                dir=str(dest.parent),
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
            except BaseException:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
                raise
            staged.append((tmp_path, dest, prior))

        # Step 4: publish — atomic rename of each staged file.
        # Track renamed_count so the except handler knows what to clean/restore.
        for tmp_path, dest, _prior in staged:
            os.replace(tmp_path, dest)
            renamed_count += 1

    except BaseException:
        # Clean any temp files that were staged but not yet renamed.
        for tmp_path, _dest, _prior in staged[renamed_count:]:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        # Restore destinations that were overwritten before the failure.
        for _tmp, dest, prior in staged[:renamed_count]:
            if prior is not None:
                fd2, tname = tempfile.mkstemp(
                    prefix=".restore.", suffix=".tmp", dir=str(dest.parent)
                )
                try:
                    with os.fdopen(fd2, "wb") as fh:
                        fh.write(prior)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tname, str(dest))
                except Exception:
                    try:
                        os.unlink(tname)
                    except OSError:
                        pass
            else:
                try:
                    dest.unlink()
                except OSError:
                    pass
        raise

    return bundle_manifest_doc
