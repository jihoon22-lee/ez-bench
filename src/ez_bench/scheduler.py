"""Matrix run scheduler with per-target concurrency, RPM backoff, pause/resume, and SSE event bus."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Any

from ez_bench.adapters.harness import adapter_snapshot
from ez_bench.artifacts.bundle import check_task
from ez_bench.catalog import discover_cached_tasks, get_benchmark, get_preset
from ez_bench.config import BenchPaths, CorporateNetworkConfig
from ez_bench.execution.policy import describe_task
from ez_bench.execution.targets import ensure_targets_enabled, select_targets
from ez_bench.models import (
    ExecutionMode,
    RunCreateRequest,
    RunRecord,
    RunStatus,
    TargetSpec,
    TrialRecord,
    TrialStatus,
    utc_now_iso,
)
from ez_bench.proxy import MeteringProxyServer
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.runner import execute_trial
from ez_bench.sampling import stratified_sample_tasks
from ez_bench.storage import BenchStore


class _TargetRateLimiter:
    """Simple async token-spacing limiter for per-target RPM constraints."""

    def __init__(self, rpm_limit: int | None) -> None:
        self.min_interval = (60.0 / rpm_limit) if rpm_limit and rpm_limit > 0 else 0.0
        self._lock = asyncio.Lock()
        self._last_ts = 0.0

    async def acquire(self) -> None:
        if self.min_interval <= 0.0:
            return
        async with self._lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self._last_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_ts = time.monotonic()


class RunScheduler:
    """Orchestrates benchmark matrix runs with full pause/resume/cancel/retry and SSE events."""

    def __init__(
        self,
        *,
        paths: BenchPaths,
        store: BenchStore,
        corp_net: CorporateNetworkConfig | None = None,
    ) -> None:
        self.paths = paths
        self.store = store
        self.corp_net = corp_net or CorporateNetworkConfig.discover()
        self._proxy: MeteringProxyServer | None = None
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._pause_flags: dict[str, asyncio.Event] = {}
        self._cancel_flags: dict[str, bool] = {}
        self._subscribers: dict[str, list[asyncio.Queue[dict[str, Any]]]] = defaultdict(list)

    def ensure_proxy_started(self) -> MeteringProxyServer:
        if self._proxy is None:
            # Bind 0.0.0.0 so Docker containers reaching host.docker.internal can connect on WSL2/Linux
            self._proxy = MeteringProxyServer(host="0.0.0.0", port=0, corp_net=self.corp_net)
            self._proxy.start()
        return self._proxy

    def shutdown(self) -> None:
        for run_id, task in list(self._tasks.items()):
            self._cancel_flags[run_id] = True
            if not task.done():
                task.cancel()
        if self._proxy is not None:
            self._proxy.stop()
            self._proxy = None

    async def close(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.shutdown()

    def subscribe(self, run_id: str) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._subscribers[run_id].append(q)
        return q

    def unsubscribe(self, run_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        subs = self._subscribers.get(run_id)
        if subs and q in subs:
            subs.remove(q)

    def _emit(self, run_id: str, kind: str, message: str, payload: dict[str, Any] | None = None) -> None:
        payload = redact_obj(payload or {})
        message = redact_text(message)
        seq = self.store.append_event(run_id, kind, message, payload)
        event = {
            "seq": seq,
            "run_id": run_id,
            "kind": kind,
            "message": message,
            "payload": payload or {},
            "created_at": utc_now_iso(),
        }
        for q in list(self._subscribers.get(run_id, [])):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def _resolve_task_plan(
        self, req: RunCreateRequest
    ) -> tuple[list[str], dict[str, list[tuple[str, Path | None]]], int]:
        preset = get_preset(req.preset)
        if preset is None:
            raise ValueError("Unknown preset")
        if req.preset == "custom" and not req.benchmarks:
            raise ValueError("커스텀 실행에 사용할 벤치마크를 선택하세요.")
        if len(set(req.benchmarks)) != len(req.benchmarks):
            raise ValueError("중복 벤치마크입니다.")
        benchmarks = (
            list(req.benchmarks) if req.benchmarks else (list(preset.benchmarks) if preset else ["ez-sanity"])
        )
        repeats = req.repeats if req.repeats is not None else (preset.repeats if preset else 1)

        plan: dict[str, list[tuple[str, Path | None]]] = {}
        explicit_ids = set(req.task_ids)

        for bid in benchmarks:
            spec = get_benchmark(bid)
            if spec is None:
                raise ValueError(f"Unknown benchmark: {bid}")

            cached = discover_cached_tasks(self.paths, bid)
            limit = req.max_tasks_per_benchmark
            if limit is None and not explicit_ids and preset and bid in preset.tasks_per_benchmark:
                limit = preset.tasks_per_benchmark[bid]

            if cached:
                filtered = [p for p in cached if not explicit_ids or p.name in explicit_ids]
                selected = stratified_sample_tasks(filtered, limit, seed=42)
                plan[bid] = [(p.name, p) for p in selected]
            elif req.execution_mode == ExecutionMode.MOCK:
                # Generate deterministic virtual task IDs for mock/UI testing
                count = min(limit or 6, 20)
                if explicit_ids:
                    names = sorted(explicit_ids)[:limit]
                else:
                    names = [f"{bid}-task-{i + 1:03d}" for i in range(count)]
                plan[bid] = [(n, None) for n in names]
            else:
                raise ValueError(f"{bid}: 데이터셋을 먼저 캐시에 준비하세요.")
        missing = explicit_ids - {name for items in plan.values() for name, _ in items}
        if missing:
            raise ValueError("선택에 포함되지 않은 태스크 · " + ", ".join(sorted(missing)))
        if not any(plan.values()):
            raise ValueError("선택된 과제가 없습니다.")
        return benchmarks, plan, repeats

    def plan_run(self, req: RunCreateRequest, targets: list[TargetSpec]) -> tuple[list[TargetSpec], dict]:
        selected = select_targets(req, targets)
        benchmarks, plan, repeats = self._resolve_task_plan(req)
        guard = req.guardrails
        tasks = []
        warnings = []
        blockers = []
        for bid in benchmarks:
            for task_id, path in plan[bid]:
                task = describe_task(bid, task_id, path, guard)
                if (
                    guard.block_container_internet
                    and path
                    and req.execution_mode == ExecutionMode.HARBOR_OFFLINE
                ):
                    ready = check_task(path)
                    task["image_digest"] = ready["image_digest"]
                    if not ready["ready"]:
                        blockers.extend(f"{task_id} · {s}" for s in ready["reasons"])
                tasks.append(task)
        seconds = sum(task["effective_timeout_sec"] for task in tasks) * repeats
        estimates = []
        target_rows = []
        last_targets = {}
        if req.execution_mode == ExecutionMode.HARBOR_OFFLINE:
            for previous in self.store.list_runs(limit=50):
                if (
                    previous.reanalysis_of
                    or previous.execution_mode != req.execution_mode
                    or previous.profile_mode != req.profile_mode
                ):
                    continue
                for snapshot in previous.targets_snapshot:
                    last_targets.setdefault(
                        (snapshot.source_target_id or snapshot.id, snapshot.model), snapshot
                    )
        for target in selected:
            target.adapter_snapshot = None
            if req.execution_mode == ExecutionMode.HARBOR_OFFLINE:
                target.adapter_snapshot = adapter_snapshot(
                    target,
                    profile=req.profile_mode,
                    pinned=req.pin_single_model,
                    thinking=target.thinking_level,
                    proxy=bool(guard.use_metering_proxy and target.proxy_ready),
                    offline=guard.block_container_internet,
                )
                if target.adapter_snapshot.has_extra_args:
                    warnings.append(f"{target.name} · 추가 인수 사용 · 공개 옵션만으로 완전한 재현 불가")
            prior = last_targets.get((target.source_target_id or target.id, target.model))
            if prior:
                if not prior.adapter_snapshot:
                    warnings.append(f"{target.name} · 이전 실행에 어댑터 기록이 없습니다.")
                elif prior.adapter_snapshot != target.adapter_snapshot:
                    warnings.append(f"{target.name} · 이전 실행과 어댑터 버전 또는 옵션이 다릅니다.")
                for attr, label in (
                    ("provider_version", "Provider 버전"),
                    ("binary_digest", "실행 파일"),
                    ("config_digest", "모델 설정"),
                ):
                    old, new = getattr(prior, attr), getattr(target, attr)
                    if old and old != new:
                        warnings.append(f"{target.name} · 이전 실행과 {label}이 다릅니다.")
            concurrency = min(guard.default_concurrency, target.concurrency)
            measured = self.store.recent_timings(
                target.id, target.model, req.profile_mode, req.execution_mode
            )
            estimate = None
            if all(len(measured.get(task["benchmark_id"], [])) >= 3 for task in tasks):
                work = [median(measured[task["benchmark_id"]]) for task in tasks for _ in range(repeats)]
                lanes = [0.0] * concurrency
                for w in work:
                    lanes[lanes.index(min(lanes))] += w
                estimate = round(max(lanes), 1)
                estimates.append(estimate)
            if req.execution_mode == ExecutionMode.HARBOR_OFFLINE and (
                not guard.use_metering_proxy or not target.proxy_ready
            ):
                message = f"{target.name} · 공통 네트워크 계측 불가"
                (blockers if guard.block_container_internet else warnings).append(message)
            target_rows.append(
                {
                    "id": target.id,
                    "name": target.name,
                    "harness": target.harness,
                    "model": target.model,
                    "thinking_level": target.thinking_level,
                    "concurrency": concurrency,
                    "proxy_ready": target.proxy_ready,
                    "estimated_duration_sec": estimate,
                    "provider_version": target.provider_version,
                    "adapter_snapshot": target.adapter_snapshot.model_dump(mode="json")
                    if target.adapter_snapshot
                    else None,
                    "binary_digest": target.binary_digest,
                    "config_digest": target.config_digest,
                }
            )
        identity = {
            "tasks": tasks,
            "targets": [t.model_dump(mode="json", exclude={"notes", "lifecycle"}) for t in selected],
            "repeats": repeats,
            "guardrails": guard.model_dump(mode="json"),
            "execution_mode": req.execution_mode,
        }
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return selected, {
            "preview_digest": digest,
            "benchmarks": benchmarks,
            "repeats": repeats,
            "tasks": tasks,
            "targets": target_rows,
            "total_trials": len(tasks) * len(selected) * repeats,
            "agent_budget_sec": seconds * len(selected),
            "estimated_duration_sec": max(estimates) if len(estimates) == len(selected) else None,
            "warnings": warnings,
            "blockers": blockers,
            "ready": not blockers,
            "observational_limits": ["max_tokens", "max_turns", "tpm_limit"],
        }

    def create_run(self, req: RunCreateRequest, targets: list[TargetSpec]) -> RunRecord:
        """Use exactly the same task selection and validation as preview."""
        selected_targets, preview = self.plan_run(req, targets)
        if req.preview_digest and req.preview_digest != preview["preview_digest"]:
            raise ValueError("미리보기 이후 실행 설정 또는 데이터셋이 변경됐습니다. 다시 확인하세요.")
        if not preview["ready"]:
            raise ValueError(" / ".join(preview["blockers"][:5]))
        benchmarks, repeats = preview["benchmarks"], preview["repeats"]
        run_id = f"run-{uuid.uuid4().hex[:10]}"
        run_name = (
            req.name.strip() or f"{req.preset} · {len(selected_targets)} targets × {len(benchmarks)} benches"
        )

        trials: list[TrialRecord] = []
        for item in preview["tasks"]:
            for tgt in selected_targets:
                for rep in range(repeats):
                    trials.append(
                        TrialRecord(
                            id=f"{run_id}-{uuid.uuid4().hex[:12]}",
                            metrics_version=2,
                            run_id=run_id,
                            target_id=tgt.id,
                            harness=tgt.harness,
                            model=tgt.model,
                            repeat_index=rep,
                            status=TrialStatus.PENDING,
                            **{k: v for k, v in item.items() if k in TrialRecord.model_fields},
                        )
                    )

        run = RunRecord(
            id=run_id,
            metrics_version=2,
            name=run_name,
            status=RunStatus.QUEUED,
            preset=req.preset,
            benchmarks=benchmarks,
            target_ids=[t.id for t in selected_targets],
            targets_snapshot=selected_targets,
            repeats=repeats,
            profile_mode=req.profile_mode,
            thinking_level=req.thinking_level,
            pin_single_model=req.pin_single_model,
            execution_mode=req.execution_mode,
            guardrails=req.guardrails,
            notes=req.notes,
            total_trials=len(trials),
        )
        self.store.create_run(run)
        self.store.bulk_create_trials(trials)
        self._emit(
            run_id,
            "run_created",
            f"Created run '{run_name}' ({len(trials)} trials across {len(selected_targets)} targets)",
            {"total_trials": len(trials), "benchmarks": benchmarks},
        )
        return run

    def start_run_background(self, run_id: str) -> RunRecord:
        run = self.store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run not found: {run_id}")
        if self.is_active(run_id):
            return run
        ensure_targets_enabled(run.targets_snapshot)
        if run.execution_mode == ExecutionMode.EZ_CODE_DAEMON:
            raise ValueError("ez-code Daemon is read-only")
        if run.reanalysis_of:
            raise ValueError("Reanalysis is read-only")
        with self.store.run_lock(run_id):
            if run.status == RunStatus.RUNNING:
                raise ValueError("This Run already has an active owner")
        self._cancel_flags[run_id] = False
        ev = self._pause_flags.setdefault(run_id, asyncio.Event())
        ev.set()
        task = asyncio.create_task(self.execute_run(run_id), name=f"ez-bench-{run_id}")
        self._tasks[run_id] = task

        def cleanup(done: asyncio.Task) -> None:
            if self._tasks.get(run_id) is done:
                self._tasks.pop(run_id, None)
                self._pause_flags.pop(run_id, None)
                self._cancel_flags.pop(run_id, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(cleanup)
        return run

    def is_active(self, run_id: str) -> bool:
        return run_id in self._tasks and not self._tasks[run_id].done()

    async def execute_run(self, run_id: str) -> RunRecord:
        with self.store.run_lock(run_id):
            run = self.store.get_run(run_id)
            if not run or run.reanalysis_of:
                raise ValueError("Unknown or read-only Run")
            ensure_targets_enabled(run.targets_snapshot)
            try:
                return await self._execute_owned(run_id)
            except Exception as exc:
                run = self.store.recompute_run_counts(run_id) or run
                run.status = RunStatus.FAILED
                run.finished_at = utc_now_iso()
                self.store.save_run(run)
                self._emit(run.id, "run_failed", f"{type(exc).__name__}: {exc}")
                return run

    async def _execute_owned(self, run_id: str) -> RunRecord:
        """Execute all PENDING trials of a run respecting concurrency, rate limits, pause, and backoff."""
        run = self.store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run not found: {run_id}")

        self._cancel_flags[run_id] = False
        pause_ev = self._pause_flags.setdefault(run_id, asyncio.Event())
        pause_ev.set()

        run.status = RunStatus.RUNNING
        run.finished_at = None
        if not run.started_at:
            run.started_at = utc_now_iso()
        self.store.save_run(run)
        self._emit(run_id, "run_started", f"Run started ({run.execution_mode.value})")

        proxy: MeteringProxyServer | None = None
        if run.execution_mode == ExecutionMode.HARBOR_OFFLINE and run.guardrails.use_metering_proxy:
            proxy = self.ensure_proxy_started()

        target_map = {t.id: t for t in run.targets_snapshot}
        sems: dict[str, asyncio.Semaphore] = {}
        limiters: dict[str, _TargetRateLimiter] = {}
        for tid, tgt in target_map.items():
            conc = max(1, min(tgt.concurrency, run.guardrails.default_concurrency or tgt.concurrency))
            sems[tid] = asyncio.Semaphore(conc)
            limiters[tid] = _TargetRateLimiter(tgt.rpm_limit)

        # Map cached task paths per benchmark
        task_path_map: dict[tuple[str, str], Path] = {}
        for bid in run.benchmarks:
            for p in discover_cached_tasks(self.paths, bid):
                task_path_map[(bid, p.name)] = p

        pending = self.store.list_trials(run_id, status=TrialStatus.PENDING)

        async def _worker(trial: TrialRecord) -> None:
            target = target_map[trial.target_id]
            sem = sems[trial.target_id]
            limiter = limiters[trial.target_id]
            task_dir = task_path_map.get((trial.benchmark_id, trial.task_id))

            max_attempts = 1 + (
                run.guardrails.max_infra_retries if run.execution_mode != ExecutionMode.MOCK else 0
            )
            for attempt_idx in range(max_attempts):
                await pause_ev.wait()
                if self._cancel_flags.get(run_id):
                    trial.status = TrialStatus.CANCELLED
                    self.store.upsert_trial(trial)
                    return

                async with sem:
                    await pause_ev.wait()
                    if self._cancel_flags.get(run_id):
                        trial.status = TrialStatus.CANCELLED
                        self.store.upsert_trial(trial)
                        return

                    await limiter.acquire()
                    await pause_ev.wait()
                    if self._cancel_flags.get(run_id):
                        trial.status = TrialStatus.CANCELLED
                        self.store.upsert_trial(trial)
                        return
                    self._emit(
                        run_id,
                        "trial_started",
                        f"[{target.name}] {trial.benchmark_id}/{trial.task_id} (rep {trial.repeat_index + 1})",
                        {"trial_id": trial.id, "target_id": target.id, "task_id": trial.task_id},
                    )

                    if trial.attempt and trial.status == TrialStatus.INFRA_ERROR:
                        trial = TrialRecord(
                            **{
                                k: getattr(trial, k)
                                for k in (
                                    "id",
                                    "run_id",
                                    "target_id",
                                    "harness",
                                    "model",
                                    "benchmark_id",
                                    "task_id",
                                    "repeat_index",
                                    "attempt",
                                    "task_checksum",
                                    "effective_timeout_sec",
                                    "dataset_version",
                                    "network_policy",
                                    "image_digest",
                                    "task_timeout_sec",
                                )
                            }
                        )
                    updated = await execute_trial(
                        trial=trial,
                        target=target,
                        task_dir=task_dir,
                        paths=self.paths,
                        store=self.store,
                        guardrails=run.guardrails,
                        profile_mode=run.profile_mode,
                        thinking_level=target.thinking_level or run.thinking_level,
                        pin_single_model=run.pin_single_model,
                        execution_mode=run.execution_mode,
                        proxy=proxy,
                        corp_net=self.corp_net,
                    )

                refreshed_run = self.store.recompute_run_counts(run_id)
                self._emit(
                    run_id,
                    "trial_finished",
                    f"[{target.name}] {trial.task_id} -> {updated.status.value} ({updated.failure_category.value})",
                    {
                        "trial_id": updated.id,
                        "status": updated.status.value,
                        "failure_category": updated.failure_category.value,
                        "duration_sec": updated.metrics.duration_sec,
                        "completed_trials": refreshed_run.completed_trials if refreshed_run else 0,
                        "total_trials": refreshed_run.total_trials if refreshed_run else 0,
                    },
                )

                # Retry transient 429/5xx automatically with exponential backoff
                if (
                    updated.status == TrialStatus.INFRA_ERROR
                    and updated.failure_category.value in ("infra_rate_limit", "infra_upstream")
                    and attempt_idx + 1 < max_attempts
                    and not self._cancel_flags.get(run_id)
                ):
                    delay = min(
                        run.guardrails.backoff_max_sec,
                        run.guardrails.backoff_base_sec * (2**attempt_idx),
                    )
                    self._emit(
                        run_id,
                        "trial_backoff",
                        f"Transient {updated.failure_category.value} on {trial.task_id}; retrying in {delay:.1f}s",
                        {"trial_id": updated.id, "delay_sec": delay},
                    )
                    await asyncio.sleep(delay)
                    trial = updated
                    continue
                break

        try:
            async with asyncio.TaskGroup() as group:
                for t in pending:
                    group.create_task(_worker(t))
        except asyncio.CancelledError:
            self._cancel_flags[run_id] = True
            for t in self.store.list_trials(run_id):
                if t.status in (TrialStatus.RUNNING, TrialStatus.PENDING):
                    t.status = TrialStatus.CANCELLED
                    t.termination_reason = "cancelled"
                    t.finished_at = utc_now_iso()
                    self.store.upsert_trial(t)

        final = self.store.recompute_run_counts(run_id) or run
        if self._cancel_flags.get(run_id):
            final.status = RunStatus.CANCELLED
            final.finished_at = utc_now_iso()
            self.store.save_run(final)
            self._emit(run_id, "run_cancelled", "Run cancelled by user")
        else:
            final.status = RunStatus.COMPLETED
            final.finished_at = utc_now_iso()
            self.store.save_run(final)
            self._emit(
                run_id,
                "run_completed",
                f"Run completed: {final.passed_trials}/{final.total_trials} passed, {final.infra_error_trials} infra errors",
                {
                    "passed_trials": final.passed_trials,
                    "failed_trials": final.failed_trials,
                    "infra_error_trials": final.infra_error_trials,
                },
            )
        return final

    def pause_run(self, run_id: str) -> RunRecord:
        run = self.store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run not found: {run_id}")
        if run.status != RunStatus.RUNNING or not self.is_active(run_id):
            raise ValueError("Pause using the active Run executor")
        ev = self._pause_flags.setdefault(run_id, asyncio.Event())
        ev.clear()
        run.status = RunStatus.PAUSED
        self.store.save_run(run)
        self._emit(run_id, "run_paused", "Run paused (active trials will finish cleanly, queued trials held)")
        return run

    def resume_run(self, run_id: str) -> RunRecord:
        run = self.store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run not found: {run_id}")
        if run.status not in (RunStatus.PAUSED, RunStatus.QUEUED):
            raise ValueError("Only a paused or queued Run can be resumed")
        if self.is_active(run_id):
            ev = self._pause_flags.setdefault(run_id, asyncio.Event())
            ev.set()
            run.status = RunStatus.RUNNING
            self.store.save_run(run)
            self._emit(run_id, "run_resumed", "Run resumed")
            return run
        return self.start_run_background(run_id)

    def cancel_run(self, run_id: str) -> RunRecord:
        run = self.store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run not found: {run_id}")
        if run.status not in (RunStatus.PAUSED, RunStatus.QUEUED, RunStatus.RUNNING):
            raise ValueError("This Run is already finished")
        if not self.is_active(run_id):
            with self.store.run_lock(run_id):
                for t in self.store.list_trials(run_id, status=TrialStatus.PENDING):
                    t.status = TrialStatus.CANCELLED
                    self.store.upsert_trial(t)
        self._cancel_flags[run_id] = True
        ev = self._pause_flags.setdefault(run_id, asyncio.Event())
        ev.set()
        task = self._tasks.get(run_id)
        if task and not task.done():
            task.cancel()
        run.status = RunStatus.CANCELLED
        run.finished_at = utc_now_iso()
        self.store.save_run(run)
        self._emit(run_id, "run_cancelled", "Run cancel requested")
        return run

    def retry_run(self, run_id: str, *, infra_only: bool = True, auto_start: bool = True) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run not found: {run_id}")
        if (
            run.reanalysis_of
            or self.is_active(run_id)
            or run.status in (RunStatus.RUNNING, RunStatus.QUEUED, RunStatus.PAUSED)
        ):
            raise ValueError("Only a finished, original Run can be retried")
        ensure_targets_enabled(run.targets_snapshot)
        if run.execution_mode == ExecutionMode.EZ_CODE_DAEMON:
            raise ValueError("ez-code Daemon is read-only")
        with self.store.run_lock(run_id):
            reset = self.store.reset_trials_for_retry(run_id, infra_only=infra_only)
        mode_lbl = "infra-only" if infra_only else "all-failed"
        self._emit(run_id, "run_retry", f"Reset {len(reset)} trials ({mode_lbl}) for retry")
        if reset and auto_start:
            self.start_run_background(run_id)
        return {"run_id": run_id, "reset_count": len(reset), "infra_only": infra_only}
