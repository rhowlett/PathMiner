# v0.1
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
import dataclasses
from pathlib import Path

import pytest

from pathminer.models.job import JobError, JobState, JobStatus
from pathminer.models.project import ProjectContext, ProjectContextError
from pathminer.models.result import (
    AnalysisResult,
    Confidence,
    ReasonCode,
    ResultError,
    SolverReport,
    Verdict,
)
from pathminer.models.scenario import (
    AnalysisProfile,
    AnalysisScenario,
    EffectiveValue,
    OverrideLevel,
    ScenarioError,
)
from pathminer.models.selection import (
    NetSelection,
    PairRef,
    PairRule,
    SelectionError,
    SelectionModel,
)


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

MODELS_DIR = Path(__file__).parent.parent / "pathminer" / "models"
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


def test_net_selection_default_rule_is_all() -> None:
    ns = NetSelection(net_name="GND")
    assert ns.pairs is PairRule.ALL
    assert ns.source == ""
    assert ns.explicit_pairs == ()


def test_net_selection_from_source_requires_source() -> None:
    ok = NetSelection(net_name="PWR", pairs=PairRule.FROM_SOURCE, source="U1.1")
    assert ok.source == "U1.1"
    with pytest.raises(SelectionError, match="requires a source"):
        NetSelection(net_name="PWR", pairs=PairRule.FROM_SOURCE)


def test_net_selection_explicit_requires_pairs() -> None:
    ok = NetSelection(
        net_name="PWR",
        pairs=PairRule.EXPLICIT,
        explicit_pairs=(PairRef("A.1", "B.1"),),
    )
    assert len(ok.explicit_pairs) == 1
    with pytest.raises(SelectionError, match="requires at least one"):
        NetSelection(net_name="PWR", pairs=PairRule.EXPLICIT)


def test_net_selection_rejects_mismatched_fields() -> None:
    # source only valid with from-source
    with pytest.raises(SelectionError, match="only valid with the 'from-source'"):
        NetSelection(net_name="PWR", pairs=PairRule.ALL, source="U1.1")
    # explicit_pairs only valid with explicit
    with pytest.raises(SelectionError, match="only valid with"):
        NetSelection(
            net_name="PWR",
            pairs=PairRule.FIRST_TWO,
            explicit_pairs=(PairRef("A.1", "B.1"),),
        )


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
    with pytest.raises(ScenarioError, match="absolute zero"):
        AnalysisProfile(ambient_c=-300.0)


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
        AnalysisResult(run_id="", analysis_type="r", scenario=sc,
                       verdict=Verdict((ReasonCode.PASS,)))
    with pytest.raises(ResultError, match="verdict must be"):
        AnalysisResult(run_id="x", analysis_type="r", scenario=sc,
                       verdict=object())  # type: ignore[arg-type]
    with pytest.raises(ResultError, match="scenario must be"):
        AnalysisResult(run_id="x", analysis_type="r", scenario=object(),  # type: ignore[arg-type]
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
