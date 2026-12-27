"""Record experiment identity and project only reproducible inputs and observations."""

import asyncio
import json
from importlib.metadata import version

from ez_bench import __version__
from ez_bench.models import RunRecord, TrialRecord
from ez_bench.redaction import redact_obj


def versions() -> dict[str, str]:
    return {"ez_bench": __version__, "harbor": version("harbor"), "statistics": "2", "sampling": "1"}


async def observe_container(trial: TrialRecord, name: str) -> None:
    """Best effort: observe only this Harbor trial's main service, never guess task defaults."""
    try:
        process = await asyncio.create_subprocess_exec(
            "docker",
            "inspect",
            "--format",
            "[{{json .Image}},{{.HostConfig.NanoCpus}},{{.HostConfig.Memory}},{{.HostConfig.CpuQuota}},{{.HostConfig.CpuPeriod}}]",
            name + "__env-main-1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            raw, _ = await asyncio.wait_for(process.communicate(), timeout=3)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if not process.returncode:
            image, nano, memory, quota, period = json.loads(raw)
            trial.observed_image = image
            trial.cpu_limit = nano / 1e9 if nano else (quota / period if quota > 0 and period > 0 else 0.0)
            trial.memory_limit_bytes = memory
    except (OSError, TimeoutError, ValueError, TypeError):
        return


def manifest(run: RunRecord, trials: list[TrialRecord]) -> dict:
    targets = [
        t.model_dump(
            mode="json",
            include={
                "id",
                "source_target_id",
                "harness",
                "model",
                "thinking_level",
                "config_digest",
                "binary_digest",
                "provider_version",
                "adapter_snapshot",
                "concurrency",
                "rpm_limit",
                "tpm_limit",
            },
        )
        for t in run.targets_snapshot
    ]
    rows = [
        t.model_dump(
            mode="json",
            include={
                "target_id",
                "benchmark_id",
                "task_id",
                "task_checksum",
                "dataset_version",
                "repeat_index",
                "effective_timeout_sec",
                "network_policy",
                "image_digest",
                "observed_image",
                "cpu_limit",
                "memory_limit_bytes",
                "harness_version",
                "plan_index",
                "started_at",
                "adapter_status",
            },
        )
        for t in sorted(trials, key=lambda t: t.plan_index if t.plan_index is not None else -1)
    ]
    return redact_obj(
        {
            "format": 1,
            "run_id": run.id,
            "versions": run.versions,
            "seed": run.seed,
            "profile": run.profile_mode.value,
            "pin_single_model": run.pin_single_model,
            "mode": run.execution_mode.value,
            "repeats": run.repeats,
            "metrics_version": run.metrics_version,
            "guardrails": run.guardrails.model_dump(mode="json"),
            "targets": targets,
            "trials": rows,
            "environment_notes": run.environment_notes,
        }
    )
