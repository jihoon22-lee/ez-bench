"""Offline harness preparation and cancellation checks with an in-memory Harbor trial."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from ez_bench import runner
from ez_bench.catalog import discover_cached_tasks
from ez_bench.config import BenchPaths
from ez_bench.models import ExecutionMode, GuardrailConfig, ProfileMode, RunRecord, TargetSpec, TrialRecord
from ez_bench.proxy import MeteringProxyServer
from ez_bench.storage import BenchStore


@pytest.fixture
def local_inputs(monkeypatch):
    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    target = TargetSpec(
        id="mock",
        name="Mock",
        model="fixture/test",
        harness="opencode",
        base_url="http://mock.invalid/v1",
        api_key_env="FIXTURE_API_KEY",
        rpm_limit=10,
        tpm_limit=1500,
        allow_env=["OFFLINE_FIXTURE"],
    )
    monkeypatch.setenv("FIXTURE_API_KEY", "only-for-local-tests")
    monkeypatch.setenv("OFFLINE_FIXTURE", "metadata")
    store.create_run(
        RunRecord(
            id="run",
            name="Fixture",
            preset="sanity",
            benchmarks=["ez-sanity"],
            target_ids=["mock"],
            targets_snapshot=[target],
        )
    )
    task = discover_cached_tasks(paths, "ez-sanity")[0]
    t = TrialRecord(
        id="sample",
        run_id="run",
        target_id="mock",
        benchmark_id="ez-sanity",
        task_id=task.name,
        harness=target.harness,
        model=target.model,
    )
    store.upsert_trial(t)
    proxy = MeteringProxyServer()
    try:
        yield dict(
            target=target,
            trial=t,
            task_dir=task,
            paths=paths,
            store=store,
            guardrails=GuardrailConfig(strict_metering=True),
            proxy=proxy,
            profile_mode=ProfileMode.STOCK,
            thinking_level="high",
            pin_single_model=True,
            execution_mode=ExecutionMode.HARBOR_OFFLINE,
        )
    finally:
        proxy.stop()
        store.close()


@pytest.mark.parametrize(
    "issue", ["task_dir", "binary_digest", "task_checksum", "config_digest", "offline_image", "missing_proxy"]
)
async def test_changed_inputs_never_launch(local_inputs, monkeypatch, issue):
    args = local_inputs
    t = args["trial"]

    def reject(*a, **kw):
        pytest.fail("must fail before Harbor launches")

    monkeypatch.setattr(runner.Trial, "create", reject)
    if issue == "task_dir":
        args[issue] = None
    elif issue == "offline_image":
        import ez_bench.artifacts.bundle as bundle

        monkeypatch.setattr(bundle, "check_task", lambda _: {"ready": True, "image_digest": "changed"})
        args["guardrails"].block_container_internet = True
        t.image_digest = "missing"
    elif issue == "task_checksum":
        t.task_checksum = "changed"
    elif issue == "missing_proxy":
        args["proxy"] = None
    else:
        setattr(args["target"], issue, "changed")
    final = await runner.execute_trial(**args)
    assert final.status == "infra_error" and final.failure_category == "infra_container"
    if issue != "task_dir":
        assert final.termination_reason == "configuration_error"
    assert final.failure_reason and args["store"].attempts(t.id) == [final]


@pytest.mark.parametrize("outcome", ["ok", "cancel", "exception"])
async def test_harbor_staging_evidence_and_proxy_cleanup(monkeypatch, local_inputs, outcome):
    hooks = {}
    args = local_inputs
    t = args["trial"]
    proxy = args["proxy"]

    async def observe(row, name):
        assert name == "sample-a1"
        row.cpu_limit = 1.5
        row.observed_image = "docker-fixture"

    async def create(config):
        assert "only-for-local-tests" not in str(config)
        agent = SimpleNamespace()

        async def run():
            assert agent.allow_env_values == {"OFFLINE_FIXTURE": "metadata"}
            assert agent.native.api_key == "only-for-local-tests"
            route = proxy._routes[t.id]
            assert (route.rpm_limit, route.tpm_limit) == (10, 1500)
            assert (
                route.pin_single_model
                and route.inject_headers["Authorization"] == "Bearer only-for-local-tests"
            )
            assert agent.proxy_base_url.startswith("http://host.docker.internal:")
            for phase, fn in hooks.items():
                await fn(SimpleNamespace(event=phase, timestamp=datetime.now(UTC)))
            if outcome == "cancel":
                raise asyncio.CancelledError
            if outcome == "exception":
                raise RuntimeError("fixture only-for-local-tests")
            dest = config.trials_dir / config.trial_name / "agent"
            dest.mkdir(parents=True)
            (dest / "ez-bench-stream.jsonl").write_text(json.dumps({"part": {"type": "step-start"}}) + "\n")
            (dest / "ez-bench.diff").write_text("context only-for-local-tests")
            return SimpleNamespace(
                model_dump=lambda **_: {
                    "agent_info": {"version": "1.2.3"},
                    "verifier_result": {"rewards": {"reward": 1}},
                }
            )

        return SimpleNamespace(agent=agent, add_hook=hooks.__setitem__, run=run)

    monkeypatch.setattr(runner, "observe_container", observe)
    monkeypatch.setattr(runner.Trial, "create", create)
    if outcome == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await runner.execute_trial(**args)
        assert args["store"].get_trial(t.id).status == "cancelled"
    else:
        final = await runner.execute_trial(**args)
        assert (final.status == "passed") == (outcome == "ok")
        if outcome == "ok":
            assert final.harness_version == "1.2.3" and final.diff_excerpt.endswith("[REDACTED]")
            assert final.telemetry_status != "complete"
    assert len(hooks) == 4 and t.cpu_limit == 1.5
    assert not proxy._routes and not proxy._stats
    saved = args["store"].attempts(t.id)
    assert len(saved) == 1 and "only-for-local-tests" not in saved[0].model_dump_json()
    path = args["paths"].trials_dir / "run" / "sample" / "attempt-1"
    assert (path / "result.json").is_file()
    for file in path.iterdir():
        assert "only-for-local-tests" not in file.read_text()


def test_dataset_prefetch_uses_pinned_id_and_cleans_errors(monkeypatch, tmp_path):
    paths = BenchPaths.resolve()
    calls = []

    def download(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=1, stderr="Bearer synthetic-secret-for-test")

    monkeypatch.setattr(runner.shutil, "which", lambda _: str(tmp_path / "harbor"))
    monkeypatch.setattr(runner.subprocess, "run", download)
    result = runner.prefetch_benchmark("terminal-bench", paths)
    assert calls[0][1:4] == ["datasets", "download", "terminal-bench@2.0"]
    assert "synthetic-secret-for-test" not in result["stderr_tail"]
    assert result["returncode"] == 1 and result["cached_tasks"] == 0
    with pytest.raises(ValueError):
        runner.prefetch_benchmark("not-registered", paths)
