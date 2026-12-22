"""Host-side transparent HTTP/SSE metering and auth-bridge reverse proxy.

Routes per-trial traffic via `/t/<trial_id>/<upstream_path>` so opencode, pi, and omp
require zero custom client headers while giving 100% uniform TTFT, tok/s, harness prompt
tax, token usage, retry, and 429/5xx telemetry across all harnesses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse

from ez_bench.config import CorporateNetworkConfig
from ez_bench.redaction import redact_headers, redact_text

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
    inject_headers: dict[str, str] = field(default_factory=dict)
    extra_secrets: tuple[str, ...] = ()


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
    _saw_error: bool = False

    def summary(self) -> dict[str, Any]:
        avg_ttft = (
            sum(self.ttft_ms_samples) / len(self.ttft_ms_samples) if self.ttft_ms_samples else None
        )
        avg_sys_bytes = (
            int(sum(self.system_prompt_bytes_samples) / len(self.system_prompt_bytes_samples))
            if self.system_prompt_bytes_samples
            else 0
        )
        tok_per_sec: float | None = None
        if self.output_tokens > 0 and self.gen_duration_sec_total >= 0.05:
            tok_per_sec = round(self.output_tokens / self.gen_duration_sec_total, 2)
        return {
            "http_requests": self.http_requests,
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
    """Extract (input_tokens, output_tokens, cached_tokens) from OpenAI or Anthropic JSON."""
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        msg = payload.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("usage"), dict):
            usage = msg["usage"]
    if not isinstance(usage, dict):
        resp = payload.get("response")
        if isinstance(resp, dict) and isinstance(resp.get("usage"), dict):
            usage = resp["usage"]
    if not isinstance(usage, dict):
        return 0, 0, 0

    inp = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    out = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    cached = int(usage.get("cache_read_input_tokens") or 0)
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
    if isinstance(details, dict):
        cached = max(cached, int(details.get("cached_tokens") or 0))
    return inp, out, cached


def parse_sse_usage(raw_stream: bytes) -> tuple[int, int, int]:
    """Scan buffered SSE lines to extract peak usage metrics across streaming events."""
    inp = out = cached = 0
    text = raw_stream.decode("utf-8", errors="ignore")
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("data:"):
            continue
        data = s[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            obj = json.loads(data)
        except Exception:
            continue
        if isinstance(obj, dict):
            i, o, c = extract_usage_from_payload(obj)
            inp = max(inp, i)
            out = max(out, o)
            cached = max(cached, c)
    return inp, out, cached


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
        host = "host.docker.internal" if for_docker else (
            "127.0.0.1" if self.host == "0.0.0.0" else self.host
        )
        return f"http://{host}:{self.bound_port}/t/{trial_id}"

    def _make_upstream_client(self) -> httpx.AsyncClient:
        verify: bool | ssl.SSLContext = True
        if self.corp_net.ca_bundle_path:
            verify = ssl.create_default_context(cafile=self.corp_net.ca_bundle_path)
        return httpx.AsyncClient(
            timeout=httpx.Timeout(connect=30.0, read=600.0, write=120.0, pool=30.0),
            verify=verify,
            trust_env=True,
            follow_redirects=True,
        )

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="ez-bench-metering-proxy", docs_url=None, redoc_url=None)

        @app.get("/health")
        async def health() -> dict[str, Any]:
            return {"ok": True, "active_trials": len(self._routes)}

        @app.api_route("/t/{trial_id}/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
        async def forward(trial_id: str, rest: str, request: Request) -> Response:
            with self._lock:
                route = self._routes.get(trial_id)
                stats = self._stats.get(trial_id)
            if route is None or stats is None:
                return Response(content='{"error":"unknown trial route"}', status_code=404, media_type="application/json")

            body = await request.body()
            upstream_url = f"{route.upstream_base_url.rstrip('/')}/{rest.lstrip('/')}"
            if request.url.query:
                upstream_url = f"{upstream_url}?{request.url.query}"

            out_headers = {
                k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP_HEADERS
            }
            for k, v in route.inject_headers.items():
                out_headers[k] = v

            sys_bytes = extract_system_prompt_bytes(body)
            with self._lock:
                stats.http_requests += 1
                if stats._saw_error:
                    stats.http_retries += 1
                stats.prompt_bytes_total += len(body)
                if sys_bytes > 0:
                    stats.system_prompt_bytes_samples.append(sys_bytes)

            if self._client is None:
                self._client = self._make_upstream_client()

            t_start = time.perf_counter()
            try:
                req = self._client.build_request(
                    method=request.method,
                    url=upstream_url,
                    headers=out_headers,
                    content=body,
                )
                upstream_resp = await self._client.send(req, stream=True)
            except Exception as exc:
                with self._lock:
                    stats._saw_error = True
                    stats.request_logs.append(
                        {
                            "ts": time.time(),
                            "method": request.method,
                            "path": f"/{rest}",
                            "status": 502,
                            "error": redact_text(str(exc), route.extra_secrets),
                            "headers": redact_headers(out_headers, route.extra_secrets),
                        }
                    )
                return Response(
                    content=json.dumps({"error": "upstream_connect_error", "detail": redact_text(str(exc), route.extra_secrets)}),
                    status_code=502,
                    media_type="application/json",
                )

            status_code = upstream_resp.status_code
            resp_headers = {
                k: v for k, v in upstream_resp.headers.items() if k.lower() not in HOP_BY_HOP_HEADERS
            }
            content_type = upstream_resp.headers.get("content-type", "")
            is_sse = "text/event-stream" in content_type.lower()

            with self._lock:
                if status_code == 429:
                    stats.http_429_count += 1
                    stats._saw_error = True
                elif status_code in (401, 403):
                    stats.http_auth_error_count += 1
                    stats._saw_error = True
                elif status_code >= 500:
                    stats.http_5xx_count += 1
                    stats._saw_error = True
                else:
                    stats._saw_error = False

            if is_sse:
                async def sse_gen():
                    first_byte_at: float | None = None
                    buf = bytearray()
                    try:
                        async for chunk in upstream_resp.aiter_bytes():
                            if chunk and first_byte_at is None:
                                first_byte_at = time.perf_counter()
                            if len(buf) < 2_000_000:
                                buf.extend(chunk)
                            yield chunk
                    finally:
                        t_end = time.perf_counter()
                        await upstream_resp.aclose()
                        inp, out, cached = parse_sse_usage(bytes(buf))
                        with self._lock:
                            if first_byte_at is not None:
                                stats.ttft_ms_samples.append((first_byte_at - t_start) * 1000.0)
                                stats.gen_duration_sec_total += max(0.0, t_end - first_byte_at)
                            stats.input_tokens += inp
                            stats.output_tokens += out
                            stats.cached_tokens += cached
                            stats.request_logs.append(
                                {
                                    "ts": time.time(),
                                    "method": request.method,
                                    "path": f"/{rest}",
                                    "status": status_code,
                                    "stream": True,
                                    "ttft_ms": round((first_byte_at - t_start) * 1000.0, 1) if first_byte_at else None,
                                    "duration_ms": round((t_end - t_start) * 1000.0, 1),
                                    "prompt_bytes": len(body),
                                    "system_prompt_bytes": sys_bytes,
                                    "input_tokens": inp,
                                    "output_tokens": out,
                                    "cached_tokens": cached,
                                }
                            )

                return StreamingResponse(sse_gen(), status_code=status_code, headers=resp_headers, media_type=content_type)

            raw_resp = await upstream_resp.aread()
            t_end = time.perf_counter()
            await upstream_resp.aclose()
            inp = out = cached = 0
            try:
                parsed = json.loads(raw_resp)
                if isinstance(parsed, dict):
                    inp, out, cached = extract_usage_from_payload(parsed)
            except Exception:
                pass

            elapsed_ms = (t_end - t_start) * 1000.0
            with self._lock:
                stats.ttft_ms_samples.append(elapsed_ms)
                stats.gen_duration_sec_total += max(0.0, t_end - t_start)
                stats.input_tokens += inp
                stats.output_tokens += out
                stats.cached_tokens += cached
                stats.request_logs.append(
                    {
                        "ts": time.time(),
                        "method": request.method,
                        "path": f"/{rest}",
                        "status": status_code,
                        "stream": False,
                        "ttft_ms": round(elapsed_ms, 1),
                        "duration_ms": round(elapsed_ms, 1),
                        "prompt_bytes": len(body),
                        "system_prompt_bytes": sys_bytes,
                        "input_tokens": inp,
                        "output_tokens": out,
                        "cached_tokens": cached,
                    }
                )
            return Response(content=raw_resp, status_code=status_code, headers=resp_headers)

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
        )
        self._server = uvicorn.Server(config)

        def _run() -> None:
            asyncio.run(self._server.serve(sockets=[sock]))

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
