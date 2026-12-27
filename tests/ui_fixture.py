"""Isolated UI server. Only synthetic ez-code aggregates and scheduler mock runs."""

import asyncio
import os
import signal
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import uvicorn

from ez_bench.config import BenchPaths
from ez_bench.ez_code_loader import discover_all_targets, save_yaml_targets
from ez_bench.integrations.ez_code.client import EzCodeClient
from ez_bench.models import (
    ExecutionMode,
    RunCreateRequest,
    RunStatus,
    TargetSpec,
    TrialMetrics,
    TrialStatus,
)
from ez_bench.server import create_app
from ez_bench.telemetry.diagnostics import diagnose

PAIR_MODEL = "lab/테스트 모델/A+#"
PROVIDERS = [
    {
        "id": name,
        "name": label,
        "protocol": protocol,
        "executable": "/bin/true",
        "version": "1.2.0",
        "models": ["demo/Orion 32B", "demo/Nova 14B", PAIR_MODEL],
        "variants": {"demo/Orion 32B": ["high", "low"], PAIR_MODEL: ["high", "low"]},
        "catalogState": "ready",
        "defaultModel": "demo/Orion 32B",
        "lifecycle": "running",
    }
    for name, label, protocol in (
        ("opencode", "OpenCode", "v2"),
        ("pi", "Pi", "pi-rpc"),
        ("omp", "OMP", "omp-acp"),
    )
]


def daemon(req):
    assert req.method == "GET"
    if req.url.path == "/api/providers/catalog":
        return httpx.Response(
            200,
            json={
                "providers": PROVIDERS,
                "features": [
                    "provider-catalog-v1",
                    "usage-provider-model-v1",
                    "usage-ledger",
                    "usage-performance-v1",
                ],
            },
        )
    assert req.url.path == "/api/usage/summary"
    by = req.url.params["by"]
    base = {
        "sessions": 5,
        "turns": 40,
        "pricedTurns": 34,
        "cost": 0.23,
        "total": 143280,
        "input": 108315,
        "output": 34965,
        "performance": {
            "avgTtftMs": 308,
            "avgTtfaMs": 526,
            "genTokPerSec": 41,
            "timedTurns": 38,
            "liveTurns": 40,
        },
    }
    groups = [{**base, "key": p["id"], "label": p["name"]} for p in PROVIDERS]
    if by == "model":
        groups = [{**base, "key": "demo/Orion 32B", "label": "Orion 32B"}]
    if by == "provider_model":
        assert ("providerId" in req.url.params) == ("modelId" in req.url.params)
        groups = [
            {
                **base,
                "key": f"opaque-{pid}-{model}",
                "label": title,
                "providerId": pid,
                "modelId": model,
                "performance": base["performance"] if pid == "pi" else {"estTokPerSec": 27},
            }
            for pid, title, model in (
                ("pi", "Pi · 데모", PAIR_MODEL),
                ("previous-pi", "이전 Pi · 데모", PAIR_MODEL),
                ("pi", "Pi · 미확인", ""),
            )
            if req.url.params.get("providerId", pid) == pid and req.url.params.get("modelId", model) == model
        ]
    last = datetime.fromisoformat(req.url.params["to"])
    totals = {
        **base,
        **{
            k: sum(g[k] for g in groups)
            for k in ("total", "input", "output", "turns", "sessions", "pricedTurns", "cost")
        },
    }
    return httpx.Response(
        200,
        json={
            "totals": totals,
            "previous": {"total": 76200},
            "breakdowns": {by: groups},
            "buckets": [
                {"key": str((last - timedelta(days=6 - i)).date()), "total": n, "groups": groups}
                for i, n in enumerate([20380, 12700, 16900, 34500, 8030, 28970, 21800])
            ],
            "coverage": {"sessionsTotal": 6, "sessionsIngested": 5},
        },
    )


async def seed(app):
    paths = app.state.paths
    store = app.state.store
    scheduler = app.state.scheduler
    save_yaml_targets(
        paths.targets_yaml,
        [
            TargetSpec(
                id="example-" + p["id"],
                name=p["name"],
                harness=p["id"],
                model=p["defaultModel"],
                ez_code_provider_id=p["id"],
            )
            for p in PROVIDERS
        ],
    )
    targets = (await discover_all_targets(paths))["targets"]
    ids = ["example-" + p["id"] for p in PROVIDERS]
    for idx, title in enumerate(
        ["어댑터 연결 점검", "편집 성능 이전 버전", "코드 편집 성능 비교", "Terminal-Bench · 하네스 비교"]
    ):
        req = RunCreateRequest(
            name=title,
            target_ids=ids,
            preset="sanity" if not idx else "custom",
            benchmarks=[["ez-sanity", "aider-polyglot", "aider-polyglot", "terminal-bench"][idx]],
            max_tasks_per_benchmark=10,
            execution_mode=ExecutionMode.MOCK,
            repeats=1,
            profile_mode="user" if idx == 1 else "stock",
        )
        run = scheduler.create_run(req, targets)
        await scheduler.execute_run(run.id)
        trials = store.list_trials(run.id)
        for t in trials:
            t.task_checksum = "sha256:" + t.task_id
            t.diff_status = "complete"
            if t.diff_excerpt:
                t.diff_excerpt = "--- a/solution.py\n+++ b/solution.py\n@@ -1,2 +1,2 @@\n def solve(items):\n-    return len(items)\n+    return sum(items)\n"
            if idx == 0 and t.task_id == trials[0].task_id:
                t.telemetry_status = "partial"
                t.harness_version = "1.2.0"
                t.metrics.passed = t.harness != "omp"
                t.metrics.reward = float(t.metrics.passed)
                t.status = TrialStatus.PASSED
                t.failure_category = type(t.failure_category).NONE
                t.failure_reason = ""
                if t.harness == "omp":
                    t.status = TrialStatus.INFRA_ERROR
                    t.verifier_status = "invalid"
                    t.failure_category = type(t.failure_category).INFRA_VERIFIER
                    t.failure_reason = t.termination_reason = "RewardFileNotFoundError"
                    t.verifier_output = "solution.cpp:17:9: error: expected expression\nmake: build stopped"
                elif t.harness == "opencode":
                    t.termination_reason = "nonzero_exit"
                    t.warnings = ["Cancelled a request for input this run cannot answer: Web Search"]
                else:
                    t.harness_version = "0.0.0"
                    t.telemetry_status = "complete"
                t.diagnostics = diagnose(t, "1.2.0", input_required=t.harness == "opencode")
            elif idx == 0 and t.harness == "omp":
                # Historical v2 projection: only the end of the verifier log survived.
                t.diagnostics = None
                t.status = TrialStatus.INFRA_ERROR
                t.metrics.passed = False
                t.metrics.reward = 0
                t.verifier_status = "invalid"
                t.failure_category = type(t.failure_category).INFRA_VERIFIER
                t.failure_reason = t.verifier_output = "CMake build failed"
                t.termination_reason = "RewardFileNotFoundError"
            store.upsert_trial(t)
        if idx == 0:
            store.recompute_run_counts(run.id)
        if idx == 3:
            # Restore three in-flight samples for timer and stage checks.
            now = datetime.now(UTC)
            run = store.get_run(run.id)
            run.status = RunStatus.RUNNING
            run.started_at = (now - timedelta(minutes=28)).isoformat()
            run.finished_at = None
            store.save_run(run)
            for i, tid in enumerate(ids):
                t = next(t for t in reversed(trials) if t.target_id == tid)
                t.status = TrialStatus.RUNNING
                t.started_at = (now - timedelta(seconds=137 + i * 44)).isoformat()
                t.finished_at = None
                t.stage = ["agent-start", "verification-start", "environment-start"][i]
                t.metrics = TrialMetrics()
                t.failure_category = type(t.failure_category).NONE
                store.upsert_trial(t)
            store.recompute_run_counts(run.id)


def main():
    with tempfile.TemporaryDirectory(prefix="ez-bench-web-") as tmp:
        root = Path(tmp)
        for key in ("EZ_CODE_URL", "EZ_CODE_DAEMON_URL"):
            os.environ.pop(key, None)
        os.environ.update(
            HOME=str(root / "home"),
            PATH="/usr/bin:/bin",
            EZ_CODE_INSTANCE_ROOT=str(root / "instance"),
            EZ_BENCH_DATA_DIR=str(root / "data"),
            EZ_BENCH_CONFIG_DIR=str(root / "config"),
        )
        (root / "instance").mkdir()
        EzCodeClient._client = lambda self: httpx.AsyncClient(
            transport=httpx.MockTransport(daemon), base_url="http://fixture"
        )
        app = create_app(paths=BenchPaths.resolve(), daemon_url="http://fixture")
        asyncio.run(seed(app))
        create = app.state.scheduler.create_run

        def mock_only(req, targets):
            if req.execution_mode != ExecutionMode.MOCK:
                raise ValueError("Only mock runs are allowed in UI tests")
            return create(req, targets)

        app.state.scheduler.create_run = mock_only
        uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning", access_log=False)


def _terminate(_signum, _frame):
    # Uvicorn re-raises SIGTERM after graceful shutdown. Unwind TemporaryDirectory
    # instead of taking the default signal exit and leaving the fixture DB on disk.
    raise SystemExit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _terminate)
    main()
