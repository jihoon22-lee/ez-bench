"""Real Harbor 0.31.0 + Docker end-to-end test for EzBenchOfflineAgent (zero LLM API cost)."""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path

import pytest

from ez_bench.adapters.harness import adapter_snapshot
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
    ("tail", "reason"),
    [
        ("", "completed"),
        ("exit 7", "nonzero_exit"),
        ("sleep 30", "agent_timeout"),
        ("", "RewardFileNotFoundError"),
    ],
)
async def test_harbor_offline_agent_real_docker_roundtrip(
    tmp_path: Path, monkeypatch, tail: str, reason: str
) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    store = BenchStore(paths)
    try:
        tasks = discover_cached_tasks(paths, "ez-sanity")
        task_dir = next(t for t in tasks if t.name == "sanity-01-fix-parser")

        missing_reward = reason == "RewardFileNotFoundError"
        if missing_reward:
            (task_dir / "tests/test.sh").write_text(
                "#!/bin/bash\necho 'answer.cpp:12:7: error: missing expression' >&2\n"
                "echo 'CMake build failed' >&2\nexit 1\n"
            )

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
            if reason == "nonzero_exit":
                stream.write("echo 'Cancelled a request for input this run cannot answer: Web Search'\n")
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

        if reason == "completed":
            target.adapter_snapshot = adapter_snapshot(
                target, profile=ProfileMode.STOCK, pinned=True, thinking=None, proxy=False, offline=False
            )
            target.adapter_snapshot.version = 0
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

        if reason == "completed":
            assert res.adapter_status == "changed" and target.adapter_snapshot.version == 0
            assert res.adapter_snapshot.version != 0 and "--auto" in res.adapter_snapshot.options
        else:
            assert res.adapter_status == "unrecorded" and target.adapter_snapshot is None
        if missing_reward:
            assert res.status == TrialStatus.INFRA_ERROR and res.failure_category == "infra_verifier"
            assert res.diagnostics.verifier_error == reason and res.diagnostics.score is None
            assert res.diagnostics.submission_issue == "compile_error"
            assert "12:7" in res.diagnostics.first_diagnostic
            return
        if reason == "nonzero_exit":
            assert {"input_required", "nonzero_exit"} <= set(res.diagnostics.warning_codes)
        assert res.status == TrialStatus.PASSED, f"Expected PASSED, got {res.status}: {res.failure_reason}"
        assert res.termination_reason == reason, res.warnings
        assert res.verifier_status == "valid"
        assert res.metrics.reward == 1.0
        assert res.diff_status == "workspace", res.warnings
        assert "calc.py" in res.diff_excerpt and "test_calc.py" not in res.diff_excerpt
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


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker not available")
@pytest.mark.asyncio
@pytest.mark.parametrize("harness", [HarnessKind.OPENCODE, HarnessKind.PI, HarnessKind.OMP])
async def test_native_metering_docker(tmp_path: Path, harness: HarnessKind):
    """Exercise staged URLs through the real container/host boundary with a fake upstream."""
    import json
    import subprocess

    import httpx

    from ez_bench.artifacts.bundle import image_id, image_ref, prepare_image
    from ez_bench.proxy import MeteringProxyServer

    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    proxy = MeteringProxyServer(host="0.0.0.0")
    offline = harness == HarnessKind.PI
    prepared = None
    selected = {
        HarnessKind.OPENCODE: "config/opencode/opencode.json",
        HarnessKind.PI: "agent/models.json",
        HarnessKind.OMP: "agent/models.yml",
    }[harness]
    config = tmp_path / Path(selected).name
    key = "baseURL" if harness == HarnessKind.OPENCODE else "baseUrl"
    settings = {key: "http://mock.invalid/v1", "apiKey": "synthetic-credential"}
    provider = {"settings": settings} if harness == HarnessKind.OPENCODE else settings
    original = json.dumps({"providers": {"fake": provider}})
    config.write_text(original)
    received = []

    async def respond(request):
        received.append(request.url.path)
        assert request.headers["authorization"] == "Bearer synthetic-credential"
        return httpx.Response(200, json={"usage": {"prompt_tokens": 87, "completion_tokens": 12}})

    proxy._client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    proxy.start()
    try:
        fake = tmp_path / "fixture"
        fake.write_text(
            """#!/usr/bin/env python3
import json, pathlib, re, sys, urllib.request
if "--version" in sys.argv:
    print("1.0.0")
    sys.exit()
text = pathlib.Path("/tmp/ez-bench-profile/PROFILE").read_text()
assert "synthetic-credential" not in text
if "127.0.0.1:19171" in text:
    assert [p.name for p in pathlib.Path("/sys/class/net").iterdir()] == ["lo"]
url = re.search(r'http://(?:host[.]docker[.]internal|127[.]0[.]0[.]1):[0-9]+/t/[a-z0-9_-]+/[A-Za-z0-9_-]+', text)[0]
data = json.dumps({"model": "chosen", "messages": [{"role":"system","content":"hello"}]}).encode()
req = urllib.request.Request(url+"/chat/completions", data=data, headers={"Authorization":"Bearer placeholder"})
assert json.loads(urllib.request.urlopen(req, timeout=8).read())["usage"]["prompt_tokens"] == 87
print('{"type":"turn_start"}')
print('{"type":"turn_end"}')
""".replace("PROFILE", selected)
        )
        fake.chmod(0o755)
        task = discover_cached_tasks(paths, "ez-sanity")[0]
        if offline:
            if not image_id(image_ref(task)):
                ref = prepare_image(task)
                prepared = ref, image_id(ref)
        run = RunRecord(
            id="run-fake", name="Fake", preset="sanity", benchmarks=["ez-sanity"], target_ids=["test"]
        )
        store.create_run(run)
        target = TargetSpec(
            id="test",
            name="Test",
            harness=harness,
            model="fake/chosen",
            native_config=str(config),
            executable=str(fake),
        )
        trial = TrialRecord(
            id=f"tr-{uuid.uuid4().hex[:8]}",
            run_id=run.id,
            target_id=target.id,
            harness=harness,
            model=target.model,
            benchmark_id="ez-sanity",
            task_id=task.name,
        )
        response = await execute_trial_harbor(
            trial=trial,
            target=target,
            task_dir=task,
            paths=paths,
            store=store,
            proxy=proxy,
            guardrails=GuardrailConfig(
                task_timeout_sec=30, strict_metering=True, block_container_internet=offline
            ),
            profile_mode=ProfileMode.STOCK,
            thinking_level=None,
            pin_single_model=True,
        )
        assert received == ["/v1/chat/completions"], response.warnings
        assert response.termination_reason == "completed", response.warnings
        assert response.metrics.http_requests == 1 and response.metrics.system_prompt_bytes == 5
        assert response.metrics.total_tokens == 99 and response.metrics.ttft_ms is None
        assert "synthetic-credential" not in json.dumps(store.read_trace_events(run.id, trial.id))
        assert config.read_text() == original
    finally:
        proxy.stop()
        store.close()
        if prepared and image_id(prepared[0]) == prepared[1]:
            await asyncio.to_thread(subprocess.run, ["docker", "image", "rm", prepared[0]], check=True)
