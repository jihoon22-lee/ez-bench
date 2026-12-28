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


def test_preview_only_uses_same_strength_even_when_grid_changes(local):
    import asyncio

    app, client = local
    req = dict(target_ids=["local"], execution_mode="mock", preset="sanity", repeats=3, thinking_level="low")
    rid = client.post("/api/runs?autostart=false", json=req).json()["run"]["id"]
    asyncio.run(app.state.scheduler.execute_run(rid))
    preview = "/api/runs/preview"
    known = client.post(preview, json=req).json()
    assert known["estimated_tokens"] and known["estimated_duration_sec"]
    high = client.post(preview, json={**req, "thinking_level": "high"}).json()
    assert high["estimated_tokens"] is None and high["estimated_duration_sec"] is None
    grid = client.post(preview, json={**req, "thinking_levels": {"local": ["low", "high"]}}).json()
    low, high = grid["targets"]
    assert low["estimated_tokens"] == known["estimated_tokens"]
    assert low["estimated_duration_sec"] == known["estimated_duration_sec"]
    assert high["estimated_tokens"] is None and high["estimated_duration_sec"] is None
    assert grid["estimated_duration_sec"] is None
    record = client.post(
        "/api/runs?autostart=false", json={**req, "thinking_overrides": {"local": "default"}}
    ).json()["run"]
    assert record["thinking_level"] is None and record["targets_snapshot"][0]["thinking_level"] is None


def test_preview_caps_slots_and_does_not_multiply_one_task(local):
    import asyncio

    app, client = local
    req = dict(target_ids=["local"], execution_mode="mock", preset="sanity", repeats=3)
    rid = client.post("/api/runs?autostart=false", json=req).json()["run"]["id"]
    asyncio.run(app.state.scheduler.execute_run(rid))
    save_yaml_targets(
        app.state.paths.targets_yaml,
        [TargetSpec(id="local", name="Local", harness="pi", model="demo/a", concurrency=32)],
    )
    preview = client.post(
        "/api/runs/preview",
        json={**req, "guardrails": {"default_concurrency": 32}, "repeats": 1, "max_tasks_per_benchmark": 1},
    ).json()
    (row,) = preview["targets"]
    assert row["concurrency"] <= preview["host_slots"] == 4
    assert 0 < preview["estimated_duration_sec"] == row["estimated_duration_sec"]


def test_explicit_opencode_suffix_cannot_hide_a_different_strength(local):
    _, client = local
    t = dict(id="oc", name="OC", harness="opencode", model="demo/test#low", executable="/bin/true")
    client.post("/api/targets", json=t).raise_for_status()
    payload = dict(target_ids=["oc"], preset="sanity", thinking_levels={"oc": ["low", "high"]})
    mismatch = client.post("/api/runs/preview", json=payload)
    assert mismatch.status_code == 400
    valid = client.post("/api/runs/preview", json={"target_ids": ["oc"]}).raise_for_status().json()
    assert valid["targets"][0]["thinking_level"] == "low"


@pytest.mark.parametrize(
    ("models", "level"),
    [
        (["demo/test#low", "demo/test#high"], None),
        (["demo/test#low", "demo/test"], None),
        (["demo/test", "demo/test#low"], "low"),
    ],
)
def test_clone_preserves_opencode_variants_without_cross_product(local, models, level):
    _, client = local
    target = dict(id="oc", name="OC", harness="opencode", model="demo/test")
    client.post("/api/targets", json=target).raise_for_status()
    request = dict(
        target_ids=["oc"],
        preset="sanity",
        execution_mode="mock",
        model_overrides={"oc": models},
        thinking_level=level,
    )
    create = "/api/runs?autostart=false"
    run = client.post(create, json=request).raise_for_status().json()["run"]
    recipe = client.get(f"/api/runs/{run['id']}/recipe").raise_for_status().json()
    client.put("/api/templates/variants", json=recipe).raise_for_status()
    saved = client.get("/api/templates/variants").raise_for_status().json()
    clone = client.post(create, json=saved).raise_for_status().json()["run"]
    assert clone["target_ids"] == run["target_ids"]
    assert clone["targets_snapshot"] == run["targets_snapshot"]
    assert clone["total_trials"] == run["total_trials"]
