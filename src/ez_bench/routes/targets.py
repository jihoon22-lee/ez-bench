"""Target discovery, YAML target CRUD, and read-only ez-code routes."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

from ez_bench.ez_code_loader import load_yaml_targets, save_yaml_targets
from ez_bench.integrations.ez_code.mappings import change_mapping, mappings
from ez_bench.integrations.ez_code.usage import usage_summary
from ez_bench.models import ProfileMode, TargetSpec
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.routes.deps import AppContext


class ProviderMapping(BaseModel):
    provider_id: str
    target_id: str


def register_targets_routes(app: FastAPI, ctx: AppContext) -> None:
    router = app

    @router.get("/api/ez-code/status")
    async def connection_status() -> dict[str, Any]:
        return (await ctx.catalog())["ez_code_daemon"]

    @router.get("/api/ez-code/providers")
    async def provider_list() -> dict[str, Any]:
        info = await ctx.catalog()
        return {
            "providers": [redact_obj(t.model_dump(mode="json")) for t in info["providers"]],
            "status": info["ez_code_daemon"],
        }

    @router.get("/api/ez-code/usage")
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
    ) -> dict[str, Any]:
        try:
            return await usage_summary(
                ctx.paths,
                root=ctx.ez_code_root,
                url=ctx.daemon_url,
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

    @router.get("/api/ez-code/mappings")
    def get_mappings() -> dict[str, Any]:
        try:
            return {"mappings": mappings(ctx.paths)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/ez-code/mappings")
    async def add_mapping(item: ProviderMapping) -> dict[str, Any]:
        targets = (await ctx.catalog())["targets"]
        try:
            rows = await asyncio.to_thread(
                change_mapping, ctx.paths, item.provider_id, item.target_id, targets=targets
            )
            return {"mappings": rows}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/api/ez-code/mappings")
    def remove_mapping(provider_id: str) -> dict[str, Any]:
        try:
            return {"mappings": change_mapping(ctx.paths, provider_id)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/targets")
    async def get_targets(probe_models: bool = False, independent: bool = False) -> dict[str, Any]:
        info = await ctx.catalog(probe=probe_models, independent=independent)
        info.pop("providers", None)
        return {**info, "targets": [redact_obj(t.model_dump(mode="json")) for t in info["targets"]]}

    @router.post("/api/targets")
    async def upsert_target(target: TargetSpec) -> dict[str, Any]:
        if not target.id.strip() or target.id.startswith(("ezcode:", "local:")):
            raise HTTPException(status_code=400, detail="자동 감지 타깃과 겹치지 않는 ID를 입력하세요.")
        if target.ez_code_provider_id:
            providers = (await ctx.catalog())["providers"]
            provider = next(
                (p for p in providers if p.ez_code_provider_id == target.ez_code_provider_id), None
            )
            if (
                not provider
                or provider.harness != target.harness
                or target.model not in provider.available_models
            ):
                raise HTTPException(status_code=400, detail="해당 Provider의 하네스와 모델을 확인하세요.")
        existing = await asyncio.to_thread(load_yaml_targets, ctx.paths.targets_yaml)
        updated = [t for t in existing if t.id != target.id]
        target.source = "yaml"
        updated.append(target)
        try:
            await asyncio.to_thread(save_yaml_targets, ctx.paths.targets_yaml, updated)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc
        return {"ok": True, "target": redact_obj(target.model_dump(mode="json"))}

    @router.delete("/api/targets/{target_id:path}")
    def delete_target(target_id: str) -> dict[str, Any]:
        existing = load_yaml_targets(ctx.paths.targets_yaml)
        kept = [t for t in existing if t.id != target_id]
        if len(kept) == len(existing):
            raise HTTPException(status_code=404, detail="Target not found in targets.yaml")
        save_yaml_targets(ctx.paths.targets_yaml, kept)
        return {"ok": True, "deleted": target_id}
