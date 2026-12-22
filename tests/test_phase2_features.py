"""Phase 2 tests: stratified sampling, bootstrap CI, read-only ez-code, compare-task, and bundle API."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from ez_bench.catalog import benchmark_cache_dir, discover_cached_tasks
from ez_bench.config import BenchPaths
from ez_bench.models import (
    HarnessKind,
    TargetSpec,
)
from ez_bench.sampling import stratified_sample_tasks, task_stratum_key
from ez_bench.server import create_app
from ez_bench.stats import paired_bootstrap_delta_ci


def test_stratified_sampling_balances_strata_deterministically(tmp_path: Path) -> None:
    dirs: list[Path] = []
    for lang in ("python", "go", "rust"):
        for idx in range(5):
            d = tmp_path / f"{lang}-ex-{idx}"
            d.mkdir()
            (d / "task.toml").write_text(
                f'version = "1.0"\n[metadata]\nlanguage = "{lang}"\ndifficulty = "medium"\n',
                encoding="utf-8",
            )
            dirs.append(d)

    s1 = stratified_sample_tasks(dirs, 6, seed=42)
    s2 = stratified_sample_tasks(dirs, 6, seed=42)
    assert [p.name for p in s1] == [p.name for p in s2]
    assert len(s1) == 6
    strata_counts: dict[str, int] = {}
    for p in s1:
        k = task_stratum_key(p)
        strata_counts[k] = strata_counts.get(k, 0) + 1
    # Exactly 2 tasks from each of the 3 languages
    assert list(strata_counts.values()) == [2, 2, 2]


def test_nested_harbor_export_layout_discovery(tmp_path: Path) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    nested = benchmark_cache_dir(paths, "terminal-bench") / "terminal-bench" / "tb-sample-01"
    nested.mkdir(parents=True)
    (nested / "task.toml").write_text('version = "1.0"\n', encoding="utf-8")

    found = discover_cached_tasks(paths, "terminal-bench")
    assert [p.name for p in found] == ["tb-sample-01"]


def test_paired_bootstrap_delta_ci_bounds() -> None:
    lo, hi = paired_bootstrap_delta_ci([1.0] * 10 + [0.0] * 2, seed=42)
    assert lo > 0.5
    assert hi <= 1.0
    lo2, hi2 = paired_bootstrap_delta_ci([1.0, -1.0] * 10, seed=42)
    assert lo2 <= 0.0 <= hi2


def test_daemon_is_read_only(tmp_path: Path) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    with TestClient(create_app(paths=paths)) as client:
        res = client.post("/api/runs", json={"target_ids": ["demo"], "execution_mode": "ez_code_daemon"})
        assert res.status_code in (400, 422)
        assert not client.get("/api/runs").json()["runs"]


def test_compare_task_and_bundle_rest_endpoints(tmp_path: Path) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    app = create_app(paths=paths, ez_code_root=tmp_path / "none", daemon_url=None)

    with TestClient(app) as client:
        for tid, h in (("t-oc", HarnessKind.OPENCODE), ("t-omp", HarnessKind.OMP)):
            client.post(
                "/api/targets",
                json=TargetSpec(id=tid, name=tid, harness=h, model="pics/PICS LLM").model_dump(mode="json"),
            )

        r = client.post(
            "/api/runs?autostart=false",
            json={
                "name": "Compare Test",
                "target_ids": ["t-oc", "t-omp"],
                "preset": "sanity",
                "execution_mode": "mock",
            },
        )
        run_id = r.json()["run"]["id"]
        asyncio.run(app.state.scheduler.execute_run(run_id))

        cmp_res = client.get(
            f"/api/runs/{run_id}/compare-task",
            params={"benchmark_id": "ez-sanity", "task_id": "sanity-01-fix-parser"},
        )
        assert cmp_res.status_code == 200
        assert len(cmp_res.json()["entries"]) == 2

        bundle_path = str(tmp_path / "out.tar.gz")
        exp = client.post(
            "/api/bundles/export",
            json={"output_path": bundle_path, "benchmarks": ["ez-sanity"]},
        )
        assert exp.status_code == 200
        assert Path(bundle_path).is_file()

        imp = client.post("/api/bundles/import", json={"bundle_path": bundle_path})
        assert imp.status_code == 200
