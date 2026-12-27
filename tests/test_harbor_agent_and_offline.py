"""Unit tests for EzBenchOfflineAgent, offline Unix socket relay, and air-gap bundle validation."""

from __future__ import annotations

import asyncio
import json
import os
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from harbor.models.agent.context import AgentContext

from ez_bench.adapters.harbor_agent import (
    CONTAINER_CERT_PATH,
    CONTAINER_PROMPT_FILE,
    EzBenchOfflineAgent,
)
from ez_bench.artifacts.bundle import (
    check_task,
    export_offline_bundle,
    import_offline_bundle,
    preflight,
)
from ez_bench.catalog import ensure_builtin_sanity_tasks
from ez_bench.config import BenchPaths
from ez_bench.execution.offline import docker_context, with_relay
from ez_bench.models import HarnessKind, ProfileMode, TargetSpec


@dataclass
class _ExecResult:
    return_code: int = 0
    stdout: str = ""
    stderr: str = ""


class _FakeEnvironment:
    default_user = "agent"

    def __init__(self, *, musl: bool = False, preinstalled: bool = False) -> None:
        self.musl = musl
        self.preinstalled = preinstalled
        self.commands: list[str] = []
        self.uploads: list[tuple[str, str]] = []

    async def exec(self, command: str, user: str | None = None, env=None, cwd=None, timeout_sec=None):
        self.commands.append(command)
        if "ldd --version" in command:
            return _ExecResult(0, "musl libc (x86_64)" if self.musl else "ldd (GNU libc) 2.39")
        if command.startswith("test -x"):
            return _ExecResult(0 if self.preinstalled else 1)
        return _ExecResult(0, "")

    async def upload_file(self, source: Path, dest: str) -> None:
        self.uploads.append((source.name, dest))


@pytest.mark.asyncio
async def test_offline_agent_install_stage_run_and_post_run(tmp_path: Path) -> None:
    fake_bin = tmp_path / "opencode"
    fake_bin.write_bytes(b"\x7fELF-mock-binary")
    fake_ca = tmp_path / "corp.crt"
    fake_ca.write_text("-----BEGIN CERTIFICATE-----\nMOCK\n-----END CERTIFICATE-----\n", encoding="utf-8")

    profile = tmp_path / "profile"
    cfg_dir = profile / "config" / "opencode"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "opencode.json").write_text(
        json.dumps({"providers": {"lab": {"settings": {"baseURL": "https://api.example/v1"}}}}),
        encoding="utf-8",
    )
    (cfg_dir / "AGENTS.md").write_text("# rules\n", encoding="utf-8")
    data_dir = profile / "data" / "opencode"
    data_dir.mkdir(parents=True)
    (data_dir / "auth.json").write_text(json.dumps({"lab": {"key": "mock-secret-val"}}), encoding="utf-8")

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    agent = EzBenchOfflineAgent(
        logs_dir=logs_dir,
        model_name="lab/model-1",
        harness="opencode",
        host_binary_path=str(fake_bin),
        profile_mode="user",
        proxy_base_url="http://host.docker.internal:9999/t/tr1/key",
        corp_ca_path=str(fake_ca),
        user_profile_dir=str(profile),
    )
    agent.target = TargetSpec(
        id="t1",
        name="T1",
        harness=HarnessKind.OPENCODE,
        model="lab/model-1",
        executable=str(fake_bin),
        profile_dir=str(profile),
        profile_mode=ProfileMode.USER,
    )
    agent.use_relay = True

    env = _FakeEnvironment(musl=True)
    await agent.install(env)
    assert "musl" in agent._libc_warning
    assert any(dest == CONTAINER_CERT_PATH for _, dest in env.uploads)
    assert any(dest.endswith("config/opencode/opencode.json") for _, dest in env.uploads)
    assert any(dest.endswith("config/opencode/AGENTS.md") for _, dest in env.uploads)
    assert any(dest.endswith("data/opencode/auth.json") for _, dest in env.uploads)
    assert agent.name() == "ez-bench-offline"
    assert "--version" in agent.get_version_command()

    ctx = AgentContext()
    await agent.run("Fix the bug", env, ctx)
    assert any(dest == CONTAINER_PROMPT_FILE for _, dest in env.uploads)
    assert any("relay.ready" in cmd for cmd in env.commands)

    # Verify populate_context_post_run extracts tokens and metadata
    (logs_dir / "ez-bench-stream.jsonl").write_text(
        json.dumps({"part": {"type": "step-start", "id": "s1"}})
        + "\n"
        + json.dumps(
            {
                "part": {
                    "type": "step-finish",
                    "cost": 0.02,
                    "tokens": {"input": 100, "output": 40, "cache": {"read": 20}},
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    agent.populate_context_post_run(ctx)
    assert ctx.n_input_tokens == 120
    assert ctx.n_cache_tokens == 20
    assert ctx.n_output_tokens == 40
    assert ctx.metadata["ez_bench"]["turns"] == 1
    assert "musl" in ctx.metadata["ez_bench"]["libc_warning"]


@pytest.mark.asyncio
async def test_offline_agent_missing_binary_raises(tmp_path: Path) -> None:
    agent = EzBenchOfflineAgent(logs_dir=tmp_path, harness="pi", host_binary_path=str(tmp_path / "missing"))
    with pytest.raises(RuntimeError, match="not found"):
        await agent.install(_FakeEnvironment())


@pytest.mark.asyncio
@pytest.mark.parametrize("folder", ["offline", "긴경로" * 20], ids=["usual", "long-utf8"])
async def test_offline_docker_context_and_unix_relay(tmp_path: Path, monkeypatch, folder) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    task_dir = ensure_builtin_sanity_tasks(paths)[0]

    # Online docker context writes extra_hosts overlay
    online_tmp = tmp_path / "online"
    online_tmp.mkdir()
    async with docker_context(
        task_dir, online_tmp, offline=False, url="http://host.docker.internal:8000/t/x"
    ) as (run_task, overlay, local_url):
        assert run_task == task_dir
        assert "host.docker.internal" in overlay.read_text()
        assert local_url == "http://host.docker.internal:8000/t/x"

    # Offline docker context creates Unix socket relay bridging to a local TCP echo server
    async def handle_echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        data = await reader.read(1024)
        writer.write(b"ECHO:" + data)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle_echo, "127.0.0.1", 0)
    tcp_port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(
        "ez_bench.execution.offline.check_task",
        lambda _task: {
            "ready": True,
            "image": "ez-bench-cache/task:demo",
            "image_digest": "sha256:demo",
            "reasons": [],
        },
    )
    offline_tmp = tmp_path / folder
    offline_tmp.mkdir()
    try:
        async with docker_context(
            task_dir,
            offline_tmp,
            offline=True,
            url=f"http://127.0.0.1:{tcp_port}/t/demo/key",
            expected_image="sha256:demo",
        ) as (run_task, overlay, local_url):
            assert local_url == "http://127.0.0.1:19171/t/demo/key"
            assert "network_mode: none" in overlay.read_text()
            assert "no-network" in (run_task / "task.toml").read_text()
            (volume,) = yaml.safe_load(overlay.read_text())["services"]["main"]["volumes"]
            mount = Path(volume.removesuffix(":/opt/ez-model:ro"))
            expected = offline_tmp / "model"
            sock_path = mount / "bridge.sock"
            assert sock_path.is_socket() and len(os.fsencode(sock_path)) < 108
            if len(os.fsencode(expected / "bridge.sock")) >= 108:
                assert mount != expected and mount.parent.stat().st_mode & 0o077 == 0
            else:
                assert mount == expected
            reader, writer = await asyncio.open_unix_connection(str(sock_path))
            writer.write(b"ping")
            await writer.drain()
            reply = await reader.read(1024)
            writer.close()
            assert reply == b"ECHO:ping"
        if mount != expected:
            assert not mount.parent.exists()
    finally:
        server.close()
        await server.wait_closed()

    wrapped = with_relay("echo hello")
    assert "TCP_NODELAY" in wrapped and "echo hello" in wrapped


def test_bundle_validation_and_preflight_edge_cases(tmp_path: Path, monkeypatch) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    ensure_builtin_sanity_tasks(paths)

    monkeypatch.setattr("ez_bench.artifacts.bundle.image_id", lambda _ref: None)
    chk = check_task(paths.cache_dir / "datasets" / "ez-sanity" / "sanity-01-fix-parser")
    assert not chk["ready"] and chk["reasons"]

    pf = preflight(
        paths, ["ez-sanity"], task_ids=["sanity-01-fix-parser", "missing-task"], verify_runtime=False
    )
    assert not pf["ready"]
    assert any(r["task_id"] == "missing-task" for r in pf["tasks"])

    # Export and test SHA mismatch rejection
    bundle = tmp_path / "b.tar.gz"
    exp = export_offline_bundle(bundle, paths, benchmarks=["ez-sanity"])
    with pytest.raises(ValueError, match="SHA-256"):
        import_offline_bundle(bundle, paths, expected_sha256="0" * 64)

    # Path traversal archive must be rejected
    bad_tar = tmp_path / "bad.tar.gz"
    with tarfile.open(bad_tar, "w:gz") as tar:
        info = tarfile.TarInfo("../escape.txt")
        info.size = 0
        tar.addfile(info)
    with pytest.raises(ValueError, match="Invalid bundle file"):
        import_offline_bundle(bad_tar, paths)

    # Valid import into clean destination succeeds with matching sha256
    dst = BenchPaths.resolve(data_dir=tmp_path / "dst_data", config_dir=tmp_path / "dst_cfg")
    imp = import_offline_bundle(bundle, dst, expected_sha256=exp["sha256"])
    assert not imp["loaded_images"]
    assert len(imp["manifest"]["tasks"]) == 3
