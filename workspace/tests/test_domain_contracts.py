# v0.3
"""Contract tests for the shared domain state (ARCH-005, Session 09).

Covers the seven contracts defined in ``pathminer.models``:
``ProjectContext``, ``SelectionModel``, ``AnalysisProfile``,
``AnalysisScenario``, ``AnalysisResult``, ``Verdict``, and ``JobState``.

The tests exercise positive construction, boundary conditions, invariant
failures, and two regression guards specific to this session's promises:

- these contracts are *serialization-neutral* — none of the five modules may
  import a serialization / file-I/O library (that binding is Session 10);
- these contracts are *immutable* value objects — a frozen dataclass instance
  rejects attribute assignment, so tabs can share one without aliasing.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import json
import math
import pickle
from pathlib import Path

import pytest

from pathminer.models.job import (
    ALLOWED_TRANSITIONS,
    JobError,
    JobState,
    JobStatus,
)
from pathminer.models.project import ProjectContext, ProjectContextError
from pathminer.models.result import (
    AnalysisResult,
    Confidence,
    EffectiveInput,
    ReasonCode,
    ResultError,
    SolverReport,
    Verdict,
)
from pathminer.models.scenario import (
    AnalysisProfile,
    AnalysisScenario,
    EffectiveValue,
    FabricationSettings,
    HoleConvention,
    LengthConvention,
    OverrideLevel,
    ReportSections,
    ScenarioError,
)
from pathminer.models.selection import (
    FrozenMap,
    NetSelection,
    OperatingOverride,
    PairRef,
    PairRule,
    SelectionError,
    SelectionModel,
    ZoneModel,
    freeze,
)


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

WORKSPACE = Path(__file__).parent.parent
MODELS_DIR = WORKSPACE / "pathminer" / "models"
CANONICAL_SELECTION = (
    WORKSPACE / "ai_reference" / "kicad_project_example" / "net_selection_PACK.json"
)
CONTRACT_MODULES = ("project", "selection", "scenario", "result", "job")


def _minimal_scenario() -> AnalysisScenario:
    return AnalysisScenario(
        analysis_type="resistance",
        selection=SelectionModel(select=("PWR",)),
    )


def _pass_result(run_id: str = "run-1") -> AnalysisResult:
    return AnalysisResult(
        run_id=run_id,
        analysis_type="resistance",
        scenario=_minimal_scenario(),
        verdict=Verdict((ReasonCode.PASS,)),
    )


# ---------------------------------------------------------------------------
# PairRef
# ---------------------------------------------------------------------------


def test_pairref_parse_and_str_roundtrip() -> None:
    ref = PairRef.parse("Z1.SDA>Z2.SDA")
    assert ref == PairRef("Z1.SDA", "Z2.SDA")
    assert str(ref) == "Z1.SDA>Z2.SDA"


def test_pairref_parse_strips_whitespace() -> None:
    assert PairRef.parse(" U9.5 > U10.5 ") == PairRef("U9.5", "U10.5")


@pytest.mark.parametrize("bad", ["", "A>B>C", "AB", "A>", ">B", "A>>B"])
def test_pairref_parse_rejects_malformed(bad: str) -> None:
    with pytest.raises(SelectionError):
        PairRef.parse(bad)


def test_pairref_rejects_separator_in_name() -> None:
    with pytest.raises(SelectionError):
        PairRef("A>x", "B")


# ---------------------------------------------------------------------------
# NetSelection / SelectionModel
# ---------------------------------------------------------------------------


def test_net_selection_default_rule_is_inherited() -> None:
    # v0.13: a net entry without "pairs" inherits options.pairs.
    ns = NetSelection(net_name="GND")
    assert ns.pairs is None
    assert ns.source == ""
    assert ns.explicit_pairs == ()
    assert ns.pair_overrides == {}


def test_net_selection_from_source_without_source_is_representable() -> None:
    # Schema-valid, and v0.13 falls back to the net's first terminal.
    ok = NetSelection(net_name="PWR", pairs=PairRule.FROM_SOURCE, source="U1.1")
    assert ok.source == "U1.1"
    bare = NetSelection(net_name="PWR", pairs=PairRule.FROM_SOURCE)
    assert bare.source == ""


def test_net_selection_explicit_with_empty_list_is_representable() -> None:
    ok = NetSelection(
        net_name="PWR",
        pairs=PairRule.EXPLICIT,
        explicit_pairs=(PairRef("A.1", "B.1"),),
    )
    assert len(ok.explicit_pairs) == 1
    # Schema-valid; v0.13 selects no pairs.
    assert NetSelection(net_name="PWR", pairs=PairRule.EXPLICIT).explicit_pairs == ()


def test_net_selection_retains_fields_unused_by_its_rule() -> None:
    # The schema allows source/explicit_pairs alongside any rule; v0.13
    # ignores them for other rules. Lossless import keeps them.
    ns = NetSelection(net_name="PWR", pairs=PairRule.ALL, source="U1.1",
                      explicit_pairs=[PairRef("A.1", "B.1")])
    assert ns.source == "U1.1"
    assert ns.explicit_pairs == (PairRef("A.1", "B.1"),)


def test_net_selection_rejects_unknown_rule_token() -> None:
    assert NetSelection(net_name="P", pairs="first-two").pairs is PairRule.FIRST_TWO
    with pytest.raises(SelectionError, match="pairs must be one of"):
        NetSelection(net_name="P", pairs="every")


def test_selection_model_rule_for_uses_override_then_default() -> None:
    sel = SelectionModel(
        select=("*",),
        ignore=("GND",),
        nets={"PWR": NetSelection(net_name="PWR", pairs=PairRule.FIRST_TWO)},
    )
    assert sel.rule_for("PWR") is PairRule.FIRST_TWO
    # net with no override falls back to the supplied profile default
    assert sel.rule_for("VBUS", default=PairRule.FROM_SOURCE) is PairRule.FROM_SOURCE
    # and to ALL when no default is supplied
    assert sel.rule_for("VBUS") is PairRule.ALL


def test_selection_model_key_must_match_net_name() -> None:
    with pytest.raises(SelectionError, match="map key and the NetSelection"):
        SelectionModel(nets={"PWR": NetSelection(net_name="GND")})


def test_selection_model_rejects_blank_pattern() -> None:
    with pytest.raises(SelectionError, match="non-empty net-name globs"):
        SelectionModel(select=("PWR", "  "))


def test_selection_pair_rule_values_match_schema_tokens() -> None:
    # These tokens are the persisted contract with the draft-07 schema.
    assert {r.value for r in PairRule} == {
        "all",
        "from-source",
        "first-two",
        "explicit",
    }


# ---------------------------------------------------------------------------
# ProjectContext
# ---------------------------------------------------------------------------


def test_project_context_minimal_is_board_only() -> None:
    ctx = ProjectContext(board_path="/boards/demo.kicad_pcb")
    assert ctx.has_project_storage is False
    assert ctx.project_dir is None


def test_project_context_with_storage() -> None:
    ctx = ProjectContext(
        board_path="demo.kicad_pcb",
        project_dir="/boards/.pathminer",
        board_name="Demo",
        tool_version="0.13",
    )
    assert ctx.has_project_storage is True


def test_project_context_requires_board_path() -> None:
    with pytest.raises(ProjectContextError, match="board_path"):
        ProjectContext(board_path="   ")


def test_project_context_rejects_blank_project_dir() -> None:
    with pytest.raises(ProjectContextError, match="project_dir"):
        ProjectContext(board_path="b.kicad_pcb", project_dir="")


# ---------------------------------------------------------------------------
# AnalysisProfile / AnalysisScenario / override provenance
# ---------------------------------------------------------------------------


def test_override_level_priority_order() -> None:
    # A higher precedence level wins via max(); the spec order must hold.
    order = [
        OverrideLevel.SCHEMA_DEFAULT,
        OverrideLevel.PROJECT_DEFAULT,
        OverrideLevel.PROFILE,
        OverrideLevel.NET_OVERRIDE,
        OverrideLevel.PAIR_OVERRIDE,
        OverrideLevel.RUN_OVERRIDE,
    ]
    assert sorted(order) == order
    assert max(OverrideLevel.PROFILE, OverrideLevel.RUN_OVERRIDE) is (
        OverrideLevel.RUN_OVERRIDE
    )


def test_effective_value_tags_source() -> None:
    ev = EffectiveValue(value=1.5, source=OverrideLevel.PROFILE)
    assert ev.value == 1.5
    assert ev.source is OverrideLevel.PROFILE


def test_effective_value_requires_override_level() -> None:
    with pytest.raises(ScenarioError):
        EffectiveValue(value=1.0, source="profile")  # type: ignore[arg-type]


def test_analysis_profile_defaults_all_optional() -> None:
    prof = AnalysisProfile()
    assert prof.fabrication_ref is None
    assert prof.thresholds == {}


def test_analysis_profile_validates_ranges() -> None:
    with pytest.raises(ScenarioError, match="current_a"):
        AnalysisProfile(current_a=-1.0)
    with pytest.raises(ScenarioError, match="mesh_pitch_mm"):
        AnalysisProfile(mesh_pitch_mm=0.0)
    with pytest.raises(ScenarioError, match="ambient_c"):
        AnalysisProfile(ambient_c=-300.0)
    # boundaries are inclusive/exclusive exactly as the schema states
    assert AnalysisProfile(ambient_c=-273.15).ambient_c == -273.15
    assert AnalysisProfile(current_a=0.0).current_a == 0.0


def test_analysis_scenario_minimal() -> None:
    sc = _minimal_scenario()
    assert sc.analysis_type == "resistance"
    assert isinstance(sc.profile, AnalysisProfile)
    assert sc.overrides == {}


def test_analysis_scenario_rejects_bad_members() -> None:
    with pytest.raises(ScenarioError, match="analysis_type"):
        AnalysisScenario(analysis_type=" ", selection=SelectionModel())
    with pytest.raises(ScenarioError, match="selection must be"):
        AnalysisScenario(analysis_type="r", selection=object())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Verdict
# ---------------------------------------------------------------------------


def test_verdict_pass_is_exclusive_and_passed() -> None:
    v = Verdict((ReasonCode.PASS,))
    assert v.passed is True
    assert v.primary is ReasonCode.PASS
    with pytest.raises(ResultError, match="PASS is exclusive"):
        Verdict((ReasonCode.PASS, ReasonCode.FAIL_VOLTAGE))


def test_verdict_multi_reason_cause_first() -> None:
    v = Verdict((ReasonCode.FAIL_SOURCE_LIMIT, ReasonCode.FAIL_VOLTAGE))
    assert v.passed is False
    assert v.primary is ReasonCode.FAIL_SOURCE_LIMIT
    assert list(v.reasons) == [
        ReasonCode.FAIL_SOURCE_LIMIT,
        ReasonCode.FAIL_VOLTAGE,
    ]


def test_verdict_requires_at_least_one_reason() -> None:
    with pytest.raises(ResultError, match="at least one reason"):
        Verdict(())


def test_reason_code_values_match_spec() -> None:
    assert {r.value for r in ReasonCode} >= {
        "PASS",
        "FAIL_SOURCE_LIMIT",
        "FAIL_VOLTAGE",
        "FAIL_NO_STEADY_STATE",
        "ERROR_INCOMPLETE",
    }


# ---------------------------------------------------------------------------
# SolverReport / AnalysisResult
# ---------------------------------------------------------------------------


def test_analysis_result_minimal_pass() -> None:
    r = _pass_result()
    assert r.confidence is Confidence.LOW
    assert r.metrics == {}
    assert r.verdict.passed is True
    assert r.solver is None


def test_analysis_result_full() -> None:
    r = AnalysisResult(
        run_id="run-42",
        analysis_type="resistance",
        scenario=_minimal_scenario(),
        verdict=Verdict((ReasonCode.FAIL_VOLTAGE,)),
        metrics={"r_path_ohm": 0.012},
        voltage_margin_pct=-5.0,
        delivered_pct=88.0,
        representative_ohms=0.012,
        network_equivalent_ohms=0.011,
        breakdown=({"edge": "trace", "ohm": 0.01},),
        maps={"current_density": "maps/j.npy"},
        warnings=("low aspect ratio",),
        confidence=Confidence.MEDIUM,
        solver=SolverReport(backend="cg", node_count=10, edge_count=12,
                            converged=True, runtime_s=0.4),
        input_hash="abc",
        tool_version="0.13",
        schema_version="1",
    )
    assert r.confidence is Confidence.MEDIUM
    assert r.solver is not None and r.solver.backend == "cg"
    assert r.voltage_margin_pct == -5.0


def test_analysis_result_rejects_bad_members() -> None:
    sc = _minimal_scenario()
    with pytest.raises(ResultError, match="run_id"):
        AnalysisResult(run_id="", analysis_type="resistance", scenario=sc,
                       verdict=Verdict((ReasonCode.PASS,)))
    with pytest.raises(ResultError, match="verdict must be"):
        AnalysisResult(run_id="x", analysis_type="resistance", scenario=sc,
                       verdict=object())  # type: ignore[arg-type]
    with pytest.raises(ResultError, match="scenario must be"):
        AnalysisResult(run_id="x", analysis_type="resistance", scenario=object(),  # type: ignore[arg-type]
                       verdict=Verdict((ReasonCode.PASS,)))


def test_solver_report_rejects_negatives() -> None:
    with pytest.raises(ResultError, match="node_count"):
        SolverReport(node_count=-1)
    with pytest.raises(ResultError, match="runtime_s"):
        SolverReport(runtime_s=-0.1)


# ---------------------------------------------------------------------------
# JobState
# ---------------------------------------------------------------------------


def test_job_state_defaults_pending() -> None:
    job = JobState(job_id="j1", scenario=_minimal_scenario())
    assert job.status is JobStatus.PENDING
    assert job.progress == 0.0
    assert job.is_terminal is False


def test_job_state_progress_bounds() -> None:
    JobState(job_id="j1", scenario=_minimal_scenario(), progress=0.0)
    JobState(job_id="j1", scenario=_minimal_scenario(),
             status=JobStatus.RUNNING, progress=1.0)
    with pytest.raises(JobError, match="progress"):
        JobState(job_id="j1", scenario=_minimal_scenario(), progress=1.5)
    with pytest.raises(JobError, match="progress"):
        JobState(job_id="j1", scenario=_minimal_scenario(), progress=-0.1)


def test_job_state_succeeded_requires_result() -> None:
    with pytest.raises(JobError, match="SUCCEEDED job must carry a result"):
        JobState(job_id="j1", scenario=_minimal_scenario(),
                 status=JobStatus.SUCCEEDED)
    ok = JobState(job_id="j1", scenario=_minimal_scenario(),
                  status=JobStatus.SUCCEEDED, progress=1.0, result=_pass_result())
    assert ok.result is not None


def test_job_state_failed_requires_error_and_no_result() -> None:
    with pytest.raises(JobError, match="FAILED job must carry an error"):
        JobState(job_id="j1", scenario=_minimal_scenario(),
                 status=JobStatus.FAILED)
    with pytest.raises(JobError, match="FAILED job must not carry a result"):
        JobState(job_id="j1", scenario=_minimal_scenario(),
                 status=JobStatus.FAILED, error="boom", result=_pass_result())


def test_job_state_non_terminal_carries_no_result() -> None:
    with pytest.raises(JobError, match="must not carry a result"):
        JobState(job_id="j1", scenario=_minimal_scenario(),
                 status=JobStatus.RUNNING, result=_pass_result())


def test_job_state_advance_lifecycle() -> None:
    job = JobState(job_id="j1", scenario=_minimal_scenario())
    running = job.advance(JobStatus.RUNNING, progress=0.5, message="solving")
    assert running.status is JobStatus.RUNNING
    assert running.progress == 0.5
    assert running.message == "solving"
    # original snapshot is untouched (immutability)
    assert job.status is JobStatus.PENDING

    done = running.advance(JobStatus.SUCCEEDED, result=_pass_result())
    assert done.status is JobStatus.SUCCEEDED
    assert done.progress == 1.0  # implied full progress
    assert done.is_terminal is True


def test_job_state_advance_from_terminal_fails() -> None:
    done = JobState(job_id="j1", scenario=_minimal_scenario(),
                    status=JobStatus.CANCELLED)
    with pytest.raises(JobError, match="terminal job"):
        done.advance(JobStatus.RUNNING)


def test_job_status_is_terminal() -> None:
    assert JobStatus.PENDING.is_terminal is False
    assert JobStatus.RUNNING.is_terminal is False
    assert JobStatus.SUCCEEDED.is_terminal is True
    assert JobStatus.FAILED.is_terminal is True
    assert JobStatus.CANCELLED.is_terminal is True


# ---------------------------------------------------------------------------
# Regression guards for this session's contract promises
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("module", CONTRACT_MODULES)
def test_contracts_are_serialization_neutral(module: str) -> None:
    """No domain-contract module may import a serialization / file-I/O library.

    These objects are the in-memory currency; binding them to JSON/schema is
    Session 10's job. This guards that promise at the AST level so a future
    edit that reaches for ``json`` here is caught.
    """
    forbidden = {
        "json", "csv", "pickle", "yaml", "toml", "tomllib", "tomli",
        "sqlite3", "shelve", "dbm", "configparser", "pathlib", "io", "os",
    }
    src = (MODELS_DIR / f"{module}.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    leaked = imported & forbidden
    assert not leaked, f"{module}.py imports serialization/IO module(s): {leaked}"


@pytest.mark.parametrize(
    "obj",
    [
        ProjectContext(board_path="b.kicad_pcb"),
        SelectionModel(),
        NetSelection(net_name="PWR"),
        PairRef("A.1", "B.1"),
        AnalysisProfile(),
        _minimal_scenario(),
        EffectiveValue(1.0, OverrideLevel.PROFILE),
        Verdict((ReasonCode.PASS,)),
        SolverReport(),
        _pass_result(),
        JobState(job_id="j1", scenario=_minimal_scenario()),
    ],
)
def test_contracts_are_immutable(obj: object) -> None:
    """Every contract is a frozen dataclass — attribute assignment is rejected,
    so tabs can share one instance without one mutating another's view."""
    assert dataclasses.is_dataclass(obj)
    field_names = [f.name for f in dataclasses.fields(obj)]
    assert field_names, "contract has no fields"
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(obj, field_names[0], None)


# ---------------------------------------------------------------------------
# Review repair (coordinator CHANGES REQUESTED on 0e4a1ba) — regression tests
# ---------------------------------------------------------------------------

# --- 1. Genuine immutability: caller aliases and published-object mutation ---


def test_selection_sequences_copied_from_caller_list() -> None:
    patterns = ["PWR", "VBUS"]
    sel = SelectionModel(select=patterns, ignore=["GND"])
    patterns.append("LEAK")
    assert sel.select == ("PWR", "VBUS")
    assert isinstance(sel.select, tuple) and isinstance(sel.ignore, tuple)


@pytest.mark.parametrize("bad", ["PWR", {"PWR"}, {"PWR": 1}, 5])
def test_selection_sequences_reject_invalid_containers(bad: object) -> None:
    with pytest.raises(SelectionError, match="must be a list or tuple"):
        SelectionModel(select=bad)  # type: ignore[arg-type]


def test_selection_nets_copied_and_read_only() -> None:
    nets = {"PWR": NetSelection(net_name="PWR")}
    sel = SelectionModel(nets=nets)
    nets["GND"] = NetSelection(net_name="GND")
    assert list(sel.nets) == ["PWR"]
    with pytest.raises(TypeError):
        sel.nets["GND"] = NetSelection(net_name="GND")  # type: ignore[index]
    assert not hasattr(sel.nets, "update")


def test_pair_overrides_copied_and_read_only() -> None:
    overrides = {"A.1>B.1": OperatingOverride(current_a=2.0)}
    ns = NetSelection(net_name="PWR", pair_overrides=overrides)
    overrides["A.1>C.1"] = OperatingOverride(current_a=9.0)
    assert list(ns.pair_overrides) == ["A.1>B.1"]
    with pytest.raises(TypeError):
        ns.pair_overrides["X>Y"] = OperatingOverride()  # type: ignore[index]


def test_explicit_pairs_list_normalized_to_tuple() -> None:
    pairs = [PairRef("A.1", "B.1")]
    ns = NetSelection(net_name="P", pairs=PairRule.EXPLICIT, explicit_pairs=pairs)
    pairs.append(PairRef("A.1", "C.1"))
    assert ns.explicit_pairs == (PairRef("A.1", "B.1"),)


def test_profile_thresholds_copied_and_read_only() -> None:
    thresholds = {"imbalance_pct": 10.0}
    prof = AnalysisProfile(thresholds=thresholds)
    thresholds["imbalance_pct"] = 99.0
    assert prof.thresholds["imbalance_pct"] == 10.0
    with pytest.raises(TypeError):
        prof.thresholds["imbalance_pct"] = 1.0  # type: ignore[index]


def test_scenario_overrides_deep_frozen() -> None:
    nested = {"window": [1.0, 2.0], "meta": {"k": [3]}}
    sc = AnalysisScenario(analysis_type="r", selection=SelectionModel(),
                          overrides=nested)
    nested["window"].append(9.0)
    nested["meta"]["k"].append(4)
    nested["new"] = 1
    assert sc.overrides["window"] == (1.0, 2.0)
    assert sc.overrides["meta"]["k"] == (3,)
    assert "new" not in sc.overrides
    with pytest.raises(TypeError):
        sc.overrides["meta"]["k2"] = 0  # type: ignore[index]


def test_effective_value_value_deep_frozen() -> None:
    payload = {"pins": ["U1.1", "U1.2"]}
    ev = EffectiveValue(payload, OverrideLevel.PAIR_OVERRIDE)
    payload["pins"].append("U1.3")
    assert ev.value["pins"] == ("U1.1", "U1.2")
    lst = [1, 2]
    assert EffectiveValue(lst, OverrideLevel.PROFILE).value == (1, 2)
    with pytest.raises(TypeError):
        ev.value["pins"] = ()  # type: ignore[index]


def test_result_breakdown_maps_metrics_deep_frozen() -> None:
    row = {"edge": "trace", "segments": [0.1, 0.2]}
    breakdown = [row]
    maps = {"current_density": {"ref": "maps/j.npy", "shape": [10, 10]}}
    metrics = {"r_path_ohm": 0.012}
    r = AnalysisResult(
        run_id="r", analysis_type="resistance", scenario=_minimal_scenario(),
        verdict=Verdict((ReasonCode.PASS,)), metrics=metrics,
        breakdown=breakdown, maps=maps,
    )
    row["segments"].append(9.9)
    row["edge"] = "via"
    breakdown.append({"edge": "leak"})
    maps["current_density"]["shape"].append(1)
    metrics["r_path_ohm"] = 99.0
    assert r.breakdown == ({"edge": "trace", "segments": (0.1, 0.2)},)
    assert r.maps["current_density"]["shape"] == (10, 10)
    assert r.metrics == {"r_path_ohm": 0.012}
    with pytest.raises(TypeError):
        r.breakdown[0]["edge"] = "via"  # type: ignore[index]
    with pytest.raises(TypeError):
        r.maps["current_density"]["ref"] = "x"  # type: ignore[index]
    with pytest.raises(TypeError):
        r.metrics["r_path_ohm"] = 0.0  # type: ignore[index]


@dataclasses.dataclass
class _MutableThing:
    x: int = 0


@pytest.mark.parametrize("bad", [bytearray(b"x"), object(), _MutableThing()])
def test_unsupported_nested_values_rejected(bad: object) -> None:
    with pytest.raises(ScenarioError, match="unsupported type"):
        AnalysisScenario(analysis_type="r", selection=SelectionModel(),
                         overrides={"x": bad})
    with pytest.raises(ResultError, match="unsupported type"):
        AnalysisResult(run_id="r", analysis_type="resistance",
                       scenario=_minimal_scenario(),
                       verdict=Verdict((ReasonCode.PASS,)), maps={"m": [bad]})


def test_non_string_mapping_keys_rejected() -> None:
    with pytest.raises(ScenarioError, match="keys must be strings"):
        AnalysisScenario(analysis_type="r", selection=SelectionModel(),
                         overrides={1: "x"})  # type: ignore[dict-item]


def test_frozen_map_value_semantics() -> None:
    fm = FrozenMap({"a": 1, "b": (2,)})
    assert fm == {"a": 1, "b": (2,)}
    assert hash(fm) == hash(FrozenMap({"b": (2,), "a": 1}))
    assert pickle.loads(pickle.dumps(fm)) == fm
    assert copy.deepcopy(fm) == fm
    with pytest.raises(AttributeError):
        fm._data = {}  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Deep-freeze bypass regressions (Session 09 repair round 2)
#
# Two prior bypasses let a mutable object survive inside a published contract:
#   (1) FrozenMap kept a caller-owned list/dict nested in a supplied value;
#   (2) freeze() admitted any frozen=True dataclass, even one holding a list.
# These lock both doors shut and pin the preserved equality/hashability.
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _FrozenButMutable:
    """A ``frozen=True`` dataclass whose field is still a mutable list — frozen
    attribute binding does not make it deeply immutable."""

    items: list = dataclasses.field(default_factory=list)


@dataclasses.dataclass(frozen=True)
class _FrozenImmutable:
    """A ``frozen=True`` dataclass with only immutable fields — a legitimately
    deep-immutable payload."""

    label: str = "x"
    values: tuple = ()


def test_frozen_map_deep_freezes_caller_owned_values() -> None:
    # Regression (1): a caller-owned list/dict nested in a value supplied to a
    # FrozenMap must be normalized/frozen, never aliased.
    owned_list = [1, 2]
    owned_dict = {"k": ["x"]}
    fm = FrozenMap({"seq": owned_list, "map": owned_dict})
    owned_list.append(3)
    owned_dict["k"].append("y")
    owned_dict["new"] = 1
    assert fm["seq"] == (1, 2)
    assert isinstance(fm["map"], FrozenMap)
    assert fm["map"] == {"k": ("x",)}
    with pytest.raises(TypeError):
        fm["seq"][0] = 9  # frozen tuple  # type: ignore[index]
    with pytest.raises(TypeError):
        fm["map"]["k2"] = 0  # frozen map  # type: ignore[index]


def test_frozen_map_rejects_unsupported_nested_value() -> None:
    with pytest.raises(SelectionError, match="unsupported type"):
        FrozenMap({"bad": object()})


def test_no_mutation_through_public_nested_values_after_construction() -> None:
    # Regression (2): once a contract is built, nothing reachable through its
    # public read path is mutable.
    scen = AnalysisScenario(analysis_type="r", selection=SelectionModel(),
                            overrides={"grid": {"pts": [1, 2]}})
    assert scen.overrides["grid"]["pts"] == (1, 2)
    with pytest.raises(TypeError):
        scen.overrides["new"] = 1  # type: ignore[index]
    with pytest.raises(TypeError):
        scen.overrides["grid"]["new"] = 1  # type: ignore[index]
    with pytest.raises(TypeError):
        scen.overrides["grid"]["pts"][0] = 9  # type: ignore[index]


def test_frozen_dataclass_with_mutable_field_rejected_by_effective_value() -> None:
    # Regression (3): a frozen dataclass hiding a mutable list/dict must not be
    # accepted as an EffectiveValue payload (or by freeze directly).
    bad = _FrozenButMutable(items=[1, 2])
    with pytest.raises(ScenarioError, match="mutable field"):
        EffectiveValue(bad, OverrideLevel.PROFILE)
    with pytest.raises(SelectionError, match="mutable field"):
        freeze(bad)
    nested_bad = _FrozenImmutable(label="p", values=(_FrozenButMutable([1]),))
    with pytest.raises(SelectionError, match="mutable field"):
        freeze(nested_bad)


def test_frozen_dataclass_all_immutable_accepted_as_is() -> None:
    good = _FrozenImmutable(label="p", values=(1, 2))
    ev = EffectiveValue(good, OverrideLevel.PROFILE)
    assert ev.value is good  # accepted unchanged — no normalization needed
    assert freeze(good) is good


def test_accepted_values_preserve_equality_and_hashability() -> None:
    # Regression (4): accepted payloads keep documented equality/hashability.
    good = _FrozenImmutable(label="p", values=(1, 2))
    assert freeze(good) == good
    assert hash(freeze(good)) == hash(good)

    pr = PairRef("U1.1", "U2.2")
    assert freeze(pr) is pr
    assert hash(freeze(pr)) == hash(pr)

    fm = freeze({"a": 1, "b": [2, 3]})
    assert fm == {"a": 1, "b": (2, 3)}
    assert hash(fm) == hash(FrozenMap({"a": 1, "b": (2, 3)}))

    ov = OperatingOverride(current_a=1.0)
    assert ov == OperatingOverride(current_a=1.0)
    assert hash(ov) == hash(OperatingOverride(current_a=1.0))


def test_contracts_with_containers_are_hashable_values() -> None:
    sel = SelectionModel(select=["PWR"], nets={"PWR": NetSelection(
        net_name="PWR", pair_overrides={"A>B": OperatingOverride(current_a=1.0)})})
    r = AnalysisResult(
        run_id="r", analysis_type="resistance",
        scenario=AnalysisScenario(analysis_type="resistance", selection=sel,
                                  overrides={"k": [1]}),
        verdict=Verdict([ReasonCode.PASS]), breakdown=[{"a": 1}],
    )
    assert hash(r) == hash(copy.deepcopy(r))


@pytest.mark.parametrize(
    "obj",
    [
        OperatingOverride(),
        FabricationSettings(),
        ReportSections(),
        EffectiveInput("current_a", EffectiveValue(1.0, OverrideLevel.PROFILE)),
    ],
)
def test_new_contracts_are_frozen(obj: object) -> None:
    name = dataclasses.fields(obj)[0].name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(obj, name, None)


# --- 2. Selection semantics and the canonical v0.13 file ---


def test_rule_for_inherits_profile_default_when_net_rule_absent() -> None:
    sel = SelectionModel(nets={"PWR": NetSelection(
        net_name="PWR", pair_overrides={"A>B": OperatingOverride(current_a=2.0)})})
    assert sel.rule_for("PWR", default=PairRule.FIRST_TWO) is PairRule.FIRST_TWO


def test_override_lookup_matches_v013_forward_then_reverse() -> None:
    fwd = OperatingOverride(voltage_v=5.0)
    rev = OperatingOverride(current_a=3.0)
    ns = NetSelection(net_name="N", pair_overrides={"A>B": fwd, "C>A": rev})
    assert ns.override_for(PairRef("A", "B")) is fwd
    # v0.13 V16: an override keyed B>A applies to the A>B pair.
    assert ns.override_for(PairRef("A", "C")) is rev
    assert ns.override_for(PairRef("A", "D")) is None
    # empty forward entry falls through to the reverse one (v0.13 `or`)
    ns2 = NetSelection(net_name="N", pair_overrides={
        "A>B": OperatingOverride(), "B>A": rev})
    assert ns2.override_for(PairRef("A", "B")) is rev
    sel = SelectionModel(nets={"N": ns})
    assert sel.override_for("N", PairRef("B", "A")) is fwd
    assert sel.override_for("OTHER", PairRef("A", "B")) is None


def test_operating_override_reports_overridden_keys() -> None:
    po = OperatingOverride(voltage_v=8.0, current_a=8.0,
                           zone_model="mesh", mesh_pitch_mm=0.125)
    assert po.zone_model is ZoneModel.MESH
    assert po.overridden == ("current_a", "mesh_pitch_mm", "voltage_v",
                             "zone_model")
    assert OperatingOverride().is_empty
    # an explicit 0 A is an override, not "absent"
    assert OperatingOverride(current_a=0.0).overridden == ("current_a",)
    # voltage may be negative (schema places no bound on it)
    assert OperatingOverride(voltage_v=-1.0).voltage_v == -1.0
    with pytest.raises(SelectionError, match="zone_model"):
        OperatingOverride(zone_model="wishful")


def test_default_pair_rule_cannot_be_explicit() -> None:
    assert AnalysisProfile(default_pair_rule="from-source").default_pair_rule \
        is PairRule.FROM_SOURCE
    with pytest.raises(ScenarioError, match="explicit"):
        AnalysisProfile(default_pair_rule=PairRule.EXPLICIT)


def test_fabrication_and_report_enums_and_types() -> None:
    fab = FabricationSettings(plating_um=18.0, hole_convention="finished",
                              length_convention="outer", outer_plating_adds=False)
    assert fab.hole_convention is HoleConvention.FINISHED
    assert fab.length_convention is LengthConvention.OUTER
    with pytest.raises(ScenarioError, match="hole_convention"):
        FabricationSettings(hole_convention="drill")
    with pytest.raises(ScenarioError, match="outer_plating_adds"):
        FabricationSettings(outer_plating_adds=1)  # type: ignore[arg-type]
    with pytest.raises(ScenarioError, match="detail"):
        ReportSections(detail="yes")  # type: ignore[arg-type]


def _represent_canonical(doc: dict) -> AnalysisScenario:
    """Test-only projection of a v0.13 selection document onto the contracts.

    This is NOT the JSON migration (that is Session 10); it only proves every
    setting has an explicit, typed home in the domain contracts.
    """
    opts = doc.get("options", {})
    profile = AnalysisProfile(
        fabrication=FabricationSettings(
            plating_um=opts.get("plating_um"),
            hole_convention=opts.get("hole_convention"),
            length_convention=opts.get("length_convention"),
            outer_plating_adds=opts.get("outer_plating_adds"),
        ),
        ambient_c=opts.get("ambient_c"),
        source_voltage_v=opts.get("signal_voltage_v"),
        current_a=opts.get("current_a"),
        zone_model=opts.get("zone_model"),
        mesh_pitch_mm=opts.get("mesh_pitch_mm"),
        default_pair_rule=opts.get("pairs"),
        max_pairs_warn=opts.get("max_pairs_warn"),
        report=ReportSections(**opts.get("sections", {})),
    )
    nets = {
        name: NetSelection(
            net_name=name,
            pairs=cfg.get("pairs"),
            source=cfg.get("source", ""),
            explicit_pairs=[PairRef.parse(p) for p in cfg.get("explicit_pairs", [])],
            pair_overrides={k: OperatingOverride(**v)
                            for k, v in cfg.get("pair_overrides", {}).items()},
        )
        for name, cfg in doc.get("nets", {}).items()
    }
    selection = SelectionModel(select=doc.get("select", []),
                               ignore=doc.get("ignore", []), nets=nets)
    return AnalysisScenario(analysis_type="resistance", selection=selection,
                            profile=profile)


def _project_back(sc: AnalysisScenario) -> dict:
    """Read the contracts back into v0.13 shape, emitting only set values."""
    def present(**kw: object) -> dict:
        return {k: (v.value if hasattr(v, "value") else v)
                for k, v in kw.items() if v is not None}

    p, f = sc.profile, sc.profile.fabrication
    options = present(
        plating_um=f.plating_um, hole_convention=f.hole_convention,
        length_convention=f.length_convention,
        outer_plating_adds=f.outer_plating_adds, zone_model=p.zone_model,
        mesh_pitch_mm=p.mesh_pitch_mm, ambient_c=p.ambient_c,
        current_a=p.current_a, signal_voltage_v=p.source_voltage_v,
        pairs=p.default_pair_rule, max_pairs_warn=p.max_pairs_warn,
    )
    sections = present(**{fl.name: getattr(p.report, fl.name)
                          for fl in dataclasses.fields(p.report)})
    if sections:
        options["sections"] = sections
    nets = {}
    for name, ns in sc.selection.nets.items():
        entry = present(pairs=ns.pairs)
        if ns.source:
            entry["source"] = ns.source
        if ns.explicit_pairs:
            entry["explicit_pairs"] = [str(x) for x in ns.explicit_pairs]
        if ns.pair_overrides:
            entry["pair_overrides"] = {
                k: present(**{fl.name: getattr(po, fl.name)
                              for fl in dataclasses.fields(po)})
                for k, po in ns.pair_overrides.items()}
        nets[name] = entry
    return {"select": list(sc.selection.select),
            "ignore": list(sc.selection.ignore),
            "options": options, "nets": nets}


def test_canonical_selection_file_settings_are_representable() -> None:
    doc = json.loads(CANONICAL_SELECTION.read_text(encoding="utf-8"))
    sc = _represent_canonical(doc)

    # Lossless: every select/ignore/options/nets value comes back unchanged.
    expected = {k: doc[k] for k in ("select", "ignore", "options", "nets")}
    assert _project_back(sc) == expected

    # And the distinct values the review names are individually retained.
    net = sc.selection.nets["/Reference Design/PACK_P"]
    assert net.pairs is PairRule.FROM_SOURCE and net.source == "JP1.B"
    currents = {po.current_a for po in net.pair_overrides.values()}
    assert currents == {2.0, 8.0, 0.0001}
    assert {po.voltage_v for po in net.pair_overrides.values()} == {8.0}
    r8 = net.override_for(PairRef("JP1.B", "R8.1"))
    assert r8 is not None and r8.zone_model is ZoneModel.MESH
    assert r8.mesh_pitch_mm == 0.125
    assert net.override_for(PairRef("JP1.B", "C15.1")).zone_model is None
    prof = sc.profile
    assert prof.zone_model is ZoneModel.LADDER and prof.mesh_pitch_mm == 0.125
    assert prof.current_a == 1.0 and prof.source_voltage_v == 3.3
    assert prof.ambient_c == 25.0
    assert prof.fabrication == FabricationSettings(
        plating_um=18.0, hole_convention=HoleConvention.BIT,
        length_convention=LengthConvention.CENTRE, outer_plating_adds=True)
    assert prof.report == ReportSections(True, True, True, True, True, True)
    # options.pairs absent in the file -> not invented
    assert prof.default_pair_rule is None
    assert sc.selection.rule_for("/Reference Design/PACK_P") is PairRule.FROM_SOURCE


# --- 3. AnalysisResult payload: margins, units, effective-input provenance ---


def test_result_margins_units_and_effective_inputs() -> None:
    pair = PairRef("JP1.B", "R8.1")
    r = AnalysisResult(
        run_id="r", analysis_type="resistance", scenario=_minimal_scenario(),
        verdict=Verdict((ReasonCode.PASS,)),
        metrics={"r_path": 0.01, "t_rise": 4.0},
        margins={"thermal_margin_pct": 35.0},
        units={"r_path": "ohm", "t_rise": "K", "thermal_margin_pct": "%"},
        effective_inputs=[
            EffectiveInput("current_a", EffectiveValue(1.0, OverrideLevel.PROFILE)),
            EffectiveInput("current_a", EffectiveValue(8.0, OverrideLevel.PAIR_OVERRIDE),
                           net="PACK_P", pair=pair),
            EffectiveInput("zone_model", EffectiveValue("mesh", OverrideLevel.PAIR_OVERRIDE),
                           net="PACK_P", pair=pair),
        ],
        tool_hash="t", schema_hash="s",
    )
    assert r.margins["thermal_margin_pct"] == 35.0
    assert r.effective("current_a").value == 1.0
    assert r.effective("current_a", net="PACK_P", pair=pair) == EffectiveValue(
        8.0, OverrideLevel.PAIR_OVERRIDE)
    assert r.effective("zone_model") is None
    assert isinstance(r.effective_inputs, tuple)


def test_result_effective_inputs_invariants() -> None:
    ev = EffectiveValue(1.0, OverrideLevel.PROFILE)
    with pytest.raises(ResultError, match="must not repeat"):
        AnalysisResult(run_id="r", analysis_type="resistance",
                       scenario=_minimal_scenario(),
                       verdict=Verdict((ReasonCode.PASS,)),
                       effective_inputs=[EffectiveInput("i", ev),
                                         EffectiveInput("i", ev)])
    with pytest.raises(ResultError, match="must name its net"):
        EffectiveInput("i", ev, pair=PairRef("A", "B"))
    with pytest.raises(ResultError, match="EffectiveInput values"):
        AnalysisResult(run_id="r", analysis_type="resistance",
                       scenario=_minimal_scenario(),
                       verdict=Verdict((ReasonCode.PASS,)),
                       effective_inputs=[ev])  # type: ignore[list-item]


def test_result_units_must_name_a_metric_or_margin() -> None:
    with pytest.raises(ResultError, match="names no metric"):
        AnalysisResult(run_id="r", analysis_type="resistance",
                       scenario=_minimal_scenario(),
                       verdict=Verdict((ReasonCode.PASS,)), units={"ghost": "V"})


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, "1.0", True, None])
def test_result_numbers_must_be_finite_reals(bad: object) -> None:
    base = dict(run_id="r", analysis_type="resistance",
                scenario=_minimal_scenario(), verdict=Verdict((ReasonCode.PASS,)))
    with pytest.raises(ResultError):
        AnalysisResult(**base, metrics={"m": bad})
    with pytest.raises(ResultError):
        AnalysisResult(**base, margins={"m": bad})
    if bad is not None:
        with pytest.raises(ResultError):
            AnalysisResult(**base, voltage_margin_pct=bad)
        with pytest.raises(ResultError):
            AnalysisResult(**base, representative_ohms=bad)


def test_result_resistances_non_negative() -> None:
    base = dict(run_id="r", analysis_type="resistance",
                scenario=_minimal_scenario(), verdict=Verdict((ReasonCode.PASS,)))
    assert AnalysisResult(**base, network_equivalent_ohms=0.0)
    with pytest.raises(ResultError, match="network_equivalent_ohms"):
        AnalysisResult(**base, network_equivalent_ohms=-1e-9)


# --- 4. Invariants: verdicts, analysis type, job lifecycle, physical inputs ---


def test_verdict_list_with_sole_pass_reports_passed() -> None:
    v = Verdict([ReasonCode.PASS])  # type: ignore[arg-type]
    assert v.passed is True
    assert v.reasons == (ReasonCode.PASS,)


@pytest.mark.parametrize("bad", ["PASS", {ReasonCode.PASS}, ReasonCode.PASS])
def test_verdict_rejects_non_sequence_reasons(bad: object) -> None:
    with pytest.raises(ResultError):
        Verdict(bad)  # type: ignore[arg-type]


def test_verdict_rejects_tokens_and_duplicates() -> None:
    with pytest.raises(ResultError, match="ReasonCode"):
        Verdict(["PASS"])  # type: ignore[list-item]
    with pytest.raises(ResultError, match="must not repeat"):
        Verdict([ReasonCode.FAIL_VOLTAGE, ReasonCode.FAIL_VOLTAGE])


def test_result_analysis_type_must_match_scenario() -> None:
    with pytest.raises(ResultError, match="does not match"):
        AnalysisResult(run_id="r", analysis_type="power",
                       scenario=_minimal_scenario(),
                       verdict=Verdict((ReasonCode.PASS,)))


def _other_scenario_result() -> AnalysisResult:
    other = AnalysisScenario(analysis_type="resistance",
                             selection=SelectionModel(select=("OTHER",)))
    return AnalysisResult(run_id="r2", analysis_type="resistance",
                          scenario=other, verdict=Verdict((ReasonCode.PASS,)))


def test_succeeded_job_result_must_match_job_scenario() -> None:
    with pytest.raises(JobError, match="job's scenario"):
        JobState(job_id="j", scenario=_minimal_scenario(),
                 status=JobStatus.SUCCEEDED, progress=1.0,
                 result=_other_scenario_result())
    running = JobState(job_id="j", scenario=_minimal_scenario(),
                       status=JobStatus.RUNNING)
    with pytest.raises(JobError, match="job's scenario"):
        running.advance(JobStatus.SUCCEEDED, result=_other_scenario_result())
    # an equal-valued scenario built separately is the same scenario
    equal = JobState(job_id="j", scenario=_minimal_scenario(),
                     status=JobStatus.SUCCEEDED, progress=1.0,
                     result=_pass_result())
    assert equal.result is not None


def test_job_rejects_running_to_pending() -> None:
    running = JobState(job_id="j", scenario=_minimal_scenario(),
                       status=JobStatus.RUNNING)
    with pytest.raises(JobError, match="illegal job transition running -> pending"):
        running.advance(JobStatus.PENDING)


def test_job_rejects_pending_to_succeeded() -> None:
    job = JobState(job_id="j", scenario=_minimal_scenario())
    with pytest.raises(JobError, match="pending -> succeeded"):
        job.advance(JobStatus.SUCCEEDED, result=_pass_result())


def test_job_allowed_transitions() -> None:
    job = JobState(job_id="j", scenario=_minimal_scenario())
    assert job.advance(JobStatus.FAILED, error="bad input").status is JobStatus.FAILED
    assert job.advance(JobStatus.CANCELLED).status is JobStatus.CANCELLED
    running = job.advance(JobStatus.RUNNING)
    again = running.advance(JobStatus.RUNNING, progress=0.7)
    assert again.progress == 0.7
    assert running.advance(JobStatus.CANCELLED).is_terminal
    for terminal in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
        assert ALLOWED_TRANSITIONS[terminal] == frozenset()
    with pytest.raises(TypeError):
        ALLOWED_TRANSITIONS[JobStatus.RUNNING] = frozenset()  # type: ignore[index]


def test_job_advance_rejects_non_status() -> None:
    job = JobState(job_id="j", scenario=_minimal_scenario())
    with pytest.raises(JobError, match="status must be a JobStatus"):
        job.advance("running")  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [math.nan, math.inf, True, "0.5", None])
def test_job_progress_must_be_finite_real(bad: object) -> None:
    with pytest.raises(JobError, match="progress"):
        JobState(job_id="j", scenario=_minimal_scenario(), progress=bad)  # type: ignore[arg-type]


NON_FINITE_OR_WRONG_TYPE = [math.nan, math.inf, -math.inf, "1.0", True]


@pytest.mark.parametrize("field_name", ["ambient_c", "source_voltage_v",
                                        "current_a", "mesh_pitch_mm",
                                        "max_pairs_warn"])
@pytest.mark.parametrize("bad", NON_FINITE_OR_WRONG_TYPE)
def test_profile_rejects_non_finite_physical_inputs(field_name: str, bad: object) -> None:
    with pytest.raises(ScenarioError, match=field_name):
        AnalysisProfile(**{field_name: bad})


@pytest.mark.parametrize("field_name", ["voltage_v", "current_a", "mesh_pitch_mm"])
@pytest.mark.parametrize("bad", NON_FINITE_OR_WRONG_TYPE)
def test_operating_override_rejects_non_finite(field_name: str, bad: object) -> None:
    with pytest.raises(SelectionError, match=field_name):
        OperatingOverride(**{field_name: bad})


@pytest.mark.parametrize("bad", NON_FINITE_OR_WRONG_TYPE)
def test_fabrication_and_thresholds_reject_non_finite(bad: object) -> None:
    with pytest.raises(ScenarioError, match="plating_um"):
        FabricationSettings(plating_um=bad)  # type: ignore[arg-type]
    with pytest.raises(ScenarioError, match="thresholds"):
        AnalysisProfile(thresholds={"imbalance_pct": bad})


@pytest.mark.parametrize("bad", NON_FINITE_OR_WRONG_TYPE)
def test_solver_report_rejects_non_finite(bad: object) -> None:
    with pytest.raises(ResultError, match="runtime_s"):
        SolverReport(runtime_s=bad)  # type: ignore[arg-type]
    with pytest.raises(ResultError, match="estimate_accuracy"):
        SolverReport(estimate_accuracy=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [2.5, 2.0, True, "3", math.nan])
def test_solver_graph_counts_must_be_integers(bad: object) -> None:
    with pytest.raises(ResultError, match="node_count"):
        SolverReport(node_count=bad)  # type: ignore[arg-type]
    with pytest.raises(ResultError, match="edge_count"):
        SolverReport(edge_count=bad)  # type: ignore[arg-type]


def test_physical_input_boundaries() -> None:
    assert SolverReport(node_count=0, edge_count=0, runtime_s=0.0).node_count == 0
    assert AnalysisProfile(mesh_pitch_mm=1e-6).mesh_pitch_mm == 1e-6
    assert AnalysisProfile(max_pairs_warn=1).max_pairs_warn == 1
    assert AnalysisProfile(source_voltage_v=-5.0).source_voltage_v == -5.0
    with pytest.raises(ScenarioError, match="max_pairs_warn"):
        AnalysisProfile(max_pairs_warn=0.999)
    with pytest.raises(ScenarioError, match="plating_um"):
        FabricationSettings(plating_um=0.0)
    with pytest.raises(SelectionError, match="current_a"):
        OperatingOverride(current_a=-0.001)
    with pytest.raises(SelectionError, match="mesh_pitch_mm"):
        OperatingOverride(mesh_pitch_mm=0.0)
