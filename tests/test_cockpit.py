"""Run history, explicit management, HTTP/CLI parity and durable SSE replay."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from ez_bench.cli import app as cli
from ez_bench.models import RunRecord
from ez_bench.server import create_app


def test_history_mutations_and_cli():
    app = create_app()
    runner = CliRunner()
    with TestClient(app) as client:
        payload = {"id": "standalone", "name": "Standalone", "model": "demo", "harness": "pi"}
        assert client.post("/api/targets", json=payload).is_success
        run = client.post(
            "/api/runs?autostart=false",
            json={"target_ids": ["standalone"], "name": "100%_QA", "execution_mode": "mock"},
        ).json()["run"]
        rid = run["id"]
        base = f"/api/runs/{rid}"
        assert client.delete(base).status_code == 409
        assert client.patch(base, json={"name": " "}).status_code == 400
        assert client.get("/api/runs", params={"q": "%_qA", "status": "queued"}).json()["total"] == 1
        assert client.get("/api/runs", params={"q": "%_qA", "offset": 1}).json()["runs"] == []
        assert client.get("/api/runs?status=completed").json()["total"] == 0
        renamed = client.patch(base, json={"name": "  재실행 token=secret-raw-value   "}).json()["run"]
        assert "secret-raw-value" not in renamed["name"]
        app.state.store.save_run(RunRecord.model_validate(run))
        assert client.get(base).json()["run"]["name"] == renamed["name"]
        assert runner.invoke(cli, ["rename", rid, "모델 확인"]).exit_code == 0
        assert json.loads(runner.invoke(cli, ["status", "--q", "모델", "--json"]).stdout)["total"] == 1
        assert runner.invoke(cli, ["delete", rid, "--yes"]).exit_code != 0
        asyncio.run(app.state.scheduler.execute_run(rid))
        trials = client.get(base + "/trials?compact=true").json()["trials"]
        assert "verifier_output" not in trials[0] and "stage" in trials[0]
        assert len(json.loads(runner.invoke(cli, ["trials", rid]).stdout)) == len(trials)
        assert json.loads(runner.invoke(cli, ["trace", trials[0]["id"]]).stdout)["events"]
        assert json.loads(runner.invoke(cli, ["matrix", rid]).stdout)["overall_by_target"]
        tail = client.get(base + "/history?limit=2").json()["events"]
        assert len(tail) == 2 and tail[-1]["kind"] == "run_completed"
        assert json.loads(runner.invoke(cli, ["events", rid, "--limit", "2"]).stdout) == tail
        assert runner.invoke(cli, ["delete", rid, "--yes"]).exit_code == 0
        assert client.get(base).status_code == 404


@pytest.mark.asyncio
async def test_sse_reconnect_replays_all_pages_and_recovers_queue_overflow():
    app = create_app()
    store = app.state.store
    rid = "run-sse"
    store.create_run(RunRecord(id=rid, name=rid, preset="sanity", benchmarks=[], target_ids=[]))
    for n in range(307):
        store.append_event(rid, "run_created", str(n))
    stream = next(r.endpoint for r in app.routes if r.path == "/api/runs/{run_id}/events")
    response = await stream(rid, after_seq=2, last_event_id=5)
    async with asyncio.timeout(5):
        events = response.body_iterator
        assert (await anext(events)).startswith("id: 6\n")
        for n in range(300):
            app.state.scheduler._emit(rid, "trial_finished", str(n))
        for seq in range(7, 608):
            assert (await anext(events)).startswith(f"id: {seq}\n")
        await events.aclose()
    assert not app.state.scheduler._subscribers[rid]
    store.close()


def test_changed_preview_requires_another_confirmation():
    with TestClient(create_app()) as client:
        target = {"id": "bench", "name": "Bench", "harness": "pi", "model": "demo"}
        assert client.post("/api/targets", json=target).is_success
        req = {"target_ids": ["bench"], "execution_mode": "mock"}
        plan = client.post("/api/runs/preview", json=req).json()
        assert client.post("/api/targets", json={**target, "model": "updated"}).is_success
        submit = client.post("/api/runs", json={**req, "preview_digest": plan["preview_digest"]})
        assert submit.status_code == 400
        assert client.get("/api/runs").json()["total"] == 0
