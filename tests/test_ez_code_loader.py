"""Tests for hybrid ez-code providers.json static loader and targets.yaml override."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ez_bench.config import BenchPaths
from ez_bench.ez_code_loader import (
    discover_all_targets,
    load_ez_code_providers_static,
    save_yaml_targets,
)
from ez_bench.models import HarnessKind, TargetSpec


@pytest.mark.asyncio
async def test_ez_code_static_import_and_yaml_override(tmp_path: Path) -> None:
    ez_root = tmp_path / "ez-code-instance"
    ez_root.mkdir()
    fake_bin = tmp_path / "fake-omp"
    fake_bin.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    providers = [
        {
            "ID": "oc-main",
            "Name": "OpenCode Main",
            "Protocol": "v2",
            "Executable": str(fake_bin),
            "Profile": str(tmp_path / "p1"),
            "env": {"HOME": "/tmp/$USER/oc"},
            "allowEnv": ["PICS_API_KEY"],
        },
        {
            "ID": "pi-main",
            "Name": "Pi Main",
            "Protocol": "pi-rpc",
            "Executable": str(fake_bin),
        },
        {
            "ID": "omp-main",
            "Name": "OMP Main",
            "Protocol": "omp-acp",
            "Executable": str(fake_bin),
        },
    ]
    (ez_root / "providers.json").write_text(json.dumps(providers), encoding="utf-8")

    imported, detected = load_ez_code_providers_static(ez_root, probe_models=False)
    assert detected == ez_root.resolve()
    assert len(imported) == 3
    by_id = {t.id: t for t in imported}
    assert by_id["ezcode:oc-main"].harness == HarnessKind.OPENCODE
    assert by_id["ezcode:pi-main"].harness == HarnessKind.PI
    assert by_id["ezcode:omp-main"].harness == HarnessKind.OMP
    assert "$USER" not in by_id["ezcode:oc-main"].env_paths["HOME"]

    # Standalone YAML override merges cleanly
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    paths.ensure_dirs()
    save_yaml_targets(
        paths.targets_yaml,
        [
            TargetSpec(
                id="ezcode:omp-main",
                name="OMP PICS Custom",
                harness=HarnessKind.OMP,
                model="pics/PICS LLM",
                executable=str(fake_bin),
                concurrency=4,
            )
        ],
    )
    info = await discover_all_targets(paths, ez_code_root=ez_root, daemon_url=None)
    all_by_id = {t.id: t for t in info["targets"]}
    assert all_by_id["ezcode:omp-main"].name == "OMP PICS Custom"
    assert all_by_id["ezcode:omp-main"].model == "pics/PICS LLM"
    assert all_by_id["ezcode:omp-main"].concurrency == 4


def test_model_probes_use_isolated_directories_and_registry(monkeypatch, tmp_path):
    import subprocess

    import ez_bench.ez_code_loader as loader

    binary = tmp_path / "fixture"
    binary.write_text("test")
    monkeypatch.setenv("FIXTURE_API_KEY", "fixture-only")
    seen = []

    def probe(cmd, **kw):
        seen.append(cmd[1:])
        folder = kw["cwd"]
        env = kw["env"]
        assert env["FIXTURE_API_KEY"] == "fixture-only" and "UNRELATED" not in env
        assert env["OPENCODE_DISABLE_MODELS_FETCH"] == "1"
        for key in ("HOME", "TMPDIR", "XDG_DATA_HOME", "XDG_STATE_HOME", "PI_CODING_AGENT_DIR"):
            assert Path(env[key]).is_relative_to(folder)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="Warning: test\nprovider model\n----\nlocal/a\nlocal/a\nlab   m   2000\n\ngarbage\n",
        )

    monkeypatch.setattr(loader.subprocess, "run", probe)
    for h in (HarnessKind.OPENCODE, HarnessKind.PI, HarnessKind.OMP):
        assert loader.probe_harness_models(
            h, str(binary), env_paths={"HOME": "/do-not-use"}, allow_env=["FIXTURE_API_KEY", "UNRELATED"]
        ) == ["local/a", "lab/m"]
    assert seen == [["models"], ["--list-models"], ["--list-models"]]
    assert not loader.probe_harness_models(HarnessKind.CUSTOM, str(binary))
    assert not loader.probe_harness_models(HarnessKind.PI, str(tmp_path / "absent"))

    def timeout(*args, **kw):
        raise subprocess.TimeoutExpired(args[0], 1)

    monkeypatch.setattr(loader.subprocess, "run", timeout)
    assert not loader.probe_harness_models(HarnessKind.PI, str(binary))


def test_executable_protocol_fallback_and_local_templates(monkeypatch, tmp_path):
    import ez_bench.ez_code_loader as loader

    for kind in HarnessKind:
        assert loader._protocol_to_harness("other", kind.value) == kind
    assert loader._protocol_to_harness("v2", "pi") == HarnessKind.OPENCODE
    monkeypatch.setenv("PATH", str(tmp_path))
    for name in ("opencode", "omp", "pi", "codex", "custom"):
        p = tmp_path / name
        p.write_bytes(b"\x7fELF")
        p.chmod(0o700)
    defaults = loader.discover_local_cli_defaults()
    assert [t.id for t in defaults] == ["local:opencode", "local:pi", "local:omp"]
    assert all(t.profile_mode == "stock" and t.pin_single_model and t.binary_exists for t in defaults)
