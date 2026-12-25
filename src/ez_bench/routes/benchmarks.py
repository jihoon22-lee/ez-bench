"""Benchmark catalog, prefetch, preflight, and offline bundle routes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

from ez_bench.artifacts.bundle import preflight
from ez_bench.catalog import discover_cached_tasks, get_benchmark, list_benchmarks, list_presets
from ez_bench.redaction import redact_text
from ez_bench.routes.deps import AppContext
from ez_bench.runner import export_offline_bundle, import_offline_bundle, prefetch_benchmark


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


class BundleImportRequest(BaseModel):
    bundle_path: str
    sha256: str | None = None


def register_benchmarks_routes(app: FastAPI, ctx: AppContext) -> None:
    router = app

    @router.get("/api/benchmarks")
    def get_benchmarks() -> dict[str, Any]:
        return {"benchmarks": [b.model_dump(mode="json") for b in list_benchmarks(ctx.paths)]}

    @router.get("/api/presets")
    def get_presets() -> dict[str, Any]:
        return {"presets": [p.model_dump(mode="json") for p in list_presets()]}

    @router.get("/api/benchmarks/{benchmark_id}/tasks")
    def cached_tasks(benchmark_id: str) -> dict[str, Any]:
        if not get_benchmark(benchmark_id):
            raise HTTPException(status_code=404, detail="Unknown benchmark")
        return {"tasks": [p.name for p in discover_cached_tasks(ctx.paths, benchmark_id)]}

    @router.post("/api/benchmarks/preflight")
    async def offline_preflight(req: PreflightRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                preflight, ctx.paths, req.benchmarks, req.task_ids, verify_runtime=req.verify_runtime
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    @router.post("/api/benchmarks/{benchmark_id}/prefetch")
    async def post_prefetch(benchmark_id: str, pull_images: bool = Query(default=False)) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                prefetch_benchmark, benchmark_id, ctx.paths, pull_images=pull_images
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=redact_text(str(exc))) from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=500, detail=redact_text(str(exc))) from exc

    @router.post("/api/bundles/export")
    async def export_bundle_route(req: BundleExportRequest) -> dict[str, Any]:
        try:
            out_path = await asyncio.to_thread(lambda: Path(req.output_path).expanduser().resolve())
            return await asyncio.to_thread(
                export_offline_bundle,
                out_path,
                ctx.paths,
                benchmarks=req.benchmarks,
                include_docker_images=req.docker_images or None,
                prepare_images=req.prepare_images,
                task_ids=req.task_ids,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    @router.post("/api/bundles/import")
    async def import_bundle_route(req: BundleImportRequest) -> dict[str, Any]:
        try:
            in_path = await asyncio.to_thread(lambda: Path(req.bundle_path).expanduser().resolve())
            return await asyncio.to_thread(import_offline_bundle, in_path, ctx.paths, req.sha256)
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc
