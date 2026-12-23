"""Join two read-only aggregates without translating any measurement identity."""

import asyncio
from collections import defaultdict
from pathlib import Path

from ez_bench.analysis.latest import latest_results
from ez_bench.config import BenchPaths
from ez_bench.ez_code_loader import discover_all_targets
from ez_bench.integrations.ez_code.client import EzCodeClient, validate_pair
from ez_bench.integrations.ez_code.mappings import mappings
from ez_bench.models import ProfileMode, TargetSpec
from ez_bench.redaction import redact_obj


def launch_hint(target: TargetSpec | None, model: str, thinking: str | None, mapped: bool) -> dict:
    if not target:
        return {"status": "target_missing" if mapped else "unlinked"}
    if target.catalog_state in ("unavailable", "error", "ambiguous") or (
        target.ez_code_provider_id and not target.linked
    ):
        return {"status": "unavailable"}
    models = (
        target.available_models if target.ez_code_provider_id else [target.model, *target.available_models]
    )
    if model not in models or model == "default":
        return {"status": "model_mismatch"}
    if thinking and thinking not in target.variants.get(model, []):
        return {"status": "thinking_mismatch"}
    return {
        "status": "mapped" if mapped else "exact",
        "target_id": target.id,
        "model": model,
        "thinking": thinking or None,
    }


async def usage_summary(
    paths: BenchPaths,
    *,
    root: Path | None = None,
    url: str | None = None,
    by: str = "provider",
    days: int = 7,
    start: str | None = None,
    end: str | None = None,
    tz: str = "Asia/Seoul",
    provider_id: str | None = None,
    model_id: str | None = None,
    thinking: str | None = None,
    profile: ProfileMode = ProfileMode.STOCK,
    benchmark_id: str | None = None,
) -> dict:
    validate_pair(by, provider_id, model_id)
    info = None
    if by == "provider_model":
        info = await discover_all_targets(paths, ez_code_root=root, daemon_url=url)
    data = await EzCodeClient(root, url).usage(
        days=days,
        start=start,
        end=end,
        tz=tz,
        by=by,
        provider_id=provider_id,
        model_id=model_id,
        features=info["ez_code_daemon"]["features"] if info else None,
    )
    if not info:
        return data
    data["benchmark_filter"] = {
        "thinking": thinking or None,
        "profile": profile.value,
        "benchmark_id": benchmark_id,
    }
    if not data["groups"]:
        return redact_obj(data)
    targets = {t.id: t for t in info["targets"]}
    hints = {item["provider_id"]: item["target_id"] for item in mappings(paths)}
    # Exactly one local query for the whole table. Never query using an alias.
    results = await asyncio.to_thread(
        latest_results,
        paths.db_path,
        provider_id=provider_id,
        model=model_id,
        profile=profile,
        thinking=thinking,
        benchmark_id=benchmark_id,
    )
    index = defaultdict(list)
    for result in results["results"]:
        index[result["provider_id"], result["model"]].append(result)
    for group in data["groups"]:
        pid, model = group["providerId"], group["modelId"]
        if not model.strip():
            group["launch"] = {"status": "unknown_model"}
            group["benchmarks"] = []
            continue
        exact = targets.get("ezcode:" + pid)
        mapped = not exact and pid in hints
        target = targets.get(hints[pid]) if mapped else exact
        group["launch"] = launch_hint(target, model, thinking, mapped)
        group["benchmarks"] = [r for r in index[pid, model] if not exact or r["harness"] == exact.harness]
    return redact_obj(data)
