"""Real Harbor 0.31.0 + Docker end-to-end test for EzBenchOfflineAgent (zero LLM API cost)."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

from ez_bench.catalog import discover_cached_tasks
from ez_bench.config import BenchPaths
from ez_bench.models import (
    ExecutionMode,
    GuardrailConfig,
    HarnessKind,
    ProfileMode,
    RunRecord,
    TargetSpec,
    TrialRecord,
    TrialStatus,
)
from ez_bench.runner import execute_trial_harbor
from ez_bench.storage import BenchStore


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker not available")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tail", "reason"), [("", "completed"), ("exit 7", "nonzero_exit"), ("sleep 30", "agent_timeout")]
)
async def test_harbor_offline_agent_real_docker_roundtrip(
    tmp_path: Path, monkeypatch, tail: str, reason: str
) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    store = BenchStore(paths)
    try:
        tasks = discover_cached_tasks(paths, "ez-sanity")
        task_dir = next(t for t in tasks if t.name == "sanity-01-fix-parser")

        # Create a fake offline CLI binary that mimics opencode headless JSON output & solves calc.py
        fake_cli = tmp_path / "fake-opencode"
        fake_cli.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'if [[ "${1:-}" == "--version" ]]; then\n'
            '  echo "opencode 2.6.3-mock"\n'
            "  exit 0\n"
            "fi\n"
            "cat > /workspace/calc.py <<'PY'\n"
            "def sum_valid_amounts(text: str) -> int:\n"
            "    total = 0\n"
            "    for raw in text.splitlines():\n"
            "        line = raw.strip()\n"
            "        if not line or line.startswith('#'):\n"
            "            continue\n"
            "        parts = [p.strip() for p in line.split(',')]\n"
            "        if len(parts) >= 2:\n"
            "            total += int(parts[1])\n"
            "    return total\n"
            "PY\n"
            'printf \'%s\\n\' \'{"part":{"type":"step-start"}}\'\n'
            'printf \'%s\\n\' \'{"part":{"type":"tool","tool":"edit","state":{"status":"completed"}}}\'\n'
            'printf \'%s\\n\' \'{"part":{"type":"step-finish","cost":0.001,"tokens":{"input":420,"output":95,"cache":{"read":50}}}}\'\n',
            encoding="utf-8",
        )
        with fake_cli.open("a") as stream:
            stream.write('echo "error-free: $MOCK_API_KEY"\n' + tail + "\n")
        monkeypatch.setenv("MOCK_API_KEY", "synthetic-fixture-secret")
        fake_cli.chmod(0o755)

        run = RunRecord(
            id="run-docker-e2e",
            name="Docker E2E",
            preset="sanity",
            benchmarks=["ez-sanity"],
            target_ids=["fake-oc"],
            execution_mode=ExecutionMode.HARBOR_OFFLINE,
        )
        store.create_run(run)

        target = TargetSpec(
            id="fake-oc",
            name="Fake OpenCode",
            harness=HarnessKind.OPENCODE,
            model="mock/local",
            executable=str(fake_cli),
            allow_env=["MOCK_API_KEY"],
        )
        trial = TrialRecord(
            id=f"tr-docker-{uuid.uuid4().hex[:8]}",
            run_id=run.id,
            target_id=target.id,
            harness=target.harness,
            model=target.model,
            benchmark_id="ez-sanity",
            task_id=task_dir.name,
        )
        store.upsert_trial(trial)

        res = await execute_trial_harbor(
            trial=trial,
            target=target,
            task_dir=task_dir,
            paths=paths,
            store=store,
            guardrails=GuardrailConfig(task_timeout_sec=10 if tail else 120, use_metering_proxy=False),
            profile_mode=ProfileMode.STOCK,
            thinking_level=None,
            pin_single_model=True,
        )

        assert res.status == TrialStatus.PASSED, f"Expected PASSED, got {res.status}: {res.failure_reason}"
        assert res.termination_reason == reason, res.warnings
        assert res.verifier_status == "valid"
        assert res.metrics.reward == 1.0
        assert res.metrics.turns == res.metrics.completed_turns == 1
        assert store.read_trace_events(run.id, trial.id)[-1]["reason"] == reason
        for root in (paths.trials_dir, paths.traces_dir, paths.db_path.parent):
            for path in root.rglob("*"):
                if path.is_file():
                    assert b"synthetic-fixture-secret" not in path.read_bytes()
        assert res.metrics.tool_calls == 1
        assert res.metrics.edit_calls == 1
        assert res.metrics.input_tokens == 420
        assert res.metrics.output_tokens == 95
        assert res.metrics.cached_tokens == 50
    finally:
        store.close()
