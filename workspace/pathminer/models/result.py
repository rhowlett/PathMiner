# v0.1
"""pathminer.models.result — analysis result and verdict (ARCH-005).

Two contracts:

- `Verdict` — the engineering conclusion: an ordered list of reason codes
  (project specification S8.11), cause-first. A source-current limit and the
  voltage failure it causes may both appear, in that order.
- `AnalysisResult` — the canonical result record every renderer consumes
  (project specification S7.5). ADR-007 makes this JSON the single source and
  "all reports are renderings"; this module defines the in-memory shape, and
  the report/storage layers render and persist it (Sessions 10, 14). Defining
  it here — not in a report or the GUI — is what lets the CLI, headless runner,
  and every report share one result type (ARCH-005 objective).

This is a serialization-neutral value object: no JSON, no hashing, no I/O. It
carries the *fields* S7.5 enumerates (including the input/tool/schema hashes and
versions) but computes none of them; the analysis layer fills it and the
storage layer serializes it. Metrics, maps, and breakdowns are held as neutral
mappings/tuples so this contract never re-implements a formula that belongs to
the electrical core (acceptance gate: "No duplicated formula/state source").

Layer contract (ARCH-002): imports the standard library and the sibling
`pathminer.models.scenario` contract only. No Qt, wx, KiCad, or file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional, Tuple

from pathminer.models.scenario import AnalysisScenario

__all__ = [
    "ResultError",
    "ReasonCode",
    "Confidence",
    "Verdict",
    "SolverReport",
    "AnalysisResult",
]


class ResultError(ValueError):
    """A result/verdict contract invariant was violated."""


class ReasonCode(str, Enum):
    """Verdict reason codes (project specification S8.11, "at minimum").

    Later power-analysis sessions may extend this set; the values are the exact
    report tokens so a persisted verdict round-trips unchanged.
    """

    PASS = "PASS"
    FAIL_SOURCE_LIMIT = "FAIL_SOURCE_LIMIT"
    FAIL_VOLTAGE = "FAIL_VOLTAGE"
    FAIL_NO_STEADY_STATE = "FAIL_NO_STEADY_STATE"
    ERROR_INCOMPLETE = "ERROR_INCOMPLETE"


class Confidence(str, Enum):
    """Model-confidence label carried on a result (project specification S7.5).

    A label only — no numeric thresholds live here; the calculation/model layer
    owns whatever it uses to assign the label.
    """

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass(frozen=True)
class Verdict:
    """The engineering verdict: reason codes in causal order (S8.11).

    Invariants:

    - at least one reason code is present (a verdict with no reason is not a
      verdict);
    - ``PASS`` is exclusive — it means demand delivered and the voltage
      requirement met, so it cannot coexist with any failure/error code.

    A failure verdict may legitimately carry several codes (e.g.
    ``[FAIL_SOURCE_LIMIT, FAIL_VOLTAGE]``), ordered cause-first.
    """

    reasons: Tuple[ReasonCode, ...]

    def __post_init__(self) -> None:
        if not self.reasons:
            raise ResultError("a verdict must carry at least one reason code")
        if not all(isinstance(r, ReasonCode) for r in self.reasons):
            raise ResultError("verdict reasons must all be ReasonCode values")
        if ReasonCode.PASS in self.reasons and len(self.reasons) != 1:
            raise ResultError(
                "PASS is exclusive: it cannot appear alongside other reason "
                f"codes (got {[r.value for r in self.reasons]})"
            )

    @property
    def passed(self) -> bool:
        """True only for a sole ``PASS`` reason (S8.11)."""
        return self.reasons == (ReasonCode.PASS,)

    @property
    def primary(self) -> ReasonCode:
        """The cause-first reason code (the first in the ordered list)."""
        return self.reasons[0]


@dataclass(frozen=True)
class SolverReport:
    """Solver metadata for a result (project specification S7.5: "solver
    backend, graph size, convergence, runtime, and estimate accuracy").

    Distinct from `pathminer.core.network.TwoTerminalResult`, which is the raw
    two-terminal solve output; this is the analysis-level summary a result
    carries for reporting. All fields are optional so a result from an analysis
    that never solved a network (e.g. an ``ERROR_INCOMPLETE`` early exit) can
    still be well-formed.
    """

    backend: Optional[str] = None
    node_count: Optional[int] = None
    edge_count: Optional[int] = None
    converged: Optional[bool] = None
    runtime_s: Optional[float] = None
    estimate_accuracy: Optional[float] = None

    def __post_init__(self) -> None:
        for label in ("node_count", "edge_count"):
            value = getattr(self, label)
            if value is not None and value < 0:
                raise ResultError(f"{label} must be non-negative when set")
        if self.runtime_s is not None and self.runtime_s < 0:
            raise ResultError("runtime_s must be non-negative when set")


@dataclass(frozen=True)
class AnalysisResult:
    """The canonical analysis result (project specification S7.5, ADR-007).

    Required identity/conclusion fields come first; the remaining S7.5 fields
    default to empty so a minimal but valid result (e.g. an early
    ``ERROR_INCOMPLETE``) can be constructed without inventing metrics.

    Fields (mapping to S7.5):

    - ``run_id`` / ``analysis_type`` — stable run ID and analysis type.
    - ``scenario`` — the selection-and-scenario snapshot the run used.
    - ``verdict`` — the engineering `Verdict`.
    - ``metrics`` — electrical and thermal metrics (neutral name→value map).
    - ``voltage_margin_pct`` / ``delivered_pct`` — the two named margins from
      S8.11; further analysis-specific margins go in ``margins``.
    - ``representative_ohms`` / ``network_equivalent_ohms`` — representative
      route and network-equivalent values where applicable.
    - ``breakdown`` — per-edge/branch rows (neutral mappings).
    - ``maps`` — named references to map arrays (the arrays live elsewhere;
      this holds references, per S7.5).
    - ``warnings`` / ``assumptions`` / ``limitations`` — advisory text.
    - ``confidence`` — the model-confidence label (defaults conservatively to
      ``LOW`` until the analysis layer sets it).
    - ``solver`` — solver metadata (`SolverReport`).
    - ``input_hash`` / ``tool_version`` / ``schema_version`` — input/tool/schema
      hashes and versions (filled by the analysis/storage layers).
    """

    run_id: str
    analysis_type: str
    scenario: AnalysisScenario
    verdict: Verdict
    metrics: Mapping[str, float] = field(default_factory=dict)
    voltage_margin_pct: Optional[float] = None
    delivered_pct: Optional[float] = None
    representative_ohms: Optional[float] = None
    network_equivalent_ohms: Optional[float] = None
    breakdown: Tuple[Mapping[str, Any], ...] = ()
    maps: Mapping[str, Any] = field(default_factory=dict)
    warnings: Tuple[str, ...] = ()
    assumptions: Tuple[str, ...] = ()
    limitations: Tuple[str, ...] = ()
    confidence: Confidence = Confidence.LOW
    solver: Optional[SolverReport] = None
    input_hash: Optional[str] = None
    tool_version: Optional[str] = None
    schema_version: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ResultError("run_id must be a non-empty string")
        if not isinstance(self.analysis_type, str) or not self.analysis_type.strip():
            raise ResultError("analysis_type must be a non-empty string")
        if not isinstance(self.scenario, AnalysisScenario):
            raise ResultError(
                f"scenario must be an AnalysisScenario, not "
                f"{type(self.scenario).__name__}"
            )
        if not isinstance(self.verdict, Verdict):
            raise ResultError(
                f"verdict must be a Verdict, not {type(self.verdict).__name__}"
            )
        if not isinstance(self.confidence, Confidence):
            raise ResultError(
                f"confidence must be a Confidence, not "
                f"{type(self.confidence).__name__}"
            )
        if self.solver is not None and not isinstance(self.solver, SolverReport):
            raise ResultError(
                f"solver must be a SolverReport or None, not "
                f"{type(self.solver).__name__}"
            )
