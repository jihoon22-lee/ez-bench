"""Interruption and retry invariants tested without providers or a real daemon."""

import asyncio

import pytest

from ez_bench.analysis.compare import compare_runs
from ez_bench.models import RunCreateRequest, TargetSpec, TrialStatus
from ez_bench.server import create_app


@pytest.fixture
async def engine():
    app = create_app()
    try:
        yield app.state.scheduler, app.state.store
    finally:
        await app.state.scheduler.close()
        app.state.store.close()


def plan(scheduler):
    targets = [TargetSpec(id=h, name=h, harness=h, model="fixture/M") for h in ("pi", "omp", "opencode")]
    return scheduler.create_run(
        RunCreateRequest(
            target_ids=[t.id for t in targets], preset="balanced", repeats=1, execution_mode="mock"
        ),
        targets,
    )


async def test_retry_is_resumable_and_diagnostics_leave_original_intact(engine):
    scheduler, store = engine
    run = await scheduler.execute_run(plan(scheduler).id)
    result = scheduler.retry_run(run.id, auto_start=False)
    assert result["reset_count"] == run.infra_error_trials > 0
    assert store.get_run(run.id).status == "queued"
    assert store.get_run(run.id).finished_at is None
    store.mark_interrupted_runs_paused()
    run = await scheduler.execute_run(run.id)
    before = store.list_trials(run.id)
    assert run.completed_trials == run.total_trials and run.infra_error_trials == 0
    result = scheduler.retry_run(run.id, infra_only=False, auto_start=False)
    assert result["reset_count"] == run.failed_trials > 0
    child = await scheduler.execute_run(result["run_id"])
    assert child.diagnostic_of == run.id and child.id != run.id
    assert child.total_trials == run.failed_trials
    assert store.list_trials(run.id) == before
    assert store.get_run(run.id) == run
    assert not compare_runs(store, [run.id, child.id]).common_tasks


async def test_shutdown_suspends_but_cancel_stays_terminal(engine):
    scheduler, store = engine
    run = plan(scheduler)
    queue = scheduler.subscribe(run.id)
    scheduler.start_run_background(run.id)
    async with asyncio.timeout(10):
        while (await queue.get())["kind"] != "trial_finished":
            pass
    scheduler.unsubscribe(run.id, queue)
    await scheduler.close()
    assert store.get_run(run.id).status == "paused"
    assert not store.list_trials(run.id, status=TrialStatus.RUNNING)
    completed = store.list_trials(run.id, status=TrialStatus.PASSED)
    assert completed and store.list_trials(run.id, status=TrialStatus.PENDING)
    assert (await scheduler.execute_run(run.id)).completed_trials == run.total_trials
    assert all(store.get_trial(t.id) == t for t in completed)
    another = plan(scheduler)
    scheduler.cancel_run(another.id)
    store.mark_interrupted_runs_paused()
    assert store.get_run(another.id).status == "cancelled"


async def test_failed_insert_rolls_back_run(engine, monkeypatch):
    scheduler, store = engine

    def fail(_):
        raise OSError("fixture full")

    monkeypatch.setattr(store, "bulk_create_trials", fail)
    with pytest.raises(OSError):
        plan(scheduler)
    assert not store.list_runs()


async def test_manifest_order_and_evidence(engine):
    from ez_bench.execution.manifest import manifest

    scheduler, store = engine
    run = plan(scheduler)
    data = manifest(run, store.list_trials(run.id))
    assert data["seed"] == 42 and data["versions"]["harbor"] == "0.31.0"
    assert [x["plan_index"] for x in data["trials"]] == list(range(run.total_trials))
    assert "executable" not in data["targets"][0]
    assert all(x["observed_image"] is None for x in data["trials"])


def test_store_close_waits_for_inflight_sqlite_reader():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from ez_bench.config import BenchPaths
    from ez_bench.storage import BenchStore

    store = BenchStore(BenchPaths.resolve())
    entered = threading.Event()
    release = threading.Event()

    def reader():
        def delay():
            entered.set()
            release.wait(10)
            return 0

        store._read_conn().set_progress_handler(delay, 1)
        return store.get_run("missing")

    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(reader)
        assert entered.wait(5)
        closing = pool.submit(store.close)
        try:
            assert not closing.done()
        finally:
            release.set()
        assert future.result(timeout=5) is None
        closing.result(timeout=5)
