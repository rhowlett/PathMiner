# v0.1
"""tests/test_project_storage.py — Session 11 (DATA-001, DATA-004, DATA-007,
DATA-009).

DATA-001 Done-when: "PathMiner discovers the folder beside the .kicad_pro
file and can initialize it without modifying KiCad libraries."
DATA-004 Done-when: "a rerouted board resolves the same paths or produces a
named drift error."
DATA-007 Done-when: "result and report views can show the effective value
and its origin."
DATA-009 Done-when: "initialization can generate a recommended .gitignore
fragment."

Covers: `.pathminer/` layout/discovery/initialization (positive, idempotency,
boundary, failure), the recommended-`.gitignore` fragment, building a
`ProjectContext` from a validated `project.json`, resolving a persisted
`captured_path` document's `REF.PAD` references against a live board
(success, not-found, and net-drift), and the `Provenance`/`EffectiveAssumption`
document round trip.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Mapping, Optional

import pytest

from pathminer.models.board import NetDriftError, PadDrift, PadNotFoundError, Terminal
from pathminer.storage import project, provenance
from pathminer.storage.schema import CURRENT_SCHEMA_VERSIONS, validate_document


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_kicad_pro(tmp_path: Path, name: str = "RefPowerBank") -> Path:
    kicad_pro = tmp_path / f"{name}.kicad_pro"
    kicad_pro.write_text("{}\n", encoding="utf-8")
    return kicad_pro


class _FakeBoardSource:
    """The minimal `pathminer.models.board.BoardSource` surface
    `resolve_captured_paths` calls: `resolve` (and, transitively, `pad` /
    `check_drift`), backed by a plain ``ref_pad -> current net name`` map.
    Not a full adapter — `FileBoardSource` (Session 06) is that; this is
    only what DATA-004's storage-layer bridge needs to be exercised without
    a real `.kicad_pcb` fixture.
    """

    def __init__(self, nets: Mapping[str, str]) -> None:
        self._nets: Dict[str, str] = dict(nets)

    def _terminal(self, ref_pad: str) -> Terminal:
        ref, _, pad_name = ref_pad.partition(".")
        return Terminal(
            ref_pad=ref_pad,
            net=abs(hash(self._nets[ref_pad])) % 1000,
            point=(0.0, 0.0),
            layers=("F.Cu",),
            ref=ref,
            pad_name=pad_name or "1",
            pin_function="",
        )

    def pad(self, ref_pad: str) -> Terminal:
        if ref_pad not in self._nets:
            raise PadNotFoundError(f"no pad named {ref_pad!r} on this board")
        return self._terminal(ref_pad)

    def check_drift(self, ref_pad: str, expected_net: str) -> PadDrift:
        terminal = self.pad(ref_pad)  # raises PadNotFoundError if missing
        current_net = self._nets[ref_pad]
        return PadDrift(
            ref_pad=ref_pad,
            expected_net=expected_net,
            current_net=current_net,
            drifted=current_net != expected_net,
        )

    def resolve(self, ref_pad: str, expected_net: Optional[str] = None) -> Terminal:
        terminal = self.pad(ref_pad)
        if expected_net is not None:
            drift = self.check_drift(ref_pad, expected_net)
            if drift.drifted:
                raise NetDriftError(drift)
        return terminal


def _captured_path_document(path_id: str = "pack_to_usbc") -> Dict[str, object]:
    return {
        "schema_version": CURRENT_SCHEMA_VERSIONS["captured_path"],
        "board": "RefPowerBank.kicad_pcb",
        "paths": [
            {
                "id": path_id,
                "title": "Battery pack to USB-C VBUS",
                "source": {"at": "JP1.3", "recorded_net": "PACK_P"},
                "sink": {"at": "J2.A4", "recorded_net": "VBUS"},
                "hops": [{"at": "U9.5"}],
            }
        ],
    }


# ---------------------------------------------------------------------------
# DATA-001: layout, discovery, initialization
# ---------------------------------------------------------------------------


def test_discover_project_finds_nothing_before_init(tmp_path: Path) -> None:
    _make_kicad_pro(tmp_path)
    assert project.discover_project(tmp_path) is None


def test_discover_project_returns_none_with_no_kicad_pro_anywhere(tmp_path: Path) -> None:
    assert project.discover_project(tmp_path) is None


def test_init_project_creates_the_s91_layout_beside_the_kicad_pro(tmp_path: Path) -> None:
    kicad_pro = _make_kicad_pro(tmp_path)
    layout = project.init_project(kicad_pro)

    assert layout.root == tmp_path / ".pathminer"
    assert layout.root.is_dir()
    for name in project.SUBDIRECTORY_NAMES:
        assert layout.subdirectory(name).is_dir(), f"missing subdirectory {name!r}"
    assert layout.project_file.is_file()
    assert layout.gitignore_file.is_file()


def test_init_project_discoverable_afterward(tmp_path: Path) -> None:
    kicad_pro = _make_kicad_pro(tmp_path)
    project.init_project(kicad_pro)

    discovered = project.discover_project(tmp_path)
    assert discovered is not None
    assert discovered.root == tmp_path / ".pathminer"


def test_init_project_never_touches_the_kicad_pro_file(tmp_path: Path) -> None:
    kicad_pro = _make_kicad_pro(tmp_path)
    before = kicad_pro.read_bytes()
    before_mtime = kicad_pro.stat().st_mtime_ns

    project.init_project(kicad_pro)

    assert kicad_pro.read_bytes() == before
    assert kicad_pro.stat().st_mtime_ns == before_mtime


def test_init_project_writes_no_sidecar_into_a_pretty_library(tmp_path: Path) -> None:
    kicad_pro = _make_kicad_pro(tmp_path)
    pretty_dir = tmp_path / "shared.pretty"
    pretty_dir.mkdir()

    project.init_project(kicad_pro)

    assert list(pretty_dir.iterdir()) == []


def test_init_project_rejects_a_non_kicad_pro_path(tmp_path: Path) -> None:
    not_a_project = tmp_path / "notes.txt"
    not_a_project.write_text("hello\n", encoding="utf-8")
    with pytest.raises(project.ProjectStorageError):
        project.init_project(not_a_project)


def test_init_project_is_idempotent_and_never_overwrites_an_edited_project_file(
    tmp_path: Path,
) -> None:
    kicad_pro = _make_kicad_pro(tmp_path)
    layout = project.init_project(kicad_pro)

    document = project.load_project_document(layout)
    document = dict(document)
    document["notes"] = "edited by the user after init"
    project.save_project_document(layout, document)

    # Re-running init_project (e.g. a GUI re-opening the project) must not
    # clobber the user's edit.
    project.init_project(kicad_pro)
    reloaded = project.load_project_document(layout)
    assert reloaded["notes"] == "edited by the user after init"


def test_project_json_validates_against_the_project_schema(tmp_path: Path) -> None:
    kicad_pro = _make_kicad_pro(tmp_path)
    layout = project.init_project(kicad_pro)
    raw = json.loads(layout.project_file.read_text(encoding="utf-8"))
    validate_document(raw, "project")  # raises ValidationError on failure


def test_context_from_project_resolves_kicad_project_relative_to_project_dir(
    tmp_path: Path,
) -> None:
    kicad_pro = _make_kicad_pro(tmp_path, name="Nested")
    layout = project.init_project(kicad_pro, project_id="nested_demo")
    document = project.load_project_document(layout)

    context = project.context_from_project(layout, document, tool_version="0.14.0")

    assert context.board_path == str(tmp_path / "Nested.kicad_pro")
    assert context.project_dir == str(layout.root)
    assert context.board_name == "nested_demo"
    assert context.tool_version == "0.14.0"
    assert context.has_project_storage is True


# ---------------------------------------------------------------------------
# DATA-009: recommended .gitignore fragment
# ---------------------------------------------------------------------------


def test_recommended_gitignore_fragment_matches_the_s92_ignore_list() -> None:
    fragment = project.recommended_gitignore_fragment()
    pattern_lines = {
        line.strip()
        for line in fragment.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert pattern_lines == {"cache/", "logs/", "results/", "reports/"}


def test_init_project_writes_the_recommended_gitignore(tmp_path: Path) -> None:
    kicad_pro = _make_kicad_pro(tmp_path)
    layout = project.init_project(kicad_pro)
    assert layout.gitignore_file.read_text(encoding="utf-8") == (
        project.recommended_gitignore_fragment()
    )


def test_init_project_never_overwrites_a_customized_gitignore(tmp_path: Path) -> None:
    kicad_pro = _make_kicad_pro(tmp_path)
    layout_for_write = project.layout_for(kicad_pro)
    layout_for_write.root.mkdir(parents=True)
    layout_for_write.gitignore_file.write_text("# custom\n", encoding="utf-8")

    project.init_project(kicad_pro)

    assert layout_for_write.gitignore_file.read_text(encoding="utf-8") == "# custom\n"


# ---------------------------------------------------------------------------
# DATA-004: stable-identifier resolution against a live board
# ---------------------------------------------------------------------------


def test_resolve_captured_paths_succeeds_when_nets_are_unchanged() -> None:
    board = _FakeBoardSource(
        {"JP1.3": "PACK_P", "J2.A4": "VBUS", "U9.5": "PACK_P"}
    )
    document = _captured_path_document()
    validate_document(document, "captured_path")

    resolutions = project.resolve_captured_paths(document, board)

    assert len(resolutions) == 1
    resolution = resolutions[0]
    assert resolution.path_id == "pack_to_usbc"
    assert resolution.source.ref_pad == "JP1.3"
    assert resolution.sink.ref_pad == "J2.A4"
    assert [hop.ref_pad for hop in resolution.hops] == ["U9.5"]


def test_resolve_captured_paths_raises_a_named_drift_error_on_a_rerouted_net() -> None:
    # The board was rerouted: JP1.3 now carries a different net name than
    # the one recorded when the path was captured.
    board = _FakeBoardSource(
        {"JP1.3": "PACK_P_REV2", "J2.A4": "VBUS", "U9.5": "PACK_P"}
    )
    document = _captured_path_document()

    with pytest.raises(project.PathDriftError) as excinfo:
        project.resolve_captured_paths(document, board)

    error = excinfo.value
    assert error.path_id == "pack_to_usbc"
    assert len(error.errors) == 1
    assert "JP1.3" in error.errors[0]
    assert "PACK_P" in error.errors[0]
    assert "PACK_P_REV2" in error.errors[0]


def test_resolve_captured_paths_reports_every_broken_reference_at_once() -> None:
    # Both the source and the hop no longer exist on the board at all.
    board = _FakeBoardSource({"J2.A4": "VBUS"})
    document = _captured_path_document()

    with pytest.raises(project.PathDriftError) as excinfo:
        project.resolve_captured_paths(document, board)

    error = excinfo.value
    assert len(error.errors) == 2
    joined = "\n".join(error.errors)
    assert "JP1.3" in joined
    assert "U9.5" in joined


def test_resolve_captured_paths_pad_not_found_is_distinct_from_drift() -> None:
    board = _FakeBoardSource({"J2.A4": "VBUS", "U9.5": "PACK_P"})
    document = _captured_path_document()

    with pytest.raises(project.PathDriftError) as excinfo:
        project.resolve_captured_paths(document, board)

    assert "no such terminal" in excinfo.value.errors[0]


# ---------------------------------------------------------------------------
# DATA-007: provenance-tagged assumptions
# ---------------------------------------------------------------------------


def test_provenance_source_labels_cover_every_data007_category() -> None:
    expected = {
        "board_derived": "board-derived",
        "project_default": "project default",
        "library_derived": "library-derived",
        "user_override": "user override",
        "run_override": "run override",
    }
    for member in provenance.ProvenanceSource:
        assert provenance.PROVENANCE_SOURCE_LABELS[member] == expected[member.value]


def test_effective_assumption_describe_shows_value_and_origin() -> None:
    assumption = provenance.EffectiveAssumption(
        value=0.0021,
        provenance=provenance.Provenance(
            source=provenance.ProvenanceSource.LIBRARY_DERIVED,
            detail="CSD18540Q5B datasheet Rev G, Vgs=4.5 V, 25 C",
        ),
    )
    description = assumption.describe()
    assert "0.0021" in description
    assert "library-derived" in description
    assert "CSD18540Q5B datasheet Rev G" in description


def test_assumption_document_round_trip_preserves_value_and_origin() -> None:
    assumption = provenance.EffectiveAssumption(
        value={"ambient_c": 25.0},
        provenance=provenance.Provenance(
            source=provenance.ProvenanceSource.PROJECT_DEFAULT
        ),
    )
    document = provenance.assumption_to_document(assumption)
    # Deterministically serializable: no detail key when detail is empty.
    assert "detail" not in document["provenance"]

    restored = provenance.assumption_from_document(document)
    assert restored.value["ambient_c"] == 25.0
    assert restored.provenance.source == provenance.ProvenanceSource.PROJECT_DEFAULT
    assert restored.label == "project default"


def test_provenance_rejects_an_unknown_source_string() -> None:
    with pytest.raises(provenance.ProvenanceError):
        provenance.Provenance(source="made_up_source")


def test_assumption_from_document_names_the_missing_key() -> None:
    with pytest.raises(provenance.ProvenanceError):
        provenance.assumption_from_document({"value": 1.0})
