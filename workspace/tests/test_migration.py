# v0.1
"""tests/test_migration.py — Session 10 (DATA-003, QA-002 slice).

DATA-003 Done-when: "v0.13 net-selection files load without loss." QA-002
Done-when: "load/save does not lose overrides, explicit pairs, provenance, or
unknown-version errors."

Covers: reading a v0.13 ``_meta.version`` ("0.1"), migrating in memory to the
current version, the change list this produces, the explicit-write
confirmation gate, an idempotent re-migration of an already-current document,
and the named error for an unsupported/missing version.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pathminer.storage import migration

REPO_ROOT = Path(__file__).resolve().parents[1]
PACK_FIXTURE = REPO_ROOT / "ai_reference" / "examples" / "net_selection_PACK.json"


def test_migrate_v013_document_bumps_version_and_reports_a_change():
    doc = {"_meta": {"version": "0.1"}, "select": ["*"]}
    result = migration.migrate_net_selection(doc)
    assert result.from_version == "0.1"
    assert result.to_version == migration.CURRENT_NET_SELECTION_VERSION
    assert result.changed is True
    assert len(result.changes) == 1
    assert result.changes[0].field == "_meta.version"
    assert result.document["_meta"]["version"] == migration.CURRENT_NET_SELECTION_VERSION
    # The original mapping is untouched (in-memory migration, no aliasing).
    assert doc["_meta"]["version"] == "0.1"


def test_migrate_v013_document_preserves_every_other_field():
    with open(PACK_FIXTURE, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    result = migration.migrate_net_selection(doc)
    migrated = dict(result.document)
    original_without_meta = {k: v for k, v in doc.items() if k != "_meta"}
    migrated_without_meta = {k: v for k, v in migrated.items() if k != "_meta"}
    assert migrated_without_meta == original_without_meta
    # _meta's other provenance keys (description/board/generated) survive.
    for key in ("description", "board", "generated"):
        assert migrated["_meta"][key] == doc["_meta"][key]


def test_migrate_already_current_document_reports_no_changes():
    doc = {"_meta": {"version": migration.CURRENT_NET_SELECTION_VERSION}}
    result = migration.migrate_net_selection(doc)
    assert result.changed is False
    assert result.changes == ()
    assert result.document == doc


def test_migrate_accepts_leading_v_prefix():
    doc = {"_meta": {"version": "v0.1"}}
    result = migration.migrate_net_selection(doc)
    assert result.from_version == "0.1"


def test_migrate_missing_meta_raises_migration_error():
    with pytest.raises(migration.MigrationError):
        migration.migrate_net_selection({})


def test_migrate_missing_version_key_raises_migration_error():
    with pytest.raises(migration.MigrationError):
        migration.migrate_net_selection({"_meta": {}})


def test_migrate_unsupported_future_version_raises_unknown_schema_version_error():
    doc = {"_meta": {"version": "9.9"}}
    with pytest.raises(migration.UnknownSchemaVersionError):
        migration.migrate_net_selection(doc)


def test_unknown_schema_version_error_is_a_migration_error():
    # Callers that only catch MigrationError still see this.
    assert issubclass(migration.UnknownSchemaVersionError, migration.MigrationError)


# ---------------------------------------------------------------------------
# Explicit-write policy
# ---------------------------------------------------------------------------


def test_finalize_migration_refuses_unconfirmed_write_when_changed():
    doc = {"_meta": {"version": "0.1"}}
    result = migration.migrate_net_selection(doc)
    assert result.changed is True
    with pytest.raises(migration.MigrationError):
        migration.finalize_migration(result)  # confirmed defaults to False


def test_finalize_migration_allows_confirmed_write_when_changed():
    doc = {"_meta": {"version": "0.1"}}
    result = migration.migrate_net_selection(doc)
    written = migration.finalize_migration(result, confirmed=True)
    assert written["_meta"]["version"] == migration.CURRENT_NET_SELECTION_VERSION


def test_finalize_migration_does_not_require_confirmation_when_unchanged():
    doc = {"_meta": {"version": migration.CURRENT_NET_SELECTION_VERSION}}
    result = migration.migrate_net_selection(doc)
    written = migration.finalize_migration(result)  # no confirmed=True needed
    assert written == doc
