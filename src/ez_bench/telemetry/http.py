"""Incremental SSE timing and token accounting, with bounded line buffering."""

import json
from dataclasses import dataclass, field
from typing import Any


def _count(value: Any) -> int:
    return max(0, value) if type(value) is int else 0


@dataclass(slots=True)
class Usage:
    # Canonical network input includes cache reads and writes.
    input: int = 0
    output: int = 0
    read: int = 0
    write: int = 0
    reasoning: int = 0
    reported: bool = False

    def update(self, payload: dict) -> None:
        for owner in (payload, payload.get("message"), payload.get("response")):
            if isinstance(owner, dict) and isinstance(owner.get("usage"), dict):
                usage = owner["usage"]
                break
        else:
            return
        if not usage:
            return
        self.reported = True
        inp = _count(usage.get("prompt_tokens") or usage.get("input_tokens"))
        out = _count(usage.get("completion_tokens") or usage.get("output_tokens"))
        details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
        completion = usage.get("completion_tokens_details") or usage.get("output_tokens_details")
        if isinstance(details, dict):
            self.read = max(self.read, _count(details.get("cached_tokens")))
        if isinstance(completion, dict):
            self.reasoning = max(self.reasoning, _count(completion.get("reasoning_tokens")))
        if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
            self.read = max(self.read, _count(usage.get("cache_read_input_tokens")))
            self.write = max(self.write, _count(usage.get("cache_creation_input_tokens")))
            inp += self.read + self.write
        self.input = max(self.input, inp)
        self.output = max(self.output, out)


def generated(payload: dict) -> bool:
    # Skip role-only frames, heartbeats, id assignments and empty content.
    for choice in payload.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") or {}
        if choice.get("text") or (
            isinstance(delta, dict)
            and any(
                delta.get(k)
                for k in (
                    "content",
                    "reasoning",
                    "reasoning_content",
                    "tool_calls",
                    "function_call",
                )
            )
        ):
            return True
    kind = payload.get("type", "")
    delta = payload.get("delta")
    if kind == "content_block_delta" and isinstance(delta, dict):
        return any(delta.get(k) for k in ("text", "thinking", "partial_json"))
    return isinstance(kind, str) and kind.startswith("response.") and kind.endswith(".delta") and bool(delta)


@dataclass(slots=True)
class StreamMeter:
    usage: Usage = field(default_factory=Usage)
    first_token_at: float | None = None
    first_byte_at: float | None = None
    _buffer: bytes = b""

    def feed(self, chunk: bytes, now: float) -> None:
        if chunk and self.first_byte_at is None:
            self.first_byte_at = now
        *lines, self._buffer = (self._buffer + chunk).split(b"\n")
        if len(self._buffer) > 4_000_000:
            self._buffer = b""
        for line in lines:
            if not line.startswith(b"data:"):
                continue
            body = line[5:].strip()
            if not body or body == b"[DONE]":
                continue
            if self.first_token_at is not None and b"usage" not in body and b"\\u" not in body:
                continue
            try:
                payload = json.loads(body)
            except (ValueError, RecursionError):
                continue
            if isinstance(payload, dict):
                self.usage.update(payload)
                if self.first_token_at is None and generated(payload):
                    self.first_token_at = now

    def finish(self, now: float) -> None:
        if self._buffer:
            self.feed(b"\n", now)
