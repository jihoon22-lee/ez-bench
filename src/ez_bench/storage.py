"""SQLite WAL persistence and redacted JSONL trace store (strictly outside repo)."""

from __future__ import annotations

import fcntl
import json
import re
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ez_bench.config import BenchPaths
from ez_bench.models import (
    FailureCategory,
    RunRecord,
    RunStatus,
    TrialRecord,
    TrialStatus,
    utc_now_iso,
)
from ez_bench.redaction import redact_obj, redact_text

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    preset TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trials (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    benchmark_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    repeat_index INTEGER NOT NULL,
    status TEXT NOT NULL,
    failure_category TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_trials_run_status ON trials(run_id, status);
CREATE INDEX IF NOT EXISTS idx_trials_run_target ON trials(run_id, target_id, benchmark_id);

CREATE TABLE IF NOT EXISTS trial_attempts (
    trial_id TEXT NOT NULL REFERENCES trials(id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY(trial_id, attempt)
);

CREATE TABLE IF NOT EXISTS reanalyses (
    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    original_id TEXT NOT NULL,
    metrics_version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS run_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_events_run_seq ON run_events(run_id, seq);
"""


class BenchStore:
    """Thread-safe SQLite + JSONL store for runs, trials, checkpoints, and traces."""

    def __init__(self, paths: BenchPaths) -> None:
        self.paths = paths
        self.paths.ensure_dirs()
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.paths.db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create_run(self, run: RunRecord) -> RunRecord:
        run.name = redact_text(run.name)
        run.notes = redact_text(run.notes)
        run.updated_at = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO runs (id, name, status, preset, payload_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id,
                    run.name,
                    run.status.value,
                    run.preset,
                    json.dumps(redact_obj(run.model_dump(mode="json")), ensure_ascii=False),
                    run.created_at,
                    run.updated_at,
                ),
            )
            if run.reanalysis_of:
                self._conn.execute(
                    "INSERT INTO reanalyses VALUES (?,?,?)", (run.id, run.reanalysis_of, run.metrics_version)
                )
            self._conn.commit()
        return run

    def save_run(self, run: RunRecord) -> RunRecord:
        # The executor may hold a snapshot from before a concurrent rename.
        # Change the name only through rename_run, never on a progress update.
        run.notes = redact_text(run.notes)
        run.updated_at = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE runs
                SET status = ?, preset = ?, payload_json = json_set(?, '$.name', name), updated_at = ?
                WHERE id = ?
                """,
                (
                    run.status.value,
                    run.preset,
                    json.dumps(redact_obj(run.model_dump(mode="json")), ensure_ascii=False),
                    run.updated_at,
                    run.id,
                ),
            )
            self._conn.commit()
        return self.get_run(run.id) or run

    def rename_run(self, run_id: str, name: str) -> RunRecord:
        name = redact_text(name.strip())
        if not 1 <= len(name) <= 160:
            raise ValueError("실행 이름은 1~160자로 입력하세요.")
        now = utc_now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                """UPDATE runs SET name=?, updated_at=?,
                   payload_json=json_set(payload_json, '$.name', ?, '$.updated_at', ?) WHERE id=?""",
                (name, now, name, now, run_id),
            )
            run = self.get_run(run_id)
            if run is None:
                raise ValueError("Run not found")
            return run

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT payload_json FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        return RunRecord.model_validate_json(row["payload_json"])

    def list_runs(self, limit: int = 50) -> list[RunRecord]:
        return self.search_runs(limit=limit)[0]

    def search_runs(
        self, limit: int = 50, offset: int = 0, q: str = "", status: RunStatus | None = None
    ) -> tuple[list[RunRecord], int]:
        conditions, values = [], []
        if status:
            conditions.append("status = ?")
            values.append(status.value)
        if q.strip():
            conditions.append("""instr(lower(name || ' ' || id || ' ' || preset || ' ' ||
                coalesce(json_extract(payload_json,'$.benchmarks'), '') || ' ' ||
                coalesce(json_extract(payload_json,'$.target_ids'), '')), lower(?)) > 0""")
            values.append(q.strip())
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self._lock:
            count = self._conn.execute("SELECT count(*) FROM runs" + where, values).fetchone()[0]
            rows = self._conn.execute(
                "SELECT payload_json FROM runs" + where + " ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
                (*values, limit, offset),
            ).fetchall()
        return [RunRecord.model_validate_json(r["payload_json"]) for r in rows], count

    def delete_finished_run(self, run_id: str) -> bool:
        with self.run_lock(run_id):
            run = self.get_run(run_id)
            if run and run.status in (RunStatus.RUNNING, RunStatus.QUEUED, RunStatus.PAUSED):
                raise ValueError("Finish or cancel this Run before deleting it")
            return self.delete_run(run_id)

    def delete_run(self, run_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            self._conn.commit()
        return cur.rowcount > 0

    def upsert_trial(self, trial: TrialRecord) -> TrialRecord:
        trial.updated_at = utc_now_iso()
        trial.last_output = redact_text(trial.last_output)
        trial.failure_reason = redact_text(trial.failure_reason)
        trial.verifier_output = redact_text(trial.verifier_output)
        trial.diff_excerpt = redact_text(trial.diff_excerpt)
        payload = json.dumps(redact_obj(trial.model_dump(mode="json")), ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO trials (
                    id, run_id, target_id, benchmark_id, task_id, repeat_index,
                    status, failure_category, payload_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status = excluded.status,
                    failure_category = excluded.failure_category,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    trial.id,
                    trial.run_id,
                    trial.target_id,
                    trial.benchmark_id,
                    trial.task_id,
                    trial.repeat_index,
                    trial.status.value,
                    trial.failure_category.value,
                    payload,
                    trial.updated_at,
                ),
            )
            if trial.attempt and trial.status != TrialStatus.PENDING:
                self._conn.execute(
                    "INSERT OR REPLACE INTO trial_attempts VALUES (?, ?, ?)",
                    (trial.id, trial.attempt, payload),
                )
            self._conn.commit()
        return trial

    def attempts(self, trial_id: str) -> list[TrialRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM trial_attempts WHERE trial_id=? ORDER BY attempt", (trial_id,)
            ).fetchall()
        return [TrialRecord.model_validate_json(row[0]) for row in rows]

    @contextmanager
    def run_lock(self, run_id: str):
        """Release automatically on process death. Never recover an active owner."""
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
            raise ValueError("Invalid run identifier")
        with (self.paths.db_path.parent / f"{run_id}.lock").open("a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Run is owned by another active executor") from exc
            yield

    def bulk_create_trials(self, trials: list[TrialRecord]) -> None:
        now = utc_now_iso()
        rows = []
        for t in trials:
            t.updated_at = now
            rows.append(
                (
                    t.id,
                    t.run_id,
                    t.target_id,
                    t.benchmark_id,
                    t.task_id,
                    t.repeat_index,
                    t.status.value,
                    t.failure_category.value,
                    json.dumps(redact_obj(t.model_dump(mode="json")), ensure_ascii=False),
                    t.updated_at,
                )
            )
        with self._lock:
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO trials (
                    id, run_id, target_id, benchmark_id, task_id, repeat_index,
                    status, failure_category, payload_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            self._conn.commit()

    def get_trial(self, trial_id: str) -> TrialRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT payload_json FROM trials WHERE id = ?", (trial_id,)).fetchone()
        if row is None:
            return None
        return TrialRecord.model_validate_json(row["payload_json"])

    def list_trials(
        self,
        run_id: str,
        *,
        status: TrialStatus | None = None,
        target_id: str | None = None,
        benchmark_id: str | None = None,
    ) -> list[TrialRecord]:
        clauses = ["run_id = ?"]
        params: list[Any] = [run_id]
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if target_id is not None:
            clauses.append("target_id = ?")
            params.append(target_id)
        if benchmark_id is not None:
            clauses.append("benchmark_id = ?")
            params.append(benchmark_id)
        sql = f"SELECT payload_json FROM trials WHERE {' AND '.join(clauses)} ORDER BY benchmark_id, task_id, target_id, repeat_index"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [TrialRecord.model_validate_json(r["payload_json"]) for r in rows]

    def recent_timings(self, target_id: str, model: str, profile: str, mode: str) -> dict[str, list[float]]:
        """Pool only comparable, original trials for the duration preview."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT t.benchmark_id, json_extract(t.payload_json, '$.metrics.duration_sec')
                  FROM trials t JOIN runs r ON r.id=t.run_id
                 WHERE t.target_id=? AND json_extract(t.payload_json,'$.model')=?
                   AND t.status IN ('passed','failed')
                   AND json_extract(r.payload_json,'$.profile_mode')=?
                   AND json_extract(r.payload_json,'$.execution_mode')=?
                   AND json_extract(r.payload_json,'$.reanalysis_of') IS NULL
                 ORDER BY t.updated_at DESC LIMIT 500
            """,
                (target_id, model, profile, mode),
            ).fetchall()
        timings: dict[str, list[float]] = {}
        for bid, seconds in rows:
            if seconds and seconds > 0:
                timings.setdefault(bid, []).append(seconds)
        return timings

    def reset_trials_for_retry(self, run_id: str, *, infra_only: bool = True) -> list[TrialRecord]:
        """Reset failed trials back to PENDING so checkpointed runs can selectively retry."""
        trials = self.list_trials(run_id)
        reset: list[TrialRecord] = []
        for t in trials:
            if infra_only:
                should_reset = t.status == TrialStatus.INFRA_ERROR or t.failure_category.is_infra
            else:
                should_reset = t.status in {
                    TrialStatus.FAILED,
                    TrialStatus.INFRA_ERROR,
                    TrialStatus.CANCELLED,
                }
            if should_reset:
                if t.attempt:
                    self.upsert_trial(t)
                t.trace_path = None
                t.diff_excerpt = t.verifier_output = t.last_output = t.last_tool = ""
                t.warnings.clear()
                t.diagnostics = None
                t.adapter_snapshot = None
                t.adapter_status = None
                t.harness_version = None
                t.metrics = type(t.metrics)()
                t.termination_reason = t.verifier_status = t.telemetry_status = "unknown"
                t.status = TrialStatus.PENDING
                t.failure_category = FailureCategory.NONE
                t.failure_reason = ""
                t.started_at = None
                t.finished_at = None
                self.upsert_trial(t)
                reset.append(t)
        self.recompute_run_counts(run_id)
        return reset

    def recompute_run_counts(self, run_id: str) -> RunRecord | None:
        run = self.get_run(run_id)
        if run is None:
            return None
        with self._lock:
            counts = dict(
                self._conn.execute(
                    "SELECT status,COUNT(*) FROM trials WHERE run_id=? GROUP BY status", (run_id,)
                ).fetchall()
            )
        run.total_trials = sum(counts.values())
        run.passed_trials = counts.get("passed", 0)
        run.failed_trials = counts.get("failed", 0)
        run.infra_error_trials = counts.get("infra_error", 0)
        run.completed_trials = sum(counts.get(s, 0) for s in ("passed", "failed", "infra_error", "skipped"))
        return self.save_run(run)

    def append_event(
        self, run_id: str, kind: str, message: str, payload: dict[str, Any] | None = None
    ) -> int:
        now = utc_now_iso()
        clean_msg = redact_text(message)
        clean_payload = redact_obj(payload or {})
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO run_events (run_id, kind, message, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, kind, clean_msg, json.dumps(clean_payload, ensure_ascii=False), now),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def list_events(
        self, run_id: str, *, after_seq: int = 0, limit: int = 200, tail: bool = False
    ) -> list[dict[str, Any]]:
        order = "DESC" if tail else "ASC"
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT seq, run_id, kind, message, payload_json, created_at
                FROM run_events
                WHERE run_id = ? AND seq > ?
                ORDER BY seq {order}
                LIMIT ?
                """,
                (run_id, after_seq, limit),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "seq": r["seq"],
                    "run_id": r["run_id"],
                    "kind": r["kind"],
                    "message": r["message"],
                    "payload": json.loads(r["payload_json"]),
                    "created_at": r["created_at"],
                }
            )
        return out[::-1] if tail else out

    def trace_file_path(self, run_id: str, trial_id: str, attempt: int | None = None) -> Path:
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]+", key) for key in (run_id, trial_id)):
            raise ValueError("Invalid trace identifier")
        folder = self.paths.traces_dir / run_id
        suffix = f".a{attempt}" if attempt else ""
        return folder / f"{trial_id}{suffix}.jsonl"

    def write_trace_events(
        self,
        run_id: str,
        trial_id: str,
        events: Iterable[dict[str, Any]],
        *,
        extra_secrets: tuple[str, ...] = (),
        attempt: int | None = None,
    ) -> str:
        path = self.trace_file_path(run_id, trial_id, attempt)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with path.open("w", encoding="utf-8") as fh:
            for ev in events:
                clean = redact_obj(ev, extra_secrets)
                fh.write(json.dumps(clean, ensure_ascii=False) + "\n")
        return str(path)

    def read_trace_events(
        self, run_id: str, trial_id: str, limit: int = 500, *, offset: int = 0, attempt: int | None = None
    ) -> list[dict[str, Any]]:
        trial = self.get_trial(trial_id)
        if not trial or trial.run_id != run_id:
            return []
        path = self.trace_file_path(run_id, trial_id, attempt or trial.attempt)
        if not path.is_file() and (not attempt or attempt == trial.attempt and trial.metrics_version == 1):
            path = self.trace_file_path(run_id, trial_id)
        return list(self.trace_events(path, offset=offset, limit=limit))

    @staticmethod
    def trace_events(path: Path, *, offset: int = 0, limit: int | None = None) -> Iterator[dict[str, Any]]:
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx < offset:
                    continue
                if limit is not None and idx >= offset + limit:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    yield redact_obj(json.loads(line))
                except json.JSONDecodeError:
                    yield {"type": "raw", "text": redact_text(line)}

    def mark_interrupted_runs_paused(self) -> int:
        """On server restart, convert stranded RUNNING runs/trials cleanly to PAUSED/PENDING."""
        count = 0
        for run in self.list_runs(limit=-1):
            if run.status not in (RunStatus.RUNNING, RunStatus.PAUSED):
                continue
            try:
                with self.run_lock(run.id):
                    if self._recover_run(run.id):
                        count += 1
            except ValueError:
                continue
        return count

    def _recover_run(self, run_id: str) -> bool:
        run = self.get_run(run_id)
        if not run or run.status not in (RunStatus.RUNNING, RunStatus.PAUSED):
            return False
        running = self.list_trials(run.id, status=TrialStatus.RUNNING)
        if run.status == RunStatus.PAUSED and not running:
            return False
        for trial in running:
            trial.status = TrialStatus.CANCELLED
            trial.termination_reason = "interrupted"
            self.upsert_trial(trial)
            trial.status = TrialStatus.PENDING
            trial.adapter_snapshot = None
            trial.adapter_status = None
            self.upsert_trial(trial)
        run.status = RunStatus.PAUSED
        self.save_run(run)
        self.recompute_run_counts(run.id)
        self.append_event(run.id, "run_paused", "Server restarted; stranded running trials reset to pending.")
        return True
