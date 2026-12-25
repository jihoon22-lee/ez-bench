"""Harbor BaseInstalledAgent subclass for offline host-ELF mounting of opencode, pi, and omp."""

from __future__ import annotations

import asyncio
import json
import math
import shlex
import tempfile
from pathlib import Path
from typing import Any

from harbor.agents.installed.base import BaseInstalledAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from ez_bench.adapters.harness import build_harness_invocation
from ez_bench.adapters.native import NativeProfile, prepare_native
from ez_bench.artifacts.workspace import snapshot
from ez_bench.execution.offline import with_relay
from ez_bench.models import HarnessKind, ProfileMode, TargetSpec
from ez_bench.telemetry.parser import parse_log

CONTAINER_BIN_DIR = "/opt/ez-bench/bin"
CONTAINER_CERT_PATH = "/opt/ez-bench/certs/corp-ca.crt"
CONTAINER_PROFILE_ROOT = "/tmp/ez-bench-profile"
CONTAINER_PROMPT_FILE = "/tmp/ez-bench-prompt.txt"
CONTAINER_STREAM_LOG = "/logs/agent/ez-bench-stream.jsonl"
CONTAINER_DIFF_FILE = "/logs/agent/ez-bench.diff"


class EzBenchOfflineAgent(BaseInstalledAgent):
    """Offline Harbor agent that uploads/mounts the host's exact ELF binary (opencode/pi/omp).

    Guarantees:
    - Zero internet package installs inside the benchmark container.
    - Exact binary fidelity with the user's local/ez-code opencode, pi, or omp binary.
    - Stock isolated profile by default, or copy-on-write user profile snapshot on demand.
    - Corporate CA bundle and host metering proxy injection without mutating host profiles.
    """

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        harness: str = "opencode",
        host_binary_path: str = "",
        profile_mode: str = "stock",
        pin_single_model: bool = True,
        thinking_level: str | None = None,
        proxy_base_url: str | None = None,
        corp_ca_path: str | None = None,
        corp_proxy_env: dict[str, str] | None = None,
        user_profile_dir: str | None = None,
        native_config_path: str | None = None,
        allow_env_values: dict[str, str] | None = None,
        extra_args: list[str] | None = None,
        task_timeout_sec: int = 600,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("skip_model_parsing", True)
        super().__init__(logs_dir=logs_dir, model_name=model_name, **kwargs)
        self.harness = HarnessKind(harness)
        self.host_binary_path = host_binary_path
        self.profile_mode = ProfileMode(profile_mode)
        self.pin_single_model = bool(pin_single_model)
        self.thinking_level = thinking_level
        self.proxy_base_url = proxy_base_url
        self.corp_ca_path = corp_ca_path
        self.corp_proxy_env = dict(corp_proxy_env or {})
        self.user_profile_dir = user_profile_dir
        self.native_config_path = native_config_path
        self.allow_env_values = dict(allow_env_values or {})
        self.extra_args = list(extra_args or [])
        self.task_timeout_sec = float(task_timeout_sec)
        self._container_binary = f"{CONTAINER_BIN_DIR}/{self.harness.value}"
        self._container_ca: str | None = None
        self.native: NativeProfile | None = None
        self.target: TargetSpec | None = None
        self.use_relay = False
        self._libc_warning: str = ""

    @staticmethod
    def name() -> str:
        return "ez-bench-offline"

    def version(self) -> str | None:
        return self._version or "offline-host-elf"

    def get_version_command(self) -> str:
        return f"{shlex.quote(self._container_binary)} --version || true"

    async def install(self, environment: BaseEnvironment) -> None:
        """Upload the host's standalone ELF binary + CA bundle offline (no internet needed)."""
        host_bin = Path(self.host_binary_path) if self.host_binary_path else None
        if not host_bin or not await asyncio.to_thread(host_bin.is_file):
            raise RuntimeError(
                f"Host binary for harness '{self.harness.value}' not found: {self.host_binary_path}"
            )

        await environment.exec(
            command=(
                f"mkdir -p {CONTAINER_BIN_DIR} /opt/ez-bench/certs "
                f"{CONTAINER_PROFILE_ROOT}/home {CONTAINER_PROFILE_ROOT}/config "
                f"{CONTAINER_PROFILE_ROOT}/data {CONTAINER_PROFILE_ROOT}/cache "
                f"{CONTAINER_PROFILE_ROOT}/state {CONTAINER_PROFILE_ROOT}/tmp "
                f"{CONTAINER_PROFILE_ROOT}/agent /logs/agent"
            ),
            user="root",
        )

        # Detect Alpine/musl containers early so failures are diagnosed cleanly as infra_container
        libc_check = await environment.exec(command="ldd --version 2>&1 || true", user="root")
        libc_out = f"{libc_check.stdout or ''}\n{libc_check.stderr or ''}".lower()
        if "musl" in libc_out and "gnu libc" not in libc_out and "glibc" not in libc_out:
            self._libc_warning = "Container uses musl libc; host glibc ELF binary may require gcompat."

        # If binary wasn't already bind-mounted, upload it offline from host
        exists_check = await environment.exec(
            command=f"test -x {shlex.quote(self._container_binary)}",
            user="root",
        )
        if exists_check.return_code != 0:
            resolved_bin = await asyncio.to_thread(host_bin.resolve)
            await environment.upload_file(resolved_bin, self._container_binary)
            await environment.exec(command=f"chmod 0755 {shlex.quote(self._container_binary)}", user="root")

        # Inject corporate CA bundle if discovered on host
        ca_path = Path(self.corp_ca_path) if self.corp_ca_path else None
        if ca_path and await asyncio.to_thread(ca_path.is_file):
            await environment.upload_file(ca_path, CONTAINER_CERT_PATH)
            self._container_ca = CONTAINER_CERT_PATH

        # Inject minimal config (stock) or profile snapshot (user) into ephemeral sandbox dir
        await self._stage_profile(environment)
        await snapshot(environment, "before")

    def _materialize_staged_profile(self, root: Path, native: NativeProfile, config_rel: str) -> list[tuple[Path, str]]:
        for source, relative in native.files:
            dest = root / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(source.read_bytes())
        if native.config:
            dest = root / config_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(native.render(self.proxy_base_url), encoding="utf-8")
        auth = native.auth
        if auth:
            dest = root / auth[0]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(auth[1]), encoding="utf-8")
        staged: list[tuple[Path, str]] = []
        for file in sorted(root.rglob("*")):
            if file.is_file():
                file.chmod(0o600)
                staged.append((file, f"{CONTAINER_PROFILE_ROOT}/{file.relative_to(root)}"))
        return staged

    async def _stage_profile(self, environment: BaseEnvironment) -> None:
        """Stage read-only config/profile copies inside /tmp/ez-bench-profile (never touches host)."""
        target = self.target or TargetSpec(
            id="isolated",
            name="isolated",
            harness=self.harness,
            model=self.model_name or "default",
            profile_dir=self.user_profile_dir,
            native_config=self.native_config_path,
        )
        native = self.native or await asyncio.to_thread(
            prepare_native, target, self.profile_mode, self.allow_env_values
        )
        destinations = {
            HarnessKind.OPENCODE: "config/opencode/opencode.json",
            HarnessKind.PI: "agent/models.json",
            HarnessKind.OMP: "agent/models.yml"
            if not native.path or native.path.suffix != ".json"
            else "agent/models.json",
        }
        if self.harness not in destinations:
            return
        # Only the staged copy is mutable. No session database is uploaded.
        with tempfile.TemporaryDirectory(prefix="ez-profile-") as tmp:
            staged = await asyncio.to_thread(
                self._materialize_staged_profile, Path(tmp), native, destinations[self.harness]
            )
            for file, remote in staged:
                await environment.exec(
                    command=f"mkdir -p {shlex.quote(str(Path(remote).parent))}", user="root"
                )
                await environment.upload_file(file, remote)
        if environment.default_user is not None:
            await environment.exec(
                command=f"chown -R {shlex.quote(str(environment.default_user))} {CONTAINER_PROFILE_ROOT}",
                user="root",
            )

    @staticmethod
    def _write_temp_prompt(instruction: str) -> Path:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as tmp:
            tmp.write(instruction)
            return Path(tmp.name)

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        """Execute harness non-interactively, collect JSONL stream + git diff, and populate context."""
        local_prompt = await asyncio.to_thread(self._write_temp_prompt, instruction)
        try:
            await environment.upload_file(local_prompt, CONTAINER_PROMPT_FILE)
        finally:
            await asyncio.to_thread(local_prompt.unlink, True)

        merged_env: dict[str, str] = {}
        merged_env.update(self.corp_proxy_env)
        merged_env.update(self.allow_env_values)

        inv = build_harness_invocation(
            harness=self.harness,
            binary_path=self._container_binary,
            model=self.model_name or "default",
            prompt_file=CONTAINER_PROMPT_FILE,
            profile_root=CONTAINER_PROFILE_ROOT,
            profile_mode=self.profile_mode,
            pin_single_model=self.pin_single_model,
            thinking_level=self.thinking_level,
            proxy_base_url=self.proxy_base_url,
            ca_cert_path=self._container_ca,
            extra_env=merged_env,
            extra_args=self.extra_args,
        )

        # Capture full stdout/stderr into structured log file inside /logs/agent
        run_cmd = f"({inv.shell_command}) > {shlex.quote(CONTAINER_STREAM_LOG)} 2>&1"
        if self.use_relay:
            run_cmd = with_relay(run_cmd)
        try:
            await self.exec_as_agent(
                environment,
                command=f"bash -lc {shlex.quote(run_cmd)}",
                env=inv.env,
                timeout_sec=math.ceil(self.task_timeout_sec),
            )
        finally:
            # Do not attribute verifier writes to the harness.
            await snapshot(environment, "after")

    def populate_context_post_run(self, context: AgentContext) -> None:
        """Harbor invokes this after log sync, including nonzero exits and timeouts."""
        stream = self.logs_dir / "ez-bench-stream.jsonl"
        tel = parse_log(stream, self.harness, keep_events=False)
        context.n_input_tokens = tel.input_tokens + tel.cached_tokens + tel.cache_write_tokens
        context.n_cache_tokens = tel.cached_tokens
        context.n_output_tokens = tel.output_tokens
        context.cost_usd = tel.cost_usd
        context.metadata = {
            "ez_bench": {"turns": tel.turns, "tool_calls": tel.tool_calls, "libc_warning": self._libc_warning}
        }
