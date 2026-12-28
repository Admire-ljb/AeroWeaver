"""Contract tests for A03 console thin REST API (/api/a03/*)."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.a03_console import router as a03_router


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(a03_router)
    return TestClient(app)


def test_a03_manifest_exposes_run_links_and_external_agents():
    client = _client()
    resp = client.get("/api/a03/manifest")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["run_id"]
    assert "replay_url_template" in body["links"]
    assert "container_url_template" in body["links"]
    assert len(body["external_agents"]) >= 1
    assert len(body["entities"]) >= 2


def test_a03_entity_state_versions_missing_frame_and_four_codes():
    client = _client()
    tok = client.get("/api/a03/manifest").json()["default_token"]

    # 1) Authorized v1 vs v2 return distinct positions & source_ref
    r_v1 = client.get(f"/api/a03/entity-state?entity_id=UAV_7&version=v1&token={tok}")
    r_v2 = client.get(f"/api/a03/entity-state?entity_id=UAV_7&version=v2&token={tok}")
    assert r_v1.status_code == 200 and r_v2.status_code == 200
    assert r_v1.json()["code"] == "OK"
    assert r_v1.json()["sim_time_s"] != r_v2.json()["sim_time_s"]
    assert r_v1.json()["source_ref"]["record_seq"] != r_v2.json()["source_ref"]["record_seq"]
    assert r_v1.json()["data"]["image_ref"]["path"]

    # 2) Explicit missing frame
    r_miss = client.get(f"/api/a03/entity-state?entity_id=UAV_7&version=t120_missing&token={tok}")
    assert r_miss.status_code == 200
    assert r_miss.json()["data"]["frame_status"] == "MISSING_FRAME"

    # 3) Empty group -> EMPTY_RESULT
    r_empty = client.get(f"/api/a03/entity-state?group_id=DESTROYED_RED&token={tok}")
    assert r_empty.status_code == 200
    assert r_empty.json()["code"] == "EMPTY_RESULT"
    assert r_empty.json()["data"] == []

    # 4) Unknown entity -> UNKNOWN_ENTITY
    r_unk = client.get(f"/api/a03/entity-state?entity_id=UAV_99&token={tok}")
    assert r_unk.status_code == 200
    assert r_unk.json()["code"] == "UNKNOWN_ENTITY"

    # 5) Unauthorized token -> UNAUTHORIZED (403)
    r_deny = client.get("/api/a03/entity-state?entity_id=UAV_7&token=tok_unauthorized_demo")
    assert r_deny.status_code == 403
    assert r_deny.json()["code"] == "UNAUTHORIZED"


def test_a03_receipt_heartbeat_filter_and_timeout_injection():
    client = _client()
    tok = client.get("/api/a03/manifest").json()["default_token"]

    rid = "a168a3d3-7d3a-420f-880c-4ce3e3a995b7"
    r_default = client.get(f"/api/a03/receipt?request_id={rid}&token={tok}")
    r_full = client.get(f"/api/a03/receipt?request_id={rid}&include_heartbeat=true&token={tok}")
    assert r_default.status_code == 200
    assert r_default.json()["status"] == "APPLIED"
    assert all(h["status"] != "LEASE_RENEWED" for h in r_default.json()["history"])
    assert any(h["status"] == "LEASE_RENEWED" for h in r_full.json()["history"])

    r_to = client.get(f"/api/a03/receipt?request_id=req-x&simulate_timeout=true&token={tok}")
    assert r_to.status_code == 200
    assert r_to.json()["code"] == "TIMEOUT"
    assert r_to.json()["status"] == "TIMEOUT"


def test_a03_console_delegates_to_a04_query_service_when_configured(monkeypatch):
    monkeypatch.setenv("AEROWEAVER_A04_FIXTURE", "tests/fixtures/a04_offline_sample.json")
    monkeypatch.delenv("AEROWEAVER_A04_RAW_ROOT", raising=False)
    monkeypatch.setenv("AEROWEAVER_A04_TOKENS", "tok_ext_agent")

    client = _client()
    manifest = client.get("/api/a03/manifest").json()
    assert manifest["source_mode"] == "a04_fixture"
    assert manifest["default_token"] == "tok_ext_agent"

    # Authorized query goes through Sang Chenxi's a04_query_service
    r_ok = client.get(
        "/api/a03/entity-state?run_id=20261217T062035.317336Z_eec0cea5"
        "&entity_id=UAV_7&version=v1&token=tok_ext_agent"
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["code"] == "OK"
    assert r_ok.json()["data"]["entity_id"] == "UAV_7"

    # Unauthorized token rejected with 403 UNAUTHORIZED by A04 kernel
    r_deny = client.get(
        "/api/a03/entity-state?run_id=20261217T062035.317336Z_eec0cea5"
        "&entity_id=UAV_7&version=v1&token=wrong_tok"
    )
    assert r_deny.status_code == 403
    assert r_deny.json()["code"] == "UNAUTHORIZED"
