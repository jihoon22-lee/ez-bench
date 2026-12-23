"""Pluggable headless command builders & JSONL telemetry parsers for opencode, pi, omp (and future CLIs)."""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field

from ez_bench.models import AdapterSnapshot, HarnessKind, ProfileMode, TargetSpec
from ez_bench.telemetry.parser import ParsedHarnessTelemetry as ParsedHarnessTelemetry
from ez_bench.telemetry.parser import parse_harness_jsonl as parse_harness_jsonl


@dataclass(slots=True)
class HarnessInvocation:
    """Exact headless command and environment for running a harness inside an isolated sandbox."""

    harness: HarnessKind
    argv: list[str]
    shell_command: str
    env: dict[str, str] = field(default_factory=dict)
    fairness_notes: list[str] = field(default_factory=list)


def _format_opencode_model(model: str, thinking_level: str | None) -> str:
    if not thinking_level or "#" in model:
        return model
    return f"{model}#{thinking_level}"


def build_harness_invocation(
    *,
    harness: HarnessKind,
    binary_path: str,
    model: str,
    prompt_file: str,
    profile_root: str = "/tmp/ez-bench-profile",
    profile_mode: ProfileMode = ProfileMode.STOCK,
    pin_single_model: bool = True,
    thinking_level: str | None = None,
    proxy_base_url: str | None = None,
    ca_cert_path: str | None = None,
    extra_env: dict[str, str] | None = None,
    extra_args: list[str] | None = None,
) -> HarnessInvocation:
    """Build deterministic, fairness-controlled headless invocation for opencode, pi, or omp."""
    env: dict[str, str] = {
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "NO_COLOR": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "TMPDIR": f"{profile_root}/tmp",
    }
    if ca_cert_path:
        env["SSL_CERT_FILE"] = ca_cert_path
        env["REQUESTS_CA_BUNDLE"] = ca_cert_path
        env["NODE_EXTRA_CA_CERTS"] = ca_cert_path
        env["CURL_CA_BUNDLE"] = ca_cert_path

    if proxy_base_url:
        env["OPENAI_BASE_URL"] = proxy_base_url
        env["OPENAI_API_BASE"] = proxy_base_url
        env["ANTHROPIC_BASE_URL"] = proxy_base_url

    if extra_env:
        env.update(extra_env)

    notes: list[str] = []
    args_extra = list(extra_args or [])

    if harness == HarnessKind.OPENCODE:
        env.setdefault("HOME", f"{profile_root}/home")
        env.setdefault("XDG_CONFIG_HOME", f"{profile_root}/config")
        env.setdefault("XDG_DATA_HOME", f"{profile_root}/data")
        env.setdefault("XDG_CACHE_HOME", f"{profile_root}/cache")
        env.setdefault("XDG_STATE_HOME", f"{profile_root}/state")
        model_arg = _format_opencode_model(model, thinking_level)
        argv = [
            binary_path,
            "run",
            "--standalone",
            "--auto",
            "--format",
            "json",
            "--archived",
            "--model",
            model_arg,
            *args_extra,
        ]
        if profile_mode == ProfileMode.STOCK:
            notes.append("opencode isolated stock XDG profile (no user plugins/skills)")
        else:
            notes.append("opencode user profile snapshot (copy-on-write inside sandbox)")

    elif harness == HarnessKind.PI:
        agent_dir = f"{profile_root}/agent"
        env["PI_CODING_AGENT_DIR"] = agent_dir
        argv = [
            binary_path,
            "--print",
            "--mode",
            "json",
            "--no-session",
            "--agent-dir",
            agent_dir,
            "--model",
            model,
        ]
        if thinking_level:
            argv.extend(["--thinking", thinking_level])
        if profile_mode == ProfileMode.STOCK:
            argv.extend(
                [
                    "--no-extensions",
                    "--no-mcp",
                    "--no-skills",
                    "--no-prompt-templates",
                    "--no-context-files",
                    "--no-themes",
                ]
            )
            notes.append("pi stock mode (--no-extensions --no-mcp --no-skills --no-context-files)")
        else:
            notes.append("pi user profile snapshot (extensions/skills enabled)")
        argv.extend(args_extra)

    elif harness == HarnessKind.OMP:
        agent_dir = f"{profile_root}/agent"
        env["PI_CODING_AGENT_DIR"] = agent_dir
        argv = [
            binary_path,
            "--print",
            "--mode",
            "json",
            "--no-session",
            "--model",
            model,
            "--no-pty",
        ]
        if pin_single_model:
            argv.extend(
                [
                    "--smol",
                    model,
                    "--slow",
                    model,
                    "--plan",
                    model,
                    "--no-prewalk",
                    "--no-judge",
                    "--no-spotlight",
                    "--offline",
                ]
            )
            notes.append("omp single-model pinned (smol/slow/plan locked to target model, native tools kept)")
        if thinking_level:
            argv.extend(["--thinking", thinking_level])
        if profile_mode == ProfileMode.STOCK:
            argv.extend(["--no-extensions"])
            notes.append("omp stock mode (--no-extensions, built-in tools preserved)")
        else:
            notes.append("omp user profile snapshot (user extensions enabled)")
        argv.extend(args_extra)

    elif harness == HarnessKind.CODEX:
        argv = [binary_path, "exec", "--json", "--model", model, *args_extra]
        notes.append("codex headless JSON exec")

    elif harness == HarnessKind.CLAUDE:
        argv = [binary_path, "-p", "--output-format", "stream-json", "--model", model, *args_extra]
        notes.append("claude headless stream-json")

    else:
        argv = [binary_path, *args_extra]
        notes.append("custom CLI harness")

    quoted_cmd = " ".join(shlex.quote(a) for a in argv)
    # Read prompt safely from file to prevent shell quoting issues on multi-line prompts
    shell_cmd = f'{quoted_cmd} "$(cat {shlex.quote(prompt_file)})"'
    return HarnessInvocation(
        harness=harness,
        argv=argv,
        shell_command=shell_cmd,
        env=env,
        fairness_notes=notes,
    )


# Increment when the invocation contract or staging semantics change.
ADAPTER_VERSION = 1


def adapter_snapshot(
    target: TargetSpec,
    *,
    profile: ProfileMode,
    pinned: bool,
    thinking: str | None,
    proxy: bool,
    offline: bool,
) -> AdapterSnapshot:
    # Build from fixed placeholders, never by filtering a real argv, command or environment.
    template = build_harness_invocation(
        harness=target.harness,
        binary_path="",
        model="<target>#<variant>" if "#" in target.model else "<target>",
        profile_root="<profile>",
        prompt_file="",
        profile_mode=profile,
        pin_single_model=pinned,
        thinking_level="<thinking>" if thinking else None,
    )
    return AdapterSnapshot(
        version=ADAPTER_VERSION,
        options=["<isolated>" if arg == "<profile>/agent" else arg for arg in template.argv[1:]],
        profile=profile,
        pin_single_model=pinned,
        proxy=proxy,
        offline=offline,
        has_extra_args=bool(target.extra_args),
    )
