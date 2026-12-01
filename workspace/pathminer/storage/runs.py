# v0.1
"""pathminer.storage.runs — immutable run manifests and run-directory management
(DATA-011; project specification S9.11, S9.12).

Three responsibilities:

1. Run ID generation (DATA-011).  ``generate_run_id`` produces a sortable,
   unique string.  S9.12: "Generated run IDs are immutable; edits create a
   new run" — once written, a manifest file is never overwritten.

2. Run-directory layout.  S9.11: ``results/<run-id>/manifest.json`` is the
   canonical location.  ``run_dir_for`` / ``create_run_dir`` own that path
   arithmetic and directory creation.

3. Manifest write/read (DATA-008/DATA-002).  ``write_manifest`` validates
   the document against the ``run_manifest`` schema before writing atomically;
   ``load_manifest`` validates on read.  ``write_manifest`` sets
   ``expected_hash=None`` (S9.12: "assert this file must not already exist")
   so a second write for the same run_id raises ``ConflictError`` rather than
   silently overwriting the immutable record.

Layer contract (ARCH-002): imports pathminer.storage.{json_store,project,schema}
and the standard library only.  No Qt, wx, KiCad.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Union

from pathminer.storage.json_store import NO_GUARD, atomic_write_json, read_json
from pathminer.storage.project import ProjectLayout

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
    expected scale of a single-workstation tool (probability of collision for
    2^32 possible suffixes is negligible within any one UTC second).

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
# Run-directory layout
# ---------------------------------------------------------------------------


def run_dir_for(layout: ProjectLayout, run_id: str) -> Path:
    """The ``results/<run-id>/`` path for one run inside *layout* (pure path
    arithmetic; touches no filesystem).  S9.11 layout: ``results/<run-id>/``."""
    return layout.results_dir / run_id


def create_run_dir(layout: ProjectLayout, run_id: str) -> Path:
    """Create ``results/<run-id>/`` and return its path.

    Idempotent: an existing directory is left unchanged.  The ``maps/`` and
    ``diagnostics.json`` items in S9.11 are created by their own producers
    (future sessions); this function only owns the top-level run directory.
    """
    run_dir = run_dir_for(layout, run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


# ---------------------------------------------------------------------------
# Manifest write / read
# ---------------------------------------------------------------------------


def write_manifest(
    layout: ProjectLayout,
    manifest: Mapping[str, Any],
    *,
    run_id: Optional[str] = None,
) -> Path:
    """Validate *manifest* against the ``run_manifest`` schema and write it
    atomically to ``results/<run-id>/manifest.json`` (DATA-008/DATA-011).

    *run_id* defaults to ``manifest["run_id"]`` when omitted.

    Raises ``RunStorageError`` when no run_id can be determined.  Raises
    ``pathminer.storage.json_store.ConflictError`` when the manifest file
    already exists, enforcing run-ID immutability (S9.12: "Generated run IDs
    are immutable; edits create a new run") — a re-write would silently change
    what a report references.

    Returns the path of the written manifest file.
    """
    rid = run_id if run_id is not None else manifest.get("run_id")
    if not rid:
        raise RunStorageError(
            "manifest must carry a 'run_id' field, or run_id must be passed explicitly"
        )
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
    """Read and schema-validate ``manifest.json`` from *run_dir*.

    *run_dir* may name the run directory (a ``results/<run-id>/`` folder) or
    the manifest file itself; a directory is resolved to its ``manifest.json``
    automatically.
    """
    path = Path(run_dir)
    if path.is_dir():
        path = path / MANIFEST_FILE_NAME
    return dict(read_json(path, schema_kind="run_manifest"))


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
