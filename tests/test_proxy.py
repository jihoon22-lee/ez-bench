"""Tests for host transparent metering & auth-bridge reverse proxy."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ez_bench.proxy import MeteringProxyServer, TrialProxyRoute


def _start_mock_upstream() -> tuple[str, uvicorn.Server, threading.Thread]:
    app = FastAPI()
    state = {"calls": 0}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        state["calls"] += 1
        auth = request.headers.get("authorization", "")
        body = await request.json()
        if body.get("force_429") and state["calls"] == 1:
            return JSONResponse({"error": "rate_limit"}, status_code=429)
        if body.get("stream"):

            async def gen():
                yield f"data: {json.dumps({'choices': [{'delta': {'content': 'hello'}}]})}\n\n".encode()
                await asyncio.sleep(0.06)
                yield (
                    f"data: {json.dumps({'usage': {'prompt_tokens': 500, 'completion_tokens': 60, 'prompt_tokens_details': {'cached_tokens': 120}}})}\n\n"
                ).encode()
                yield b"data: [DONE]\n\n"

            return StreamingResponse(gen(), media_type="text/event-stream")
        return JSONResponse(
            {
                "id": "cmpl-1",
                "echo_auth_present": auth.startswith("Bearer "),
                "usage": {"prompt_tokens": 300, "completion_tokens": 45},
            }
        )

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(16)
    srv = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    th = threading.Thread(target=lambda: asyncio.run(srv.serve(sockets=[sock])), daemon=True)
    th.start()
    deadline = time.monotonic() + 5.0
    while not srv.started and time.monotonic() < deadline:
        time.sleep(0.02)
    return f"http://127.0.0.1:{port}", srv, th


@pytest.mark.asyncio
async def test_metering_proxy_measures_ttft_tax_usage_and_429_retries() -> None:
    upstream_url, up_srv, up_th = _start_mock_upstream()
    proxy = MeteringProxyServer(host="127.0.0.1", port=0)
    proxy.start()
    try:
        base = proxy.register_trial(
            TrialProxyRoute(
                trial_id="trial-xyz",
                upstream_base_url=upstream_url,
                inject_headers={"Authorization": "Bearer host-secret-token-999"},
                extra_secrets=("host-secret-token-999",),
            )
        )

        payload_common = {
            "model": "pics/PICS LLM",
            "messages": [
                {"role": "system", "content": "You are a coding harness." * 20},
                {"role": "user", "content": "Fix calc.py"},
            ],
            "tools": [{"type": "function", "function": {"name": "edit"}}],
        }

        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            # 1st call returns 429
            r1 = await client.post(f"{base}/v1/chat/completions", json={**payload_common, "force_429": True})
            assert r1.status_code == 429

            # 2nd call succeeds non-streaming and proves host injected Authorization
            r2 = await client.post(f"{base}/v1/chat/completions", json=payload_common)
            assert r2.status_code == 200
            assert r2.json()["echo_auth_present"] is True

            # 3rd call succeeds streaming SSE
            r3 = await client.post(f"{base}/v1/chat/completions", json={**payload_common, "stream": True})
            assert r3.status_code == 200
            assert "[DONE]" in r3.text
            # OMP performs several metadata GET requests after a valid response.
            assert (await client.get(f"{base}/v1/models")).status_code == 404

        summary = proxy.unregister_trial("trial-xyz")
        assert summary["http_requests"] == 4
        assert summary["measured_requests"] == 2
        assert summary["terminal_status"] == 200
        assert summary["ttft_samples"] == 1
        assert not summary["request_logs"][-1]["inference"]
        assert summary["http_429_count"] == 1
        assert summary["http_retries"] == 1
        assert summary["input_tokens"] == 800
        assert summary["output_tokens"] == 105
        assert summary["cached_tokens"] == 120
        assert summary["system_prompt_bytes"] > 400
        assert summary["ttft_ms"] is not None
        assert summary["tokens_per_sec"] is not None
    finally:
        proxy.stop()
        up_srv.should_exit = True
        up_th.join(timeout=3.0)
