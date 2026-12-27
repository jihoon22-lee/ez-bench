"""100% web-parity Typer CLI for ez-bench."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Literal

import httpx
import typer
import uvicorn

from ez_bench.analysis.compare import compare_runs
from ez_bench.analysis.latest import Harness, latest_results
from ez_bench.analysis.replay import reanalyze
from ez_bench.artifacts.bundle import preflight
from ez_bench.catalog import discover_cached_tasks, get_benchmark, list_benchmarks, list_presets
from ez_bench.config import BenchPaths
from ez_bench.execution.experiments import (
    delete_template,
    load_template,
    recipe,
    save_template,
    template_names,
)
from ez_bench.execution.manifest import manifest
from ez_bench.ez_code_loader import discover_all_targets, link_target, load_yaml_targets, save_yaml_targets
from ez_bench.integrations.ez_code.mappings import change_mapping, mappings
from ez_bench.integrations.ez_code.usage import usage_summary
from ez_bench.models import (
    ExecutionMode,
    GuardrailConfig,
    HarnessKind,
    ProfileMode,
    RunCreateRequest,
    RunStatus,
    TargetSpec,
    TimeoutPolicy,
    TrialStatus,
)
from ez_bench.redaction import redact_obj, redact_text, server_log_config
from ez_bench.report import render_comparison_report, render_static_html_report, summary_line
from ez_bench.runner import export_offline_bundle, import_offline_bundle, prefetch_benchmark
from ez_bench.scheduler import RunScheduler
from ez_bench.server import create_app
from ez_bench.stats import build_comparison_matrix
from ez_bench.storage import BenchStore

app = typer.Typer(name="ez-bench", help="Model x Harness coding & agent benchmark suite.")
targets_app = typer.Typer(help="Discover and manage evaluation targets.")
benchmarks_app = typer.Typer(help="Inspect benchmarks and presets.")
bundle_app = typer.Typer(help="Export/import offline air-gap bundles.")

results_app = typer.Typer(help="Read completed Harbor results.")
app.add_typer(results_app, name="results")

ez_app = typer.Typer(help="Read-only ez-code catalog and real-world aggregates.")
app.add_typer(ez_app, name="ez-code")
mapping_app = typer.Typer(help="Local navigation hints for historical Provider IDs.")
ez_app.add_typer(mapping_app, name="mappings")
app.add_typer(targets_app, name="targets")
app.add_typer(benchmarks_app, name="benchmarks")
app.add_typer(bundle_app, name="bundle")


def _print_json(data) -> None:
    typer.echo(json.dumps(redact_obj(data), ensure_ascii=False, indent=2))


SERVER = "http://127.0.0.1:8785"


def _post(server: str, endpoint: str, payload: dict | None = None):
    try:
        with httpx.Client(base_url=server, timeout=120, trust_env=False) as client:
            response = client.post(endpoint, json=payload)
            if response.is_error:
                raise typer.BadParameter(
                    redact_text(str(response.json().get("detail", response.status_code)))
                )
            return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise typer.BadParameter("서버 주소와 실행 상태를 확인하세요.") from exc


@results_app.command("latest")
def cli_latest(
    provider_id: str | None = None,
    harness: Harness | None = None,
    model: str | None = None,
    thinking: str | None = None,
    profile: ProfileMode = ProfileMode.STOCK,
    benchmark_id: str | None = None,
) -> None:
    """Latest results per combination. Omitted thinking matches the native default only."""
    _print_json(
        latest_results(
            BenchPaths.resolve().db_path,
            provider_id=provider_id,
            harness=harness,
            model=model,
            thinking=thinking,
            profile=profile,
            benchmark_id=benchmark_id,
        )
    )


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
    provider_id: str | None = None,
    model_id: str | None = None,
    thinking: str | None = None,
    profile: ProfileMode = ProfileMode.STOCK,
    benchmark_id: str | None = None,
) -> None:
    """Compare aggregates using --by provider, model, or provider_model.

    For provider_model, specify both --provider-id and --model-id or omit both.
    """
    try:
        _print_json(
            asyncio.run(
                usage_summary(
                    BenchPaths.resolve(),
                    days=days,
                    by=by,
                    start=start,
                    end=end,
                    tz=tz,
                    provider_id=provider_id,
                    model_id=model_id,
                    thinking=thinking,
                    profile=profile,
                    benchmark_id=benchmark_id,
                )
            )
        )
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc


def _mapping_command(provider_id: str | None = None, target_id: str | None = None):
    paths = BenchPaths.resolve()
    try:
        targets = asyncio.run(discover_all_targets(paths))["targets"] if target_id is not None else None
        rows = (
            mappings(paths)
            if provider_id is None
            else change_mapping(paths, provider_id, target_id, targets=targets)
        )
        _print_json({"mappings": rows})
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc


@mapping_app.command("list")
def cli_mappings():
    _mapping_command()


@mapping_app.command("add")
def cli_add_mapping(provider_id: str, target_id: str):
    _mapping_command(provider_id, target_id)


@mapping_app.command("remove")
def cli_remove_mapping(provider_id: str):
    _mapping_command(provider_id)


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
    independent: Annotated[bool, typer.Option("--independent")] = False,
    probe_models: Annotated[bool, typer.Option("--probe-models", help="Probe CLI models read-only")] = False,
    json_out: Annotated[bool, typer.Option("--json", help="Output JSON")] = False,
) -> None:
    paths = BenchPaths.resolve()
    info = asyncio.run(discover_all_targets(paths, probe_models=probe_models, independent=independent))
    if json_out:
        info.pop("providers")
        _print_json({**info, "targets": [t.model_dump(mode="json") for t in info["targets"]]})
        return
    typer.echo(f"ez-code root : {info['ez_code_instance_root'] or '(not detected)'}")
    typer.echo(f"ez-code live : {'connected' if info['ez_code_daemon']['connected'] else 'offline'}")
    typer.echo(f"targets.yaml : {info['targets_yaml']}\n")
    for t in info["targets"]:
        bin_status = (
            "UNAVAILABLE"
            if t.catalog_state == "unavailable"
            else f"OK ({t.binary_glibc_max or 'elf'})"
            if t.binary_exists
            else "MISSING"
        )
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
    try:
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
    except ValueError as exc:
        raise typer.BadParameter("타깃 ID, 모델, 주소와 API 키 환경변수 이름을 확인하세요.") from exc
    typer.echo(f"Saved target '{target_id}' -> {paths.targets_yaml}")


@benchmarks_app.command("list")
def cli_benchmarks_list() -> None:
    paths = BenchPaths.resolve()
    for b in list_benchmarks(paths):
        cache_lbl = f"cached({b.cached_task_count})" if b.cached else "not-cached"
        typer.echo(f"  - {b.id:<22} | P{b.phase} | {b.harbor_dataset:<26} | {cache_lbl:<14} | {b.name}")


@benchmarks_app.command("tasks")
def cli_tasks(benchmark_id: str) -> None:
    if not get_benchmark(benchmark_id):
        raise typer.BadParameter("Unknown benchmark")
    _print_json([p.name for p in discover_cached_tasks(BenchPaths.resolve(), benchmark_id)])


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
    _print_json(res)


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
    _print_json(res)


@bundle_app.command("import")
def cli_bundle_import(
    bundle_path: Path, sha256: Annotated[str | None, typer.Option("--sha256")] = None
) -> None:
    paths = BenchPaths.resolve()
    res = import_offline_bundle(bundle_path, paths, sha256)
    _print_json(res)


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
    seed: int = 42,
    environment_notes: str = "",
    strengths: Annotated[list[str] | None, typer.Option("--target-thinking", help="TARGET=LEVEL")] = None,
    proxy: Annotated[bool, typer.Option("--proxy/--no-proxy")] = True,
    strict_metering: Annotated[bool, typer.Option("--strict-metering")] = False,
    max_infra_retries: Annotated[int, typer.Option("--max-infra-retries", min=0, max=10)] = 3,
    concurrency: Annotated[int, typer.Option("--concurrency")] = 2,
    timeout_sec: Annotated[int | None, typer.Option("--timeout-sec", min=1)] = None,
    timeout_policy: Annotated[TimeoutPolicy | None, typer.Option("--timeout-policy")] = None,
    timeout_multiplier: Annotated[float, typer.Option("--timeout-multiplier")] = 1.0,
    max_tasks: Annotated[int | None, typer.Option("--max-tasks", min=1)] = None,
    task_ids: Annotated[list[str] | None, typer.Option("--task-id")] = None,
    offline: Annotated[bool, typer.Option("--offline")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    server: Annotated[str | None, typer.Option("--server", help="Submit to an existing web server")] = None,
    name: Annotated[str, typer.Option("--name")] = "",
) -> None:
    paths = BenchPaths.resolve()
    store = None if server else BenchStore(paths)
    scheduler = RunScheduler(paths=paths, store=store) if store else None

    async def _go() -> None:
        overrides: dict[str, list[str]] = {}
        for model in models or []:
            tid, _, mid = model.partition("=")
            if tid not in targets or not mid:
                raise typer.BadParameter("--model requires TARGET=PROVIDER/MODEL")
            overrides.setdefault(tid, []).append(mid)
        levels: dict[str, list[str]] = {}
        for entry in strengths or []:
            tid, _, level = entry.partition("=")
            if tid not in targets or not level:
                raise typer.BadParameter("--target-thinking requires TARGET=LEVEL")
            levels.setdefault(tid, []).append(level)
        req = RunCreateRequest(
            name=name,
            max_tasks_per_benchmark=max_tasks,
            seed=seed,
            environment_notes=environment_notes,
            task_ids=task_ids or [],
            model_overrides=overrides,
            thinking_levels=levels,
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
                max_infra_retries=max_infra_retries,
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
        if server:
            response = _post(
                server, "/api/runs/preview" if dry_run else "/api/runs", req.model_dump(mode="json")
            )
            _print_json(response)
            if dry_run and not response["ready"]:
                raise typer.Exit(code=1)
            return
        assert scheduler and store
        discovered = await discover_all_targets(paths, target_ids=req.target_ids)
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
            typer.echo(redact_text(summary_line(c)))
        for t in trials:
            if t.diagnostics and t.diagnostics.warning_codes:
                codes = ", ".join(t.diagnostics.warning_codes)
                typer.echo(redact_text(f"{t.id} · {t.status.value} · 경고 {codes}"))

    try:
        asyncio.run(_go())
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        if scheduler and store:
            scheduler.shutdown()
            store.close()


templates_app = typer.Typer(help="Save and reuse local experiment settings.")
app.add_typer(templates_app, name="templates")


@templates_app.command("list")
def cli_templates():
    _print_json(template_names(BenchPaths.resolve()))


@templates_app.command("show")
def cli_template(name: str):
    try:
        _print_json(load_template(BenchPaths.resolve(), name).model_dump(mode="json"))
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc


@templates_app.command("save")
def cli_save_template(name: str, run_id: str):
    """Save settings for an exact rerun of the source tasks."""
    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    try:
        req = recipe(store, run_id)
        save_template(paths, name, req)
        typer.echo(redact_text(name))
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        store.close()


@templates_app.command("delete")
def cli_delete_template(name: str):
    try:
        delete_template(BenchPaths.resolve(), name)
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc


@app.command("rerun")
def cli_rerun(
    run_id: Annotated[str | None, typer.Argument()] = None,
    template: str | None = None,
    targets: Annotated[list[str] | None, typer.Option("--target", "-t")] = None,
    models: Annotated[list[str] | None, typer.Option("--model")] = None,
    thinking: Annotated[list[str] | None, typer.Option("--thinking")] = None,
    task_ids: Annotated[list[str] | None, typer.Option("--task-id")] = None,
    benchmarks: Annotated[list[str] | None, typer.Option("--benchmark", "-b")] = None,
    repeats: Annotated[int | None, typer.Option(min=1, max=10)] = None,
    dry_run: bool = False,
    server: str | None = None,
):
    """Clone an original task cohort or start from a saved template."""
    if bool(run_id) == bool(template):
        raise typer.BadParameter("원본 실행 ID 또는 --template 중 하나를 선택하세요.")
    paths = BenchPaths.resolve()
    store = BenchStore(paths) if not server else None
    scheduler = RunScheduler(paths=paths, store=store) if store else None
    try:
        if server:
            from urllib.parse import quote

            endpoint = (
                f"/api/runs/{quote(run_id, safe='')}/recipe"
                if run_id
                else f"/api/templates/{quote(template, safe='')}"
            )
            response = httpx.get(server.rstrip("/") + endpoint, timeout=20, trust_env=False)
            if not response.is_success:
                raise ValueError("실행 설정을 불러오지 못했습니다.")
            req = RunCreateRequest.model_validate(response.json())
        else:
            req = recipe(store, run_id) if run_id else load_template(paths, template)
        if targets:
            req.target_ids = targets
            for choices in (req.model_overrides, req.thinking_levels, req.thinking_overrides):
                for key in list(choices):
                    if key not in targets:
                        del choices[key]
        if models:
            req.model_overrides = {tid: models for tid in req.target_ids}
        if thinking:
            req.thinking_levels = {tid: thinking for tid in req.target_ids}
        req.repeats = repeats or req.repeats
        req.task_ids = task_ids or req.task_ids
        req.benchmarks = benchmarks or req.benchmarks
        if server:
            response = _post(
                server, "/api/runs/preview" if dry_run else "/api/runs", req.model_dump(mode="json")
            )
            _print_json(response)
            if dry_run and not response["ready"]:
                raise typer.Exit(1)
            return

        async def launch():
            discovered = await discover_all_targets(paths, target_ids=req.target_ids)
            if dry_run:
                _, preview = scheduler.plan_run(req, discovered["targets"])
                _print_json(preview)
                if not preview["ready"]:
                    raise typer.Exit(1)
                return
            run = scheduler.create_run(req, discovered["targets"])
            typer.echo(run.id)
            result = await scheduler.execute_run(run.id)
            _print_json(result.public_record())

        asyncio.run(launch())
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        if scheduler:
            scheduler.shutdown()
        if store:
            store.close()


@app.command("retry")
def cli_retry(
    run_id: str,
    infra_only: Annotated[bool, typer.Option("--infra-only/--all-failed")] = True,
    server: str | None = None,
) -> None:
    if server:
        _print_json(_post(server, f"/api/runs/{run_id}/retry?infra_only={str(infra_only).lower()}"))
        return
    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    scheduler = RunScheduler(paths=paths, store=store)
    try:
        res = scheduler.retry_run(run_id, infra_only=infra_only, auto_start=False)
        typer.echo(f"{res['run_id']} · 재시도 {res['reset_count']}건")
        if res["reset_count"] > 0:
            asyncio.run(scheduler.execute_run(res["run_id"]))
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        scheduler.shutdown()
        store.close()


@app.command("reanalyze")
def cli_reanalyze(run_id: str) -> None:
    """Create a diagnostic copy of a finished v1 or v2 Run without model calls."""
    store = BenchStore(BenchPaths.resolve())
    try:
        analysis = reanalyze(store, run_id)
        typer.echo(f"{analysis.id}: {analysis.passed_trials}/{analysis.total_trials} passed")
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        store.close()


@app.command("status")
def cli_status(
    run_id: str | None = None,
    q: str = "",
    status: RunStatus | None = None,
    favorite: bool = False,
    baseline: bool = False,
    tag: str = "",
    family: str = "",
    limit: Annotated[int, typer.Option(min=1)] = 20,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    json_out: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    try:
        if run_id:
            run = store.get_run(run_id)
            if run is None:
                raise typer.Exit(code=1)
            _print_json(run.public_record())
        else:
            runs, total = store.search_runs(
                limit, offset, q, status, favorite=favorite, baseline=baseline, tag=tag, family=family
            )
            if json_out:
                _print_json({"total": total, "runs": [r.public_record() for r in runs]})
                return
            for r in runs:
                typer.echo(
                    f"  {r.id} | {r.status.value:<9} | {r.preset:<9} | "
                    f"{r.completed_trials}/{r.total_trials} (pass={r.passed_trials}, infra={r.infra_error_trials}) | {r.name}"
                )
    finally:
        store.close()


@app.command("pause")
def cli_pause(run_id: str, server: str = SERVER) -> None:
    """Let active trials finish, hold new work in the server."""
    _print_json(_post(server, f"/api/runs/{run_id}/pause"))


@app.command("resume")
def cli_resume(run_id: str, server: str = SERVER) -> None:
    _print_json(_post(server, f"/api/runs/{run_id}/resume"))


@app.command("cancel")
def cli_cancel(run_id: str, server: str = SERVER) -> None:
    _print_json(_post(server, f"/api/runs/{run_id}/cancel"))


@app.command("progress")
def cli_progress(run_id: str, server: str | None = None):
    """Show completed usage and optional live proxy readings from the owning server."""
    if server:
        from urllib.parse import quote

        try:
            response = httpx.get(
                server.rstrip("/") + "/api/runs/" + quote(run_id, safe="") + "/progress",
                timeout=20,
                trust_env=False,
            )
            response.raise_for_status()
            _print_json(response.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise typer.BadParameter("서버와 실행 ID를 확인하세요.") from exc
        return
    store = BenchStore(BenchPaths.resolve())
    try:
        if not store.get_run(run_id):
            raise typer.BadParameter("Run not found")
        _print_json(RunScheduler(paths=store.paths, store=store).live_progress(run_id))
    finally:
        store.close()


@app.command("annotate")
def cli_annotate(
    run_id: str,
    tag: Annotated[list[str] | None, typer.Option("--tag")] = None,
    notes: str | None = None,
    favorite: bool | None = None,
    baseline: bool | None = None,
    clear_tags: bool = False,
):
    """Manage local tags, notes, favorite and the comparison baseline."""
    store = BenchStore(BenchPaths.resolve())
    try:
        _print_json(
            store.annotate(
                run_id, tags=[] if clear_tags else tag, notes=notes, favorite=favorite, baseline=baseline
            ).public_record()
        )
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        store.close()


@app.command("rename")
def cli_rename(run_id: str, name: str) -> None:
    store = BenchStore(BenchPaths.resolve())
    try:
        typer.echo(store.rename_run(run_id, name).name)
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        store.close()


@app.command("delete")
def cli_delete(run_id: str, yes: Annotated[bool, typer.Option("--yes", "-y")] = False) -> None:
    """Remove the finished database record. Keep trace files on disk."""
    if not yes:
        typer.confirm("실행과 트라이얼의 DB 기록을 삭제할까요? 트레이스 파일은 보존합니다.", abort=True)
    store = BenchStore(BenchPaths.resolve())
    try:
        if not store.delete_finished_run(run_id):
            raise typer.BadParameter("Run not found")
        typer.echo(f"Deleted {run_id}")
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        store.close()


@app.command("trials")
def cli_trials(
    run_id: str,
    status: TrialStatus | None = None,
    target_id: str | None = None,
    benchmark_id: str | None = None,
    task_id: str | None = None,
    limit: Annotated[int | None, typer.Option(min=1, max=500)] = None,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    q: str = "",
    category: str | None = None,
    sort: Literal["task", "duration", "recent"] = "task",
) -> None:
    store = BenchStore(BenchPaths.resolve())
    try:
        if not store.get_run(run_id):
            raise typer.BadParameter("Run not found")
        if limit is not None or offset or q or category or sort != "task":
            _print_json(
                store.trial_page(
                    run_id,
                    limit=limit or 100,
                    offset=offset,
                    q=q,
                    category=category,
                    sort=sort,
                    status=status,
                    target_id=target_id,
                    benchmark_id=benchmark_id,
                    task_id=task_id,
                )
            )
            return
        trials = store.list_trials(run_id, status=status, target_id=target_id, benchmark_id=benchmark_id)
        _print_json([t.model_dump(mode="json") for t in trials if not task_id or t.task_id == task_id])
    finally:
        store.close()


@app.command("trace")
def cli_trace(
    trial_id: str,
    attempt: Annotated[int | None, typer.Option(min=1)] = None,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    limit: Annotated[int, typer.Option(min=1, max=5000)] = 500,
) -> None:
    store = BenchStore(BenchPaths.resolve())
    try:
        trial = store.get_trial(trial_id)
        if not trial:
            raise typer.BadParameter("Trial not found")
        attempts = store.attempts(trial_id)
        if attempt and trial.attempt != attempt:
            trial = next((t for t in attempts if t.attempt == attempt), None)
            if not trial:
                raise typer.BadParameter("Attempt not found")
        events = store.read_trace_events(
            trial.run_id, trial_id, limit=limit + 1, offset=offset, attempt=attempt
        )
        _print_json(
            {
                "trial": trial.model_dump(mode="json"),
                "attempts": [a.attempt for a in attempts],
                "events": events[:limit],
                "next_offset": offset + limit if len(events) > limit else None,
            }
        )
    finally:
        store.close()


@app.command("events")
def cli_events(run_id: str, limit: Annotated[int, typer.Option(min=1)] = 50, after_seq: int = 0) -> None:
    store = BenchStore(BenchPaths.resolve())
    try:
        _print_json(store.list_events(run_id, after_seq=after_seq, limit=limit, tail=not after_seq))
    finally:
        store.close()


@app.command("matrix")
def cli_matrix(run_id: str) -> None:
    store = BenchStore(BenchPaths.resolve())
    try:
        run = store.get_run(run_id)
        if not run:
            raise typer.BadParameter("Run not found")
        _print_json(build_comparison_matrix(run, store.list_trials(run_id)).model_dump(mode="json"))
    finally:
        store.close()


@app.command("manifest")
def cli_manifest(run_id: str):
    """Print observed versions, settings and the original trial order."""
    store = BenchStore(BenchPaths.resolve())
    try:
        run = store.get_run(run_id)
        if run is None:
            raise typer.BadParameter("Run not found")
        _print_json(manifest(run, store.list_trials(run_id, include_blobs=False)))
    finally:
        store.close()


@app.command("compare")
def cli_compare(
    run_ids: Annotated[list[str], typer.Argument(help="Two or more run IDs")],
    require_complete: bool = False,
    targets: Annotated[list[str] | None, typer.Option("--target", "-t")] = None,
    pick: Annotated[list[str] | None, typer.Option("--pick", help="One RUN_ID:TARGET_ID per run")] = None,
    benchmark: Annotated[str | None, typer.Option("--benchmark", "-b")] = None,
) -> None:
    """Compare task-matched snapshots chronologically and emit JSON."""
    store = BenchStore(BenchPaths.resolve())
    try:
        _print_json(
            compare_runs(store, run_ids, targets, benchmark, pick, require_complete).model_dump(mode="json")
        )
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        store.close()


@app.command("report")
def cli_report(
    run_id: str,
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
    compare: Annotated[list[str] | None, typer.Option("--compare")] = None,
    require_complete: bool = False,
    targets: Annotated[list[str] | None, typer.Option("--target", "-t")] = None,
    pick: Annotated[list[str] | None, typer.Option("--pick")] = None,
    benchmark: Annotated[str | None, typer.Option("--benchmark", "-b")] = None,
) -> None:
    paths = BenchPaths.resolve()
    store = BenchStore(paths)
    try:
        run = store.get_run(run_id)
        if run is None:
            typer.echo(f"Run not found: {run_id}", err=True)
            raise typer.Exit(code=1)
        if compare:
            result = compare_runs(store, [run_id, *compare], targets, benchmark, pick, require_complete)
            html_doc = render_comparison_report(result)
            filename = f"{run.id}-compare.html"
        else:
            if targets or pick or benchmark:
                raise typer.BadParameter("Use --compare with comparison filters")
            trials = store.list_trials(run_id)
            matrix = build_comparison_matrix(run, trials)
            html_doc = render_static_html_report(run, matrix, trials)
            filename = f"{run.id}.html"
        dest = output or (paths.reports_dir / filename)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(html_doc, encoding="utf-8")
        typer.echo(f"Wrote zero-CDN HTML report -> {dest}")
    except ValueError as exc:
        raise typer.BadParameter(redact_text(str(exc))) from exc
    finally:
        store.close()


@app.command("serve")
def cli_serve(
    host: Annotated[str, typer.Option("--host")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port")] = 8785,
) -> None:
    fastapi_app = create_app()
    uvicorn.run(
        fastapi_app,
        host=host,
        port=port,
        log_level="info",
        access_log=False,
        log_config=server_log_config(),
        timeout_graceful_shutdown=15,
    )


def main() -> None:
    app()


if __name__ == "__main__":
    main()
