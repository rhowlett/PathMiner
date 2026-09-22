# v0.1
"""pathminer.models.scenario — analysis profile and scenario (ARCH-005).

Two contracts from project specification S7.4:

- `AnalysisProfile` — the *reusable* defaults a project or user saves and
  re-applies: fabrication reference, ambient/environment, source/load defaults,
  solver + mesh policy, warning/verdict thresholds, and model-confidence
  requirements.
- `AnalysisScenario` — a *run-specific* application of one profile to one
  `SelectionModel`, with optional net/pair overrides. A scenario is what the
  headless runner and CLI actually execute; the GUI edits a scenario and hands
  it to the same runner (ARCH-005 objective).

The specification also fixes a precise override precedence (S7.4): a value may
be supplied at any of six levels, and "the effective result shall identify
which level supplied each value." `OverrideLevel` names those levels in
priority order and `EffectiveValue` pairs a resolved value with the level that
won, so a result can report provenance without re-deriving it. This is the
serialization-neutral shape of the "override-source fields" the Refactor &
Development Plan M2 calls for; the storage layer binds it to JSON (Session 10).

This module carries defaults as neutral values and mappings only. It applies no
physics and imposes no numeric threshold values of its own — thresholds and
fabrication constants stay owned by the electrical core / schema layers so
there is a single source for each formula and default (acceptance gate: "No
duplicated formula/state source").

Layer contract (ARCH-002): imports the standard library and the sibling
`pathminer.models.selection` contract only. No Qt, wx, KiCad, or file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Mapping, Optional

from pathminer.models.selection import SelectionModel

__all__ = [
    "ScenarioError",
    "OverrideLevel",
    "EffectiveValue",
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
    4. `NET_OVERRIDE`    — a per-net override.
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
    without the reader re-running the override cascade.
    """

    value: Any
    source: OverrideLevel

    def __post_init__(self) -> None:
        if not isinstance(self.source, OverrideLevel):
            raise ScenarioError(
                f"source must be an OverrideLevel, not {type(self.source).__name__}"
            )


@dataclass(frozen=True)
class AnalysisProfile:
    """Reusable analysis defaults (project specification S7.4).

    Every field is optional so a profile may pin only the values it cares about
    and leave the rest to lower-precedence levels (schema/project defaults). The
    fields are the S7.4 categories:

    - ``fabrication_ref`` — named fabrication reference (or ``None`` to use the
      project/schema fabrication default).
    - ``ambient_c`` — ambient temperature in °C.
    - ``source_voltage_v`` / ``current_a`` — source and load defaults.
    - ``solver_backend`` — solver-policy hint (``"auto"``/``"dense"``/``"cg"``/
      ``"scipy"``); the core dispatcher remains the authority on backend
      selection, this only expresses a preference.
    - ``zone_model`` / ``mesh_pitch_mm`` — pour meshing controls
      (``"none"``/``"ladder"``/``"mesh"``).
    - ``thresholds`` — named warning/verdict thresholds (e.g. imbalance bands).
      A free mapping so a profile can override any band the calculation layer
      defines without this contract hard-coding band values.
    - ``min_confidence`` — required model-confidence label, or ``None`` for no
      floor.

    ``name`` labels the profile for the UI/CLI; it is not an identity key.
    """

    name: str = ""
    fabrication_ref: Optional[str] = None
    ambient_c: Optional[float] = None
    source_voltage_v: Optional[float] = None
    current_a: Optional[float] = None
    solver_backend: Optional[str] = None
    zone_model: Optional[str] = None
    mesh_pitch_mm: Optional[float] = None
    thresholds: Mapping[str, float] = field(default_factory=dict)
    min_confidence: Optional[str] = None

    def __post_init__(self) -> None:
        if self.current_a is not None and self.current_a < 0:
            raise ScenarioError("current_a must be non-negative")
        if self.mesh_pitch_mm is not None and self.mesh_pitch_mm <= 0:
            raise ScenarioError("mesh_pitch_mm must be positive when set")
        if self.ambient_c is not None and self.ambient_c < -273.15:
            raise ScenarioError("ambient_c must be at or above absolute zero")


@dataclass(frozen=True)
class AnalysisScenario:
    """A profile applied to a selection for one run (project specification S7.4).

    A scenario is the executable unit: it names the analysis type, the
    `SelectionModel` to run, and the `AnalysisProfile` whose defaults apply.
    ``overrides`` carries run-level (unsaved) value overrides keyed by name;
    they sit at `OverrideLevel.RUN_OVERRIDE`, above the profile. Net- and
    pair-level overrides live inside the `SelectionModel`; this mapping is for
    the unsaved run tweaks that do not belong in a saved selection.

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
