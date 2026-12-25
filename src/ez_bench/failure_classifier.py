"""Automatic failure taxonomy separating infra faults from true model/harness failures."""

from __future__ import annotations

import re

from ez_bench.models import FailureCategory, TrialMetrics
from ez_bench.redaction import redact_text

AUTH_PATTERNS = re.compile(
    r"(\b(?:http|status|code)\s*[:=]?\s*(?:401|403)\b|unauthorized|invalid[_\s-]?api[_\s-]?key|authentication failed|"
    r"oauth|sso|token expired|certificate verify failed|self-signed certificate)",
    re.IGNORECASE,
)
RATE_LIMIT_PATTERNS = re.compile(
    r"(\b(?:http|status|code)\s*[:=]?\s*429\b|rate[_\s-]?limit|too many requests|quota exceeded|tokens per min|requests per min)",
    re.IGNORECASE,
)
UPSTREAM_PATTERNS = re.compile(
    r"(\b(?:http|status|code)\s*[:=]?\s*5\d\d\b|bad gateway|service unavailable|gateway timeout|overloaded_error|internal server error)",
    re.IGNORECASE,
)
PROXY_PATTERNS = re.compile(
    r"(proxyerror|tunnel connection failed|connection refused|temporary failure in name resolution|"
    r"name or service not known|econnrefused|enotfound|etimedout|upstream_connect_error)",
    re.IGNORECASE,
)
CONTAINER_PATTERNS = re.compile(
    r"(docker|container|image.*not found|pull access denied|glibc_.*not found|"
    r"environment setup failed|exec format error|cannot execute binary file|no space left on device)",
    re.IGNORECASE,
)
EDIT_ERROR_PATTERNS = re.compile(
    r"(failed to apply patch|search/replace.*not found|edit failed|oldstring not found|hashline mismatch)",
    re.IGNORECASE,
)


def classify_trial_failure(
    *,
    passed: bool,
    metrics: TrialMetrics,
    error_text: str = "",
    verifier_output: str = "",
    timed_out: bool = False,
    max_turns: int = 60,
    verifier_ran: bool = False,
    verifier_invalid: bool = False,
    terminal_status: int | None = None,
) -> tuple[FailureCategory, str]:
    """Return (FailureCategory, concise explanation) with deterministic infra-first priority."""
    if verifier_invalid:
        return FailureCategory.INFRA_VERIFIER, _summarize(verifier_output, "Invalid verifier result")
    if passed:
        return FailureCategory.NONE, ""

    # 1. Infrastructure errors take precedence so retry --infra-only recovers them cleanly
    if terminal_status in (401, 403) or AUTH_PATTERNS.search(error_text):
        return FailureCategory.INFRA_AUTH, _summarize(error_text, "Authentication/TLS/CA error")

    if terminal_status == 429 or RATE_LIMIT_PATTERNS.search(error_text):
        return (
            FailureCategory.INFRA_RATE_LIMIT,
            _summarize(error_text, f"Rate limited (429 count={metrics.http_429_count})"),
        )

    if terminal_status is not None and terminal_status >= 500:
        return (
            FailureCategory.INFRA_UPSTREAM,
            _summarize(error_text, f"Upstream 5xx error (count={metrics.http_5xx_count})"),
        )
    if UPSTREAM_PATTERNS.search(error_text) and not verifier_ran:
        return FailureCategory.INFRA_UPSTREAM, _summarize(error_text, "Upstream LLM server error")

    if PROXY_PATTERNS.search(error_text):
        return FailureCategory.INFRA_PROXY, _summarize(error_text, "Network/proxy connection failure")

    if CONTAINER_PATTERNS.search(error_text):
        return FailureCategory.INFRA_CONTAINER, _summarize(error_text, "Container or binary environment error")

    # 2. Model / harness behavioral failures
    if timed_out:
        return (
            FailureCategory.MODEL_TIMEOUT,
            _summarize(error_text, f"Agent timed out after {metrics.duration_sec:.1f}s"),
        )

    if metrics.turns >= max_turns and max_turns > 0 and not verifier_ran:
        return (
            FailureCategory.MODEL_LOOP,
            f"Reached max turn limit ({metrics.turns}/{max_turns}) without solving task",
        )

    if (
        metrics.edit_errors > 0
        and metrics.edit_calls > 0
        and (metrics.edit_errors / metrics.edit_calls) >= 0.4
    ) or EDIT_ERROR_PATTERNS.search(error_text):
        return (
            FailureCategory.MODEL_EDIT_ERROR,
            f"Patch/edit failures ({metrics.edit_errors}/{metrics.edit_calls} edit calls)",
        )

    if metrics.tool_errors > 0 and metrics.tool_calls > 0 and (metrics.tool_errors / metrics.tool_calls) >= 0.5:
        return (
            FailureCategory.MODEL_TOOL_ERROR,
            f"High tool error rate ({metrics.tool_errors}/{metrics.tool_calls} tool calls)",
        )

    if verifier_ran:
        return (
            FailureCategory.MODEL_TEST_FAIL,
            _summarize(verifier_output, "Verifier tests failed"),
        )

    if error_text:
        return FailureCategory.MODEL_RUNTIME_ERROR, _summarize(error_text, "Harness execution failed")

    return FailureCategory.INFRA_UNKNOWN, "Trial failed without verifier result or diagnostic message"


def _summarize(text: str, fallback: str, max_len: int = 220) -> str:
    """Prefer the first actionable assertion or setup error over progress banners."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return fallback
    for pattern in (
        r"^(?:E\s+)?(?:AssertionError|[A-Za-z]+(?:Error|Exception))\b",
        r"^(?:E: |ERROR: |FAILED |fatal: )|dpkg was interrupted|command not found|failed to download",
        r"^E\s+",
    ):
        for line in lines:
            if re.search(pattern, line, re.I):
                return redact_text(re.sub(r"^E\s+", "", line))[:max_len]
    return redact_text(lines[0])[:max_len]
