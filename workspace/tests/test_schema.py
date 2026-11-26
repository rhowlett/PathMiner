# v0.2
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
      fixture, including the whole combined document (options + selection +
      per-pair overrides + explicit pairs + provenance + ``_available_nets``
      together).

Coordinator review repair round (reviewed tip 8e755b2): regressions for each
of the five findings --

    1. an installed wheel shipped zero schema files (`SCHEMA_DIR` assumed the
       source-tree layout);
    2. unsupported/malformed schema and ``_meta.version`` values passed
       `validate_document` silently;
    3. a "result" document's embedded ``scenario.selection``/``.profile`` and
       its own verdict/solver/effective-input shapes were not validated;
    4. the hand-rolled validator accepted non-finite numbers, skipped bounds
       under a nullable ``"type"``, let ``"enum"`` bypass other checks, and
       treated a JSON ``bool`` as equal to ``1``/``0``;
    5. the project schema's path-base wording and four new schemas'
       ``additionalProperties: false`` rejected the specification's own
       worked examples.
"""

from __future__ import annotations

import copy
import importlib.util
import os
import subprocess
import sys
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

    # The whole combined document round-trips, not just the SelectionModel
    # half: the file-level 'options' (-> AnalysisProfile -> 'options') survive
    # too (coordinator review: "expand round-trip coverage to include the
    # whole combined document: options, selection, per-pair overrides,
    # explicit pairs, provenance, and _available_nets").
    profile = schema_mod.analysis_profile_from_options(doc["options"])
    rebuilt["options"] = schema_mod.options_from_analysis_profile(profile)
    schema_mod.validate_document(rebuilt, "net_selection")

    assert rebuilt["options"] == doc["options"]
    # Provenance is carried verbatim.
    assert rebuilt["_meta"] == doc["_meta"]
    # Every original pair override survives with its exact values (no loss).
    original_overrides = doc["nets"]["/Reference Design/PACK_P"]["pair_overrides"]
    rebuilt_overrides = rebuilt["nets"]["/Reference Design/PACK_P"]["pair_overrides"]
    assert rebuilt_overrides == original_overrides
    assert rebuilt["select"] == doc["select"]
    assert rebuilt["ignore"] == doc["ignore"]
    assert rebuilt == doc


def test_combined_document_round_trip_options_selection_overrides_available_nets():
    """A synthetic document exercising every QA-002 element together: file
    ``options``, ``select``/``ignore`` globs, a per-net rule and explicit
    pairs, per-pair operating overrides, ``_meta`` provenance, and
    ``_available_nets`` -- none of them lost across one load/rebuild cycle."""
    meta = {
        "version": "0.1",
        "description": "combined round-trip fixture",
        "board": "Combined.kicad_pcb",
        "generated": "2026-11-25T00:00:00",
    }
    options = {
        "plating_um": 25.4,
        "hole_convention": "finished",
        "zone_model": "mesh",
        "current_a": 2.0,
        "sections": {"notes": False, "detail": True},
    }
    available_nets = ["/SPI_CLK", "GND", "VBUS"]
    doc = {
        "_meta": meta,
        "select": ["/SPI_CLK", "VBUS"],
        "ignore": ["GND"],
        "_available_nets": available_nets,
        "options": options,
        "nets": {
            "/SPI_CLK": {
                "pairs": "explicit",
                "explicit_pairs": ["U1.12>U4.3", "U1.12>U5.1"],
                "pair_overrides": {
                    "U1.12>U4.3": {
                        "voltage_v": 3.3,
                        "current_a": 0.01,
                        "zone_model": "mesh",
                        "mesh_pitch_mm": 0.1,
                    },
                },
            },
            "VBUS": {"pairs": "from-source", "source": "JP1.B"},
        },
    }
    schema_mod.validate_document(doc, "net_selection")

    profile = schema_mod.analysis_profile_from_options(doc["options"])
    selection = schema_mod.selection_model_from_document(doc)

    rebuilt = schema_mod.document_from_selection_model(
        selection, meta=doc["_meta"], available_nets=doc["_available_nets"]
    )
    rebuilt["options"] = schema_mod.options_from_analysis_profile(profile)
    schema_mod.validate_document(rebuilt, "net_selection")

    assert rebuilt == doc


def test_combined_document_round_trip_omits_absent_optional_sections():
    """Documented normalization: a field *absent* from the source document
    (no 'options', no '_available_nets', no 'nets') round-trips as absent,
    never as an explicit empty value -- `document_from_selection_model` and
    `options_from_analysis_profile` only write a key when it is non-empty."""
    meta = {"version": "0.1"}
    doc = {"_meta": meta, "select": ["*"]}
    schema_mod.validate_document(doc, "net_selection")

    profile = schema_mod.analysis_profile_from_options(doc.get("options", {}))
    selection = schema_mod.selection_model_from_document(doc)

    rebuilt = schema_mod.document_from_selection_model(selection, meta=doc["_meta"])
    rebuilt_options = schema_mod.options_from_analysis_profile(profile)
    assert rebuilt_options == {}  # nothing was set -> nothing to write back
    assert "options" not in rebuilt
    assert "_available_nets" not in rebuilt
    assert "nets" not in rebuilt
    assert rebuilt == doc


def test_selection_model_from_document_empty_net_selection_round_trips():
    meta = {"version": "0.1"}
    doc = {"_meta": meta}
    model = schema_mod.selection_model_from_document(doc)
    assert model == SelectionModel()
    rebuilt = schema_mod.document_from_selection_model(model, meta=meta)
    assert rebuilt == {"_meta": meta}


# ---------------------------------------------------------------------------
# Coordinator review finding 2: unsupported and malformed versions
# ---------------------------------------------------------------------------


def test_validate_document_rejects_unsupported_future_analysis_profile_version():
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document({"schema_version": "999.0"}, "analysis_profile")
    assert any("unsupported" in e for e in exc.value.errors)


def test_validate_document_rejects_unsupported_future_project_version():
    doc = {"schema_version": "999.0", "project_id": "p", "kicad_project": "p.kicad_pro"}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "project")
    assert any("unsupported" in e for e in exc.value.errors)


def test_validate_document_rejects_unsupported_future_net_selection_version():
    doc = {"_meta": {"version": "999.0"}}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "net_selection")
    assert any("unsupported" in e for e in exc.value.errors)


def test_validate_document_rejects_malformed_net_selection_version():
    # Well-formed per the pattern but not a version this build reads is
    # "unsupported"; *this* is syntactically malformed (a doubled leading
    # "v") and must be rejected before any supported-set lookup.
    doc = {"_meta": {"version": "vv0.1"}}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "net_selection")
    assert any("well-formed" in e for e in exc.value.errors)


def test_validate_document_accepts_every_currently_supported_version():
    schema_mod.validate_document({"schema_version": "1.0"}, "analysis_profile")
    schema_mod.validate_document({"_meta": {"version": "0.1"}}, "net_selection")
    schema_mod.validate_document({"_meta": {"version": "1.0"}}, "net_selection")
    schema_mod.validate_document({"_meta": {"version": "v1.0"}}, "net_selection")


def test_migration_and_schema_share_one_net_selection_version_registry():
    # No second, hand-maintained copy of "currently supported" (finding 2).
    from pathminer.storage import migration as migration_mod

    assert migration_mod.CURRENT_NET_SELECTION_VERSION is schema_mod.CURRENT_NET_SELECTION_VERSION
    assert migration_mod.SUPPORTED_NET_SELECTION_VERSIONS is schema_mod.SUPPORTED_NET_SELECTION_VERSIONS


# ---------------------------------------------------------------------------
# Coordinator review finding 3: result validation (embedded docs + semantics)
# ---------------------------------------------------------------------------

RESULT_BASE_DOC = {
    "schema_version": "1.0",
    "run_id": "r1",
    "analysis_type": "resistance",
    "scenario": {"analysis_type": "resistance", "selection": {}, "profile": {}},
    "verdict": {"reasons": ["PASS"]},
}


def _result_doc(**overrides: object) -> dict:
    doc = copy.deepcopy(RESULT_BASE_DOC)
    doc.update(overrides)
    return doc


def test_result_document_rejects_empty_verdict_reasons():
    doc = _result_doc(verdict={"reasons": []})
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_rejects_pass_alongside_another_reason():
    doc = _result_doc(verdict={"reasons": ["PASS", "FAIL_VOLTAGE"]})
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_accepts_multiple_failure_reasons_in_causal_order():
    doc = _result_doc(verdict={"reasons": ["FAIL_SOURCE_LIMIT", "FAIL_VOLTAGE"]})
    schema_mod.validate_document(doc, "result")  # must not raise


def test_result_document_rejects_negative_representative_ohms():
    doc = _result_doc(representative_ohms=-1)
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_rejects_negative_solver_counts_and_runtime():
    doc = _result_doc(solver={"node_count": -3, "runtime_s": -1})
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_accepts_well_formed_solver_report():
    doc = _result_doc(solver={
        "backend": "dense", "node_count": 12, "edge_count": 20,
        "converged": True, "runtime_s": 0.05, "estimate_accuracy": 0.9,
    })
    schema_mod.validate_document(doc, "result")  # must not raise


def test_result_document_rejects_effective_input_missing_name_source_value():
    doc = _result_doc(effective_inputs=[{"unexpected": "missing name/source/value"}])
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_accepts_well_formed_effective_input():
    doc = _result_doc(effective_inputs=[
        {
            "name": "current_a",
            "net": "/SPI_CLK",
            "pair": "U1.12>U4.3",
            "effective": {"value": 0.01, "source": "PAIR_OVERRIDE"},
        },
    ])
    schema_mod.validate_document(doc, "result")  # must not raise


def test_result_document_rejects_embedded_profile_bad_type_and_unknown_key():
    doc = _result_doc()
    doc["scenario"]["profile"] = {"current_a": "bad", "typo": True}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("typo" in e for e in exc.value.errors)


def test_result_document_embedded_profile_does_not_require_schema_version():
    # No standalone file-envelope field required on an embedded profile.
    doc = _result_doc()
    doc["scenario"]["profile"] = {"current_a": 1.0, "ambient_c": 25.0}
    schema_mod.validate_document(doc, "result")  # must not raise


def test_result_document_embedded_selection_does_not_require_meta():
    # No standalone file-envelope field required on an embedded selection.
    doc = _result_doc()
    doc["scenario"]["selection"] = {"select": ["*"], "nets": {"GND": {"pairs": "all"}}}
    schema_mod.validate_document(doc, "result")  # must not raise


def test_result_document_rejects_embedded_selection_bad_pair_pattern():
    doc = _result_doc()
    doc["scenario"]["selection"] = {
        "nets": {"GND": {"explicit_pairs": ["not-a-pair"]}},
    }
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_rejects_analysis_type_mismatch():
    doc = _result_doc()
    doc["scenario"]["analysis_type"] = "thermal"
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_accepts_minimal_pass_still_passes_after_repair():
    # Regression guard: the finding-3 repair must not break the already-valid
    # minimal document covered by test_result_document_accepts_minimal_pass.
    schema_mod.validate_document(_result_doc(), "result")  # must not raise


# ---------------------------------------------------------------------------
# Coordinator review finding 4: validator completeness
# ---------------------------------------------------------------------------


def test_validate_rejects_nan():
    assert schema_mod.validate(float("nan"), {"type": "number"})


def test_validate_rejects_infinity():
    assert schema_mod.validate(float("inf"), {"type": "number"})
    assert schema_mod.validate(float("-inf"), {"type": "number"})


def test_validate_applies_bounds_under_a_nullable_type():
    assert schema_mod.validate(-1, {"type": ["number", "null"], "minimum": 0})
    assert schema_mod.validate(None, {"type": ["number", "null"], "minimum": 0}) == []
    assert schema_mod.validate(5, {"type": ["number", "null"], "minimum": 0}) == []


def test_validate_enum_check_does_not_bypass_type_check():
    errors = schema_mod.validate(True, {"type": "integer", "enum": [1]})
    assert any("not one of" in e for e in errors)
    assert any("expected integer" in e for e in errors)


def test_validate_enum_distinguishes_bool_from_int():
    assert schema_mod.validate(1, {"enum": [1]}) == []
    assert schema_mod.validate(True, {"enum": [1]}) != []
    assert schema_mod.validate(0, {"enum": [0]}) == []
    assert schema_mod.validate(False, {"enum": [0]}) != []
    assert schema_mod.validate(True, {"enum": [True]}) == []


def test_analysis_profile_document_rejects_nan_current():
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(
            {"schema_version": "1.0", "current_a": float("nan")}, "analysis_profile"
        )


def test_analysis_profile_document_rejects_infinite_current():
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(
            {"schema_version": "1.0", "current_a": float("inf")}, "analysis_profile"
        )


# ---------------------------------------------------------------------------
# Coordinator re-review finding 1: profile reader dropped five domain fields
# ---------------------------------------------------------------------------


def test_analysis_profile_from_document_maps_every_domain_field():
    doc = {
        "schema_version": "1.0",
        "name": "nominal",
        "fabrication_ref": "fabA",
        "fabrication": {
            "plating_um": 35.0,
            "hole_convention": "finished",
            "length_convention": "outer",
            "outer_plating_adds": False,
        },
        "ambient_c": 40.0,
        "source_voltage_v": 5.0,
        "current_a": 2.0,
        "solver_backend": "cg",
        "zone_model": "mesh",
        "mesh_pitch_mm": 0.5,
        "default_pair_rule": "from-source",
        "max_pairs_warn": 10,
        "thresholds": {"voltage_margin_pct": 5.0, "parallel_warn_pct": 10.0},
        "min_confidence": "high",
        "report": {
            "assumptions": False,
            "stackup": False,
            "selection": True,
            "summary": False,
            "detail": True,
            "notes": False,
        },
    }
    schema_mod.validate_document(doc, "analysis_profile")
    profile = schema_mod.analysis_profile_from_document(doc)

    # Previously dropped (coordinator review finding 1):
    assert profile.name == "nominal"
    assert profile.fabrication_ref == "fabA"
    assert profile.solver_backend == "cg"
    assert dict(profile.thresholds) == {
        "voltage_margin_pct": 5.0,
        "parallel_warn_pct": 10.0,
    }
    assert profile.min_confidence == "high"

    # Every other field, including nested fabrication/report, non-default:
    assert profile.fabrication.plating_um == 35.0
    assert profile.fabrication.hole_convention.value == "finished"
    assert profile.fabrication.length_convention.value == "outer"
    assert profile.fabrication.outer_plating_adds is False
    assert profile.ambient_c == 40.0
    assert profile.source_voltage_v == 5.0
    assert profile.current_a == 2.0
    assert profile.zone_model.value == "mesh"
    assert profile.mesh_pitch_mm == 0.5
    assert profile.default_pair_rule.value == "from-source"
    assert profile.max_pairs_warn == 10
    assert profile.report.assumptions is False
    assert profile.report.stackup is False
    assert profile.report.selection is True
    assert profile.report.summary is False
    assert profile.report.detail is True
    assert profile.report.notes is False


def test_analysis_profile_from_document_keeps_storage_envelope_separate():
    # schema_version / id / $schema are envelope fields, not AnalysisProfile
    # fields; they must not leak into or shadow any domain field.
    doc = {"schema_version": "1.0", "id": "an-id", "$schema": "x", "current_a": 3.0}
    profile = schema_mod.analysis_profile_from_document(doc)
    assert profile.current_a == 3.0
    assert not hasattr(profile, "schema_version")
    assert not hasattr(profile, "id")


def test_result_semantic_validation_uses_the_complete_profile_snapshot():
    # The result-document semantic pass (_result_semantic_errors) must build
    # its AnalysisProfile the same complete way -- a bad previously-dropped
    # field is not silently ignored inside an embedded result profile either.
    doc = _result_doc()
    doc["scenario"]["profile"] = {"min_confidence": "not-a-real-level"}
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


# ---------------------------------------------------------------------------
# Coordinator re-review finding 2: embedded versions bypassed the check
# ---------------------------------------------------------------------------


def test_result_document_rejects_unsupported_embedded_profile_version():
    doc = _result_doc()
    doc["scenario"]["profile"] = {"schema_version": "999.0"}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("unsupported" in e for e in exc.value.errors)


def test_result_document_rejects_unsupported_embedded_selection_version():
    doc = _result_doc()
    doc["scenario"]["selection"] = {"_meta": {"version": "999.0"}}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("unsupported" in e for e in exc.value.errors)


def test_result_document_rejects_malformed_embedded_selection_version():
    doc = _result_doc()
    doc["scenario"]["selection"] = {"_meta": {"version": "vv0.1"}}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("well-formed" in e for e in exc.value.errors)


def test_result_document_accepts_supported_embedded_versions():
    doc = _result_doc()
    doc["scenario"]["profile"] = {"schema_version": "1.0", "current_a": 1.0}
    doc["scenario"]["selection"] = {"_meta": {"version": "0.1"}, "select": ["*"]}
    schema_mod.validate_document(doc, "result")  # must not raise


def test_result_document_accepts_embedded_documents_with_no_version_at_all():
    # Embedded envelopes remain optional (coordinator re-review finding 2).
    doc = _result_doc()
    doc["scenario"]["profile"] = {"current_a": 1.0}
    doc["scenario"]["selection"] = {"select": ["*"]}
    schema_mod.validate_document(doc, "result")  # must not raise


# ---------------------------------------------------------------------------
# Coordinator re-review finding 3: nested provenance / nonfinite bypass
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_pair", [[], {}, False, 0])
def test_result_document_rejects_malformed_falsey_pair_values(bad_pair):
    doc = _result_doc(effective_inputs=[{
        "name": "current_a",
        "effective": {"value": 2, "source": "PROFILE"},
        "pair": bad_pair,
    }])
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_accepts_null_or_absent_pair():
    doc = _result_doc(effective_inputs=[{
        "name": "current_a",
        "effective": {"value": 2, "source": "PROFILE"},
        "pair": None,
    }])
    schema_mod.validate_document(doc, "result")  # must not raise

    doc2 = _result_doc(effective_inputs=[{
        "name": "current_a",
        "effective": {"value": 2, "source": "PROFILE"},
    }])
    schema_mod.validate_document(doc2, "result")  # must not raise


def test_result_document_accepts_a_real_pair_string():
    doc = _result_doc(effective_inputs=[{
        "name": "current_a",
        "net": "/SPI_CLK",
        "effective": {"value": 2, "source": "PAIR_OVERRIDE"},
        "pair": "U1.12>U4.3",
    }])
    schema_mod.validate_document(doc, "result")  # must not raise


def test_result_document_rejects_unknown_key_in_effective_input_entry():
    doc = _result_doc(effective_inputs=[{
        "name": "current_a",
        "effective": {"value": 2, "source": "PROFILE"},
        "unexpected_key": "x",
    }])
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("unexpected_key" in e for e in exc.value.errors)


def test_result_document_rejects_unknown_key_in_nested_effective_object():
    doc = _result_doc(effective_inputs=[{
        "name": "current_a",
        "effective": {"value": 2, "source": "PROFILE", "unexpected": "y"},
    }])
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("unexpected" in e for e in exc.value.errors)


def test_result_document_rejects_nan_in_scenario_overrides():
    doc = _result_doc()
    doc["scenario"]["overrides"] = {"current_a": float("nan")}
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_rejects_infinity_in_maps():
    doc = _result_doc(maps={"loss": float("inf")})
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_rejects_nan_nested_inside_breakdown():
    doc = _result_doc(breakdown=[{"segment": "a", "ohms": float("nan")}])
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_rejects_nan_in_effective_input_value():
    doc = _result_doc(effective_inputs=[{
        "name": "current_a",
        "effective": {"value": float("nan"), "source": "PROFILE"},
    }])
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


def test_result_document_rejects_nan_nested_deep_inside_an_override_list():
    doc = _result_doc()
    doc["scenario"]["overrides"] = {"waypoints": [1.0, {"value": float("inf")}]}
    with pytest.raises(schema_mod.ValidationError):
        schema_mod.validate_document(doc, "result")


@pytest.mark.parametrize("legit_value", [False, 0, 0.0, [], {}, None, ""])
def test_result_document_preserves_legitimate_falsey_effective_values(legit_value):
    # Preserve legitimate false/zero/empty containers/null -- only a
    # genuinely non-finite float is rejected, never a falsey-but-valid one.
    doc = _result_doc(effective_inputs=[{
        "name": "current_a",
        "effective": {"value": legit_value, "source": "PROFILE"},
    }])
    schema_mod.validate_document(doc, "result")  # must not raise


def test_result_document_preserves_legitimate_zero_and_empty_in_overrides_and_maps():
    doc = _result_doc(maps={"empty": {}, "falsey": False, "zero": 0})
    doc["scenario"]["overrides"] = {"flag": False, "count": 0, "items": []}
    schema_mod.validate_document(doc, "result")  # must not raise


# ---------------------------------------------------------------------------
# Coordinator re-review of 4888004: nonfinite scan must be whole-document and
# safe over already-malformed structural shapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_effective_inputs", [1, True, 1.5])
def test_result_document_rejects_non_array_effective_inputs_without_crashing(
    bad_effective_inputs,
):
    # The old per-field nonfinite scan assumed `effective_inputs` was already
    # a list and `enumerate()`-ed it unconditionally, so a malformed (but
    # truthy, non-array) value crashed with a raw TypeError instead of the
    # public ValidationError the structural check should have produced.
    doc = _result_doc(effective_inputs=bad_effective_inputs)
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("effective_inputs" in e for e in exc.value.errors)


def test_result_document_rejects_nan_in_an_unlisted_scenario_key():
    # The scenario schema allows additional properties, but the old scan only
    # visited scenario.overrides by name -- an unlisted key's nested NaN
    # passed through unnoticed.
    doc = _result_doc()
    doc["scenario"]["extra"] = {"n": float("nan")}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("scenario.extra.n" in e for e in exc.value.errors)


def test_result_document_rejects_nan_at_an_unknown_top_level_key():
    # Document-wide: a nonfinite value nested under a key the schema does not
    # even recognise is still caught (alongside the unexpected-key error).
    doc = _result_doc()
    doc["some_future_key"] = {"nested": [float("nan")]}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("some_future_key.nested[0]" in e for e in exc.value.errors)


def test_result_document_rejects_positive_infinity_document_wide():
    doc = _result_doc(maps={"loss": float("inf")})
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("maps.loss" in e for e in exc.value.errors)


def test_result_document_rejects_negative_infinity_document_wide():
    doc = _result_doc()
    doc["scenario"]["overrides"] = {"waypoints": [1.0, {"value": float("-inf")}]}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("waypoints[1].value" in e for e in exc.value.errors)


def test_result_document_nonfinite_check_does_not_mask_structural_errors():
    # A structurally malformed field (run_id given as an int, not a string)
    # is still reported, even once the nonfinite scan runs document-wide
    # over the same doc.
    doc = _result_doc(run_id=123)
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "result")
    assert any("run_id" in e for e in exc.value.errors)


def test_result_document_still_passes_semantic_checks_after_whole_document_scan():
    # The happy path (previously covered by the per-field scans) keeps
    # working under the single whole-document walk.
    doc = _result_doc(effective_inputs=[{
        "name": "current_a",
        "effective": {"value": 1.0, "source": "PROFILE"},
    }])
    schema_mod.validate_document(doc, "result")  # must not raise


# ---------------------------------------------------------------------------
# Coordinator re-review finding 4: analysis_profile $schema still rejected
# ---------------------------------------------------------------------------


def test_analysis_profile_schema_permits_schema_field():
    doc = {
        "schema_version": "1.0",
        "$schema": "../schemas/analysis-profile-v1.json",
        "name": "nominal_25c",
        "ambient_c": 25.0,
        "fabrication": {
            "plating_um": 18.0,
            "hole_convention": "bit",
            "length_convention": "centre",
            "outer_plating_adds": True,
        },
    }
    schema_mod.validate_document(doc, "analysis_profile")  # must not raise


def test_analysis_profile_schema_still_rejects_an_unknown_field():
    doc = {"schema_version": "1.0", "$schema": "x", "bogus_unknown_field": True}
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "analysis_profile")
    assert any("bogus_unknown_field" in e for e in exc.value.errors)


# ---------------------------------------------------------------------------
# Coordinator review finding 5: schema/specification contract mismatches
# ---------------------------------------------------------------------------


def test_project_schema_paths_are_relative_to_kicad_project_directory():
    schema = schema_mod.load_schema("project")
    for key in ("kicad_project", "default_profile"):
        description = schema["properties"][key]["description"]
        assert "KiCad project directory" in description
        assert "relative to the directory containing this project.json" not in description
        assert "relative to this project.json" not in description


_SPEC_S9_5_PROJECT = {
    "$schema": "schemas/project-v1.json",
    "schema_version": "1.0",
    "project_id": "ref_powerbank_ip5385",
    "kicad_project": "Ref_PowerBank.kicad_pro",
    "default_profile": ".pathminer/profiles/nominal_25c.json",
    "model_sources": [".pathminer/components/project_models.json"],
    "created_by": "PathMiner",
    "notes": "Reference design resistance and return-path audit",
}

_SPEC_S9_7_CAPTURED_PATH = {
    "$schema": "../schemas/paths-v1.json",
    "schema_version": "1.0",
    "board": "Ref_PowerBank.kicad_pcb",
    "paths": [
        {
            "id": "pack_to_usbc",
            "title": "Battery pack to USB-C VBUS",
            "source": {
                "at": "JP1.3",
                "recorded_net": "PACK_P",
                "ocv_v": 8.0,
                "r_internal_ohms": 0.05,
                "max_current_a": 8.0,
                "provenance": "2S pack DCIR at 50% SoC, 25 C",
            },
            "sink": {
                "at": "J2.A4",
                "recorded_net": "VBUS",
                "min_voltage_v": 4.75,
                "load": {"mode": "constant_power", "power_w": 50.0},
            },
            "hops": [
                {"at": "JP1.3"},
                {"at": "U9.5"},
                {
                    "at": "U9.1",
                    "bridge": {
                        "ohms": 0.0021,
                        "conditions": "Vgs=4.5 V, 25 C",
                        "provenance": "datasheet",
                    },
                },
                {"at": "R20.1"},
                {"at": "R20.2", "bridge": {"ohms": 0.001, "provenance": "Value field R001"}},
                {"at": "J2.A4"},
            ],
        }
    ],
}

_SPEC_S9_8_COMPONENT_MODEL = {
    "$schema": "../schemas/component-model-v1.json",
    "schema_version": "1.0",
    "id": "CSD18540Q5B_default",
    "match": {"mpn": "CSD18540Q5B", "footprint": "QFN-*"},
    "class": "mosfet",
    "duty_cycle": 1.0,
    "pins": {
        "D": {"role": "power"},
        "S": {"role": "power"},
        "G": {"role": "control"},
    },
    "bridges": [
        {
            "from": "D",
            "to": "S",
            "model": "resistance",
            "ohms": 0.0021,
            "conditions": "Vgs=4.5 V, Id=20 A, Tj=25 C",
        }
    ],
    "provenance": {"type": "datasheet", "revision": "Rev G"},
}

_SPEC_S9_10_SIGNAL_CHANNELS = {
    "$schema": "../schemas/signal-channels-v1.json",
    "schema_version": "1.0",
    "channels": [
        {
            "id": "spi_clk",
            "driver": "U1.12",
            "receiver": "U4.3",
            "signal_net": "/SPI_CLK",
            "reference_nets": ["GND"],
            "edge_rate_s": 1e-9,
            "frequencies_hz": [1e7, 1e8, 5e8],
            "analysis": "return_path_screening",
            "notes": "Check layer transition near U4",
        }
    ],
}


@pytest.mark.parametrize(
    "kind,doc",
    [
        ("project", _SPEC_S9_5_PROJECT),
        ("captured_path", _SPEC_S9_7_CAPTURED_PATH),
        ("component_model", _SPEC_S9_8_COMPONENT_MODEL),
        ("signal_channels", _SPEC_S9_10_SIGNAL_CHANNELS),
    ],
)
def test_specification_examples_validate_including_schema_field(kind, doc):
    # The project specification's own worked examples (S9.5, S9.7, S9.8,
    # S9.10), copied verbatim including their top-level "$schema" field --
    # not a version with that field stripped out.
    assert "$schema" in doc
    schema_mod.validate_document(doc, kind)  # must not raise


def test_specification_examples_still_reject_a_genuinely_unknown_key():
    doc = dict(_SPEC_S9_5_PROJECT)
    doc["bogus_unknown_field"] = True
    with pytest.raises(schema_mod.ValidationError) as exc:
        schema_mod.validate_document(doc, "project")
    assert any("bogus_unknown_field" in e for e in exc.value.errors)


# ---------------------------------------------------------------------------
# Coordinator review finding 1: installed-wheel packaging
# ---------------------------------------------------------------------------


def test_installed_wheel_loads_every_schema_and_derives_defaults(tmp_path):
    """A wheel built from this package's own ``pyproject.toml``, installed
    into an isolated venv with no access to this source checkout, must still
    load every registered schema kind and derive the same defaults -- not
    raise `SchemaError` the way the pre-repair ``SCHEMA_DIR`` did (finding 1).
    """
    dist_dir = tmp_path / "dist"
    venv_dir = tmp_path / "venv"
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)

    build = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", str(REPO_ROOT), "--no-deps", "-w", str(dist_dir)],
        capture_output=True, text=True, timeout=300, env=env,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    wheels = list(dist_dir.glob("pathminer-*.whl"))
    assert len(wheels) == 1, f"expected exactly one wheel, found {wheels}"

    venv_make = subprocess.run(
        [sys.executable, "-m", "venv", str(venv_dir)],
        capture_output=True, text=True, timeout=120, env=env,
    )
    assert venv_make.returncode == 0, venv_make.stdout + venv_make.stderr
    venv_python = venv_dir / "bin" / "python"

    install = subprocess.run(
        [str(venv_python), "-m", "pip", "install", "--no-index", "--no-deps", str(wheels[0])],
        capture_output=True, text=True, timeout=120, env=env,
    )
    assert install.returncode == 0, install.stdout + install.stderr

    # Run the check with the current working directory *outside* this source
    # tree, and with no PYTHONPATH pointing back at it, so the only possible
    # 'schema' the installed interpreter can see is the one the wheel shipped.
    outside_cwd = tmp_path / "outside"
    outside_cwd.mkdir()
    check_script = (
        "from pathminer.storage import schema as s\n"
        f"assert {str(REPO_ROOT)!r} not in str(s.SCHEMA_DIR), s.SCHEMA_DIR\n"
        "for kind in s.SCHEMA_FILES:\n"
        "    s.load_schema(kind)\n"
        "defaults = s.net_selection_options_defaults()\n"
        "assert defaults['plating_um'] == 18.0, defaults\n"
        "assert defaults['hole_convention'] == 'bit', defaults\n"
        "print('SCHEMA_DIR=' + str(s.SCHEMA_DIR))\n"
    )
    run = subprocess.run(
        [str(venv_python), "-c", check_script],
        cwd=str(outside_cwd), capture_output=True, text=True, timeout=60, env=env,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "SCHEMA_DIR=" in run.stdout
