# v0.2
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
storage layer serializes it. Metrics, margins, maps, and breakdowns are held as
deep-frozen neutral mappings/tuples so this contract never re-implements a
formula that belongs to the electrical core (acceptance gate: "No duplicated
formula/state source").

Layer contract (ARCH-002): imports the standard library and the sibling
`pathminer.models.selection` / `pathminer.models.scenario` contracts only. No
Qt, wx, KiCad, or file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional, Tuple

from pathminer.models.scenario import AnalysisScenario, EffectiveValue
from pathminer.models.selection import (
    PairRef,
    check_real,
    freeze_map,
    freeze_tuple,
)

__all__ = [
    "ResultError",
    "ReasonCode",
    "Confidence",
    "Verdict",
    "SolverReport",
    "EffectiveInput",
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

    ``reasons`` accepts a list or tuple of `ReasonCode` members and is
    normalized to a tuple, so ``Verdict([PASS]).passed`` is ``True``.

    Invariants:

    - at least one reason code is present (a verdict with no reason is not a
      verdict);
    - each code appears at most once (order is causal, repetition is noise);
    - ``PASS`` is exclusive — it means demand delivered and the voltage
      requirement met, so it cannot coexist with any failure/error code.

    A failure verdict may legitimately carry several codes (e.g.
    ``[FAIL_SOURCE_LIMIT, FAIL_VOLTAGE]``), ordered cause-first.
    """

    reasons: Tuple[ReasonCode, ...]

    def __post_init__(self) -> None:
        reasons = freeze_tuple(self.reasons, ResultError, "verdict reasons")
        if not reasons:
            raise ResultError("a verdict must carry at least one reason code")
        if not all(isinstance(r, ReasonCode) for r in reasons):
            raise ResultError("verdict reasons must all be ReasonCode values")
        if len(set(reasons)) != len(reasons):
            raise ResultError(
                f"verdict reasons must not repeat (got {[r.value for r in reasons]})"
            )
        if ReasonCode.PASS in reasons and len(reasons) != 1:
            raise ResultError(
                "PASS is exclusive: it cannot appear alongside other reason "
                f"codes (got {[r.value for r in reasons]})"
            )
        object.__setattr__(self, "reasons", reasons)

    @property
    def passed(self) -> bool:
        """True only for a sole ``PASS`` reason (S8.11)."""
        return self.reasons == (ReasonCode.PASS,)

    @property
    def primary(self) -> ReasonCode:
        """The cause-first reason code (the first in the ordered list)."""
        return self.reasons[0]


def _check_count(value: Any, label: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise ResultError(f"{label} must be an integer, not {type(value).__name__}")
    if value < 0:
        raise ResultError(f"{label} must be non-negative when set")


@dataclass(frozen=True)
class SolverReport:
    """Solver metadata for a result (project specification S7.5: "solver
    backend, graph size, convergence, runtime, and estimate accuracy").

    Distinct from `pathminer.core.network.TwoTerminalResult`, which is the raw
    two-terminal solve output; this is the analysis-level summary a result
    carries for reporting. All fields are optional so a result from an analysis
    that never solved a network (e.g. an ``ERROR_INCOMPLETE`` early exit) can
    still be well-formed. Graph counts are non-negative ``int`` (``bool`` and
    floats rejected); ``runtime_s`` is finite and non-negative;
    ``estimate_accuracy`` is finite (its scale is the solver layer's).
    """

    backend: Optional[str] = None
    node_count: Optional[int] = None
    edge_count: Optional[int] = None
    converged: Optional[bool] = None
    runtime_s: Optional[float] = None
    estimate_accuracy: Optional[float] = None

    def __post_init__(self) -> None:
        if self.backend is not None and not isinstance(self.backend, str):
            raise ResultError("backend must be a string or None")
        _check_count(self.node_count, "node_count")
        _check_count(self.edge_count, "edge_count")
        if self.converged is not None and not isinstance(self.converged, bool):
            raise ResultError("converged must be a bool or None")
        check_real(self.runtime_s, ResultError, "runtime_s", minimum=0.0)
        check_real(self.estimate_accuracy, ResultError, "estimate_accuracy")


@dataclass(frozen=True)
class EffectiveInput:
    """One effective input of a run and the override level that supplied it.

    S7.4: "the effective result shall identify which level supplied each
    value." Inputs vary by scope in v0.13 (a pair override changes one pair's
    current, voltage, or zone model), so each entry names its scope:

    - ``net == ""`` and ``pair is None`` — run-wide;
    - ``net`` set, ``pair is None`` — applies to that net;
    - ``net`` and ``pair`` set — applies to that pair on that net.

    ``name`` is the input key (e.g. ``"current_a"``, ``"zone_model"``) and
    ``effective`` the resolved `EffectiveValue` (value + `OverrideLevel`).
    """

    name: str
    effective: EffectiveValue
    net: str = ""
    pair: Optional[PairRef] = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ResultError("effective input name must be a non-empty string")
        if not isinstance(self.effective, EffectiveValue):
            raise ResultError("effective must be an EffectiveValue")
        if not isinstance(self.net, str):
            raise ResultError("effective input net must be a string")
        if self.pair is not None:
            if not isinstance(self.pair, PairRef):
                raise ResultError("effective input pair must be a PairRef or None")
            if not self.net.strip():
                raise ResultError("a pair-scoped effective input must name its net")

    @property
    def key(self) -> Tuple[str, str, Optional[PairRef]]:
        """The ``(net, pair, name)`` identity; unique within a result."""
        return (self.net, self.pair, self.name)


def _check_str_tuple(obj: Any, label: str) -> None:
    values = freeze_tuple(getattr(obj, label), ResultError, label)
    if not all(isinstance(v, str) for v in values):
        raise ResultError(f"{label} entries must be strings")
    object.__setattr__(obj, label, values)


def _check_number_map(obj: Any, label: str) -> None:
    values = freeze_map(getattr(obj, label), ResultError, label)
    for key, value in values.items():
        if not key.strip():
            raise ResultError(f"{label} names must be non-empty")
        check_real(value, ResultError, f"{label}[{key!r}]", optional=False)
    object.__setattr__(obj, label, values)


@dataclass(frozen=True)
class AnalysisResult:
    """The canonical analysis result (project specification S7.5, ADR-007).

    Required identity/conclusion fields come first; the remaining S7.5 fields
    default to empty so a minimal but valid result (e.g. an early
    ``ERROR_INCOMPLETE``) can be constructed without inventing metrics.

    S7.5 bullet → field:

    - Stable run ID and analysis type → ``run_id``, ``analysis_type`` (must
      equal ``scenario.analysis_type``).
    - Selection and scenario snapshot → ``scenario`` (which holds the
      `SelectionModel`, `AnalysisProfile`, and run overrides), plus
      ``effective_inputs`` — the resolved inputs and their `OverrideLevel`
      provenance, scoped run/net/pair (`EffectiveInput`).
    - Electrical and thermal metrics → ``metrics`` (name → finite number) with
      ``units`` (name → unit label) for any metric or margin.
    - Representative route and network-equivalent values →
      ``representative_ohms`` / ``network_equivalent_ohms`` (Ω, ``>= 0``).
    - Per-edge/branch breakdown → ``breakdown`` (tuple of deep-frozen
      mappings).
    - Maps and references to map arrays → ``maps`` (deep-frozen mapping of
      references; array payloads are rejected — they live elsewhere).
    - Verdict reason codes in causal order → ``verdict``.
    - Voltage margin, delivered percentage, other analysis-specific margins →
      ``voltage_margin_pct``, ``delivered_pct`` (S8.11) and ``margins``
      (name → finite number). An undefined margin (S8.11 ``budget <= 0``) is
      omitted, never stored as NaN.
    - Warnings, assumptions, limitations, confidence label → ``warnings``,
      ``assumptions``, ``limitations``, ``confidence`` (defaults
      conservatively to ``LOW``).
    - Solver backend, graph size, convergence, runtime, estimate accuracy →
      ``solver`` (`SolverReport`).
    - Input/tool/schema hashes and versions → ``input_hash``, ``tool_version``
      / ``tool_hash``, ``schema_version`` / ``schema_hash`` (filled by the
      analysis/storage layers; this contract computes none of them).

    Every container is copied and deep-frozen on construction; numeric fields
    must be finite real numbers.
    """

    run_id: str
    analysis_type: str
    scenario: AnalysisScenario
    verdict: Verdict
    metrics: Mapping[str, float] = field(default_factory=dict)
    units: Mapping[str, str] = field(default_factory=dict)
    voltage_margin_pct: Optional[float] = None
    delivered_pct: Optional[float] = None
    margins: Mapping[str, float] = field(default_factory=dict)
    representative_ohms: Optional[float] = None
    network_equivalent_ohms: Optional[float] = None
    breakdown: Tuple[Mapping[str, Any], ...] = ()
    maps: Mapping[str, Any] = field(default_factory=dict)
    effective_inputs: Tuple[EffectiveInput, ...] = ()
    warnings: Tuple[str, ...] = ()
    assumptions: Tuple[str, ...] = ()
    limitations: Tuple[str, ...] = ()
    confidence: Confidence = Confidence.LOW
    solver: Optional[SolverReport] = None
    input_hash: Optional[str] = None
    tool_version: Optional[str] = None
    tool_hash: Optional[str] = None
    schema_version: Optional[str] = None
    schema_hash: Optional[str] = None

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
        if self.analysis_type != self.scenario.analysis_type:
            raise ResultError(
                f"analysis_type {self.analysis_type!r} does not match the "
                f"scenario's analysis_type {self.scenario.analysis_type!r}"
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

        _check_number_map(self, "metrics")
        _check_number_map(self, "margins")
        units = freeze_map(self.units, ResultError, "units")
        for key, unit in units.items():
            if key not in self.metrics and key not in self.margins:
                raise ResultError(
                    f"units[{key!r}] names no metric or margin in this result"
                )
            if not isinstance(unit, str) or not unit.strip():
                raise ResultError(f"units[{key!r}] must be a non-empty string")
        object.__setattr__(self, "units", units)

        check_real(self.voltage_margin_pct, ResultError, "voltage_margin_pct")
        check_real(self.delivered_pct, ResultError, "delivered_pct")
        check_real(self.representative_ohms, ResultError, "representative_ohms",
                   minimum=0.0)
        check_real(self.network_equivalent_ohms, ResultError,
                   "network_equivalent_ohms", minimum=0.0)

        breakdown = freeze_tuple(self.breakdown, ResultError, "breakdown")
        if not all(isinstance(row, Mapping) for row in breakdown):
            raise ResultError("breakdown rows must be mappings")
        object.__setattr__(self, "breakdown", breakdown)
        object.__setattr__(self, "maps", freeze_map(self.maps, ResultError, "maps"))

        inputs = freeze_tuple(self.effective_inputs, ResultError,
                              "effective_inputs")
        if not all(isinstance(i, EffectiveInput) for i in inputs):
            raise ResultError("effective_inputs must contain EffectiveInput values")
        keys = [i.key for i in inputs]
        if len(set(keys)) != len(keys):
            raise ResultError(
                "effective_inputs must not repeat a (net, pair, name) scope"
            )
        object.__setattr__(self, "effective_inputs", inputs)

        for label in ("warnings", "assumptions", "limitations"):
            _check_str_tuple(self, label)
        for label in ("input_hash", "tool_version", "tool_hash",
                      "schema_version", "schema_hash"):
            value = getattr(self, label)
            if value is not None and not isinstance(value, str):
                raise ResultError(f"{label} must be a string or None")

    def effective(self, name: str, net: str = "",
                  pair: Optional[PairRef] = None) -> Optional[EffectiveValue]:
        """The `EffectiveValue` recorded for *name* at exactly this scope, or
        ``None``. (No scope fallback: the analysis layer records what it
        resolved at each scope.)"""
        for item in self.effective_inputs:
            if item.key == (net, pair, name):
                return item.effective
        return None
