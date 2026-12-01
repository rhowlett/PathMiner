# v0.2
"""pathminer.storage.runs — immutable run manifests and run-directory management
(DATA-011; project specification S9.11, S9.12).

Three responsibilities:

1. Run ID generation (DATA-011).  ``generate_run_id`` produces a sortable,
   unique string.  S9.12: "Generated run IDs are immutable; edits create a
   new run" — once written, a manifest file is never overwritten.

2. Run-directory layout.  S9.11: ``results/<run-id>/manifest.json`` is the
   canonical location.  ``run_dir_for`` / ``create_run_dir`` own that path
   arithmetic and directory creation.  Run IDs are validated as safe, single
   path-component names before any filesystem mutation (Group 2 repair:
   ``run_id="../../escaped"`` previously escaped ``.pathminer/results``).

3. Manifest write/read (DATA-008/DATA-002).  ``write_manifest`` validates:
   - Run-ID consistency: if both a ``run_id`` kwarg and a ``manifest["run_id"]``
     field are present they must match (Group 4 repair: identity mismatch was
     silently written to disk).
   - Directory safety: ``_validate_run_id`` before ``create_run_dir``.
   - Relative ``board_path``: absolute board paths are machine-specific and
     break portability (Group 4 repair).
   - Relative ``input_hashes`` keys: same portability requirement.
   - Completed-run metadata: ``succeeded`` runs must carry ``board_hash``,
     ``result_hash``, and ``tool_version``; ``failed`` runs must carry
     ``board_hash`` and ``tool_version`` (Group 4 repair: a minimal manifest
     with only four fields was accepted for a successful run, leaving DATA-011
     Done-when undemonstrable).
   ``write_manifest`` validates all these before creating any directory, so
   a bad manifest never leaves a partial directory behind.
   ``write_manifest`` sets ``expected_hash=None`` (ConflictError on second
   write; run IDs are immutable per S9.12).

Repair round (coordinator review):

- Group 2: validate run IDs before filesystem mutation.  ``../../escaped``
  traversal, separator-containing IDs, and empty IDs are rejected.
- Group 4: enforce run-ID consistency between the kwarg and the manifest
  field; validate before directory creation; enforce relative ``board_path``
  and ``input_hashes`` keys; require provenance metadata for completed runs.
  Added ``settings`` to the schema (run_manifest.schema.json) so it is no
  longer rejected by ``additionalProperties: false``.

Layer contract (ARCH-002): imports pathminer.storage.{json_store,project,schema}
and the standard library only.  No Qt, wx, KiCad.
"""

from __future__ import annotations

import hashlib
import ntpath
import posixpath
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Union

from pathminer.storage.json_store import NO_GUARD, atomic_write_json, read_json
from pathminer.storage.project import ProjectLayout
from pathminer.storage.schema import ValidationError, validate_document

__all__ = [
    "RunStorageError",
    "MANIFEST_FILE_NAME",
    "generate_run_id",
    "hash_file",
    "hash_bytes",
    "run_dir_for",
    "create_run_dir",
    "write_manifest",
    "load_manifest",
    "list_run_ids",
]

MANIFEST_FILE_NAME = "manifest.json"

PathLike = Union[str, Path]

# Fields that must be PRESENT AND NON-EMPTY for each status (S9.11 provenance).
_REQUIRED_NON_EMPTY: Mapping[str, List[str]] = {
    "succeeded": [
        "board_path", "board_hash", "result_hash", "tool_version", "backend",
        "package_version",
    ],
    "failed": ["board_hash", "tool_version"],
    "cancelled": [],
}

# Fields that must be PRESENT (key exists; value may be empty/falsy) for each status.
# solver_version must be present but may be '' for backends without an external solver;
# the explicit empty string documents the deliberate policy choice (S9.11 round 4).
_REQUIRED_PRESENT: Mapping[str, List[str]] = {
    "succeeded": ["input_hashes", "schema_versions", "settings", "runtime_s", "solver_version"],
    "failed": [],
    "cancelled": [],
}


class RunStorageError(Exception):
    """Base class for run-storage failures."""


# ---------------------------------------------------------------------------
# Run ID generation
# ---------------------------------------------------------------------------


def generate_run_id(*, _now: Optional[datetime] = None) -> str:
    """A sortable, unique run ID.

    Format: ``YYYY-MM-DDTHH-MM-SS-<uuid4-hex[:8]>``
    Example: ``2026-11-30T12-34-56-a1b2c3d4``

    The timestamp component makes IDs sort chronologically when listed.  The
    8-hex-digit UUID4 suffix provides enough collision resistance for the
    expected scale of a single-workstation tool.

    ``_now`` is an internal override for deterministic testing only; callers
    must not pass it in production code.
    """
    now = _now if _now is not None else datetime.now(tz=timezone.utc)
    ts = now.strftime("%Y-%m-%dT%H-%M-%S")
    suffix = uuid.uuid4().hex[:8]
    return f"{ts}-{suffix}"


# ---------------------------------------------------------------------------
# File hashing
# ---------------------------------------------------------------------------


def hash_file(path: PathLike) -> str:
    """SHA-256 hex digest of the file at *path*.

    Used to hash board, input, profile, and result files for the run manifest
    (S9.11: "hash of every input/model/profile file").  Raises
    ``FileNotFoundError`` when *path* does not exist.
    """
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def hash_bytes(data: bytes) -> str:
    """SHA-256 hex digest of *data*.

    Useful for hashing an in-memory result serialisation before writing it,
    so the result hash in the manifest matches what will be on disk.
    """
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Run ID validation
# ---------------------------------------------------------------------------


def _validate_run_id(run_id: str) -> None:
    """Validate *run_id* as a safe, single directory-component name.

    Group 2 repair: a run ID must be a plain name (no path separators, no
    traversal, not empty, not absolute).  An ID like ``"../../escaped"``
    would otherwise land the manifest outside ``.pathminer/results``.

    Raises ``RunStorageError`` naming the specific violation.
    """
    if not run_id:
        raise RunStorageError("run_id must not be empty")
    # Reject any path separator — a run ID must be a single name component.
    if "/" in run_id or "\\" in run_id:
        raise RunStorageError(
            f"run_id must be a single directory component (no path separators): {run_id!r}"
        )
    # Reject absolute paths (POSIX or Windows).
    if posixpath.isabs(run_id) or ntpath.isabs(run_id):
        raise RunStorageError(
            f"run_id must not be an absolute path: {run_id!r}"
        )
    # Reject traversal components and reserved names.
    if run_id in (".", ".."):
        raise RunStorageError(
            f"run_id must not be a path traversal component: {run_id!r}"
        )


def _is_absolute_path(path_str: str) -> bool:
    """True when *path_str* is absolute on POSIX or Windows, regardless of
    the host OS (same logic as ``project.py``'s ``_is_absolute_path_string``
    for application-path fields)."""
    return posixpath.isabs(path_str) or ntpath.isabs(path_str)


# ---------------------------------------------------------------------------
# Shared manifest validation (round 2 — single validation path)
# ---------------------------------------------------------------------------


def _validate_run_manifest(
    manifest: Mapping[str, Any], dir_run_id: Optional[str] = None
) -> None:
    """Shared manifest validation — schema, identity, path safety, provenance.

    Round 2 (Group 4): single validation path called on write (before
    directory creation) and on read (after deserialisation).

    Args:
        manifest: The run manifest document to validate.
        dir_run_id: Run ID inferred from the containing directory name.
            When provided, the manifest's ``run_id`` field must match.

    Raises:
        ValidationError: JSON Schema validation fails.
        RunStorageError: Application-rule violation (identity, path safety,
            provenance).
    """
    # 1. Schema validation — first because it validates required fields and types.
    validate_document(manifest, "run_manifest")

    # 2. Identity: manifest run_id must match the directory name when provided.
    manifest_run_id = manifest.get("run_id")
    if dir_run_id is not None and manifest_run_id is not None:
        if dir_run_id != manifest_run_id:
            raise RunStorageError(
                f"run directory name {dir_run_id!r} does not match manifest "
                f"run_id {manifest_run_id!r}; the manifest may have been "
                "moved or its run_id field edited"
            )

    # 3. Path safety: board_path and input_hashes keys must be relative.
    board_path = manifest.get("board_path")
    if board_path is not None and isinstance(board_path, str):
        if _is_absolute_path(board_path):
            raise RunStorageError(
                f"manifest 'board_path' must be a relative path, not absolute: "
                f"{board_path!r}; absolute paths are machine-specific and break "
                "bundle portability (S9.11)"
            )

    input_hashes = manifest.get("input_hashes")
    if input_hashes is not None and isinstance(input_hashes, dict):
        for key in input_hashes:
            if not isinstance(key, str):
                continue
            if _is_absolute_path(key):
                raise RunStorageError(
                    f"manifest 'input_hashes' key must be a relative path, "
                    f"not absolute: {key!r}"
                )
            # Round 4: also reject backslashes, '..' traversal, and non-canonical
            # dot components (including leading './' prefix) — these alias
            # bundled paths in a way the dependency check cannot detect.
            if "\\" in key:
                raise RunStorageError(
                    f"manifest 'input_hashes' key must not contain backslashes: {key!r}"
                )
            for _comp in key.split("/"):
                if _comp == "..":
                    raise RunStorageError(
                        f"manifest 'input_hashes' key must not contain '..': {key!r}"
                    )
                if _comp == ".":
                    raise RunStorageError(
                        f"manifest 'input_hashes' key must be canonical "
                        f"(no '.' components, including leading './'): {key!r}"
                    )

    # 4. Provenance: completed-run metadata requirements (S9.11).
    status = manifest.get("status")

    # Fields that must be present and non-empty.
    missing_non_empty = [
        f for f in _REQUIRED_NON_EMPTY.get(status, [])
        if not manifest.get(f)
    ]
    if missing_non_empty:
        raise RunStorageError(
            f"manifest with status={status!r} must carry non-empty fields: "
            f"{', '.join(missing_non_empty)} (DATA-011 / S9.11 provenance)"
        )

    # Fields that must be present (key exists; value may be empty/falsy).
    missing_present = [
        f for f in _REQUIRED_PRESENT.get(status, [])
        if f not in manifest
    ]
    if missing_present:
        raise RunStorageError(
            f"manifest with status={status!r} must include fields: "
            f"{', '.join(missing_present)} (DATA-011 / S9.11 provenance)"
        )


# ---------------------------------------------------------------------------
# Run-directory layout
# ---------------------------------------------------------------------------


def run_dir_for(layout: ProjectLayout, run_id: str) -> Path:
    """The ``results/<run-id>/`` path for one run inside *layout* (pure path
    arithmetic; validates run_id safety first).  S9.11 layout:
    ``results/<run-id>/``."""
    _validate_run_id(run_id)
    return layout.results_dir / run_id


def create_run_dir(layout: ProjectLayout, run_id: str) -> Path:
    """Create ``results/<run-id>/`` and return its path.

    Idempotent: an existing directory is left unchanged.  Run ID is validated
    before any filesystem access.  Round 3: results_dir must be within the
    project root (checked before mkdir); after mkdir the resolved directory
    must be directly under results/ with its name equal to run_id (catches
    symlink aliases inside results/ and results/ pointing outside the project).
    """
    run_dir = run_dir_for(layout, run_id)

    # Round 3: verify results_dir itself is within the project root BEFORE
    # creating anything.  Prevents writing outside the project when results/
    # is a symlink to an external directory.
    results_resolved = layout.results_dir.resolve()
    project_root_resolved = layout.root.resolve()
    if not results_resolved.is_relative_to(project_root_resolved):
        raise RunStorageError(
            f"results directory {layout.results_dir} resolves to "
            f"{results_resolved}, which is outside the project root "
            f"{project_root_resolved}; possible symlink escape"
        )

    run_dir.mkdir(parents=True, exist_ok=True)

    # Post-mkdir: the resolved directory must be DIRECTLY under results/ with
    # the expected name.  A symlink alias results/<a> → results/<b> would
    # make resolved.name == <b> (not run_id), and both would be caught here.
    resolved = run_dir.resolve()
    if resolved.parent != results_resolved:
        raise RunStorageError(
            f"run directory {run_dir} resolves to {resolved}, which is not "
            f"directly under {results_resolved}; possible symlink escape"
        )
    if resolved.name != run_id:
        raise RunStorageError(
            f"run directory resolves to name {resolved.name!r} but expected "
            f"{run_id!r}; possible symlink alias inside results directory"
        )
    return run_dir


# ---------------------------------------------------------------------------
# Manifest write / read
# ---------------------------------------------------------------------------


def _check_manifest_before_write(
    manifest: Mapping[str, Any], explicit_run_id: Optional[str]
) -> str:
    """Validate *manifest* content rules before any filesystem mutation, returning
    the resolved run ID on success.  Raises ``RunStorageError`` or ``ValidationError``
    for any violation.  Called before creating any directory.

    Round 2 (Group 4): calls ``_validate_run_manifest`` (schema + app rules)
    BEFORE returning, so ``create_run_dir`` is never called on a bad manifest.
    """
    manifest_run_id = manifest.get("run_id")
    if explicit_run_id is not None and manifest_run_id is not None:
        if explicit_run_id != manifest_run_id:
            raise RunStorageError(
                f"run_id kwarg {explicit_run_id!r} does not match manifest "
                f"run_id {manifest_run_id!r}; they must be identical"
            )
    resolved_run_id = explicit_run_id if explicit_run_id is not None else manifest_run_id
    if not resolved_run_id:
        raise RunStorageError(
            "manifest must carry a 'run_id' field, or run_id must be passed explicitly"
        )

    # Full validation (schema + app rules) before any directory creation.
    _validate_run_manifest(manifest)

    return resolved_run_id


def write_manifest(
    layout: ProjectLayout,
    manifest: Mapping[str, Any],
    *,
    run_id: Optional[str] = None,
) -> Path:
    """Validate *manifest* and write it atomically to
    ``results/<run-id>/manifest.json`` (DATA-008/DATA-011).

    Validation order (all checked before creating any directory):

    1. Run-ID consistency (Group 4 repair): ``run_id`` kwarg and
       ``manifest["run_id"]`` must agree when both are present.
    2. Run-ID safety (Group 2 repair): validated via ``_validate_run_id``
       inside ``run_dir_for`` before filesystem access.
    3. Business-rule preconditions: relative paths, completed-run provenance.
    4. JSON Schema validation (via ``atomic_write_json``).
    5. Immutability guard (``expected_hash=None``): raises ``ConflictError``
       when the manifest file already exists (S9.12: "Generated run IDs are
       immutable; edits create a new run").

    Returns the path of the written manifest file.
    """
    # Validate content rules and resolve run_id BEFORE touching the filesystem.
    rid = _check_manifest_before_write(manifest, run_id)

    # validate_run_id happens inside run_dir_for (Group 2).
    run_dir = create_run_dir(layout, rid)
    manifest_path = run_dir / MANIFEST_FILE_NAME
    # expected_hash=None asserts "this file must not already exist".
    atomic_write_json(
        manifest_path,
        manifest,
        schema_kind="run_manifest",
        expected_hash=None,
    )
    return manifest_path


def load_manifest(run_dir: PathLike) -> Dict[str, Any]:
    """Read and validate ``manifest.json`` from *run_dir*.

    *run_dir* may name the run directory (a ``results/<run-id>/`` folder) or
    the manifest file itself; a directory is resolved to its ``manifest.json``
    automatically.

    Round 2 (Group 4): extracts the directory name as ``dir_run_id`` and passes
    it to ``_validate_run_manifest`` for identity verification, so a manifest
    whose ``run_id`` field differs from its directory name is rejected on read.
    """
    path = Path(run_dir)
    if path.is_dir():
        dir_run_id: Optional[str] = path.name
        path = path / MANIFEST_FILE_NAME
    else:
        dir_run_id = path.parent.name
    doc = dict(read_json(path, schema_kind="run_manifest"))
    _validate_run_manifest(doc, dir_run_id=dir_run_id)
    return doc


# ---------------------------------------------------------------------------
# Run listing
# ---------------------------------------------------------------------------


def list_run_ids(layout: ProjectLayout) -> List[str]:
    """Sorted list of run IDs found in *layout*'s ``results/`` directory.

    A valid run is an immediate child directory of ``results/`` that contains
    a ``manifest.json`` file.  Directories without a manifest (e.g. a
    partially-written run from a crash before ``write_manifest`` completed)
    are excluded.
    """
    results_dir = layout.results_dir
    if not results_dir.is_dir():
        return []
    return [
        d.name
        for d in sorted(results_dir.iterdir())
        if d.is_dir() and (d / MANIFEST_FILE_NAME).is_file()
    ]
