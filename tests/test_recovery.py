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
        while (event := await queue.get())["kind"] != "trial_finished":
            pass
    scheduler.unsubscribe(run.id, queue)
    await scheduler.close()
    assert store.get_run(run.id).status == "paused"
    assert not store.list_trials(run.id, status=TrialStatus.RUNNING)
    # Workers finish out of order. The first retained outcome can be a failure.
    completed = [
        t
        for t in store.list_trials(run.id)
        if t.status in (TrialStatus.PASSED, TrialStatus.FAILED, TrialStatus.INFRA_ERROR)
    ]
    assert event["payload"]["trial_id"] in {t.id for t in completed}
    assert store.list_trials(run.id, status=TrialStatus.PENDING)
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


async def test_cancel_retry_queue_preserves_last_attempt(engine):
    from ez_bench.models import FailureCategory

    scheduler, store = engine
    run = plan(scheduler)
    trial = store.list_trials(run.id)[0]
    trial.status = TrialStatus.INFRA_ERROR
    trial.attempt = 1
    trial.failure_category = FailureCategory.INFRA_UPSTREAM
    trial.stage = "agent"
    trial.observed_image = "sha256:observed"
    trial.metrics.total_tokens = 777
    trial.diff_excerpt = "attempt #1"
    store.upsert_trial(trial)
    store.reset_trials_for_retry(run.id)
    pending = store.get_trial(trial.id)
    assert pending.attempt == 1 and pending.status == "pending"
    assert pending.stage == "pending" and pending.observed_image is None
    assert store.attempts(trial.id) == [trial]
    scheduler.cancel_run(run.id)
    assert store.get_run(run.id).status == "cancelled"
    assert store.attempts(trial.id) == [trial]
    assert store.get_trial(trial.id).termination_reason == "cancelled"
    assert store.trace_page(trial.id, attempt=1)["trial"]["diff_excerpt"] == "attempt #1"
    assert store.trace_page(trial.id)["trial"]["status"] == "cancelled"
    assert not scheduler._pause_flags and not scheduler._cancel_flags
    from ez_bench.analysis.replay import reanalyze

    analysis = reanalyze(store, run.id)
    same = next(t for t in store.list_trials(analysis.id) if t.plan_index == trial.plan_index)
    assert same.status == TrialStatus.CANCELLED
    assert store.trace_page(same.id, attempt=1)["trial"]["diff_excerpt"] == "attempt #1"


async def test_immediate_cancel_before_first_yield_is_final(engine):
    from ez_bench.errors import ConflictError

    scheduler, store = engine
    run = plan(scheduler)
    scheduler.start_run_background(run.id)
    scheduler.cancel_run(run.id)
    await scheduler.close()
    assert store.get_run(run.id).status == "cancelled"
    assert all(t.status == TrialStatus.CANCELLED for t in store.list_trials(run.id))
    with pytest.raises(ConflictError):
        await scheduler.execute_run(run.id)
    with pytest.raises(ConflictError):
        scheduler.start_run_background(run.id)


async def test_interrupted_attempt_metadata_only_survives_in_history(engine):
    scheduler, store = engine
    run = plan(scheduler)
    run.status = type(run.status).RUNNING
    store.save_run(run)
    trial = store.list_trials(run.id)[0]
    trial.attempt = 1
    trial.started_at = "2026-01-01T00:00:00+00:00"
    trial.status = TrialStatus.RUNNING
    trial.stage = "agent"
    trial.metrics.total_tokens = 150
    trial.diff_excerpt = "evidence-before-interruption"
    trial.observed_image = "image-id"
    store.upsert_trial(trial)
    assert store.mark_interrupted_runs_paused() == 1
    pending = store.get_trial(trial.id)
    assert pending.attempt == 1 and pending.stage == "pending"
    assert pending.started_at is None and pending.finished_at is None
    assert pending.observed_image is None and not pending.diff_excerpt
    assert pending.metrics.total_tokens == 0
    (before,) = store.attempts(trial.id)
    assert before.termination_reason == "interrupted" and before.status == "cancelled"
    assert before.metrics.total_tokens == 150 and before.diff_excerpt == trial.diff_excerpt
    assert store.mark_interrupted_runs_paused() == 0


async def test_subscriptions_and_direct_run_release_state(engine):
    scheduler, _store = engine
    run = plan(scheduler)
    q = scheduler.subscribe(run.id)
    scheduler.unsubscribe(run.id, q)
    await scheduler.execute_run(run.id)
    assert run.id not in scheduler._subscribers
    assert run.id not in scheduler._pause_flags and run.id not in scheduler._cancel_flags


@pytest.mark.parametrize("action", ["cancel", "shutdown"])
async def test_worker_drains_late_start_write_before_giving_up_ownership(engine, monkeypatch, action):
    """Cancelling an await on a thread does not cancel the SQLite write itself."""
    import threading

    scheduler, store = engine
    run = plan(scheduler)
    original = store.save_run
    early = threading.Event()
    resume = threading.Event()
    finished = threading.Event()

    def blocking_start(record, **kwargs):
        if record.id == run.id and record.status == "running" and not early.is_set():
            early.set()
            try:
                assert resume.wait(10)
                return original(record, **kwargs)
            finally:
                finished.set()
        return original(record, **kwargs)

    monkeypatch.setattr(store, "save_run", blocking_start)
    scheduler.start_run_background(run.id)
    task = scheduler._tasks[run.id]
    try:
        assert await asyncio.to_thread(early.wait, 5)
        if action == "cancel":
            assert scheduler.cancel_run(run.id).status == "cancelled"
            expected = "cancelled"
        else:
            task.cancel()
            expected = "paused"
        # Force the write to take longer than cancellation and recovery would.
        early_finish, _ = await asyncio.wait({task}, timeout=0.15)
    finally:
        resume.set()
    assert await asyncio.to_thread(finished.wait, 5)
    await asyncio.gather(task, return_exceptions=True)
    assert store.get_run(run.id).status == expected
    assert not early_finish
    assert not store.list_trials(run.id, status=TrialStatus.RUNNING)
    if action == "cancel":
        assert all(t.status == TrialStatus.CANCELLED for t in store.list_trials(run.id))
        assert store.delete_finished_run(run.id)
    else:
        assert all(t.status == TrialStatus.PENDING for t in store.list_trials(run.id))


async def test_cancellation_survives_outdated_executor_snapshots(engine):
    from ez_bench.models import RunStatus

    scheduler, store = engine
    stale = plan(scheduler)
    cancelled = scheduler.cancel_run(stale.id)
    for status in (RunStatus.RUNNING, RunStatus.PAUSED, RunStatus.COMPLETED, RunStatus.FAILED):
        stale.status = status
        assert store.save_run(stale) == cancelled
        assert store.get_run(stale.id) == cancelled
    assert store.delete_finished_run(stale.id)
