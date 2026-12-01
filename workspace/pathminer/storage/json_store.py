# v0.2
"""pathminer.storage.json_store — deterministic, schema-validated, atomic
JSON persistence (DATA-008; project specification S9.3, S9.12).

This module is the one place `.pathminer/` files are written to disk. It
implements the three S9.3/S9.12 file rules every other storage module
(`project.py`, and later sessions' profile/selection/result writers) builds
on:

- "Every write is schema-validated and atomic." `atomic_write_json`/
  `read_json` *require* a `schema_kind` (coordinator repair: a default of
  `None` let a caller silently skip validation entirely) and validate
  *before* any filesystem write (via
  `pathminer.storage.schema.validate_document`) before writing through a
  temporary sibling file, flushed and `os.replace`'d over the target —
  never a partial file (DATA-008 Done-when: "interrupted-write tests
  preserve the previous valid version"). `atomic_write_json_unvalidated`/
  `read_json_unvalidated` are the deliberately separately-named escape
  hatch for the rare document with no registered schema kind yet; nothing
  reaches them by accident.
- "Files shall be formatted deterministically to support meaningful Git
  diffs." `canonical_json` fixes key order and indentation, and rejects
  NaN/Infinity (`allow_nan=False`) unconditionally — regardless of whether
  a schema was used, since those are never valid JSON.
- "Detect unsaved external changes before overwrite." `file_hash` +
  `atomic_write_json(..., expected_hash=...)` let a caller that read a file
  refuse to blindly clobber a concurrent edit. `expected_hash` has three
  distinct meanings, not two: omitted (the `NO_GUARD` default) means "no
  guard requested, overwrite unconditionally"; `None` means "I expect this
  file does not exist yet"; a hex digest means "I expect exactly this
  content." The hash is rechecked twice — once before the temp file is even
  opened (fail fast), and again immediately before the final `os.replace`
  (closing the window where an external write lands during this write's own
  `fsync`). An advisory same-directory `.lock` sibling file additionally
  serializes every writer that goes through this module for one *path*, so
  two cooperating writers never interleave their check-then-write at all.
  Neither mechanism protects against a writer that does not go through this
  module (e.g. a text editor's own direct save) — this is not an
  unconditional, cross-process compare-and-swap, only a best-effort guard
  among cooperating callers.

Layer contract (ARCH-002): imports the standard library and sibling
`pathminer.storage.schema` only. No Qt, wx, KiCad.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from pathminer.storage.schema import validate_document

__all__ = [
    "PathLike",
    "JsonStoreError",
    "ConflictError",
    "NO_GUARD",
    "canonical_json",
    "file_hash",
    "atomic_write_text",
    "atomic_write_json",
    "atomic_write_json_unvalidated",
    "read_json",
    "read_json_unvalidated",
]

PathLike = Union[str, Path]


class _NoGuard:
    """Sentinel type for `NO_GUARD`: distinguishes "the caller passed no
    `expected_hash` at all" from the meaningful value `None` ("I expect the
    destination to not exist yet"). Only `NO_GUARD` itself is ever a valid
    instance."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debug aid only
        return "NO_GUARD"


NO_GUARD = _NoGuard()
"""Default for `expected_hash`: no conflict guard requested at all. Pass
`expected_hash=None` instead to assert "this file must not already exist."""


class JsonStoreError(Exception):
    """Base class for json_store failures."""


class ConflictError(JsonStoreError):
    """*path* changed on disk since the caller last read it (S9.12: "detect
    unsaved external changes before overwrite"). Carries both hashes so a
    caller can decide whether to reload, diff, or force the write."""

    def __init__(self, path: Path, expected_hash: Optional[str], actual_hash: Optional[str]) -> None:
        self.path = path
        self.expected_hash = expected_hash
        self.actual_hash = actual_hash
        super().__init__(
            f"{path}: changed on disk since it was last read "
            f"(expected hash {expected_hash!r}, found {actual_hash!r}); "
            "reload before overwriting"
        )


def canonical_json(document: Any) -> str:
    """Deterministic JSON text for *document* (S9.3: "formatted
    deterministically to support meaningful Git diffs"): sorted object keys,
    fixed indentation, and exactly one trailing newline.

    Raises `JsonStoreError` for a NaN/Infinity value anywhere in *document*
    (`allow_nan=False`) — never valid JSON, regardless of whether a schema
    was used to validate first."""
    try:
        return (
            json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
            + "\n"
        )
    except ValueError as exc:
        raise JsonStoreError(
            f"document contains a non-finite number (NaN/Infinity), which "
            f"is not valid JSON: {exc}"
        ) from exc


def file_hash(path: PathLike) -> Optional[str]:
    """The sha256 hex digest of *path*'s current bytes, or ``None`` if it
    does not exist yet. A caller reads this before editing a document and
    passes it back as `atomic_write_json`'s *expected_hash* to detect an
    unsaved external change before overwriting (S9.12)."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    return hashlib.sha256(data).hexdigest()


_LOCK_TIMEOUT_S = 10.0
_LOCK_POLL_INTERVAL_S = 0.01


def _lock_path(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


def _acquire_lock(path: Path, timeout: float = _LOCK_TIMEOUT_S) -> int:
    """Acquire an advisory, same-directory `.lock` sibling for *path*,
    serializing every *cooperating* writer (every caller that reaches
    `atomic_write_text` for this same path) so two such writers can never
    interleave their check-then-write (S9.12 repair, group 4). This cannot
    serialize against a writer that does not go through this module (e.g. an
    external editor's own save) — see the module docstring.

    Raises `JsonStoreError` after *timeout* seconds rather than blocking
    forever, so a writer that crashed while holding the lock degrades to a
    visible error for the next writer, not a permanent deadlock.
    """
    lock_file = _lock_path(path)
    deadline = time.monotonic() + timeout
    while True:
        try:
            return os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise JsonStoreError(
                    f"{path}: timed out after {timeout}s waiting for the "
                    f"write lock {lock_file}; a previous writer may have "
                    "crashed while holding it"
                )
            time.sleep(_LOCK_POLL_INTERVAL_S)


def _release_lock(path: Path, fd: int) -> None:
    os.close(fd)
    try:
        _lock_path(path).unlink()
    except OSError:
        pass


def _check_conflict(path: Path, expected_hash: Any) -> None:
    if expected_hash is NO_GUARD:
        return
    actual = file_hash(path)
    if actual != expected_hash:
        raise ConflictError(path, expected_hash, actual)


def _atomic_replace(path: Path, text: str, *, expected_hash: Any = NO_GUARD) -> None:
    """Write *text* to a temporary sibling of *path*, flush it to disk,
    recheck *expected_hash* one last time, and atomically rename the
    temporary file over *path* (S9.3: "write a temporary sibling file,
    flush, and replace; never leave a partial JSON file").

    The recheck happens *after* `fsync` and *before* `os.replace` (group 4
    repair) so an external write landing during this write's own fsync is
    still caught, not just one landing before the write began.

    `os.replace` is atomic on both POSIX and Windows when source and
    destination are on the same filesystem, which a sibling-directory temp
    file guarantees. Any failure before the replace — a validation error
    (caught by the caller before this is reached), a write error, a
    conflict detected on the recheck, or an injected fault in a test —
    leaves *path* exactly as it was; only the orphaned temp file is
    affected, and this function removes it on the way out.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _check_conflict(path, expected_hash)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_text(
    path: PathLike, text: str, *, expected_hash: Any = NO_GUARD
) -> None:
    """Write *text* to *path* atomically (DATA-008), optionally guarding
    against an unsaved external change (S9.12).

    *expected_hash* defaults to `NO_GUARD` ("no guard requested, overwrite
    unconditionally"). Pass `None` to assert "this file must not already
    exist," or a hex digest from `file_hash` to assert "this file must still
    hold exactly that content." Either way, `ConflictError` is raised and
    nothing is written when the destination's actual state does not match.

    The check runs twice: once here (fail fast, before any temp file is
    even created) and once more inside `_atomic_replace` immediately before
    the final rename. A same-directory `.lock` sibling is held for the
    whole call, serializing every other caller that reaches this function
    for the same *path* (cooperating writers only — see the module
    docstring).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = _acquire_lock(path)
    try:
        _check_conflict(path, expected_hash)
        _atomic_replace(path, text, expected_hash=expected_hash)
    finally:
        _release_lock(path, lock_fd)


def atomic_write_json(
    path: PathLike,
    document: Any,
    *,
    schema_kind: str,
    expected_hash: Any = NO_GUARD,
) -> None:
    """Validate *document* against the named `pathminer.storage.schema`
    *schema_kind* and write it to *path* atomically and deterministically
    (DATA-008; S9.3: "every write is schema-validated and atomic").

    *schema_kind* is required: a persisted-document write must never
    silently skip validation. Use `atomic_write_json_unvalidated` — a
    distinct, clearly-named function — for the rare document that genuinely
    has no registered schema kind yet.

    Validation happens entirely in memory before `_atomic_replace` opens any
    file, so a document that fails validation (or that `canonical_json`
    rejects for a non-finite number) never touches *path* and never leaves
    a temp file behind.
    """
    validate_document(document, schema_kind)
    atomic_write_text(path, canonical_json(document), expected_hash=expected_hash)


def atomic_write_json_unvalidated(
    path: PathLike,
    document: Any,
    *,
    expected_hash: Any = NO_GUARD,
) -> None:
    """`atomic_write_json` without schema validation — separately and
    clearly named so a caller cannot reach this behavior by accident (group
    3 repair: the previous `schema_kind=None` default let a persisted write
    silently skip validation). `canonical_json` still rejects a non-finite
    number unconditionally."""
    atomic_write_text(path, canonical_json(document), expected_hash=expected_hash)


def read_json(path: PathLike, *, schema_kind: str) -> Any:
    """Read and parse the JSON document at *path*, validating it against the
    required *schema_kind* (S9.3: "every persisted input ... validates
    before use or save"; group 3 repair: *schema_kind* is no longer
    optional). Use `read_json_unvalidated` for the rare document with no
    registered schema kind yet."""
    with open(path, "r", encoding="utf-8") as fh:
        document = json.load(fh)
    validate_document(document, schema_kind)
    return document


def read_json_unvalidated(path: PathLike) -> Any:
    """`read_json` without schema validation — separately and clearly
    named; see `atomic_write_json_unvalidated`."""
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)
