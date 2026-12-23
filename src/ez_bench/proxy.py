"""Host-side transparent HTTP/SSE metering and auth-bridge reverse proxy.

Routes per-trial traffic via `/t/<trial_id>/<upstream_path>` so opencode, pi, and omp
require no custom client headers while recording observed TTFT, tok/s, harness prompt
tax, token usage, retry, and 429/5xx telemetry across all harnesses.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse

from ez_bench.config import CorporateNetworkConfig
from ez_bench.redaction import redact_text, server_log_config
from ez_bench.telemetry.http import StreamMeter, Usage

logger = logging.getLogger("ez_bench.proxy")

HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)


@dataclass(slots=True)
class TrialProxyRoute:
    """Routing and auth-bridge config for one active trial."""

    trial_id: str
    upstream_base_url: str
    inject_headers: dict[str, str] = field(default_factory=dict, repr=False)
    extra_secrets: tuple[str, ...] = field(default=(), repr=False)
    model: str = ""
    pin_single_model: bool = False
    route_key: str = field(default_factory=lambda: secrets.token_urlsafe(24), repr=False)


@dataclass(slots=True)
class ProxyTrialStats:
    """Uniform network-level metrics captured for a single trial."""

    http_requests: int = 0
    http_retries: int = 0
    http_429_count: int = 0
    http_5xx_count: int = 0
    http_auth_error_count: int = 0
    prompt_bytes_total: int = 0
    system_prompt_bytes_samples: list[int] = field(default_factory=list)
    ttft_ms_samples: list[float] = field(default_factory=list)
    gen_duration_sec_total: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    request_logs: list[dict[str, Any]] = field(default_factory=list)
    failed_requests: set[bytes] = field(default_factory=set)
    terminal_status: int | None = None
    model_mismatch: bool = False
    successful_requests: int = 0
    usage_samples: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    generated_tokens: int = 0

    def record(self, http: dict, meter: StreamMeter, start: float, end: float, fingerprint: bytes) -> None:
        code = http["status"]
        http["duration_ms"] = round((end - start) * 1000, 1)
        self.request_logs.append(http)
        # Native CLIs also discover models and service capabilities via GET.
        # Those probes are not generation attempts and cannot invalidate a grade.
        if not http["inference"]:
            return
        self.terminal_status = code
        if not 200 <= code < 300:
            self.failed_requests.add(fingerprint)
            self.http_429_count += int(code == 429)
            self.http_5xx_count += int(code >= 500)
            self.http_auth_error_count += int(code in (401, 403))
            return
        self.successful_requests += 1
        self.system_prompt_bytes_samples.append(http["system_prompt_bytes"])
        u = meter.usage
        self.input_tokens += u.input
        self.output_tokens += u.output
        self.cached_tokens += u.read
        self.cache_write_tokens += u.write
        self.reasoning_tokens += u.reasoning
        self.usage_samples += int(u.reported)
        http.update(
            input_tokens=u.input, output_tokens=u.output, cached_tokens=u.read, usage_reported=u.reported
        )
        if meter.first_byte_at is not None:
            http["first_byte_ms"] = round((meter.first_byte_at - start) * 1000, 1)
        if meter.first_token_at is not None:
            http["ttft_ms"] = round((meter.first_token_at - start) * 1000, 1)
            self.ttft_ms_samples.append(http["ttft_ms"])
            if u.output > 0:
                self.gen_duration_sec_total += max(0, end - meter.first_token_at)
                self.generated_tokens += u.output

    def summary(self) -> dict[str, Any]:
        avg_ttft = sum(self.ttft_ms_samples) / len(self.ttft_ms_samples) if self.ttft_ms_samples else None
        avg_sys_bytes = (
            int(sum(self.system_prompt_bytes_samples) / len(self.system_prompt_bytes_samples))
            if self.system_prompt_bytes_samples
            else 0
        )
        tok_per_sec: float | None = None
        if self.generated_tokens > 0 and self.gen_duration_sec_total >= 0.05:
            tok_per_sec = round(self.generated_tokens / self.gen_duration_sec_total, 2)
        return {
            "http_requests": self.http_requests,
            "measured_requests": self.successful_requests,
            "ttft_samples": len(self.ttft_ms_samples),
            "successful_requests": self.successful_requests,
            "usage_samples": self.usage_samples,
            "cache_write_tokens": self.cache_write_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "terminal_status": self.terminal_status,
            "model_mismatch": self.model_mismatch,
            "http_retries": self.http_retries,
            "http_429_count": self.http_429_count,
            "http_5xx_count": self.http_5xx_count,
            "http_auth_error_count": self.http_auth_error_count,
            "prompt_bytes_total": self.prompt_bytes_total,
            "system_prompt_bytes": avg_sys_bytes,
            "ttft_ms": round(avg_ttft, 1) if avg_ttft is not None else None,
            "tokens_per_sec": tok_per_sec,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_tokens": self.cached_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
            "request_logs": list(self.request_logs),
        }


def extract_system_prompt_bytes(body: bytes) -> int:
    """Measure system/developer prompt + tool schema size ('harness tax') from LLM request JSON."""
    if not body:
        return 0
    try:
        payload = json.loads(body)
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0

    total = 0
    # OpenAI Chat Completions & Responses API
    if isinstance(payload.get("instructions"), str):
        total += len(payload["instructions"].encode("utf-8"))
    messages = payload.get("messages") or payload.get("input")
    if isinstance(messages, list):
        for msg in messages:
            if isinstance(msg, dict) and msg.get("role") in ("system", "developer"):
                content = msg.get("content", "")
                if isinstance(content, str):
                    total += len(content.encode("utf-8"))
                else:
                    total += len(json.dumps(content, ensure_ascii=False).encode("utf-8"))
    # Anthropic Messages API
    sys_field = payload.get("system")
    if isinstance(sys_field, str):
        total += len(sys_field.encode("utf-8"))
    elif isinstance(sys_field, list):
        total += len(json.dumps(sys_field, ensure_ascii=False).encode("utf-8"))
    # Tool definitions sent every turn also constitute harness prompt tax
    tools = payload.get("tools")
    if isinstance(tools, list) and tools:
        total += len(json.dumps(tools, ensure_ascii=False).encode("utf-8"))
    return total


def extract_usage_from_payload(payload: dict[str, Any]) -> tuple[int, int, int]:
    usage = Usage()
    usage.update(payload)
    return usage.input, usage.output, usage.read


def parse_sse_usage(raw_stream: bytes) -> tuple[int, int, int]:
    meter = StreamMeter()
    meter.feed(raw_stream, 0.0)
    meter.finish(0.0)
    return meter.usage.input, meter.usage.output, meter.usage.read


def upstream_url(base: str, rest: str, query: str) -> str:
    parts = urlsplit(base)
    prefix = parts.path.rstrip("/")
    route = rest.lstrip("/")
    if prefix.endswith("/v1") and route.startswith("v1/"):
        route = route[3:]
    return urlunsplit((parts.scheme, parts.netloc, f"{prefix}/{route}", query, ""))


class MeteringProxyServer:
    """In-process reverse proxy for uniform multi-harness metering & corporate auth bridging."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        corp_net: CorporateNetworkConfig | None = None,
    ) -> None:
        self.host = host
        self.requested_port = port
        self.bound_port: int = port
        self.corp_net = corp_net or CorporateNetworkConfig.discover()
        self._routes: dict[str, TrialProxyRoute] = {}
        self._stats: dict[str, ProxyTrialStats] = {}
        self._lock = threading.RLock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._client: httpx.AsyncClient | None = None
        self.app = self._build_app()

    def register_trial(self, route: TrialProxyRoute) -> str:
        with self._lock:
            self._routes[route.trial_id] = route
            self._stats[route.trial_id] = ProxyTrialStats()
        return self.trial_base_url(route.trial_id)

    def unregister_trial(self, trial_id: str) -> dict[str, Any]:
        with self._lock:
            self._routes.pop(trial_id, None)
            stats = self._stats.pop(trial_id, None)
        return stats.summary() if stats else ProxyTrialStats().summary()

    def get_trial_stats(self, trial_id: str) -> dict[str, Any]:
        with self._lock:
            stats = self._stats.get(trial_id)
            return stats.summary() if stats else ProxyTrialStats().summary()

    def trial_base_url(self, trial_id: str, *, for_docker: bool = False) -> str:
        host = (
            "host.docker.internal" if for_docker else ("127.0.0.1" if self.host == "0.0.0.0" else self.host)
        )
        with self._lock:
            key = self._routes[trial_id].route_key
        return f"http://{host}:{self.bound_port}/t/{trial_id}/{key}"

    def _make_upstream_client(self) -> httpx.AsyncClient:
        verify: bool | ssl.SSLContext = True
        if self.corp_net.ca_bundle_path:
            verify = ssl.create_default_context(cafile=self.corp_net.ca_bundle_path)
        return httpx.AsyncClient(
            timeout=httpx.Timeout(connect=30.0, read=600.0, write=120.0, pool=30.0),
            verify=verify,
            trust_env=True,
            follow_redirects=False,
        )

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="ez-bench-metering-proxy", docs_url=None, redoc_url=None)

        @app.get("/health")
        async def health() -> dict[str, Any]:
            return {"ok": True, "active_trials": len(self._routes)}

        @app.api_route("/t/{trial_id}/{key}/{rest:path}", methods=["GET", "POST"])
        async def forward(trial_id: str, key: str, rest: str, request: Request) -> Response:
            with self._lock:
                route = self._routes.get(trial_id)
                stats = self._stats.get(trial_id)
            if not route or not stats or not secrets.compare_digest(key.encode(), route.route_key.encode()):
                return Response(status_code=404)
            body = await request.body()
            try:
                data = json.loads(body)
                data = data if isinstance(data, dict) else {}
            except ValueError:
                data = {}
            model = str(data.get("model") or "")
            url = upstream_url(route.upstream_base_url, rest, request.url.query)
            headers = {
                k.lower(): v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP_HEADERS
            }
            for k, v in route.inject_headers.items():
                headers[k.lower()] = v
            headers["accept-encoding"] = "identity"
            inference = request.method == "POST" and any(
                k in data for k in ("messages", "input", "prompt", "contents")
            )
            info = {
                "inference": inference,
                "ts": time.time(),
                "method": request.method,
                "path": redact_text("/" + rest, route.extra_secrets),
                "model": redact_text(model, route.extra_secrets),
                "prompt_bytes": len(body),
                "system_prompt_bytes": extract_system_prompt_bytes(body),
            }
            # Attribute a retry only to the same model, endpoint and conversation.
            fingerprint = hashlib.sha256(
                json.dumps(
                    [
                        request.method,
                        rest,
                        model,
                        data.get("messages"),
                        data.get("input"),
                        data.get("instructions"),
                    ],
                    sort_keys=True,
                ).encode()
            ).digest()
            with self._lock:
                stats.http_requests += 1
                if inference and fingerprint in stats.failed_requests:
                    stats.http_retries += 1
                    stats.failed_requests.discard(fingerprint)
                if inference:
                    stats.prompt_bytes_total += len(body)
                if (
                    inference
                    and route.pin_single_model
                    and model
                    and route.model
                    and model not in (route.model, route.model.partition("/")[2])
                ):
                    stats.model_mismatch = True

            if self._client is None:
                self._client = self._make_upstream_client()
            meter = StreamMeter()
            start = time.perf_counter()

            def finish() -> None:
                with self._lock:
                    stats.record(info, meter, start, time.perf_counter(), fingerprint)

            try:
                req = self._client.build_request(
                    method=request.method, url=url, headers=headers, content=body
                )
                upstream = await self._client.send(req, stream=True)
            except httpx.HTTPError as exc:
                info.update(error=type(exc).__name__, status=502)
                finish()
                return Response(
                    content='{"error":"upstream_connect_error"}',
                    status_code=502,
                    media_type="application/json",
                )
            status = upstream.status_code
            response_headers = {
                k: v
                for k, v in upstream.headers.items()
                if k.lower() not in HOP_BY_HOP_HEADERS | {"content-encoding", "set-cookie"}
            }
            is_sse = "text/event-stream" in upstream.headers.get("content-type", "").lower()
            info.update(status=status, stream=is_sse)
            if is_sse:

                async def sse():
                    try:
                        async for chunk in upstream.aiter_bytes():
                            meter.feed(chunk, time.perf_counter())
                            yield chunk
                    except (httpx.HTTPError, asyncio.CancelledError):
                        info["interrupted"] = True
                        raise
                    finally:
                        meter.finish(time.perf_counter())
                        finish()
                        await upstream.aclose()

                return StreamingResponse(sse(), status_code=status, headers=response_headers)
            try:
                raw = await upstream.aread()
                try:
                    payload = json.loads(raw)
                    if isinstance(payload, dict):
                        meter.usage.update(payload)
                except ValueError:
                    pass
                return Response(content=raw, status_code=status, headers=response_headers)
            finally:
                finish()
                await upstream.aclose()

        return app

    def start(self) -> int:
        """Start the background proxy server thread and return the bound TCP port."""
        if self._thread is not None and self._thread.is_alive():
            return self.bound_port

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.requested_port))
        self.bound_port = int(sock.getsockname()[1])
        sock.listen(128)

        config = uvicorn.Config(
            self.app,
            host=self.host,
            port=self.bound_port,
            log_level="warning",
            access_log=False,
            log_config=server_log_config(),
        )
        self._server = uvicorn.Server(config)

        def _run() -> None:
            async def serve():
                try:
                    await self._server.serve(sockets=[sock])
                finally:
                    if self._client:
                        await self._client.aclose()
                        self._client = None

            asyncio.run(serve())

        self._thread = threading.Thread(target=_run, name="ez-bench-proxy", daemon=True)
        self._thread.start()

        # Wait briefly until uvicorn marks started
        deadline = time.monotonic() + 5.0
        while not self._server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.bound_port

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None
        self._server = None
