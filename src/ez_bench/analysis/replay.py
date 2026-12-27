"""Recompute a legacy run without touching its trials or calling a model."""

import json
import shutil
import uuid

from ez_bench.models import RunRecord, RunStatus, TrialRecord, TrialStatus, utc_now_iso
from ez_bench.storage import BenchStore
from ez_bench.telemetry.diagnostics import diagnose_saved
from ez_bench.telemetry.result import finalize_trial


def copy_v2(
    store: BenchStore,
    trial: TrialRecord,
    run_id: str,
    trial_id: str,
    version: str | None,
    *,
    record_attempt: bool = True,
):
    # v2 stores a sanitized tail in the DB and normalized events, not raw Harbor logs.
    # Never feed that projection back into the legacy scorer.
    path = store.trace_file_path(trial.run_id, trial.id, trial.attempt)
    trial.run_id = run_id
    trial.id = trial_id
    trial.trace_path = None
    if path.is_file() and not path.is_symlink() and not path.parent.is_symlink():
        trial.trace_path = store.write_trace_events(
            run_id, trial_id, store.trace_events(path), attempt=trial.attempt
        )
    if trial.diagnostics is None and trial.status not in (TrialStatus.PENDING, TrialStatus.SKIPPED):
        trial.diagnostics = diagnose_saved(trial, version)
    store.upsert_trial(trial, record_attempt=record_attempt)


def reanalyze(store: BenchStore, run_id: str) -> RunRecord:
    with store.run_lock(run_id):
        source = store.get_run(run_id)
        if not source or source.status not in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED):
            raise ValueError("Only a finished Run can be reanalyzed")
        if source.metrics_version > 2 or source.reanalysis_of:
            raise ValueError("Only original v1 or v2 runs can be reanalyzed")
        result = source.model_copy(deep=True)
        result.id = f"analysis-{uuid.uuid4().hex[:12]}"
        result.created_at = utc_now_iso()
        result.name = f"{source.name} · 재분석 v2"
        result.reanalysis_of = source.id
        result.baseline = result.favorite = False
        result.metrics_version = 2
        result.status = RunStatus.COMPLETED
        trials = store.list_trials(source.id)
        versions = {t.id: t.provider_version for t in source.targets_snapshot}
        try:
            if source.metrics_version == 2:
                store.create_run(result)
                for t in trials:
                    new_id = f"{result.id}-{uuid.uuid4().hex[:12]}"
                    # The current row can be a cancelled, never-started retry.
                    # Its attempt number still refers to a separate completed attempt.
                    copied_current = False
                    for attempt in store.attempts(t.id):
                        if attempt.attempt == t.attempt:
                            if t.status != TrialStatus.CANCELLED or t.started_at:
                                continue
                            copied_current = True
                        copy_v2(store, attempt, result.id, new_id, versions.get(t.target_id))
                    copy_v2(
                        store,
                        t,
                        result.id,
                        new_id,
                        versions.get(t.target_id),
                        record_attempt=not copied_current,
                    )
                return store.recompute_run_counts(result.id) or result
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
                        provider_version=versions.get(t.target_id),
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
