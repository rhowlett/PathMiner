# v0.2
"""pathminer.models.scenario — analysis profile and scenario (ARCH-005).

Two contracts from project specification S7.4:

- `AnalysisProfile` — the *reusable* defaults a project or user saves and
  re-applies: fabrication reference/override, ambient/environment, source/load
  defaults, solver + mesh policy, warning/verdict thresholds, model-confidence
  requirements, and (carried from v0.13 ``options``) report-section defaults.
- `AnalysisScenario` — a *run-specific* application of one profile to one
  `SelectionModel`, plus unsaved run overrides. A scenario is what the
  headless runner and CLI actually execute; the GUI edits a scenario and hands
  it to the same runner (ARCH-005 objective).

Where each S7.4 override level lives:

=====================  ======================================================
`OverrideLevel`        contract location
=====================  ======================================================
``SCHEMA_DEFAULT``     not stored here — owned by the schema/storage layer
                       (v0.13 ``DEFAULT_OPTIONS``)
``PROJECT_DEFAULT``    not stored here — owned by project storage (S10-11)
``PROFILE``            `AnalysisProfile` fields
``NET_OVERRIDE``       `SelectionModel.nets[net]` — `NetSelection.pairs` /
                       ``source`` / ``explicit_pairs`` (v0.13 has no net-level
                       *operating* override; see ADR-002)
``PAIR_OVERRIDE``      `NetSelection.pair_overrides[pair]` (`OperatingOverride`)
``RUN_OVERRIDE``       `AnalysisScenario.overrides`
=====================  ======================================================

v0.13 ``options`` → `AnalysisProfile` mapping (every key is representable;
``None`` on the profile means "absent from the file", preserving the
difference between an explicit value and an inherited default):

===============================  ==============================================
v0.13 ``options`` key            `AnalysisProfile` field
===============================  ==============================================
``plating_um``                   ``fabrication.plating_um``
``hole_convention``              ``fabrication.hole_convention``
``length_convention``            ``fabrication.length_convention``
``outer_plating_adds``           ``fabrication.outer_plating_adds``
``zone_model``                   ``zone_model``
``mesh_pitch_mm``                ``mesh_pitch_mm``
``ambient_c``                    ``ambient_c``
``current_a``                    ``current_a``
``signal_voltage_v``             ``source_voltage_v``
``pairs``                        ``default_pair_rule``
``max_pairs_warn``               ``max_pairs_warn``
``sections.<name>``              ``report.<name>``
===============================  ==============================================

`OverrideLevel` names the precedence levels and `EffectiveValue` pairs a
resolved value with the level that won, so a result can report provenance
without re-deriving it (S7.4: "the effective result shall identify which level
supplied each value").

This module carries defaults as neutral values only. It applies no physics and
imposes no default values of its own — defaults and fabrication constants stay
owned by the electrical core / schema layers so there is a single source for
each formula and default (acceptance gate: "No duplicated formula/state
source"). It does validate *domain* bounds (finite numbers, non-negative
current, positive pitch, absolute zero) so a non-physical value is a named
`ScenarioError` before any layer consumes it.

Layer contract (ARCH-002): imports the standard library and the sibling
`pathminer.models.selection` contract only. No Qt, wx, KiCad, or file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Any, Mapping, Optional

from pathminer.models.selection import (
    PairRule,
    SelectionModel,
    ZoneModel,
    check_real,
    coerce_enum,
    freeze,
    freeze_map,
)

__all__ = [
    "ScenarioError",
    "OverrideLevel",
    "EffectiveValue",
    "HoleConvention",
    "LengthConvention",
    "FabricationSettings",
    "ReportSections",
    "AnalysisProfile",
    "AnalysisScenario",
]


class ScenarioError(ValueError):
    """A scenario/profile contract invariant was violated."""


class OverrideLevel(IntEnum):
    """Where an effective value came from, in ascending precedence (S7.4).

    A higher member wins over a lower one. The order is the specification's
    override order:

    1. `SCHEMA_DEFAULT`  — the schema-declared default.
    2. `PROJECT_DEFAULT` — project / fabrication default.
    3. `PROFILE`         — the applied `AnalysisProfile`.
    4. `NET_OVERRIDE`    — a per-net (or per-path) override.
    5. `PAIR_OVERRIDE`   — a per-pair / per-branch override.
    6. `RUN_OVERRIDE`    — an unsaved run-time override.

    Being an `IntEnum`, ``max(...)`` over contributing levels yields the winner
    directly, which is exactly the resolution rule the runner applies.
    """

    SCHEMA_DEFAULT = 1
    PROJECT_DEFAULT = 2
    PROFILE = 3
    NET_OVERRIDE = 4
    PAIR_OVERRIDE = 5
    RUN_OVERRIDE = 6


@dataclass(frozen=True)
class EffectiveValue:
    """A resolved value tagged with the `OverrideLevel` that supplied it.

    Results use this so every effective input can name its source level (S7.4:
    "the effective result shall identify which level supplied each value")
    without the reader re-running the override cascade. ``value`` is deep-
    frozen on construction (lists → tuples, dicts → `FrozenMap`).
    """

    value: Any
    source: OverrideLevel

    def __post_init__(self) -> None:
        if not isinstance(self.source, OverrideLevel):
            raise ScenarioError(
                f"source must be an OverrideLevel, not {type(self.source).__name__}"
            )
        object.__setattr__(self, "value",
                           freeze(self.value, ScenarioError, "value"))


class HoleConvention(str, Enum):
    """How a via drill diameter is interpreted (schema
    ``options.hole_convention``)."""

    BIT = "bit"
    FINISHED = "finished"


class LengthConvention(str, Enum):
    """How a via barrel length is measured (schema
    ``options.length_convention``)."""

    CENTRE = "centre"
    FACING = "facing"
    OUTER = "outer"


@dataclass(frozen=True)
class FabricationSettings:
    """Explicit fabrication values (S7.4 "fabrication ... override"; v0.13
    ``options`` fabrication keys). ``None`` = not set at this level.

    - ``plating_um`` — barrel plating thickness, µm, ``> 0``.
    - ``hole_convention`` — `HoleConvention`.
    - ``length_convention`` — `LengthConvention`.
    - ``outer_plating_adds`` — whether outer-layer plating adds to foil.
    """

    plating_um: Optional[float] = None
    hole_convention: Optional[HoleConvention] = None
    length_convention: Optional[LengthConvention] = None
    outer_plating_adds: Optional[bool] = None

    def __post_init__(self) -> None:
        check_real(self.plating_um, ScenarioError, "plating_um",
                   exclusive_minimum=0.0)
        object.__setattr__(self, "hole_convention", coerce_enum(
            HoleConvention, self.hole_convention, ScenarioError,
            "hole_convention"))
        object.__setattr__(self, "length_convention", coerce_enum(
            LengthConvention, self.length_convention, ScenarioError,
            "length_convention"))
        if self.outer_plating_adds is not None and not isinstance(
                self.outer_plating_adds, bool):
            raise ScenarioError("outer_plating_adds must be a bool or None")


@dataclass(frozen=True)
class ReportSections:
    """Which report sections to emit (v0.13 ``options.sections``).

    Carried on the profile because v0.13 persists them with the reusable
    options. ``None`` = not set at this level (renderer default applies).
    """

    assumptions: Optional[bool] = None
    stackup: Optional[bool] = None
    selection: Optional[bool] = None
    summary: Optional[bool] = None
    detail: Optional[bool] = None
    notes: Optional[bool] = None

    def __post_init__(self) -> None:
        for name in ("assumptions", "stackup", "selection", "summary",
                     "detail", "notes"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, bool):
                raise ScenarioError(f"report section {name!r} must be a bool or None")


@dataclass(frozen=True)
class AnalysisProfile:
    """Reusable analysis defaults (project specification S7.4).

    Every field is optional so a profile may pin only the values it cares about
    and leave the rest to lower-precedence levels (schema/project defaults). The
    fields are the S7.4 categories (see the module table for the v0.13
    ``options`` mapping):

    - ``fabrication_ref`` — named fabrication reference (or ``None``);
      ``fabrication`` — explicit `FabricationSettings` overriding it.
    - ``ambient_c`` — ambient temperature in °C (``>= -273.15``).
    - ``source_voltage_v`` / ``current_a`` — source and load defaults (V, A;
      current ``>= 0``).
    - ``solver_backend`` — solver-policy hint (``"auto"``/``"dense"``/``"cg"``/
      ``"scipy"``); the core dispatcher remains the authority on backend
      selection, this only expresses a preference.
    - ``zone_model`` / ``mesh_pitch_mm`` — pour meshing controls.
    - ``default_pair_rule`` — pair rule for nets with no per-net rule (never
      ``EXPLICIT``, which needs a per-net list).
    - ``max_pairs_warn`` — pair-count warning threshold (``>= 1``).
    - ``thresholds`` — further named warning/verdict thresholds; a free
      name→finite-number mapping so a profile can override any band the
      calculation layer defines without this contract hard-coding band values.
    - ``min_confidence`` — required model-confidence label, or ``None``.
    - ``report`` — `ReportSections` defaults.

    ``name`` labels the profile for the UI/CLI; it is not an identity key.
    """

    name: str = ""
    fabrication_ref: Optional[str] = None
    fabrication: FabricationSettings = field(default_factory=FabricationSettings)
    ambient_c: Optional[float] = None
    source_voltage_v: Optional[float] = None
    current_a: Optional[float] = None
    solver_backend: Optional[str] = None
    zone_model: Optional[ZoneModel] = None
    mesh_pitch_mm: Optional[float] = None
    default_pair_rule: Optional[PairRule] = None
    max_pairs_warn: Optional[float] = None
    thresholds: Mapping[str, float] = field(default_factory=dict)
    min_confidence: Optional[str] = None
    report: ReportSections = field(default_factory=ReportSections)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise ScenarioError("name must be a string")
        for label in ("fabrication_ref", "solver_backend", "min_confidence"):
            value = getattr(self, label)
            if value is not None and not isinstance(value, str):
                raise ScenarioError(f"{label} must be a string or None")
        if not isinstance(self.fabrication, FabricationSettings):
            raise ScenarioError("fabrication must be a FabricationSettings")
        if not isinstance(self.report, ReportSections):
            raise ScenarioError("report must be a ReportSections")
        check_real(self.ambient_c, ScenarioError, "ambient_c", minimum=-273.15)
        check_real(self.source_voltage_v, ScenarioError, "source_voltage_v")
        check_real(self.current_a, ScenarioError, "current_a", minimum=0.0)
        check_real(self.mesh_pitch_mm, ScenarioError, "mesh_pitch_mm",
                   exclusive_minimum=0.0)
        check_real(self.max_pairs_warn, ScenarioError, "max_pairs_warn",
                   minimum=1.0)
        object.__setattr__(self, "zone_model", coerce_enum(
            ZoneModel, self.zone_model, ScenarioError, "zone_model"))
        rule = coerce_enum(PairRule, self.default_pair_rule, ScenarioError,
                           "default_pair_rule")
        if rule is PairRule.EXPLICIT:
            raise ScenarioError(
                "default_pair_rule cannot be 'explicit' (it needs a per-net "
                "explicit_pairs list)"
            )
        object.__setattr__(self, "default_pair_rule", rule)
        thresholds = freeze_map(self.thresholds, ScenarioError, "thresholds")
        for key, value in thresholds.items():
            if not key.strip():
                raise ScenarioError("threshold names must be non-empty")
            check_real(value, ScenarioError, f"thresholds[{key!r}]",
                       optional=False)
        object.__setattr__(self, "thresholds", thresholds)


@dataclass(frozen=True)
class AnalysisScenario:
    """A profile applied to a selection for one run (project specification S7.4).

    A scenario is the executable unit: it names the analysis type, the
    `SelectionModel` to run, and the `AnalysisProfile` whose defaults apply.

    Overrides are split by level (see the module table): net-level *selection*
    overrides (pair rule, source, explicit pairs) and per-pair *operating*
    overrides (`OperatingOverride`) are part of the saved `SelectionModel`,
    exactly where v0.13 persists them (``nets.<net>`` and
    ``nets.<net>.pair_overrides``). ``overrides`` here carries only the
    unsaved run-level tweaks (`OverrideLevel.RUN_OVERRIDE`), keyed by input
    name and deep-frozen on construction.

    Immutable: the runner receives a scenario and never mutates it, so a
    what-if study can hold several scenarios that differ by one field without
    aliasing.
    """

    analysis_type: str
    selection: SelectionModel
    profile: AnalysisProfile = field(default_factory=AnalysisProfile)
    overrides: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.analysis_type, str) or not self.analysis_type.strip():
            raise ScenarioError("analysis_type must be a non-empty string")
        if not isinstance(self.selection, SelectionModel):
            raise ScenarioError(
                f"selection must be a SelectionModel, not "
                f"{type(self.selection).__name__}"
            )
        if not isinstance(self.profile, AnalysisProfile):
            raise ScenarioError(
                f"profile must be an AnalysisProfile, not "
                f"{type(self.profile).__name__}"
            )
        overrides = freeze_map(self.overrides, ScenarioError, "overrides")
        for key in overrides:
            if not key.strip():
                raise ScenarioError("override names must be non-empty")
        object.__setattr__(self, "overrides", overrides)
