# v0.1
"""tests/test_schema.py — Session 10 (DATA-002, ARCH-009, QA-002 slice).

Covers:

    * every declared schema kind loads and is a well-formed draft-07 object;
    * an unknown kind raises SchemaError;
    * positive / boundary / failure validation against net_selection and
      analysis_profile (required keys, enum, pattern, numeric bounds,
      additionalProperties);
    * schema-derived defaults (`defaults_for`, `analysis_profile_defaults`,
      `net_selection_options_defaults`) reproduce the v0.13
      ``DEFAULT_OPTIONS`` constant value-for-value (ARCH-009: one schema
      definition drives both shapes) without importing or editing the legacy
      facade;
    * AnalysisProfile <-> options and SelectionModel <-> document round trips
      preserve overrides, explicit pairs, and provenance (QA-002) against both
      a synthetic document and the real ``net_selection_PACK.json`` reference
      fixture.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from pathminer.models.scenario import AnalysisProfile
from pathminer.models.selection import (
    NetSelection,
    OperatingOverride,
    PairRef,
    PairRule,
    SelectionModel,
    ZoneModel,
)
from pathminer.storage import schema as schema_mod

REPO_ROOT = Path(__file__).resolve().parents[1]
FACADE_PATH = REPO_ROOT / "tools" / "pcb_trace_resistance.py"
PACK_FIXTURE = REPO_ROOT / "ai_reference" / "examples" / "net_selection_PACK.json"


def _load_module_from_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def facade():
    """The legacy compatibility facade, loaded from its file path (``tools/``
    is not a package) so nothing under ``if __name__ == "__main__":`` runs."""
    return _load_module_from_path("pcb_trace_resistance_facade_schema_test", FACADE_PATH)


# ---------------------------------------------------------------------------
# Schema loading
# ---------------------------------------------------------------------------


def test_every_declared_schema_kind_loads():
    for kind in schema_mod.SCHEMA_FILES:
        doc = schema_mod.load_schema(kind)
        assert doc["type"] == "object"
        assert "$schema" in doc
        assert "$id" in doc


def test_unknown_schema_kind_raises():
    with pytest.raises(schema_mod.SchemaError):
        schema_mod.load_schema("does_not_exist")


def test_schema_is_cached_across_calls():
    first = schema_mod.load_schema("analysis_profile")
    second = schema_mod.load_schema("analysis_profile")
    assert first is second


# ---------------------------------------------------------------------------
# Validation: positive / boundary / failure
# ---------------------------------------------------------------------------


def test_validate_minimal_net_selection_document_is_valid():
    doc = {"_meta": {"version": "0.1"}}
    schema_mod.validate_document(doc, "net_selection")  # must not raise


def test_validate_rejects_missing_required_meta():
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document({}, "net_selection")


def test_validate_rejects_unexpected_top_level_key():
    doc = {"_meta": {"version": "0.1"}, "bogus": True}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "net_selection")
    assert any("bogus" in e for e in exc.value.errors)


def test_validate_rejects_bad_version_pattern():
    doc = {"_meta": {"version": "one"}}
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "net_selection")


def test_validate_rejects_enum_violation_on_hole_convention():
    doc = {"_meta": {"version": "0.1"}, "options": {"hole_convention": "drilled"}}
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "net_selection")


def test_validate_rejects_out_of_range_plating():
    doc = {"_meta": {"version": "0.1"}, "options": {"plating_um": 0.0}}
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "net_selection")


def test_validate_accepts_boundary_plating_just_above_zero():
    doc = {"_meta": {"version": "0.1"}, "options": {"plating_um": 0.001}}
    schema_mod.validate_document(doc, "net_selection")  # must not raise


def test_analysis_profile_document_requires_schema_version():
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document({}, "analysis_profile")


def test_analysis_profile_document_accepts_full_example():
    doc = {
        "schema_version": "1.0",
        "id": "nominal_25c",
        "ambient_c": 25.0,
        "fabrication": {
            "plating_um": 18.0,
            "hole_convention": "bit",
            "length_convention": "centre",
            "outer_plating_adds": True,
        },
        "zone_model": "ladder",
        "mesh_pitch_mm": 0.25,
        "max_pairs_warn": 28,
    }
    schema_mod.validate_document(doc, "analysis_profile")  # must not raise


def test_analysis_profile_document_rejects_explicit_default_pair_rule():
    doc = {"schema_version": "1.0", "default_pair_rule": "explicit"}
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "analysis_profile")


def test_result_document_requires_verdict_reasons():
    doc = {
        "schema_version": "1.0",
        "run_id": "r1",
        "analysis_type": "resistance",
        "scenario": {"analysis_type": "resistance", "selection": {}, "profile": {}},
        "verdict": {},
    }
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_accepts_minimal_pass():
    doc = {
        "schema_version": "1.0",
        "run_id": "r1",
        "analysis_type": "resistance",
        "scenario": {"analysis_type": "resistance", "selection": {}, "profile": {}},
        "verdict": {"reasons": ["PASS"]},
    }
    schema_mod.validate_document(doc, "result")  # must not raise


def test_run_manifest_requires_status():
    doc = {"schema_version": "1.0", "run_id": "r1", "timestamp": "2026-11-25T00:00:00Z"}
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "run_manifest")


def test_run_manifest_accepts_minimal_document():
    doc = {
        "schema_version": "1.0",
        "run_id": "r1",
        "timestamp": "2026-11-25T00:00:00Z",
        "status": "succeeded",
    }
    schema_mod.validate_document(doc, "run_manifest")  # must not raise


@pytest.mark.parametrize("kind", ["captured_path", "component_model", "signal_channels"])
def test_forward_defined_schemas_reject_empty_document(kind):
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document({}, kind)


def test_captured_path_accepts_spec_example():
    doc = {
        "schema_version": "1.0",
        "board": "Ref_PowerBank.kicad_pcb",
        "paths": [
            {
                "id": "pack_to_usbc",
                "title": "Battery pack to USB-C VBUS",
                "source": {"at": "JP1.3", "recorded_net": "PACK_P", "ocv_v": 8.0},
                "sink": {"at": "J2.A4", "recorded_net": "VBUS", "min_voltage_v": 4.75},
                "hops": [
                    {"at": "JP1.3"},
                    {"at": "U9.1", "bridge": {"ohms": 0.0021, "provenance": "datasheet"}},
                    {"at": "J2.A4"},
                ],
            }
        ],
    }
    schema_mod.validate_document(doc, "captured_path")  # must not raise


# ---------------------------------------------------------------------------
# Schema-derived defaults == v0.13 DEFAULT_OPTIONS (ARCH-009)
# ---------------------------------------------------------------------------


def test_net_selection_options_defaults_matches_legacy_default_options(facade):
    derived = schema_mod.net_selection_options_defaults()
    assert derived == facade.DEFAULT_OPTIONS


def test_analysis_profile_defaults_nested_shape():
    d = schema_mod.analysis_profile_defaults()
    assert d["ambient_c"] == 25.0
    assert d["fabrication"]["plating_um"] == 18.0
    assert d["fabrication"]["hole_convention"] == "bit"
    assert d["fabrication"]["length_convention"] == "centre"
    assert d["fabrication"]["outer_plating_adds"] is True
    assert d["zone_model"] == "ladder"
    assert d["mesh_pitch_mm"] == 0.25
    assert d["source_voltage_v"] == 3.3
    assert d["current_a"] == 1.0
    assert d["default_pair_rule"] == "all"
    assert d["max_pairs_warn"] == 28
    assert d["report"] == {
        "assumptions": True,
        "stackup": True,
        "selection": True,
        "summary": True,
        "detail": True,
        "notes": True,
    }


def test_default_analysis_profile_is_a_valid_profile_matching_defaults():
    profile = schema_mod.default_analysis_profile()
    assert isinstance(profile, AnalysisProfile)
    assert profile.ambient_c == 25.0
    assert profile.fabrication.plating_um == 18.0
    assert profile.zone_model == ZoneModel.LADDER
    assert profile.default_pair_rule == PairRule.ALL
    assert profile.report.assumptions is True


def test_default_profile_options_round_trip_matches_defaults_dict():
    profile = schema_mod.default_analysis_profile()
    options = schema_mod.options_from_analysis_profile(profile)
    assert options == schema_mod.net_selection_options_defaults()


# ---------------------------------------------------------------------------
# AnalysisProfile <-> options round trip (QA-002)
# ---------------------------------------------------------------------------


def test_options_round_trip_preserves_partial_overrides():
    options = {"plating_um": 25.4, "ambient_c": 60.0, "sections": {"notes": False}}
    profile = schema_mod.analysis_profile_from_options(options)
    assert profile.fabrication.plating_um == 25.4
    assert profile.ambient_c == 60.0
    assert profile.report.notes is False
    # Fields the override never set stay unset (None), not silently defaulted.
    assert profile.fabrication.hole_convention is None
    assert profile.current_a is None

    round_tripped = schema_mod.options_from_analysis_profile(profile)
    assert round_tripped == options


# ---------------------------------------------------------------------------
# SelectionModel <-> net-selection document round trip (QA-002)
# ---------------------------------------------------------------------------


def test_selection_round_trip_synthetic_document_with_explicit_pairs():
    meta = {
        "version": "0.1",
        "description": "unit test fixture",
        "board": "Example.kicad_pcb",
        "generated": "2026-11-25T00:00:00",
    }
    doc = {
        "_meta": meta,
        "select": ["/SPI_CLK"],
        "ignore": ["GND"],
        "nets": {
            "/SPI_CLK": {
                "pairs": "explicit",
                "explicit_pairs": ["U1.12>U4.3"],
                "pair_overrides": {
                    "U1.12>U4.3": {"voltage_v": 3.3, "current_a": 0.01, "zone_model": "mesh"}
                },
            }
        },
    }
    schema_mod.validate_document(doc, "net_selection")

    model = schema_mod.selection_model_from_document(doc)
    assert model.select == ("/SPI_CLK",)
    assert model.ignore == ("GND",)
    net = model.nets["/SPI_CLK"]
    assert net.pairs == PairRule.EXPLICIT
    assert net.explicit_pairs == (PairRef("U1.12", "U4.3"),)
    override = net.pair_overrides["U1.12>U4.3"]
    assert override.voltage_v == 3.3
    assert override.current_a == 0.01
    assert override.zone_model == ZoneModel.MESH

    rebuilt = schema_mod.document_from_selection_model(model, meta=meta)
    schema_mod.validate_document(rebuilt, "net_selection")
    assert rebuilt == doc


def test_selection_round_trip_real_pack_fixture_preserves_overrides_and_provenance():
    import json

    with open(PACK_FIXTURE, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    schema_mod.validate_document(doc, "net_selection")

    model = schema_mod.selection_model_from_document(doc)
    net = model.nets["/Reference Design/PACK_P"]
    assert net.pairs == PairRule.FROM_SOURCE
    assert net.source == "JP1.B"
    assert len(net.pair_overrides) == len(doc["nets"]["/Reference Design/PACK_P"]["pair_overrides"])

    rebuilt = schema_mod.document_from_selection_model(model, meta=doc["_meta"])
    schema_mod.validate_document(rebuilt, "net_selection")

    # Provenance is carried verbatim.
    assert rebuilt["_meta"] == doc["_meta"]
    # Every original pair override survives with its exact values (no loss).
    original_overrides = doc["nets"]["/Reference Design/PACK_P"]["pair_overrides"]
    rebuilt_overrides = rebuilt["nets"]["/Reference Design/PACK_P"]["pair_overrides"]
    assert rebuilt_overrides == original_overrides
    assert rebuilt["select"] == doc["select"]
    assert rebuilt["ignore"] == doc["ignore"]


def test_selection_model_from_document_empty_net_selection_round_trips():
    meta = {"version": "0.1"}
    doc = {"_meta": meta}
    model = schema_mod.selection_model_from_document(doc)
    assert model == SelectionModel()
    rebuilt = schema_mod.document_from_selection_model(model, meta=meta)
    assert rebuilt == {"_meta": meta}
