"""Workstation concurrency, cross-process cache projection and bounded payloads."""

import asyncio
from collections import Counter

from fastapi.testclient import TestClient

import ez_bench.scheduler as engine
from ez_bench.config import BenchPaths
from ez_bench.execution.capacity import trial_slot
from ez_bench.models import ExecutionMode, FailureCategory, RunCreateRequest, TargetSpec, TrialStatus
from ez_bench.server import create_app
from ez_bench.storage import BenchStore


async def test_four_host_slots_across_two_schedulers(tmp_path):
    gate = asyncio.Event()
    started = asyncio.Event()
    ready = asyncio.Event()
    ready.set()
    active = 0
    peak = 0

    async def run():
        nonlocal active, peak
        async with trial_slot(tmp_path, ready):
            active += 1
            peak = max(active, peak)
            if active == 4:
                started.set()
            try:
                await gate.wait()
            finally:
                active -= 1

    async with asyncio.timeout(10):
        jobs = [asyncio.create_task(run()) for _ in range(10)]
        await started.wait()
        assert peak == 4
        gate.set()
        await asyncio.gather(*jobs)
    assert peak == 4 and active == 0


async def test_bad_target_stops_without_blocking_others(monkeypatch):
    app = create_app()
    scheduler = app.state.scheduler
    store = app.state.store
    targets = [TargetSpec(id=h, harness=h, name=h, model="m", concurrency=1) for h in ("omp", "pi")]
    req = RunCreateRequest(
        execution_mode="mock",
        target_ids=["omp", "pi"],
        preset="sanity",
        repeats=4,
        guardrails={"use_metering_proxy": False},
    )
    run = scheduler.create_run(req, targets)
    run.execution_mode = ExecutionMode.HARBOR_OFFLINE
    store.save_run(run)
    seen = Counter()

    async def execute(**kw):
        t = kw["trial"]
        seen[t.target_id] += 1
        t.status = TrialStatus.PASSED
        if t.target_id == "pi" and seen[t.target_id] <= 5:
            t.status = TrialStatus.INFRA_ERROR
            t.failure_category = FailureCategory.INFRA_AUTH
        return store.upsert_trial(t)

    monkeypatch.setattr(engine, "execute_trial", execute)
    try:
        result = await scheduler.execute_run(run.id)
        assert result.status == "paused"
        assert seen == {"omp": 12, "pi": 5}
        result = await scheduler.execute_run(run.id)
        assert result.status == "completed" and seen == {"omp": 12, "pi": 12}
    finally:
        await scheduler.close()
        store.close()


def test_list_pages_and_completed_cache_refresh():
    app = create_app()
    with TestClient(app) as c:
        t = {"id": "bench", "name": "Bench", "harness": "pi", "model": "demo"}
        c.post("/api/targets", json=t).raise_for_status()
        data = dict(execution_mode="mock", target_ids=["bench"], preset="balanced", repeats=4)
        rid = c.post("/api/runs?autostart=false", json=data).json()["run"]["id"]
        api = "/api/runs/" + rid
        first = c.get(api + "/trials?limit=100").json()
        second = c.get(api + "/trials?offset=100&limit=100").json()
        assert first["total"] == 160 and len(second["trials"]) == 60
        assert len({t["id"] for t in first["trials"] + second["trials"]}) == 160
        assert "verifier_output" not in first["trials"][0]
        assert c.get(api + "/trials?q=task-001&limit=100").json()["total"] == 8
        assert c.get(api + "/trials?limit=501").status_code == 422
        store = app.state.store
        asyncio.run(app.state.scheduler.execute_run(rid))
        first = c.get(api + "/matrix").json()
        rev = store.completed_revision([rid])
        other = BenchStore(BenchPaths.resolve())
        try:
            other.append_event(rid, "unrelated", "unrelated")
            assert rev == store.completed_revision([rid])
            assert c.get(api + "/matrix").json() == first
            other.rename_run(rid, "changed")
            assert rev != store.completed_revision([rid])
            assert c.get(api + "/matrix").json()["run_name"] == "changed"
            other.delete_finished_run(rid)
            assert c.get(api + "/matrix").status_code == 404
        finally:
            other.close()


async def test_shared_proxy_rate_and_cancel():
    from ez_bench.proxy import MeteringProxyServer, TrialProxyRoute

    proxy = MeteringProxyServer()
    a = TrialProxyRoute("a", "http://mock.invalid/v1", rpm_limit=60)
    b = TrialProxyRoute("b", "http://mock.invalid/v1/")
    proxy.register_trial(a)
    proxy.register_trial(b)
    assert await proxy._pace(a)
    task = asyncio.create_task(proxy._pace(b))
    await asyncio.sleep(0)
    assert not task.done()
    proxy.unregister_trial("b")
    assert not await task
    proxy.unregister_trial("a")


async def test_upstream_backoff_retains_first_attempt_when_retry_crashes(monkeypatch):
    app = create_app()
    scheduler, store = app.state.scheduler, app.state.store
    target = TargetSpec(id="one", harness="pi", name="one", model="demo/test", concurrency=1)
    request = RunCreateRequest(
        target_ids=["one"],
        preset="sanity",
        execution_mode="mock",
        repeats=2,
        guardrails={"use_metering_proxy": False, "max_infra_retries": 1, "backoff_base_sec": 0.1},
    )
    run = scheduler.create_run(request, [target])
    run.execution_mode = ExecutionMode.HARBOR_OFFLINE
    store.save_run(run)
    first = {}

    async def flaky(**params):
        trial = params["trial"]
        trial.attempt += 1
        trial.status = TrialStatus.RUNNING
        store.upsert_trial(trial)
        if trial.attempt == 1:
            trial.status = TrialStatus.INFRA_ERROR
            trial.failure_category = FailureCategory.INFRA_UPSTREAM
            trial.metrics.usage_samples = 1
            trial.metrics.total_tokens = 100
            trial.diff_excerpt = "prior result"
            first[trial.id] = store.upsert_trial(trial).model_copy(deep=True)
            return trial
        assert trial.previous_tokens == 100
        raise RuntimeError("unexpected trial error")

    monkeypatch.setattr(engine, "execute_trial", flaky)
    try:
        final = await scheduler.execute_run(run.id)
        assert final.status == "paused" and final.infra_error_trials == 5
        assert len(first) == 5 and len(store.list_trials(run.id, status=TrialStatus.PENDING)) == 1
        for tid, previous in first.items():
            initial, last = store.attempts(tid)
            assert initial == previous
            assert last.attempt == 2 and last.failure_category == FailureCategory.INFRA_UNKNOWN
            assert last.previous_tokens == 100 and not last.diff_excerpt
        assert not scheduler.is_active(run.id)
    finally:
        await scheduler.close()
        store.close()


async def test_observed_token_window_expires_and_does_not_delay_other_upstreams():
    import time

    from ez_bench.proxy import MeteringProxyServer, TrialProxyRoute

    proxy = MeteringProxyServer()
    restricted = TrialProxyRoute("t1", "http://a.invalid", tpm_limit=1000)
    other = TrialProxyRoute("t2", "http://b.invalid", tpm_limit=1000)
    proxy.register_trial(restricted)
    proxy.register_trial(other)
    assert await proxy._pace(restricted)
    window = proxy._traffic[restricted.upstream_base_url]
    window.append((time.monotonic(), 1000))
    delayed = asyncio.create_task(proxy._pace(restricted))
    await asyncio.sleep(0)
    assert not delayed.done()
    assert await proxy._pace(other)
    window[0] = (time.monotonic() - 61, 1000)
    assert await asyncio.wait_for(delayed, timeout=3)
    assert not window
    proxy.unregister_trial("t1")
    proxy.unregister_trial("t2")
    window.append((time.monotonic() - 61, 1000))
    proxy.register_trial(TrialProxyRoute("t3", "http://new.invalid"))
    assert not proxy._traffic and not proxy._next_request
    proxy.unregister_trial("t3")
