"""6-pillar coding & agent benchmark catalog, 5 execution tiers, and built-in offline sanity tasks."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from ez_bench.config import BenchPaths
from ez_bench.models import BenchmarkSpec, PresetSpec

BENCHMARK_DEFINITIONS: tuple[BenchmarkSpec, ...] = (
    BenchmarkSpec(
        id="ez-sanity",
        name="ez-bench Local Sanity (Built-in)",
        family="sanity",
        harbor_dataset="local:ez-sanity",
        version="1.0",
        phase=1,
        description="오프라인 자체 내장 3개 검증 태스크(CLI 디버깅·멀티파일 수정·테스트 수정). 어댑터·사내 인증·프록시·채점기 동작 확인용.",
        languages=["python", "bash"],
        default_timeout_sec=180,
        total_tasks_estimate=3,
        metrics_focus=["adapter_health", "proxy_metering", "edit_tool", "shell_exec"],
        local_builtin=True,
    ),
    BenchmarkSpec(
        id="terminal-bench",
        name="Terminal-Bench 2.0",
        family="agentic_cli",
        harbor_dataset="terminal-bench@2.0",
        version="2.0",
        phase=1,
        description="실제 셸·빌드·디버깅·환경 복구 등 순수 에이전트 자율성과 하네스 변별력을 측정하는 핵심 벤치마크.",
        languages=["bash", "python", "c", "go", "rust"],
        default_timeout_sec=900,
        total_tasks_estimate=89,
        metrics_focus=["autonomy", "shell_recovery", "multi_step_loop", "harness_tax"],
    ),
    BenchmarkSpec(
        id="aider-polyglot",
        name="Aider Polyglot",
        family="polyglot_editing",
        harbor_dataset="aider-polyglot@1.0",
        version="1.0",
        phase=1,
        description="6개 언어(Python·Go·Rust·JS·C++·Java) 구현과 파일 패치/편집(edit) 툴 정확도·호환성 측정.",
        languages=["python", "go", "rust", "javascript", "cpp", "java"],
        default_timeout_sec=420,
        total_tasks_estimate=225,
        metrics_focus=["edit_accuracy", "polyglot_coding", "tool_format_compliance"],
    ),
    BenchmarkSpec(
        id="swebench-verified",
        name="SWE-bench Verified",
        family="repo_bugfix",
        harbor_dataset="swebench-verified@1.0",
        version="1.0",
        phase=2,
        description="인간 검증 500개 Python 오픈소스 저장소 이슈 해결(대형 코드 탐색 → 패치 → 회귀 테스트).",
        languages=["python"],
        default_timeout_sec=1200,
        total_tasks_estimate=500,
        metrics_focus=["repo_navigation", "bug_isolation", "regression_safety"],
    ),
    BenchmarkSpec(
        id="swebench-multilingual",
        name="SWE-bench Multilingual",
        family="repo_bugfix_multilang",
        harbor_dataset="swebench_multilingual@1.0",
        version="1.0",
        phase=2,
        description="Go·TypeScript·Rust·Java·C++ 등 다언어 오픈소스 저장소의 실전 버그 수정 벤치마크.",
        languages=["go", "typescript", "rust", "java", "cpp", "ruby", "php"],
        default_timeout_sec=1200,
        total_tasks_estimate=300,
        metrics_focus=["multilang_repo", "build_tool_use", "patch_quality"],
    ),
    BenchmarkSpec(
        id="swebench-pro",
        name="SWE-bench Pro",
        family="enterprise_hard",
        harbor_dataset="swebenchpro@1.0",
        version="1.0",
        phase=2,
        description="데이터 오염(암기)에 강한 최신·고난도 엔터프라이즈급 멀티파일 이슈 해결(초정밀 티어 핵심).",
        languages=["python", "go", "typescript", "java", "cpp"],
        default_timeout_sec=1800,
        total_tasks_estimate=731,
        metrics_focus=["contamination_resistance", "long_horizon", "complex_debugging"],
    ),
    BenchmarkSpec(
        id="featurebench",
        name="FeatureBench",
        family="feature_impl",
        harbor_dataset="featurebench@1.0",
        version="1.0",
        phase=2,
        description="단순 버그 수정이 아닌 스펙 기반 신규 기능 설계 및 멀티파일 구현 역량 측정.",
        languages=["python", "typescript", "go"],
        default_timeout_sec=1500,
        total_tasks_estimate=200,
        metrics_focus=["architecture", "spec_adherence", "new_feature_impl"],
    ),
    BenchmarkSpec(
        id="livecodebench",
        name="LiveCodeBench v6",
        family="algorithmic_baseline",
        harbor_dataset="livecodebench@6.0",
        version="6.0",
        phase=2,
        description="오염 방지 최신 알고리즘·구현 문제 100선(에이전트 루프 대비 모델 원천 코딩력 기준선 확보).",
        languages=["python"],
        default_timeout_sec=300,
        total_tasks_estimate=100,
        metrics_focus=["raw_coding_baseline", "contamination_resistance"],
    ),
)

PRESET_DEFINITIONS: tuple[PresetSpec, ...] = (
    PresetSpec(
        id="sanity",
        name="Sanity (연결·어댑터 점검)",
        description="3개 로컬 오프라인 태스크로 하네스 ELF 마운트·사내 프록시/CA·계측·채점기 정상 동작을 빠르게 확인합니다.",
        benchmarks=["ez-sanity"],
        tasks_per_benchmark={"ez-sanity": 3},
        repeats=1,
        target_total_tasks=3,
        recommended_use="새 모델·하네스 조합 등록 직후 2~5분 사전 검증",
    ),
    PresetSpec(
        id="balanced",
        name="Balanced (균형 집중 · 변동성 포함)",
        description="핵심 에이전트·편집·다언어 코딩 60~80문제를 2회 반복해 변동성과 신뢰구간을 함께 확인합니다.",
        benchmarks=["terminal-bench", "aider-polyglot"],
        tasks_per_benchmark={"terminal-bench": 30, "aider-polyglot": 40},
        repeats=2,
        target_total_tasks=70,
        recommended_use="opencode · pi · omp 간 주간/릴리스별 실전 비교",
    ),
    PresetSpec(
        id="precision",
        name="Precision (정밀 검증 · 6대 벤치 층화)",
        description="6대 벤치마크에서 층화 추출한 ~120문제로 모델 × 하네스 종합 실력을 95% 신뢰구간과 짝비교로 측정합니다.",
        benchmarks=[
            "terminal-bench",
            "aider-polyglot",
            "swebench-verified",
            "swebench-multilingual",
            "swebench-pro",
            "featurebench",
            "livecodebench",
        ],
        tasks_per_benchmark={
            "terminal-bench": 25,
            "aider-polyglot": 25,
            "swebench-verified": 20,
            "swebench-multilingual": 15,
            "swebench-pro": 15,
            "featurebench": 10,
            "livecodebench": 10,
        },
        repeats=1,
        target_total_tasks=120,
        recommended_use="사내 모델 도입·모델 업그레이드 의사결정용 정밀 평가",
    ),
    PresetSpec(
        id="deep",
        name="Deep (초정밀 빡센 검증 · 3회 반복)",
        description="대형/전수 셋 ~480문제를 3회 반복(mean@3·분산·McNemar 유의성 검정)하는 야간·주말 배치 검증입니다.",
        benchmarks=[
            "terminal-bench",
            "aider-polyglot",
            "swebench-verified",
            "swebench-multilingual",
            "swebench-pro",
            "featurebench",
            "livecodebench",
        ],
        tasks_per_benchmark={
            "terminal-bench": 89,
            "aider-polyglot": 100,
            "swebench-verified": 80,
            "swebench-multilingual": 60,
            "swebench-pro": 60,
            "featurebench": 50,
            "livecodebench": 41,
        },
        repeats=3,
        target_total_tasks=480,
        recommended_use="최종 사내 모델 선정 및 통계적 유의성 확정",
    ),
    PresetSpec(
        id="custom",
        name="Custom (사용자 정의 · 개별 벤치 풀셋)",
        description="원하는 벤치마크 풀셋, 특정 태스크 ID, 반복 횟수(1~10회)를 자유롭게 조합합니다.",
        benchmarks=["terminal-bench"],
        tasks_per_benchmark={},
        repeats=1,
        target_total_tasks=0,
        recommended_use="특정 벤치마크 전체 실행 또는 실패 태스크 집중 재현",
    ),
)


BENCHMARKS_BY_ID: dict[str, BenchmarkSpec] = {b.id: b for b in BENCHMARK_DEFINITIONS}
PRESETS_BY_ID: dict[str, PresetSpec] = {p.id: p for p in PRESET_DEFINITIONS}

_CATALOG_LOCK = threading.Lock()
_SANITY_READY_DIRS: set[str] = set()
_TASK_DISCOVERY_CACHE: dict[tuple[str, str], tuple[float, int, list[Path]]] = {}
_TASK_CACHE_TTL_SEC = 5.0


def invalidate_catalog_cache() -> None:
    with _CATALOG_LOCK:
        _TASK_DISCOVERY_CACHE.clear()
        _SANITY_READY_DIRS.clear()


def list_benchmarks(paths: BenchPaths | None = None) -> list[BenchmarkSpec]:
    items: list[BenchmarkSpec] = []
    for b in BENCHMARK_DEFINITIONS:
        copy = b.model_copy(deep=True)
        if paths is not None:
            task_dirs = discover_cached_tasks(paths, copy.id)
            copy.cached = len(task_dirs) > 0
            copy.cached_task_count = len(task_dirs)
        items.append(copy)
    return items


def get_benchmark(benchmark_id: str, paths: BenchPaths | None = None) -> BenchmarkSpec | None:
    base = BENCHMARKS_BY_ID.get(benchmark_id)
    if base is None:
        return None
    copy = base.model_copy(deep=True)
    if paths is not None:
        task_dirs = discover_cached_tasks(paths, copy.id)
        copy.cached = len(task_dirs) > 0
        copy.cached_task_count = len(task_dirs)
    return copy


def list_presets() -> list[PresetSpec]:
    return [p.model_copy(deep=True) for p in PRESET_DEFINITIONS]


def get_preset(preset_id: str) -> PresetSpec | None:
    preset = PRESETS_BY_ID.get(preset_id)
    return preset.model_copy(deep=True) if preset is not None else None


def benchmark_cache_dir(paths: BenchPaths, benchmark_id: str) -> Path:
    return paths.cache_dir / "datasets" / benchmark_id


def discover_cached_tasks(paths: BenchPaths, benchmark_id: str) -> list[Path]:
    """Return sorted Harbor task directories (containing task.toml) from local cache.

    Supports both flat layout (<cache>/<bid>/<task>/task.toml) and Harbor's default
    --export nested layout (<cache>/<bid>/<dataset-name>/<task>/task.toml).
    """
    if benchmark_id == "ez-sanity":
        ensure_builtin_sanity_tasks(paths)
    root = benchmark_cache_dir(paths, benchmark_id)
    if not root.is_dir():
        return []
    key = (str(root), benchmark_id)
    now = time.monotonic()
    try:
        root_mtime = root.stat().st_mtime_ns
    except OSError:
        return []
    with _CATALOG_LOCK:
        cached = _TASK_DISCOVERY_CACHE.get(key)
        if cached and cached[1] == root_mtime and (now - cached[0]) < _TASK_CACHE_TTL_SEC:
            return list(cached[2])
    seen: dict[str, Path] = {}
    for toml_file in sorted(root.rglob("task.toml")):
        tdir = toml_file.parent
        # Avoid deep spurious files inside environment/ or tests/
        rel_depth = len(tdir.relative_to(root).parts)
        if rel_depth <= 3 and tdir.name not in seen:
            seen[tdir.name] = tdir
    found = [seen[k] for k in sorted(seen.keys())]
    with _CATALOG_LOCK:
        _TASK_DISCOVERY_CACHE[key] = (now, root_mtime, found)
    return list(found)


def ensure_builtin_sanity_tasks(paths: BenchPaths) -> list[Path]:
    """Materialize 3 self-contained Harbor-format sanity tasks for offline verification."""
    base = benchmark_cache_dir(paths, "ez-sanity")
    key = str(base)
    expected = (
        base / "sanity-01-fix-parser",
        base / "sanity-02-cli-log-audit",
        base / "sanity-03-multifile-refactor",
    )
    with _CATALOG_LOCK:
        if key in _SANITY_READY_DIRS and all((d / "task.toml").is_file() for d in expected):
            return list(expected)
    base.mkdir(parents=True, exist_ok=True)

    tasks: dict[str, dict[str, str]] = {
        "sanity-01-fix-parser": {
            "task.toml": (
                'version = "1.0"\n\n'
                "[metadata]\n"
                'author_name = "ez-bench"\n'
                'difficulty = "easy"\n'
                'category = "bugfix"\n\n'
                "[verifier]\n"
                "timeout_sec = 60.0\n\n"
                "[agent]\n"
                "timeout_sec = 180.0\n\n"
                "[environment]\n"
                "build_timeout_sec = 120.0\n"
                "cpus = 1\n"
                "memory_mb = 1024\n"
                "storage_mb = 2048\n"
            ),
            "instruction.md": (
                "# Fix CSV Summary Parser\n\n"
                "In `/workspace/calc.py`, the function `sum_valid_amounts(text: str) -> int` fails on\n"
                "blank lines, whitespace, comments starting with `#`, and negative refunds.\n"
                "Inspect `/workspace/calc.py` and `/workspace/test_calc.py`, fix the bug in `calc.py`,\n"
                "and verify that `python3 -m unittest discover -s /workspace` passes completely.\n"
            ),
            "environment/Dockerfile": (
                "FROM python:3.12-slim\n"
                "WORKDIR /workspace\n"
                "COPY app/ /workspace/\n"
            ),
            "environment/app/calc.py": (
                "def sum_valid_amounts(text: str) -> int:\n"
                "    total = 0\n"
                "    for line in text.splitlines():\n"
                "        parts = line.split(',')\n"
                "        total += int(parts[1])\n"
                "    return total\n"
            ),
            "environment/app/test_calc.py": (
                "import unittest\n"
                "from calc import sum_valid_amounts\n\n"
                "class TestCalc(unittest.TestCase):\n"
                "    def test_mixed_lines(self):\n"
                "        sample = '# header\\n\\nitem1, 100\\nitem2, -25\\n  # comment\\nitem3, 50\\n'\n"
                "        self.assertEqual(sum_valid_amounts(sample), 125)\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n"
            ),
            "tests/test.sh": (
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "mkdir -p /logs/verifier\n"
                "if python3 -m unittest discover -s /workspace; then\n"
                "  echo 1 > /logs/verifier/reward.txt\n"
                "else\n"
                "  echo 0 > /logs/verifier/reward.txt\n"
                "  exit 1\n"
                "fi\n"
            ),
        },
        "sanity-02-cli-log-audit": {
            "task.toml": (
                'version = "1.0"\n\n'
                "[metadata]\n"
                'author_name = "ez-bench"\n'
                'difficulty = "easy"\n'
                'category = "cli"\n\n'
                "[verifier]\n"
                "timeout_sec = 60.0\n\n"
                "[agent]\n"
                "timeout_sec = 180.0\n\n"
                "[environment]\n"
                "build_timeout_sec = 120.0\n"
                "cpus = 1\n"
                "memory_mb = 1024\n"
                "storage_mb = 2048\n"
            ),
            "instruction.md": (
                "# Aggregate Error Counts from Log Directory\n\n"
                "Under `/workspace/logs`, there are multiple `.log` files with lines like `LEVEL service message`.\n"
                "Write a JSON file `/workspace/summary.json` containing the exact count of `ERROR` lines per service\n"
                "(e.g., `{\"auth\": 2, \"billing\": 1}`), ignoring `INFO` and `WARN` lines.\n"
            ),
            "environment/Dockerfile": (
                "FROM python:3.12-slim\n"
                "WORKDIR /workspace\n"
                "COPY app/ /workspace/\n"
            ),
            "environment/app/logs/a.log": (
                "INFO auth login ok\n"
                "ERROR auth invalid signature\n"
                "WARN billing slow response\n"
                "ERROR billing timeout\n"
            ),
            "environment/app/logs/b.log": (
                "ERROR auth expired token\n"
                "INFO search index ready\n"
                "ERROR search shard missing\n"
            ),
            "tests/test.sh": (
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "mkdir -p /logs/verifier\n"
                "python3 - <<'PY'\n"
                "import json, pathlib, sys\n"
                "p = pathlib.Path('/workspace/summary.json')\n"
                "if not p.is_file():\n"
                "    pathlib.Path('/logs/verifier/reward.txt').write_text('0\\n')\n"
                "    sys.exit(1)\n"
                "data = json.loads(p.read_text())\n"
                "expected = {'auth': 2, 'billing': 1, 'search': 1}\n"
                "ok = data == expected\n"
                "pathlib.Path('/logs/verifier/reward.txt').write_text('1\\n' if ok else '0\\n')\n"
                "sys.exit(0 if ok else 1)\n"
                "PY\n"
            ),
        },
        "sanity-03-multifile-refactor": {
            "task.toml": (
                'version = "1.0"\n\n'
                "[metadata]\n"
                'author_name = "ez-bench"\n'
                'difficulty = "medium"\n'
                'category = "refactor"\n\n'
                "[verifier]\n"
                "timeout_sec = 60.0\n\n"
                "[agent]\n"
                "timeout_sec = 180.0\n\n"
                "[environment]\n"
                "build_timeout_sec = 120.0\n"
                "cpus = 1\n"
                "memory_mb = 1024\n"
                "storage_mb = 2048\n"
            ),
            "instruction.md": (
                "# Add Rate-Limited Retry Helper Across Modules\n\n"
                "In `/workspace/pkg/retry.py`, implement `compute_backoff(attempt: int, base: float = 1.0, cap: float = 30.0) -> float`\n"
                "using exponential backoff `min(cap, base * (2 ** attempt))` (for attempt >= 0, raising ValueError if attempt < 0).\n"
                "Update `/workspace/pkg/client.py` so `RetryClient.next_delay(attempt)` delegates to `compute_backoff`.\n"
                "Ensure `python3 -m unittest discover -s /workspace` passes.\n"
            ),
            "environment/Dockerfile": (
                "FROM python:3.12-slim\n"
                "WORKDIR /workspace\n"
                "COPY app/ /workspace/\n"
            ),
            "environment/app/pkg/__init__.py": "",
            "environment/app/pkg/retry.py": (
                "def compute_backoff(attempt: int, base: float = 1.0, cap: float = 30.0) -> float:\n"
                "    raise NotImplementedError\n"
            ),
            "environment/app/pkg/client.py": (
                "class RetryClient:\n"
                "    def __init__(self, base: float = 2.0, cap: float = 10.0) -> None:\n"
                "        self.base = base\n"
                "        self.cap = cap\n\n"
                "    def next_delay(self, attempt: int) -> float:\n"
                "        return 0.0\n"
            ),
            "environment/app/test_retry.py": (
                "import unittest\n"
                "from pkg.retry import compute_backoff\n"
                "from pkg.client import RetryClient\n\n"
                "class TestRetry(unittest.TestCase):\n"
                "    def test_backoff(self):\n"
                "        self.assertEqual(compute_backoff(0, 1.0, 30.0), 1.0)\n"
                "        self.assertEqual(compute_backoff(3, 1.0, 30.0), 8.0)\n"
                "        self.assertEqual(compute_backoff(10, 1.0, 30.0), 30.0)\n"
                "        with self.assertRaises(ValueError):\n"
                "            compute_backoff(-1)\n\n"
                "    def test_client(self):\n"
                "        c = RetryClient(base=2.0, cap=10.0)\n"
                "        self.assertEqual(c.next_delay(0), 2.0)\n"
                "        self.assertEqual(c.next_delay(2), 8.0)\n"
                "        self.assertEqual(c.next_delay(5), 10.0)\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n"
            ),
            "tests/test.sh": (
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "mkdir -p /logs/verifier\n"
                "if python3 -m unittest discover -s /workspace; then\n"
                "  echo 1 > /logs/verifier/reward.txt\n"
                "else\n"
                "  echo 0 > /logs/verifier/reward.txt\n"
                "  exit 1\n"
                "fi\n"
            ),
        },
    }

    created: list[Path] = []
    for task_name, files in tasks.items():
        tdir = base / task_name
        for rel, content in files.items():
            dest = tdir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                dest.write_text(content, encoding="utf-8")
            if rel.endswith(".sh"):
                dest.chmod(0o755)
        created.append(tdir)
    with _CATALOG_LOCK:
        _SANITY_READY_DIRS.add(key)
    return created
