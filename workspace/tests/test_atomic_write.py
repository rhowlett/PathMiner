# v0.2
"""tests/test_atomic_write.py — Session 11 (DATA-008; project specification
S9.3, S9.12).

DATA-008 Done-when: "interrupted-write tests preserve the previous valid
version."

Covers: deterministic JSON formatting, the positive atomic-write/read round
trip, schema validation happening before any filesystem write (an invalid
document never touches disk), an interrupted write at two different points
(mid-write and at the rename itself) each preserving the previous valid
file, no orphaned temp file surviving a failure, and `expected_hash`
conflict detection (S9.12: "detect unsaved external changes before
overwrite").

Repair round (coordinator review of commit d5433aa) adds: `schema_kind` is
now required on `atomic_write_json`/`read_json` (the separately-named
`*_unvalidated` escape hatch is tested on its own), `canonical_json` rejects
NaN/Infinity unconditionally, the `NO_GUARD` sentinel is distinguished from
an explicit `expected_hash=None` ("I expect this file to not exist yet"),
and the destination is rechecked immediately before the final rename (an
external edit landing during this write's own `fsync` is now caught, not
only one landing before the write began).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pathminer.storage import json_store
from pathminer.storage.schema import CURRENT_SCHEMA_VERSIONS, ValidationError


def _valid_project_document() -> dict:
    return {
        "schema_version": CURRENT_SCHEMA_VERSIONS["project"],
        "project_id": "ref_powerbank",
        "kicad_project": "RefPowerBank.kicad_pro",
        "model_sources": [],
        "created_by": "PathMiner",
        "notes": "",
    }


# ---------------------------------------------------------------------------
# Deterministic formatting
# ---------------------------------------------------------------------------


def test_canonical_json_sorts_keys_and_ends_with_one_newline() -> None:
    text = json_store.canonical_json({"b": 1, "a": 2})
    assert text == '{\n  "a": 2,\n  "b": 1\n}\n'


def test_canonical_json_is_identical_for_two_differently_ordered_equal_dicts() -> None:
    first = json_store.canonical_json({"a": 1, "b": {"y": 2, "x": 1}})
    second = json_store.canonical_json({"b": {"x": 1, "y": 2}, "a": 1})
    assert first == second


# ---------------------------------------------------------------------------
# Positive round trip
# ---------------------------------------------------------------------------


def test_atomic_write_json_then_read_json_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "project.json"
    document = _valid_project_document()

    json_store.atomic_write_json(path, document, schema_kind="project")
    reloaded = json_store.read_json(path, schema_kind="project")

    assert reloaded == document
    # Deterministic formatting, for meaningful Git diffs (S9.3).
    assert path.read_text(encoding="utf-8") == json_store.canonical_json(document)


def test_atomic_write_json_leaves_no_temp_file_behind_on_success(tmp_path: Path) -> None:
    path = tmp_path / "project.json"
    json_store.atomic_write_json(path, _valid_project_document(), schema_kind="project")
    assert [p.name for p in tmp_path.iterdir()] == ["project.json"]


def test_atomic_write_json_unvalidated_creates_missing_parent_directories(
    tmp_path: Path,
) -> None:
    path = tmp_path / "profiles" / "nominal_25c.json"
    json_store.atomic_write_json_unvalidated(path, {"ok": True})
    assert path.is_file()


# ---------------------------------------------------------------------------
# schema_kind is required; *_unvalidated is the separately-named escape hatch
# (group 3 repair: the previous schema_kind=None default let a write/read
# silently skip validation)
# ---------------------------------------------------------------------------


def test_atomic_write_json_requires_a_schema_kind(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        json_store.atomic_write_json(tmp_path / "x.json", {"ok": True})  # type: ignore[call-arg]


def test_read_json_requires_a_schema_kind(tmp_path: Path) -> None:
    path = tmp_path / "x.json"
    path.write_text("{}\n", encoding="utf-8")
    with pytest.raises(TypeError):
        json_store.read_json(path)  # type: ignore[call-arg]


def test_read_json_unvalidated_round_trips_an_unregistered_document(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw.json"
    json_store.atomic_write_json_unvalidated(path, {"anything": [1, 2, 3]})
    assert json_store.read_json_unvalidated(path) == {"anything": [1, 2, 3]}


# ---------------------------------------------------------------------------
# canonical_json rejects NaN/Infinity unconditionally (group 3 repair)
# ---------------------------------------------------------------------------


def test_canonical_json_rejects_nan() -> None:
    with pytest.raises(json_store.JsonStoreError):
        json_store.canonical_json({"current_a": float("nan")})


def test_canonical_json_rejects_infinity() -> None:
    with pytest.raises(json_store.JsonStoreError):
        json_store.canonical_json({"current_a": float("inf")})


def test_atomic_write_json_unvalidated_rejects_nonfinite_and_writes_nothing(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw.json"
    with pytest.raises(json_store.JsonStoreError):
        json_store.atomic_write_json_unvalidated(path, {"current_a": float("nan")})
    assert not path.exists()


def test_atomic_write_json_unvalidated_preserves_previous_file_on_nonfinite_failure(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw.json"
    json_store.atomic_write_json_unvalidated(path, {"ok": True})
    before = path.read_bytes()
    with pytest.raises(json_store.JsonStoreError):
        json_store.atomic_write_json_unvalidated(path, {"ok": float("inf")})
    assert path.read_bytes() == before


# ---------------------------------------------------------------------------
# Validation happens before any write (DATA-008 / S9.3: "validate before
# writing")
# ---------------------------------------------------------------------------


def test_invalid_document_is_rejected_before_touching_disk(tmp_path: Path) -> None:
    path = tmp_path / "project.json"
    invalid = {"schema_version": "1.0"}  # missing required project_id/kicad_project

    with pytest.raises(ValidationError):
        json_store.atomic_write_json(path, invalid, schema_kind="project")

    assert not path.exists()
    assert list(tmp_path.iterdir()) == []


def test_invalid_rewrite_preserves_the_previous_valid_file(tmp_path: Path) -> None:
    path = tmp_path / "project.json"
    good = _valid_project_document()
    json_store.atomic_write_json(path, good, schema_kind="project")
    before = path.read_bytes()

    bad = dict(good)
    del bad["project_id"]
    with pytest.raises(ValidationError):
        json_store.atomic_write_json(path, bad, schema_kind="project")

    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["project.json"]


# ---------------------------------------------------------------------------
# Interrupted writes preserve the previous valid version (DATA-008
# Done-when, verbatim)
# ---------------------------------------------------------------------------


def test_interrupted_write_mid_write_preserves_the_previous_valid_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "project.json"
    good = _valid_project_document()
    json_store.atomic_write_json(path, good, schema_kind="project")
    before = path.read_bytes()

    def _boom() -> None:
        raise OSError("simulated crash mid-write (e.g. disk full before fsync)")

    monkeypatch.setattr(os, "fsync", lambda fd: _boom())

    other = dict(good)
    other["notes"] = "this write must not land"
    with pytest.raises(OSError):
        json_store.atomic_write_json(path, other, schema_kind="project")

    assert path.read_bytes() == before
    # No orphaned .tmp sibling left behind.
    assert [p.name for p in tmp_path.iterdir()] == ["project.json"]


def test_interrupted_write_at_rename_preserves_the_previous_valid_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "project.json"
    good = _valid_project_document()
    json_store.atomic_write_json(path, good, schema_kind="project")
    before = path.read_bytes()

    def _boom(src, dst):
        raise OSError("simulated crash exactly at the atomic rename")

    monkeypatch.setattr(os, "replace", _boom)

    other = dict(good)
    other["notes"] = "this write must not land either"
    with pytest.raises(OSError):
        json_store.atomic_write_json(path, other, schema_kind="project")

    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["project.json"]


def test_interrupted_write_to_a_brand_new_path_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "selections" / "new.json"

    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("boom")))

    with pytest.raises(OSError):
        json_store.atomic_write_json_unvalidated(path, {"ok": True})

    assert not path.exists()
    assert list(path.parent.iterdir()) == []


# ---------------------------------------------------------------------------
# External-change detection (S9.12)
# ---------------------------------------------------------------------------


def test_expected_hash_mismatch_raises_conflict_and_does_not_write(tmp_path: Path) -> None:
    path = tmp_path / "project.json"
    good = _valid_project_document()
    json_store.atomic_write_json(path, good, schema_kind="project")
    stale_hash = "0" * 64

    other = dict(good)
    other["notes"] = "concurrent editor's change should not be clobbered"
    with pytest.raises(json_store.ConflictError):
        json_store.atomic_write_json(path, other, schema_kind="project", expected_hash=stale_hash)

    assert json.loads(path.read_text(encoding="utf-8")) == good


def test_expected_hash_match_allows_the_write(tmp_path: Path) -> None:
    path = tmp_path / "project.json"
    good = _valid_project_document()
    json_store.atomic_write_json(path, good, schema_kind="project")
    current_hash = json_store.file_hash(path)

    other = dict(good)
    other["notes"] = "edited after reading the current hash"
    json_store.atomic_write_json(path, other, schema_kind="project", expected_hash=current_hash)

    assert json.loads(path.read_text(encoding="utf-8")) == other


def test_file_hash_is_none_for_a_missing_file(tmp_path: Path) -> None:
    assert json_store.file_hash(tmp_path / "does_not_exist.json") is None


def test_expected_hash_none_allows_writing_a_brand_new_file(tmp_path: Path) -> None:
    # expected_hash=None means "I expect this file to not exist yet"; a
    # truly brand-new path satisfies that.
    path = tmp_path / "project.json"
    assert json_store.file_hash(path) is None
    json_store.atomic_write_json(path, _valid_project_document(), schema_kind="project")
    assert path.is_file()


# ---------------------------------------------------------------------------
# NO_GUARD vs. an explicit expected_hash=None (group 4 repair: a missing-file
# expectation must not be indistinguishable from "no guard requested")
# ---------------------------------------------------------------------------


def test_omitting_expected_hash_allows_a_blind_overwrite(tmp_path: Path) -> None:
    path = tmp_path / "project.json"
    good = _valid_project_document()
    json_store.atomic_write_json(path, good, schema_kind="project")

    other = dict(good)
    other["notes"] = "overwritten with no guard requested at all"
    json_store.atomic_write_json(path, other, schema_kind="project")  # no expected_hash

    assert json.loads(path.read_text(encoding="utf-8"))["notes"] == other["notes"]


def test_expected_hash_none_rejects_write_when_another_writer_created_the_file(
    tmp_path: Path,
) -> None:
    # Coordinator repro A: file_hash(missing) is None, so expected_hash=None
    # must still guard against an intervening create -- it is not merely
    # "no guard."
    path = tmp_path / "project.json"
    good = _valid_project_document()
    json_store.atomic_write_json(path, good, schema_kind="project")  # another writer

    with pytest.raises(json_store.ConflictError):
        json_store.atomic_write_json(path, good, schema_kind="project", expected_hash=None)

    assert json.loads(path.read_text(encoding="utf-8")) == good


# ---------------------------------------------------------------------------
# Recheck immediately before the rename (group 4 repro B: a hash match
# checked only before the temp-file write let a race during fsync go
# undetected)
# ---------------------------------------------------------------------------


def test_expected_hash_conflict_detected_for_an_external_edit_during_fsync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "project.json"
    good = _valid_project_document()
    json_store.atomic_write_json(path, good, schema_kind="project")
    current_hash = json_store.file_hash(path)

    real_fsync = os.fsync

    def _fsync_then_external_edit(fd: int) -> None:
        real_fsync(fd)
        # An external editor races in between our fsync and our
        # recheck-before-replace.
        path.write_text("external edit\n", encoding="utf-8")

    monkeypatch.setattr(os, "fsync", _fsync_then_external_edit)

    other = dict(good)
    other["notes"] = "must not land"
    with pytest.raises(json_store.ConflictError):
        json_store.atomic_write_json(
            path, other, schema_kind="project", expected_hash=current_hash
        )

    # The external edit survives; our write did not clobber it, and no temp
    # or lock file was left behind.
    assert path.read_text(encoding="utf-8") == "external edit\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["project.json"]


def test_no_lock_file_survives_a_successful_write(tmp_path: Path) -> None:
    path = tmp_path / "project.json"
    json_store.atomic_write_json(path, _valid_project_document(), schema_kind="project")
    assert [p.name for p in tmp_path.iterdir()] == ["project.json"]
