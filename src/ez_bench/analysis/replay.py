"""Recompute a legacy run without touching its trials or calling a model."""

import json
import shutil
import uuid

from ez_bench.models import RunRecord, RunStatus, TrialStatus, utc_now_iso
from ez_bench.storage import BenchStore
from ez_bench.telemetry.result import finalize_trial


def reanalyze(store: BenchStore, run_id: str) -> RunRecord:
    with store.run_lock(run_id):
        source = store.get_run(run_id)
        if not source or source.status not in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED):
            raise ValueError("Only a finished Run can be reanalyzed")
        if source.metrics_version >= 2 or source.reanalysis_of:
            raise ValueError("This Run already uses metrics v2")
        result = source.model_copy(deep=True)
        result.id = f"analysis-{uuid.uuid4().hex[:12]}"
        result.created_at = utc_now_iso()
        result.name = f"{source.name} · 재분석 v2"
        result.reanalysis_of = source.id
        result.metrics_version = 2
        result.status = RunStatus.COMPLETED
        trials = store.list_trials(source.id)
        try:
            for t in trials:
                directory = store.paths.trials_dir / run_id / t.id
                t.id = f"{result.id}-{uuid.uuid4().hex[:12]}"
                t.run_id = result.id
                t.trace_path = None
                t.effective_timeout_sec = source.guardrails.task_timeout_sec
                if t.status in (TrialStatus.CANCELLED, TrialStatus.PENDING, TrialStatus.SKIPPED):
                    t.status = TrialStatus.SKIPPED
                    continue
                report = directory / "result.json"
                log = directory / "agent/ez-bench-stream.jsonl"
                if not report.is_file() or not log.is_file() or report.is_symlink() or directory.is_symlink():
                    t.telemetry_status = "missing"
                    t.warnings.append("원본 로그 없음 · 기존 결과만 보존")
                    continue
                try:
                    data = json.loads(report.read_text(encoding="utf-8"))
                    lock = directory / "lock.json"
                    if lock.is_file() and not lock.is_symlink():
                        t.task_checksum = json.loads(lock.read_text("utf-8")).get("task", {}).get("digest")
                    events = finalize_trial(
                        t,
                        directory,
                        data,
                        duration=t.metrics.duration_sec,
                        max_turns=source.guardrails.max_turns,
                    )
                except (OSError, ValueError, TypeError, AttributeError):
                    t.telemetry_status = "missing"
                    t.warnings.append("원본 로그 해석 불가")
                    continue
                if t.attempt > 1:
                    t.warnings.append("마지막 시도의 로그만 남아 있습니다.")
                t.trace_path = store.write_trace_events(t.run_id, t.id, events, attempt=t.attempt)
            store.create_run(result)
            store.bulk_create_trials(trials)
            return store.recompute_run_counts(result.id) or result
        except Exception:
            store.delete_run(result.id)
            shutil.rmtree(store.paths.traces_dir / result.id, ignore_errors=True)
            raise
