"""Networkless Docker execution with a per-trial Unix socket for model inference."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import shutil
import socket
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import toml
import yaml

from ez_bench.artifacts.bundle import check_task

# Transport code runs inside an image that already provides Python 3.
# It can reach just one host-side Unix socket, not a bridge network.
RELAY = """
import asyncio, socket
async def pipe(reader, writer):
    try:
        while True:
            data = await reader.read(65536)
            if not data: break
            writer.write(data)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()
async def accept(reader, writer):
    sock = writer.get_extra_info('socket')
    if sock is not None:
        try: sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError: pass
    incoming, outgoing = await asyncio.open_unix_connection('/opt/ez-model/bridge.sock')
    await asyncio.gather(pipe(reader, outgoing), pipe(incoming, writer))
async def main():
    server = await asyncio.start_server(accept, '127.0.0.1', 19171)
    open('/tmp/ez-bench-profile/tmp/relay.ready', 'w').close()
    async with server:
        await server.serve_forever()
asyncio.run(main())
"""


def with_relay(command: str) -> str:
    return (
        f"python3 -I -c {shlex.quote(RELAY)} & bridge=$!; "
        "trap 'kill $bridge 2>/dev/null || true' EXIT; "
        "for i in {1..100}; do test -f /tmp/ez-bench-profile/tmp/relay.ready && break; sleep 0.02; done; "
        "test -f /tmp/ez-bench-profile/tmp/relay.ready || exit 125; " + command
    )


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()


@asynccontextmanager
async def docker_context(
    task: Path, tmp: Path, *, offline: bool, url: str | None, expected_image: str | None = None
):
    overlay = tmp / "compose.yaml"
    if not offline:
        overlay.write_text(
            'services:\n  main:\n    extra_hosts:\n      - "host.docker.internal:host-gateway"\n'
        )
        yield task, overlay, url
        return

    ready = await asyncio.to_thread(check_task, task)
    if not ready["ready"]:
        raise ValueError("폐쇄망 준비 실패 · " + " ".join(ready["reasons"]))
    if expected_image and ready["image_digest"] != expected_image:
        raise ValueError("폐쇄망 이미지가 실행 계획과 다릅니다.")
    local_task = tmp / "offline" / task.name
    shutil.copytree(task, local_task)
    definition = local_task / "task.toml"
    cfg = toml.load(definition)
    env = cfg.setdefault("environment", {})
    env["docker_image"] = ready["image"]
    for group in (env, cfg.setdefault("agent", {}), cfg.setdefault("verifier", {})):
        group.pop("allowed_hosts", None)
        group.pop("allow_internet", None)
        group["network_mode"] = "no-network"
    definition.write_text(toml.dumps(cfg), encoding="utf-8")
    main = {"network_mode": "none", "pull_policy": "never"}
    local_url = None
    async with contextlib.AsyncExitStack() as stack:
        if url:
            port = urlsplit(url).port

            async def relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
                try:
                    incoming, outgoing = await asyncio.open_connection("127.0.0.1", port)
                    sock_out = outgoing.get_extra_info("socket")
                    if sock_out is not None:
                        with contextlib.suppress(OSError):
                            sock_out.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    await asyncio.gather(_pipe(reader, outgoing), _pipe(incoming, writer))
                finally:
                    writer.close()

            mount = tmp / "model"
            # Linux sockaddr_un.sun_path has 108 bytes including the terminator.
            # A deep TMPDIR or non-ASCII path can exceed it before Docker starts.
            if len(os.fsencode(mount / "bridge.sock")) >= 108:
                private = stack.enter_context(tempfile.TemporaryDirectory(prefix="ez-bridge-", dir="/tmp"))
                mount = Path(private) / "model"
            mount.mkdir(mode=0o755)
            mount.chmod(0o755)
            sock = mount / "bridge.sock"
            server = await asyncio.start_unix_server(relay, path=str(sock))
            await stack.enter_async_context(server)
            # The parent is a private temporary dir. The mounted child must also
            # work for tasks with an unprivileged agent user.
            sock.chmod(0o666)
            main["volumes"] = [f"{mount}:/opt/ez-model:ro"]
            local_url = "http://127.0.0.1:19171" + urlsplit(url).path
        overlay.write_text(yaml.safe_dump({"services": {"main": main}}), encoding="utf-8")
        yield local_task, overlay, local_url
