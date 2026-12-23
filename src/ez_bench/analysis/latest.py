"""Read-only, versioned projection of completed Harbor results."""

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Literal

from ez_bench.models import ProfileMode, TimeoutPolicy, TrialRecord
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.stats import aggregate_cell
from ez_bench.telemetry.diagnostics import diagnose_saved, version_status

Harness = Literal["opencode", "pi", "omp"]
WARNINGS = {
    "verifier_invalid",
    "compile_error",
    "build_failed",
    "nonzero_exit",
    "input_required",
    "partial_metering",
    "partial_harness",
}
TERMINATIONS = {
    "completed",
    "agent_timeout",
    "nonzero_exit",
    "cancelled",
    "runtime_error",
    "configuration_error",
}
METRICS = (
    "passed_trials",
    "evaluated_trials",
    "infra_error_trials",
    "pass_rate",
    "wilson_low",
    "wilson_high",
    "avg_ttft_ms",
    "avg_tokens_per_sec",
    "tokens_per_solved",
    "avg_duration_sec",
    "tool_error_rate",
    "edit_error_rate",
    "complete_trials",
    "proxy_complete_trials",
    "harness_complete_trials",
)

# Restrict the first pass to grouping dimensions. Never use target ID delimiters to infer a model.
GROUPS = """
WITH targets AS (
    SELECT r.id AS run_id, json_extract(r.payload_json,'$.finished_at') AS finished_at,
           json_extract(s.value,'$.id') AS target_id,
           json_extract(s.value,'$.ez_code_provider_id') AS provider_id,
           json_extract(s.value,'$.harness') AS harness, json_extract(s.value,'$.model') AS model,
           NULLIF(COALESCE(json_extract(s.value,'$.thinking_level'),json_extract(r.payload_json,'$.thinking_level')),'') AS thinking,
           json_extract(r.payload_json,'$.profile_mode') AS profile,
           json_extract(s.value,'$.provider_version') AS provider_version,
           json_extract(r.payload_json,'$.repeats') AS repeats,
           json_extract(r.payload_json,'$.pin_single_model') AS pin_single_model,
           json_extract(r.payload_json,'$.guardrails.timeout_policy') AS timeout_policy,
           json_extract(r.payload_json,'$.guardrails.strict_metering') AS strict_metering
      FROM runs r, json_each(r.payload_json,'$.targets_snapshot') s
     WHERE r.status='completed' AND json_extract(r.payload_json,'$.execution_mode')='harbor_offline'
       AND json_extract(r.payload_json,'$.metrics_version')=2
       AND json_extract(r.payload_json,'$.reanalysis_of') IS NULL
       AND json_extract(r.payload_json,'$.guardrails.strict_metering') IS NOT NULL
       AND json_extract(r.payload_json,'$.pin_single_model') IS NOT NULL
       AND json_extract(r.payload_json,'$.repeats') > 0
)
SELECT a.*, t.benchmark_id, json_extract(t.payload_json,'$.dataset_version') AS dataset_version,
       json_group_array(DISTINCT json_extract(t.payload_json,'$.harness_version')) AS versions
  FROM targets a JOIN trials t ON t.run_id=a.run_id AND t.target_id=a.target_id
 WHERE a.profile=:profile AND a.thinking IS :thinking
   AND (:provider_id IS NULL OR a.provider_id=:provider_id)
   AND (:harness IS NULL OR a.harness=:harness)
   AND (:model IS NULL OR a.model=:model)
   AND (:benchmark_id IS NULL OR t.benchmark_id=:benchmark_id)
   AND a.harness IN ('opencode','pi','omp')
   AND json_extract(t.payload_json,'$.model')=a.model
   AND json_extract(t.payload_json,'$.harness')=a.harness
   AND json_extract(t.payload_json,'$.metrics_version')=2
   AND t.status IN ('passed','failed','infra_error')
 GROUP BY a.run_id, a.target_id, t.benchmark_id, dataset_version
 ORDER BY julianday(finished_at) DESC, finished_at DESC, a.run_id DESC, a.target_id, t.benchmark_id, dataset_version
"""

# Only the selected groups need metrics. Old v2 needs the bounded verifier tail for B1 diagnostics.
SAMPLES = """
SELECT json_remove(payload_json, '$.diff_excerpt', '$.last_output', '$.last_tool', '$.trace_path',
                   '$.failure_reason', '$.diagnostics.first_diagnostic',
                   CASE WHEN json_type(payload_json,'$.diagnostics')='object' THEN '$.verifier_output' ELSE '$.unused' END)
  FROM trials
 WHERE run_id=:run_id AND target_id=:target_id AND benchmark_id=:benchmark_id
   AND json_extract(payload_json,'$.dataset_version') IS :dataset_version
   AND json_extract(payload_json,'$.model')=:model AND json_extract(payload_json,'$.harness')=:harness
   AND json_extract(payload_json,'$.metrics_version')=2 AND status IN ('passed','failed','infra_error')
"""


def public_version(value: str | None) -> str | None:
    if not value:
        return None
    match = re.fullmatch(
        r"(?:(?:pi|omp|opencode)(?: +|/))?v?(\d+(?:\.\d+){1,3}(?:[-+][\w.+-]+)?)", value.strip(), re.I
    )
    return match[1] if match and redact_text(value) == value else None


def public_id(value: str | None) -> bool:
    return value is None or (
        bool(value)
        and value.isprintable()
        and not value.startswith(("/", "~"))
        and not any(x in value for x in ("@", "://", "\\", "../", "[REDACTED"))
        and redact_text(value) == value
    )


def summarize(db: sqlite3.Connection, row: dict) -> dict:
    trials = [TrialRecord.model_validate_json(r[0]) for r in db.execute(SAMPLES, row)]
    codes: set[str] = set()
    endings = Counter()
    versions = row["harness_versions"]
    comparisons = set()
    for trial in trials:
        trial.diagnostics = d = trial.diagnostics or diagnose_saved(trial, row["provider_version"])
        codes.update(WARNINGS.intersection(d.warning_codes))
        reason = d.agent_termination
        endings[reason if reason in TERMINATIONS else "unknown"] += 1
        comparisons.add(version_status(row["provider_version"], public_version(trial.harness_version)))
    known = [v for v in versions if version_status(v, v) == "match"]
    status = (
        "mismatch"
        if len(known) > 1 or "mismatch" in comparisons
        else "unknown"
        if "unknown" in comparisons
        else "match"
    )
    if status != "match":
        codes.add(f"version_{status}")
    count = len({t.task_id for t in trials})
    if count < 5:
        codes.add("small_sample")
    stats = aggregate_cell(
        target_id=row.pop("target_id"),
        target_name="",
        benchmark_id=row["benchmark_id"],
        trials=trials,
        strict_metering=row["strict_metering"],
    )
    return {
        **row,
        **{key: getattr(stats, key) for key in METRICS},
        "task_count": count,
        "version_status": status,
        "termination_counts": dict(endings),
        "warnings": sorted(codes),
    }


def latest_results(
    db_path: Path,
    *,
    provider_id: str | None = None,
    harness: Harness | None = None,
    model: str | None = None,
    thinking: str | None = None,
    profile: ProfileMode = ProfileMode.STOCK,
    benchmark_id: str | None = None,
) -> dict:
    params = dict(
        provider_id=provider_id,
        harness=harness,
        model=model,
        thinking=thinking or None,
        profile=profile,
        benchmark_id=benchmark_id,
    )
    results = []
    response = {"api_version": 1, "results": results}
    if not db_path.is_file():
        return response
    # One snapshot per request. No invalidation window on retry, completion or deletion.
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='runs'").fetchone():
            return response
        seen = set()
        for item in db.execute(GROUPS, params):
            row = dict(item)
            if not row["finished_at"] or not re.fullmatch(r"[A-Za-z0-9_-]+", row["run_id"]):
                continue
            try:
                if datetime.fromisoformat(row["finished_at"]).tzinfo is None:
                    continue
                TimeoutPolicy(row["timeout_policy"])
            except ValueError:
                continue
            if not all(
                public_id(row[k])
                for k in ("provider_id", "model", "thinking", "benchmark_id", "dataset_version")
            ):
                continue
            row["provider_version"] = public_version(row["provider_version"])
            versions = sorted({v for raw in json.loads(row.pop("versions")) if (v := public_version(raw))})
            row["harness_versions"] = versions
            key = (
                row["provider_id"],
                row["harness"],
                row["model"],
                row["thinking"],
                row["profile"],
                row["provider_version"] or tuple(versions),
                row["benchmark_id"],
                row["dataset_version"],
            )
            if key in seen:
                continue
            seen.add(key)
            row["pin_single_model"] = bool(row["pin_single_model"])
            row["strict_metering"] = bool(row["strict_metering"])
            results.append(summarize(db, row))
    return redact_obj(response)
