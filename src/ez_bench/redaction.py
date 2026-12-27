"""Secret, credential, and PII redaction for traces, logs, and persisted metadata."""

from __future__ import annotations

import logging
import re
from typing import Any

SENSITIVE_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "x-auth-token",
        "cookie",
        "set-cookie",
        "x-csrf-token",
        "x-session-token",
    }
)

SENSITIVE_KEY_PATTERN = re.compile(
    r"(api[_-]?key|secret|token|password|passwd|credential|cookie|authorization|private[_-]?key)",
    re.IGNORECASE,
)

# Common credential shapes (OpenAI, Anthropic, GitHub, Slack, Google, Bearer, JWT, URL creds)
SECRET_VALUE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(/t/[\w-]+/)[A-Za-z0-9_-]{32}(?=/|$|\s)"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b((?:set-cookie|cookie):\s*)[^\r\n]+"), r"\1[REDACTED]"),
    (
        re.compile(
            r"""(?i)(\b(?:api[_-]?key|(?:access[_-]?|refresh[_-]?)?token|password|secret|authorization)["']?\s*[:=]\s*["']?)(?!bearer |basic )[^\s,;"'&}]+"""
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:authorization\s*:\s*)?basic\s+)[A-Za-z0-9+/=]{4,}"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{12,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@"), r"\1***:***@"),
)


_KV_TRIGGERS = (
    "api_key",
    "api-key",
    "apikey",
    "token",
    "password",
    "passwd",
    "secret",
    "authorization",
)
_GH_TRIGGERS = ("ghp_", "gho_", "ghu_", "ghs_", "ghr_")
_ANY_LOWER_TRIGGERS = (
    "/t/",
    "cookie:",
    *_KV_TRIGGERS,
    "bearer",
    "basic",
    "sk-",
    *_GH_TRIGGERS,
    "github_pat_",
    "xox",
    "aiza",
    "eyj",
    "://",
)


def redact_text(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Mask known token formats and any explicitly supplied secret literals."""
    if not text:
        return text
    out = text
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "[REDACTED]")
    low = out.lower()
    if not any(tok in low for tok in _ANY_LOWER_TRIGGERS):
        return out
    if "/t/" in out:
        out = SECRET_VALUE_PATTERNS[0][0].sub(SECRET_VALUE_PATTERNS[0][1], out)
    if "cookie:" in low:
        out = SECRET_VALUE_PATTERNS[1][0].sub(SECRET_VALUE_PATTERNS[1][1], out)
    if any(tok in low for tok in _KV_TRIGGERS):
        out = SECRET_VALUE_PATTERNS[2][0].sub(SECRET_VALUE_PATTERNS[2][1], out)
    if "bearer" in low:
        out = SECRET_VALUE_PATTERNS[3][0].sub(SECRET_VALUE_PATTERNS[3][1], out)
    if "basic" in low:
        out = SECRET_VALUE_PATTERNS[4][0].sub(SECRET_VALUE_PATTERNS[4][1], out)
    if "sk-" in out:
        out = SECRET_VALUE_PATTERNS[5][0].sub(SECRET_VALUE_PATTERNS[5][1], out)
    if any(tok in out for tok in _GH_TRIGGERS):
        out = SECRET_VALUE_PATTERNS[6][0].sub(SECRET_VALUE_PATTERNS[6][1], out)
    if "github_pat_" in out:
        out = SECRET_VALUE_PATTERNS[7][0].sub(SECRET_VALUE_PATTERNS[7][1], out)
    if "xox" in out:
        out = SECRET_VALUE_PATTERNS[8][0].sub(SECRET_VALUE_PATTERNS[8][1], out)
    if "AIza" in out:
        out = SECRET_VALUE_PATTERNS[9][0].sub(SECRET_VALUE_PATTERNS[9][1], out)
    if "eyJ" in out:
        out = SECRET_VALUE_PATTERNS[10][0].sub(SECRET_VALUE_PATTERNS[10][1], out)
    if "://" in out and "@" in out:
        out = SECRET_VALUE_PATTERNS[11][0].sub(SECRET_VALUE_PATTERNS[11][1], out)
    return out


class MaskedFormatter(logging.Formatter):
    """Apply the same masking after log interpolation and traceback formatting."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record))


def server_log_config() -> dict:
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"masked": {"()": MaskedFormatter, "fmt": "%(levelname)s %(message)s"}},
        "handlers": {"masked": {"class": "logging.StreamHandler", "formatter": "masked"}},
        "loggers": {
            "uvicorn": {"handlers": ["masked"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"handlers": [], "level": "INFO", "propagate": True},
            "uvicorn.access": {"handlers": [], "propagate": False},
        },
    }


def credential_values(value: Any, *, sensitive: bool = False) -> tuple[str, ...]:
    """Collect opaque credential literals only in memory while an agent is running."""
    if isinstance(value, str):
        return (value,) if sensitive and len(value) >= 6 else ()
    if isinstance(value, list):
        return tuple(s for item in value for s in credential_values(item, sensitive=sensitive))
    if not isinstance(value, dict):
        return ()
    result = []
    for key, item in value.items():
        name = str(key).lower()
        private = (
            sensitive
            or bool(SENSITIVE_KEY_PATTERN.search(name))
            or name in {"access", "refresh", "key", "headers"}
        )
        result.extend(credential_values(item, sensitive=private))
    return tuple(result)


def redact_headers(headers: dict[str, str], extra_secrets: tuple[str, ...] = ()) -> dict[str, str]:
    clean: dict[str, str] = {}
    for k, v in headers.items():
        if k.lower() in SENSITIVE_HEADER_NAMES or SENSITIVE_KEY_PATTERN.search(k):
            clean[k] = "[REDACTED]"
        else:
            clean[k] = redact_text(str(v), extra_secrets)
    return clean


NUMERIC_METRICS = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cached_tokens",
        "cache_write_tokens",
        "reasoning_tokens",
        "tokens_per_sec",
        "avg_tokens_per_sec",
        "p10_tokens_per_sec",
        "p50_tokens_per_sec",
        "failed_tokens",
        "previous_tokens",
        "estimated_tokens",
        "avg_total_tokens",
        "avg_input_tokens",
        "avg_output_tokens",
        "avg_cached_tokens",
        "avg_cache_write_tokens",
        "avg_reasoning_tokens",
        "tokens_per_solved",
        "prompt_tokens",
        "completion_tokens",
        "max_tokens",
        "n_input_tokens",
        "n_output_tokens",
        "n_cache_tokens",
    }
)


def redact_obj(value: Any, extra_secrets: tuple[str, ...] = ()) -> Any:
    """Recursively redact nested JSON-like structures."""
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        return redact_text(value, extra_secrets)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if ks in NUMERIC_METRICS and (v is None or isinstance(v, (int, float))):
                out[ks] = v
            elif ks == "tokens" and isinstance(v, dict):
                out[ks] = redact_obj(
                    {
                        key: item
                        for key, item in v.items()
                        if key in ("input", "output", "reasoning", "total") and isinstance(item, (int, float))
                    },
                    extra_secrets,
                )
                if isinstance(v.get("cache"), dict):
                    out[ks]["cache"] = {
                        k: v["cache"][k]
                        for k in ("read", "write")
                        if isinstance(v["cache"].get(k), (int, float))
                    }
            elif ks == "api_key_env" and (
                v is None or (isinstance(v, str) and bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v)))
            ):
                out[ks] = v
            elif ks.lower() in SENSITIVE_HEADER_NAMES or SENSITIVE_KEY_PATTERN.search(ks):
                out[ks] = "[REDACTED]"
            else:
                out[ks] = redact_obj(v, extra_secrets)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_obj(item, extra_secrets) for item in value]
    return value
