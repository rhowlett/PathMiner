# v0.1
"""Tests for pathminer.analysis.runner (Session 13, ARCH-005 / ARCH-007 / PWR-002).

The runner is the GUI-independent analysis service: it registers analysis
functions by analysis type, turns a scenario into a cancellable job, and runs it
to a terminal JobState. These tests cover:

    * registration, duplicate/unknown-type errors, and dispatch by
      ``scenario.analysis_type``;
    * an end-to-end resistance run built with ``make_resistance_analysis``,
      whose result carries the model-selection reason and warnings (PWR-002
      "show the reason") with units and a solver report;
    * one run factoring the net once and back-solving every pair (ARCH-007);
    * the factorization cache reused across two runs of the same effective model;
    * progress snapshots, determinism with a fixed run id, cancellation, and
      failure propagation.
"""

from __future__ import annotations

import pytest

from pathminer.analysis.model_selection import select_model
from pathminer.analysis.resistance import (
    RESISTANCE_ANALYSIS_TYPE,
    FactorizationCache,
    effective_model_key,
    make_resistance_analysis,
    network_fingerprint,
    resistance_result,
)
from pathminer.analysis.runner import AnalysisRunner, RunnerError
from pathminer.core.network import ResistorNetwork
from pathminer.models.job import JobStatus
from pathminer.models.result import AnalysisResult, Confidence
from pathminer.models.scenario import AnalysisProfile, AnalysisScenario
from pathminer.models.selection import NetSelection, PairRef, SelectionModel

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _scenario(net="NET1"):
    sel = SelectionModel(nets={net: NetSelection(net)})
    return AnalysisScenario(analysis_type=RESISTANCE_ANALYSIS_TYPE,
                            selection=sel, profile=AnalysisProfile())


def _net():
    net = ResistorNetwork(name="NET1")
    net.add_edge(0, 1, 1.0, "trace")
    net.add_edge(1, 2, 2.0, "trace")
    net.add_edge(2, 3, 3.0, "trace")
    net.terminals["A"] = 0
    net.terminals["B"] = 3
    net.terminals["M"] = 2
    return net


LADDER_CHOICE = select_model(has_pour=True, aspect=5.0)       # -> ladder, no warnings
MESH_CHOICE = select_model(has_pour=True, aspect=1.0)         # -> mesh, carries a warning


def _resistance_work(pairs, choice=LADDER_CHOICE, run_id="run-1", cache=None,
                     cache_key=None, build=None):
    return make_resistance_analysis(
        build or _net, pairs, choice,
        run_id=run_id, cache=cache, cache_key=cache_key,
    )


# ---------------------------------------------------------------------------
# Registration & dispatch
# ---------------------------------------------------------------------------


def test_register_and_registered():
    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE, _resistance_work([PairRef("A", "B")]))
    assert r.registered() == (RESISTANCE_ANALYSIS_TYPE,)


def test_duplicate_registration_rejected():
    r = AnalysisRunner()
    r.register("x", lambda s, p: None)
    with pytest.raises(RunnerError, match="already registered"):
        r.register("x", lambda s, p: None)


def test_register_requires_name_and_callable():
    r = AnalysisRunner()
    with pytest.raises(RunnerError):
        r.register("", lambda s, p: None)
    with pytest.raises(RunnerError):
        r.register("x", "not callable")


def test_unknown_analysis_type_rejected():
    r = AnalysisRunner()
    with pytest.raises(RunnerError, match="no analysis registered"):
        r.run(_scenario())


def test_unregister():
    r = AnalysisRunner()
    r.register("x", lambda s, p: None)
    r.unregister("x")
    assert r.registered() == ()
    with pytest.raises(RunnerError):
        r.unregister("x")


def test_create_job_validates_scenario_type():
    r = AnalysisRunner()
    with pytest.raises(RunnerError, match="AnalysisScenario"):
        r.create_job("not a scenario")


# ---------------------------------------------------------------------------
# End-to-end resistance run + selection-reason metadata (PWR-002)
# ---------------------------------------------------------------------------


def test_resistance_run_succeeds_with_metadata():
    r = AnalysisRunner()
    pairs = [PairRef("A", "B"), PairRef("A", "M")]
    r.register(RESISTANCE_ANALYSIS_TYPE, _resistance_work(pairs))
    scen = _scenario()
    final = r.run(scen, job_id="job-1")

    assert final.status is JobStatus.SUCCEEDED
    res = final.result
    assert isinstance(res, AnalysisResult)
    assert res.scenario is scen
    # Units are ohms; the series answers (1+2+3 and 1+2) come through.
    assert res.metrics["R[A>B]"] == pytest.approx(6.0)
    assert res.metrics["R[A>M]"] == pytest.approx(3.0)
    assert res.units["R[A>B]"] == "Ω"
    # The selection REASON is surfaced (PWR-002 "show the reason").
    assert any("ladder" in a for a in res.assumptions)
    assert res.solver is not None and res.solver.backend == "dense"
    assert res.representative_ohms == pytest.approx(6.0)


def test_model_warnings_surface_and_lower_confidence():
    """A questionable pour (mesh escalation) carries its warning and drops confidence."""
    r = AnalysisRunner()
    work = _resistance_work([PairRef("A", "B")], choice=MESH_CHOICE)
    r.register(RESISTANCE_ANALYSIS_TYPE, work)
    res = r.run(_scenario(), job_id="job-1").result
    assert res.warnings                              # the escalation warning is kept
    assert res.confidence is Confidence.LOW
    assert any("mesh" in a for a in res.assumptions)


def test_run_factors_net_once_for_all_pairs():
    """One run solving several pairs builds/factors the net once (ARCH-007)."""
    captured = {}

    def build():
        net = _net()
        captured["net"] = net
        return net

    cache = FactorizationCache()
    key = effective_model_key("NET1", LADDER_CHOICE, revision=network_fingerprint(_net()))
    pairs = [PairRef("A", "B"), PairRef("A", "M"), PairRef("M", "B")]
    work = _resistance_work(pairs, cache=cache, cache_key=key, build=build)
    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE, work)
    r.run(_scenario(), job_id="job-1")

    fn = cache._cache[key]
    assert fn.factor_count == 1                      # factored once
    assert fn.solve_count == len(pairs)              # each pair back-solved
    assert fn.reuse_count == len(pairs) - 1


def test_cache_reused_across_runs():
    """Two runs of the same effective model build the graph once (cache hit)."""
    cache = FactorizationCache()
    key = effective_model_key("NET1", LADDER_CHOICE, revision=network_fingerprint(_net()))
    builds = {"n": 0}

    def build():
        builds["n"] += 1
        return _net()

    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE,
               _resistance_work([PairRef("A", "B")], cache=cache,
                                cache_key=key, build=build))
    r.run(_scenario(), job_id="job-1")
    r.run(_scenario(), job_id="job-2")
    assert builds["n"] == 1                          # second run hit the cache
    assert cache.hits == 1 and cache.misses == 1


# ---------------------------------------------------------------------------
# Progress, determinism, cancellation, failure
# ---------------------------------------------------------------------------


def test_progress_snapshots_streamed_and_monotonic():
    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE,
               _resistance_work([PairRef("A", "B"), PairRef("A", "M")]))
    snaps = []
    final = r.run(_scenario(), job_id="job-1", observer=snaps.append)
    assert final.status is JobStatus.SUCCEEDED
    running = [s.progress for s in snaps if s.status is JobStatus.RUNNING]
    assert running == sorted(running)
    assert snaps[-1].progress == 1.0


def test_run_is_deterministic_with_fixed_run_id():
    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE,
               _resistance_work([PairRef("A", "B"), PairRef("A", "M")],
                                run_id="fixed"))
    a = r.run(_scenario(), job_id="job-1").result
    b = r.run(_scenario(), job_id="job-2").result
    assert a.run_id == b.run_id == "fixed"
    assert dict(a.metrics) == dict(b.metrics)
    assert a.assumptions == b.assumptions
    assert a == b                                    # whole frozen result equal


def test_cancel_before_run_via_create_job():
    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE, _resistance_work([PairRef("A", "B")]))
    job = r.create_job(_scenario(), job_id="job-1")
    job.cancel()
    final = job.run()
    assert final.status is JobStatus.CANCELLED
    assert final.result is None


def test_analysis_failure_becomes_failed_state():
    def boom(scenario, progress):
        progress.update(0.3, "working")
        raise ValueError("bad geometry")

    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE, boom)
    final = r.run(_scenario(), job_id="job-1")
    assert final.status is JobStatus.FAILED
    assert "bad geometry" in (final.error or "")


def test_default_job_id_is_assigned():
    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE, _resistance_work([PairRef("A", "B")]))
    job = r.create_job(_scenario())
    assert job.state.job_id.startswith("job-")


# ---------------------------------------------------------------------------
# Empty analysis is not "solved" (coordinator group 3)
# ---------------------------------------------------------------------------


def test_empty_pairs_rejected_in_make_resistance_analysis():
    """An analysis with nothing to solve is rejected, not built."""
    with pytest.raises(ValueError, match="at least one terminal pair"):
        make_resistance_analysis(_net, [], LADDER_CHOICE)


def test_empty_pairs_rejected_in_resistance_result():
    """Direct result assembly refuses to report zero solves as PASS/converged."""
    with pytest.raises(ValueError, match="at least one solved pair"):
        resistance_result(_scenario(), "run-1", LADDER_CHOICE, [])


def test_nonempty_result_still_reports_converged():
    """A normal (non-empty) result still reports converged=True — guard is narrow."""
    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE, _resistance_work([PairRef("A", "B")]))
    res = r.run(_scenario(), job_id="job-1").result
    assert res.solver.converged is True
    assert res.solver.backend == "dense"


def test_cache_requires_cache_key():
    """A FactorizationCache without a key is rejected (it needs an input revision)."""
    with pytest.raises(ValueError, match="cache_key"):
        make_resistance_analysis(_net, [PairRef("A", "B")], LADDER_CHOICE,
                                 cache=FactorizationCache(), cache_key=None)


# ---------------------------------------------------------------------------
# Round-2 repair: a shared cache does not reuse stale terminal/alias state
# across runner-level cached analyses (coordinator group 1)
# ---------------------------------------------------------------------------


def _run_cached(cache, net, pair=PairRef("src", "dst")):
    key = effective_model_key("N", LADDER_CHOICE, revision=network_fingerprint(net))
    work = make_resistance_analysis(lambda: net, [pair], LADDER_CHOICE,
                                    cache=cache, cache_key=key, run_id="r")
    r = AnalysisRunner()
    r.register(RESISTANCE_ANALYSIS_TYPE, work)
    final = r.run(_scenario("N"), job_id="job-1")
    assert final.status is JobStatus.SUCCEEDED
    return final.result.metrics[f"R[{pair}]"]


def _net_terms(terminals):
    net = ResistorNetwork.from_edges([("A", "B", 1.0), ("B", "C", 2.0)])
    net.terminals.update(terminals)
    return net


def test_runner_cache_distinguishes_terminal_mappings():
    """The coordinator's runner-level repro: different terminals, one cache."""
    cache = FactorizationCache()
    r1 = _run_cached(cache, _net_terms({"src": "A", "dst": "B"}))
    r2 = _run_cached(cache, _net_terms({"src": "A", "dst": "C"}))
    assert r1 == pytest.approx(1.0)
    assert r2 == pytest.approx(3.0)          # not the stale 1.0


def test_runner_cache_distinguishes_alias_resolution():
    """Runner-level: a merge alias resolving differently is not reused."""
    def build(alias_to):
        net = ResistorNetwork.from_edges([("A", "B", 1.0), ("B", "C", 2.0)])
        net.merge("alias", alias_to)
        net.terminals.update({"src": "alias", "dst": "C"})
        return net

    cache = FactorizationCache()
    ra = _run_cached(cache, build("A"))
    rb = _run_cached(cache, build("B"))
    assert ra == pytest.approx(3.0)          # alias->A : R(A,C)
    assert rb == pytest.approx(2.0)          # alias->B : R(B,C)


def test_runner_cache_reuses_truly_unchanged_inputs():
    """Unchanged terminals + edges + aliases still reuse (one build)."""
    cache = FactorizationCache()
    builds = {"n": 0}

    def build():
        builds["n"] += 1
        return _net_terms({"src": "A", "dst": "C"})

    key = effective_model_key("N", LADDER_CHOICE,
                              revision=network_fingerprint(_net_terms({"src": "A", "dst": "C"})))
    for job in ("job-1", "job-2"):
        work = make_resistance_analysis(build, [PairRef("src", "dst")], LADDER_CHOICE,
                                        cache=cache, cache_key=key, run_id="r")
        r = AnalysisRunner()
        r.register(RESISTANCE_ANALYSIS_TYPE, work)
        assert r.run(_scenario("N"), job_id=job).status is JobStatus.SUCCEEDED
    assert builds["n"] == 1                   # second run hit the cache
    assert cache.hits == 1 and cache.misses == 1
