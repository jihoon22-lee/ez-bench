"""FastAPI REST + SSE server and zero-CDN static React cockpit host."""

from __future__ import annotations

import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ez_bench import __version__
from ez_bench.config import BenchPaths, CorporateNetworkConfig
from ez_bench.ez_code_loader import discover_all_targets as discover_all_targets
from ez_bench.redaction import redact_text
from ez_bench.routes.benchmarks import register_benchmarks_routes
from ez_bench.routes.deps import AppContext
from ez_bench.routes.runs import register_runs_routes
from ez_bench.routes.targets import register_targets_routes
from ez_bench.scheduler import RunScheduler
from ez_bench.storage import BenchStore

_SPA_CSP = (
    "default-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)


def _resolve_web_dist_dir() -> Path | None:
    package = Path(__file__).resolve().parent
    if (package / "_web" / "index.html").is_file():
        return package / "_web"
    if package.parent.name == "src":
        output = package.parents[1] / "web" / "dist"
        if (output / "index.html").is_file():
            return output
    return None


async def _discover_targets(*args: Any, **kwargs: Any) -> dict[str, Any]:
    # Delegate through module attribute so tests monkeypatching ez_bench.server.discover_all_targets work.
    return await discover_all_targets(*args, **kwargs)


def _register_spa(app: FastAPI, web_dist: Path) -> None:
    assets_dir = web_dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (web_dist / full_path).resolve()
        if full_path and candidate.is_file() and web_dist in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(web_dist / "index.html")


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
    ctx = AppContext(
        paths=resolved_paths,
        store=store,
        scheduler=scheduler,
        corp_net=corp_net,
        discover_fn=_discover_targets,
        ez_code_root=ez_code_root,
        daemon_url=daemon_url,
    )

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
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def security_and_cache_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        path = request.url.path
        if path.startswith("/assets/"):
            response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        elif not path.startswith("/api/"):
            content_type = response.headers.get("content-type", "")
            if "text/html" in content_type:
                response.headers.setdefault("Content-Security-Policy", _SPA_CSP)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, exc):
        # Do not mirror rejected credential values in error responses.
        problems = [
            {"field": ".".join(map(str, error["loc"])), "message": redact_text(error["msg"])}
            for error in exc.errors()
        ]
        return JSONResponse({"detail": problems}, status_code=422)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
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

    register_targets_routes(app, ctx)
    register_benchmarks_routes(app, ctx)
    register_runs_routes(app, ctx)

    web_dist = _resolve_web_dist_dir()
    if web_dist is not None:
        _register_spa(app, web_dist)

    return app
