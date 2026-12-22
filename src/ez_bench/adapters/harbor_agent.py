"""Harbor BaseInstalledAgent subclass for offline host-ELF mounting of opencode, pi, and omp."""

from __future__ import annotations

import json
import os
import pwd
import shlex
import tempfile
from pathlib import Path
from typing import Any

from harbor.agents.installed.base import BaseInstalledAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from ez_bench.adapters.harness import build_harness_invocation, parse_harness_jsonl
from ez_bench.models import HarnessKind, ProfileMode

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
        self.task_timeout_sec = int(task_timeout_sec)
        self._container_binary = f"{CONTAINER_BIN_DIR}/{self.harness.value}"
        self._container_ca: str | None = None
        self._last_exit_code: int = 0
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
        if not self.host_binary_path or not Path(self.host_binary_path).is_file():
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
            await environment.upload_file(Path(self.host_binary_path).resolve(), self._container_binary)
            await environment.exec(command=f"chmod 0755 {shlex.quote(self._container_binary)}", user="root")

        # Inject corporate CA bundle if discovered on host
        if self.corp_ca_path and Path(self.corp_ca_path).is_file():
            await environment.upload_file(Path(self.corp_ca_path), CONTAINER_CERT_PATH)
            self._container_ca = CONTAINER_CERT_PATH

        # Inject minimal config (stock) or profile snapshot (user) into ephemeral sandbox dir
        await self._stage_profile(environment)

    async def _stage_profile(self, environment: BaseEnvironment) -> None:
        """Stage read-only config/profile copies inside /tmp/ez-bench-profile (never touches host)."""
        os_home = Path.home()
        try:
            os_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        except Exception:
            pass

        if self.harness == HarnessKind.OPENCODE:
            await environment.exec(
                command=(
                    f"mkdir -p {CONTAINER_PROFILE_ROOT}/config/opencode "
                    f"{CONTAINER_PROFILE_ROOT}/data/opencode"
                ),
                user="root",
            )
            cfg_candidates = [
                Path(self.native_config_path) if self.native_config_path else None,
                os_home / ".config" / "opencode" / "opencode.json",
            ]
            cfg_src = next((p for p in cfg_candidates if p and p.is_file()), None)
            if cfg_src is not None:
                if self.profile_mode == ProfileMode.STOCK:
                    # Strip user plugins/mcp/instructions in stock mode while keeping provider/model definitions
                    try:
                        parsed_cfg = json.loads(cfg_src.read_text(encoding="utf-8"))
                        if isinstance(parsed_cfg, dict):
                            for drop_k in ("plugin", "plugins", "mcp", "instructions", "agent", "command"):
                                parsed_cfg.pop(drop_k, None)
                            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as tf:
                                json.dump(parsed_cfg, tf, ensure_ascii=False, indent=2)
                                cleaned = Path(tf.name)
                            try:
                                await environment.upload_file(
                                    cleaned, f"{CONTAINER_PROFILE_ROOT}/config/opencode/opencode.json"
                                )
                            finally:
                                cleaned.unlink(missing_ok=True)
                        else:
                            await environment.upload_file(
                                cfg_src, f"{CONTAINER_PROFILE_ROOT}/config/opencode/opencode.json"
                            )
                    except Exception:
                        await environment.upload_file(
                            cfg_src, f"{CONTAINER_PROFILE_ROOT}/config/opencode/opencode.json"
                        )
                else:
                    await environment.upload_file(
                        cfg_src, f"{CONTAINER_PROFILE_ROOT}/config/opencode/opencode.json"
                    )

            auth_candidates = [
                (Path(self.user_profile_dir) / "data" / "opencode" / "auth.json")
                if self.user_profile_dir
                else None,
                os_home / ".local" / "share" / "opencode" / "auth.json",
            ]
            auth_src = next((p for p in auth_candidates if p and p.is_file()), None)
            if auth_src is not None:
                await environment.upload_file(auth_src, f"{CONTAINER_PROFILE_ROOT}/data/opencode/auth.json")

        elif self.harness in (HarnessKind.PI, HarnessKind.OMP):
            default_dir = os_home / (".pi" if self.harness == HarnessKind.PI else ".omp") / "agent"
            src_dir = Path(self.user_profile_dir) if self.user_profile_dir else default_dir
            if src_dir.is_dir():
                if self.profile_mode == ProfileMode.USER:
                    await environment.upload_dir(src_dir, f"{CONTAINER_PROFILE_ROOT}/agent")
                else:
                    # Stock mode: stage ONLY minimal provider/model/auth registry files (no skills/extensions/sessions)
                    stock_files = (
                        ("models.json", "auth.json", "models-store.json")
                        if self.harness == HarnessKind.PI
                        else ("models.yml", "models.json", "auth.json", "agent.db", "models.db")
                    )
                    for fname in stock_files:
                        fpath = src_dir / fname
                        if fpath.is_file():
                            await environment.upload_file(fpath, f"{CONTAINER_PROFILE_ROOT}/agent/{fname}")
        elif self.native_config_path and Path(self.native_config_path).is_file():
            dest_name = Path(self.native_config_path).name
            await environment.upload_file(
                Path(self.native_config_path),
                f"{CONTAINER_PROFILE_ROOT}/agent/{dest_name}",
            )

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        """Execute harness non-interactively, collect JSONL stream + git diff, and populate context."""
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as tmp:
            tmp.write(instruction)
            local_prompt = Path(tmp.name)
        try:
            await environment.upload_file(local_prompt, CONTAINER_PROMPT_FILE)
        finally:
            local_prompt.unlink(missing_ok=True)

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
        run_cmd = (
            f"set -o pipefail; ({inv.shell_command}) 2>&1 | tee {shlex.quote(CONTAINER_STREAM_LOG)}"
        )
        res = await self.exec_as_agent(
            environment,
            command=f"bash -lc {shlex.quote(run_cmd)}",
            env=inv.env,
            timeout_sec=self.task_timeout_sec,
        )
        self._last_exit_code = int(getattr(res, "return_code", 0) or 0)

        # Capture workspace git diff if the task workspace is a git repo
        await environment.exec(
            command=(
                f"(git diff --stat && echo '---DIFF---' && git diff) > {shlex.quote(CONTAINER_DIFF_FILE)} 2>/dev/null "
                f"|| true"
            ),
            user="root",
        )

        # Download logs back to host trial log directory
        local_stream = self.logs_dir / "ez-bench-stream.jsonl"
        local_diff = self.logs_dir / "ez-bench.diff"
        try:
            await environment.download_file(CONTAINER_STREAM_LOG, local_stream)
        except Exception:
            # Fallback to stdout returned by exec
            raw_fallback = f"{getattr(res, 'stdout', '') or ''}\n{getattr(res, 'stderr', '') or ''}"
            local_stream.write_text(raw_fallback, encoding="utf-8")

        try:
            await environment.download_file(CONTAINER_DIFF_FILE, local_diff)
        except Exception:
            pass

        raw_stream = local_stream.read_text(encoding="utf-8", errors="replace") if local_stream.is_file() else ""
        parsed = parse_harness_jsonl(raw_stream, self.harness)

        context.n_input_tokens = parsed.input_tokens
        context.n_output_tokens = parsed.output_tokens
        context.n_cache_tokens = parsed.cached_tokens
        context.cost_usd = parsed.cost_usd
        context.metadata = {
            **(context.metadata or {}),
            "ez_bench": {
                "harness": self.harness.value,
                "exit_code": self._last_exit_code,
                "libc_warning": self._libc_warning,
                "fairness_notes": inv.fairness_notes,
                "turns": parsed.turns,
                "tool_calls": parsed.tool_calls,
                "tool_errors": parsed.tool_errors,
                "edit_calls": parsed.edit_calls,
                "edit_errors": parsed.edit_errors,
                "input_tokens": parsed.input_tokens,
                "output_tokens": parsed.output_tokens,
                "cached_tokens": parsed.cached_tokens,
                "cost_usd": parsed.cost_usd,
                "error_messages": parsed.error_messages[:20],
                "stream_path": str(local_stream),
                "diff_path": str(local_diff) if local_diff.is_file() else None,
            },
        }
        (self.logs_dir / "ez-bench-meta.json").write_text(
            json.dumps(context.metadata["ez_bench"], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
