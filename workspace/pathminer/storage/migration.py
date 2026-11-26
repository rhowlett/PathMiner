# v0.2
"""pathminer.storage.migration — versioned schema migration (DATA-003).

Project specification S9.3: "Unsupported future schema versions fail with a
clear migration message." DATA-003 Done-when: "Read prior supported versions,
migrate in memory, show changes, and write only after explicit confirmation or
a CLI migration command" and "v0.13 net-selection files load without loss."

This module is pure: it reads a document's declared ``_meta.version``,
produces a migrated in-memory copy plus a human-readable change list, and
enforces the explicit-write policy by refusing to hand back a changed
document unless the caller passes ``confirmed=True``. It performs no file
I/O — reading and atomically writing ``.pathminer/`` files is Session 11's
scope (DATA-001, DATA-004, DATA-007-009); this module only decides *whether*
a write may proceed and supplies the dict to write.

Layer contract (ARCH-002): imports the standard library and
`pathminer.storage.schema` only. No Qt, wx, KiCad.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Tuple

from pathminer.storage import schema as _schema
from pathminer.storage.schema import (
    CURRENT_NET_SELECTION_VERSION,
    SUPPORTED_NET_SELECTION_VERSIONS,
)

__all__ = [
    "MigrationError",
    "UnknownSchemaVersionError",
    "MigrationChange",
    "MigrationResult",
    "CURRENT_NET_SELECTION_VERSION",
    "SUPPORTED_NET_SELECTION_VERSIONS",
    "migrate_net_selection",
    "finalize_migration",
]


class MigrationError(ValueError):
    """A migration precondition was violated (missing version, failed
    post-migration validation, or a write attempted without confirmation)."""


class UnknownSchemaVersionError(MigrationError):
    """The document names a schema version this build does not know how to
    read (S9.3: "fail with a clear migration message")."""


@dataclass(frozen=True)
class MigrationChange:
    """One change the migration made, for display before a write is
    confirmed (DATA-003: "show changes")."""

    field: str
    description: str


@dataclass(frozen=True)
class MigrationResult:
    """The outcome of migrating one document: the migrated copy, the
    version it came from and went to, and the list of changes made (empty
    when the document was already current)."""

    document: Mapping[str, Any]
    from_version: str
    to_version: str
    changes: Tuple[MigrationChange, ...]

    @property
    def changed(self) -> bool:
        return bool(self.changes)


# The net-selection schema (schema/pcb_net_selection.schema.json) has not
# changed shape since v0.13; CURRENT marks the version this build writes, and
# "0.1" (the only version real v0.13 files carry) is the one prior version
# this build still reads. A future schema change adds its own entry here and
# a corresponding field-level migration step below. These constants live in
# `pathminer.storage.schema` (re-exported here) so the public
# `validate_document` boundary and this module check the exact same
# "currently supported" set -- not two hand-maintained copies that could drift
# apart (coordinator review finding 2).
__all__ = list(__all__) + ["CURRENT_NET_SELECTION_VERSION", "SUPPORTED_NET_SELECTION_VERSIONS"]


def _version_of(doc: Mapping[str, Any]) -> str:
    meta = doc.get("_meta")
    if not isinstance(meta, Mapping) or "version" not in meta:
        raise MigrationError("document has no '_meta.version' to migrate from")
    version = meta["version"]
    if not isinstance(version, str):
        raise MigrationError(
            f"'_meta.version' must be a string, not {type(version).__name__}"
        )
    normalized = _schema.normalize_version(version)
    if normalized is None:
        # Coordinator review finding 2: the previous `str.lstrip("v")` here
        # stripped *every* leading "v", so a malformed "vv0.1" silently
        # normalized to the valid "0.1" instead of being rejected. A single
        # optional leading "v" is now required before the X.Y(.Z) token.
        raise MigrationError(
            f"'_meta.version' {version!r} is not a well-formed version token"
        )
    return normalized


def migrate_net_selection(doc: Mapping[str, Any]) -> MigrationResult:
    """Read *doc*'s declared ``_meta.version`` and migrate it to
    `CURRENT_NET_SELECTION_VERSION` in memory.

    Raises `UnknownSchemaVersionError` for a version this build does not
    support. Performs no file I/O and no write — see `finalize_migration`.
    """
    version = _version_of(doc)
    if version not in SUPPORTED_NET_SELECTION_VERSIONS:
        raise UnknownSchemaVersionError(
            f"unsupported net-selection schema version {version!r}; "
            f"this build supports: {', '.join(SUPPORTED_NET_SELECTION_VERSIONS)}"
        )

    migrated: Dict[str, Any] = copy.deepcopy(dict(doc))
    changes = []
    if version != CURRENT_NET_SELECTION_VERSION:
        migrated["_meta"] = dict(migrated["_meta"])
        migrated["_meta"]["version"] = CURRENT_NET_SELECTION_VERSION
        changes.append(
            MigrationChange(
                field="_meta.version",
                description=(
                    f"{version} -> {CURRENT_NET_SELECTION_VERSION} (no "
                    "field-level changes; v0.13 net-selection documents are "
                    "already in the current shape)"
                ),
            )
        )

    errors = _schema.validate(migrated, _schema.load_schema("net_selection"))
    if errors:
        raise MigrationError(
            "migrated document failed schema validation:\n  " + "\n  ".join(errors)
        )

    return MigrationResult(
        document=migrated,
        from_version=version,
        to_version=CURRENT_NET_SELECTION_VERSION,
        changes=tuple(changes),
    )


def finalize_migration(result: MigrationResult, *, confirmed: bool = False) -> Mapping[str, Any]:
    """Return the migrated document, enforcing the explicit-write policy.

    When `MigrationResult.changed` is ``False`` there is nothing to confirm.
    When it is ``True``, *confirmed* must be passed as ``True`` or this
    raises `MigrationError` — the caller is expected to have shown
    ``result.changes`` to the user/operator (or to a non-interactive CLI
    migration command's ``--yes`` flag) first. This function performs no file
    I/O itself; the storage/atomic-write layer (Session 11) persists the
    returned document.
    """
    if result.changed and not confirmed:
        raise MigrationError(
            "migration produced changes and requires explicit confirmation "
            "before being written (pass confirmed=True after showing "
            "result.changes to the caller)"
        )
    return result.document
