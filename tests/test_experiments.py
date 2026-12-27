"""Exact cohorts, option expansion and local template round trips."""

import json

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from ez_bench.catalog import discover_cached_tasks
from ez_bench.cli import app as cli
from ez_bench.ez_code_loader import save_yaml_targets
from ez_bench.models import TargetSpec
from ez_bench.server import create_app


@pytest.fixture
def local():
    app = create_app()
    save_yaml_targets(
        app.state.paths.targets_yaml, [TargetSpec(id="local", name="Local", harness="pi", model="demo/a")]
    )
    with TestClient(app) as client:
        yield app, client


def test_grid_and_exact_clone(local):
    app, c = local
    payload = dict(
        target_ids=["local"],
        execution_mode="mock",
        preset="sanity",
        repeats=2,
        seed=5,
        model_overrides={"local": ["demo/a", "demo/b"]},
        thinking_levels={"local": ["low", "high", "high"]},
    )
    preview = c.post("/api/runs/preview", json=payload).json()
    assert preview["total_trials"] == 24
    assert len({t["id"] for t in preview["targets"]}) == 4
    run = c.post("/api/runs?autostart=false", json=payload).json()["run"]
    rid = run["id"]
    saved = c.get(f"/api/runs/{rid}/recipe").json()
    assert saved["thinking_levels"] == {"local": ["low", "high"]}
    assert saved["seed"] == 5
    clone = c.post("/api/runs?autostart=false", json=saved).json()["run"]
    assert clone["id"] != rid and clone["source_run_id"] == rid
    assert clone["target_ids"] == run["target_ids"]
    assert (
        c.get(f"/api/runs/{rid}/manifest").json()["trials"]
        == c.get(f"/api/runs/{clone['id']}/manifest").json()["trials"]
    )
    saved["task_ids"] = [preview["tasks"][1]["task_id"]]
    assert c.post("/api/runs/preview", json=saved).json()["total_trials"] == 8
    path = next(
        p for p in discover_cached_tasks(app.state.paths, "ez-sanity") if p.name == saved["task_ids"][0]
    )
    (path / "instruction.md").write_text("changed")
    assert not c.post("/api/runs/preview", json=saved).json()["ready"]
    assert c.post("/api/runs", json=saved).status_code == 400


def test_template_and_cli(local):
    _, c = local
    data = dict(target_ids=["local"], execution_mode="mock", preset="sanity", seed=123)
    assert c.put("/api/templates/demo", json=data).is_success
    assert c.get("/api/templates").json()["names"] == ["demo"]
    assert c.put("/api/templates/bad!", json=data).status_code == 400
    assert c.get("/api/templates/demo").json()["seed"] == 123
    runner = CliRunner()
    result = runner.invoke(
        cli, ["rerun", "--template", "demo", "--thinking", "low", "--thinking", "high", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["total_trials"] == 6
    assert c.get("/api/runs").json()["total"] == 0
    rid = c.post("/api/runs?autostart=false", json=data).json()["run"]["id"]
    assert runner.invoke(cli, ["templates", "save", "local", rid]).exit_code == 0
    assert c.get("/api/templates/local").json()["source_run_id"] == rid
    assert c.delete("/api/templates/demo").is_success
    assert c.get("/api/templates/demo").status_code == 404


def test_metadata_and_preview_usage(local):
    app, c = local
    req = dict(target_ids=["local"], execution_mode="mock", preset="sanity", repeats=3)
    rid = c.post("/api/runs?autostart=false", json=req).json()["run"]["id"]
    stale = app.state.store.get_run(rid)
    assert c.patch("/api/runs/" + rid, json={"baseline": True}).status_code == 409
    assert c.patch(
        "/api/runs/" + rid, json={"tags": ["quick", "quick"], "notes": "warmup", "favorite": True}
    ).is_success
    synced = app.state.store.save_run(stale)
    assert synced.tags == ["quick"] and synced.notes == "warmup" and synced.favorite
    r = c.get("/api/runs?favorite=true&tag=quick").json()
    assert r["total"] == 1 and r["runs"][0]["tags"] == ["quick"]
    assert c.get(f"/api/runs/{rid}/progress").json()["total_tokens"] is None
    assert c.get("/api/runs?baseline=true").json()["total"] == 0
    assert c.post("/api/runs/preview", json=req).json()["estimated_tokens"] is None
    import asyncio

    asyncio.run(app.state.scheduler.execute_run(rid))
    assert c.post("/api/runs/preview", json=req).json()["estimated_tokens"] > 0
    runner = CliRunner()
    assert runner.invoke(cli, ["annotate", rid, "--baseline", "--tag", "better"]).exit_code == 0
    assert c.get("/api/runs?baseline=true&tag=better").json()["total"] == 1
    assert json.loads(runner.invoke(cli, ["progress", rid]).stdout)["finished"] == 9
