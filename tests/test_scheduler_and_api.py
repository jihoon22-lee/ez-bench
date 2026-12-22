"""End-to-end tests for FastAPI REST/SSE, RunScheduler, retry --infra-only, and air-gap bundles."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from ez_bench.catalog import ensure_builtin_sanity_tasks
from ez_bench.config import BenchPaths
from ez_bench.models import HarnessKind, TargetSpec
from ez_bench.runner import export_offline_bundle, import_offline_bundle
from ez_bench.server import create_app


def test_api_full_mock_run_matrix_trace_and_html_report(tmp_path: Path) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    app = create_app(paths=paths, ez_code_root=tmp_path / "nonexistent", daemon_url=None)

    with TestClient(app) as client:
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json()["ok"] is True

        # Register 3 targets (opencode, pi, omp on pics/PICS LLM)
        for tid, harness in (
            ("pics-opencode", HarnessKind.OPENCODE),
            ("pics-pi", HarnessKind.PI),
            ("pics-omp", HarnessKind.OMP),
        ):
            r = client.post(
                "/api/targets",
                json=TargetSpec(
                    id=tid,
                    name=f"{harness.value} · PICS LLM",
                    harness=harness,
                    model="pics/PICS LLM",
                ).model_dump(mode="json"),
            )
            assert r.status_code == 200

        # Launch a balanced mock run (Terminal-Bench + Aider Polyglot, capped via max_tasks_per_benchmark)
        create = client.post(
            "/api/runs?autostart=false",
            json={
                "name": "PICS 3-Harness Comparison",
                "target_ids": ["pics-opencode", "pics-pi", "pics-omp"],
                "preset": "balanced",
                "max_tasks_per_benchmark": 4,
                "repeats": 2,
                "execution_mode": "mock",
            },
        )
        assert create.status_code == 200
        run_id = create.json()["run"]["id"]
        assert create.json()["run"]["total_trials"] == 3 * 2 * 4 * 2  # 48 trials

        # Run to completion directly through scheduler
        final = asyncio.run(app.state.scheduler.execute_run(run_id))
        assert final.status.value == "completed"
        assert final.completed_trials == 48

        # Matrix endpoint returns all 3 targets + pairwise McNemar comparisons
        mat = client.get(f"/api/runs/{run_id}/matrix")
        assert mat.status_code == 200
        mdata = mat.json()
        assert len(mdata["overall_by_target"]) == 3
        assert len(mdata["pairwise"]) >= 3

        # Trace inspection works for any trial
        trials = client.get(f"/api/runs/{run_id}/trials").json()["trials"]
        assert len(trials) == 48
        trace = client.get(f"/api/runs/{run_id}/trials/{trials[0]['id']}/trace")
        assert trace.status_code == 200
        assert len(trace.json()["events"]) >= 1

        # Static HTML report works with zero CDN
        rep = client.get(f"/api/runs/{run_id}/report.html")
        assert rep.status_code == 200
        assert "PICS 3-Harness Comparison" in rep.text
        assert "https://" not in rep.text

        # If any infra errors were simulated, retry --infra-only resets them cleanly
        if final.infra_error_trials > 0:
            retry_res = client.post(f"/api/runs/{run_id}/retry?infra_only=true")
            assert retry_res.status_code == 200
            assert retry_res.json()["reset_count"] == final.infra_error_trials


def test_airgap_bundle_export_and_import_roundtrip(tmp_path: Path) -> None:
    src_paths = BenchPaths.resolve(data_dir=tmp_path / "src_data", config_dir=tmp_path / "src_cfg")
    src_paths.ensure_dirs()
    ensure_builtin_sanity_tasks(src_paths)

    bundle_file = tmp_path / "ez-bench-bundle.tar.gz"
    exp = export_offline_bundle(bundle_file, src_paths, benchmarks=["ez-sanity"])
    assert bundle_file.is_file()
    assert len(exp["manifest"]["benchmarks"]["ez-sanity"]) == 3

    dst_paths = BenchPaths.resolve(data_dir=tmp_path / "dst_data", config_dir=tmp_path / "dst_cfg")
    imp = import_offline_bundle(bundle_file, dst_paths)
    assert len(imp["manifest"]["benchmarks"]["ez-sanity"]) == 3
    assert (dst_paths.cache_dir / "datasets" / "ez-sanity" / "sanity-01-fix-parser" / "task.toml").is_file()
