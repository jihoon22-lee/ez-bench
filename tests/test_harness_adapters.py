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
