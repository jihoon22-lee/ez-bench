"""100% web-parity Typer CLI for ez-bench."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Literal

import typer
import uvicorn

from ez_bench.analysis.replay import reanalyze
from ez_bench.artifacts.bundle import preflight
from ez_bench.catalog import list_benchmarks, list_presets
from ez_bench.config import BenchPaths
from ez_bench.ez_code_loader import discover_all_targets, link_target, load_yaml_targets, save_yaml_targets
from ez_bench.integrations.ez_code.client import EzCodeClient
from ez_bench.models import (
    ExecutionMode,
    GuardrailConfig,
    HarnessKind,
    ProfileMode,
    RunCreateRequest,
    TargetSpec,
    TimeoutPolicy,
)
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.report import render_static_html_report
from ez_bench.runner import export_offline_bundle, import_offline_bundle, prefetch_benchmark
from ez_bench.scheduler import RunScheduler
from ez_bench.server import create_app
from ez_bench.stats import build_comparison_matrix
from ez_bench.storage import BenchStore

app = typer.Typer(name="ez-bench", help="Model x Harness coding & agent benchmark suite.")
targets_app = typer.Typer(help="Discover and manage evaluation targets.")
benchmarks_app = typer.Typer(help="Inspect benchmarks and presets.")
bundle_app = typer.Typer(help="Export/import offline air-gap bundles.")

ez_app = typer.Typer(help="Read-only ez-code catalog and real-world aggregates.")
app.add_typer(ez_app, name="ez-code")
app.add_typer(targets_app, name="targets")
app.add_typer(benchmarks_app, name="benchmarks")
app.add_typer(bundle_app, name="bundle")


def _print_json(data) -> None:
    typer.echo(json.dumps(redact_obj(data), ensure_ascii=False, indent=2))


@ez_app.command("status")
def cli_ez_status() -> None:
    _print_json(asyncio.run(discover_all_targets(BenchPaths.resolve()))["ez_code_daemon"])


@ez_app.command("providers")
def cli_ez_providers() -> None:
    providers = asyncio.run(discover_all_targets(BenchPaths.resolve()))["providers"]
    _print_json([t.model_dump(mode="json") for t in providers])


@ez_app.command("usage")
def cli_ez_usage(
    days: int = 7,
    by: str = "provider",
    start: Annotated[str | None, typer.Option("--from")] = None,
    end: Annotated[str | None, typer.Option("--to")] = None,
    tz: str = "Asia/Seoul",
) -> None:
    try:
        _print_json(asyncio.run(EzCodeClient().usage(days=days, by=by, start=start, end=end, tz=tz)))
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc


@targets_app.command("link")
def cli_link(
    provider: str,
    model: str,
    target_id: Annotated[str, typer.Option("--id")],
    name: Annotated[str, typer.Option("--name")] = "",
) -> None:
    paths = BenchPaths.resolve()
    providers = asyncio.run(discover_all_targets(paths))["providers"]
    base = next((t for t in providers if t.ez_code_provider_id == provider or t.id == provider), None)
    if not base:
        raise typer.BadParameter("Unknown ez-code Provider")
    try:
        target = link_target(base, target_id, model, name)
        save_yaml_targets(
            paths.targets_yaml,
            [t for t in load_yaml_targets(paths.targets_yaml) if t.id != target_id] + [target],
        )
        typer.echo(f"Linked {target.id}")
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc


@targets_app.command("delete")
def cli_delete_target(target_id: str) -> None:
    paths = BenchPaths.resolve()
    targets = load_yaml_targets(paths.targets_yaml)
    kept = [t for t in targets if t.id != target_id]
    if len(kept) == len(targets):
        raise typer.BadParameter("Unknown YAML target")
    save_yaml_targets(paths.targets_yaml, kept)
    typer.echo(f"Removed {target_id}")


@targets_app.command("list")
def cli_targets_list(
    probe_models: Annotated[bool, typer.Option("--probe-models", help="Probe CLI models read-only")] = False,
    json_out: Annotated[bool, typer.Option("--json", help="Output JSON")] = False,
) -> None:
    paths = BenchPaths.resolve()
    info = asyncio.run(discover_all_targets(paths, probe_models=probe_models))
    if json_out:
        info.pop("providers")
        _print_json({**info, "targets": [t.model_dump(mode="json") for t in info["targets"]]})
        return
    typer.echo(f"ez-code root : {info['ez_code_instance_root'] or '(not detected)'}")
    typer.echo(f"ez-code live : {'connected' if info['ez_code_daemon']['connected'] else 'offline'}")
    typer.echo(f"targets.yaml : {info['targets_yaml']}\n")
    for t in info["targets"]:
        bin_status = f"OK ({t.binary_glibc_max or 'elf'})" if t.binary_exists else "MISSING"
        typer.echo(
            f"  - {t.id:<26} | {t.harness.value:<8} | {t.model:<28} | src={t.source:<14} | bin={bin_status}"
        )


@targets_app.command("add")
def cli_targets_add(
    target_id: Annotated[str, typer.Option("--id")],
    name: Annotated[str, typer.Option("--name")],
    harness: Annotated[HarnessKind, typer.Option("--harness")],
    model: Annotated[str, typer.Option("--model")],
    executable: Annotated[str, typer.Option("--executable")] = "",
    base_url: Annotated[str | None, typer.Option("--base-url")] = None,
    api_key_env: Annotated[str | None, typer.Option("--api-key-env")] = None,
    concurrency: Annotated[int, typer.Option("--concurrency")] = 2,
    rpm_limit: Annotated[int | None, typer.Option("--rpm-limit")] = None,
) -> None:
    paths = BenchPaths.resolve()
    paths.ensure_dirs()
    existing = [t for t in load_yaml_targets(paths.targets_yaml) if t.id != target_id]
    new_t = TargetSpec(
        id=target_id,
        name=name,
        harness=harness,
        model=model,
        executable=executable,
        source="yaml",
        base_url=base_url,
        api_key_env=api_key_env,
        concurrency=concurrency,
        rpm_limit=rpm_limit,
    )
    existing.append(new_t)
    save_yaml_targets(paths.targets_yaml, existing)
    typer.echo(f"Saved target '{target_id}' -> {paths.targets_yaml}")


@benchmarks_app.command("list")
def cli_benchmarks_list() -> None:
    paths = BenchPaths.resolve()
    for b in list_benchmarks(paths):
        cache_lbl = f"cached({b.cached_task_count})" if b.cached else "not-cached"
        typer.echo(f"  - {b.id:<22} | P{b.phase} | {b.harbor_dataset:<26} | {cache_lbl:<14} | {b.name}")


@app.command("presets")
def cli_presets() -> None:
    for p in list_presets():
        typer.echo(f"  - {p.id:<10} | repeats={p.repeats} | tasks~{p.target_total_tasks:<4} | {p.name}")


@app.command("prefetch")
def cli_prefetch(
    benchmark_id: str,
    pull_images: Annotated[bool, typer.Option("--pull-images", help="Also build/pull Docker images")] = False,
) -> None:
    paths = BenchPaths.resolve()
    paths.ensure_dirs()
    res = prefetch_benchmark(benchmark_id, paths, pull_images=pull_images)
    typer.echo(json.dumps(res, indent=2, ensure_ascii=False))


@app.command("doctor")
def cli_doctor(
    offline: Annotated[bool, typer.Option("--offline")] = False,
    benchmarks: Annotated[list[str] | None, typer.Option("--benchmark", "-b")] = None,
    task_ids: Annotated[list[str] | None, typer.Option("--task-id")] = None,
) -> None:
    """Check cache, image and runtime readiness before launching a model."""
    result = preflight(BenchPaths.resolve(), benchmarks or ["ez-sanity"], task_ids, verify_runtime=offline)
    _print_json(result)
    if not result["ready"]:
        raise typer.Exit(code=1)


@bundle_app.command("export")
def cli_bundle_export(
    output: Path,
    benchmarks: Annotated[list[str], typer.Option("--benchmark", "-b")],
    docker_images: Annotated[list[str] | None, typer.Option("--image")] = None,
    prepare_images: Annotated[bool, typer.Option("--prepare-images")] = False,
    task_ids: Annotated[list[str] | None, typer.Option("--task-id")] = None,
) -> None:
    paths = BenchPaths.resolve()
    res = export_offline_bundle(
        output,
        paths,
        benchmarks=benchmarks,
        include_docker_images=docker_images,
        prepare_images=prepare_images,
        task_ids=task_ids,
    )
    typer.echo(json.dumps(res, indent=2, ensure_ascii=False))


@bundle_app.command("import")
def cli_bundle_import(
    bundle_path: Path, sha256: Annotated[str | None, typer.Option("--sha256")] = None
) -> None:
    paths = BenchPaths.resolve()
    res = import_offline_bundle(bundle_path, paths, sha256)
    typer.echo(json.dumps(res, indent=2, ensure_ascii=False))


@app.command("run")
def cli_run(
    targets: Annotated[list[str], typer.Option("--target", "-t", help="Target IDs to evaluate")],
    preset: Annotated[str, typer.Option("--preset", "-p")] = "sanity",
    benchmarks: Annotated[list[str] | None, typer.Option("--benchmark", "-b")] = None,
    repeats: Annotated[int | None, typer.Option("--repeats", "-r")] = None,
    profile: Annotated[ProfileMode, typer.Option("--profile")] = ProfileMode.STOCK,
    thinking: Annotated[str | None, typer.Option("--thinking")] = None,
    pin_single_model: Annotated[bool, typer.Option("--pin-single-model/--no-pin-single-model")] = True,
    mode: Annotated[Literal["harbor_offline", "mock"], typer.Option("--mode")] = "harbor_offline",
    models: Annotated[list[str] | None, typer.Option("--model", help="Repeat TARGET=PROVIDER/MODEL")] = None,
    strengths: Annotated[list[str] | None, typer.Option("--target-thinking", help="TARGET=LEVEL")] = None,
    proxy: Annotated[bool, typer.Option("--proxy/--no-proxy")] = True,
    strict_metering: Annotated[bool, typer.Option("--strict-metering")] = False,
    concurrency: Annotated[int, typer.Option("--concurrency")] = 2,
    timeout_sec: Annotated[int | None, typer.Option("--timeout-sec", min=1)] = None,
    timeout_policy: Annotated[TimeoutPolicy | None, typer.Option("--timeout-policy")] = None,
    timeout_multiplier: Annotated[float, typer.Option("--timeout-multiplier")] = 1.0,
    max_tasks: Annotated[int | None, typer.Option("--max-tasks", min=1)] = None,
    task_ids: Annotated[list[str] | None, typer.Option("--task-id")] = None,
    offline: Annotated[bool, typer.Option("--offline")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    name: Annotated[str, typer.Option("--name")] = "",
) -> None:
    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    scheduler = RunScheduler(paths=paths, store=store)

    async def _go() -> None:
        discovered = await discover_all_targets(paths)
        overrides: dict[str, list[str]] = {}
        for model in models or []:
            tid, _, mid = model.partition("=")
            if tid not in targets or not mid:
                raise typer.BadParameter("--model requires TARGET=PROVIDER/MODEL")
            overrides.setdefault(tid, []).append(mid)
        levels = {}
        for entry in strengths or []:
            tid, _, level = entry.partition("=")
            if tid not in targets or not level:
                raise typer.BadParameter("--target-thinking requires TARGET=LEVEL")
            levels[tid] = level
        req = RunCreateRequest(
            name=name,
            max_tasks_per_benchmark=max_tasks,
            task_ids=task_ids or [],
            model_overrides=overrides,
            thinking_overrides=levels,
            target_ids=targets,
            preset=preset,
            benchmarks=benchmarks or [],
            repeats=repeats,
            profile_mode=profile,
            thinking_level=thinking,
            pin_single_model=pin_single_model,
            execution_mode=ExecutionMode(mode),
            guardrails=GuardrailConfig(
                default_concurrency=concurrency,
                timeout_policy=timeout_policy
                or (
                    TimeoutPolicy.HARD_CAP
                    if timeout_sec
                    else TimeoutPolicy.MULTIPLIER
                    if timeout_multiplier != 1
                    else TimeoutPolicy.TASK_DEFAULT
                ),
                timeout_multiplier=timeout_multiplier,
                task_timeout_sec=timeout_sec or 600,
                block_container_internet=offline,
                use_metering_proxy=proxy,
                strict_metering=strict_metering,
            ),
        )
        if dry_run:
            _, preview = scheduler.plan_run(req, discovered["targets"])
            _print_json(preview)
            if not preview["ready"]:
                raise typer.Exit(code=1)
            return
        run = scheduler.create_run(req, discovered["targets"])
        typer.echo(f"Created {run.id}: {run.total_trials} trials")
        final = await scheduler.execute_run(run.id)
        trials = store.list_trials(final.id)
        matrix = build_comparison_matrix(final, trials)
        typer.echo(
            f"\nFinished {final.id} [{final.status.value}] · "
            f"Pass {final.passed_trials}/{final.total_trials} · InfraErr {final.infra_error_trials}"
        )
        for c in matrix.overall_by_target:
            typer.echo(
                f"  {c.target_name:<28} | pass={c.pass_rate * 100:5.1f}% [{c.wilson_low * 100:.1f},{c.wilson_high * 100:.1f}] "
                f"| mean@k={c.mean_at_k * 100:5.1f}% | avg={c.avg_duration_sec:5.1f}s | tax={c.avg_system_prompt_bytes / 1024:4.1f}KB"
            )

    try:
        asyncio.run(_go())
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        scheduler.shutdown()
        store.close()


@app.command("retry")
def cli_retry(
    run_id: str,
    infra_only: Annotated[bool, typer.Option("--infra-only/--all-failed")] = True,
) -> None:
    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    scheduler = RunScheduler(paths=paths, store=store)
    try:
        res = scheduler.retry_run(run_id, infra_only=infra_only, auto_start=False)
        typer.echo(f"Reset {res['reset_count']} trials on {run_id}; executing...")
        if res["reset_count"] > 0:
            asyncio.run(scheduler.execute_run(run_id))
    finally:
        scheduler.shutdown()
        store.close()


@app.command("reanalyze")
def cli_reanalyze(run_id: str) -> None:
    """Rebuild telemetry from a finished legacy Run without model calls."""
    store = BenchStore(BenchPaths.resolve())
    try:
        analysis = reanalyze(store, run_id)
        typer.echo(f"{analysis.id}: {analysis.passed_trials}/{analysis.total_trials} passed")
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    finally:
        store.close()


@app.command("status")
def cli_status(run_id: str | None = None) -> None:
    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    try:
        if run_id:
            run = store.get_run(run_id)
            if run is None:
                raise typer.Exit(code=1)
            typer.echo(run.model_dump_json(indent=2))
        else:
            for r in store.list_runs(limit=20):
                typer.echo(
                    f"  {r.id} | {r.status.value:<9} | {r.preset:<9} | "
                    f"{r.completed_trials}/{r.total_trials} (pass={r.passed_trials}, infra={r.infra_error_trials}) | {r.name}"
                )
    finally:
        store.close()


@app.command("report")
def cli_report(
    run_id: str,
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    try:
        run = store.get_run(run_id)
        if run is None:
            typer.echo(f"Run not found: {run_id}", err=True)
            raise typer.Exit(code=1)
        trials = store.list_trials(run_id)
        matrix = build_comparison_matrix(run, trials)
        html_doc = render_static_html_report(run, matrix, trials)
        dest = output or (paths.reports_dir / f"{run.id}.html")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(html_doc, encoding="utf-8")
        typer.echo(f"Wrote zero-CDN HTML report -> {dest}")
    finally:
        store.close()


@app.command("serve")
def cli_serve(
    host: Annotated[str, typer.Option("--host")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port")] = 8765,
) -> None:
    fastapi_app = create_app()
    uvicorn.run(fastapi_app, host=host, port=port, log_level="info")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
