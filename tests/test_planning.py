"""All launch surfaces share selection, budgets and offline checks."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from ez_bench.artifacts.bundle import export_offline_bundle, import_offline_bundle
from ez_bench.artifacts.workspace import SNAPSHOT, workspace_diff
from ez_bench.catalog import discover_cached_tasks
from ez_bench.cli import app
from ez_bench.config import BenchPaths
from ez_bench.execution.policy import describe_task, effective_timeout, offline_constraints
from ez_bench.models import GuardrailConfig, RunRecord
from ez_bench.server import create_app


def test_time_policies_large_and_legacy(tmp_path):
    (tmp_path / "task.toml").write_text("[agent]\ntimeout_sec = 12000\n[verifier]\ntimeout_sec=45\n")
    task = describe_task("terminal-bench", "slow", tmp_path, GuardrailConfig())
    assert task["effective_timeout_sec"] == 12000 and task["verifier_timeout_sec"] == 45
    assert effective_timeout(750, GuardrailConfig(timeout_policy="multiplier", timeout_multiplier=1.3)) == 975
    assert effective_timeout(180, GuardrailConfig(timeout_policy="hard_cap", task_timeout_sec=600)) == 180
    assert effective_timeout(1200, GuardrailConfig(task_timeout_sec=600)) == 600
    old = RunRecord.model_validate(
        {
            "id": "v1",
            "name": "old",
            "preset": "sanity",
            "benchmarks": ["ez-sanity"],
            "target_ids": ["t"],
            "guardrails": {"task_timeout_sec": 600, "block_container_internet": True},
        }
    )
    assert not old.guardrails.block_container_internet and old.guardrails.task_timeout_sec == 600


def test_api_preview_and_cli_dry_run_match_without_launch():
    paths = BenchPaths.resolve()
    with TestClient(create_app(paths=paths)) as client:
        client.post(
            "/api/targets", json={"id": "local-test", "name": "Test", "harness": "pi", "model": "local/m"}
        )
        task = discover_cached_tasks(paths, "ez-sanity")[1]
        body = {
            "preset": "custom",
            "execution_mode": "mock",
            "benchmarks": ["ez-sanity"],
            "target_ids": ["local-test"],
            "task_ids": [task.name],
            "max_tasks_per_benchmark": 1,
            "guardrails": {"timeout_policy": "multiplier", "timeout_multiplier": 1.5},
        }
        preview = client.post("/api/runs/preview", json=body).json()
        assert preview["tasks"][0]["effective_timeout_sec"] == 270
        result = CliRunner().invoke(
            app,
            [
                "run",
                "--mode",
                "mock",
                "--target",
                "local-test",
                "--preset",
                "custom",
                "--benchmark",
                "ez-sanity",
                "--task-id",
                task.name,
                "--max-tasks",
                "1",
                "--timeout-policy",
                "multiplier",
                "--timeout-multiplier",
                "1.5",
                "--dry-run",
            ],
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == preview
        assert client.get("/api/runs").json()["runs"] == []
        run = client.post("/api/runs?autostart=false", json=body).json()["run"]
        assert run["total_trials"] == preview["total_trials"] == 1
        trial = client.get(f"/api/runs/{run['id']}/trials").json()["trials"][0]
        assert (
            trial["effective_timeout_sec"] == 270
            and trial["task_checksum"] == preview["tasks"][0]["task_checksum"]
        )
        assert client.delete(f"/api/runs/{run['id']}").status_code == 409
        assert client.post("/api/runs/preview", json={**body, "task_ids": ["absent"]}).status_code == 400


def test_offline_check_and_bundle_integrity(tmp_path):
    paths = BenchPaths.resolve()
    t = discover_cached_tasks(paths, "ez-sanity")[0]
    bundle = tmp_path / "subset.tar.gz"
    result = export_offline_bundle(bundle, paths, benchmarks=["ez-sanity"], task_ids=[t.name])
    assert result["manifest"]["benchmarks"] == {"ez-sanity": [t.name]}
    assert result["manifest"]["files"] and result["manifest"]["version"] == 2
    target = BenchPaths.resolve(tmp_path / "destination", tmp_path / "other")
    with pytest.raises(ValueError, match="SHA-256"):
        import_offline_bundle(bundle, target, "0" * 64)
    assert not target.cache_dir.exists()
    import_offline_bundle(bundle, target, result["sha256"])
    assert (target.cache_dir / "datasets" / "ez-sanity" / t.name / "instruction.md").exists()
    (t / "tests/test.sh").write_text("pip install pytest\n")
    assert offline_constraints(t)


@pytest.mark.parametrize("git", [False, True])
def test_workspace_diff_includes_untracked_deleted_binary_and_skips_profiles(tmp_path: Path, git):
    root = tmp_path / "work"
    root.mkdir()
    if git:
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "code.txt").write_text("old\n")
    (root / "removed").write_text("removed\n")

    def capture(label):
        with (tmp_path / f"ez-{label}.snapshot").open("wb") as stream:
            subprocess.run(["bash", "-c", SNAPSHOT], cwd=root, stdout=stream, check=True)

    capture("before")
    (root / "code.txt").write_text("new\n")
    (root / "added file.txt").write_text("content\n")
    (root / "removed").unlink()
    (root / "auth.json").write_text("secret-value")
    (root / "binary").write_bytes(b"\0data")
    capture("after")
    output, status = workspace_diff(tmp_path)
    assert status == ("git" if git else "workspace")
    assert "+new" in output and "-old" in output and "deleted file" in output
    assert "added file.txt" in output and "Binary or large file" in output
    assert "secret-value" not in output and "auth.json" not in output


def test_adapter_template_preview_status_and_private_extra_args(monkeypatch):
    import ez_bench.adapters.harness as adapter
    from ez_bench.ez_code_loader import save_yaml_targets
    from ez_bench.models import TargetSpec

    paths = BenchPaths.resolve()
    target = TargetSpec(
        id="pin",
        name="Example",
        model="lab/fixture",
        harness="omp",
        executable="/bin/true",
        extra_args=["--arbitrary", "private-arg", "/private/file"],
        thinking_level="high",
    )
    save_yaml_targets(paths.targets_yaml, [target])
    body = {"target_ids": ["pin"], "max_tasks_per_benchmark": 1}
    server = create_app(paths=paths)
    with TestClient(server) as client:

        def preview():
            return client.post("/api/runs/preview", json=body).json()

        plan = preview()
        snap = plan["targets"][0]["adapter_snapshot"]
        assert snap["has_extra_args"] and snap["profile"] == "stock"
        assert all(
            arg in snap["options"]
            for arg in (
                "--offline",
                "--smol",
                "--slow",
                "--plan",
                "--no-judge",
                "--no-spotlight",
                "--no-prewalk",
            )
        )
        assert all(
            value not in str(snap) for value in ("private", "--arbitrary", "/", "fixture", "/bin", "high")
        )
        run = client.post("/api/runs?autostart=false", json=body).json()["run"]
        assert run["targets_snapshot"][0]["adapter_snapshot"] == snap
        assert server.state.store.get_run(run["id"]).targets_snapshot[0].extra_args == target.extra_args
        status = CliRunner().invoke(app, ["status", "--run-id", run["id"]])
        assert json.loads(status.stdout) == client.get("/api/runs/" + run["id"]).json()["run"]
        assert "private-arg" not in status.stdout and "private-arg" not in str(plan)
        doc = client.get("/api/runs/" + run["id"] + "/report.html").text
        assert "--smol" in doc and "private-arg" not in doc
        monkeypatch.setattr(adapter, "ADAPTER_VERSION", snap["version"] + 1)
        next_plan = preview()
        assert next_plan["preview_digest"] != plan["preview_digest"]
        assert any("어댑터 버전" in w for w in next_plan["warnings"])
        assert (
            client.post(
                "/api/runs?autostart=false", json={**body, "preview_digest": plan["preview_digest"]}
            ).status_code
            == 400
        )
