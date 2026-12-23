"""Normalize headless events. Only final usage records are additive."""

from __future__ import annotations

import io
import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ez_bench.models import HarnessKind
from ez_bench.redaction import redact_text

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
class ParsedHarnessTelemetry:
    """Normalized execution telemetry extracted from opencode / pi / omp JSONL event streams."""

    turns: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    repeated_tool_name_errors: int = 0
    delegation_calls: int = 0
    edit_calls: int = 0
    edit_errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0
    error_messages: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    completed_turns: int = 0
    usage_samples: int = 0
    reasoning_tokens: int = 0
    cache_write_tokens: int = 0
    incomplete_lines: int = 0
    diagnostic: str = ""
    input_request: str = ""
    last_output: str = ""
    last_tool: str = ""


def _is_edit_tool(name: str) -> bool:
    norm = name.strip().lower().split(".")[-1].split("__")[-1]
    return norm in EDIT_TOOL_NAMES or "edit" in norm or "patch" in norm or norm == "write"


def _num(value: Any) -> int:
    if isinstance(value, (str, float, int)):
        try:
            return max(0, int(value))
        except (ValueError, OverflowError):
            pass
    return 0


def _obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: Any, secrets: tuple[str, ...]) -> str:
    if isinstance(value, list):
        value = " ".join(
            str(p.get("text", "")) for p in value if isinstance(p, dict) and p.get("type") == "text"
        )
    if isinstance(value, dict):
        value = value.get("message") or value.get("content") or value
    return redact_text(str(value or ""), secrets)[:4096]


def _usage(tel: ParsedHarnessTelemetry, usage: dict, cost: Any = None) -> None:
    if not usage:
        return
    # Pi/OMP report net input separately from cache. OpenAI-style usage includes cache.
    cache = _obj(usage.get("cache"))
    read = _num(
        cache.get("read")
        or usage.get("cacheRead")
        or usage.get("cache_read_input_tokens")
        or usage.get("cached_tokens")
        or _obj(usage.get("prompt_tokens_details")).get("cached_tokens")
    )
    write = _num(cache.get("write") or usage.get("cacheWrite") or usage.get("cache_creation_input_tokens"))
    inp = _num(usage.get("input", usage.get("input_tokens", usage.get("prompt_tokens"))))
    out = _num(usage.get("output", usage.get("output_tokens", usage.get("completion_tokens"))))
    reasoning = _num(
        usage.get("reasoning") or _obj(usage.get("completion_tokens_details")).get("reasoning_tokens")
    )
    if "input" not in usage and "cache_read_input_tokens" not in usage:
        inp = max(0, inp - read - write)
    if "output" in usage and reasoning:
        if not usage.get("totalTokens") or _num(usage["totalTokens"]) == inp + read + write + out + reasoning:
            out += reasoning
    tel.input_tokens += inp
    tel.output_tokens += out
    tel.reasoning_tokens += reasoning
    tel.cached_tokens += read
    tel.cache_write_tokens += write
    tel.usage_samples += 1
    cost = usage.get("cost", cost)
    if isinstance(cost, dict):
        cost = cost.get("total")
    if isinstance(cost, (float, int)) and math.isfinite(cost):
        tel.cost_usd += cost


def parse_harness_lines(
    lines: Iterable[str], harness: HarnessKind, *, keep_events: bool = True, secrets: tuple[str, ...] = ()
) -> ParsedHarnessTelemetry:
    def safe_text(value: Any) -> str:
        return _text(value, secrets)

    tel = ParsedHarnessTelemetry()
    charged = False
    delta = ""
    seen_tools: set[str] = set()
    seen_steps: set[str] = set()
    seen_responses: set[str] = set()

    def emit(kind: str, **fields: Any) -> None:
        if keep_events:
            tel.events.append({"type": kind, "turn": tel.turns, **fields})

    def check_input(text: str) -> None:
        if "request for input this run cannot answer" in text.lower():
            tel.input_request = "Web Search" if "web search" in text.lower() else "input"

    for line in lines:
        if not line.strip():
            continue
        try:
            ev = _obj(json.loads(line))
        except (ValueError, RecursionError):
            check_input(line)
            if line.lstrip().startswith("{"):
                tel.incomplete_lines += 1
                emit("incomplete", detail="Incomplete JSON event")
            elif any(k in line.lower() for k in ("error", "exception", "failed", "unauthorized")):
                tel.diagnostic = redact_text(line, secrets)[:400].strip()
                emit("diagnostic", detail=tel.diagnostic)
            continue
        kind = str(ev.get("type") or ev.get("event") or "").lower().replace("-", "_")
        part = _obj(ev.get("part"))
        pt = str(part.get("type", "")).replace("-", "_")
        msg = _obj(ev.get("message"))
        if kind in ("step_start", "turn_start") or pt == "step_start":
            sid = str(part.get("id") or "")
            if sid and sid in seen_steps:
                continue
            if sid:
                seen_steps.add(sid)
            tel.turns += 1
            seen_responses.clear()
            charged = False
            emit("turn_start", timestamp=ev.get("timestamp"))
        elif kind == "message_update":
            update = _obj(ev.get("assistantMessageEvent"))
            if update.get("type") == "text_delta":
                delta = (delta + str(update.get("delta") or ""))[-4096:]
        elif kind in ("message_end", "turn_end", "step_finish") or pt == "step_finish":
            if kind == "message_end" and msg.get("role", "assistant") != "assistant":
                continue
            if kind in ("step_finish", "turn_end") or pt == "step_finish":
                tel.completed_turns += 1
                tel.turns = max(tel.turns, tel.completed_turns)
            if kind == "message_end":
                output = safe_text(msg.get("content")) or delta
                if output:
                    tel.last_output = output
                    emit("text", text=output)
                delta = ""
                if msg.get("errorMessage"):
                    tel.error_messages.append(safe_text(msg["errorMessage"])[:400])
                    emit("error", detail=tel.error_messages[-1])
            usage = _obj(part.get("tokens") or msg.get("usage") or ev.get("usage"))
            # A delegated tool can include an entire transcript or aggregate usage.
            # Count only assistant completions here. The proxy already sees child requests.
            if harness in (HarnessKind.PI, HarnessKind.OMP):
                response_id = msg.get("id") or msg.get("responseId")
                if msg.get("role", "assistant") != "assistant":
                    usage = {}
                if isinstance(response_id, str) and response_id and usage:
                    if response_id in seen_responses:
                        usage = {}
                    seen_responses.add(response_id)
            if usage and (kind != "turn_end" or not charged):
                _usage(tel, usage, part.get("cost"))
                charged = True
                emit(
                    "usage",
                    input_tokens=tel.input_tokens,
                    output_tokens=tel.output_tokens,
                    cached_tokens=tel.cached_tokens,
                )
            if kind != "message_end":
                emit("turn_end", reason=part.get("reason") or msg.get("stopReason"))
                charged = False
        elif kind == "text" or pt == "text":
            tel.last_output = safe_text(part.get("text") or ev.get("text"))
            emit("text", text=tel.last_output)
        elif kind == "tool_execution_start":
            tel.last_tool = str(ev.get("toolName") or "")
            emit(
                "tool_start", tool=tel.last_tool, call_id=ev.get("toolCallId"), args=safe_text(ev.get("args"))
            )
        elif pt == "tool" or kind in ("tool_use", "tool_execution_end", "tool_result"):
            state = _obj(part.get("state"))
            status = str(state.get("status") or ev.get("status") or "").lower()
            name = str(
                part.get("tool")
                or part.get("name")
                or ev.get("toolName")
                or ev.get("tool")
                or ev.get("name")
                or ""
            )
            tel.last_tool = name
            if status in ("pending", "running"):
                emit("tool_start", tool=name, args=safe_text(state.get("input")))
                continue
            cid = str(part.get("callID") or ev.get("toolCallId") or "")
            if cid and cid in seen_tools:
                continue
            if cid:
                seen_tools.add(cid)
            err = state.get("error") or ev.get("error")
            if err:
                check_input(str(err))
            failed = bool(err or ev.get("isError") or status in ("failed", "error"))
            tel.tool_calls += 1
            if (harness, name) in ((HarnessKind.OMP, "task"), (HarnessKind.OPENCODE, "subagent")):
                tel.delegation_calls += 1
            tel.tool_errors += int(failed)
            # Record only observed failures. Do not rewrite calls or retry a tool.
            repeated = failed and bool(re.fullmatch(r"([A-Za-z_][\w-]*)\.\1", name))
            tel.repeated_tool_name_errors += int(repeated)
            if _is_edit_tool(name):
                tel.edit_calls += 1
                tel.edit_errors += int(failed)
            emit(
                "tool_result",
                tool=name,
                call_id=cid,
                isError=failed,
                **({"issue": "repeated_tool_name"} if repeated else {}),
                args=safe_text(state.get("input")),
                detail=safe_text(err or state.get("output") or ev.get("result")),
            )
        elif kind in ("error", "turn_error", "session.error"):
            check_input(line)
            tel.error_messages.append(safe_text(ev.get("error") or ev.get("message"))[:400])
            emit("error", detail=tel.error_messages[-1])
        elif harness not in (HarnessKind.OPENCODE, HarnessKind.PI, HarnessKind.OMP) and ev.get("usage"):
            _usage(tel, _obj(ev.get("usage")))
    if delta:
        tel.last_output = delta
        emit("text", text=delta, partial=True)
    return tel


def parse_harness_jsonl(raw_text: str, harness: HarnessKind) -> ParsedHarnessTelemetry:
    return parse_harness_lines(io.StringIO(raw_text), harness)


def parse_log(
    path: Path, harness: HarnessKind, *, keep_events: bool = True, secrets: tuple[str, ...] = ()
) -> ParsedHarnessTelemetry:
    if path.is_symlink() or not path.is_file():
        return ParsedHarnessTelemetry()
    with path.open(encoding="utf-8", errors="replace") as stream:
        return parse_harness_lines(stream, harness, keep_events=keep_events, secrets=secrets)
