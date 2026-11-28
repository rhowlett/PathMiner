# v0.1
"""pathminer.storage.provenance — tagging a persisted assumption with its
origin (DATA-007; project specification S9.7-S9.9, S9.11).

DATA-007: "Store analysis assumptions with provenance. Mark each value as
board-derived, project default, library-derived, user override, or run
override." Done-when: "result and report views can show the effective value
and its origin."

This is deliberately a different, storage-layer taxonomy from
`pathminer.models.scenario.OverrideLevel` (Session 09), not a restatement of
it:

- `OverrideLevel` (`SCHEMA_DEFAULT` .. `RUN_OVERRIDE`) names the six rungs of
  the *scenario fabrication/operating-point override cascade* and is owned by
  the domain-contract layer (`AnalysisScenario`/`AnalysisProfile` resolve
  against it; out of this session's write scope).
- `ProvenanceSource` here names the five categories project specification
  S9.7-S9.9 actually uses for a captured-path/component-model assumption's
  origin — including `BOARD_DERIVED` (read straight off the board's own
  geometry/stackup) and `LIBRARY_DERIVED` (S9.9: "PathMiner shall copy the
  resolved model and provenance into the project snapshot"), neither of
  which has an `OverrideLevel` rung, since they are not part of that
  cascade at all.

A value's provenance must survive a save/reload (S9.7's `"provenance":
"2S pack DCIR at 50% SoC, 25 C"` strings, S9.8's `"provenance": {"type":
"datasheet", "revision": "Rev G"}`), so this module also carries the
`document <-> contract` conversion for one tagged value — the same
responsibility `pathminer.storage.schema` carries for the larger documents
those values live inside.

Layer contract (ARCH-002): imports the standard library and sibling
`pathminer.models.selection` (for the shared `freeze` helper) only. No Qt,
wx, KiCad, file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Mapping

from pathminer.models.selection import freeze

__all__ = [
    "ProvenanceError",
    "ProvenanceSource",
    "PROVENANCE_SOURCE_LABELS",
    "Provenance",
    "EffectiveAssumption",
    "provenance_to_document",
    "provenance_from_document",
    "assumption_to_document",
    "assumption_from_document",
]


class ProvenanceError(ValueError):
    """A provenance contract invariant was violated."""


class ProvenanceSource(str, Enum):
    """Where a persisted analysis assumption's effective value came from
    (DATA-007's exact five categories).

    A `str` member so a `Provenance` serializes to/from JSON as this token
    verbatim, matching the pattern already used for schema-backed string
    enums (e.g. `pathminer.models.scenario.HoleConvention`).
    """

    BOARD_DERIVED = "board_derived"
    PROJECT_DEFAULT = "project_default"
    LIBRARY_DERIVED = "library_derived"
    USER_OVERRIDE = "user_override"
    RUN_OVERRIDE = "run_override"


PROVENANCE_SOURCE_LABELS: Mapping["ProvenanceSource", str] = {
    ProvenanceSource.BOARD_DERIVED: "board-derived",
    ProvenanceSource.PROJECT_DEFAULT: "project default",
    ProvenanceSource.LIBRARY_DERIVED: "library-derived",
    ProvenanceSource.USER_OVERRIDE: "user override",
    ProvenanceSource.RUN_OVERRIDE: "run override",
}
"""Human-readable label for each `ProvenanceSource`, verbatim from DATA-007's
own wording — the string a result/report view renders next to the value."""


@dataclass(frozen=True)
class Provenance:
    """Where one assumption came from, plus an optional free-text detail —
    S9.7's `"2S pack DCIR at 50% SoC, 25 C"`, or S9.8's structured
    `{"type": "datasheet", "revision": "Rev G"}` flattened to one string by
    the caller before this is constructed (this contract carries the
    detail, it does not impose its shape)."""

    source: ProvenanceSource
    detail: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.source, ProvenanceSource):
            try:
                object.__setattr__(self, "source", ProvenanceSource(self.source))
            except ValueError as exc:
                raise ProvenanceError(
                    f"source must be a ProvenanceSource (or one of its "
                    f"values), not {self.source!r}"
                ) from exc
        if not isinstance(self.detail, str):
            raise ProvenanceError("detail must be a string")

    @property
    def label(self) -> str:
        """The human-readable origin label a report/result view renders
        (DATA-007 Done-when: "...can show the effective value and its
        origin")."""
        return PROVENANCE_SOURCE_LABELS[self.source]


@dataclass(frozen=True)
class EffectiveAssumption:
    """A resolved analysis-assumption value tagged with the `Provenance`
    that supplied it (DATA-007).

    ``value`` is deep-frozen on construction with the same `freeze` helper
    `pathminer.models.scenario.EffectiveValue` uses, so neither contract
    aliases caller-owned mutable state.
    """

    value: Any
    provenance: Provenance

    def __post_init__(self) -> None:
        if not isinstance(self.provenance, Provenance):
            raise ProvenanceError(
                f"provenance must be a Provenance, not "
                f"{type(self.provenance).__name__}"
            )
        object.__setattr__(
            self, "value", freeze(self.value, ProvenanceError, "value")
        )

    @property
    def label(self) -> str:
        return self.provenance.label

    def describe(self) -> str:
        """A one-line ``"value (origin)"`` string a result/report view can
        show verbatim (DATA-007 Done-when)."""
        detail = f" -- {self.provenance.detail}" if self.provenance.detail else ""
        return f"{self.value!r} ({self.label}{detail})"


def provenance_to_document(provenance: Provenance) -> Dict[str, Any]:
    """`Provenance` -> the JSON-embeddable shape (``{"source": ...,
    "detail": ...}``) a persisted assumption carries alongside its value.
    ``detail`` is omitted entirely when empty, matching the schema layer's
    convention of never writing an explicit empty value for an absent
    field."""
    document: Dict[str, Any] = {"source": provenance.source.value}
    if provenance.detail:
        document["detail"] = provenance.detail
    return document


def provenance_from_document(document: Mapping[str, Any]) -> Provenance:
    """The inverse of `provenance_to_document`."""
    try:
        source = document["source"]
    except KeyError as exc:
        raise ProvenanceError("provenance document is missing 'source'") from exc
    return Provenance(source=source, detail=document.get("detail", ""))


def assumption_to_document(assumption: EffectiveAssumption) -> Dict[str, Any]:
    """`EffectiveAssumption` -> the JSON-embeddable shape a persisted
    document carries for one tagged value."""
    return {
        "value": assumption.value,
        "provenance": provenance_to_document(assumption.provenance),
    }


def assumption_from_document(document: Mapping[str, Any]) -> EffectiveAssumption:
    """The inverse of `assumption_to_document`."""
    try:
        value = document["value"]
        provenance_doc = document["provenance"]
    except KeyError as exc:
        raise ProvenanceError(f"assumption document is missing {exc}") from exc
    return EffectiveAssumption(
        value=value, provenance=provenance_from_document(provenance_doc)
    )
