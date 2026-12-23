"""Tests for secret redaction and SQLite + JSONL persistence."""

from __future__ import annotations

from pathlib import Path

from ez_bench.config import BenchPaths
from ez_bench.models import (
    AdapterSnapshot,
    FailureCategory,
    HarnessKind,
    RunRecord,
    RunStatus,
    TrialRecord,
    TrialStatus,
)
from ez_bench.redaction import redact_headers, redact_obj, redact_text
from ez_bench.storage import BenchStore


def test_redaction_masks_tokens_headers_and_urls() -> None:
    raw = (
        "Authorization: Bearer supersecretvalue12345 "
        "key=sk-proj-abcdefghijklmnop123456 "
        "https://alice:hunter2@proxy.corp.local:8080/v1"
    )
    masked = redact_text(raw, extra_secrets=("my-corp-secret-99",))
    assert "supersecretvalue12345" not in masked
    assert "sk-proj-abcdefghijklmnop123456" not in masked
    assert "hunter2" not in masked
    assert "https://***:***@proxy.corp.local:8080/v1" in masked

    hdrs = redact_headers({"Authorization": "Bearer abc123456789", "Content-Type": "application/json"})
    assert hdrs["Authorization"] == "[REDACTED]"
    assert hdrs["Content-Type"] == "application/json"

    nested = redact_obj({"api_key": "secret123", "nested": [{"token": "xyz", "ok": "hello"}]})
    assert nested["api_key"] == "[REDACTED]"
    assert nested["nested"][0]["token"] == "[REDACTED]"
    assert nested["nested"][0]["ok"] == "hello"


def test_store_checkpoint_infra_retry_and_recovery(tmp_path: Path) -> None:
    paths = BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    store = BenchStore(paths)
    try:
        run = RunRecord(
            id="run-001",
            name="Test Run",
            status=RunStatus.RUNNING,
            preset="sanity",
            benchmarks=["ez-sanity"],
            target_ids=["t1"],
        )
        store.create_run(run)

        t_pass = TrialRecord(
            id="tr-pass",
            run_id="run-001",
            target_id="t1",
            harness=HarnessKind.OPENCODE,
            model="pics/PICS LLM",
            benchmark_id="ez-sanity",
            task_id="task-1",
            status=TrialStatus.PASSED,
        )
        t_model_fail = TrialRecord(
            id="tr-fail",
            run_id="run-001",
            target_id="t1",
            harness=HarnessKind.OPENCODE,
            model="pics/PICS LLM",
            benchmark_id="ez-sanity",
            task_id="task-2",
            status=TrialStatus.FAILED,
            failure_category=FailureCategory.MODEL_TEST_FAIL,
            failure_reason="AssertionError with sk-proj-abcdefghijklmnop123456",
        )
        t_infra = TrialRecord(
            id="tr-infra",
            run_id="run-001",
            target_id="t1",
            harness=HarnessKind.OPENCODE,
            model="pics/PICS LLM",
            benchmark_id="ez-sanity",
            task_id="task-3",
            status=TrialStatus.INFRA_ERROR,
            failure_category=FailureCategory.INFRA_RATE_LIMIT,
            failure_reason="429 Too Many Requests",
        )
        t_stranded = TrialRecord(
            id="tr-run",
            run_id="run-001",
            target_id="t1",
            harness=HarnessKind.OPENCODE,
            model="pics/PICS LLM",
            benchmark_id="ez-sanity",
            task_id="task-4",
            status=TrialStatus.RUNNING,
            attempt=1,
            adapter_status="changed",
            adapter_snapshot=AdapterSnapshot(
                version=2,
                options=["run", "--auto"],
                profile="stock",
                pin_single_model=True,
                proxy=True,
                offline=False,
                has_extra_args=False,
            ),
        )
        for tr in (t_pass, t_model_fail, t_infra, t_stranded):
            store.upsert_trial(tr)

        # Secret was redacted on write
        saved_fail = store.get_trial("tr-fail")
        assert saved_fail is not None
        assert "sk-proj-" not in saved_fail.failure_reason

        # Restart recovery pauses RUNNING runs and resets RUNNING trials to PENDING
        recovered = store.mark_interrupted_runs_paused()
        assert recovered == 1
        assert store.get_run("run-001").status == RunStatus.PAUSED
        assert store.get_trial("tr-run").status == TrialStatus.PENDING
        assert store.get_trial("tr-run").adapter_snapshot is None
        assert store.get_trial("tr-run").adapter_status is None
        assert store.attempts("tr-run")[0].adapter_snapshot == t_stranded.adapter_snapshot
        assert store.attempts("tr-run")[0].adapter_status == "changed"

        # Infra-only retry resets ONLY tr-infra, preserving tr-pass and tr-fail
        reset = store.reset_trials_for_retry("run-001", infra_only=True)
        assert [t.id for t in reset] == ["tr-infra"]
        assert store.get_trial("tr-infra").status == TrialStatus.PENDING
        assert store.get_trial("tr-fail").status == TrialStatus.FAILED
        assert store.get_trial("tr-pass").status == TrialStatus.PASSED

        # Trace JSONL redaction roundtrip
        store.write_trace_events(
            "run-001", "tr-pass", [{"token": "abc123456789", "msg": "Bearer xyz987654321"}]
        )
        lines = store.read_trace_events("run-001", "tr-pass")
        assert lines[0]["token"] == "[REDACTED]"
        assert "xyz987654321" not in lines[0]["msg"]
    finally:
        store.close()


def test_server_exception_and_runtime_credentials_are_masked(tmp_path):
    import json
    import logging

    from ez_bench.adapters.native import prepare_native
    from ez_bench.models import ProfileMode, TargetSpec
    from ez_bench.redaction import MaskedFormatter, credential_values

    provider = tmp_path / "profile"
    provider.mkdir()
    (provider / "auth.json").write_text(
        json.dumps(
            {
                "demo": {"type": "oauth", "access": "test_access_code", "refresh": "opaque_refresh_code"},
                "other": {"key": "unrelated"},
            }
        )
    )
    target = TargetSpec(id="demo", name="demo", model="demo/model", harness="pi", profile_dir=str(provider))
    assert prepare_native(target, ProfileMode.STOCK).auth is None
    profile = prepare_native(target, ProfileMode.STOCK, {})
    values = credential_values(profile.auth[1])
    assert values == ("test_access_code", "opaque_refresh_code")
    assert "test_access_code" not in repr(profile)
    assert redact_text("printed test_access_code", values) == "printed [REDACTED]"
    record = logging.LogRecord(
        "uvicorn.error",
        logging.ERROR,
        "",
        1,
        "Bearer %s /t/trial/%s/stream",
        ("synthetic123", "r" * 32),
        None,
    )
    rendered = MaskedFormatter().format(record)
    assert "synthetic123" not in rendered and "r" * 32 not in rendered


def test_cli_invalid_env_does_not_echo_secret():
    from typer.testing import CliRunner

    from ez_bench.cli import app

    invalid = "sensitive-test-placeholder"
    result = CliRunner().invoke(
        app,
        [
            "targets",
            "add",
            "--id",
            "demo",
            "--name",
            "Demo",
            "--harness",
            "pi",
            "--model",
            "demo/model",
            "--api-key-env",
            invalid,
        ],
    )
    assert result.exit_code != 0 and invalid not in result.output
