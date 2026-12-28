"""Exercise a long-lived isolated mock server, including unclean executor exits."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from ez_bench import __version__
from ez_bench.config import BenchPaths
from ez_bench.models import RunStatus, TrialStatus
from ez_bench.server import create_app

# Crash a new interpreter while it owns the file lock and has one committed attempt.
# No signal is sent to the server, other processes, or Docker.
INTERRUPT = """
import os, sys
from ez_bench.config import BenchPaths
from ez_bench.storage import BenchStore
from ez_bench.models import RunStatus,TrialStatus,utc_now_iso

store = BenchStore(BenchPaths.resolve())
run = store.get_run(sys.argv[1])
assert run.execution_mode == 'mock' and run.status == 'queued'
with store.run_lock(run.id):
    run.status = RunStatus.RUNNING
    run.started_at = utc_now_iso()
    store.save_run(run)
    t = store.list_trials(run.id)[0]
    t.attempt = 1
    t.status = TrialStatus.RUNNING
    t.started_at = utc_now_iso()
    t.stage = "simulation"
    store.upsert_trial(t)
    with store._write_tx():
        store.delete_run(run.id)
        os._exit(75)
"""


def wait_for(client, run_id, expected):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        record = client.get("/api/runs/" + run_id).raise_for_status().json()["run"]
        if record["status"] == expected and not client.app.state.scheduler.is_active(run_id):
            return record
        if record["status"] == "failed":
            raise RuntimeError("mock execution failed")
        time.sleep(0.08)
    raise TimeoutError("unfinished run")


def rss(field: str = "VmRSS:") -> int | None:
    path = Path("/proc/self/status")
    if path.is_file():
        for line in path.read_text().splitlines():
            if line.startswith(field):
                return int(line.split()[1])
    return None


def integrity(db_path):
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def exercise(client, args):
    store = client.app.state.store
    ids = ["pi", "omp", "opencode"]
    for name in ids:
        spec = {"id": name, "name": name, "harness": name, "model": "demo/test"}
        client.post("/api/targets", json=spec).raise_for_status()
    saved: deque[tuple[str, str]] = deque()
    start = time.monotonic()
    stats = dict(
        version=__version__,
        started=datetime.now(UTC).isoformat(),
        cycles=0,
        checked_trials=0,
        retries=0,
        crashes=0,
        cancelled=0,
        diagnostics=0,
        initial_rss_kib=rss(),
    )
    next_report = start

    def sample(done=False):
        nonlocal next_report
        now = time.monotonic()
        if now >= next_report or done:
            integrity(store.paths.db_path)
            stats.update(
                elapsed_sec=round(now - start, 3),
                current_rss_kib=rss(),
                peak_rss_kib=rss("VmHWM:"),
                threads=threading.active_count(),
                finished=done,
            )
            if done:
                stats["ended"] = datetime.now(UTC).isoformat()
            print(json.dumps(stats), flush=True)
            next_report = now + args.progress

    sample()
    while time.monotonic() - start < args.seconds:
        n = stats["cycles"]
        data = dict(target_ids=ids, preset="sanity", repeats=2, execution_mode="mock", seed=n)
        url = "/api/runs"
        run = client.post(url + "?autostart=false", json=data).raise_for_status().json()["run"]
        rid = run["id"]
        base = url + "/" + rid
        saved.append((rid, "cancelled" if n % 7 == 1 else "completed"))
        crash_trial = None
        if n % args.interrupt_every == 0:
            proc = subprocess.run([sys.executable, "-c", INTERRUPT, rid], timeout=60, check=False)
            assert proc.returncode == 75
            assert store.mark_interrupted_runs_paused() == 1
            assert store.get_run(rid).status == RunStatus.PAUSED
            crash_trial = store.list_trials(rid)[0]
            assert crash_trial.attempt == 1 and crash_trial.status == TrialStatus.PENDING
            assert store.attempts(crash_trial.id)[0].termination_reason == "interrupted"
            stats["crashes"] += 1
        client.post(base + "/resume").raise_for_status()
        if n % 7 == 1:
            client.post(base + "/cancel").raise_for_status()
            wait_for(client, rid, "cancelled")
            assert all(
                t.status not in (TrialStatus.RUNNING, TrialStatus.PENDING) for t in store.list_trials(rid)
            )
            stats["cancelled"] += 1
        else:
            client.get(base + "/progress").raise_for_status()
            result = wait_for(client, rid, "completed")
            assert result["total_trials"] == result["completed_trials"] == 18
            if crash_trial:
                first, second = store.attempts(crash_trial.id)
                assert first.status == "cancelled" and second.attempt == 2
            before = {t.id: t for t in store.list_trials(rid)}
            if result["infra_error_trials"]:
                retry = client.post(base + "/retry?infra_only=true").raise_for_status().json()
                assert retry["reset_count"] == result["infra_error_trials"]
                result = wait_for(client, rid, "completed")
                stats["retries"] += retry["reset_count"]
                assert not result["infra_error_trials"]
                for current in store.list_trials(rid):
                    old = before[current.id]
                    if old.status == TrialStatus.INFRA_ERROR:
                        assert store.attempts(current.id)[-2] == old and current.attempt == old.attempt + 1
                    else:
                        assert old == current
            if n % 3 == 0 and result["failed_trials"]:
                rows = store.list_trials(rid)
                child = client.post(base + "/retry?infra_only=false").raise_for_status().json()
                assert child["reset_count"] == result["failed_trials"] and child["run_id"] != rid
                wait_for(client, child["run_id"], "completed")
                saved.append((child["run_id"], "completed"))
                assert store.list_trials(rid) == rows
                stats["diagnostics"] += 1
            trials = client.get(base + "/trials?compact=true&limit=100").raise_for_status().json()["trials"]
            assert len(trials) == 18
            m = client.get(base + "/matrix").raise_for_status().json()
            assert sum(r["passed_trials"] for r in m["overall_by_target"]) == result["passed_trials"]
            assert client.get(base + "/matrix").raise_for_status().json() == m
            assert "<html" in client.get(base + "/report.html").raise_for_status().text
            stats["checked_trials"] += len(trials)

        while len(saved) > 24:
            old_id, expected = saved.popleft()
            current = store.get_run(old_id)
            assert current and current.status == expected, (
                f"cycle {n}: expected retained {expected}, found {current.status if current else 'missing'}"
            )
            deletion = client.delete(url + "/" + old_id)
            if not deletion.is_success:
                raise RuntimeError(
                    f"cycle {n}: HTTP {deletion.status_code} removing {expected} run, "
                    f"executor active={client.app.state.scheduler.is_active(old_id)}"
                )
            folder = store.paths.traces_dir / old_id
            if folder.exists():
                shutil.rmtree(folder)
            store.prune_stale_locks()
        stats["cycles"] += 1
        sample()
        time.sleep(max(0, min(args.interval, args.seconds - (time.monotonic() - start))))
    assert stats["cycles"] and stats["crashes"]
    sample(done=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--interrupt-every", type=int, default=30)
    parser.add_argument("--progress", type=float, default=60)
    args = parser.parse_args()
    if min(args.seconds, args.interrupt_every, args.progress) <= 0 or args.interval < 0 or not __debug__:
        parser.error("use positive durations, nonnegative interval, and assertions enabled")
    with tempfile.TemporaryDirectory(prefix="ez-bench-endurance-") as root:
        os.environ.update(
            HOME=root,
            EZ_BENCH_DATA_DIR=root + "/data",
            EZ_BENCH_CONFIG_DIR=root + "/config",
            EZ_BENCH_EZ_CODE="off",
        )
        paths = BenchPaths.resolve()
        with TestClient(create_app(paths=paths)) as client:
            exercise(client, args)
        integrity(paths.db_path)


if __name__ == "__main__":
    main()
