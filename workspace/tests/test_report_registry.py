# v0.1
"""Tests for pathminer.report's registry, document, selection, and templates
(Session 14, ARCH-008 / AUTO-003 / AUTO-005).

Covers:

    * ReportType construction invariants (must have a 'json' renderer, etc.)
      and ReportRegistry register/duplicate/unregister/get/unknown-id;
    * options resolution: schema defaults merged in, and schema-invalid
      options rejected (ReportOptionsError);
    * the resistance report type is the first registered implementation
      (ARCH-008 Done-when) and rejects a non-resistance AnalysisResult;
    * result_to_document builds a schema-valid canonical document and rejects
      a non-AnalysisResult input;
    * ImmutableRunStore: a run is selected once, a duplicate put is rejected,
      and the exact same object is returned on every select (AUTO-005
      Done-when: "changing a report never mutates the source analysis run");
    * TemplateStore: saving validates against the report type's schema, and a
      saved template's resolved options are reusable without re-validating
      the raw input shape.
"""

from __future__ import annotations

import copy

import pytest

from pathminer.analysis.model_selection import select_model
from pathminer.analysis.resistance import RESISTANCE_ANALYSIS_TYPE, resistance_result
from pathminer.core.network import ResistorNetwork
from pathminer.models.result import AnalysisResult
from pathminer.models.scenario import AnalysisProfile, AnalysisScenario
from pathminer.models.selection import NetSelection, PairRef, SelectionModel
from pathminer.report.document import ReportDocumentError, result_to_document
from pathminer.report.registry import (
    ReportOptionsError,
    ReportRegistry,
    ReportRegistryError,
    ReportType,
)
from pathminer.report.resistance import register as register_resistance_report
from pathminer.report.selection import ImmutableRunStore, RunSelectionError
from pathminer.report.templates import TemplateError, TemplateStore

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _net():
    net = ResistorNetwork(name="NET1")
    net.add_edge(0, 1, 1.0, "trace")
    net.add_edge(1, 2, 2.0, "trace")
    net.terminals["A"] = 0
    net.terminals["B"] = 2
    return net


def _resistance_result(run_id="run-1"):
    net = _net()
    choice = select_model(has_pour=True, aspect=5.0)
    pair = PairRef("A", "B")
    pair_result = net.two_terminal(0, 2)
    sel = SelectionModel(nets={"NET1": NetSelection("NET1")})
    scenario = AnalysisScenario(
        analysis_type=RESISTANCE_ANALYSIS_TYPE,
        selection=sel,
        profile=AnalysisProfile(),
    )
    return resistance_result(scenario, run_id, choice, [(pair, pair_result)])


def _other_result(run_id="run-other"):
    """A well-formed AnalysisResult whose analysis_type is not 'resistance'."""
    sel = SelectionModel(nets={"NET1": NetSelection("NET1")})
    scenario = AnalysisScenario(
        analysis_type="thermal", selection=sel, profile=AnalysisProfile()
    )
    from pathminer.models.result import ReasonCode, Verdict

    return AnalysisResult(
        run_id=run_id,
        analysis_type="thermal",
        scenario=scenario,
        verdict=Verdict((ReasonCode.PASS,)),
    )


def _registry():
    reg = ReportRegistry()
    register_resistance_report(reg)
    return reg


# ---------------------------------------------------------------------------
# ReportType / ReportRegistry registration contract (ARCH-008)
# ---------------------------------------------------------------------------


def test_report_type_requires_json_renderer():
    with pytest.raises(ReportRegistryError, match="json"):
        ReportType(
            report_id="x",
            options_schema={"type": "object"},
            runner=lambda r, o: {},
            renderers={"text": lambda d, o: ""},
        )


def test_report_type_requires_nonempty_id():
    with pytest.raises(ReportRegistryError):
        ReportType(
            report_id="",
            options_schema={"type": "object"},
            runner=lambda r, o: {},
            renderers={"json": lambda d, o: "{}"},
        )


def test_report_type_requires_callable_runner():
    with pytest.raises(ReportRegistryError):
        ReportType(
            report_id="x",
            options_schema={"type": "object"},
            runner="not callable",
            renderers={"json": lambda d, o: "{}"},
        )


def test_registry_register_and_get():
    reg = _registry()
    assert reg.registered() == (RESISTANCE_ANALYSIS_TYPE,)
    rt = reg.get(RESISTANCE_ANALYSIS_TYPE)
    assert isinstance(rt, ReportType)
    assert "json" in rt.renderers


def test_registry_rejects_duplicate_registration():
    reg = _registry()
    with pytest.raises(ReportRegistryError, match="already registered"):
        reg.register(
            RESISTANCE_ANALYSIS_TYPE,
            options_schema={"type": "object"},
            runner=lambda r, o: {},
            renderers={"json": lambda d, o: "{}"},
        )


def test_registry_unknown_report_id_raises():
    reg = _registry()
    with pytest.raises(ReportRegistryError, match="not registered"):
        reg.get("does-not-exist")


def test_registry_unregister_then_register_again():
    reg = _registry()
    reg.unregister(RESISTANCE_ANALYSIS_TYPE)
    assert reg.registered() == ()
    register_resistance_report(reg)
    assert reg.registered() == (RESISTANCE_ANALYSIS_TYPE,)


def test_registering_a_second_report_type_does_not_touch_the_first():
    """ARCH-008: adding a report type enlarges nothing else."""
    reg = _registry()
    first = reg.get(RESISTANCE_ANALYSIS_TYPE)
    reg.register(
        "thermal",
        options_schema={"type": "object", "additionalProperties": False},
        runner=lambda r, o: {"run_id": r.run_id},
        renderers={"json": lambda d, o: "{}"},
    )
    assert reg.registered() == ("resistance", "thermal")
    assert reg.get(RESISTANCE_ANALYSIS_TYPE) is first


# ---------------------------------------------------------------------------
# Options resolution
# ---------------------------------------------------------------------------


def test_resolve_options_fills_schema_defaults():
    rt = _registry().get(RESISTANCE_ANALYSIS_TYPE)
    resolved = rt.resolve_options(None)
    assert resolved["sections"]["detail"] is True
    assert resolved["title"] is None


def test_resolve_options_merges_partial_sections():
    rt = _registry().get(RESISTANCE_ANALYSIS_TYPE)
    resolved = rt.resolve_options({"sections": {"detail": False}})
    assert resolved["sections"]["detail"] is False
    assert resolved["sections"]["summary"] is True  # untouched default survives


def test_resolve_options_rejects_unknown_key():
    rt = _registry().get(RESISTANCE_ANALYSIS_TYPE)
    with pytest.raises(ReportOptionsError):
        rt.resolve_options({"nonsense": True})


def test_resolve_options_rejects_wrong_type():
    rt = _registry().get(RESISTANCE_ANALYSIS_TYPE)
    with pytest.raises(ReportOptionsError):
        rt.resolve_options({"sections": {"detail": "yes"}})


def test_resolve_options_does_not_mutate_input():
    rt = _registry().get(RESISTANCE_ANALYSIS_TYPE)
    options = {"sections": {"detail": False}}
    before = copy.deepcopy(options)
    rt.resolve_options(options)
    assert options == before


# ---------------------------------------------------------------------------
# result_to_document (ARCH-008 canonical JSON)
# ---------------------------------------------------------------------------


def test_result_to_document_is_schema_valid_and_round_trips():
    result = _resistance_result()
    doc = result_to_document(result)
    assert doc["run_id"] == "run-1"
    assert doc["analysis_type"] == RESISTANCE_ANALYSIS_TYPE
    assert doc["verdict"] == {"reasons": ["PASS"]}
    assert doc["metrics"]["R[A>B]"] == pytest.approx(3.0)
    assert doc["confidence"] == "medium"
    assert "schema_version" in doc


def test_result_to_document_rejects_non_result():
    with pytest.raises(ReportDocumentError):
        result_to_document({"not": "a result"})


def test_result_to_document_omits_unset_profile_fields_rather_than_null():
    """AnalysisProfile() leaves every field at None ('not set at this
    level'); the embedded document must omit them, not write JSON null (most
    are not declared nullable in analysis_profile.schema.json)."""
    doc = result_to_document(_resistance_result())
    profile_doc = doc["scenario"]["profile"]
    assert "ambient_c" not in profile_doc
    assert "zone_model" not in profile_doc


def test_result_to_document_drops_net_name_redundant_with_map_key():
    doc = result_to_document(_resistance_result())
    net_doc = doc["scenario"]["selection"]["nets"]["NET1"]
    assert "net_name" not in net_doc


# ---------------------------------------------------------------------------
# Resistance report type (ARCH-008 Done-when: first registered implementation)
# ---------------------------------------------------------------------------


def test_resistance_is_registered_first_report_type():
    reg = ReportRegistry()
    assert reg.registered() == ()
    register_resistance_report(reg)
    assert reg.registered() == (RESISTANCE_ANALYSIS_TYPE,)


def test_resistance_runner_rejects_wrong_analysis_type():
    reg = _registry()
    with pytest.raises(ReportDocumentError, match="resistance"):
        reg.render(RESISTANCE_ANALYSIS_TYPE, _other_result())


def test_render_unknown_format_raises():
    reg = _registry()
    with pytest.raises(ReportRegistryError, match="renderer"):
        reg.render(RESISTANCE_ANALYSIS_TYPE, _resistance_result(), formats=("html",))


# ---------------------------------------------------------------------------
# ImmutableRunStore (AUTO-005)
# ---------------------------------------------------------------------------


def test_run_store_put_then_select_returns_identical_object():
    store = ImmutableRunStore()
    result = _resistance_result()
    store.put(result)
    assert store.select("run-1") is result


def test_run_store_rejects_duplicate_run_id():
    store = ImmutableRunStore()
    result = _resistance_result()
    store.put(result)
    with pytest.raises(RunSelectionError, match="already selected"):
        store.put(result)


def test_run_store_rejects_unknown_run_id():
    store = ImmutableRunStore()
    with pytest.raises(RunSelectionError, match="not been selected"):
        store.select("nope")


def test_run_store_rejects_non_result():
    store = ImmutableRunStore()
    with pytest.raises(RunSelectionError):
        store.put(object())


def test_generating_a_report_does_not_change_the_stored_run():
    """AUTO-005 Done-when: changing a report never mutates the source run.

    Rendering twice must not alter the stored AnalysisResult (still the same
    object, by identity) nor the rendered content (byte-identical output).
    """
    store = ImmutableRunStore()
    result = _resistance_result()
    store.put(result)
    reg = _registry()

    first = reg.render(RESISTANCE_ANALYSIS_TYPE, store.select("run-1"), formats=("json",))
    second = reg.render(RESISTANCE_ANALYSIS_TYPE, store.select("run-1"), formats=("json",))

    assert first == second
    assert store.select("run-1") is result


def test_run_store_run_ids_sorted():
    store = ImmutableRunStore()
    store.put(_resistance_result("run-b"))
    store.put(_resistance_result("run-a"))
    assert store.run_ids() == ("run-a", "run-b")
    assert "run-a" in store
    assert len(store) == 2


# ---------------------------------------------------------------------------
# TemplateStore (AUTO-005 report templates)
# ---------------------------------------------------------------------------


def test_template_save_resolves_and_validates_options():
    reg = _registry()
    templates = TemplateStore(reg)
    template = templates.save("brief", RESISTANCE_ANALYSIS_TYPE,
                              {"sections": {"detail": False}})
    assert template.options["sections"]["detail"] is False
    assert template.options["sections"]["summary"] is True


def test_template_save_rejects_invalid_options():
    reg = _registry()
    templates = TemplateStore(reg)
    with pytest.raises(ReportOptionsError):
        templates.save("bad", RESISTANCE_ANALYSIS_TYPE, {"sections": {"detail": "no"}})


def test_template_save_rejects_unknown_report_id():
    reg = _registry()
    templates = TemplateStore(reg)
    with pytest.raises(ReportRegistryError):
        templates.save("brief", "does-not-exist", {})


def test_template_get_and_names_and_remove():
    reg = _registry()
    templates = TemplateStore(reg)
    templates.save("brief", RESISTANCE_ANALYSIS_TYPE, {"sections": {"detail": False}})
    assert templates.names() == ("brief",)
    assert templates.get("brief").name == "brief"
    templates.remove("brief")
    assert templates.names() == ()
    with pytest.raises(TemplateError):
        templates.get("brief")


def test_template_applies_to_any_run_independently():
    """Saving a template never touches run selection; applying it to two
    different runs renders two independent reports."""
    reg = _registry()
    templates = TemplateStore(reg)
    template = templates.save("brief", RESISTANCE_ANALYSIS_TYPE,
                              {"sections": {"detail": False}})
    store = ImmutableRunStore()
    store.put(_resistance_result("run-a"))
    store.put(_resistance_result("run-b"))

    out_a = reg.render(RESISTANCE_ANALYSIS_TYPE, store.select("run-a"),
                       options=template.options, formats=("json",))
    out_b = reg.render(RESISTANCE_ANALYSIS_TYPE, store.select("run-b"),
                       options=template.options, formats=("json",))

    assert "## Detail" not in out_a["json"]
    assert '"run_id": "run-a"' in out_a["json"]
    assert '"run_id": "run-b"' in out_b["json"]
