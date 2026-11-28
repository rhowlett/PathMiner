# v0.1
"""pathminer.storage.json_store — deterministic, schema-validated, atomic
JSON persistence (DATA-008; project specification S9.3, S9.12).

This module is the one place `.pathminer/` files are written to disk. It
implements the three S9.3/S9.12 file rules every other storage module
(`project.py`, and later sessions' profile/selection/result writers) builds
on:

- "Every write is schema-validated and atomic." `atomic_write_json`
  validates *before* any filesystem write (via
  `pathminer.storage.schema.validate_document`) and then writes through a
  temporary sibling file, flushed and `os.replace`'d over the target —
  never a partial file (DATA-008 Done-when: "interrupted-write tests
  preserve the previous valid version").
- "Files shall be formatted deterministically to support meaningful Git
  diffs." `canonical_json` fixes key order and indentation.
- "Detect unsaved external changes before overwrite." `file_hash` +
  `atomic_write_json(..., expected_hash=...)` let a caller that read a file
  refuse to blindly clobber a concurrent edit.

Layer contract (ARCH-002): imports the standard library and sibling
`pathminer.storage.schema` only. No Qt, wx, KiCad.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from pathminer.storage.schema import validate_document

__all__ = [
    "PathLike",
    "JsonStoreError",
    "ConflictError",
    "canonical_json",
    "file_hash",
    "atomic_write_text",
    "atomic_write_json",
    "read_json",
]

PathLike = Union[str, Path]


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
    fixed indentation, and exactly one trailing newline."""
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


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


def _atomic_replace(path: Path, text: str) -> None:
    """Write *text* to a temporary sibling of *path*, flush it to disk, and
    atomically rename it over *path* (S9.3: "write a temporary sibling file,
    flush, and replace; never leave a partial JSON file").

    `os.replace` is atomic on both POSIX and Windows when source and
    destination are on the same filesystem, which a sibling-directory temp
    file guarantees. Any failure before the replace — a validation error
    (caught by the caller before this is reached), a write error, or an
    injected fault in a test — leaves *path* exactly as it was; only the
    orphaned temp file is affected, and this function removes it on the way
    out.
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
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_text(
    path: PathLike, text: str, *, expected_hash: Optional[str] = None
) -> None:
    """Write *text* to *path* atomically (DATA-008), optionally guarding
    against an unsaved external change (S9.12).

    When *expected_hash* is given, it must equal `file_hash(path)` taken
    just before the write, or `ConflictError` is raised and nothing is
    written.
    """
    path = Path(path)
    if expected_hash is not None:
        actual = file_hash(path)
        if actual != expected_hash:
            raise ConflictError(path, expected_hash, actual)
    _atomic_replace(path, text)


def atomic_write_json(
    path: PathLike,
    document: Any,
    *,
    schema_kind: Optional[str] = None,
    expected_hash: Optional[str] = None,
) -> None:
    """Validate *document* (when *schema_kind* names a
    `pathminer.storage.schema` kind) and write it to *path* atomically and
    deterministically (DATA-008; S9.3: "every write is schema-validated and
    atomic").

    Validation happens entirely in memory before `_atomic_replace` opens any
    file, so a document that fails validation never touches *path* and never
    leaves a temp file behind.
    """
    if schema_kind is not None:
        validate_document(document, schema_kind)
    atomic_write_text(path, canonical_json(document), expected_hash=expected_hash)


def read_json(path: PathLike, *, schema_kind: Optional[str] = None) -> Any:
    """Read and parse the JSON document at *path*, validating it against
    *schema_kind* when given (S9.3: "every persisted input ... validates
    before use or save")."""
    with open(path, "r", encoding="utf-8") as fh:
        document = json.load(fh)
    if schema_kind is not None:
        validate_document(document, schema_kind)
    return document
