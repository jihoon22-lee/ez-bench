"""Derive bounded, evidence-only tool activity from normalized harness events."""

import math
import re
from collections import Counter
from datetime import datetime

from ez_bench.models import ToolActivity, TrialRecord
from ez_bench.redaction import SENSITIVE_KEY_PATTERN, redact_text
from ez_bench.telemetry.parser import _is_edit_tool


def _timestamp(raw) -> float | None:
    if isinstance(raw, (float, int)) and math.isfinite(raw) and raw >= 1e9:
        return raw / 1000 if raw >= 1e12 else float(raw)
    if isinstance(raw, str):
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo:
                return dt.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _kind(name: str) -> str:
    name = name.lower().rsplit(".", 1)[-1]
    if _is_edit_tool(name):
        return "edit"
    if name in {"read", "read_file", "cat", "view"}:
        return "read"
    if name in {"grep", "find", "glob", "search", "rg", "ls"}:
        return "search"
    if name in {"bash", "shell", "exec", "terminal", "execute_command"}:
        return "shell"
    return "other"


def activity(
    trial: TrialRecord, events: list[dict], started_at: str | None, error: str = ""
) -> ToolActivity | None:
    if not events and not error:
        return None
    start = _timestamp(started_at)
    counts = Counter()
    failures = Counter()
    groups = Counter()
    pending = {}
    seen = set()
    summary = ToolActivity()
    awaiting_edit = False
    first_seen = set()
    for index, e in enumerate(events):
        event = e["type"]
        if event == "error" and summary.first_error_event is None:
            summary.first_error_event = index
        if event not in ("tool_start", "tool_result"):
            continue
        name = str(e.get("tool") or "unknown")[:80]
        name = "other" if SENSITIVE_KEY_PATTERN.search(name) else redact_text(name)
        kind = _kind(name)
        key = e.get("call_id")
        args = e.get("args")
        if event == "tool_start" and key:
            pending[str(key)] = args
        if event == "tool_start" and "tool" not in first_seen:
            t = _timestamp(e.get("timestamp"))
            if start is not None and t is not None and t >= start:
                summary.first_tool_sec = round(t - start, 3)
        first_seen.add("tool")
        if event == "tool_start":
            continue
        original_args = pending.pop(str(key), None) if key else None
        args = args or original_args
        if args and len(str(args)) < 4096 and "[REDACTED" not in str(args):
            fp = (name, str(args))
            if fp in seen:
                summary.repeated_calls += 1
            seen.add(fp)
        counts[name] += 1
        groups[kind] += 1
        failed = bool(e.get("isError"))
        if failed:
            failures[name] += 1
            if summary.first_error_event is None:
                summary.first_error_event = index
        else:
            summary.last_success_event = index
        if kind == "edit":
            if failed:
                awaiting_edit = True
            else:
                if awaiting_edit:
                    summary.edit_recoveries += 1
                awaiting_edit = False
                if "edit" not in first_seen:
                    t = _timestamp(e.get("timestamp"))
                    if start is not None and t is not None and t >= start:
                        summary.first_edit_sec = round(t - start, 3)
                    first_seen.add("edit")
    summary.calls = dict(counts)
    summary.errors = dict(failures)
    summary.categories = dict(groups)
    if re.search(
        r"context[_ ]length[_ ]exceeded|context window exceeded|too many input tokens|prompt is too long",
        error,
        re.I,
    ):
        summary.signals.append("context_limit")
    if re.search(r"invalid request (?:body|format)|invalid_request_error|unsupported parameter", error, re.I):
        summary.signals.append("request_format")
    if summary.repeated_calls >= 3:
        summary.signals.append("repeated_calls")
    if awaiting_edit:
        summary.signals.append("edit_not_recovered")
    if not trial.metrics.passed and trial.diff_status == "unchanged":
        summary.signals.append("no_change")
    if trial.termination_reason == "agent_timeout":
        summary.signals.append("timeout")
    return summary
