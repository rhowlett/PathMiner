# v0.1
"""Tests for pathminer.analysis.jobs (Session 13, ARCH-005 execution layer).

The jobs layer is the progress/cancellation contract the headless runner drives.
These tests cover:

    * ``Cancellation`` as a cooperative, idempotent, thread-safe flag;
    * ``Progress.update`` checkpointing cancellation and clamping its fraction;
    * ``Job`` advancing PENDING -> RUNNING -> {SUCCEEDED, FAILED, CANCELLED} by
      producing new immutable ``JobState`` snapshots and notifying an observer;
    * cancel-before-start and cancel-mid-run both reaching CANCELLED with no
      result;
    * a raising analysis, a wrong-typed return, and a wrong-scenario result all
      reaching FAILED with a message;
    * terminal jobs refusing to run again.
"""

from __future__ import annotations

import threading

import pytest

from pathminer.analysis.jobs import Cancellation, Job, JobCancelled, Progress
from pathminer.models.job import JobError, JobState, JobStatus
from pathminer.models.result import (
    AnalysisResult,
    Confidence,
    ReasonCode,
    Verdict,
)
from pathminer.models.scenario import AnalysisScenario, AnalysisProfile
from pathminer.models.selection import NetSelection, PairRef, SelectionModel

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

ANALYSIS_TYPE = "resistance"


def _scenario(net="NET1"):
    sel = SelectionModel(nets={net: NetSelection(net)})
    return AnalysisScenario(analysis_type=ANALYSIS_TYPE, selection=sel,
                            profile=AnalysisProfile())


def _result_for(scenario, run_id="run-1", ohms=1.0):
    return AnalysisResult(
        run_id=run_id,
        analysis_type=scenario.analysis_type,
        scenario=scenario,
        verdict=Verdict((ReasonCode.PASS,)),
        metrics={"R": ohms},
        units={"R": "Ω"},
        confidence=Confidence.MEDIUM,
    )


def _ok_work(result):
    def work(scenario, progress):
        progress.update(0.5, "halfway")
        return result
    return work


# ---------------------------------------------------------------------------
# Cancellation
# ---------------------------------------------------------------------------


def test_cancellation_flag_and_idempotent():
    c = Cancellation()
    assert c.cancelled is False
    c.cancel()
    assert c.cancelled is True
    c.cancel()                       # idempotent
    assert c.cancelled is True


def test_cancellation_raise_if_cancelled():
    c = Cancellation()
    c.raise_if_cancelled()           # does nothing when not cancelled
    c.cancel()
    with pytest.raises(JobCancelled):
        c.raise_if_cancelled()


# ---------------------------------------------------------------------------
# Progress
# ---------------------------------------------------------------------------


def test_progress_update_publishes_and_checks_cancel():
    c = Cancellation()
    published = []
    p = Progress(c, lambda frac, msg: published.append((frac, msg)))
    p.update(0.25, "quarter")
    assert published == [(0.25, "quarter")]
    c.cancel()
    with pytest.raises(JobCancelled):
        p.update(0.5, "half")        # raises BEFORE publishing
    assert published == [(0.25, "quarter")]


def test_progress_update_clamps_fraction():
    published = []
    p = Progress(Cancellation(), lambda frac, msg: published.append(frac))
    p.update(1.5, "over")
    p.update(-0.2, "under")
    assert published == [1.0, 0.0]


def test_progress_raise_if_cancelled():
    c = Cancellation()
    p = Progress(c, lambda frac, msg: None)
    p.raise_if_cancelled()
    c.cancel()
    with pytest.raises(JobCancelled):
        p.raise_if_cancelled()


# ---------------------------------------------------------------------------
# Job lifecycle
# ---------------------------------------------------------------------------


def test_job_starts_pending():
    scen = _scenario()
    job = Job("job-1", scen, _ok_work(_result_for(scen)))
    assert job.state.status is JobStatus.PENDING
    assert job.state.job_id == "job-1"


def test_job_run_succeeds_with_result():
    scen = _scenario()
    result = _result_for(scen)
    snaps = []
    job = Job("job-1", scen, _ok_work(result), observer=snaps.append)
    final = job.run()
    assert final.status is JobStatus.SUCCEEDED
    assert final.result is result
    assert final.progress == 1.0
    # Observer saw the full progression ending SUCCEEDED.
    statuses = [s.status for s in snaps]
    assert statuses[0] is JobStatus.RUNNING
    assert statuses[-1] is JobStatus.SUCCEEDED
    # Progress is non-decreasing across RUNNING snapshots.
    running = [s.progress for s in snaps if s.status is JobStatus.RUNNING]
    assert running == sorted(running)


def test_job_run_returns_same_as_state():
    scen = _scenario()
    job = Job("j", scen, _ok_work(_result_for(scen)))
    final = job.run()
    assert final is job.state


def test_job_cancel_before_start():
    scen = _scenario()
    ran = {"did": False}

    def work(scenario, progress):
        ran["did"] = True
        return _result_for(scenario)

    job = Job("job-1", scen, work)
    job.cancel()
    final = job.run()
    assert final.status is JobStatus.CANCELLED
    assert final.result is None
    assert ran["did"] is False               # work never ran


def test_job_cancel_mid_run_via_observer():
    """An observer that cancels after the first progress tick stops the batch."""
    scen = _scenario()
    done = {"units": 0}

    def work(scenario, progress):
        for i in range(5):
            progress.update(0.1 * (i + 1), f"unit {i}")
            done["units"] += 1
        return _result_for(scenario)

    seen = []

    def observer(state):
        seen.append(state.status)
        if state.status is JobStatus.RUNNING and state.progress >= 0.1:
            job.cancel()                     # cancel after the first real tick

    job = Job("job-1", scen, work, observer=observer)
    final = job.run()
    assert final.status is JobStatus.CANCELLED
    assert final.result is None
    assert done["units"] < 5                  # stopped before finishing the batch


def test_job_cancel_requested_during_work_wins_over_success():
    """A cancel requested while working (no checkpoint) still wins over a result."""
    scen = _scenario()

    def work(scenario, progress):
        job.cancel()                          # request cancel, then finish anyway
        return _result_for(scenario)

    job = Job("job-1", scen, work)
    final = job.run()
    assert final.status is JobStatus.CANCELLED
    assert final.result is None


def test_job_work_raises_becomes_failed():
    scen = _scenario()

    def work(scenario, progress):
        raise RuntimeError("boom")

    final = Job("job-1", scen, work).run()
    assert final.status is JobStatus.FAILED
    assert "boom" in (final.error or "")
    assert "RuntimeError" in (final.error or "")
    assert final.result is None


def test_job_wrong_return_type_becomes_failed():
    scen = _scenario()
    final = Job("job-1", scen, lambda s, p: "not a result").run()
    assert final.status is JobStatus.FAILED
    assert "AnalysisResult" in (final.error or "")


def test_job_wrong_scenario_result_becomes_failed():
    scen = _scenario("NET1")
    other = _scenario("NET2")
    final = Job("job-1", scen, lambda s, p: _result_for(other)).run()
    assert final.status is JobStatus.FAILED
    assert "different scenario" in (final.error or "")


def test_job_cannot_run_twice():
    scen = _scenario()
    job = Job("job-1", scen, _ok_work(_result_for(scen)))
    job.run()
    with pytest.raises(JobError):
        job.run()


def test_job_snapshots_are_independent():
    """Each JobState snapshot is a distinct immutable object (no shared mutation)."""
    scen = _scenario()
    snaps = []
    Job("job-1", scen, _ok_work(_result_for(scen)), observer=snaps.append).run()
    # Distinct snapshots, and all frozen (assignment rejected).
    assert len({id(s) for s in snaps}) == len(snaps)
    with pytest.raises(Exception):
        snaps[0].status = JobStatus.FAILED   # frozen dataclass


def test_job_default_cancellation_created():
    scen = _scenario()
    job = Job("job-1", scen, _ok_work(_result_for(scen)))
    assert isinstance(job.cancellation, Cancellation)


# ---------------------------------------------------------------------------
# Observer-exception isolation (coordinator group 2)
# ---------------------------------------------------------------------------


def _raise_on(statuses):
    """An observer that raises when the job reaches any status in *statuses*."""
    def observer(state):
        if state.status in statuses:
            raise RuntimeError(f"observer boom at {state.status.value}")
    return observer


def test_observer_exception_on_initial_running_does_not_strand_job():
    """An observer raising on the first RUNNING event must not strand the job."""
    scen = _scenario()
    result = _result_for(scen)
    ran = {"did": False}

    def work(scenario, progress):
        ran["did"] = True
        return result

    job = Job("job-1", scen, work, observer=_raise_on({JobStatus.RUNNING}))
    final = job.run()                               # must not raise
    assert ran["did"] is True                       # work still executed
    assert final.status is JobStatus.SUCCEEDED
    assert final.result is result
    assert job.observer_errors                       # the failure is recorded, not lost


def test_observer_exception_on_terminal_event_recorded():
    """An observer raising on the terminal event leaves a truthful terminal state."""
    scen = _scenario()
    job = Job("job-1", scen, _ok_work(_result_for(scen)),
              observer=_raise_on({JobStatus.SUCCEEDED}))
    final = job.run()
    assert final.status is JobStatus.SUCCEEDED
    assert any("succeeded" in e for e in job.observer_errors)


def test_observer_exception_on_progress_event_does_not_fail_job():
    """A progress-tick observer failure neither fails nor stalls the computation."""
    scen = _scenario()
    job = Job("job-1", scen, _ok_work(_result_for(scen)),
              observer=_raise_on({JobStatus.RUNNING}))
    final = job.run()
    assert final.status is JobStatus.SUCCEEDED
    # Both the "started" RUNNING and the 0.5 progress RUNNING raised.
    assert len(job.observer_errors) >= 2


# ---------------------------------------------------------------------------
# Concurrent start (coordinator group 2): the PENDING->RUNNING claim is atomic
# ---------------------------------------------------------------------------


def test_concurrent_start_runs_work_at_most_once():
    """Two callers entering run() together: exactly one runs the work."""
    scen = _scenario()
    result = _result_for(scen)
    runs = {"n": 0}
    run_lock = threading.Lock()
    barrier = threading.Barrier(2)

    def work(scenario, progress):
        with run_lock:
            runs["n"] += 1
        return result

    job = Job("job-1", scen, work)
    outcomes = []
    errors = []

    def caller():
        barrier.wait()                              # both arrive at run() together
        try:
            outcomes.append(job.run().status)
        except Exception as exc:                    # the loser raises JobError
            errors.append(type(exc).__name__)

    threads = [threading.Thread(target=caller) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert runs["n"] == 1                            # work executed exactly once
    assert outcomes == [JobStatus.SUCCEEDED]
    assert errors == ["JobError"]
