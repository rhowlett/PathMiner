# v0.1
"""pathminer.report.selection — immutable run selection (AUTO-005).

AUTO-005 Done-when: "changing a report never mutates the source analysis
run." `ImmutableRunStore` is the one place a report generator reaches a run's
:class:`~pathminer.models.result.AnalysisResult`: a run is selected (``put``)
exactly once by its ``run_id`` and is never replaced, and every read
(``get``/``select``) hands back the identical, already-frozen object -- never
a copy a caller could mistake for an independent, mutable one.

The guarantee has two layers:

1. `AnalysisResult` is itself a frozen dataclass of frozen/deep-frozen
   contracts (Session 09) -- there is no attribute path to rewrite in place.
2. This store additionally refuses to let a *second* call replace a run_id
   already selected, so "generate another report for this run" and "replace
   the run's recorded result" can never be confused at the API boundary --
   the latter has no method here at all.

Layer contract (ARCH-002): imports ``pathminer.models.result`` and the
standard library only. No Qt, no wx, no KiCad, no file I/O -- this module
holds runs in memory; where they came from (a live job, a loaded bundle) is
the caller's concern.
"""

from __future__ import annotations

from typing import Dict, Tuple

from pathminer.models.result import AnalysisResult

__all__ = ["RunSelectionError", "ImmutableRunStore"]


class RunSelectionError(ValueError):
    """A run-selection invariant was violated (duplicate or unknown run_id)."""


class ImmutableRunStore:
    """Runs available for reporting, keyed by their immutable ``run_id``."""

    def __init__(self) -> None:
        self._runs: Dict[str, AnalysisResult] = {}

    def put(self, result: AnalysisResult) -> None:
        """Select *result* for reporting under its own ``run_id``.

        Raises `RunSelectionError` when ``run_id`` is already selected --
        selecting a run is a one-time act, never a replacement (AUTO-005).
        """
        if not isinstance(result, AnalysisResult):
            raise RunSelectionError(
                f"result must be an AnalysisResult, not {type(result).__name__}"
            )
        if result.run_id in self._runs:
            raise RunSelectionError(
                f"run {result.run_id!r} is already selected; selecting a run "
                "never replaces it (AUTO-005) -- choose a new run_id instead"
            )
        self._runs[result.run_id] = result

    def select(self, run_id: str) -> AnalysisResult:
        """The `AnalysisResult` selected under *run_id* -- the identical
        object `put` stored, never a copy. Raises `RunSelectionError` when
        *run_id* has not been selected."""
        try:
            return self._runs[run_id]
        except KeyError as exc:
            raise RunSelectionError(f"run {run_id!r} has not been selected") from exc

    def run_ids(self) -> Tuple[str, ...]:
        return tuple(sorted(self._runs))

    def __contains__(self, run_id: str) -> bool:
        return run_id in self._runs

    def __len__(self) -> int:
        return len(self._runs)
