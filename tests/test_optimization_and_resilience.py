"""Tests for v0.3.1 performance optimizations, SQLite v2 migration, fault isolation, and hardening."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from ez_bench.analysis.latest import clear_latest_cache, latest_results
from ez_bench.config import BenchPaths
from ez_bench.integrations.ez_code.client import EzCodeClient, clear_circuit_breaker
from ez_bench.models import (
    ExecutionMode,
    HarnessKind,
    ProfileMode,
    RunRecord,
    RunStatus,
    TargetSpec,
    TrialMetrics,
    TrialRecord,
    TrialStatus,
)
from ez_bench.proxy import (
    MAX_REQUEST_LOGS,
    MeteringProxyServer,
    ProxyTrialStats,
    TrialProxyRoute,
    extract_system_prompt_bytes,
    extract_system_prompt_bytes_from_payload,
)
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.server import create_app
from ez_bench.storage import SCHEMA_VERSION, BenchStore
from ez_bench.telemetry.http import StreamMeter


def _seed_legacy_v1_db(db_path: Path) -> None:
    """Create a pre-v0.3.1 SQLite DB (user_version=0, no trial_blobs or normalized columns)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        CREATE TABLE runs (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            status TEXT NOT NULL,
            preset TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE trials (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            benchmark_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            repeat_index INTEGER NOT NULL,
            status TEXT NOT NULL,
            failure_category TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE trial_attempts (
            trial_id TEXT NOT NULL,
            attempt INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            PRIMARY KEY(trial_id, attempt)
        );
        CREATE TABLE reanalyses (
            run_id TEXT PRIMARY KEY,
            original_id TEXT NOT NULL,
            metrics_version INTEGER NOT NULL
        );
        CREATE TABLE run_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            message TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    target = TargetSpec(
        id="ezcode:lab-pi",
        name="Lab Pi",
        harness=HarnessKind.PI,
        model="corp/model-x",
        ez_code_provider_id="lab-pi",
        provider_version="1.4.0",
    )
    run = RunRecord(
        id="run-legacy-1",
        name="Legacy v0.3.0 Run",
        status=RunStatus.COMPLETED,
        preset="sanity",
        benchmarks=["ez-sanity"],
        target_ids=[target.id],
        targets_snapshot=[target],
        profile_mode=ProfileMode.STOCK,
        execution_mode=ExecutionMode.HARBOR_OFFLINE,
        metrics_version=2,
        finished_at="2026-03-01T00:00:00+00:00",
    )
    trial = TrialRecord(
        id="tr-legacy-1",
        run_id=run.id,
        target_id=target.id,
        harness=HarnessKind.PI,
        model=target.model,
        benchmark_id="ez-sanity",
        task_id="sanity-01",
        status=TrialStatus.PASSED,
        attempt=1,
        metrics_version=2,
        dataset_version="1.0",
        harness_version="1.4.0",
        termination_reason="completed",
        verifier_status="valid",
        telemetry_status="complete",
        diff_excerpt="diff --git a/app.py b/app.py\n+ok = True\n",
        verifier_output="1 passed in 0.1s",
        last_output="Fixed calc.py cleanly.",
        metrics=TrialMetrics(
            passed=True,
            reward=1.0,
            duration_sec=12.5,
            ttft_ms=150.0,
            tokens_per_sec=42.0,
            input_tokens=1000,
            output_tokens=200,
            total_tokens=1200,
            turns=2,
            completed_turns=2,
            usage_samples=2,
            measured_requests=2,
            ttft_samples=2,
            usage_source="proxy",
            http_requests=2,
        ),
    )
    conn.execute(
        "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?)",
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
    conn.execute(
        "INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
    conn.commit()
    conn.close()


def test_sqlite_v1_to_v2_migration_and_readonly_fallback(tmp_path: Path) -> None:
    clear_latest_cache()
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    _seed_legacy_v1_db(paths.db_path)

    # Read-only latest_results works even BEFORE migration on a v0.3.0 DB
    before = latest_results(paths.db_path)
    assert len(before["results"]) == 1
    assert before["results"][0]["run_id"] == "run-legacy-1"
    assert before["results"][0]["pass_rate"] == 1.0

    # Opening BenchStore migrates atomically to user_version=SCHEMA_VERSION
    store = BenchStore(paths)
    try:
        assert store._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        # Large blobs moved to trial_blobs and stripped from trials.payload_json
        raw_payload = store._conn.execute(
            "SELECT payload_json FROM trials WHERE id = 'tr-legacy-1'"
        ).fetchone()[0]
        assert "diff --git" not in raw_payload
        assert "1 passed in 0.1s" not in raw_payload

        # Hydrated get_trial restores full blobs; compact mode omits them
        full = store.get_trial("tr-legacy-1", include_blobs=True)
        assert full is not None
        assert "diff --git" in full.diff_excerpt
        assert full.verifier_output == "1 passed in 0.1s"
        assert full.last_output == "Fixed calc.py cleanly."

        compact = store.get_trial("tr-legacy-1", include_blobs=False)
        assert compact is not None
        assert compact.diff_excerpt == ""
        assert compact.verifier_output == ""

        # Indexed recent_timings works cleanly after migration
        timings = store.recent_timings("ezcode:lab-pi", "corp/model-x", "stock", "harbor_offline")
        assert timings == {"ez-sanity": [12.5]}

        # Migrated v2 latest_results matches legacy output identically
        after = latest_results(paths.db_path)
        assert after == before
    finally:
        store.close()

    # Re-opening is idempotent
    store2 = BenchStore(paths)
    try:
        assert store2._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        store2.close()


def test_sqlite_write_tx_rollback_stage_update_and_pruning(tmp_path: Path) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    store = BenchStore(paths)
    try:
        run = RunRecord(
            id="run-tx-1", name="TX Test", preset="sanity", benchmarks=["ez-sanity"], target_ids=["t1"]
        )
        store.create_run(run)

        # Simulated failure inside _write_tx must roll back cleanly (no dangling transaction)
        with pytest.raises(sqlite3.IntegrityError):
            with store._write_tx() as conn:
                conn.execute(
                    "INSERT INTO runs (id, name, status, preset, payload_json, created_at, updated_at) "
                    "VALUES ('run-temp', 'tmp', 'queued', 'sanity', '{}', '2026-01-01', '2026-01-01')"
                )
                # Duplicate PK triggers IntegrityError
                conn.execute(
                    "INSERT INTO runs (id, name, status, preset, payload_json, created_at, updated_at) "
                    "VALUES ('run-tx-1', 'dup', 'queued', 'sanity', '{}', '2026-01-01', '2026-01-01')"
                )
        assert not store._conn.in_transaction
        assert store.get_run("run-temp") is None

        # Lightweight stage update preserves blobs
        tr = TrialRecord(
            id="tr-tx-1",
            run_id=run.id,
            target_id="t1",
            harness=HarnessKind.PI,
            model="m/a",
            benchmark_id="ez-sanity",
            task_id="task-1",
            diff_excerpt="diff --git a/x b/x\n+1\n",
        )
        store.upsert_trial(tr)
        store.update_trial_stage(tr.id, "agent-start", "2026-03-01T00:00:00+00:00")
        loaded = store.get_trial(tr.id, include_blobs=True)
        assert loaded is not None
        assert loaded.stage == "agent-start"
        assert "diff --git" in loaded.diff_excerpt

        # Event pruning bounds history cleanly
        for i in range(15):
            store.append_event(run.id, "trial_stage", f"ev-{i}")
        removed = store.prune_run_events(run.id, keep=5)
        assert removed == 10
        remaining = store.list_events(run.id, limit=50)
        assert len(remaining) == 5
        assert remaining[-1]["message"] == "ev-14"

        # Stale lock cleanup removes orphan locks but preserves live run locks
        orphan_lock = paths.db_path.parent / "run-deleted-orphan.lock"
        orphan_lock.write_text("", encoding="utf-8")
        live_lock = paths.db_path.parent / f"{run.id}.lock"
        live_lock.write_text("", encoding="utf-8")
        assert store.prune_stale_locks() >= 1
        assert not orphan_lock.exists()
        assert live_lock.exists()
    finally:
        store.close()


def test_fast_redaction_covers_all_secret_classes() -> None:
    samples = [
        ("http://localhost/t/tr-1/abcdefghijklmnopqrstuvwxyz123456/v1", "abcdefghijklmnopqrstuvwxyz123456"),
        ("Set-Cookie: session=super-secret-cookie-value", "super-secret-cookie-value"),
        ("api_key=my_raw_api_key_value", "my_raw_api_key_value"),
        ("Authorization: Bearer ey_secret_bearer_token_999", "ey_secret_bearer_token_999"),
        ("Authorization: Basic dXNlcjpwYXNzMTIz", "dXNlcjpwYXNzMTIz"),
        ("token sk-proj-abcdef1234567890abcdef", "sk-proj-abcdef1234567890abcdef"),
        ("ghp_1234567890abcdefghij1234567890", "ghp_1234567890abcdefghij1234567890"),
        ("github_pat_1234567890abcdefghij1234567890", "github_pat_1234567890abcdefghij1234567890"),
        ("xoxb-1234567890-abcdefghijkl", "xoxb-1234567890-abcdefghijkl"),
        ("AIzaSyA1234567890abcdefghij1234567890", "AIzaSyA1234567890abcdefghij1234567890"),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc1234567890def", "eyJhbGciOiJIUzI1NiJ9"),
        ("https://alice:topsecret@proxy.internal:8080/v1", "topsecret"),
    ]
    for raw, secret in samples:
        masked = redact_text(raw)
        assert secret not in masked, f"Secret leaked for: {raw}"

    clean = "diff --git a/calc.py b/calc.py\n+def add(a: int, b: int) -> int:\n+    return a + b\n"
    assert redact_text(clean) == clean
    assert redact_obj({"count": 5, "ok": True, "none": None}) == {"count": 5, "ok": True, "none": None}


def test_stream_meter_skips_non_usage_chunks_and_captures_final_usage() -> None:
    meter = StreamMeter()
    meter.feed(b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n', 1.0)
    assert meter.first_token_at is None
    meter.feed(b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n', 1.2)
    assert meter.first_token_at == 1.2
    # Post-TTFT content chunks (no usage) and [DONE]
    meter.feed(b'data: {"choices":[{"delta":{"content":" there"}}]}\n\n', 1.3)
    meter.feed(b'data: {"usage":{"prompt_tokens":120,"completion_tokens":25}}\n\ndata: [DONE]\n\n', 1.5)
    meter.finish(1.5)
    assert meter.usage.input == 120
    assert meter.usage.output == 25
    assert meter.usage.reported is True


@pytest.mark.asyncio
async def test_proxy_payload_bounds_and_log_cap(monkeypatch) -> None:
    payload = {"instructions": "Be helpful", "tools": [{"name": "edit"}]}
    raw = json.dumps(payload).encode()
    assert extract_system_prompt_bytes(raw) == extract_system_prompt_bytes_from_payload(payload)

    stats = ProxyTrialStats()
    meter = StreamMeter()
    for i in range(MAX_REQUEST_LOGS + 25):
        stats.record({"inference": False, "status": 200, "idx": i}, meter, 0.0, 0.01, b"")
    assert len(stats.request_logs) == MAX_REQUEST_LOGS
    assert stats.request_logs[0]["idx"] == 0
    assert stats.request_logs[-1]["idx"] == MAX_REQUEST_LOGS + 24

    monkeypatch.setattr("ez_bench.proxy.MAX_REQUEST_BODY_BYTES", 64)
    proxy = MeteringProxyServer(host="127.0.0.1", port=0)
    proxy.start()
    try:
        base = proxy.register_trial(TrialProxyRoute(trial_id="tr-big", upstream_base_url="http://127.0.0.1:1"))
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            resp = await client.post(
                f"{base}/v1/chat/completions",
                content=b"x" * 128,
            )
            assert resp.status_code == 413
    finally:
        proxy.stop()


def test_scheduler_fault_isolation_and_domain_http_status_codes(tmp_path: Path, monkeypatch) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    app = create_app(paths=paths, ez_code_root=tmp_path / "none", daemon_url=None)

    with TestClient(app) as client:
        # Security headers present on API responses
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.headers["x-content-type-options"] == "nosniff"
        assert health.headers["x-frame-options"] == "DENY"
        assert health.headers["referrer-policy"] == "no-referrer"

        # 404 vs 409 domain error distinction
        assert client.post("/api/runs/no-such-run/pause").status_code == 404
        assert client.post("/api/runs/no-such-run/cancel").status_code == 404

        client.post(
            "/api/targets",
            json=TargetSpec(id="iso-pi", name="Iso Pi", harness=HarnessKind.PI, model="m/a").model_dump(
                mode="json"
            ),
        )
        run = client.post(
            "/api/runs?autostart=false",
            json={"target_ids": ["iso-pi"], "preset": "sanity", "execution_mode": "mock"},
        ).json()["run"]
        rid = run["id"]

        # Pausing a queued (non-running) run returns 409 Conflict, not 404
        assert client.post(f"/api/runs/{rid}/pause").status_code == 409

        # Inject an unexpected crash on only the first trial; sibling trials must still complete!
        from ez_bench import scheduler as sched_mod

        real_execute = sched_mod.execute_trial
        failed_once = {"done": False}

        async def flaky_execute(*args, **kwargs):
            trial = kwargs["trial"]
            if not failed_once["done"] and trial.task_id == "sanity-01-fix-parser":
                failed_once["done"] = True
                raise RuntimeError("Simulated unexpected worker crash")
            return await real_execute(*args, **kwargs)

        monkeypatch.setattr(sched_mod, "execute_trial", flaky_execute)
        final = asyncio.run(app.state.scheduler.execute_run(rid))
        assert final.status == RunStatus.COMPLETED
        assert final.completed_trials == 3
        assert final.infra_error_trials >= 1

        trials = {t["task_id"]: t for t in client.get(f"/api/runs/{rid}/trials?compact=true").json()["trials"]}
        assert trials["sanity-01-fix-parser"]["failure_category"] == "infra_unknown"
        assert trials["sanity-02-cli-log-audit"]["status"] in ("passed", "failed", "infra_error")
        assert trials["sanity-03-multifile-refactor"]["status"] in ("passed", "failed", "infra_error")

        # Retrying a completed run works, cancelling a completed run returns 409
        assert client.post(f"/api/runs/{rid}/cancel").status_code == 409

        # SSE stream on a completed run emits stored events and terminates cleanly
        with client.stream("GET", f"/api/runs/{rid}/events") as stream:
            body = "".join(stream.iter_text())
            assert "event: run_completed" in body


@pytest.mark.asyncio
async def test_ez_code_client_circuit_breaker_on_connect_error(monkeypatch) -> None:
    clear_circuit_breaker()
    calls = {"count": 0}

    def fail_connect(_req):
        calls["count"] += 1
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(
        EzCodeClient,
        "_client",
        lambda self: httpx.AsyncClient(transport=httpx.MockTransport(fail_connect), base_url="http://dead-daemon"),
    )
    client = EzCodeClient(url="http://dead-daemon")
    first = await client.state()
    second = await client.state()
    assert not first["connected"] and not second["connected"]
    assert calls["count"] == 1  # Second call short-circuited cleanly!
    clear_circuit_breaker()
