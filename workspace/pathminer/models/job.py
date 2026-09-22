# v0.1
"""pathminer.models.job — headless job state (ARCH-005).

`JobState` is the immutable snapshot of one headless analysis job: what it is
running (`AnalysisScenario`), where it is in its lifecycle (`JobStatus`), how
far along, and — once finished — its `AnalysisResult` or its error. The
headless runner (Session 13) advances a job by producing a *new* `JobState`
rather than mutating one, so the GUI, CLI, and a progress view can each hold and
compare snapshots without racing on shared mutable state (ARCH-005 objective).

This contract carries no threads, queues, timers, or I/O; it is the pure state
value the runner and its observers exchange. Execution and scheduling belong to
the analysis/CLI layers.

Layer contract (ARCH-002): imports the standard library and the sibling
`pathminer.models.scenario` / `pathminer.models.result` contracts only. No Qt,
wx, KiCad, or file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Optional

from pathminer.models.result import AnalysisResult
from pathminer.models.scenario import AnalysisScenario

__all__ = [
    "JobError",
    "JobStatus",
    "JobState",
]


class JobError(ValueError):
    """A job-state contract invariant was violated."""


class JobStatus(str, Enum):
    """Lifecycle state of a headless job.

    ``PENDING`` → ``RUNNING`` → one terminal state (``SUCCEEDED``, ``FAILED``,
    or ``CANCELLED``). The terminal states are grouped by `JobStatus.is_terminal`.
    """

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        """True for a state a job never leaves."""
        return self in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)


@dataclass(frozen=True)
class JobState:
    """An immutable snapshot of one headless analysis job.

    Invariants tie the payload to the status so a snapshot cannot misreport:

    - ``SUCCEEDED`` requires a ``result`` and carries no ``error``.
    - ``FAILED`` requires an ``error`` message and carries no ``result``.
    - ``PENDING`` / ``RUNNING`` / ``CANCELLED`` carry no ``result`` (a run that
      produced a result is ``SUCCEEDED``).
    - ``progress`` is a fraction in ``[0.0, 1.0]``.

    Advance a job with `advance`, which returns a new validated `JobState`.
    """

    job_id: str
    scenario: AnalysisScenario
    status: JobStatus = JobStatus.PENDING
    progress: float = 0.0
    message: str = ""
    result: Optional[AnalysisResult] = None
    error: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.job_id, str) or not self.job_id.strip():
            raise JobError("job_id must be a non-empty string")
        if not isinstance(self.scenario, AnalysisScenario):
            raise JobError(
                f"scenario must be an AnalysisScenario, not "
                f"{type(self.scenario).__name__}"
            )
        if not isinstance(self.status, JobStatus):
            raise JobError(
                f"status must be a JobStatus, not {type(self.status).__name__}"
            )
        if not (0.0 <= self.progress <= 1.0):
            raise JobError("progress must be a fraction in [0.0, 1.0]")
        if self.result is not None and not isinstance(self.result, AnalysisResult):
            raise JobError(
                f"result must be an AnalysisResult or None, not "
                f"{type(self.result).__name__}"
            )
        if self.status is JobStatus.SUCCEEDED:
            if self.result is None:
                raise JobError("a SUCCEEDED job must carry a result")
            if self.error is not None:
                raise JobError("a SUCCEEDED job must not carry an error")
        elif self.status is JobStatus.FAILED:
            if not (self.error or "").strip():
                raise JobError("a FAILED job must carry an error message")
            if self.result is not None:
                raise JobError("a FAILED job must not carry a result")
        else:
            # PENDING / RUNNING / CANCELLED: no result yet.
            if self.result is not None:
                raise JobError(
                    f"a {self.status.value} job must not carry a result "
                    "(a run that produced one is SUCCEEDED)"
                )

    @property
    def is_terminal(self) -> bool:
        """True when the job has reached a state it never leaves."""
        return self.status.is_terminal

    def advance(
        self,
        status: JobStatus,
        *,
        progress: Optional[float] = None,
        message: Optional[str] = None,
        result: Optional[AnalysisResult] = None,
        error: Optional[str] = None,
    ) -> "JobState":
        """Return a new `JobState` in *status*, carrying updated fields.

        Fields left as ``None`` keep their current value, except that reaching
        ``SUCCEEDED`` implies full progress unless *progress* is given. The new
        state is validated by `JobState.__post_init__`, so an illegal transition
        payload (e.g. ``SUCCEEDED`` without a result) raises `JobError`.
        """
        if self.is_terminal:
            raise JobError(
                f"cannot advance a terminal job ({self.status.value})"
            )
        new_progress = self.progress if progress is None else progress
        if status is JobStatus.SUCCEEDED and progress is None:
            new_progress = 1.0
        return replace(
            self,
            status=status,
            progress=new_progress,
            message=self.message if message is None else message,
            result=result,
            error=error,
        )
