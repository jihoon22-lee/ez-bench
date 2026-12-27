"""Exercise public local commands in a fresh workspace with no real executables."""

import json

import httpx
import pytest
from typer.testing import CliRunner

from ez_bench.cli import app
from ez_bench.config import BenchPaths
from ez_bench.ez_code_loader import load_yaml_targets


@pytest.fixture
def invoke(monkeypatch, tmp_path):
    monkeypatch.setenv("EZ_BENCH_EZ_CODE", "off")
    monkeypatch.setenv("PATH", str(tmp_path))
    runner = CliRunner()

    def run(*args, success=True):
        result = runner.invoke(app, args, color=False)
        assert (result.exit_code == 0) is success, (args, result.output, result.exception)
        if not success:
            assert isinstance(result.exception, SystemExit)
        return result.output

    return run


def add_target(invoke):
    invoke(
        "targets",
        "add",
        "--id",
        "fixture",
        "--harness",
        "pi",
        "--name",
        "Fixture",
        "--model",
        "demo/solo",
        "--tpm-limit",
        "12500",
        "--rpm-limit",
        "120000",
    )


def test_cli_catalog_targets_and_planning(invoke):
    add_target(invoke)
    (target,) = load_yaml_targets(BenchPaths.resolve().targets_yaml)
    assert (target.id, target.tpm_limit, target.rpm_limit) == ("fixture", 12500, 120000)
    assert "fixture" in invoke("targets", "list", "--independent")
    assert json.loads(invoke("targets", "list", "--json"))["targets"][0]["model"] == "demo/solo"
    assert "ez-sanity" in invoke("benchmarks", "list")
    assert len(json.loads(invoke("benchmarks", "tasks", "ez-sanity"))) == 3
    assert "precision" in invoke("presets")
    assert json.loads(invoke("prefetch", "ez-sanity"))["cached_tasks"] == 3
    args = ["run", "-t", "fixture", "--mode", "mock", "--dry-run"]
    preview = json.loads(
        invoke(
            *args,
            "--model",
            "fixture=demo/first",
            "--model",
            "fixture=demo/second",
            "--target-thinking",
            "fixture=low",
            "--target-thinking",
            "fixture=high",
            "--seed",
            "11",
        )
    )
    assert preview["total_trials"] == 12
    assert json.loads(invoke("status", "--json"))["total"] == 0
    invoke(*args, "--model", "wrong", success=False)
    invoke(*args, "--target-thinking", "other=high", success=False)
    invoke("benchmarks", "tasks", "not-registered", success=False)
    invoke("targets", "delete", "fixture")
    assert not load_yaml_targets(BenchPaths.resolve().targets_yaml)
    invoke("targets", "delete", "fixture", success=False)


def test_cli_record_replay_and_compare(tmp_path, invoke):
    add_target(invoke)
    invoke("run", "-t", "fixture", "--mode", "mock", "--name", "before", "--seed", "8")
    original = json.loads(invoke("status", "--json"))["runs"][0]
    rid = original["id"]
    assert rid in invoke("status")
    assert json.loads(invoke("status", "--run-id", rid))["status"] == "completed"
    assert len(json.loads(invoke("trials", rid))) == 3
    page = json.loads(invoke("trials", rid, "--limit", "1", "--offset", "1", "--sort", "duration"))
    assert page["total"] == 3
    trial = page["trials"][0]
    assert json.loads(invoke("trace", trial["id"], "--attempt", "1", "--limit", "1"))["attempts"] == [1]
    invoke("trace", trial["id"], "--attempt", "2", success=False)
    assert json.loads(invoke("events", rid))
    assert json.loads(invoke("manifest", rid))["seed"] == 8
    assert json.loads(invoke("matrix", rid))["overall_by_target"]
    assert rid in invoke("retry", rid, "--infra-only")
    invoke("rename", rid, "edited")
    invoke("annotate", rid, "--tag", "alpha", "--notes", "quick", "--favorite", "--baseline")
    assert json.loads(invoke("status", "--favorite", "--baseline", "--json"))["total"] == 1
    invoke("templates", "save", "weekly", rid)
    assert json.loads(invoke("templates", "list")) == ["weekly"]
    assert json.loads(invoke("templates", "show", "weekly"))["source_run_id"] == rid
    invoke("rerun", "--template", "weekly", "-t", "fixture", "--model", "demo/solo", "--repeats", "1")
    after = json.loads(invoke("status", "--json"))["runs"][0]
    assert after["id"] != rid and after["source_run_id"] == rid
    report = tmp_path / "report.html"
    invoke("report", rid, "-o", str(report))
    assert "edited" in report.read_text()
    comparison = json.loads(invoke("compare", rid, after["id"], "--require-complete"))
    assert len(comparison["points"]) == 2
    invoke("report", rid, "--compare", after["id"], "--require-complete", "-o", str(report))
    assert "<html" in report.read_text()
    invoke("templates", "delete", "weekly")
    invoke("templates", "show", "weekly", success=False)
    invoke("delete", after["id"], "--yes")
    assert json.loads(invoke("status", "--json"))["total"] == 1


def test_cli_remote_requests_are_explicit_and_have_clean_failures(invoke, monkeypatch):
    import ez_bench.cli as cli

    seen = []

    def respond(req):
        seen.append((req.method, req.url.path, req.url.query))
        return httpx.Response(200, json={"ok": True, "ready": True})

    factory = httpx.Client

    def remote(**kwargs):
        assert not kwargs["trust_env"]
        return factory(**kwargs, transport=httpx.MockTransport(respond))

    def get(url, **kwargs):
        with remote(timeout=kwargs["timeout"], trust_env=kwargs["trust_env"]) as client:
            return client.get(url)

    monkeypatch.setattr(cli.httpx, "Client", remote)
    monkeypatch.setattr(cli.httpx, "get", get)
    server = ["--server", "http://fixture.invalid"]
    for cmd in ["pause", "resume", "cancel", "progress", "retry"]:
        assert json.loads(invoke(cmd, "example", *server))["ok"]
    assert seen[-1] == ("POST", "/api/runs/example/retry", b"infra_only=true")
    assert json.loads(invoke("run", "-t", "fixture", "--mode", "mock", "--dry-run", *server))["ready"]
    assert seen[-1][1] == "/api/runs/preview"

    def fail(*a, **k):
        raise httpx.ConnectError("private info")

    monkeypatch.setattr(cli.httpx, "get", fail)
    for cmd in ("progress", "rerun"):
        assert "private info" not in invoke(cmd, "example", *server, success=False)
