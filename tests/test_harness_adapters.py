"""Tests for opencode, pi, omp headless command builders, fairness pinning, and JSONL parsing."""

from __future__ import annotations

import json

from ez_bench.adapters.harness import build_harness_invocation, parse_harness_jsonl
from ez_bench.models import HarnessKind, ProfileMode


def test_omp_single_model_pinning_and_stock_flags() -> None:
    inv = build_harness_invocation(
        harness=HarnessKind.OMP,
        binary_path="/opt/ez-bench/bin/omp",
        model="pics/PICS LLM",
        prompt_file="/tmp/p.txt",
        profile_mode=ProfileMode.STOCK,
        pin_single_model=True,
        thinking_level="high",
        proxy_base_url="http://host.docker.internal:9999/t/t1",
        ca_cert_path="/opt/ez-bench/certs/corp-ca.crt",
    )
    argv = inv.argv
    assert "--print" in argv
    assert "--mode" in argv and "json" in argv
    assert "--smol" in argv and argv[argv.index("--smol") + 1] == "pics/PICS LLM"
    assert "--slow" in argv and argv[argv.index("--slow") + 1] == "pics/PICS LLM"
    assert "--plan" in argv and argv[argv.index("--plan") + 1] == "pics/PICS LLM"
    assert "--offline" in argv
    assert "--no-prewalk" in argv
    assert "--no-judge" in argv
    assert "--no-spotlight" in argv
    assert "--no-extensions" in argv
    assert "--thinking" in argv and argv[argv.index("--thinking") + 1] == "high"
    assert inv.env["OPENAI_BASE_URL"] == "http://host.docker.internal:9999/t/t1"
    assert inv.env["SSL_CERT_FILE"] == "/opt/ez-bench/certs/corp-ca.crt"


def test_pi_stock_vs_user_flags() -> None:
    stock = build_harness_invocation(
        harness=HarnessKind.PI,
        binary_path="/opt/ez-bench/bin/pi",
        model="pics/PICS LLM",
        prompt_file="/tmp/p.txt",
        profile_mode=ProfileMode.STOCK,
    )
    assert "--no-extensions" in stock.argv
    assert "--no-mcp" in stock.argv
    assert "--no-skills" in stock.argv
    assert "--no-context-files" in stock.argv

    user = build_harness_invocation(
        harness=HarnessKind.PI,
        binary_path="/opt/ez-bench/bin/pi",
        model="pics/PICS LLM",
        prompt_file="/tmp/p.txt",
        profile_mode=ProfileMode.USER,
    )
    assert "--no-extensions" not in user.argv
    assert "--no-skills" not in user.argv


def test_opencode_model_thinking_suffix_and_jsonl_parsing() -> None:
    inv = build_harness_invocation(
        harness=HarnessKind.OPENCODE,
        binary_path="/opt/ez-bench/bin/opencode",
        model="pics/PICS LLM",
        prompt_file="/tmp/p.txt",
        thinking_level="medium",
    )
    assert "--standalone" in inv.argv
    assert "--auto" in inv.argv
    assert "pics/PICS LLM#medium" in inv.argv

    stream = "\n".join(
        [
            json.dumps({"part": {"type": "step-start"}}),
            json.dumps({"part": {"type": "tool", "tool": "read", "state": {"status": "completed"}}}),
            json.dumps(
                {
                    "part": {
                        "type": "tool",
                        "tool": "edit",
                        "state": {"status": "error", "error": "oldString not found"},
                    }
                }
            ),
            json.dumps({"part": {"type": "tool", "tool": "edit", "state": {"status": "completed"}}}),
            json.dumps(
                {
                    "part": {
                        "type": "step-finish",
                        "cost": 0.012,
                        "tokens": {"input": 1200, "output": 350, "cache": {"read": 400}},
                    }
                }
            ),
        ]
    )
    parsed = parse_harness_jsonl(stream, HarnessKind.OPENCODE)
    assert parsed.turns == 1
    assert parsed.tool_calls == 3
    assert parsed.tool_errors == 1
    assert parsed.edit_calls == 2
    assert parsed.edit_errors == 1
    assert parsed.input_tokens == 1200
    assert parsed.output_tokens == 350
    assert parsed.cached_tokens == 400
    assert parsed.cost_usd == 0.012


def test_adapter_allowlist_and_versioned_templates():
    import pytest
    from pydantic import ValidationError

    from ez_bench.adapters.harness import adapter_snapshot
    from ez_bench.models import AdapterSnapshot, TargetSpec

    for harness in ("opencode", "pi", "omp"):
        t = TargetSpec(
            id="demo",
            name="Demo",
            model="demo/private",
            harness=harness,
            profile_dir="/private/profile",
            extra_args=["--session", "private-session"],
        )
        snap = adapter_snapshot(
            t, profile=ProfileMode.STOCK, pinned=True, thinking="private", proxy=True, offline=True
        )
        assert snap.has_extra_args and "private" not in snap.model_dump_json()
        assert "--session" not in snap.options
        assert "--model" in snap.options
        if harness == "opencode":
            assert "--standalone" in snap.options and "--auto" in snap.options
            assert "<target>#<thinking>" in snap.options
        if harness == "pi":
            assert "<isolated>" in snap.options and "--no-context-files" in snap.options
        if harness == "omp":
            assert snap.options.count("<target>") == 4
        with pytest.raises(ValidationError):
            AdapterSnapshot.model_validate({**snap.model_dump(), "options": ["--session", "/private"]})


def test_new_turn_can_reuse_synthetic_response_id():
    message = {"role": "assistant", "id": "constant", "usage": {"input": 3, "output": 4}}
    events = [
        {"type": "turn_start"},
        {"type": "message_end", "message": message},
        {"type": "turn_end", "message": message},
    ]
    parsed = parse_harness_jsonl("\n".join(map(json.dumps, events * 2)), HarnessKind.OMP)
    assert parsed.usage_samples == 2 and parsed.input_tokens == 6 and parsed.output_tokens == 8


def test_adapter_templates_cover_every_supported_harness_without_launching():
    from itertools import product

    from ez_bench.adapters.harness import adapter_snapshot
    from ez_bench.models import TargetSpec

    for kind, profile, pinned, thinking, suffix in product(
        HarnessKind, ProfileMode, (False, True), (None, "high"), ("", "#variant-name")
    ):
        target = TargetSpec(id="lab", name="Lab", model=f"lab/private{suffix}", harness=kind)
        snapshot = adapter_snapshot(
            target, profile=profile, pinned=pinned, thinking=thinking, proxy=True, offline=True
        )
        assert snapshot.profile == profile and snapshot.pin_single_model == pinned
        assert "private" not in snapshot.model_dump_json()
        assert "variant-name" not in snapshot.model_dump_json()
        if kind == HarnessKind.CODEX:
            assert snapshot.options == [
                "exec",
                "--json",
                "--model",
                "<target>#<variant>" if suffix else "<target>",
            ]
        if kind == HarnessKind.CUSTOM:
            assert not snapshot.options


def test_builtin_adapters_cover_every_kind_and_staging_path():
    from pathlib import Path

    from ez_bench.ez_code_loader import _protocol_to_harness
    from ez_bench.harnesses import ADAPTERS, SUPPORTED

    assert set(ADAPTERS) == set(HarnessKind)
    assert {spec.kind.value for spec in SUPPORTED} == {"opencode", "pi", "omp"}
    assert len({spec.protocol for spec in SUPPORTED}) == len(SUPPORTED)
    for kind, spec in ADAPTERS.items():
        if not spec.verified:
            assert spec.destination(None) is None and not spec.probe
            continue
        assert _protocol_to_harness(spec.protocol) == kind
        for name in spec.configs:
            dest = spec.destination(Path(name))
            assert dest and not dest.startswith("/") and ".." not in Path(dest).parts
    assert (
        ADAPTERS[HarnessKind.OPENCODE].destination(Path("opencode.jsonc")) == "config/opencode/opencode.json"
    )
    assert ADAPTERS[HarnessKind.OMP].destination(Path("models.yaml")) == "agent/models.yml"
    assert ADAPTERS[HarnessKind.OMP].destination(Path("models.json")) == "agent/models.json"


def test_offline_command_contracts_with_quoted_paths_and_variants():
    import itertools
    import shlex

    from ez_bench.harnesses import ADAPTERS

    for kind, profile, pinned, level, model, proxy in itertools.product(
        HarnessKind, ProfileMode, [False, True], [None, "high"], ["demo/x", "demo/x#fixed"], [False, True]
    ):
        invocation = build_harness_invocation(
            harness=kind,
            binary_path="/opt/my cli",
            model=model,
            prompt_file="/data/a'b.txt",
            profile_mode=profile,
            pin_single_model=pinned,
            thinking_level=level,
            proxy_base_url="http://mock.invalid" if proxy else None,
            ca_cert_path="/fixtures/ca.crt",
            extra_args=["--name", "two words"],
            extra_env={"XDG_CONFIG_HOME": "/tmp/isolated"},
        )
        argv = invocation.argv
        assert invocation.shell_command.startswith(shlex.join(argv) + " ")
        assert shlex.quote("/data/a'b.txt") in invocation.shell_command
        assert argv[-2:] == ["--name", "two words"]
        assert ("OPENAI_BASE_URL" in invocation.env) is proxy
        assert invocation.env["XDG_CONFIG_HOME"] == "/tmp/isolated"
        assert invocation.env["CURL_CA_BUNDLE"] == "/fixtures/ca.crt"
        if kind == HarnessKind.CUSTOM:
            assert len(argv) == 3
            continue
        expected = model
        if kind == HarnessKind.OPENCODE and level and "#" not in model:
            expected += "#high"
        assert argv[argv.index("--model") + 1] == expected
        assert ("--smol" in argv) == (kind == HarnessKind.OMP and pinned)
        assert ("--thinking" in argv) == (kind in (HarnessKind.OMP, HarnessKind.PI) and bool(level))
        for flag in ADAPTERS[kind].stock_flags:
            assert (flag in argv) == (profile == ProfileMode.STOCK)


def test_pinned_catalog_versions_and_preset_sizes():
    from ez_bench.catalog import BENCHMARK_DEFINITIONS, BENCHMARKS_BY_ID, PRESET_DEFINITIONS, PRESETS_BY_ID

    assert len(BENCHMARKS_BY_ID) == len(BENCHMARK_DEFINITIONS)
    assert len(PRESETS_BY_ID) == len(PRESET_DEFINITIONS)
    for benchmark in BENCHMARK_DEFINITIONS:
        if not benchmark.local_builtin:
            dataset, sep, version = benchmark.harbor_dataset.partition("@")
            assert dataset and sep and version == benchmark.version and version != "latest"
    for preset in PRESET_DEFINITIONS:
        assert set(preset.benchmarks) <= BENCHMARKS_BY_ID.keys()
        assert len(preset.benchmarks) == len(set(preset.benchmarks))
        if preset.id != "custom":
            assert set(preset.benchmarks) == preset.tasks_per_benchmark.keys()
            assert all(n > 0 for n in preset.tasks_per_benchmark.values())
        assert sum(preset.tasks_per_benchmark.values()) == preset.target_total_tasks
