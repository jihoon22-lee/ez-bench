"""One authoritative interpretation of task timeouts, identity and network needs."""

from __future__ import annotations

import math
import re
import tomllib
from pathlib import Path

from harbor.publisher.packager import Packager

from ez_bench.catalog import get_benchmark
from ez_bench.models import GuardrailConfig, TimeoutPolicy

NETWORK_MARKERS = re.compile(
    r"\b(?:curl|wget|uvx)\s|\b(?:npm|pip3?|apt-get|apt|yarn|pnpm)\s+(?:install|update|add)\b|"
    r"\b(?:cargo add|go mod download|gradlew test|uv run|git clone)\b"
)


def task_digest(path: Path) -> str:
    value, _ = Packager.compute_content_hash(path)
    return f"sha256:{value}"


def effective_timeout(seconds: float, guard: GuardrailConfig) -> float:
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Invalid task timeout")
    if guard.timeout_policy == TimeoutPolicy.MULTIPLIER:
        return max(1.0, seconds * guard.timeout_multiplier)
    if guard.timeout_policy == TimeoutPolicy.HARD_CAP:
        return min(seconds, float(guard.task_timeout_sec))
    return seconds


def describe_task(bid: str, task_id: str, path: Path | None, guard: GuardrailConfig) -> dict:
    spec = get_benchmark(bid)
    if spec is None:
        raise ValueError("Unknown benchmark")
    cfg = tomllib.loads((path / "task.toml").read_text("utf-8")) if path else {}
    env = cfg.get("environment") or {}
    agent = cfg.get("agent") or {}
    verifier = cfg.get("verifier") or {}
    timeout = float(agent.get("timeout_sec") or spec.default_timeout_sec)
    network = env.get("network_mode") or ("no-network" if env.get("allow_internet") is False else "public")
    policy = "offline" if guard.block_container_internet else agent.get("network_mode", network)
    return {
        "benchmark_id": bid,
        "task_id": task_id,
        "dataset_version": spec.version,
        "task_timeout_sec": timeout,
        "effective_timeout_sec": effective_timeout(timeout, guard),
        "verifier_timeout_sec": verifier.get("timeout_sec"),
        "network_policy": policy,
        "verifier_network_policy": "offline"
        if guard.block_container_internet
        else verifier.get("network_mode", network),
        "task_checksum": task_digest(path) if path else None,
    }


def offline_constraints(task: Path) -> list[str]:
    """Conservative checks. Do not silently turn an online task into a different benchmark."""
    cfg = tomllib.loads((task / "task.toml").read_text("utf-8"))
    reasons = []
    if (
        (task / "environment/docker-compose.yaml").exists()
        or cfg.get("steps")
        or (cfg.get("verifier") or {}).get("environment")
    ):
        reasons.append("복수 서비스·단계·분리 채점은 폐쇄망 검증 대상에서 제외됩니다.")
    check = task / "tests/test.sh"
    if not check.is_file():
        reasons.append("오프라인 채점 스크립트를 확인할 수 없습니다.")
    elif not task.name.startswith("polyglot_cpp_") and NETWORK_MARKERS.search(
        check.read_text("utf-8", errors="replace")
    ):
        reasons.append("채점 중 외부 패키지 의존성이 있을 수 있습니다.")
    instruction = task / "instruction.md"
    if instruction.is_file() and re.search(
        r"https?://(?:www\.)?(?:youtube\.com|youtu\.be)/", instruction.read_text("utf-8")
    ):
        reasons.append("외부 영상이 필요한 과제입니다.")
    return reasons
