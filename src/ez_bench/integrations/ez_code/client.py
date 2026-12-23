"""A read-only projection of the ez-code Daemon API. Never expose session state."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from ez_bench.config import ez_code_disabled, resolve_ez_code_daemon_url, resolve_ez_code_instance_root
from ez_bench.models import utc_now_iso
from ez_bench.redaction import redact_obj

FEATURES = {"usage-ledger", "usage-performance-v1", "multi-provider-v1", "provider-paths-v1"}
PROVIDER_KEYS = {
    "id",
    "name",
    "protocol",
    "version",
    "management",
    "executable",
    "profile",
    "nativeConfig",
    "env",
    "allowEnv",
    "defaultModel",
    "models",
    "variants",
    "catalogState",
    "lifecycle",
    "distribution",
}
METRICS = {
    "turns",
    "sessions",
    "pricedTurns",
    "cost",
    "input",
    "output",
    "reasoning",
    "cacheRead",
    "cacheWrite",
    "total",
}
TIMINGS = {
    "liveTurns",
    "timedTurns",
    "avgTtftMs",
    "p50TtftMs",
    "avgTtfaMs",
    "genTokPerSec",
    "estTokPerSec",
    "totalDurationMs",
    "toolDurationMs",
    "modelDurationMs",
}
COVERAGE = {
    "sessionsTotal",
    "sessionsIngested",
    "sessionsOffline",
    "sessionsUnreadable",
    "oldestIngested",
    "updatedAt",
    "inProgress",
}


def _metrics(obj: dict) -> dict:
    values = {k: v for k, v in obj.items() if k in METRICS and isinstance(v, (int, float))}
    values["performance"] = {
        k: v
        for k, v in (obj.get("performance") or {}).items()
        if k in TIMINGS and isinstance(v, (int, float))
    }
    return values


def _group(obj: dict) -> dict:
    return {**_metrics(obj), "key": str(obj.get("key") or ""), "label": str(obj.get("label") or "")}


class EzCodeClient:
    def __init__(self, root: Path | None = None, url: str | None = None, timeout: float = 2.5):
        self.root = resolve_ez_code_instance_root(root)
        self.url = resolve_ez_code_daemon_url(url)
        self.timeout = timeout
        self.sock = self.root / "daemon.sock" if self.root else None

    @property
    def transport(self) -> str:
        if ez_code_disabled():
            return "disabled"
        if self.url:
            return "http"
        if self.sock and self.sock.is_socket():
            return "unix"
        return "static" if self.root else "standalone"

    def _client(self) -> httpx.AsyncClient:
        if ez_code_disabled():
            raise ValueError("ez-code 연동이 비활성화되어 있습니다.")
        transport = None
        if self.url:
            url = urlsplit(self.url)
            if (
                url.scheme not in ("http", "https")
                or url.username
                or url.password
                or url.query
                or url.fragment
            ):
                raise ValueError("Invalid Daemon URL")
        elif self.transport == "unix":
            transport = httpx.AsyncHTTPTransport(uds=str(self.sock))
        else:
            raise ValueError("ez-code Daemon을 사용할 수 없습니다.")
        return httpx.AsyncClient(
            transport=transport,
            base_url=self.url or "http://localhost",
            timeout=self.timeout,
            trust_env=False,
            follow_redirects=False,
        )

    async def state(self) -> dict[str, Any]:
        out = {
            "connected": False,
            "transport": self.transport,
            "providers": [],
            "features": [],
            "checked_at": utc_now_iso(),
            "error": None,
        }
        if self.transport in ("standalone", "static", "disabled"):
            return out
        try:
            async with self._client() as client:
                health = await client.get("/ipc/health")
                state = (await client.get("/api/state")).raise_for_status().json()
            out.update(
                connected=True,
                healthy=health.status_code == 200,
                features=sorted(FEATURES.intersection(state.get("features") or [])),
                providers=[
                    {k: pr[k] for k in PROVIDER_KEYS if k in pr}
                    for pr in state.get("providers") or []
                    if isinstance(pr, dict) and pr.get("id")
                ],
            )
        except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
            out["error"] = f"ez-code 카탈로그 조회 실패 ({type(exc).__name__})"
        return out

    async def usage(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        days: int = 7,
        by: str = "provider",
        tz: str = "Asia/Seoul",
    ) -> dict:
        if ez_code_disabled():
            raise ValueError("ez-code 연동이 비활성화되어 있습니다.")
        if by not in ("provider", "model") or not 1 <= days <= 730:
            raise ValueError("조회 범위 또는 집계 기준을 확인하세요.")
        try:
            today = datetime.now(ZoneInfo(tz)).date()
            last = datetime.strptime(end, "%Y-%m-%d").date() if end else today
            first = datetime.strptime(start, "%Y-%m-%d").date() if start else last - timedelta(days=days - 1)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("올바른 날짜와 시간대가 필요합니다.") from exc
        if not 0 <= (last - first).days < 730:
            raise ValueError("조회 기간은 1~730일입니다.")
        params = {"from": str(first), "to": str(last), "tz": tz, "bucket": "day", "by": by}
        try:
            async with self._client() as client:
                raw = (await client.get("/api/usage/summary", params=params)).raise_for_status().json()
            # Explicitly discard project/workspace names, ids and unrelated dimensions.
            rows = (raw.get("breakdowns") or {}).get(by) or []
            return redact_obj(
                {
                    "range": params,
                    "totals": _metrics(raw["totals"]),
                    "previous": _metrics(raw.get("previous") or {}),
                    "groups": [_group(row) for row in rows],
                    "buckets": [
                        {
                            "date": b.get("key"),
                            **_metrics(b),
                            "groups": [_group(g) for g in b.get("groups") or []],
                        }
                        for b in raw.get("buckets") or []
                    ],
                    "coverage": {
                        k: v
                        for k, v in (raw.get("coverage") or {}).items()
                        if k in COVERAGE and isinstance(v, (int, bool))
                    },
                }
            )
        except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError) as exc:
            raise ValueError("ez-code 실사용 통계를 현재 조회할 수 없습니다.") from exc
