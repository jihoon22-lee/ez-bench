"""FastAPI REST + SSE server and zero-CDN static React cockpit host."""

from __future__ import annotations

import asyncio
import json
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ez_bench import __version__
from ez_bench.analysis.charts import summary_charts, trend_charts
from ez_bench.analysis.compare import compare_runs
from ez_bench.analysis.latest import Harness, latest_results
from ez_bench.analysis.replay import reanalyze
from ez_bench.artifacts.bundle import preflight
from ez_bench.catalog import discover_cached_tasks, get_benchmark, list_benchmarks, list_presets
from ez_bench.config import BenchPaths, CorporateNetworkConfig
from ez_bench.ez_code_loader import (
    discover_all_targets,
    load_yaml_targets,
    save_yaml_targets,
)
from ez_bench.integrations.ez_code.mappings import change_mapping, mappings
from ez_bench.integrations.ez_code.usage import usage_summary
from ez_bench.models import ProfileMode, RunCreateRequest, RunStatus, TargetSpec, TrialStatus
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.report import render_comparison_report, render_static_html_report
from ez_bench.runner import export_offline_bundle, import_offline_bundle, prefetch_benchmark
from ez_bench.scheduler import RunScheduler
from ez_bench.stats import build_comparison_matrix
from ez_bench.storage import BenchStore


class BundleExportRequest(BaseModel):
    output_path: str
    benchmarks: list[str]
    docker_images: list[str] = []
    prepare_images: bool = False
    task_ids: list[str] = []


class PreflightRequest(BaseModel):
    benchmarks: list[str]
    task_ids: list[str] = []
    verify_runtime: bool = True


class ProviderMapping(BaseModel):
    provider_id: str
    target_id: str


class RenameRequest(BaseModel):
    name: str


class BundleImportRequest(BaseModel):
    bundle_path: str
    sha256: str | None = None


def _resolve_web_dist_dir() -> Path | None:
    package = Path(__file__).resolve().parent
    if (package / "_web" / "index.html").is_file():
        return package / "_web"
    if package.parent.name == "src":
        output = package.parents[1] / "web" / "dist"
        if (output / "index.html").is_file():
            return output
    return None


def create_app(
    *,
    paths: BenchPaths | None = None,
    ez_code_root: Path | None = None,
    daemon_url: str | None = None,
) -> FastAPI:
    resolved_paths = paths or BenchPaths.resolve()
    resolved_paths.ensure_dirs()
    store = BenchStore(resolved_paths)
    store.mark_interrupted_runs_paused()
    corp_net = CorporateNetworkConfig.discover()
    scheduler = RunScheduler(paths=resolved_paths, store=store, corp_net=corp_net)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            await scheduler.close()
            store.close()

    app = FastAPI(title="ez-bench", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.paths = resolved_paths
    app.state.store = store
    app.state.scheduler = scheduler
    app.state.corp_net = corp_net

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, exc):
        # Do not mirror rejected credential values in error responses.
        problems = [
            {"field": ".".join(map(str, error["loc"])), "message": redact_text(error["msg"])}
            for error in exc.errors()
        ]
        return JSONResponse({"detail": problems}, status_code=422)

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "version": __version__,
            "data_dir": str(resolved_paths.data_dir),
            "docker_available": shutil.which("docker") is not None,
            "corporate_network": {
                "ca_bundle_detected": bool(corp_net.ca_bundle_path),
                "proxy_keys_present": corp_net.proxy_keys_present,
                "ca_env_keys_present": corp_net.ca_env_keys_present,
            },
        }

    last_connected = None

    async def catalog(probe: bool = False, independent: bool = False) -> dict:
        nonlocal last_connected
        info = await discover_all_targets(
            resolved_paths,
            ez_code_root=ez_code_root,
            daemon_url=daemon_url,
            probe_models=probe,
            independent=independent,
        )
        state = info["ez_code_daemon"]
        if state["connected"]:
            last_connected = state["checked_at"]
        state["last_connected"] = last_connected
        return info

    @app.get("/api/ez-code/status")
    async def connection_status():
        return (await catalog())["ez_code_daemon"]

    @app.get("/api/ez-code/providers")
    async def provider_list():
        info = await catalog()
        return {
            "providers": [redact_obj(t.model_dump(mode="json")) for t in info["providers"]],
            "status": info["ez_code_daemon"],
        }

    @app.get("/api/ez-code/usage")
    async def ez_usage(
        days: int = 7,
        by: str = "provider",
        start: str | None = Query(None, alias="from"),
        end: str | None = Query(None, alias="to"),
        tz: str = "Asia/Seoul",
        provider_id: str | None = None,
        model_id: str | None = None,
        thinking: str | None = None,
        profile: ProfileMode = ProfileMode.STOCK,
        benchmark_id: str | None = None,
    ):
        try:
            return await usage_summary(
                resolved_paths,
                root=ez_code_root,
                url=daemon_url,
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
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    @app.get("/api/ez-code/mappings")
    def get_mappings():
        try:
            return {"mappings": mappings(resolved_paths)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ez-code/mappings")
    async def add_mapping(item: ProviderMapping):
        targets = (await catalog())["targets"]
        try:
            rows = await asyncio.to_thread(
                change_mapping, resolved_paths, item.provider_id, item.target_id, targets=targets
            )
            return {"mappings": rows}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/ez-code/mappings")
    def remove_mapping(provider_id: str):
        try:
            return {"mappings": change_mapping(resolved_paths, provider_id)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/targets")
    async def get_targets(probe_models: bool = False, independent: bool = False) -> dict[str, Any]:
        info = await catalog(probe_models, independent)
        info.pop("providers")
        return {**info, "targets": [redact_obj(t.model_dump(mode="json")) for t in info["targets"]]}

    @app.post("/api/targets")
    async def upsert_target(target: TargetSpec) -> dict[str, Any]:
        if not target.id.strip() or target.id.startswith(("ezcode:", "local:")):
            raise HTTPException(status_code=400, detail="자동 감지 타깃과 겹치지 않는 ID를 입력하세요.")
        if target.ez_code_provider_id:
            providers = (await catalog())["providers"]
            provider = next(
                (p for p in providers if p.ez_code_provider_id == target.ez_code_provider_id), None
            )
            if (
                not provider
                or provider.harness != target.harness
                or target.model not in provider.available_models
            ):
                raise HTTPException(status_code=400, detail="해당 Provider의 하네스와 모델을 확인하세요.")
        existing = load_yaml_targets(resolved_paths.targets_yaml)
        updated = [t for t in existing if t.id != target.id]
        target.source = "yaml"
        updated.append(target)
        try:
            save_yaml_targets(resolved_paths.targets_yaml, updated)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc
        return {"ok": True, "target": redact_obj(target.model_dump(mode="json"))}

    @app.delete("/api/targets/{target_id:path}")
    async def delete_target(target_id: str) -> dict[str, Any]:
        existing = load_yaml_targets(resolved_paths.targets_yaml)
        kept = [t for t in existing if t.id != target_id]
        if len(kept) == len(existing):
            raise HTTPException(status_code=404, detail="Target not found in targets.yaml")
        save_yaml_targets(resolved_paths.targets_yaml, kept)
        return {"ok": True, "deleted": target_id}

    @app.get("/api/benchmarks")
    async def get_benchmarks() -> dict[str, Any]:
        return {"benchmarks": [b.model_dump(mode="json") for b in list_benchmarks(resolved_paths)]}

    @app.get("/api/presets")
    async def get_presets() -> dict[str, Any]:
        return {"presets": [p.model_dump(mode="json") for p in list_presets()]}

    @app.get("/api/benchmarks/{benchmark_id}/tasks")
    async def cached_tasks(benchmark_id: str):
        if not get_benchmark(benchmark_id):
            raise HTTPException(status_code=404, detail="Unknown benchmark")
        return {
            "tasks": [
                p.name for p in await asyncio.to_thread(discover_cached_tasks, resolved_paths, benchmark_id)
            ]
        }

    @app.post("/api/benchmarks/preflight")
    async def offline_preflight(req: PreflightRequest):
        try:
            return await asyncio.to_thread(
                preflight, resolved_paths, req.benchmarks, req.task_ids, verify_runtime=req.verify_runtime
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    @app.post("/api/benchmarks/{benchmark_id}/prefetch")
    async def post_prefetch(benchmark_id: str, pull_images: bool = Query(default=False)) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                prefetch_benchmark, benchmark_id, resolved_paths, pull_images=pull_images
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=redact_text(str(exc))) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=redact_text(str(exc))) from exc

    @app.get("/api/v1/results/latest")
    def results_latest(
        provider_id: str | None = None,
        harness: Harness | None = None,
        model: str | None = None,
        thinking: str | None = None,
        profile: ProfileMode = ProfileMode.STOCK,
        benchmark_id: str | None = None,
    ):
        return latest_results(
            resolved_paths.db_path,
            provider_id=provider_id,
            harness=harness,
            model=model,
            thinking=thinking,
            profile=profile,
            benchmark_id=benchmark_id,
        )

    @app.get("/api/runs")
    async def list_runs_route(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        q: str = Query("", max_length=160),
        status: RunStatus | None = None,
    ) -> dict[str, Any]:
        runs, total = await asyncio.to_thread(store.search_runs, limit, offset, q, status)
        return {"runs": [r.model_dump(mode="json") for r in runs], "total": total}

    @app.post("/api/runs/preview")
    async def preview_run(req: RunCreateRequest):
        info = await discover_all_targets(
            resolved_paths, ez_code_root=ez_code_root, daemon_url=daemon_url, target_ids=req.target_ids
        )
        try:
            _, preview = await asyncio.to_thread(scheduler.plan_run, req, info["targets"])
            return redact_obj(preview)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    @app.post("/api/runs")
    async def create_and_start_run(
        req: RunCreateRequest, autostart: bool = Query(default=True)
    ) -> dict[str, Any]:
        discovered = await discover_all_targets(
            resolved_paths, ez_code_root=ez_code_root, daemon_url=daemon_url, target_ids=req.target_ids
        )
        try:
            run = await asyncio.to_thread(scheduler.create_run, req, discovered["targets"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc
        if autostart:
            scheduler.start_run_background(run.id)
        return {"run": (store.get_run(run.id) or run).model_dump(mode="json")}

    @app.get("/api/runs/{run_id}")
    async def get_run_route(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return {"run": run.model_dump(mode="json")}

    @app.patch("/api/runs/{run_id}")
    async def rename_run_route(run_id: str, req: RenameRequest):
        if store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")
        try:
            return {"run": store.rename_run(run_id, req.name).model_dump(mode="json")}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    @app.delete("/api/runs/{run_id}")
    async def delete_run_route(run_id: str) -> dict[str, Any]:
        if scheduler.is_active(run_id):
            raise HTTPException(status_code=409, detail="Finish or cancel this Run before deleting it")
        try:
            if not store.delete_finished_run(run_id):
                raise HTTPException(status_code=404, detail="Run not found")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=redact_text(str(exc))) from exc
        return {"ok": True, "deleted": run_id}

    @app.post("/api/runs/{run_id}/pause")
    async def pause_run_route(run_id: str) -> dict[str, Any]:
        try:
            return {"run": scheduler.pause_run(run_id).model_dump(mode="json")}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=redact_text(str(exc))) from exc

    @app.post("/api/runs/{run_id}/resume")
    async def resume_run_route(run_id: str) -> dict[str, Any]:
        try:
            return {"run": scheduler.resume_run(run_id).model_dump(mode="json")}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=redact_text(str(exc))) from exc

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel_run_route(run_id: str) -> dict[str, Any]:
        try:
            return {"run": scheduler.cancel_run(run_id).model_dump(mode="json")}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=redact_text(str(exc))) from exc

    @app.post("/api/runs/{run_id}/retry")
    async def retry_run_route(run_id: str, infra_only: bool = Query(default=True)) -> dict[str, Any]:
        try:
            return scheduler.retry_run(run_id, infra_only=infra_only, auto_start=True)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=redact_text(str(exc))) from exc

    @app.post("/api/runs/{run_id}/reanalyze")
    async def reanalyze_run_route(run_id: str) -> dict[str, Any]:
        try:
            result = await asyncio.to_thread(reanalyze, store, run_id)
            return {"run": result.model_dump(mode="json")}
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=redact_text(str(exc))) from exc

    @app.get("/api/runs/{run_id}/trials")
    def list_trials_route(
        run_id: str,
        status: TrialStatus | None = None,
        target_id: str | None = None,
        benchmark_id: str | None = None,
        compact: bool = False,
    ) -> dict[str, Any]:
        if store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")
        trials = store.list_trials(run_id, status=status, target_id=target_id, benchmark_id=benchmark_id)
        exclude = {"diff_excerpt", "verifier_output", "last_output", "trace_path"} if compact else set()
        return {"trials": [t.model_dump(mode="json", exclude=exclude) for t in trials]}

    @app.get("/api/runs/{run_id}/trials/{trial_id}/trace")
    def get_trial_trace_route(
        run_id: str,
        trial_id: str,
        limit: int = Query(default=500, ge=1, le=5000),
        offset: int = Query(0, ge=0),
        attempt: int | None = Query(None, ge=1),
    ) -> dict[str, Any]:
        trial = store.get_trial(trial_id)
        if trial is None or trial.run_id != run_id:
            raise HTTPException(status_code=404, detail="Trial not found")
        attempts = store.attempts(trial_id)
        if attempt is not None and attempt != trial.attempt:
            trial = next((a for a in attempts if a.attempt == attempt), None)
            if trial is None:
                raise HTTPException(status_code=404, detail="Attempt not found")
        events = store.read_trace_events(run_id, trial_id, limit=limit + 1, offset=offset, attempt=attempt)
        return {
            "trial": trial.model_dump(mode="json"),
            "events": events[:limit],
            "next_offset": offset + limit if len(events) > limit else None,
            "attempts": [a.attempt for a in attempts],
        }

    @app.get("/api/runs/{run_id}/matrix")
    def get_matrix_route(run_id: str, charts: bool = False, benchmark_id: str = "ALL") -> dict[str, Any]:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        trials = store.list_trials(run_id)
        matrix = build_comparison_matrix(run, trials)
        response = matrix.model_dump(mode="json")
        if charts:
            cells = (
                matrix.overall_by_target
                if benchmark_id == "ALL"
                else [c for c in matrix.cells if c.benchmark_id == benchmark_id]
            )
            response["charts"] = [c.dump() for c in summary_charts(cells)]
        return response

    @app.get("/api/compare-runs")
    @app.get("/api/compare-runs/report.html")
    def cross_run(
        request: Request,
        run_id: Annotated[list[str] | None, Query()] = None,
        run_ids: Annotated[list[str] | None, Query()] = None,
        target_id: Annotated[list[str] | None, Query()] = None,
        pick: Annotated[list[str] | None, Query()] = None,
        benchmark_id: str | None = None,
        charts: bool = False,
        common: bool = True,
    ):
        ids = [
            *(run_id or []),
            *[rid.strip() for part in run_ids or [] for rid in part.split(",") if rid.strip()],
        ]
        try:
            result = compare_runs(store, ids, target_id, benchmark_id, pick)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc
        if request.url.path.endswith("/report.html"):
            return HTMLResponse(
                render_comparison_report(result),
                headers={"Content-Disposition": 'inline; filename="ez-bench-compare.html"'},
            )
        response = result.model_dump(mode="json")
        if charts:
            response["charts"] = [
                c.dump() for c in trend_charts(result, common and bool(result.common_tasks))
            ]
        return response

    @app.get("/api/runs/{run_id}/compare-task")
    def compare_task_route(
        run_id: str,
        benchmark_id: str = Query(...),
        task_id: str = Query(...),
    ) -> dict[str, Any]:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        matching = [t for t in store.list_trials(run_id, benchmark_id=benchmark_id) if t.task_id == task_id]
        entries = []
        for tr in matching:
            entries.append(
                {
                    "trial": tr.model_dump(mode="json"),
                    "events": store.read_trace_events(run_id, tr.id, limit=250),
                }
            )
        return {
            "run_id": run_id,
            "benchmark_id": benchmark_id,
            "task_id": task_id,
            "entries": entries,
        }

    @app.post("/api/bundles/export")
    async def export_bundle_route(req: BundleExportRequest) -> dict[str, Any]:
        try:
            out_path = Path(req.output_path).expanduser().resolve()
            return await asyncio.to_thread(
                export_offline_bundle,
                out_path,
                resolved_paths,
                benchmarks=req.benchmarks,
                include_docker_images=req.docker_images or None,
                prepare_images=req.prepare_images,
                task_ids=req.task_ids,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    @app.post("/api/bundles/import")
    async def import_bundle_route(req: BundleImportRequest) -> dict[str, Any]:
        try:
            in_path = Path(req.bundle_path).expanduser().resolve()
            return await asyncio.to_thread(import_offline_bundle, in_path, resolved_paths, req.sha256)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    @app.get("/api/runs/{run_id}/report.html")
    def get_html_report_route(run_id: str) -> HTMLResponse:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        trials = store.list_trials(run_id)
        matrix = build_comparison_matrix(run, trials)
        html_doc = render_static_html_report(run, matrix, trials)
        return HTMLResponse(
            content=html_doc,
            headers={"Content-Disposition": f'inline; filename="ez-bench-{run.id}.html"'},
        )

    @app.get("/api/runs/{run_id}/history")
    async def run_history(run_id: str, limit: int = Query(50, ge=1, le=500)):
        if store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return {"events": store.list_events(run_id, tail=True, limit=limit)}

    @app.get("/api/runs/{run_id}/events")
    async def stream_run_events(
        run_id: str, after_seq: int = Query(default=0, ge=0), last_event_id: int = Header(0, ge=0)
    ) -> StreamingResponse:
        if store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")

        async def _sse():
            # Subscribe first. The queue only wakes the reader, SQLite is authoritative
            # across reconnects, queue overflow and CLI-owned runs in another process.
            q = scheduler.subscribe(run_id)
            last_seq = max(after_seq, last_event_id)
            try:
                while True:
                    while not q.empty():
                        q.get_nowait()
                    page = store.list_events(run_id, after_seq=last_seq, limit=300)
                    for ev in page:
                        last_seq = int(ev["seq"])
                        yield f"id: {ev['seq']}\nevent: {ev['kind']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    if len(page) == 300:
                        continue
                    try:
                        await asyncio.wait_for(q.get(), timeout=3.0)
                    except TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                scheduler.unsubscribe(run_id, q)

        return StreamingResponse(
            _sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # Mount zero-CDN built React cockpit bundle if present
    web_dist = _resolve_web_dist_dir()
    if web_dist is not None:
        assets_dir = web_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = (web_dist / full_path).resolve()
            if full_path and candidate.is_file() and web_dist in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(web_dist / "index.html")

    return app
