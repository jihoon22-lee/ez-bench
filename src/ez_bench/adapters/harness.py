"""Pluggable headless command builders & JSONL telemetry parsers for opencode, pi, omp (and future CLIs)."""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from typing import Any

from ez_bench.models import HarnessKind, ProfileMode

EDIT_TOOL_NAMES = frozenset(
    {
        "edit",
        "write",
        "patch",
        "apply_patch",
        "str_replace",
        "hashline",
        "replace_file_content",
        "multi_edit",
        "create_file",
    }
)


@dataclass(slots=True)
class HarnessInvocation:
    """Exact headless command and environment for running a harness inside an isolated sandbox."""

    harness: HarnessKind
    argv: list[str]
    shell_command: str
    env: dict[str, str] = field(default_factory=dict)
    fairness_notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ParsedHarnessTelemetry:
    """Normalized execution telemetry extracted from opencode / pi / omp JSONL event streams."""

    turns: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    edit_calls: int = 0
    edit_errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0
    error_messages: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)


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


def _is_edit_tool(name: str) -> bool:
    norm = name.strip().lower().split(".")[-1].split("__")[-1]
    return norm in EDIT_TOOL_NAMES or "edit" in norm or "patch" in norm or norm == "write"


def parse_harness_jsonl(raw_text: str, harness: HarnessKind) -> ParsedHarnessTelemetry:
    """Parse structured JSONL output from opencode, pi, or omp into normalized metrics."""
    tel = ParsedHarnessTelemetry()
    seen_turns = 0

    for line in raw_text.splitlines():
        s = line.strip()
        if not s:
            continue
        if not s.startswith("{"):
            # Capture non-JSON error lines for failure classification
            low = s.lower()
            if any(k in low for k in ("error", "exception", "429", "401", "403", "502", "503", "failed")):
                tel.error_messages.append(s[:400])
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue

        tel.events.append(ev)
        ev_type = str(ev.get("type") or ev.get("event") or "").lower()

        # Turn / step counting
        if ev_type in ("step_start", "step-start", "turn_start", "turn-start", "message_start"):
            seen_turns += 1

        # OpenCode V2 event shapes: part.type == tool / step-finish
        part = ev.get("part") if isinstance(ev.get("part"), dict) else None
        if part is not None:
            ptype = str(part.get("type") or "").lower()
            if ptype == "step-start":
                seen_turns += 1
            elif ptype == "tool":
                tname = str(part.get("tool") or part.get("name") or "")
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                status = str(state.get("status") or "").lower()
                if status in ("completed", "error", "failed") or ev_type == "tool_use":
                    tel.tool_calls += 1
                    is_err = status in ("error", "failed") or bool(state.get("error"))
                    if is_err:
                        tel.tool_errors += 1
                        if state.get("error"):
                            tel.error_messages.append(str(state.get("error"))[:400])
                    if _is_edit_tool(tname):
                        tel.edit_calls += 1
                        if is_err:
                            tel.edit_errors += 1
            elif ptype == "step-finish":
                tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
                tel.input_tokens += int(tokens.get("input") or 0)
                tel.output_tokens += int(tokens.get("output") or 0)
                cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
                tel.cached_tokens += int(cache.get("read") or 0)
                tel.cost_usd += float(part.get("cost") or 0.0)

        # Pi / OMP event shapes
        if ev_type in ("tool_execution_end", "tool_result"):
            tname = str(ev.get("toolName") or ev.get("tool") or ev.get("name") or "")
            is_err = bool(ev.get("isError") or ev.get("error") or str(ev.get("status", "")).lower() == "error")
            tel.tool_calls += 1
            if is_err:
                tel.tool_errors += 1
                err_val = ev.get("error") or ev.get("result")
                if err_val:
                    tel.error_messages.append(str(err_val)[:400])
            if _is_edit_tool(tname):
                tel.edit_calls += 1
                if is_err:
                    tel.edit_errors += 1

        # Generic usage extraction (Pi message_end / OMP / Codex / Claude)
        for container in (ev, ev.get("message") if isinstance(ev.get("message"), dict) else None):
            if not isinstance(container, dict):
                continue
            usage = container.get("usage")
            if isinstance(usage, dict):
                tel.input_tokens += int(usage.get("input") or usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
                tel.output_tokens += int(usage.get("output") or usage.get("output_tokens") or usage.get("completion_tokens") or 0)
                tel.cached_tokens += int(
                    usage.get("cacheRead") or usage.get("cache_read_input_tokens") or usage.get("cached_tokens") or 0
                )
                cost = usage.get("cost")
                if isinstance(cost, dict):
                    tel.cost_usd += float(cost.get("total") or 0.0)
                elif isinstance(cost, (int, float)):
                    tel.cost_usd += float(cost)

        # Explicit error events
        if ev_type in ("error", "turn_error", "session.error"):
            err_obj = ev.get("error") or ev.get("message") or ev
            tel.error_messages.append(str(err_obj)[:400])

    tel.turns = max(seen_turns, 1 if tel.events else 0)
    return tel
