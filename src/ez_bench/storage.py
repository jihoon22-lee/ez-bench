"""SQLite WAL persistence and redacted JSONL trace store (strictly outside repo)."""

from __future__ import annotations

import contextlib
import fcntl
import json
import re
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

from ez_bench.config import BenchPaths
from ez_bench.errors import BadRequestError, ConflictError, NotFoundError
from ez_bench.models import (
    RunRecord,
    RunStatus,
    TrialRecord,
    TrialStatus,
    utc_now_iso,
)
from ez_bench.redaction import redact_obj, redact_text

SCHEMA_VERSION = 2
MAX_EVENTS_PER_RUN = 5000
_BLOB_FIELDS = frozenset({"diff_excerpt", "verifier_output", "last_output"})

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=15000;
PRAGMA temp_store=MEMORY;
PRAGMA cache_size=-64000;

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    preset TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    execution_mode TEXT NOT NULL DEFAULT '',
    profile_mode TEXT NOT NULL DEFAULT '',
    metrics_version INTEGER NOT NULL DEFAULT 1,
    reanalysis_of TEXT,
    finished_at TEXT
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
    model TEXT NOT NULL DEFAULT '',
    harness TEXT NOT NULL DEFAULT '',
    metrics_version INTEGER NOT NULL DEFAULT 1,
    dataset_version TEXT,
    harness_version TEXT,
    duration_sec REAL,
    FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS trial_blobs (
    trial_id TEXT PRIMARY KEY REFERENCES trials(id) ON DELETE CASCADE,
    diff_excerpt TEXT NOT NULL DEFAULT '',
    verifier_output TEXT NOT NULL DEFAULT '',
    last_output TEXT NOT NULL DEFAULT ''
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

_INDEXES_V2_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_runs_status_created ON runs(status, created_at DESC)",
    (
        "CREATE INDEX IF NOT EXISTS idx_runs_latest "
        "ON runs(status, execution_mode, metrics_version, profile_mode, finished_at DESC) "
        "WHERE reanalysis_of IS NULL"
    ),
    "CREATE INDEX IF NOT EXISTS idx_trials_timings ON trials(target_id, model, status, updated_at DESC)",
    (
        "CREATE INDEX IF NOT EXISTS idx_trials_latest "
        "ON trials(run_id, target_id, benchmark_id, dataset_version, model, harness, metrics_version, status, harness_version)"
    ),
)

_RUN_EXTRA_COLS = (
    ("execution_mode", "TEXT NOT NULL DEFAULT ''"),
    ("profile_mode", "TEXT NOT NULL DEFAULT ''"),
    ("metrics_version", "INTEGER NOT NULL DEFAULT 1"),
    ("reanalysis_of", "TEXT"),
    ("finished_at", "TEXT"),
)

_TRIAL_EXTRA_COLS = (
    ("model", "TEXT NOT NULL DEFAULT ''"),
    ("harness", "TEXT NOT NULL DEFAULT ''"),
    ("metrics_version", "INTEGER NOT NULL DEFAULT 1"),
    ("dataset_version", "TEXT"),
    ("harness_version", "TEXT"),
    ("duration_sec", "REAL"),
)


def _trial_compact_and_blobs(trial: TrialRecord) -> tuple[dict[str, Any], str, str, str, str]:
    """Redact blobs once and keep them out of trials.payload_json."""
    trial.diff_excerpt = redact_text(trial.diff_excerpt)
    trial.verifier_output = redact_text(trial.verifier_output)
    trial.last_output = redact_text(trial.last_output)
    trial.failure_reason = redact_text(trial.failure_reason)
    compact = redact_obj(trial.model_dump(mode="json", exclude=set(_BLOB_FIELDS)))
    compact_json = json.dumps(compact, ensure_ascii=False)
    return compact, compact_json, trial.diff_excerpt, trial.verifier_output, trial.last_output


def _hydrate_trial(row: sqlite3.Row, *, include_blobs: bool) -> TrialRecord:
    trial = TrialRecord.model_validate_json(row["payload_json"])
    if include_blobs:
        if row["diff_excerpt"]:
            trial.diff_excerpt = row["diff_excerpt"]
        if row["verifier_output"]:
            trial.verifier_output = row["verifier_output"]
        if row["last_output"]:
            trial.last_output = row["last_output"]
    return trial


def _reading(method):
    """Keep SQLite connection close outside execute/fetch, including cancelled to_thread jobs."""

    @wraps(method)
    def read(self, *args, **kwargs):
        with self._read_conns_lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed store.")
            self._readers += 1
        try:
            return method(self, *args, **kwargs)
        finally:
            with self._read_conns_lock:
                self._readers -= 1
                if not self._readers:
                    self._read_conns_lock.notify_all()

    return read


def _install_result_revision(conn: sqlite3.Connection) -> None:
    """A cross-process revision of the completed-result projection, independent of live events."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS result_revision(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            identity TEXT NOT NULL, revision INTEGER NOT NULL
        );
        INSERT OR IGNORE INTO result_revision VALUES(1,hex(randomblob(16)),0);
    """)
    for table in ("runs", "trials", "trial_blobs"):
        for change in ("INSERT", "UPDATE", "DELETE"):
            refs = ("NEW", "OLD") if change == "UPDATE" else (("OLD",) if change == "DELETE" else ("NEW",))
            checks = []
            for ref in refs:
                if table == "runs":
                    checks.append(f"{ref}.status='completed'")
                elif table == "trials":
                    checks.append(f"EXISTS(SELECT 1 FROM runs WHERE id={ref}.run_id AND status='completed')")
                else:
                    checks.append(
                        f"EXISTS(SELECT 1 FROM trials t JOIN runs r ON r.id=t.run_id WHERE t.id={ref}.trial_id AND r.status='completed')"
                    )
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS track_{table}_{change} AFTER {change} ON {table}
                WHEN {" OR ".join(checks)}
                BEGIN UPDATE result_revision SET revision=revision+1 WHERE singleton=1; END
            """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_trial_page ON trials(run_id,benchmark_id,task_id,target_id,repeat_index,id)"
    )


class BenchStore:
    """Thread-safe SQLite WAL + JSONL store with separated readers and blob storage."""

    def __init__(self, paths: BenchPaths) -> None:
        self.paths = paths
        self.paths.ensure_dirs()
        self._lock = threading.RLock()
        self._read_conns_lock = threading.Condition()
        self._readers = 0
        self._read_conns: list[sqlite3.Connection] = []
        self._local = threading.local()
        self._closed = False
        self._conn = sqlite3.connect(str(self.paths.db_path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            self._migrate_if_needed()
            _install_result_revision(self._conn)
            self._conn.commit()

    def _migrate_if_needed(self) -> None:
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if version >= SCHEMA_VERSION:
            for ddl in _INDEXES_V2_SQL:
                self._conn.execute(ddl)
            return
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            run_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(runs)").fetchall()}
            for col, spec in _RUN_EXTRA_COLS:
                if col not in run_cols:
                    self._conn.execute(f"ALTER TABLE runs ADD COLUMN {col} {spec}")
            trial_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(trials)").fetchall()}
            for col, spec in _TRIAL_EXTRA_COLS:
                if col not in trial_cols:
                    self._conn.execute(f"ALTER TABLE trials ADD COLUMN {col} {spec}")
            self._conn.execute(
                """
                UPDATE runs
                   SET execution_mode = COALESCE(json_extract(payload_json, '$.execution_mode'), ''),
                       profile_mode = COALESCE(json_extract(payload_json, '$.profile_mode'), ''),
                       metrics_version = COALESCE(json_extract(payload_json, '$.metrics_version'), 1),
                       reanalysis_of = json_extract(payload_json, '$.reanalysis_of'),
                       finished_at = json_extract(payload_json, '$.finished_at')
                 WHERE execution_mode = ''
                """
            )
            self._conn.execute(
                """
                INSERT OR IGNORE INTO trial_blobs (trial_id, diff_excerpt, verifier_output, last_output)
                SELECT id,
                       COALESCE(json_extract(payload_json, '$.diff_excerpt'), ''),
                       COALESCE(json_extract(payload_json, '$.verifier_output'), ''),
                       COALESCE(json_extract(payload_json, '$.last_output'), '')
                  FROM trials
                 WHERE COALESCE(json_extract(payload_json, '$.diff_excerpt'), '') != ''
                    OR COALESCE(json_extract(payload_json, '$.verifier_output'), '') != ''
                    OR COALESCE(json_extract(payload_json, '$.last_output'), '') != ''
                """
            )
            self._conn.execute(
                """
                UPDATE trials
                   SET model = COALESCE(json_extract(payload_json, '$.model'), ''),
                       harness = COALESCE(json_extract(payload_json, '$.harness'), ''),
                       metrics_version = COALESCE(json_extract(payload_json, '$.metrics_version'), 1),
                       dataset_version = json_extract(payload_json, '$.dataset_version'),
                       harness_version = json_extract(payload_json, '$.harness_version'),
                       duration_sec = json_extract(payload_json, '$.metrics.duration_sec'),
                       payload_json = json_remove(payload_json, '$.diff_excerpt', '$.verifier_output', '$.last_output')
                 WHERE model = '' OR json_type(payload_json, '$.diff_excerpt') IS NOT NULL
                """
            )
            for ddl in _INDEXES_V2_SQL:
                self._conn.execute(ddl)
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self._conn.commit()
        except BaseException:
            if self._conn.in_transaction:
                self._conn.rollback()
            raise

    @contextmanager
    def _write_tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._conn.in_transaction:
                # Nested mutations share the outer transaction and commit boundary.
                yield self._conn
                return
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
                self._conn.commit()
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.rollback()
                raise

    def _read_conn(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        with self._read_conns_lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed store.")
            conn = sqlite3.connect(
                self.paths.db_path.as_uri() + "?mode=ro",
                uri=True,
                timeout=15.0,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("PRAGMA cache_size=-32000")
            self._read_conns.append(conn)
            self._local.conn = conn
            return conn

    def close(self) -> None:
        with self._read_conns_lock:
            self._closed = True
            self._read_conns_lock.wait_for(lambda: not self._readers)
            conns = list(self._read_conns)
            self._read_conns.clear()
        for conn in conns:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
        self._local = threading.local()
        with self._lock:
            self._conn.close()

    def create_plan(self, run: RunRecord, trials: list[TrialRecord]) -> None:
        if len(trials) != run.total_trials or not trials or any(t.run_id != run.id for t in trials):
            raise BadRequestError("실행 계획과 트라이얼 목록이 일치하지 않습니다.")
        with self._write_tx():
            self.create_run(run)
            self.bulk_create_trials(trials)

    def create_run(self, run: RunRecord) -> RunRecord:
        run.name = redact_text(run.name)
        run.notes = redact_text(run.notes)
        run.updated_at = utc_now_iso()
        payload = json.dumps(redact_obj(run.model_dump(mode="json")), ensure_ascii=False)
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    id, name, status, preset, payload_json, created_at, updated_at,
                    execution_mode, profile_mode, metrics_version, reanalysis_of, finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id,
                    run.name,
                    run.status.value,
                    run.preset,
                    payload,
                    run.created_at,
                    run.updated_at,
                    run.execution_mode.value,
                    run.profile_mode.value,
                    run.metrics_version,
                    run.reanalysis_of,
                    run.finished_at,
                ),
            )
            if run.reanalysis_of:
                conn.execute(
                    "INSERT INTO reanalyses VALUES (?,?,?)",
                    (run.id, run.reanalysis_of, run.metrics_version),
                )
        return run

    def save_run(self, run: RunRecord) -> RunRecord:
        # Execution updates can race user edits. Keep annotations in SQLite and
        # copy back the latest values so the next event uses the edited record.
        run.notes = redact_text(run.notes)
        run.updated_at = utc_now_iso()
        payload = json.dumps(redact_obj(run.model_dump(mode="json")), ensure_ascii=False)
        with self._write_tx() as conn:
            row = conn.execute(
                """
                UPDATE runs
                   SET status = ?,
                       preset = ?,
                       payload_json = json_set(?, '$.name', name,
                            '$.tags',json(coalesce(json_extract(payload_json,'$.tags'),'[]')),
                            '$.favorite',coalesce(json_extract(payload_json,'$.favorite'),0),
                            '$.baseline',coalesce(json_extract(payload_json,'$.baseline'),0),
                            '$.notes',coalesce(json_extract(payload_json,'$.notes'),'')),
                       updated_at = ?,
                       execution_mode = ?,
                       profile_mode = ?,
                       metrics_version = ?,
                       reanalysis_of = ?,
                       finished_at = ?
                 WHERE id = ?
                   AND (status != 'cancelled' OR ? IN ('cancelled', 'queued'))
             RETURNING name,json_extract(payload_json,'$.tags') AS tags,
                       json_extract(payload_json,'$.favorite') AS favorite,
                       json_extract(payload_json,'$.baseline') AS baseline,
                       json_extract(payload_json,'$.notes') AS notes
                """,
                (
                    run.status.value,
                    run.preset,
                    payload,
                    run.updated_at,
                    run.execution_mode.value,
                    run.profile_mode.value,
                    run.metrics_version,
                    run.reanalysis_of,
                    run.finished_at,
                    run.id,
                    run.status.value,
                ),
            ).fetchone()
            if row is None:
                # A late executor update may race an explicit cancellation. Only
                # a deliberate retry can move that record back to the queue.
                saved = conn.execute("SELECT payload_json FROM runs WHERE id=?", (run.id,)).fetchone()
                if saved is not None:
                    return RunRecord.model_validate_json(saved[0])
        if row is not None:
            run.name = row["name"]
            run.tags = json.loads(row["tags"])
            run.favorite = bool(row["favorite"])
            run.baseline = bool(row["baseline"])
            run.notes = row["notes"]
        return run

    def rename_run(self, run_id: str, name: str) -> RunRecord:
        return self.annotate(run_id, name=name)

    def annotate(
        self,
        run_id: str,
        *,
        name: str | None = None,
        tags: list[str] | None = None,
        favorite: bool | None = None,
        baseline: bool | None = None,
        notes: str | None = None,
    ) -> RunRecord:
        with self._write_tx() as db:
            row = db.execute("SELECT payload_json FROM runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                raise NotFoundError("Run not found")
            run = RunRecord.model_validate_json(row[0])
            if name is not None:
                run.name = redact_text(name.strip())
                if not 1 <= len(run.name) <= 160:
                    raise BadRequestError("실행 이름은 1~160자로 입력하세요.")
            if tags is not None:
                run.tags = list(dict.fromkeys(redact_text(t.strip()) for t in tags if t.strip()))
                if len(run.tags) > 20 or any(len(t) > 40 for t in run.tags):
                    raise BadRequestError("태그는 40자 이내로 최대 20개까지 지정할 수 있습니다.")
            if favorite is not None:
                run.favorite = favorite
            if notes is not None:
                run.notes = redact_text(notes.strip())
            if baseline is not None:
                if baseline:
                    if run.status != RunStatus.COMPLETED or run.reanalysis_of or run.diagnostic_of:
                        raise ConflictError("완료된 원본 실행만 기준으로 설정할 수 있습니다.")
                    db.execute(
                        "UPDATE runs SET payload_json=json_set(payload_json,'$.baseline',0) WHERE json_extract(payload_json,'$.baseline')=1"
                    )
                run.baseline = baseline
            run.updated_at = utc_now_iso()
            db.execute(
                "UPDATE runs SET name=?,updated_at=?,payload_json=? WHERE id=?",
                (
                    run.name,
                    run.updated_at,
                    json.dumps(redact_obj(run.model_dump(mode="json")), ensure_ascii=False),
                    run_id,
                ),
            )
        return run

    @_reading
    def completed_revision(self, run_ids: list[str]) -> tuple | None:
        if not run_ids or len(run_ids) > 100:
            return None
        marks = ",".join("?" for _ in run_ids)
        row = (
            self._read_conn()
            .execute(
                f"SELECT identity,revision FROM result_revision WHERE singleton=1 AND (SELECT COUNT(*) FROM runs WHERE id IN ({marks}) AND status='completed')=?",
                (*run_ids, len(run_ids)),
            )
            .fetchone()
        )
        return tuple(row) if row else None

    @_reading
    def get_run(self, run_id: str) -> RunRecord | None:
        row = self._read_conn().execute("SELECT payload_json FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        return RunRecord.model_validate_json(row["payload_json"])

    def list_runs(self, limit: int = 50) -> list[RunRecord]:
        return self.search_runs(limit=limit)[0]

    @_reading
    def search_runs(
        self,
        limit: int = 50,
        offset: int = 0,
        q: str = "",
        status: RunStatus | None = None,
        *,
        favorite: bool = False,
        baseline: bool = False,
        tag: str = "",
        family: str = "",
    ) -> tuple[list[RunRecord], int]:
        conn = self._read_conn()
        conditions = []
        args = []
        if status:
            conditions.append("status=?")
            args.append(status.value)
        if favorite:
            conditions.append("json_extract(payload_json,'$.favorite')=1")
        if baseline:
            conditions.append("json_extract(payload_json,'$.baseline')=1")
        if tag:
            conditions.append("EXISTS(SELECT 1 FROM json_each(payload_json,'$.tags') WHERE value=?)")
            args.append(tag)
        if family:
            conditions.append(
                "(id=? OR json_extract(payload_json,'$.source_run_id')=? OR json_extract(payload_json,'$.diagnostic_of')=? OR reanalysis_of=?)"
            )
            args.extend([family] * 4)
        if q.strip():
            conditions.append("""(instr(lower(name||' '||id||' '||preset||' '||substr(created_at,1,10)||' '||
             coalesce(json_extract(payload_json,'$.benchmarks'),'')||' '||coalesce(json_extract(payload_json,'$.target_ids'),'')||' '||
             coalesce(json_extract(payload_json,'$.notes'),'')||' '||coalesce(json_extract(payload_json,'$.tags'),'')),lower(?))>0
             OR EXISTS (SELECT 1 FROM json_each(runs.payload_json,'$.targets_snapshot') t WHERE
             instr(lower(coalesce(json_extract(t.value,'$.model'),'')||' '||coalesce(json_extract(t.value,'$.harness'),'')||' '||
             coalesce(json_extract(t.value,'$.provider_version'),'')),lower(?))>0)
             OR EXISTS (SELECT 1 FROM trials t WHERE t.run_id=runs.id AND instr(lower(t.harness_version),lower(?))>0))""")
            args.extend([q.strip()] * 3)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        count = conn.execute("SELECT count(*) FROM runs" + where, args).fetchone()[0]
        rows = conn.execute(
            "SELECT payload_json FROM runs" + where + " ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        return [RunRecord.model_validate_json(row[0]) for row in rows], count

    def delete_finished_run(self, run_id: str) -> bool:
        with self.run_lock(run_id):
            run = self.get_run(run_id)
            if run and run.status in (RunStatus.RUNNING, RunStatus.QUEUED, RunStatus.PAUSED):
                raise ConflictError("Finish or cancel this Run before deleting it")
            return self.delete_run(run_id)

    def delete_run(self, run_id: str) -> bool:
        with self._write_tx() as conn:
            cur = conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        return cur.rowcount > 0

    def upsert_trial(self, trial: TrialRecord, *, record_attempt: bool = True) -> TrialRecord:
        trial.updated_at = utc_now_iso()
        compact, compact_json, diff_ex, ver_out, last_out = _trial_compact_and_blobs(trial)
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO trials (
                    id, run_id, target_id, benchmark_id, task_id, repeat_index,
                    status, failure_category, payload_json, updated_at,
                    model, harness, metrics_version, dataset_version, harness_version, duration_sec
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status = excluded.status,
                    failure_category = excluded.failure_category,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at,
                    model = excluded.model,
                    harness = excluded.harness,
                    metrics_version = excluded.metrics_version,
                    dataset_version = excluded.dataset_version,
                    harness_version = excluded.harness_version,
                    duration_sec = excluded.duration_sec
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
                    compact_json,
                    trial.updated_at,
                    trial.model,
                    trial.harness.value,
                    trial.metrics_version,
                    trial.dataset_version,
                    trial.harness_version,
                    trial.metrics.duration_sec,
                ),
            )
            if diff_ex or ver_out or last_out:
                conn.execute(
                    "INSERT OR REPLACE INTO trial_blobs (trial_id, diff_excerpt, verifier_output, last_output) VALUES (?, ?, ?, ?)",
                    (trial.id, diff_ex, ver_out, last_out),
                )
            else:
                conn.execute("DELETE FROM trial_blobs WHERE trial_id = ?", (trial.id,))
            if record_attempt and trial.attempt and trial.status != TrialStatus.PENDING:
                attempt_payload = json.dumps(
                    {
                        **compact,
                        "diff_excerpt": diff_ex,
                        "verifier_output": ver_out,
                        "last_output": last_out,
                    },
                    ensure_ascii=False,
                )
                conn.execute(
                    "INSERT OR REPLACE INTO trial_attempts VALUES (?, ?, ?)",
                    (trial.id, trial.attempt, attempt_payload),
                )
        return trial

    def update_trial_stage(self, trial_id: str, stage: str, stage_started_at: str) -> None:
        """Lightweight stage progress update without re-serializing blobs or attempts."""
        now = utc_now_iso()
        with self._write_tx() as conn:
            conn.execute(
                """
                UPDATE trials
                   SET payload_json = json_set(payload_json, '$.stage', ?, '$.stage_started_at', ?, '$.updated_at', ?),
                       updated_at = ?
                 WHERE id = ?
                """,
                (stage, stage_started_at, now, now, trial_id),
            )

    @_reading
    def attempts(self, trial_id: str) -> list[TrialRecord]:
        rows = (
            self._read_conn()
            .execute(
                "SELECT payload_json FROM trial_attempts WHERE trial_id = ? ORDER BY attempt",
                (trial_id,),
            )
            .fetchall()
        )
        return [TrialRecord.model_validate_json(row[0]) for row in rows]

    @contextmanager
    def run_lock(self, run_id: str):
        """Release automatically on process death. Never recover an active owner."""
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
            raise BadRequestError("Invalid run identifier")
        with (self.paths.db_path.parent / f"{run_id}.lock").open("a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ConflictError("Run is owned by another active executor") from exc
            yield

    def bulk_create_trials(self, trials: list[TrialRecord]) -> None:
        if not trials:
            return
        now = utc_now_iso()
        trial_rows = []
        blob_rows = []
        for t in trials:
            t.updated_at = now
            _, compact_json, diff_ex, ver_out, last_out = _trial_compact_and_blobs(t)
            trial_rows.append(
                (
                    t.id,
                    t.run_id,
                    t.target_id,
                    t.benchmark_id,
                    t.task_id,
                    t.repeat_index,
                    t.status.value,
                    t.failure_category.value,
                    compact_json,
                    t.updated_at,
                    t.model,
                    t.harness.value,
                    t.metrics_version,
                    t.dataset_version,
                    t.harness_version,
                    t.metrics.duration_sec,
                )
            )
            if diff_ex or ver_out or last_out:
                blob_rows.append((t.id, diff_ex, ver_out, last_out))
        with self._write_tx() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO trials (
                    id, run_id, target_id, benchmark_id, task_id, repeat_index,
                    status, failure_category, payload_json, updated_at,
                    model, harness, metrics_version, dataset_version, harness_version, duration_sec
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                trial_rows,
            )
            if blob_rows:
                conn.executemany(
                    "INSERT OR REPLACE INTO trial_blobs (trial_id, diff_excerpt, verifier_output, last_output) VALUES (?, ?, ?, ?)",
                    blob_rows,
                )

    @_reading
    def get_trial(self, trial_id: str, *, include_blobs: bool = True) -> TrialRecord | None:
        conn = self._read_conn()
        if include_blobs:
            row = conn.execute(
                """
                SELECT t.payload_json, b.diff_excerpt, b.verifier_output, b.last_output
                  FROM trials t
                  LEFT JOIN trial_blobs b ON b.trial_id = t.id
                 WHERE t.id = ?
                """,
                (trial_id,),
            ).fetchone()
        else:
            row = conn.execute("SELECT payload_json FROM trials WHERE id = ?", (trial_id,)).fetchone()
        if row is None:
            return None
        return _hydrate_trial(row, include_blobs=include_blobs)

    @_reading
    def _query_trial_rows(
        self,
        run_id: str,
        *,
        status: TrialStatus | None = None,
        target_id: str | None = None,
        benchmark_id: str | None = None,
        task_id: str | None = None,
        include_blobs: bool = True,
    ) -> list[sqlite3.Row]:
        params: list[Any] = [run_id]
        clauses = ["t.run_id = ?"]
        if status is not None:
            clauses.append("t.status = ?")
            params.append(status.value)
        if target_id is not None:
            clauses.append("t.target_id = ?")
            params.append(target_id)
        if benchmark_id is not None:
            clauses.append("t.benchmark_id = ?")
            params.append(benchmark_id)
        if task_id is not None:
            clauses.append("t.task_id = ?")
            params.append(task_id)
        where = " AND ".join(clauses)
        if include_blobs:
            sql = (
                "SELECT t.payload_json, b.diff_excerpt, b.verifier_output, b.last_output "
                "FROM trials t LEFT JOIN trial_blobs b ON b.trial_id = t.id "
                "WHERE " + where + " ORDER BY t.benchmark_id, t.task_id, t.target_id, t.repeat_index"
            )
        else:
            sql = (
                "SELECT t.payload_json FROM trials t "
                "WHERE " + where + " ORDER BY t.benchmark_id, t.task_id, t.target_id, t.repeat_index"
            )
        return self._read_conn().execute(sql, params).fetchall()

    def list_trials(
        self,
        run_id: str,
        *,
        status: TrialStatus | None = None,
        target_id: str | None = None,
        benchmark_id: str | None = None,
        task_id: str | None = None,
        include_blobs: bool = True,
    ) -> list[TrialRecord]:
        rows = self._query_trial_rows(
            run_id,
            status=status,
            target_id=target_id,
            benchmark_id=benchmark_id,
            task_id=task_id,
            include_blobs=include_blobs,
        )
        return [_hydrate_trial(r, include_blobs=include_blobs) for r in rows]

    @_reading
    def trial_page(
        self,
        run_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
        q: str = "",
        status: TrialStatus | None = None,
        target_id: str | None = None,
        benchmark_id: str | None = None,
        category: str | None = None,
        task_id: str | None = None,
        sort: str = "task",
    ) -> dict[str, Any]:
        """Bound the list payload. Full evidence remains in the trace API."""
        db = self._read_conn()
        fields = {
            "status": status,
            "target_id": target_id,
            "benchmark_id": benchmark_id,
            "failure_category": category,
            "task_id": task_id,
        }
        clauses = ["run_id=?"]
        args = [run_id]
        for field, value in fields.items():
            if value:
                clauses.append(f"{field}=?")
                args.append(str(value))
        if q:
            clauses.append("instr(lower(task_id),lower(?))>0")
            args.append(q)
        where = " AND ".join(clauses)
        order = {"task": "", "duration": "duration_sec DESC,", "recent": "updated_at DESC,"}[
            sort
        ] + "benchmark_id,task_id,target_id,repeat_index,id"
        db.execute("BEGIN")
        try:
            total = db.execute("SELECT count(*) FROM trials WHERE " + where, args).fetchone()[0]
            categories = [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT failure_category FROM trials WHERE run_id=? AND failure_category!='none' ORDER BY failure_category",
                    (run_id,),
                )
            ]
            rows = db.execute(
                "SELECT payload_json FROM trials WHERE " + where + " ORDER BY " + order + " LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
        finally:
            db.rollback()
        result = []
        for row in rows:
            data = json.loads(row[0])
            brief = {
                k: data.get(k)
                for k in (
                    "id",
                    "run_id",
                    "target_id",
                    "task_id",
                    "benchmark_id",
                    "harness",
                    "model",
                    "repeat_index",
                    "attempt",
                    "status",
                    "stage",
                    "started_at",
                    "stage_started_at",
                    "failure_category",
                    "telemetry_status",
                    "adapter_status",
                    "effective_timeout_sec",
                    "last_tool",
                )
            }
            brief["metrics"] = {
                k: data.get("metrics", {}).get(k)
                for k in ("duration_sec", "turns", "total_tokens", "usage_samples", "output_tokens")
            }
            d = data.get("diagnostics")
            brief["diagnostics"] = (
                {
                    k: d.get(k)
                    for k in (
                        "warning_codes",
                        "submission_issue",
                        "build_failed",
                        "repeated_tool_name_errors",
                    )
                }
                if d
                else None
            )
            result.append(brief)
        return {"trials": result, "total": total, "categories": categories, "limit": limit, "offset": offset}

    def list_trials_compact_dicts(
        self,
        run_id: str,
        *,
        status: TrialStatus | None = None,
        target_id: str | None = None,
        benchmark_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fast JSON projection for compact UI listings without blob I/O or Pydantic round-trip."""
        rows = self._query_trial_rows(
            run_id,
            status=status,
            target_id=target_id,
            benchmark_id=benchmark_id,
            include_blobs=False,
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            item = json.loads(r["payload_json"])
            item.pop("trace_path", None)
            item.pop("diff_excerpt", None)
            item.pop("verifier_output", None)
            item.pop("last_output", None)
            out.append(item)
        return out

    @_reading
    def progress(self, run_id: str) -> dict:
        db = self._read_conn()
        row = db.execute(
            """
            SELECT count(*) AS finished,
              sum(CASE WHEN json_extract(payload_json,'$.metrics.usage_samples')>0 THEN json_extract(payload_json,'$.metrics.total_tokens') END) AS total_tokens,
              sum(json_extract(payload_json,'$.metrics.usage_samples')>0) AS usage_trials,
              sum(max(attempts-1,0)) AS retries
            FROM (SELECT payload_json, json_extract(payload_json,'$.attempt') AS attempts FROM trials WHERE run_id=? AND status IN ('passed','failed','infra_error'))
            """,
            (run_id,),
        ).fetchone()
        result = dict(row)
        result["retries"] = result["retries"] or 0
        result["usage_trials"] = result["usage_trials"] or 0
        result["active"] = [
            r[0] for r in db.execute("SELECT id FROM trials WHERE run_id=? AND status='running'", (run_id,))
        ]
        return result

    @_reading
    def recent_samples(
        self,
        target_id: str,
        model: str,
        profile: str,
        mode: str,
        thinking: str | None = None,
        harness: str | None = None,
    ) -> tuple[dict[str, list[float]], dict[str, list[int]]]:
        """Match the registered target even when its expanded grid ID has changed."""
        rows = self._read_conn().execute(
            """
            WITH matching AS MATERIALIZED (
                SELECT r.id AS run_id,json_extract(s.value,'$.id') AS target_id
                FROM runs r, json_each(r.payload_json,'$.targets_snapshot') s
                WHERE r.status='completed' AND r.profile_mode=:profile AND r.execution_mode=:mode
                AND r.reanalysis_of IS NULL AND json_extract(r.payload_json,'$.diagnostic_of') IS NULL
                AND coalesce(json_extract(s.value,'$.source_target_id'),json_extract(s.value,'$.id'))=:source
                AND json_extract(s.value,'$.model')=:model
                AND (:harness IS NULL OR json_extract(s.value,'$.harness')=:harness)
                AND coalesce(json_extract(s.value,'$.thinking_level'),json_extract(r.payload_json,'$.thinking_level')) IS :thinking
            )
            SELECT t.benchmark_id, t.duration_sec,
              CASE WHEN json_extract(t.payload_json,'$.metrics.usage_samples')>0
                THEN json_extract(t.payload_json,'$.metrics.total_tokens') END
            FROM matching m JOIN trials t ON t.run_id=m.run_id AND t.target_id=m.target_id
            WHERE t.model=:model AND t.status IN ('passed','failed')
            ORDER BY t.updated_at DESC,t.id LIMIT 500
        """,
            dict(
                source=target_id, model=model, profile=profile, mode=mode, thinking=thinking, harness=harness
            ),
        )
        durations: dict[str, list[float]] = {}
        tokens: dict[str, list[int]] = {}
        for bid, seconds, total in rows:
            if seconds and seconds > 0:
                durations.setdefault(bid, []).append(seconds)
            if total is not None:
                tokens.setdefault(bid, []).append(total)
        return durations, tokens

    def recent_timings(self, target_id: str, model: str, profile: str, mode: str) -> dict[str, list[float]]:
        return self.recent_samples(target_id, model, profile, mode)[0]

    def reset_trials_for_retry(self, run_id: str, *, infra_only: bool = True) -> list[TrialRecord]:
        """Reset failed trials back to PENDING in one atomic transaction."""
        trials = self.list_trials(run_id, include_blobs=False)
        reset: list[TrialRecord] = []
        preserve_ids: list[tuple[str, int]] = []
        trial_updates: list[tuple[Any, ...]] = []
        blob_deletes: list[tuple[str]] = []
        now = utc_now_iso()

        for t in trials:
            if infra_only:
                should_reset = t.status == TrialStatus.INFRA_ERROR or t.failure_category.is_infra
            else:
                should_reset = t.status in {
                    TrialStatus.FAILED,
                    TrialStatus.INFRA_ERROR,
                    TrialStatus.CANCELLED,
                }
            if not should_reset:
                continue
            if t.attempt and t.status != TrialStatus.PENDING:
                preserve_ids.append((t.id, t.attempt))
            t = t.next_attempt()
            t.updated_at = now
            _, compact_json, _, _, _ = _trial_compact_and_blobs(t)
            trial_updates.append(
                (
                    t.status.value,
                    t.failure_category.value,
                    compact_json,
                    now,
                    t.harness_version,
                    t.metrics.duration_sec,
                    t.id,
                )
            )
            blob_deletes.append((t.id,))
            reset.append(t)

        if trial_updates:
            with self._write_tx() as conn:
                if preserve_ids:
                    conn.executemany(
                        """
                        INSERT OR IGNORE INTO trial_attempts (trial_id, attempt, payload_json)
                        SELECT t.id, ?, json_set(
                            t.payload_json,
                            '$.diff_excerpt', COALESCE(b.diff_excerpt, ''),
                            '$.verifier_output', COALESCE(b.verifier_output, ''),
                            '$.last_output', COALESCE(b.last_output, '')
                        )
                          FROM trials t
                          LEFT JOIN trial_blobs b ON b.trial_id = t.id
                         WHERE t.id = ?
                        """,
                        [(att, tid) for tid, att in preserve_ids],
                    )
                conn.executemany(
                    """
                    UPDATE trials
                       SET status = ?,
                           failure_category = ?,
                           payload_json = ?,
                           updated_at = ?,
                           harness_version = ?,
                           duration_sec = ?
                     WHERE id = ?
                    """,
                    trial_updates,
                )
                conn.executemany("DELETE FROM trial_blobs WHERE trial_id = ?", blob_deletes)
                self._update_counts(conn, run_id, queued=True)
        return reset

    def cancel_unfinished(self, run_id: str) -> RunRecord:
        """Close active attempts and cancel queued work without rewriting prior attempts."""
        with self._write_tx() as db:
            row = db.execute("SELECT payload_json FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise NotFoundError("Run not found")
            run = RunRecord.model_validate_json(row[0])
            if run.status in (RunStatus.COMPLETED, RunStatus.FAILED):
                raise ConflictError("This Run is already finished")
            now = run.finished_at or utc_now_iso()
            for trial in self.list_trials(run_id, status=TrialStatus.RUNNING, include_blobs=True):
                trial.status = TrialStatus.CANCELLED
                trial.termination_reason = "cancelled"
                trial.finished_at = now
                self.upsert_trial(trial)
            # A pending retry has not started yet. Its attempt points to the last
            # completed attempt, so updating trial_attempts would lose evidence.
            db.execute(
                """
                UPDATE trials SET status='cancelled', updated_at=?,
                    payload_json=json_set(payload_json,'$.status','cancelled',
                       '$.termination_reason','cancelled','$.finished_at',?,'$.updated_at',?)
                WHERE run_id=? AND status='pending'
            """,
                (now, now, now, run_id),
            )
            run.status = RunStatus.CANCELLED
            run.finished_at = now
            self.save_run(run)
            return self._update_counts(db, run_id) or run

    def recompute_run_counts(self, run_id: str) -> RunRecord | None:
        with self._write_tx() as conn:
            return self._update_counts(conn, run_id)

    def _update_counts(
        self, conn: sqlite3.Connection, run_id: str, *, queued: bool = False
    ) -> RunRecord | None:
        row = conn.execute("SELECT payload_json FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            return None
        run = RunRecord.model_validate_json(row[0])
        if queued:
            run.status = RunStatus.QUEUED
            run.finished_at = None
        counts = dict(
            conn.execute(
                "SELECT status, COUNT(*) FROM trials WHERE run_id = ? GROUP BY status", (run_id,)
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
        with self._write_tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO run_events (run_id, kind, message, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, kind, clean_msg, json.dumps(clean_payload, ensure_ascii=False), now),
            )
            return int(cur.lastrowid or 0)

    def prune_run_events(self, run_id: str, keep: int = MAX_EVENTS_PER_RUN) -> int:
        """Retain the most recent `keep` events for a finished run to bound DB size."""
        with self._write_tx() as conn:
            cur = conn.execute(
                """
                DELETE FROM run_events
                 WHERE run_id = ?
                   AND seq NOT IN (
                       SELECT seq FROM run_events WHERE run_id = ? ORDER BY seq DESC LIMIT ?
                   )
                """,
                (run_id, run_id, keep),
            )
            return cur.rowcount

    @_reading
    def list_events(
        self, run_id: str, *, after_seq: int = 0, limit: int = 200, tail: bool = False
    ) -> list[dict[str, Any]]:
        conn = self._read_conn()
        if tail:
            rows = conn.execute(
                """
                SELECT seq, run_id, kind, message, payload_json, created_at
                  FROM run_events
                 WHERE run_id = ? AND seq > ?
                 ORDER BY seq DESC
                 LIMIT ?
                """,
                (run_id, after_seq, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT seq, run_id, kind, message, payload_json, created_at
                  FROM run_events
                 WHERE run_id = ? AND seq > ?
                 ORDER BY seq ASC
                 LIMIT ?
                """,
                (run_id, after_seq, limit),
            ).fetchall()
        out = [
            {
                "seq": r["seq"],
                "run_id": r["run_id"],
                "kind": r["kind"],
                "message": r["message"],
                "payload": json.loads(r["payload_json"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
        return out[::-1] if tail else out

    def trace_file_path(self, run_id: str, trial_id: str, attempt: int | None = None) -> Path:
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]+", key) for key in (run_id, trial_id)):
            raise BadRequestError("Invalid trace identifier")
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

    def trace_page(
        self,
        trial_id: str,
        *,
        run_id: str | None = None,
        attempt: int | None = None,
        offset: int = 0,
        limit: int = 500,
    ) -> dict[str, Any]:
        trial = self.get_trial(trial_id)
        if trial is None or (run_id and trial.run_id != run_id):
            raise NotFoundError("Trial not found")
        attempts = self.attempts(trial_id)
        if attempt is not None:
            # A pending or cancelled retry still carries its previous attempt number.
            saved = next((a for a in attempts if a.attempt == attempt), None)
            if saved is not None:
                trial = saved
            elif trial.attempt != attempt:
                raise NotFoundError("Attempt not found")
        events = self.read_trace_events(
            trial.run_id, trial_id, limit=limit + 1, offset=offset, attempt=attempt
        )
        return {
            "trial": trial.model_dump(mode="json"),
            "events": events[:limit],
            "next_offset": offset + limit if len(events) > limit else None,
            "attempts": [a.attempt for a in attempts],
        }

    def read_trace_events(
        self, run_id: str, trial_id: str, limit: int = 500, *, offset: int = 0, attempt: int | None = None
    ) -> list[dict[str, Any]]:
        trial = self.get_trial(trial_id, include_blobs=False)
        if not trial or trial.run_id != run_id:
            return []
        path = self.trace_file_path(run_id, trial_id, attempt or trial.attempt)
        if not path.is_file() and (not attempt or (attempt == trial.attempt and trial.metrics_version == 1)):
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

    @_reading
    def prune_stale_locks(self) -> int:
        """Remove orphan .lock files for deleted runs without disturbing active locks."""
        existing = {r[0] for r in self._read_conn().execute("SELECT id FROM runs").fetchall()}
        removed = 0
        for lock_file in self.paths.db_path.parent.glob("*.lock"):
            if lock_file.stem in existing:
                continue
            try:
                with lock_file.open("r+") as fh:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lock_file.unlink(missing_ok=True)
                    removed += 1
            except (OSError, BlockingIOError):
                continue
        return removed

    @_reading
    def mark_interrupted_runs_paused(self) -> int:
        """On server restart, convert stranded RUNNING runs/trials cleanly to PAUSED/PENDING."""
        count = 0
        rows = (
            self._read_conn()
            .execute("SELECT id FROM runs WHERE status IN ('running', 'paused') ORDER BY created_at DESC")
            .fetchall()
        )
        for row in rows:
            run_id = row["id"]
            try:
                with self.run_lock(run_id):
                    if self.recover_owned_run(run_id):
                        count += 1
            except ValueError:
                continue
        self.prune_stale_locks()
        return count

    def recover_owned_run(self, run_id: str) -> bool:
        run = self.get_run(run_id)
        if not run or run.status not in (RunStatus.RUNNING, RunStatus.PAUSED):
            return False
        running = self.list_trials(run.id, status=TrialStatus.RUNNING, include_blobs=True)
        running.extend(self.list_trials(run.id, status=TrialStatus.CANCELLED, include_blobs=True))
        if run.status == RunStatus.PAUSED and not running:
            return False
        with self._write_tx():
            self._pause_interrupted(run, running)
        self.append_event(run.id, "run_paused", "Interrupted work saved. Resume to continue.")
        return True

    def _pause_interrupted(self, run: RunRecord, running: list[TrialRecord]) -> None:
        for trial in running:
            trial.status = TrialStatus.CANCELLED
            trial.termination_reason = "interrupted"
            trial.finished_at = trial.finished_at or utc_now_iso()
            self.upsert_trial(trial)
            self.upsert_trial(trial.next_attempt())
        run.status = RunStatus.PAUSED
        self.save_run(run)
        self.recompute_run_counts(run.id)
