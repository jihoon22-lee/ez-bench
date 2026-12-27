"""Matrix run scheduler with per-target concurrency, RPM backoff, pause/resume, and SSE event bus."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import threading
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
from ez_bench.errors import BadRequestError, ConflictError, NotFoundError
from ez_bench.execution.capacity import HOST_SLOTS, trial_slot
from ez_bench.execution.experiments import source_tasks
from ez_bench.execution.manifest import versions
from ez_bench.execution.policy import describe_task
from ez_bench.execution.targets import ensure_targets_enabled, select_targets
from ez_bench.models import (
    ExecutionMode,
    FailureCategory,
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

logger = logging.getLogger("ez_bench.scheduler")

_RETRY_PRESERVE_FIELDS = (
    "id",
    "run_id",
    "target_id",
    "harness",
    "model",
    "benchmark_id",
    "task_id",
    "repeat_index",
    "plan_index",
    "attempt",
    "task_checksum",
    "effective_timeout_sec",
    "dataset_version",
    "network_policy",
    "image_digest",
    "task_timeout_sec",
    "metrics_version",
)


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


def _compare_prior_target(target: TargetSpec, prior: TargetSpec | None) -> list[str]:
    if prior is None:
        return []
    warnings: list[str] = []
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
    return warnings


def _estimate_duration(
    measured: dict[str, list[float]], tasks: list[dict[str, Any]], repeats: int, concurrency: int
) -> float | None:
    if not all(len(measured.get(task["benchmark_id"], [])) >= 3 for task in tasks):
        return None
    work = [median(measured[task["benchmark_id"]]) for task in tasks for _ in range(repeats)]
    lanes = [0.0] * concurrency
    for w in work:
        lanes[lanes.index(min(lanes))] += w
    return round(max(lanes), 1)


def _fresh_retry_trial(trial: TrialRecord) -> TrialRecord:
    return TrialRecord(**{k: getattr(trial, k) for k in _RETRY_PRESERVE_FIELDS})


class RunScheduler:
    """Orchestrates benchmark matrix runs with bounded worker pools, isolation, and SSE events."""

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
        self._state_lock = threading.RLock()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._pause_flags: dict[str, asyncio.Event] = {}
        self._cancel_flags: dict[str, bool] = {}
        self._subscribers: dict[str, dict[asyncio.Queue, asyncio.AbstractEventLoop]] = defaultdict(dict)

    def ensure_proxy_started(self) -> MeteringProxyServer:
        with self._state_lock:
            if self._proxy is None:
                # Bind 0.0.0.0 so Docker containers reaching host.docker.internal can connect on WSL2/Linux
                self._proxy = MeteringProxyServer(host="0.0.0.0", port=0, corp_net=self.corp_net)
                self._proxy.start()
            return self._proxy

    def live_progress(self, run_id: str) -> dict:
        data = self.store.progress(run_id)
        proxy = self._proxy
        data["inflight"] = {}
        for tid in data.pop("active"):
            if not proxy:
                continue
            stats = proxy.get_trial_stats(tid)
            if stats.get("http_requests"):
                data["inflight"][tid] = {
                    k: stats[k] for k in ("total_tokens", "http_requests", "usage_samples", "http_retries")
                }
        return data

    def shutdown(self) -> None:
        with self._state_lock:
            for task in list(self._tasks.values()):
                if not task.done():
                    task.cancel()
            proxy = self._proxy
            self._proxy = None
        if proxy is not None:
            proxy.stop()

    async def close(self) -> None:
        with self._state_lock:
            tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.shutdown()

    def subscribe(self, run_id: str) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        with self._state_lock:
            self._subscribers[run_id][q] = asyncio.get_running_loop()
        return q

    def unsubscribe(self, run_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        with self._state_lock:
            subs = self._subscribers.get(run_id)
            if subs and q in subs:
                del subs[q]

    def _emit(self, run_id: str, kind: str, message: str, payload: dict[str, Any] | None = None) -> None:
        clean_payload = redact_obj(payload or {})
        clean_msg = redact_text(message)
        seq = self.store.append_event(run_id, kind, clean_msg, clean_payload)
        event = {
            "seq": seq,
            "run_id": run_id,
            "kind": kind,
            "message": clean_msg,
            "payload": clean_payload,
            "created_at": utc_now_iso(),
        }
        with self._state_lock:
            subs = list(self._subscribers.get(run_id, {}).items())
        for queue, loop in subs:
            # Database writes and events can originate in a worker thread.
            try:
                loop.call_soon_threadsafe(self._notify, queue, event)
            except RuntimeError:
                self.unsubscribe(run_id, queue)

    @staticmethod
    def _notify(queue: asyncio.Queue, event: dict) -> None:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(event)

    def _resolve_task_plan(
        self, req: RunCreateRequest
    ) -> tuple[list[str], dict[str, list[tuple[str, Path | None]]], int]:
        preset = get_preset(req.preset)
        if preset is None:
            raise BadRequestError("Unknown preset")
        if req.preset == "custom" and not req.benchmarks:
            raise BadRequestError("커스텀 실행에 사용할 벤치마크를 선택하세요.")
        if len(set(req.benchmarks)) != len(req.benchmarks):
            raise BadRequestError("중복 벤치마크입니다.")
        benchmarks = list(req.benchmarks) if req.benchmarks else list(preset.benchmarks)
        repeats = req.repeats if req.repeats is not None else preset.repeats

        plan: dict[str, list[tuple[str, Path | None]]] = {}
        explicit_ids = set(req.task_ids)
        for bid in benchmarks:
            plan[bid] = self._select_benchmark_tasks(bid, req, preset.tasks_per_benchmark, explicit_ids)

        missing = explicit_ids - {name for items in plan.values() for name, _ in items}
        if missing:
            raise BadRequestError("선택에 포함되지 않은 태스크 · " + ", ".join(sorted(missing)))
        if not any(plan.values()):
            raise BadRequestError("선택된 과제가 없습니다.")
        return benchmarks, plan, repeats

    def _select_benchmark_tasks(
        self,
        bid: str,
        req: RunCreateRequest,
        preset_limits: dict[str, int],
        explicit_ids: set[str],
    ) -> list[tuple[str, Path | None]]:
        if get_benchmark(bid) is None:
            raise BadRequestError(f"Unknown benchmark: {bid}")
        cached = discover_cached_tasks(self.paths, bid)
        limit = req.max_tasks_per_benchmark
        if limit is None and not explicit_ids and bid in preset_limits:
            limit = preset_limits[bid]
        if cached:
            filtered = [p for p in cached if not explicit_ids or p.name in explicit_ids]
            selected = stratified_sample_tasks(filtered, limit, seed=req.seed)
            return [(p.name, p) for p in selected]
        if req.execution_mode == ExecutionMode.MOCK:
            count = min(limit or 6, 20)
            names = (
                sorted(explicit_ids)[:limit]
                if explicit_ids
                else [f"{bid}-task-{i + 1:03d}" for i in range(count)]
            )
            return [(n, None) for n in names]
        raise BadRequestError(f"{bid}: 데이터셋을 먼저 캐시에 준비하세요.")

    def _prior_targets(self, req: RunCreateRequest) -> dict[tuple[str, str], TargetSpec]:
        last_targets: dict[tuple[str, str], TargetSpec] = {}
        if req.execution_mode != ExecutionMode.HARBOR_OFFLINE:
            return last_targets
        for previous in self.store.list_runs(limit=50):
            if (
                previous.reanalysis_of
                or previous.diagnostic_of
                or previous.execution_mode != req.execution_mode
                or previous.profile_mode != req.profile_mode
            ):
                continue
            for snapshot in previous.targets_snapshot:
                last_targets.setdefault((snapshot.source_target_id or snapshot.id, snapshot.model), snapshot)
        return last_targets

    def plan_run(self, req: RunCreateRequest, targets: list[TargetSpec]) -> tuple[list[TargetSpec], dict]:
        selected = select_targets(req, targets)
        originals = source_tasks(self.store, req)
        if originals:
            plan = {}
            caches = {}
            for bid, task_id in originals:
                if bid not in caches:
                    caches[bid] = {p.name: p for p in discover_cached_tasks(self.paths, bid)}
                path = caches[bid].get(task_id)
                if path is None and req.execution_mode != ExecutionMode.MOCK:
                    raise BadRequestError(f"원본 과제 캐시가 없습니다 · {bid}/{task_id}")
                plan.setdefault(bid, []).append((task_id, path))
            benchmarks = list(plan)
            repeats = req.repeats or self.store.get_run(req.source_run_id).repeats
        else:
            benchmarks, plan, repeats = self._resolve_task_plan(req)
        guard = req.guardrails
        tasks: list[dict[str, Any]] = []
        warnings: list[str] = []
        blockers: list[str] = []
        if req.execution_mode == ExecutionMode.HARBOR_OFFLINE:
            if not shutil.which("docker"):
                warnings.append("Docker 실행 파일을 확인할 수 없습니다.")
            if shutil.disk_usage(self.paths.data_dir).free < 1024**3:
                warnings.append("데이터 경로의 여유 공간이 1 GiB 미만입니다.")

        for bid in benchmarks:
            for task_id, path in plan[bid]:
                task = describe_task(bid, task_id, path, guard)
                if originals:
                    orig = originals[bid, task_id]
                    if orig.task_checksum and orig.task_checksum != task["task_checksum"]:
                        blockers.append(f"{bid}/{task_id} · 원본과 내용 지문이 다릅니다.")
                    if orig.dataset_version and orig.dataset_version != task["dataset_version"]:
                        blockers.append(f"{bid}/{task_id} · 데이터셋 버전이 다릅니다.")
                    if not orig.task_checksum and req.execution_mode != ExecutionMode.MOCK:
                        warnings.append(f"{bid}/{task_id} · 원본 지문 미확인")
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
        if originals:
            source = self.store.get_run(req.source_run_id)
            if not source:
                raise BadRequestError("복제할 실행이 삭제됐습니다.")
            last_targets = {(t.source_target_id or t.id, t.model): t for t in source.targets_snapshot}
            if source.profile_mode != req.profile_mode or source.guardrails != req.guardrails:
                warnings.append("원본과 프로필 또는 실행 한도가 다릅니다.")
        else:
            last_targets = self._prior_targets(req)
        estimates: list[float] = []
        target_rows: list[dict[str, Any]] = []

        for target in selected:
            row, estimate = self._plan_target_row(
                target, req, tasks, repeats, last_targets, warnings, blockers
            )
            if estimate is not None:
                estimates.append(estimate)
            target_rows.append(row)

        identity = {
            "source_run_id": req.source_run_id,
            "seed": req.seed,
            "environment_notes": req.environment_notes,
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
            "estimated_tokens": sum(r["estimated_tokens"] for r in target_rows)
            if all(r["estimated_tokens"] is not None for r in target_rows)
            else None,
            "host_slots": HOST_SLOTS,
            "estimated_duration_sec": max(
                max(estimates),
                round(
                    sum(t * r["concurrency"] for t, r in zip(estimates, target_rows, strict=True))
                    / HOST_SLOTS,
                    1,
                ),
            )
            if len(estimates) == len(selected)
            else None,
            "warnings": warnings,
            "blockers": blockers,
            "ready": not blockers,
            "observational_limits": ["max_tokens", "max_turns", "tpm_limit"],
        }

    def _plan_target_row(
        self,
        target: TargetSpec,
        req: RunCreateRequest,
        tasks: list[dict[str, Any]],
        repeats: int,
        last_targets: dict[tuple[str, str], TargetSpec],
        warnings: list[str],
        blockers: list[str],
    ) -> tuple[dict[str, Any], float | None]:
        guard = req.guardrails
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
        warnings.extend(_compare_prior_target(target, prior))
        concurrency = min(guard.default_concurrency, target.concurrency)
        measured = self.store.recent_timings(target.id, target.model, req.profile_mode, req.execution_mode)
        estimate = _estimate_duration(measured, tasks, repeats, concurrency)
        usage = self.store.recent_usage(
            target.id, target.model, req.profile_mode, req.execution_mode, target.thinking_level
        )
        totals = {bid: median(values) for bid, values in usage.items() if len(values) >= 3}
        predicted = (
            round(sum(totals[t["benchmark_id"]] for t in tasks) * repeats)
            if all(t["benchmark_id"] in totals for t in tasks)
            else None
        )
        if req.execution_mode == ExecutionMode.HARBOR_OFFLINE and (
            not guard.use_metering_proxy or not target.proxy_ready
        ):
            message = f"{target.name} · 공통 네트워크 계측 불가"
            (blockers if guard.block_container_internet else warnings).append(message)
        return (
            {
                "id": target.id,
                "name": target.name,
                "harness": target.harness,
                "model": target.model,
                "thinking_level": target.thinking_level,
                "concurrency": concurrency,
                "proxy_ready": target.proxy_ready,
                "estimated_duration_sec": estimate,
                "estimated_tokens": predicted,
                "provider_version": target.provider_version,
                "adapter_snapshot": target.adapter_snapshot.model_dump(mode="json")
                if target.adapter_snapshot
                else None,
                "binary_digest": target.binary_digest,
                "config_digest": target.config_digest,
            },
            estimate,
        )

    def create_run(self, req: RunCreateRequest, targets: list[TargetSpec]) -> RunRecord:
        """Use exactly the same task selection and validation as preview."""
        selected_targets, preview = self.plan_run(req, targets)
        if req.preview_digest and req.preview_digest != preview["preview_digest"]:
            raise BadRequestError("미리보기 이후 실행 설정 또는 데이터셋이 변경됐습니다. 다시 확인하세요.")
        if not preview["ready"]:
            raise BadRequestError(" / ".join(preview["blockers"][:5]))
        benchmarks, repeats = preview["benchmarks"], preview["repeats"]
        run_id = f"run-{uuid.uuid4().hex[:10]}"
        run_name = (
            req.name.strip() or f"{req.preset} · {len(selected_targets)} targets × {len(benchmarks)} benches"
        )

        trials = [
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
            for item in preview["tasks"]
            for tgt in selected_targets
            for rep in range(repeats)
        ]

        for index, trial in enumerate(trials):
            trial.plan_index = index
        run = RunRecord(
            source_run_id=req.source_run_id,
            seed=req.seed,
            versions=versions(),
            environment_notes=req.environment_notes,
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
            thinking_level=None if req.thinking_levels else req.thinking_level,
            pin_single_model=req.pin_single_model,
            execution_mode=req.execution_mode,
            guardrails=req.guardrails,
            notes=req.notes,
            total_trials=len(trials),
        )
        self.store.create_plan(run, trials)
        self._emit(
            run_id,
            "run_created",
            f"Created run '{run_name}' ({len(trials)} trials across {len(selected_targets)} targets)",
            {"total_trials": len(trials), "benchmarks": benchmarks},
        )
        return run

    def start_run_background(self, run_id: str) -> RunRecord:
        with self._state_lock:
            run = self.store.get_run(run_id)
            if run is None:
                raise NotFoundError(f"Run not found: {run_id}")
            if self.is_active(run_id):
                return run
            ensure_targets_enabled(run.targets_snapshot)
            if run.execution_mode == ExecutionMode.EZ_CODE_DAEMON:
                raise BadRequestError("ez-code Daemon is read-only")
            if run.reanalysis_of:
                raise ConflictError("Reanalysis is read-only")
            with self.store.run_lock(run_id):
                if run.status == RunStatus.RUNNING:
                    raise ConflictError("This Run already has an active owner")
            self._cancel_flags[run_id] = False
            ev = self._pause_flags.setdefault(run_id, asyncio.Event())
            ev.set()
            task = asyncio.create_task(self.execute_run(run_id), name=f"ez-bench-{run_id}")
            self._tasks[run_id] = task

            def cleanup(done: asyncio.Task) -> None:
                with self._state_lock:
                    if self._tasks.get(run_id) is done:
                        self._tasks.pop(run_id, None)
                        self._pause_flags.pop(run_id, None)
                        self._cancel_flags.pop(run_id, None)
                if not done.cancelled():
                    exc = done.exception()
                    if exc is not None:
                        logger.error(
                            "Background run %s failed: %s",
                            run_id,
                            redact_text(f"{type(exc).__name__}: {exc}"),
                        )

            task.add_done_callback(cleanup)
            return run

    def is_active(self, run_id: str) -> bool:
        with self._state_lock:
            return run_id in self._tasks and not self._tasks[run_id].done()

    async def execute_run(self, run_id: str) -> RunRecord:
        with self.store.run_lock(run_id):
            run = await asyncio.to_thread(self.store.get_run, run_id)
            if not run:
                raise NotFoundError("Unknown Run")
            if run.reanalysis_of:
                raise ConflictError("Reanalysis is read-only")
            ensure_targets_enabled(run.targets_snapshot)
            try:
                return await self._execute_owned(run_id)
            except asyncio.CancelledError:
                if not self._cancel_flags.get(run_id):
                    await asyncio.to_thread(self.store.recover_owned_run, run_id)
                raise
            except Exception as exc:
                logger.error("Run %s crashed: %s", run_id, redact_text(f"{type(exc).__name__}: {exc}"))
                run = await asyncio.to_thread(self.store.recompute_run_counts, run_id) or run
                run.status = RunStatus.FAILED
                run.finished_at = utc_now_iso()
                await asyncio.to_thread(self.store.save_run, run)
                await asyncio.to_thread(self._emit, run.id, "run_failed", f"{type(exc).__name__}: {exc}")
                return run

    async def _run_trial_with_retries(
        self,
        trial: TrialRecord,
        *,
        run: RunRecord,
        target: TargetSpec,
        sem: asyncio.Semaphore,
        limiter: _TargetRateLimiter,
        task_dir: Path | None,
        proxy: MeteringProxyServer | None,
        pause_ev: asyncio.Event,
        strikes: dict[str, int],
    ) -> None:
        max_attempts = 1 + (
            run.guardrails.max_infra_retries if run.execution_mode != ExecutionMode.MOCK else 0
        )
        for attempt_idx in range(max_attempts):
            await pause_ev.wait()
            if self._cancel_flags.get(run.id):
                trial.status = TrialStatus.CANCELLED
                await asyncio.to_thread(self.store.upsert_trial, trial)
                return

            async with sem:
                await pause_ev.wait()
                if self._cancel_flags.get(run.id):
                    trial.status = TrialStatus.CANCELLED
                    await asyncio.to_thread(self.store.upsert_trial, trial)
                    return

                if strikes[target.id] >= 5:
                    return
                await limiter.acquire()
                await pause_ev.wait()
                if self._cancel_flags.get(run.id):
                    trial.status = TrialStatus.CANCELLED
                    await asyncio.to_thread(self.store.upsert_trial, trial)
                    return

                async with trial_slot(self.paths.db_path.parent, pause_ev):
                    if strikes[target.id] >= 5:
                        return
                    await pause_ev.wait()
                    await asyncio.to_thread(
                        self._emit,
                        run.id,
                        "trial_started",
                        f"[{target.name}] {trial.benchmark_id}/{trial.task_id} (rep {trial.repeat_index + 1})",
                        {"trial_id": trial.id, "target_id": target.id, "task_id": trial.task_id},
                    )
                    if trial.attempt and trial.status == TrialStatus.INFRA_ERROR:
                        trial = _fresh_retry_trial(trial)

                    if trial.attempt:
                        history = await asyncio.to_thread(self.store.attempts, trial.id)
                        trial.previous_tokens = (
                            sum(a.metrics.total_tokens for a in history)
                            if len(history) == trial.attempt and all(a.metrics.usage_samples for a in history)
                            else None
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

                will_retry = (
                    updated.status == TrialStatus.INFRA_ERROR
                    and updated.failure_category.value in ("infra_rate_limit", "infra_upstream")
                    and attempt_idx + 1 < max_attempts
                    and not self._cancel_flags.get(run.id)
                )
                if not will_retry and run.execution_mode != ExecutionMode.MOCK and strikes[target.id] < 5:
                    strikes[target.id] = (
                        strikes[target.id] + 1 if updated.status == TrialStatus.INFRA_ERROR else 0
                    )
                    if strikes[target.id] == 5:
                        await asyncio.to_thread(
                            self._emit,
                            run.id,
                            "target_paused",
                            f"{target.name} · 연속 인프라 오류 5회, 신규 시작 보류",
                            {"target_id": target.id},
                        )
            refreshed_run = await asyncio.to_thread(self.store.recompute_run_counts, run.id)
            await asyncio.to_thread(
                self._emit,
                run.id,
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

            if will_retry:
                delay = min(
                    run.guardrails.backoff_max_sec,
                    run.guardrails.backoff_base_sec * (2**attempt_idx),
                )
                await asyncio.to_thread(
                    self._emit,
                    run.id,
                    "trial_backoff",
                    f"Transient {updated.failure_category.value} on {trial.task_id}; retrying in {delay:.1f}s",
                    {"trial_id": updated.id, "delay_sec": delay},
                )
                await asyncio.sleep(delay)
                trial = updated
                continue
            break

    async def _execute_owned(self, run_id: str) -> RunRecord:
        """Execute all PENDING trials via a bounded worker pool with per-trial fault isolation."""
        run = await asyncio.to_thread(self.store.get_run, run_id)
        if run is None:
            raise NotFoundError(f"Run not found: {run_id}")

        with self._state_lock:
            self._cancel_flags[run_id] = False
            pause_ev = self._pause_flags.setdefault(run_id, asyncio.Event())
            pause_ev.set()

        run.status = RunStatus.RUNNING
        run.finished_at = None
        if not run.started_at:
            run.started_at = utc_now_iso()
        await asyncio.to_thread(self.store.save_run, run)
        await asyncio.to_thread(
            self._emit, run_id, "run_started", f"Run started ({run.execution_mode.value})"
        )

        proxy: MeteringProxyServer | None = None
        if run.execution_mode == ExecutionMode.HARBOR_OFFLINE and run.guardrails.use_metering_proxy:
            proxy = await asyncio.to_thread(self.ensure_proxy_started)

        target_map = {t.id: t for t in run.targets_snapshot}
        sems: dict[str, asyncio.Semaphore] = {}
        limiters: dict[str, _TargetRateLimiter] = {}
        total_slots = 0
        for tid, tgt in target_map.items():
            conc = max(1, min(tgt.concurrency, run.guardrails.default_concurrency or tgt.concurrency))
            sems[tid] = asyncio.Semaphore(conc)
            limiters[tid] = _TargetRateLimiter(tgt.rpm_limit)
            total_slots += conc

        task_path_map: dict[tuple[str, str], Path] = {}
        for bid in run.benchmarks:
            for p in await asyncio.to_thread(discover_cached_tasks, self.paths, bid):
                task_path_map[(bid, p.name)] = p

        pending = await asyncio.to_thread(
            self.store.list_trials, run_id, status=TrialStatus.PENDING, include_blobs=False
        )
        if pending and all(t.plan_index is not None for t in pending):
            pending.sort(key=lambda t: t.plan_index)
        queue: asyncio.Queue[TrialRecord] = asyncio.Queue()
        for t in pending:
            queue.put_nowait(t)

        strikes: dict[str, int] = defaultdict(int)

        async def _pool_worker() -> None:
            while True:
                try:
                    trial = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    await self._run_trial_with_retries(
                        trial,
                        run=run,
                        target=target_map[trial.target_id],
                        sem=sems[trial.target_id],
                        limiter=limiters[trial.target_id],
                        task_dir=task_path_map.get((trial.benchmark_id, trial.task_id)),
                        proxy=proxy,
                        pause_ev=pause_ev,
                        strikes=strikes,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # Isolate unexpected trial errors so sibling trials finish cleanly.
                    logger.error(
                        "Trial %s failed unexpectedly: %s",
                        trial.id,
                        redact_text(f"{type(exc).__name__}: {exc}"),
                    )
                    trial.status = TrialStatus.INFRA_ERROR
                    trial.failure_category = FailureCategory.INFRA_UNKNOWN
                    trial.failure_reason = redact_text(f"{type(exc).__name__}: {exc}")[:500]
                    trial.termination_reason = "runtime_error"
                    trial.finished_at = utc_now_iso()
                    await asyncio.to_thread(self.store.upsert_trial, trial)
                    await asyncio.to_thread(self.store.recompute_run_counts, run_id)
                    await asyncio.to_thread(
                        self._emit,
                        run_id,
                        "trial_finished",
                        f"[{trial.target_id}] {trial.task_id} -> infra_error (infra_unknown)",
                        {"trial_id": trial.id, "status": "infra_error", "failure_category": "infra_unknown"},
                    )
                finally:
                    queue.task_done()

        worker_count = min(len(pending), max(1, total_slots))
        workers = [asyncio.create_task(_pool_worker()) for _ in range(worker_count)]
        try:
            if workers:
                await asyncio.gather(*workers)
        except asyncio.CancelledError:
            for w in workers:
                if not w.done():
                    w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            if not self._cancel_flags.get(run_id):
                raise
            for t in await asyncio.to_thread(self.store.list_trials, run_id, include_blobs=False):
                if t.status in (TrialStatus.RUNNING, TrialStatus.PENDING):
                    t.status = TrialStatus.CANCELLED
                    t.termination_reason = "cancelled"
                    t.finished_at = utc_now_iso()
                    await asyncio.to_thread(self.store.upsert_trial, t)

        final = await asyncio.to_thread(self.store.recompute_run_counts, run_id) or run
        if self._cancel_flags.get(run_id):
            final.status = RunStatus.CANCELLED
            final.finished_at = utc_now_iso()
            await asyncio.to_thread(self.store.save_run, final)
            await asyncio.to_thread(self._emit, run_id, "run_cancelled", "Run cancelled by user")
        elif final.completed_trials < final.total_trials:
            final.status = RunStatus.PAUSED
            final.finished_at = None
            await asyncio.to_thread(self.store.save_run, final)
            await asyncio.to_thread(
                self._emit,
                run_id,
                "run_paused",
                "인프라 오류가 반복된 타깃의 대기 작업이 남았습니다. 환경 확인 후 재개하세요.",
            )
        else:
            final.status = RunStatus.COMPLETED
            final.finished_at = utc_now_iso()
            await asyncio.to_thread(self.store.save_run, final)
            await asyncio.to_thread(
                self._emit,
                run_id,
                "run_completed",
                f"Run completed: {final.passed_trials}/{final.total_trials} passed, {final.infra_error_trials} infra errors",
                {
                    "passed_trials": final.passed_trials,
                    "failed_trials": final.failed_trials,
                    "infra_error_trials": final.infra_error_trials,
                },
            )
        await asyncio.to_thread(self.store.prune_run_events, run_id)
        return final

    def pause_run(self, run_id: str) -> RunRecord:
        with self._state_lock:
            run = self.store.get_run(run_id)
            if run is None:
                raise NotFoundError(f"Run not found: {run_id}")
            if run.status != RunStatus.RUNNING or not self.is_active(run_id):
                raise ConflictError("Pause using the active Run executor")
            ev = self._pause_flags.setdefault(run_id, asyncio.Event())
            ev.clear()
            run.status = RunStatus.PAUSED
            self.store.save_run(run)
            self._emit(
                run_id, "run_paused", "Run paused (active trials will finish cleanly, queued trials held)"
            )
            return run

    def resume_run(self, run_id: str) -> RunRecord:
        with self._state_lock:
            run = self.store.get_run(run_id)
            if run is None:
                raise NotFoundError(f"Run not found: {run_id}")
            if run.status not in (RunStatus.PAUSED, RunStatus.QUEUED):
                raise ConflictError("Only a paused or queued Run can be resumed")
            if self.is_active(run_id):
                ev = self._pause_flags.setdefault(run_id, asyncio.Event())
                ev.set()
                run.status = RunStatus.RUNNING
                self.store.save_run(run)
                self._emit(run_id, "run_resumed", "Run resumed")
                return run
            return self.start_run_background(run_id)

    def cancel_run(self, run_id: str) -> RunRecord:
        with self._state_lock:
            run = self.store.get_run(run_id)
            if run is None:
                raise NotFoundError(f"Run not found: {run_id}")
            if run.status not in (RunStatus.PAUSED, RunStatus.QUEUED, RunStatus.RUNNING):
                raise ConflictError("This Run is already finished")
            if not self.is_active(run_id):
                with self.store.run_lock(run_id):
                    for t in self.store.list_trials(run_id, status=TrialStatus.PENDING, include_blobs=False):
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
        with self._state_lock:
            run = self.store.get_run(run_id)
            if run is None:
                raise NotFoundError(f"Run not found: {run_id}")
            if (
                run.reanalysis_of
                or self.is_active(run_id)
                or run.status in (RunStatus.RUNNING, RunStatus.QUEUED, RunStatus.PAUSED)
            ):
                raise ConflictError("Only a finished, original Run can be retried")
            ensure_targets_enabled(run.targets_snapshot)
            if run.execution_mode == ExecutionMode.EZ_CODE_DAEMON:
                raise BadRequestError("ez-code Daemon is read-only")
            with self.store.run_lock(run_id):
                if infra_only:
                    reset = self.store.reset_trials_for_retry(run_id)
                else:
                    reset = self._diagnostic_run(run)
                    if reset:
                        run_id = reset[0].run_id
            mode_lbl = "infra-only" if infra_only else "all-failed"
            self._emit(run_id, "run_retry", f"Reset {len(reset)} trials ({mode_lbl}) for retry")
            if reset and auto_start:
                self.start_run_background(run_id)
            return {"run_id": run_id, "reset_count": len(reset), "infra_only": infra_only}

    def _diagnostic_run(self, original: RunRecord) -> list[TrialRecord]:
        """Give failures another attempt without selectively inflating the baseline."""
        rows = [
            t
            for t in self.store.list_trials(original.id, include_blobs=False)
            if t.status in (TrialStatus.INFRA_ERROR, TrialStatus.FAILED, TrialStatus.CANCELLED)
        ]
        if not rows:
            return []
        rid = f"run-{uuid.uuid4().hex[:10]}"
        target_ids = {t.target_id for t in rows}
        targets = [t for t in original.targets_snapshot if t.id in target_ids]
        child = original.model_copy(
            update=dict(
                id=rid,
                name=f"{original.name} · 실패 재평가",
                diagnostic_of=original.id,
                baseline=False,
                favorite=False,
                versions=versions(),
                status=RunStatus.QUEUED,
                created_at=utc_now_iso(),
                started_at=None,
                finished_at=None,
                targets_snapshot=targets,
                target_ids=[t.id for t in targets],
                benchmarks=list(dict.fromkeys(t.benchmark_id for t in rows)),
                total_trials=len(rows),
                completed_trials=0,
                passed_trials=0,
                failed_trials=0,
                infra_error_trials=0,
            )
        )
        trials = [
            _fresh_retry_trial(t).model_copy(
                update=dict(id=f"{rid}-{uuid.uuid4().hex[:12]}", run_id=rid, attempt=0)
            )
            for t in rows
        ]
        self.store.create_plan(child, trials)
        return trials
