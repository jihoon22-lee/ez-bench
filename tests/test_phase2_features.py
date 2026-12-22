"""Phase 2 tests: stratified sampling, bootstrap CI, ez-code Daemon mode, compare-task, and bundle API."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from ez_bench.catalog import benchmark_cache_dir, discover_cached_tasks
from ez_bench.config import BenchPaths
from ez_bench.models import (
    ExecutionMode,
    GuardrailConfig,
    HarnessKind,
    RunRecord,
    TargetSpec,
    TrialRecord,
    TrialStatus,
)
from ez_bench.runner import execute_trial_ez_code_daemon
from ez_bench.sampling import stratified_sample_tasks, task_stratum_key
from ez_bench.server import create_app
from ez_bench.stats import paired_bootstrap_delta_ci
from ez_bench.storage import BenchStore


def test_stratified_sampling_balances_strata_deterministically(tmp_path: Path) -> None:
    dirs: list[Path] = []
    for lang in ("python", "go", "rust"):
        for idx in range(5):
            d = tmp_path / f"{lang}-ex-{idx}"
            d.mkdir()
            (d / "task.toml").write_text(
                f'version = "1.0"\n[metadata]\nlanguage = "{lang}"\ndifficulty = "medium"\n',
                encoding="utf-8",
            )
            dirs.append(d)

    s1 = stratified_sample_tasks(dirs, 6, seed=42)
    s2 = stratified_sample_tasks(dirs, 6, seed=42)
    assert [p.name for p in s1] == [p.name for p in s2]
    assert len(s1) == 6
    strata_counts: dict[str, int] = {}
    for p in s1:
        k = task_stratum_key(p)
        strata_counts[k] = strata_counts.get(k, 0) + 1
    # Exactly 2 tasks from each of the 3 languages
    assert list(strata_counts.values()) == [2, 2, 2]


def test_nested_harbor_export_layout_discovery(tmp_path: Path) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    nested = benchmark_cache_dir(paths, "terminal-bench") / "terminal-bench" / "tb-sample-01"
    nested.mkdir(parents=True)
    (nested / "task.toml").write_text('version = "1.0"\n', encoding="utf-8")

    found = discover_cached_tasks(paths, "terminal-bench")
    assert [p.name for p in found] == ["tb-sample-01"]


def test_paired_bootstrap_delta_ci_bounds() -> None:
    lo, hi = paired_bootstrap_delta_ci([1.0] * 10 + [0.0] * 2, seed=42)
    assert lo > 0.5
    assert hi <= 1.0
    lo2, hi2 = paired_bootstrap_delta_ci([1.0, -1.0] * 10, seed=42)
    assert lo2 <= 0.0 <= hi2


def _start_mock_ez_code_daemon() -> tuple[str, uvicorn.Server, threading.Thread]:
    app = FastAPI()
    sessions: dict[str, dict[str, str]] = {}

    @app.post("/api/sessions")
    async def create_session(req: Request):
        body = await req.json()
        key = f"sess-{len(sessions) + 1}"
        sessions[key] = {"directory": body["directory"], "status": "idle"}
        return JSONResponse({"key": key, "status": "idle"})

    @app.post("/api/sessions/{key}/prompt")
    async def send_prompt(key: str):
        ws = Path(sessions[key]["directory"])
        # Solve calc.py in the isolated temp workspace
        (ws / "calc.py").write_text(
            "def sum_valid_amounts(text: str) -> int:\n"
            "    total = 0\n"
            "    for raw in text.splitlines():\n"
            "        line = raw.strip()\n"
            "        if not line or line.startswith('#'):\n"
            "            continue\n"
            "        parts = [p.strip() for p in line.split(',')]\n"
            "        if len(parts) >= 2:\n"
            "            total += int(parts[1])\n"
            "    return total\n",
            encoding="utf-8",
        )
        sessions[key]["status"] = "completed"
        return JSONResponse({"ok": True})

    @app.get("/api/sessions/{key}")
    async def get_session(key: str):
        return JSONResponse(
            {
                "key": key,
                "status": sessions[key]["status"],
                "turns": 2,
                "tool_calls": 3,
                "usage": {"input_tokens": 900, "output_tokens": 180, "cached_tokens": 200},
            }
        )

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(16)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    th = threading.Thread(target=lambda: asyncio.run(srv.serve(sockets=[sock])), daemon=True)
    th.start()
    deadline = time.monotonic() + 5.0
    while not srv.started and time.monotonic() < deadline:
        time.sleep(0.02)
    return f"http://127.0.0.1:{port}", srv, th


@pytest.mark.asyncio
async def test_ez_code_daemon_execution_mode_roundtrip(tmp_path: Path) -> None:
    daemon_url, srv, th = _start_mock_ez_code_daemon()
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    store = BenchStore(paths)
    try:
        tasks = discover_cached_tasks(paths, "ez-sanity")
        task_dir = next(t for t in tasks if t.name == "sanity-01-fix-parser")

        run = RunRecord(
            id="run-daemon-1",
            name="Daemon Mode Test",
            preset="sanity",
            benchmarks=["ez-sanity"],
            target_ids=["ezcode:oc"],
            execution_mode=ExecutionMode.EZ_CODE_DAEMON,
        )
        store.create_run(run)
        target = TargetSpec(
            id="ezcode:oc",
            name="OpenCode via Daemon",
            harness=HarnessKind.OPENCODE,
            model="pics/PICS LLM",
            ez_code_provider_id="oc",
        )
        trial = TrialRecord(
            id="tr-daemon-1",
            run_id=run.id,
            target_id=target.id,
            harness=target.harness,
            model=target.model,
            benchmark_id="ez-sanity",
            task_id=task_dir.name,
        )
        store.upsert_trial(trial)

        res = await execute_trial_ez_code_daemon(
            trial=trial,
            target=target,
            task_dir=task_dir,
            store=store,
            guardrails=GuardrailConfig(task_timeout_sec=30),
            daemon_url=daemon_url,
        )
        assert res.status == TrialStatus.PASSED
        assert res.metrics.input_tokens == 900
        assert res.metrics.output_tokens == 180
        assert res.metrics.metering_source == "ez_code_daemon"
    finally:
        store.close()
        srv.should_exit = True
        th.join(timeout=3.0)


def test_compare_task_and_bundle_rest_endpoints(tmp_path: Path) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    app = create_app(paths=paths, ez_code_root=tmp_path / "none", daemon_url=None)

    with TestClient(app) as client:
        for tid, h in (("t-oc", HarnessKind.OPENCODE), ("t-omp", HarnessKind.OMP)):
            client.post(
                "/api/targets",
                json=TargetSpec(id=tid, name=tid, harness=h, model="pics/PICS LLM").model_dump(mode="json"),
            )

        r = client.post(
            "/api/runs?autostart=false",
            json={
                "name": "Compare Test",
                "target_ids": ["t-oc", "t-omp"],
                "preset": "sanity",
                "execution_mode": "mock",
            },
        )
        run_id = r.json()["run"]["id"]
        asyncio.run(app.state.scheduler.execute_run(run_id))

        cmp_res = client.get(
            f"/api/runs/{run_id}/compare-task",
            params={"benchmark_id": "ez-sanity", "task_id": "sanity-01-fix-parser"},
        )
        assert cmp_res.status_code == 200
        assert len(cmp_res.json()["entries"]) == 2

        bundle_path = str(tmp_path / "out.tar.gz")
        exp = client.post(
            "/api/bundles/export",
            json={"output_path": bundle_path, "benchmarks": ["ez-sanity"]},
        )
        assert exp.status_code == 200
        assert Path(bundle_path).is_file()

        imp = client.post("/api/bundles/import", json={"bundle_path": bundle_path})
        assert imp.status_code == 200
