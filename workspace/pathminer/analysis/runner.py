# v0.1
"""pathminer.analysis.runner — the headless analysis service (ARCH-005 / ARCH-007).

Session 13. The runner is GUI-independent orchestration: it holds a registry of
analysis functions keyed by analysis type, turns an
:class:`~pathminer.models.scenario.AnalysisScenario` into a cancellable
:class:`~pathminer.analysis.jobs.Job`, and runs it to a terminal
:class:`~pathminer.models.job.JobState`, streaming progress snapshots to an
observer. ARCH-005 objective: "the GUI edits a scenario and hands it to the same
runner" — so the GUI, CLI (Session 15), and tests all execute analyses through
this one service rather than each re-implementing the run loop.

The runner carries no GUI, threads of its own, or I/O. It composes the pieces
Session 13 owns: the cancellable :class:`Job` / progress contract
(``pathminer.analysis.jobs``) and the factorization-reusing resistance service
(``pathminer.analysis.resistance``). An analysis function is any
``work(scenario, progress) -> AnalysisResult`` — for resistance, build one with
``pathminer.analysis.resistance.make_resistance_analysis`` and register it.

Layer contract (ARCH-002): analysis layer — standard library plus the
``pathminer.models`` contracts and sibling analysis modules only. No Qt, no wx,
no file I/O.
"""

from __future__ import annotations

import uuid
from typing import Dict, Optional

from pathminer.models.job import JobState
from pathminer.models.scenario import AnalysisScenario

from .jobs import Cancellation, Job, ProgressObserver, Work

__all__ = [
    "RunnerError",
    "AnalysisRunner",
]


class RunnerError(ValueError):
    """A runner configuration or dispatch error (unknown/duplicate analysis type)."""


class AnalysisRunner:
    """A registry of analysis functions and the headless executor for them.

    Register an analysis for an analysis type with :meth:`register`; create a
    cancellable :class:`Job` for a scenario with :meth:`create_job`; or run a
    scenario to its terminal :class:`JobState` in one call with :meth:`run`. The
    analysis type is taken from ``scenario.analysis_type``, so a scenario always
    reaches the analysis built for it.
    """

    def __init__(self) -> None:
        self._analyses: Dict[str, Work] = {}

    # -- registration --------------------------------------------------------

    def register(self, analysis_type: str, analysis: Work) -> None:
        """Register *analysis* (a ``work(scenario, progress) -> AnalysisResult``)
        for *analysis_type*. Re-registering the same type raises
        :class:`RunnerError` so a double-registration is caught, not silently
        shadowed."""
        if not isinstance(analysis_type, str) or not analysis_type.strip():
            raise RunnerError("analysis_type must be a non-empty string")
        if not callable(analysis):
            raise RunnerError("analysis must be callable")
        if analysis_type in self._analyses:
            raise RunnerError(f"analysis_type {analysis_type!r} is already registered")
        self._analyses[analysis_type] = analysis

    def unregister(self, analysis_type: str) -> None:
        """Remove the analysis for *analysis_type* (raises if absent)."""
        if analysis_type not in self._analyses:
            raise RunnerError(f"no analysis registered for {analysis_type!r}")
        del self._analyses[analysis_type]

    def registered(self) -> tuple:
        """The registered analysis types, sorted."""
        return tuple(sorted(self._analyses))

    def analysis_for(self, analysis_type: str) -> Work:
        """The analysis function for *analysis_type* (raises if unregistered)."""
        try:
            return self._analyses[analysis_type]
        except KeyError:
            raise RunnerError(
                f"no analysis registered for {analysis_type!r}; "
                f"registered: {self.registered()}"
            ) from None

    # -- execution -----------------------------------------------------------

    def create_job(
        self,
        scenario: AnalysisScenario,
        *,
        job_id: Optional[str] = None,
        observer: Optional[ProgressObserver] = None,
        cancellation: Optional[Cancellation] = None,
    ) -> Job:
        """Create (but do not run) a :class:`Job` for *scenario*.

        The analysis is resolved from ``scenario.analysis_type`` up front, so an
        unknown type raises :class:`RunnerError` before any job exists. The
        returned job can be run on this thread (``job.run()``) and cancelled from
        another (``job.cancel()``). *job_id* defaults to a fresh, volatile id.
        """
        if not isinstance(scenario, AnalysisScenario):
            raise RunnerError(
                f"scenario must be an AnalysisScenario, not {type(scenario).__name__}"
            )
        work = self.analysis_for(scenario.analysis_type)
        jid = job_id or f"job-{uuid.uuid4().hex[:12]}"
        return Job(
            jid, scenario, work, observer=observer, cancellation=cancellation
        )

    def run(
        self,
        scenario: AnalysisScenario,
        *,
        job_id: Optional[str] = None,
        observer: Optional[ProgressObserver] = None,
        cancellation: Optional[Cancellation] = None,
    ) -> JobState:
        """Create and run a job for *scenario*; return the terminal
        :class:`JobState` (``SUCCEEDED``, ``FAILED``, or ``CANCELLED``)."""
        return self.create_job(
            scenario, job_id=job_id, observer=observer, cancellation=cancellation
        ).run()
