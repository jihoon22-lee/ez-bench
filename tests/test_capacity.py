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
