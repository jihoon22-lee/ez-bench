"""Opt-in Harbor probe. Use only isolated copies of the installed ELFs and a local image."""

import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

import httpx

from ez_bench.adapters.harness import adapter_snapshot
from ez_bench.adapters.native import binary_digest
from ez_bench.analysis.latest import public_version
from ez_bench.artifacts.bundle import image_id, image_ref
from ez_bench.catalog import discover_cached_tasks
from ez_bench.config import BenchPaths, CorporateNetworkConfig
from ez_bench.models import GuardrailConfig, HarnessKind, ProfileMode, RunRecord, TargetSpec, TrialRecord
from ez_bench.proxy import MeteringProxyServer
from ez_bench.runner import execute_trial_harbor
from ez_bench.storage import BenchStore

CASES = {
    "search": ("opencode", "websearch", {"query": "synthetic example"}),
    "read": ("opencode", "read.read", {"filePath": "/workspace/sample.txt"}),
    "bash": ("pi", "bash.bash", {"command": "pwd"}),
    "compile": ("omp", "write", {"path": "answer.cpp", "content": "int main() { return +; }\n"}),
    "nested": (
        "omp",
        "task",
        {
            "context": "Inspect workspace.",
            "tasks": [
                {
                    "task": "Inspect the current workspace.",
                    "solutionSpace": "Only inspect the existing files.",
                }
            ],
        },
    ),
    "delegate": (
        "omp",
        "task",
        {
            "context": "Inspect workspace.",
            "tasks": [
                {
                    "id": "inspect",
                    "description": "Inventory",
                    "agent": "explore",
                    "assignment": "Inspect workspace.",
                }
            ],
        },
    ),
}


def stream(index, tool, args):
    def event(choices, **kwargs):
        payload = dict(
            id=f"chatcmpl-{index}",
            object="chat.completion.chunk",
            created=1700000000,
            model="fixture",
            choices=choices,
            **kwargs,
        )
        return "data: " + json.dumps(payload) + "\n\n"

    def part(delta, reason=None):
        return event([dict(index=0, delta=delta, finish_reason=reason)])

    text = part({"role": "assistant"})
    if tool:
        text += part(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": f"call_{index}",
                        "type": "function",
                        "function": {"name": tool, "arguments": json.dumps(args)},
                    }
                ]
            }
        )
    else:
        text += part({"content": "Fixture complete."})
    text += part({}, "tool_calls" if tool else "stop")
    text += event([], usage={"prompt_tokens": 70, "completion_tokens": 10, "total_tokens": 80})
    return text + "data: [DONE]\n\n"


async def probe(case, binary_dir, image, root):
    name, tool, args = CASES[case]
    exe = binary_dir / name
    with exe.open("rb") as file:
        if file.read(4) != b"\x7fELF":
            raise ValueError("Expected an isolated ELF copy")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/@-]*", image) or not image_id(image):
        raise ValueError("A preloaded, isolated image is required")
    paths = BenchPaths.resolve(data_dir=root / "data", config_dir=root / "cfg")
    store = BenchStore(paths)
    net = CorporateNetworkConfig()
    proxy = MeteringProxyServer(corp_net=net)
    calls = []
    tools = set()

    async def respond(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": []})
        body = json.loads(req.content)
        if req.url.host != "127.0.0.1" or req.method != "POST" or body.get("model") != "fixture":
            return httpx.Response(400, json={"error": "unexpected endpoint or model"})
        tools.update(obj.get("function", {}).get("name") for obj in body.get("tools", []))
        # Auxiliary generations (e.g. a title) may precede the agent request.
        send_tool = bool(body.get("tools")) and not any(calls)
        calls.append(send_tool)
        if len(calls) > 48:
            return httpx.Response(400, json={"error": "fixture limit"})

        async def chunks():
            for frame in stream(len(calls), tool if send_tool else None, args).splitlines(keepends=True):
                yield frame.encode()
                await asyncio.sleep(0.01)

        return httpx.Response(
            200,
            content=chunks(),
            headers={"Content-Type": "text/event-stream"},
        )

    proxy._client = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
    proxy.start()
    task = discover_cached_tasks(paths, "ez-sanity")[0]
    (task / "instruction.md").write_text("Inspect the workspace and report its status.")
    (task / "tests/test.sh").write_text(
        """#!/bin/bash
set -eu
test "$(ls /sys/class/net)" = lo
"""
        + (
            """test -f /workspace/answer.cpp
if command -v cxx-check >/dev/null; then
  cxx-check -quiet -fsyntax-only /workspace/answer.cpp
else
  g++ -fsyntax-only /workspace/answer.cpp
fi
"""
            if case == "compile"
            else ""
        )
        + "echo 1 > /logs/verifier/reward.txt\n"
    )
    with (task / "task.toml").open("a") as f:
        f.write(f'\ndocker_image = "{image}"\n')
    ref = image_ref(task)
    owned = not image_id(ref)
    ident = image_id(image)
    if not ident:
        raise ValueError("A preloaded, isolated image is required")
    if owned:
        await asyncio.to_thread(subprocess.run, ["docker", "image", "tag", image, ref], check=True)
    try:
        if image_id(ref) != ident:
            raise ValueError("Unexpected image")
        target = TargetSpec(
            id=name,
            name=name,
            harness=HarnessKind(name),
            model="lab/fixture",
            executable=str(exe),
            profile_dir=str(root / "profile"),
            base_url="http://127.0.0.1:1/v1",
            api_key_env="FIXTURE_API_KEY",
        )
        target.binary_digest = binary_digest(target)
        target.adapter_snapshot = adapter_snapshot(
            target, profile=ProfileMode.STOCK, pinned=True, thinking=None, proxy=True, offline=True
        )
        run = RunRecord(
            id="probe",
            name="Fixture",
            preset="sanity",
            benchmarks=["ez-sanity"],
            target_ids=[name],
            targets_snapshot=[target],
        )
        store.create_run(run)
        trial = TrialRecord(
            id="tr-" + uuid.uuid4().hex[:10],
            run_id=run.id,
            target_id=name,
            harness=target.harness,
            model=target.model,
            task_id=task.name,
            benchmark_id="ez-sanity",
            effective_timeout_sec=55,
            image_digest=ident,
        )
        t = await execute_trial_harbor(
            trial=trial,
            target=target,
            task_dir=task,
            paths=paths,
            store=store,
            guardrails=GuardrailConfig(
                strict_metering=True, block_container_internet=True, max_infra_retries=0
            ),
            profile_mode=ProfileMode.STOCK,
            thinking_level=None,
            pin_single_model=True,
            proxy=proxy,
            corp_net=net,
        )
        m = t.metrics
        d = t.diagnostics
        if not d or not t.adapter_snapshot or not calls or len(calls) > 48:
            raise RuntimeError("Incomplete synthetic probe")
        # Never print upstream requests, schema, message bodies, tool arguments or log text.
        return dict(
            case=case,
            harness=name,
            version=public_version(t.harness_version),
            elf=target.binary_digest,
            adapter=t.adapter_snapshot.version,
            native_tools=sorted(
                tools.intersection(
                    {"task", "subagent", "read", "bash", "write", "edit", "websearch", "web_search"}
                )
            ),
            requests=len(calls),
            issued=sum(calls),
            usage=m.usage_samples,
            total=m.total_tokens,
            harness_samples=d.harness_usage_samples,
            proxy_samples=d.proxy_usage_samples,
            turns=m.turns,
            tool_calls=m.tool_calls,
            tool_errors=m.tool_errors,
            repeated_tool_name_errors=d.repeated_tool_name_errors,
            delegation_calls=d.delegation_calls,
            status=t.status.value,
            category=t.failure_category.value,
            verifier=t.verifier_status,
            termination=t.termination_reason
            if t.termination_reason
            in ("completed", "nonzero_exit", "agent_timeout", "RewardFileNotFoundError")
            else "other",
            warnings=d.warning_codes,
        )
    finally:
        proxy.stop()
        store.close()
        if owned and image_id(ref) == ident:
            await asyncio.to_thread(
                subprocess.run, ["docker", "image", "rm", ref], check=True, stdout=subprocess.DEVNULL
            )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", required=True, type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("cases", choices=list(CASES), nargs="+")
    cli = parser.parse_args()
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="ez-adapter-") as tmp:
        os.environ.clear()
        os.environ.update(
            HOME=tmp, PATH="/usr/bin:/bin", EZ_BENCH_EZ_CODE="off", FIXTURE_API_KEY="synthetic-fixture-only"
        )
        for case in cli.cases:
            with tempfile.TemporaryDirectory(dir=tmp) as root:
                print(json.dumps(await probe(case, cli.bin_dir, cli.image, Path(root))), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
