"""The integration never requires a real instance or an authenticated model."""

import json
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from ez_bench.adapters.native import prepare_native
from ez_bench.config import BenchPaths
from ez_bench.execution.targets import select_targets
from ez_bench.ez_code_loader import discover_all_targets, load_ez_code_providers_static, save_yaml_targets
from ez_bench.integrations.ez_code.client import EzCodeClient
from ez_bench.models import ProfileMode, RunCreateRequest, TargetSpec
from ez_bench.proxy import upstream_url
from ez_bench.server import create_app
from ez_bench.telemetry.http import StreamMeter
from ez_bench.telemetry.parser import ParsedHarnessTelemetry
from ez_bench.telemetry.result import merge_metrics


def provider(tmp_path):
    root = tmp_path / "instance"
    root.mkdir()
    profile = root / "isolated"
    (profile / "agent").mkdir(parents=True)
    (profile / "agent/models.json").write_text('{"providers":{"acme":{"models":[{"id":"First model"}]}}}')
    (root / "providers.json").write_text(
        json.dumps(
            [
                {
                    "ID": "p",
                    "Name": "Example",
                    "Protocol": "pi-rpc",
                    "Version": "1.0",
                    "Profile": str(profile),
                    "management": "managed",
                    "Executable": "/bin/true",
                }
            ]
        )
    )
    return root


@pytest.mark.asyncio
async def test_static_live_and_linked(tmp_path, monkeypatch):
    root = provider(tmp_path)
    paths = BenchPaths.resolve()
    static, _ = load_ez_code_providers_static(root)
    assert static[0].profile_dir == str(root / "isolated/agent")
    assert static[0].available_models == ["acme/First model"]
    save_yaml_targets(
        paths.targets_yaml,
        [
            TargetSpec(
                id="user", name="Linked", harness="pi", model="acme/Second model", ez_code_provider_id="p"
            )
        ],
    )
    calls = []

    def mock(req):
        calls.append((req.method, req.url.path))
        if req.url.path == "/api/providers/catalog":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "features": ["usage-ledger"],
                "projects": ["not-public"],
                "sessions": ["not-public"],
                "providers": [
                    {
                        "id": "p",
                        "protocol": "pi-rpc",
                        "name": "P",
                        "version": "1.1",
                        "lifecycle": "running",
                        "catalogState": "ready",
                        "models": ["acme/First model", "acme/Second model"],
                        "defaultModel": "acme/First model",
                        "variants": {"acme/Second model": ["low", "high"]},
                    }
                ],
            },
        )

    monkeypatch.setattr(
        EzCodeClient,
        "_client",
        lambda self: httpx.AsyncClient(transport=httpx.MockTransport(mock), base_url="http://localhost"),
    )
    info = await discover_all_targets(paths, ez_code_root=root, daemon_url="http://localhost")
    assert calls == [("GET", "/api/providers/catalog"), ("GET", "/api/state")]
    assert "not-public" not in str(info)
    linked = next(t for t in info["targets"] if t.id == "user")
    assert linked.linked and linked.provider_version == "1.1"
    assert linked.model == "acme/Second model"
    assert linked.profile_dir == static[0].profile_dir
    selected = select_targets(RunCreateRequest(target_ids=["user"], thinking_level="low"), [linked])
    assert selected[0].config_digest and selected[0].binary_digest
    assert selected[0].thinking_level == "low"
    multi = select_targets(
        RunCreateRequest(target_ids=["user"], model_overrides={"user": linked.available_models}), [linked]
    )
    assert len(multi) == 2 and multi[0].id != multi[1].id
    with pytest.raises(ValueError):
        select_targets(RunCreateRequest(target_ids=["user"], thinking_level="bad"), [linked])
    with pytest.raises(ValueError):
        select_targets(RunCreateRequest(target_ids=["user"], guardrails={"strict_metering": True}), [linked])


def test_usage_only_shows_aggregates(tmp_path, monkeypatch):
    def serve(req):
        assert req.method == "GET" and req.url.path == "/api/usage/summary"
        assert req.url.params["by"] == "model"
        group = {
            "key": "p/m",
            "label": "M",
            "turns": 4,
            "performance": {"avgTtftMs": 150, "estTokPerSec": 2.1},
        }
        return httpx.Response(
            200,
            json={
                "totals": group,
                "buckets": [{"key": "2026-01-01", "groups": [group]}],
                "breakdowns": {"model": [group], "project": [{"label": "hidden"}]},
                "sessions": ["hidden"],
                "coverage": {"sessionsTotal": 2, "private": "hidden"},
            },
        )

    monkeypatch.setattr(
        EzCodeClient,
        "_client",
        lambda self: httpx.AsyncClient(transport=httpx.MockTransport(serve), base_url="http://localhost"),
    )
    with TestClient(create_app(paths=BenchPaths.resolve(), ez_code_root=tmp_path / "empty")) as client:
        data = client.get("/api/ez-code/usage?by=model&days=7").json()
        assert data["groups"][0]["performance"] == {"avgTtftMs": 150, "estTokPerSec": 2.1}
        assert "hidden" not in json.dumps(data)
        assert client.get("/api/ez-code/usage?by=project").status_code == 400


@pytest.mark.parametrize(
    "harness,filename", [("opencode", "opencode.jsonc"), ("pi", "models.json"), ("omp", "models.yml")]
)
def test_stage_only_one_provider(tmp_path: Path, harness: str, filename: str):
    path = tmp_path / filename
    key = "baseURL" if harness == "opencode" else "baseUrl"
    config = {key: "https://example.invalid/v1", "apiKey": "fixture-private-value"}
    data = {
        "providers": {
            "acme": {"settings": config} if harness == "opencode" else config,
            "unrelated": {key: "https://unrelated.invalid"},
        },
        "plugins": ["user-extension"],
    }
    path.write_text(("// comment\n" if harness == "opencode" else "") + json.dumps(data))
    original = path.read_bytes()
    t = TargetSpec(id="t", name="t", harness=harness, model="acme/M", native_config=str(path))
    native = prepare_native(t, ProfileMode.STOCK)
    assert native.api_key == "fixture-private-value" and native.upstream == config[key]
    staged = native.render("http://host.docker.internal:1888/t/fixture")
    assert "private-value" not in staged and "unrelated" not in staged and "user-extension" not in staged
    assert "host.docker.internal" in staged and path.read_bytes() == original
    user = yaml.safe_load(
        prepare_native(t, ProfileMode.USER).render("http://host.docker.internal:1888/t/test")
    )
    assert user["providers"]["unrelated"] == data["providers"]["unrelated"]
    assert path.read_bytes() == original


def test_sse_ignores_empty_headers_and_preserves_usage_at_end():
    meter = StreamMeter()
    meter.feed(b': keepalive\n\ndata: {"choices":[{"delta":{"role":"assistant"}}]}\n', 1.0)
    assert meter.first_byte_at == 1 and meter.first_token_at is None
    meter.feed(b'data: {"choices":[{"delta":{"content":"', 1.2)
    meter.feed(b'hi"}}]}\n', 2.0)
    for _ in range(2048):
        meter.feed(b":" + b"x" * 1024 + b"\n", 3.0)
    meter.feed(
        b'data: {"usage":{"completion_tokens":14,"prompt_tokens":98,"prompt_tokens_details":{"cached_tokens":40}}}',
        4,
    )
    meter.finish(4)
    assert meter.first_token_at == 2.0 and meter.usage.output == 14 and meter.usage.read == 40
    assert (
        upstream_url("https://local.test/r/v1", "v1/chat/completions", "x=y")
        == "https://local.test/r/v1/chat/completions?x=y"
    )
    summary = {
        "input_tokens": 98,
        "output_tokens": 14,
        "cached_tokens": 40,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
        "usage_samples": 1,
        "successful_requests": 1,
        "http_requests": 1,
    }
    result = merge_metrics(ParsedHarnessTelemetry(input_tokens=200, usage_samples=1), {}, 10, summary)
    assert result.total_tokens == 112 and result.input_tokens == 58 and result.usage_source == "proxy"
    partial = merge_metrics(ParsedHarnessTelemetry(input_tokens=200, usage_samples=2), {}, 10, summary)
    assert partial.total_tokens == 200 and partial.usage_source == "harness_json"


def test_standalone_mode(tmp_path):
    with TestClient(create_app(paths=BenchPaths.resolve(), ez_code_root=tmp_path / "missing")) as client:
        assert client.get("/api/ez-code/status").json()["transport"] == "standalone"
        assert client.get("/api/ez-code/providers").json()["providers"] == []
        assert client.get("/api/ez-code/usage").status_code == 400


def test_env_rewrite_keeps_snapshot_identity(tmp_path):
    t = TargetSpec(
        id="local",
        name="Local",
        harness="pi",
        model="provider/model",
        base_url="http://localhost:8701/v1",
        api_key_env="MODEL_API_KEY",
    )
    planned = prepare_native(t, ProfileMode.STOCK)
    staged = prepare_native(t, ProfileMode.STOCK, {"MODEL_API_KEY": "synthetic-credential"})
    assert planned.digest == staged.digest
    assert "synthetic-credential" not in staged.render("http://localhost:1234/t/x")


@pytest.mark.parametrize("mode", ["off", "auto"])
def test_independent_execution_never_discovers_instance(tmp_path, monkeypatch, mode):
    from typer.testing import CliRunner

    from ez_bench.cli import app as cli
    from ez_bench.config import resolve_ez_code_daemon_url, resolve_ez_code_instance_root

    paths = BenchPaths.resolve()
    root = provider(tmp_path)
    monkeypatch.setenv("EZ_BENCH_EZ_CODE", mode)
    monkeypatch.setenv("EZ_CODE_DAEMON_URL", "http://ignored.invalid")
    monkeypatch.setenv("EZ_CODE_INSTANCE_ROOT", str(root))
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "pi").symlink_to("/bin/true")
    monkeypatch.setenv("PATH", str(fake) + ":/usr/bin:/bin")
    save_yaml_targets(
        paths.targets_yaml,
        [
            TargetSpec(id="linked", name="Linked", harness="pi", model="demo/model", ez_code_provider_id="p"),
            TargetSpec(
                id="only", name="Standalone", harness="pi", model="demo/model", executable="/bin/true"
            ),
        ],
    )

    def unexpected(*args, **kwargs):
        pytest.fail("instance access in independent mode")

    monkeypatch.setattr(EzCodeClient, "_client", unexpected)
    monkeypatch.setattr("ez_bench.ez_code_loader.load_ez_code_daemon_live", unexpected)
    monkeypatch.setattr("ez_bench.ez_code_loader.load_ez_code_providers_static", unexpected)
    if mode == "off":
        original = Path.stat

        def guarded(path, *args, **kwargs):
            if root == path or root in path.parents:
                unexpected()
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", guarded)
        assert resolve_ez_code_daemon_url("http://ignored.invalid") is None
        assert resolve_ez_code_instance_root(root) is None
        assert load_ez_code_providers_static(root) == ([], None)
    with TestClient(
        create_app(paths=paths, ez_code_root=root, daemon_url="http://ignored.invalid")
    ) as client:
        query = "?independent=true" if mode == "auto" else ""
        data = client.get("/api/targets" + query).json()
        targets = {t["id"]: t for t in data["targets"]}
        assert set(targets) == {"only", "linked", "local:pi"}
        assert targets["linked"]["catalog_state"] == "unavailable" and not targets["linked"]["executable"]
        assert targets["only"]["binary_exists"] and targets["local:pi"]["binary_exists"]
        body = {"target_ids": ["only"], "execution_mode": "mock"}
        assert client.post("/api/runs/preview", json=body).json()["ready"]
        assert client.post("/api/runs?autostart=false", json=body).status_code == 200
        assert client.post("/api/runs/preview", json={"target_ids": ["only"]}).json()["ready"]
        runner = CliRunner()
        args = ["targets", "list", "--json"] + (["--independent"] if mode == "auto" else [])
        assert len(json.loads(runner.invoke(cli, args).stdout)["targets"]) == 3
        for tail in (["--dry-run"], []):
            result = runner.invoke(cli, ["run", "-t", "only", "--mode", "mock", *tail])
            assert result.exit_code == 0, result.stdout
        if mode == "off":
            assert client.get("/api/ez-code/status").json()["transport"] == "disabled"
            assert client.get("/api/ez-code/providers").json()["providers"] == []
            assert client.get("/api/ez-code/usage").status_code == 400
            assert runner.invoke(cli, ["ez-code", "usage"]).exit_code != 0
            for target in ("linked", "ezcode:p"):
                assert client.post("/api/runs/preview", json={"target_ids": [target]}).status_code == 400
