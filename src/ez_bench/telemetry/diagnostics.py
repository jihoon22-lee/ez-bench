"""Additional evidence for a trial. Never used for scoring or strict eligibility."""

import re
from collections import deque
from pathlib import Path

from ez_bench.models import TrialDiagnostics, TrialRecord
from ez_bench.redaction import redact_text

ANSI = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
COMPILER = re.compile(r"\.(?:cpp|cxx|cc|c|h|hpp|hh|hxx):(\d+)(?::(\d+))?:\s*(?:fatal )?error:\s*\S", re.I)
BUILD_FAILED = re.compile(
    r"^[ \t]*(?:(?:[^\w\s]{1,4}[ \t]*|error:[ \t]*)?CMake build failed\b|"
    r"g?make(?:\[\d+\])?: \*\*\* .*Error \d+|ninja: build stopped: subcommand failed)",
    re.I | re.M,
)
VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+\.\d+(?:[-+][\w.+-]+)?)(?![\w.])")
MISSING_REWARD = "RewardFileNotFoundError"


def version_status(registered: str | None, reported: str | None) -> str:
    versions = []
    for value in (registered, reported):
        match = VERSION.search(value or "")
        if not match or match[1].split("-")[0].split("+")[0] == "0.0.0":
            return "unknown"
        versions.append(match[1])
    return "match" if versions[0] == versions[1] else "mismatch"


def verifier_log(directory: Path, secrets: tuple[str, ...]) -> tuple[str, str]:
    """Scan both streams before truncation. Discard oversized lines as a unit."""
    first = ""
    tails = []
    for name, limit in (("test-stdout.txt", 16000), ("test-stderr.txt", 4000)):
        path = directory / name
        if path.is_symlink() or not path.is_file():
            continue
        tail: deque[str] = deque(maxlen=limit)
        with path.open("rb") as stream:
            while line := stream.readline(65537):
                if len(line) > 65536:
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(65537)
                    line = b"[oversized line omitted]\n"
                safe = redact_text(ANSI.sub("", line.decode("utf-8", "replace")), secrets)
                if not first and COMPILER.search(safe):
                    first = safe.strip()[:500]
                tail.extend(safe)
        tails.append("".join(tail).strip())
    return first, "\n".join(filter(None, tails))


def diagnose(
    trial: TrialRecord,
    provider_version: str | None,
    *,
    first: str = "",
    incomplete: bool = False,
    input_required: bool = False,
    proxy_mismatch: bool = False,
) -> TrialDiagnostics:
    m = trial.metrics
    reason = trial.termination_reason
    missing = reason == MISSING_REWARD
    if not first:
        for line in trial.verifier_output.splitlines():
            line = ANSI.sub("", line)
            if COMPILER.search(line):
                first = redact_text(line.strip())[:500]
                break
    build_failed = bool(first or BUILD_FAILED.search(ANSI.sub("", trial.verifier_output)))
    version = version_status(provider_version, trial.harness_version)
    simulated = trial.telemetry_status == "simulated"
    proxy_complete = (
        m.measured_requests > 0
        and m.measured_requests == m.ttft_samples == m.usage_samples
        and m.ttft_ms is not None
        and m.tokens_per_sec is not None
        and m.usage_source in ("proxy", "mock")
        and not proxy_mismatch
    )
    harness_complete = (
        m.turns > 0 and m.completed_turns == m.turns and not incomplete and (reason == "completed" or missing)
    )
    codes = []
    if not simulated and version != "match":
        codes.append(f"version_{version}")
    if trial.verifier_status == "invalid":
        codes.append("verifier_invalid")
    if first:
        codes.append("compile_error")
    elif build_failed:
        codes.append("build_failed")
    if reason == "nonzero_exit":
        codes.append("nonzero_exit")
    if input_required:
        codes.append("input_required")
    if not proxy_complete:
        codes.append("partial_metering")
    if not harness_complete:
        codes.append("partial_harness")
    return TrialDiagnostics(
        score=m.reward if trial.verifier_status == "valid" else None,
        agent_termination="unknown" if missing else reason,
        verifier_error=MISSING_REWARD if missing else None,
        input_tool="Web Search"
        if input_required and any("web search" in w.lower() for w in trial.warnings)
        else None,
        build_failed=build_failed,
        submission_issue="compile_error" if first else None,
        first_diagnostic=first,
        provider_version=redact_text(provider_version) if provider_version else None,
        version_status=version,
        proxy_complete=proxy_complete,
        harness_complete=harness_complete,
        warning_codes=codes,
    )


def diagnose_saved(trial: TrialRecord, version: str | None) -> TrialDiagnostics:
    """Apply the same compatibility rules in explicit copies and read-only summaries."""
    warnings = "\n".join(trial.warnings)
    return diagnose(
        trial,
        version,
        incomplete="미완성 JSON 이벤트" in warnings,
        input_required="비대화형 실행" in warnings
        or "request for input this run cannot answer" in warnings.lower(),
        proxy_mismatch="모델 고정 위반" in warnings,
    )
