# v0.1
"""pathminer.analysis.jobs — cancellable headless job execution (ARCH-005 / ARCH-007).

Session 13. ``pathminer.models.job`` defines the pure, immutable
:class:`~pathminer.models.job.JobState` snapshot and its legal transitions but
"carries no threads, queues, timers, or I/O; … Execution and scheduling belong
to the analysis/CLI layers." This module is that execution layer: it advances a
job by *producing new* :class:`JobState` snapshots (never mutating one) and
supplies the progress/cancellation contract a headless analysis cooperates with.

The three pieces:

- :class:`Cancellation` — a thread-safe cooperative cancel flag. ``cancel()`` may
  be called from any thread (a GUI cancel button, a timeout watchdog, or the
  work's own observer); the running analysis cooperates by checking it.
- :class:`Progress` — the handle a running analysis is given. ``update(fraction,
  message)`` publishes progress *and* checkpoints cancellation (it raises
  :class:`JobCancelled` if a cancel was requested), so a long batch is
  interruptible between units of work without the analysis knowing about jobs.
- :class:`Job` — drives one analysis through
  ``PENDING → RUNNING → {SUCCEEDED, FAILED, CANCELLED}``, enforcing
  :data:`~pathminer.models.job.ALLOWED_TRANSITIONS` (via ``JobState.advance``)
  and notifying an observer with each new snapshot. A cancel requested before
  the run starts yields ``CANCELLED`` without ever running the work; a cancel
  observed at any point before the result is committed wins over a success.

Layer contract (ARCH-002): analysis layer — standard library plus the
``pathminer.models`` contracts only. No Qt, no wx, no file I/O.
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

from pathminer.models.job import JobError, JobState, JobStatus
from pathminer.models.result import AnalysisResult
from pathminer.models.scenario import AnalysisScenario

__all__ = [
    "JobCancelled",
    "Cancellation",
    "Progress",
    "ProgressObserver",
    "Work",
    "Job",
]


# A runner analysis function: given the scenario and a progress handle, compute
# a result (or raise). Kept here so jobs/runner share one signature.
Work = Callable[[AnalysisScenario, "Progress"], AnalysisResult]

# Notified with every new JobState snapshot a Job produces.
ProgressObserver = Callable[[JobState], None]


class JobCancelled(Exception):
    """Raised inside a running analysis when a cancellation has been requested.

    Raised by :meth:`Progress.update` / :meth:`Progress.raise_if_cancelled` so a
    cooperative analysis unwinds cleanly; :class:`Job` catches it and moves the
    job to ``CANCELLED``. It is control flow, not a failure — a job that raises
    it is *cancelled*, not *failed*.
    """


class Cancellation:
    """A thread-safe cooperative cancellation flag.

    One per job. ``cancel()`` is idempotent and callable from any thread. The
    running analysis cooperates by calling :meth:`raise_if_cancelled` (or the
    :class:`Progress` checkpoints), so cancellation is prompt between units of
    work and never interrupts a half-written computation.
    """

    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise JobCancelled()


class Progress:
    """The progress/cancellation handle handed to a running analysis.

    ``update(fraction, message)`` publishes a progress snapshot (the job advances
    ``RUNNING → RUNNING`` and the observer is notified) and checkpoints
    cancellation: if a cancel was requested, it raises :class:`JobCancelled`
    *before* publishing, so no further work is done. *fraction* is clamped to
    ``[0.0, 1.0]`` so a reporting slip never turns into a job-state error.
    """

    __slots__ = ("_cancellation", "_sink")

    def __init__(
        self,
        cancellation: Cancellation,
        sink: Callable[[float, str], None],
    ) -> None:
        self._cancellation = cancellation
        self._sink = sink

    @property
    def cancelled(self) -> bool:
        return self._cancellation.cancelled

    def raise_if_cancelled(self) -> None:
        """Raise :class:`JobCancelled` if a cancel has been requested."""
        self._cancellation.raise_if_cancelled()

    def update(self, fraction: float, message: str = "") -> None:
        """Checkpoint cancellation, then publish a progress snapshot."""
        self._cancellation.raise_if_cancelled()
        frac = 0.0 if fraction < 0.0 else (1.0 if fraction > 1.0 else float(fraction))
        self._sink(frac, message)


class Job:
    """Drives one headless analysis through its :class:`JobState` lifecycle.

    Construct with a ``job_id``, the :class:`AnalysisScenario` to run, and the
    analysis *work* (a :data:`Work` callable). Call :meth:`run` to execute
    synchronously; the job advances itself and notifies *observer* with each new
    snapshot. :meth:`cancel` requests cancellation from any thread.
    """

    def __init__(
        self,
        job_id: str,
        scenario: AnalysisScenario,
        work: Work,
        *,
        observer: Optional[ProgressObserver] = None,
        cancellation: Optional[Cancellation] = None,
    ) -> None:
        self._work = work
        self._observer = observer
        self._cancellation = cancellation or Cancellation()
        self._lock = threading.Lock()
        self._state = JobState(job_id=job_id, scenario=scenario)  # PENDING
        self._observer_errors: list = []

    # -- observation ---------------------------------------------------------

    @property
    def state(self) -> JobState:
        with self._lock:
            return self._state

    @property
    def cancellation(self) -> Cancellation:
        return self._cancellation

    @property
    def observer_errors(self) -> tuple:
        """Messages for any exceptions the observer raised, in order.

        Observer callbacks are side-channels: a raising observer is isolated so
        it can never corrupt or strand the job's state machine. Its error is
        recorded here instead of propagating out of :meth:`run`.
        """
        return tuple(self._observer_errors)

    def cancel(self) -> None:
        """Request cancellation; honoured at the next progress checkpoint, or
        before the run starts."""
        self._cancellation.cancel()

    def _write(self, new_state: JobState) -> JobState:
        """Assign the new state under the lock (no notification)."""
        with self._lock:
            self._state = new_state
        return new_state

    def _notify(self, state: JobState) -> None:
        """Notify the observer OUTSIDE the state lock, isolating its failures.

        Kept out of the lock so an observer may read ``state`` or call
        :meth:`cancel` without deadlocking; wrapped so an observer exception
        never propagates into the state machine (coordinator group 2).
        """
        observer = self._observer
        if observer is None:
            return
        try:
            observer(state)
        except Exception as exc:  # noqa: BLE001 — observers must not strand a job
            self._observer_errors.append(f"{type(exc).__name__}: {exc}")

    def _set(self, new_state: JobState) -> JobState:
        self._write(new_state)
        self._notify(new_state)
        return new_state

    def _report(self, fraction: float, message: str) -> None:
        current = self.state
        self._set(current.advance(JobStatus.RUNNING, progress=fraction, message=message))

    # -- execution -----------------------------------------------------------

    def run(self) -> JobState:
        """Execute the analysis and return the terminal :class:`JobState`.

        ``PENDING → RUNNING → {SUCCEEDED, FAILED, CANCELLED}``:

        - a cancel requested before start → ``CANCELLED`` (the work never runs);
        - :class:`JobCancelled`, or a cancel observed before the result is
          committed → ``CANCELLED`` (the result is discarded);
        - any other exception, a non-``AnalysisResult`` return, or a result for
          the wrong scenario → ``FAILED`` with a message;
        - otherwise → ``SUCCEEDED`` with the result.

        The ``PENDING → RUNNING`` claim is atomic under the state lock, so two
        concurrent callers cannot both execute the work: the loser sees a
        non-``PENDING`` state and raises :class:`JobError` (coordinator group 2).
        Observer failures are isolated (see :attr:`observer_errors`) and never
        strand the job.
        """
        # Atomically claim the job: read PENDING and publish RUNNING (or
        # CANCELLED) under one lock, so exactly one caller runs the work.
        with self._lock:
            current = self._state
            if current.is_terminal:
                raise JobError(f"cannot run a terminal job ({current.status.value})")
            if current.status is not JobStatus.PENDING:
                raise JobError(f"job is already {current.status.value}")
            if self._cancellation.cancelled:
                claimed = current.advance(
                    JobStatus.CANCELLED, message="cancelled before start")
                pre_cancelled = True
            else:
                claimed = current.advance(
                    JobStatus.RUNNING, progress=0.0, message="started")
                pre_cancelled = False
            self._state = claimed
        self._notify(claimed)                       # observer outside the lock
        if pre_cancelled:
            return claimed

        progress = Progress(self._cancellation, self._report)
        try:
            result = self._work(self.state.scenario, progress)
        except JobCancelled:
            return self._set(self.state.advance(JobStatus.CANCELLED, message="cancelled"))
        except Exception as exc:  # noqa: BLE001 — any work failure becomes FAILED
            return self._set(self.state.advance(
                JobStatus.FAILED, error=f"{type(exc).__name__}: {exc}"))

        # A cancel observed any time before the result is committed wins.
        if self._cancellation.cancelled:
            return self._set(self.state.advance(JobStatus.CANCELLED, message="cancelled"))
        if not isinstance(result, AnalysisResult):
            return self._set(self.state.advance(
                JobStatus.FAILED,
                error="analysis did not return an AnalysisResult "
                      f"(got {type(result).__name__})"))
        if result.scenario != self.state.scenario:
            return self._set(self.state.advance(
                JobStatus.FAILED,
                error="analysis returned a result for a different scenario"))
        return self._set(self.state.advance(JobStatus.SUCCEEDED, result=result))
