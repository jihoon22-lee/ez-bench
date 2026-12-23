"""Synthetic catalog and usage contract, including old daemon and offline behavior."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from ez_bench.cli import app as cli
from ez_bench.config import BenchPaths
from ez_bench.integrations.ez_code.client import EzCodeClient
from ez_bench.models import RunRecord, TargetSpec, TrialRecord
from ez_bench.server import create_app

CATALOG = "/api/providers/catalog"
USAGE = "/api/ez-code/usage"
MAPPINGS = "/api/ez-code/mappings"
MODEL = "lab/테스트 모델/A+#"
PAIR = {"by": "provider_model"}
FEATURES = ["provider-catalog-v1", "usage-provider-model-v1", "usage-ledger", "usage-performance-v1"]


def provider(pid):
    return dict(
        id=pid,
        name="Pi",
        protocol="pi-rpc",
        version="1.2.3",
        executable="/bin/true",
        models=[MODEL],
        defaultModel=MODEL,
        variants={MODEL: ["high", "low"]},
        catalogState="ready",
        lifecycle="running",
        distribution={"verified": True, "account": "hidden"},
        allowEnv=["LAB_API_KEY", "INVALID=hidden"],
        env={"PI_CODING_AGENT_DIR": "/profiles/demo", "OTHER": "hidden"},
        auth={"value": "hidden"},
    )


@pytest.fixture
def peer(monkeypatch):
    events = []
    providers = [provider("lab-pi"), provider("other")]
    features = FEATURES.copy()

    def respond(req):
        events.append(req)
        assert req.method == "GET"
        if req.url.path == CATALOG:
            return httpx.Response(
                200,
                json={"providers": providers, "features": features + ["hidden"], "workspaces": ["hidden"]},
            )
        assert req.url.path == "/api/usage/summary"
        q = req.url.params
        assert q["by"] == "provider_model" and ("providerId" in q) == ("modelId" in q)
        groups = [
            {
                "key": "opaque/" + pid + "+" + model,
                "label": pid + " · " + model,
                "providerId": pid,
                "modelId": model,
                "turns": 3,
                "total": 100,
                "project": "hidden",
                "performance": {"estTokPerSec": 5, "avgTtftMs": 0, "session": "hidden"},
            }
            for pid, model in (("lab-pi", MODEL), ("other", MODEL), ("past", MODEL), ("past", ""))
            if q.get("providerId", pid) == pid and q.get("modelId", model) == model
        ]
        totals = {"total": len(groups) * 100}
        return httpx.Response(
            200,
            json={
                "totals": totals,
                "sessions": ["hidden"],
                "breakdowns": {
                    "provider_model": groups,
                    "model": [{"key": "hidden"}],
                    "project": [{"key": "hidden"}],
                },
                "buckets": [{"key": "2026-01-01", **totals, "groups": groups}],
            },
        )

    monkeypatch.setenv("EZ_CODE_DAEMON_URL", "http://fixture")
    monkeypatch.setattr(
        EzCodeClient,
        "_client",
        lambda self: httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="http://fixture"),
    )
    app = create_app()
    with TestClient(app) as client:
        yield client, app.state.store, providers, features, events


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 405, 401, 500, 200])
async def test_catalog_fallback_only_on_legacy_status(monkeypatch, status):
    seen = []

    def respond(req):
        seen.append(req.url.path)
        if req.url.path == CATALOG:
            return httpx.Response(status, content="malformed")
        return httpx.Response(200, json={"providers": [provider("lab-pi")], "features": ["usage-ledger"]})

    monkeypatch.setattr(
        EzCodeClient,
        "_client",
        lambda self: httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="http://fixture"),
    )
    state = await EzCodeClient(url="http://fixture").state()
    legacy = status in (404, 405)
    assert seen == ([CATALOG, "/api/state"] if legacy else [CATALOG])
    assert state["connected"] == legacy
    assert "hidden" not in str(state)


def test_pair_projection_and_filter_contract(peer):
    client, _, _, features, events = peer
    result = client.get(USAGE, params=PAIR).json()
    assert len(events) == 2 and events[0].url.path == CATALOG
    assert "hidden" not in str(result)
    assert sum(g["total"] for g in result["groups"]) == result["totals"]["total"]
    for rows in (result["groups"], result["buckets"][0]["groups"]):
        assert rows[0]["key"] == "opaque/lab-pi+" + MODEL
        assert rows[0]["modelId"] == MODEL and rows[0]["providerId"] == "lab-pi"
        assert rows[-1]["modelId"] == ""
    assert result["groups"][-1]["launch"]["status"] == "unknown_model"
    assert result["groups"][-1]["benchmarks"] == []
    assert result["groups"][0]["performance"] == {"estTokPerSec": 5, "avgTtftMs": 0}
    catalog = client.get("/api/ez-code/providers").json()
    assert set(catalog["status"]["features"]) == set(FEATURES)
    assert "hidden" not in str(catalog)
    assert catalog["providers"][0]["allow_env"] == ["LAB_API_KEY"]
    events.clear()
    for one in ({"provider_id": "lab-pi"}, {"model_id": MODEL}):
        assert client.get(USAGE, params={**PAIR, **one}).status_code == 400
    runner = CliRunner()
    args = ["ez-code", "usage", "--by", "provider_model", "--provider-id", "lab-pi"]
    assert runner.invoke(cli, args).exit_code != 0 and not events
    selected = client.get(
        USAGE, params={**PAIR, "provider_id": "lab-pi", "model_id": MODEL, "thinking": "high"}
    ).json()
    assert events[-1].url.params["modelId"] == MODEL and events[-1].url.params["providerId"] == "lab-pi"
    assert len(selected["groups"]) == 1 and selected["groups"][0]["launch"]["thinking"] == "high"
    out = runner.invoke(cli, [*args, "--model-id", MODEL, "--thinking", "high"])
    assert out.exit_code == 0 and json.loads(out.stdout) == selected
    features.remove("usage-provider-model-v1")
    events.clear()
    assert client.get(USAGE, params=PAIR).status_code == 400
    assert [q.url.path for q in events] == [CATALOG]


def test_mapping_lifecycle_never_moves_scores(peer, monkeypatch):
    client, store, providers, _, _ = peer
    for pid in ("lab-pi", "other", "past"):
        target = TargetSpec(id=pid, name=pid, harness="pi", model=MODEL, ez_code_provider_id=pid)
        store.create_run(
            RunRecord(
                id="run-" + pid,
                name=pid,
                preset="sanity",
                benchmarks=["ez-sanity"],
                target_ids=[pid],
                targets_snapshot=[target],
                metrics_version=2,
                status="completed",
                finished_at="2026-01-01T00:00:00+00:00",
            )
        )
        store.upsert_trial(
            TrialRecord(
                id="tr-" + pid,
                run_id="run-" + pid,
                target_id=pid,
                harness="pi",
                model=MODEL,
                benchmark_id="ez-sanity",
                task_id="task",
                status="passed",
                metrics_version=2,
                dataset_version="1.0",
            )
        )
    import ez_bench.integrations.ez_code.usage as service

    latest = service.latest_results
    calls = []

    def read(*args, **kwargs):
        calls.append(kwargs)
        return latest(*args, **kwargs)

    monkeypatch.setattr(service, "latest_results", read)

    def past():
        rows = client.get(USAGE, params=PAIR).json()["groups"]
        for row in rows[:-1]:
            assert [r["run_id"] for r in row["benchmarks"]] == ["run-" + row["providerId"]]
        assert rows[2]["label"] == "past · " + MODEL
        return rows[2]["launch"]

    assert past()["status"] == "unlinked" and len(calls) == 1
    payload = {"provider_id": "past", "target_id": "ezcode:lab-pi"}
    for bad in ({"provider_id": "other"}, {"target_id": "missing"}, {"provider_id": "token=fixture"}):
        assert client.post(MAPPINGS, json={**payload, **bad}).status_code == 400
    assert client.post(MAPPINGS, json=payload).json()["mappings"] == [payload]
    assert client.post(MAPPINGS, json=payload).status_code == 400
    assert past() == {"status": "mapped", "target_id": "ezcode:lab-pi", "model": MODEL, "thinking": None}
    assert not BenchPaths.resolve().targets_yaml.exists()
    providers[0]["models"] = ["wrong"]
    assert past()["status"] == "model_mismatch"
    providers.pop(0)
    assert past()["status"] == "target_missing"
    providers.append(provider("past"))
    assert past()["target_id"] == "ezcode:past"
    assert past()["status"] == "exact"
    runner = CliRunner()
    cmd = ["ez-code", "mappings"]
    assert json.loads(runner.invoke(cli, [*cmd, "list"]).stdout) == client.get(MAPPINGS).json()
    assert runner.invoke(cli, [*cmd, "remove", "past"]).exit_code == 0
    providers.pop()
    assert runner.invoke(cli, [*cmd, "add", "past", "ezcode:other"]).exit_code == 0
    assert past()["target_id"] == "ezcode:other"
    assert client.delete(MAPPINGS, params={"provider_id": "past"}).json()["mappings"] == []
    assert past()["status"] == "unlinked"


def test_duplicate_live_provider_fails_closed(peer):
    client, _, providers, _, _ = peer
    providers.append(provider("lab-pi"))
    rows = client.get(USAGE, params=PAIR).json()["groups"]
    assert rows[0]["launch"] == {"status": "unavailable"}
    assert (
        client.post(MAPPINGS, json={"provider_id": "past", "target_id": "ezcode:lab-pi"}).status_code == 400
    )
