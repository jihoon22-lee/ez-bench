"""Run execution, lifecycle controls, analysis, traces, reports, and SSE routes."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel

from ez_bench.analysis.cache import CompletedCache
from ez_bench.analysis.charts import summary_charts, trend_charts
from ez_bench.analysis.compare import compare_runs
from ez_bench.analysis.latest import Harness, latest_results
from ez_bench.analysis.replay import reanalyze
from ez_bench.errors import BenchError
from ez_bench.execution.experiments import (
    delete_template,
    load_template,
    recipe,
    save_template,
    template_names,
)
from ez_bench.execution.manifest import manifest
from ez_bench.models import ProfileMode, RunCreateRequest, RunStatus, TrialStatus
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.report import render_comparison_report, render_static_html_report
from ez_bench.routes.deps import AppContext
from ez_bench.stats import build_comparison_matrix

_TERMINAL_RUN_STATUSES = frozenset({RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED})


class RenameRequest(BaseModel):
    name: str | None = None
    favorite: bool | None = None
    tags: list[str] | None = None
    notes: str | None = None
    baseline: bool | None = None


def _http_from_exc(exc: ValueError, default_status: int = 404) -> HTTPException:
    code = exc.status_code if isinstance(exc, BenchError) else default_status
    return HTTPException(status_code=code, detail=redact_text(str(exc)))


def register_runs_routes(app: FastAPI, ctx: AppContext) -> None:
    router = app
    store = ctx.store
    scheduler = ctx.scheduler
    cache = CompletedCache(store)

    @router.get("/api/templates")
    def templates():
        return {"names": template_names(ctx.paths)}

    @router.get("/api/templates/{name}")
    def template(name: str):
        try:
            return load_template(ctx.paths, name)
        except BenchError as exc:
            raise _http_from_exc(exc) from exc

    @router.put("/api/templates/{name}")
    def save(name: str, req: RunCreateRequest):
        try:
            save_template(ctx.paths, name, req)
            return {"ok": True}
        except BenchError as exc:
            raise _http_from_exc(exc) from exc

    @router.delete("/api/templates/{name}")
    def remove_template(name: str):
        try:
            delete_template(ctx.paths, name)
            return {"ok": True}
        except BenchError as exc:
            raise _http_from_exc(exc) from exc

    @router.get("/api/runs/{run_id}/recipe")
    def run_recipe(run_id: str):
        try:
            return recipe(store, run_id)
        except ValueError as exc:
            raise _http_from_exc(exc, 400) from exc

    @router.get("/api/v1/results/latest")
    def results_latest(
        provider_id: str | None = None,
        harness: Harness | None = None,
        model: str | None = None,
        thinking: str | None = None,
        profile: ProfileMode = ProfileMode.STOCK,
        benchmark_id: str | None = None,
    ) -> dict[str, Any]:
        return latest_results(
            ctx.paths.db_path,
            provider_id=provider_id,
            harness=harness,
            model=model,
            thinking=thinking,
            profile=profile,
            benchmark_id=benchmark_id,
        )

    @router.get("/api/runs")
    def list_runs_route(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        q: str = Query("", max_length=160),
        status: RunStatus | None = None,
        favorite: bool = False,
        baseline: bool = False,
        tag: str = "",
        family: str = "",
    ) -> dict[str, Any]:
        runs, total = store.search_runs(
            limit, offset, q, status, favorite=favorite, baseline=baseline, tag=tag, family=family
        )
        return {"runs": [r.public_record() for r in runs], "total": total}

    @router.post("/api/runs/preview")
    async def preview_run(req: RunCreateRequest) -> dict[str, Any]:
        info = await ctx.catalog(target_ids=req.target_ids)
        try:
            _, preview = await asyncio.to_thread(scheduler.plan_run, req, info["targets"])
            return redact_obj(preview)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    @router.post("/api/runs")
    async def create_and_start_run(
        req: RunCreateRequest, autostart: bool = Query(default=True)
    ) -> dict[str, Any]:
        discovered = await ctx.catalog(target_ids=req.target_ids)
        try:
            run = await asyncio.to_thread(scheduler.create_run, req, discovered["targets"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc
        if autostart:
            scheduler.start_run_background(run.id)
        latest = await asyncio.to_thread(store.get_run, run.id)
        return {"run": (latest or run).public_record()}

    @router.get("/api/runs/{run_id}")
    def get_run_route(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return {"run": run.public_record()}

    @router.get("/api/runs/{run_id}/progress")
    def progress(run_id: str) -> dict:
        if not store.get_run(run_id):
            raise HTTPException(status_code=404, detail="Run not found")
        return scheduler.live_progress(run_id)

    @router.get("/api/runs/{run_id}/manifest")
    def run_manifest(run_id: str) -> dict:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        return manifest(run, store.list_trials(run_id, include_blobs=False))

    @router.patch("/api/runs/{run_id}")
    def rename_run_route(run_id: str, req: RenameRequest) -> dict[str, Any]:
        if store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")
        try:
            return {"run": store.annotate(run_id, **req.model_dump(exclude_none=True)).public_record()}
        except ValueError as exc:
            raise _http_from_exc(exc, default_status=400) from exc

    @router.delete("/api/runs/{run_id}")
    def delete_run_route(run_id: str) -> dict[str, Any]:
        if scheduler.is_active(run_id):
            raise HTTPException(status_code=409, detail="Finish or cancel this Run before deleting it")
        try:
            if not store.delete_finished_run(run_id):
                raise HTTPException(status_code=404, detail="Run not found")
        except ValueError as exc:
            raise _http_from_exc(exc, default_status=409) from exc
        return {"ok": True, "deleted": run_id}

    @router.post("/api/runs/{run_id}/pause")
    async def pause_run_route(run_id: str) -> dict[str, Any]:
        try:
            return {"run": (await asyncio.to_thread(scheduler.pause_run, run_id)).public_record()}
        except ValueError as exc:
            raise _http_from_exc(exc) from exc

    @router.post("/api/runs/{run_id}/resume")
    async def resume_run_route(run_id: str) -> dict[str, Any]:
        try:
            return {"run": scheduler.resume_run(run_id).public_record()}
        except ValueError as exc:
            raise _http_from_exc(exc) from exc

    @router.post("/api/runs/{run_id}/cancel")
    async def cancel_run_route(run_id: str) -> dict[str, Any]:
        try:
            return {"run": scheduler.cancel_run(run_id).public_record()}
        except ValueError as exc:
            raise _http_from_exc(exc) from exc

    @router.post("/api/runs/{run_id}/retry")
    async def retry_run_route(run_id: str, infra_only: bool = Query(default=True)) -> dict[str, Any]:
        try:
            result = await asyncio.to_thread(
                scheduler.retry_run, run_id, infra_only=infra_only, auto_start=False
            )
            if result["reset_count"] > 0:
                scheduler.start_run_background(result["run_id"])
            return result
        except ValueError as exc:
            raise _http_from_exc(exc) from exc

    @router.post("/api/runs/{run_id}/reanalyze")
    async def reanalyze_run_route(run_id: str) -> dict[str, Any]:
        try:
            result = await asyncio.to_thread(reanalyze, store, run_id)
            return {"run": result.public_record()}
        except ValueError as exc:
            raise _http_from_exc(exc, default_status=409) from exc

    @router.get("/api/runs/{run_id}/trials")
    def list_trials_route(
        run_id: str,
        status: TrialStatus | None = None,
        target_id: str | None = None,
        benchmark_id: str | None = None,
        compact: bool = False,
        limit: int | None = Query(None, ge=1, le=500),
        offset: int = Query(0, ge=0),
        q: str = Query("", max_length=240),
        category: str | None = None,
        task_id: str | None = None,
        sort: Literal["task", "duration", "recent"] = "task",
    ) -> dict[str, Any]:
        if store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if limit is not None or q or category or task_id or offset or sort != "task":
            return store.trial_page(
                run_id,
                limit=limit or 100,
                offset=offset,
                q=q,
                status=status,
                target_id=target_id,
                benchmark_id=benchmark_id,
                category=category,
                task_id=task_id,
                sort=sort,
            )
        if compact:
            return {
                "trials": store.list_trials_compact_dicts(
                    run_id, status=status, target_id=target_id, benchmark_id=benchmark_id
                )
            }
        trials = store.list_trials(
            run_id, status=status, target_id=target_id, benchmark_id=benchmark_id, include_blobs=True
        )
        return {"trials": [t.model_dump(mode="json") for t in trials]}

    @router.get("/api/runs/{run_id}/trials/{trial_id}/trace")
    def get_trial_trace_route(
        run_id: str,
        trial_id: str,
        limit: int = Query(default=500, ge=1, le=5000),
        offset: int = Query(0, ge=0),
        attempt: int | None = Query(None, ge=1),
    ) -> dict[str, Any]:
        trial = store.get_trial(trial_id, include_blobs=True)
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

    @router.get("/api/runs/{run_id}/matrix")
    def get_matrix_route(run_id: str, charts: bool = False, benchmark_id: str = "ALL") -> Response:
        data = cache.render(
            [run_id], ("matrix", charts, benchmark_id), lambda: render_matrix(run_id, charts, benchmark_id)
        )
        return Response(content=data, media_type="application/json")

    def render_matrix(run_id: str, charts: bool, benchmark_id: str) -> bytes:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        trials = store.list_trials(run_id, include_blobs=False)
        matrix = build_comparison_matrix(run, trials)
        response = matrix.model_dump(mode="json")
        if charts:
            cells = (
                matrix.overall_by_target
                if benchmark_id == "ALL"
                else [c for c in matrix.cells if c.benchmark_id == benchmark_id]
            )
            response["charts"] = [c.dump() for c in summary_charts(cells)]
        return json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()

    @router.get("/api/compare-runs")
    @router.get("/api/compare-runs/report.html")
    def cross_run(
        request: Request,
        run_id: Annotated[list[str] | None, Query()] = None,
        run_ids: Annotated[list[str] | None, Query()] = None,
        target_id: Annotated[list[str] | None, Query()] = None,
        pick: Annotated[list[str] | None, Query()] = None,
        benchmark_id: str | None = None,
        charts: bool = False,
        common: bool = True,
        require_complete: bool = False,
    ):
        ids = [
            *(run_id or []),
            *[rid.strip() for part in run_ids or [] for rid in part.split(",") if rid.strip()],
        ]
        html = request.url.path.endswith("/report.html")

        def render() -> bytes:
            result = compare_runs(store, ids, target_id, benchmark_id, pick, require_complete)
            if html:
                return render_comparison_report(result).encode()
            response = result.model_dump(mode="json")
            if charts:
                response["charts"] = [
                    c.dump() for c in trend_charts(result, common and bool(result.common_tasks))
                ]
            return json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()

        try:
            options = (
                "compare",
                html,
                tuple(target_id or []),
                benchmark_id,
                tuple(pick or []),
                charts,
                common,
                require_complete,
            )
            data = cache.render(ids, options, render)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc
        if html:
            return HTMLResponse(
                data, headers={"Content-Disposition": 'inline; filename="ez-bench-compare.html"'}
            )
        return Response(content=data, media_type="application/json")

    @router.get("/api/runs/{run_id}/compare-task")
    def compare_task_route(
        run_id: str,
        benchmark_id: str = Query(...),
        task_id: str = Query(...),
    ) -> dict[str, Any]:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        matching = store.list_trials(run_id, benchmark_id=benchmark_id, task_id=task_id, include_blobs=True)
        entries = [
            {
                "trial": tr.model_dump(mode="json"),
                "events": store.read_trace_events(run_id, tr.id, limit=250),
            }
            for tr in matching
        ]
        return {
            "run_id": run_id,
            "benchmark_id": benchmark_id,
            "task_id": task_id,
            "entries": entries,
        }

    @router.get("/api/runs/{run_id}/report.html")
    def get_html_report_route(run_id: str) -> HTMLResponse:
        def render() -> bytes:
            run = store.get_run(run_id)
            if run is None:
                raise HTTPException(status_code=404, detail="Run not found")
            trials = store.list_trials(run_id, include_blobs=False)
            return render_static_html_report(run, build_comparison_matrix(run, trials), trials).encode()

        return HTMLResponse(
            content=cache.render([run_id], ("report",), render),
            headers={"Content-Disposition": f'inline; filename="ez-bench-{run_id}.html"'},
        )

    @router.get("/api/runs/{run_id}/history")
    def run_history(run_id: str, limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
        if store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return {"events": store.list_events(run_id, tail=True, limit=limit)}

    @router.get("/api/runs/{run_id}/events")
    async def stream_run_events(
        run_id: str, after_seq: int = Query(default=0, ge=0), last_event_id: int = Header(0, ge=0)
    ) -> StreamingResponse:
        initial = await asyncio.to_thread(store.get_run, run_id)
        if initial is None:
            raise HTTPException(status_code=404, detail="Run not found")

        async def _sse():
            # Subscribe first. The queue wakes the reader; SQLite is authoritative
            # across reconnects, queue overflow and CLI-owned runs in another process.
            q = scheduler.subscribe(run_id)
            last_seq = max(after_seq, last_event_id)
            idle_ticks = 0
            try:
                should_poll = True
                while True:
                    if should_poll:
                        while not q.empty():
                            q.get_nowait()
                        page = await asyncio.to_thread(
                            store.list_events, run_id, after_seq=last_seq, limit=300
                        )
                        for ev in page:
                            last_seq = int(ev["seq"])
                            yield (
                                f"id: {ev['seq']}\nevent: {ev['kind']}\n"
                                f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                            )
                        if len(page) == 300:
                            continue
                        current = await asyncio.to_thread(store.get_run, run_id)
                        if current is None or current.status in _TERMINAL_RUN_STATUSES:
                            return
                        should_poll = False
                    try:
                        await asyncio.wait_for(q.get(), timeout=3.0)
                        idle_ticks = 0
                        should_poll = True
                    except TimeoutError:
                        idle_ticks += 1
                        yield ": keepalive\n\n"
                        # Re-check external CLI process writes every 15s instead of every 3s.
                        if idle_ticks >= 5:
                            idle_ticks = 0
                            should_poll = True
            finally:
                scheduler.unsubscribe(run_id, q)

        return StreamingResponse(
            _sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
