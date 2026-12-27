"""Isolated local 10k-trial API and SQLite load test. No live providers or datasets."""

import argparse
import concurrent.futures
import json
import os
import random
import resource
import tempfile
import threading
import time

from fastapi.testclient import TestClient

from ez_bench.analysis.latest import clear_latest_cache
from ez_bench.catalog import get_benchmark, get_preset
from ez_bench.config import BenchPaths
from ez_bench.models import RunRecord, TargetSpec, TrialMetrics, TrialRecord
from ez_bench.server import create_app
from ez_bench.stats import percentile
from ez_bench.telemetry.diagnostics import diagnose


def describe(values):
    return {f"p{q}_ms": round(percentile(values, q), 2) for q in (50, 95, 99)} | {"samples": len(values)}


# Local release budgets, measured in TestClient after one warm-up request.
# The latest-results miss deliberately drops its cache before each sample.
P95_BUDGET_MS = {
    "history": 100,
    "latest miss": 800,
    "latest hit": 100,
    "precision matrix": 100,
    "deep matrix": 150,
    "deep trials": 100,
    "deep compare": 150,
    "deep html": 250,
    "mixed runs/run-5/matrix?charts=true": 200,
    "mixed runs/run-5/trials?compact=true&limit=100": 200,
    "mixed v1/results/latest": 150,
    "mixed writes": 50,
}


def budget_failures(results):
    failures = [
        f"{key} exceeds {budget} ms p95"
        for key, budget in P95_BUDGET_MS.items()
        if results[key]["p95_ms"] > budget
    ]
    if results["deep trials"]["bytes"] > 128 * 1024:
        failures.append("Trial summary page exceeds 128 KiB")
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Exit nonzero on local release budget regressions"
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Performance verification requires Python assertions")
    rng = random.Random(20)
    results = {}
    os.environ["EZ_BENCH_EZ_CODE"] = "off"
    with tempfile.TemporaryDirectory(prefix="ez-assess-") as td:
        os.environ.update(HOME=td, EZ_BENCH_DATA_DIR=td + "/data", EZ_BENCH_CONFIG_DIR=td + "/config")
        app = create_app(paths=BenchPaths.resolve())
        with TestClient(app) as client:
            store = app.state.store
            start = time.perf_counter()
            count = 0
            for n, pname in enumerate(["balanced", "precision", "precision", "precision", "deep", "deep"]):
                rid = f"run-{n}"
                preset = get_preset(pname)
                targets = [
                    TargetSpec(
                        id=h,
                        name=h,
                        model="lab/sim",
                        harness=h,
                        provider_version="1.0.0",
                        binary_digest=h,
                        config_digest=h,
                    )
                    for h in (["opencode", "pi"] if n == 0 else ["opencode", "pi", "omp"])
                ]
                trials = []
                for bid, nt in preset.tasks_per_benchmark.items():
                    version = get_benchmark(bid).version
                    for j in range(nt):
                        for rep in range(preset.repeats):
                            for target in targets:
                                ok = rng.random() < 0.62
                                t = TrialRecord(
                                    id=f"t-{count}",
                                    run_id=rid,
                                    target_id=target.id,
                                    harness=target.harness,
                                    model=target.model,
                                    harness_version="1.0.0",
                                    task_id=f"task-{j}",
                                    task_checksum=f"hash-{bid}-{j}",
                                    dataset_version=version,
                                    benchmark_id=bid,
                                    metrics_version=2,
                                    repeat_index=rep,
                                    status="passed" if ok else "failed",
                                    failure_category="none" if ok else "model_test_fail",
                                    attempt=1,
                                    verifier_status="valid",
                                    telemetry_status="complete",
                                    termination_reason="completed",
                                    metrics=TrialMetrics(
                                        passed=ok,
                                        reward=float(ok),
                                        ttft_ms=30,
                                        tokens_per_sec=100,
                                        duration_sec=45,
                                        turns=5,
                                        completed_turns=5,
                                        measured_requests=5,
                                        ttft_samples=5,
                                        usage_samples=5,
                                        total_tokens=5000,
                                        usage_source="proxy",
                                        tool_calls=7,
                                    ),
                                    diff_excerpt="x" * 1024,
                                )
                                t.diagnostics = diagnose(t, "1.0.0")
                                trials.append(t)
                                count += 1
                store.create_run(
                    RunRecord(
                        id=rid,
                        name=pname,
                        status="completed",
                        preset=pname,
                        repeats=preset.repeats,
                        benchmarks=preset.benchmarks,
                        metrics_version=2,
                        targets_snapshot=targets,
                        target_ids=[t.id for t in targets],
                        finished_at=f"2026-01-0{n + 1}T00:00:00+00:00",
                        total_trials=len(trials),
                    )
                )
                store.bulk_create_trials(trials)

            assert count == 10000
            results["trials"] = count
            results["seed_seconds"] = round(time.perf_counter() - start, 3)

            def req(url):
                start = time.perf_counter()
                r = client.get("/api/" + url)
                ms = (time.perf_counter() - start) * 1000
                assert r.status_code == 200, r.status_code
                return ms, len(r.content)

            for label, url, iters in [
                ("history", "runs", 40),
                ("latest miss", "v1/results/latest", 20),
                ("latest hit", "v1/results/latest", 40),
                ("precision matrix", "runs/run-3/matrix?charts=true", 20),
                ("deep matrix", "runs/run-5/matrix?charts=true", 20),
                ("deep trials", "runs/run-5/trials?compact=true&limit=100", 20),
                ("deep compare", "compare-runs?run_ids=run-4,run-5&charts=true", 20),
                ("deep html", "runs/run-5/report.html", 20),
            ]:
                initial, _ = req(url)
                timings = []
                for _ in range(iters):
                    if label == "latest miss":
                        clear_latest_cache()
                    ms, size = req(url)
                    timings.append(ms)
                results[label] = describe(timings) | {"bytes": size, "initial_ms": round(initial, 2)}
            r0 = store.get_run("run-0")
            r0.status = type(r0.status).RUNNING
            store.save_run(r0)
            for url in (
                "v1/results/latest",
                "runs/run-5/matrix?charts=true",
                "runs/run-5/trials?compact=true&limit=100",
            ):
                req(url)
            stop = threading.Event()

            def writer(i):
                times = []
                while not stop.is_set():
                    t = time.perf_counter()
                    store.update_trial_stage(f"t-{i}", "agent-start", "2026-01-01T00:00:00+00:00")
                    store.append_event("run-0", "trial_stage", f"progress:{i}")
                    times.append((time.perf_counter() - t) * 1000)
                    stop.wait(1)
                return times

            def reader(url, iterations):
                data = []
                for _ in range(iterations):
                    data.append(req(url)[0])
                    time.sleep(0.04)
                return url, describe(data)

            with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
                workers = [pool.submit(writer, i) for i in range(4)]
                try:
                    q = [
                        pool.submit(reader, u, k)
                        for u, k in [
                            ("runs/run-5/matrix?charts=true", 200),
                            ("runs/run-5/trials?compact=true&limit=100", 200),
                            ("v1/results/latest", 200),
                        ]
                    ]
                    for f in q:
                        route, summary = f.result()
                        results["mixed " + route] = summary
                finally:
                    stop.set()
                times = [sample for worker in workers for sample in worker.result()]
                results["mixed writes"] = describe(times)
            if args.check:
                page = (
                    client.get("/api/runs/run-5/trials?compact=true&limit=100").raise_for_status().json()
                )
                assert page["total"] == 4320 and len(page["trials"]) == 100
                assert len({t["id"] for t in page["trials"]}) == 100
                results["budget_failures"] = budget_failures(results)
            results["rss_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(json.dumps(results), flush=True)
    if args.check and results["budget_failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
