"""A read-only projection of the ez-code Daemon API. Never expose session state."""

from __future__ import annotations

import re
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from ez_bench.config import ez_code_disabled, resolve_ez_code_daemon_url, resolve_ez_code_instance_root
from ez_bench.models import utc_now_iso
from ez_bench.redaction import redact_obj

_BREAKER_LOCK = threading.Lock()
_BREAKER_UNTIL: dict[tuple[str, str], tuple[float, str]] = {}
_BREAKER_COOLDOWN_SEC = 10.0


def clear_circuit_breaker() -> None:
    with _BREAKER_LOCK:
        _BREAKER_UNTIL.clear()

PAIR_FEATURE = "usage-provider-model-v1"
FEATURES = {
    PAIR_FEATURE,
    "provider-catalog-v1",
    "usage-ledger",
    "usage-performance-v1",
    "multi-provider-v1",
    "provider-paths-v1",
}
PATH_KEYS = {
    "HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "PI_CODING_AGENT_DIR",
}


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


def _provider(row: dict) -> dict:
    result = {k: row[k] for k in PROVIDER_KEYS if isinstance(row.get(k), str)}
    if isinstance(row.get("env"), dict):
        result["env"] = {k: v for k, v in row["env"].items() if k in PATH_KEYS and isinstance(v, str)}
    if isinstance(row.get("allowEnv"), list):
        result["allowEnv"] = [
            v for v in row["allowEnv"] if isinstance(v, str) and re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", v)
        ]
    if isinstance(row.get("distribution"), dict) and isinstance(row["distribution"].get("verified"), bool):
        result["distribution"] = {"verified": row["distribution"]["verified"]}
    if isinstance(row.get("variants"), dict):
        result["variants"] = {
            key: [v for v in values if isinstance(v, str)]
            for key, values in row["variants"].items()
            if isinstance(values, list)
        }
    if isinstance(row.get("models"), list):
        result["models"] = [
            m
            if isinstance(m, str)
            else {k: m[k] for k in ("id", "providerID", "provider") if isinstance(m.get(k), str)}
            for m in row["models"]
            if isinstance(m, (str, dict))
        ]
    return redact_obj(result)


def _groups(rows: list, by: str, provider_id: str | None, model_id: str | None) -> list[dict]:
    groups = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("key"), str):
            continue
        group = {
            **_metrics(row),
            "key": row["key"],
            "label": row["label"] if isinstance(row.get("label"), str) else "",
        }
        if by == "provider_model":
            pid, mid = row.get("providerId"), row.get("modelId")
            if not isinstance(pid, str) or not pid or not isinstance(mid, str):
                continue
            if (provider_id is not None and provider_id != pid) or (model_id is not None and model_id != mid):
                continue
            group.update(providerId=pid, modelId=mid)
        groups.append(group)
    return groups


def validate_pair(by: str, provider_id: str | None, model_id: str | None) -> None:
    if provider_id is None and model_id is None:
        return
    if by != "provider_model" or not provider_id or not model_id:
        raise ValueError("조합별 조회에서 Provider ID와 모델 ID를 함께 지정하거나 둘 다 생략하세요.")
    if any(not v.strip() or not v.isprintable() or redact_obj(v) != v for v in (provider_id, model_id)):
        raise ValueError("조합 필터를 확인하세요.")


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

    def _breaker_key(self) -> tuple[str, str]:
        return (str(self.root or ""), str(self.url or ""))

    async def state(self, *, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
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
        bkey = self._breaker_key()
        with _BREAKER_LOCK:
            tripped = _BREAKER_UNTIL.get(bkey)
            if tripped and time.monotonic() < tripped[0]:
                out["error"] = tripped[1]
                return out
        try:
            if client is not None:
                response = await client.get("/api/providers/catalog")
                if response.status_code in (404, 405):
                    response = await client.get("/api/state")
                state = response.raise_for_status().json()
            else:
                async with self._client() as owned:
                    response = await owned.get("/api/providers/catalog")
                    if response.status_code in (404, 405):
                        response = await owned.get("/api/state")
                    state = response.raise_for_status().json()
            with _BREAKER_LOCK:
                _BREAKER_UNTIL.pop(bkey, None)
            out.update(
                connected=True,
                healthy=response.status_code == 200,
                features=sorted(FEATURES.intersection(state.get("features") or [])),
                providers=[
                    _provider(pr)
                    for pr in state.get("providers") or []
                    if isinstance(pr, dict) and isinstance(pr.get("id"), str) and pr["id"]
                ],
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            err = f"ez-code 카탈로그 조회 실패 ({type(exc).__name__})"
            out["error"] = err
            with _BREAKER_LOCK:
                _BREAKER_UNTIL[bkey] = (time.monotonic() + _BREAKER_COOLDOWN_SEC, err)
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
        provider_id: str | None = None,
        model_id: str | None = None,
        features: list[str] | None = None,
    ) -> dict:
        if ez_code_disabled():
            raise ValueError("ez-code 연동이 비활성화되어 있습니다.")
        validate_pair(by, provider_id, model_id)
        if by not in ("provider", "model", "provider_model") or not 1 <= days <= 730:
            raise ValueError("조회 범위 또는 집계 기준을 확인하세요.")
        try:
            today = datetime.now(ZoneInfo(tz)).date()
            last = date.fromisoformat(end) if end else today
            first = date.fromisoformat(start) if start else last - timedelta(days=days - 1)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("올바른 날짜와 시간대가 필요합니다.") from exc
        if not 0 <= (last - first).days < 730:
            raise ValueError("조회 기간은 1~730일입니다.")
        params = {"from": str(first), "to": str(last), "tz": tz, "bucket": "day", "by": by}
        if provider_id and model_id:
            params.update(providerId=provider_id, modelId=model_id)
        try:
            async with self._client() as client:
                if by == "provider_model":
                    if features is None:
                        features = (await self.state(client=client))["features"]
                    if PAIR_FEATURE not in features:
                        raise ValueError("연결한 Daemon이 조합별 사용량을 지원하지 않습니다.")
                raw = (await client.get("/api/usage/summary", params=params)).raise_for_status().json()
            # Explicitly discard project/workspace names, ids and unrelated dimensions.
            rows = (raw.get("breakdowns") or {}).get(by) or []
            return redact_obj(
                {
                    "range": params,
                    "totals": _metrics(raw["totals"]),
                    "previous": _metrics(raw.get("previous") or {}),
                    "groups": _groups(rows, by, provider_id, model_id),
                    "buckets": [
                        {
                            "date": b.get("key"),
                            **_metrics(b),
                            "groups": _groups(b.get("groups") or [], by, provider_id, model_id),
                        }
                        for b in raw.get("buckets") or []
                        if isinstance(b.get("key"), str)
                    ],
                    "coverage": {
                        k: v
                        for k, v in (raw.get("coverage") or {}).items()
                        if k in COVERAGE and isinstance(v, (int, bool))
                    },
                }
            )
        except ValueError:
            raise
        except (httpx.HTTPError, AttributeError, KeyError, TypeError) as exc:
            raise ValueError("ez-code 실사용 통계를 현재 조회할 수 없습니다.") from exc
