"""Shared application context and helper hooks for FastAPI route modules."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ez_bench.config import BenchPaths, CorporateNetworkConfig
from ez_bench.scheduler import RunScheduler
from ez_bench.storage import BenchStore


@dataclass
class AppContext:
    """Explicit runtime dependencies shared across routers (no nested closure globals)."""

    paths: BenchPaths
    store: BenchStore
    scheduler: RunScheduler
    corp_net: CorporateNetworkConfig
    discover_fn: Callable[..., Awaitable[dict[str, Any]]]
    ez_code_root: Path | None = None
    daemon_url: str | None = None
    last_connected: str | None = None

    async def catalog(
        self,
        *,
        probe: bool = False,
        independent: bool = False,
        target_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        info = await self.discover_fn(
            self.paths,
            ez_code_root=self.ez_code_root,
            daemon_url=self.daemon_url,
            probe_models=probe,
            target_ids=target_ids,
            independent=independent,
        )
        state = info["ez_code_daemon"]
        if state["connected"]:
            self.last_connected = state["checked_at"]
        state["last_connected"] = self.last_connected
        return info
