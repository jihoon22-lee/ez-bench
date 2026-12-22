"""SQLite WAL persistence and redacted JSONL trace store (strictly outside repo)."""

from __future__ import annotations

import json
import sqlite3
import threading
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

CREATE INDEX IF NOT EXISTS idx_trials_run_status ON trials(run_id, status);
CREATE INDEX IF NOT EXISTS idx_trials_run_target ON trials(run_id, target_id, benchmark_id);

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
                    run.model_dump_json(),
                    run.created_at,
                    run.updated_at,
                ),
            )
            self._conn.commit()
        return run

    def save_run(self, run: RunRecord) -> RunRecord:
        run.updated_at = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE runs
                SET name = ?, status = ?, preset = ?, payload_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    run.name,
                    run.status.value,
                    run.preset,
                    run.model_dump_json(),
                    run.updated_at,
                    run.id,
                ),
            )
            self._conn.commit()
        return run

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT payload_json FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        return RunRecord.model_validate_json(row["payload_json"])

    def list_runs(self, limit: int = 50) -> list[RunRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [RunRecord.model_validate_json(r["payload_json"]) for r in rows]

    def delete_run(self, run_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            self._conn.commit()
        return cur.rowcount > 0

    def upsert_trial(self, trial: TrialRecord) -> TrialRecord:
        trial.updated_at = utc_now_iso()
        trial.failure_reason = redact_text(trial.failure_reason)
        trial.verifier_output = redact_text(trial.verifier_output)
        trial.diff_excerpt = redact_text(trial.diff_excerpt)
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
                    trial.model_dump_json(),
                    trial.updated_at,
                ),
            )
            self._conn.commit()
        return trial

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
                    t.model_dump_json(),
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
        trials = self.list_trials(run_id)
        run.total_trials = len(trials)
        run.passed_trials = sum(1 for t in trials if t.status == TrialStatus.PASSED)
        run.failed_trials = sum(1 for t in trials if t.status == TrialStatus.FAILED)
        run.infra_error_trials = sum(1 for t in trials if t.status == TrialStatus.INFRA_ERROR)
        run.completed_trials = sum(
            1
            for t in trials
            if t.status in {TrialStatus.PASSED, TrialStatus.FAILED, TrialStatus.INFRA_ERROR, TrialStatus.SKIPPED}
        )
        return self.save_run(run)

    def append_event(self, run_id: str, kind: str, message: str, payload: dict[str, Any] | None = None) -> int:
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

    def list_events(self, run_id: str, *, after_seq: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT seq, run_id, kind, message, payload_json, created_at
                FROM run_events
                WHERE run_id = ? AND seq > ?
                ORDER BY seq ASC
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
        return out

    def trace_file_path(self, run_id: str, trial_id: str) -> Path:
        folder = self.paths.traces_dir / run_id
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{trial_id}.jsonl"

    def write_trace_events(
        self,
        run_id: str,
        trial_id: str,
        events: list[dict[str, Any]],
        *,
        extra_secrets: tuple[str, ...] = (),
    ) -> str:
        path = self.trace_file_path(run_id, trial_id)
        with path.open("w", encoding="utf-8") as fh:
            for ev in events:
                clean = redact_obj(ev, extra_secrets)
                fh.write(json.dumps(clean, ensure_ascii=False) + "\n")
        return str(path)

    def read_trace_events(self, run_id: str, trial_id: str, limit: int = 500) -> list[dict[str, Any]]:
        path = self.trace_file_path(run_id, trial_id)
        if not path.is_file():
            return []
        items: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx >= limit:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    items.append(json.loads(line))
                except json.JSONDecodeError:
                    items.append({"type": "raw", "text": redact_text(line)})
        return items

    def mark_interrupted_runs_paused(self) -> int:
        """On server restart, convert stranded RUNNING runs/trials cleanly to PAUSED/PENDING."""
        count = 0
        for run in self.list_runs(limit=200):
            if run.status == RunStatus.RUNNING:
                for t in self.list_trials(run.id, status=TrialStatus.RUNNING):
                    t.status = TrialStatus.PENDING
                    self.upsert_trial(t)
                run.status = RunStatus.PAUSED
                self.recompute_run_counts(run.id)
                self.save_run(run)
                self.append_event(run.id, "run_paused", "Server restarted; stranded running trials reset to pending.")
                count += 1
        return count
