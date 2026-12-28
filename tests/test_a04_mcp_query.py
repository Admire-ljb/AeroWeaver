"""A04 只读查询内核与 MCP 工具契约测试。

覆盖任务书 7 个必测用例：单实体版本区分、分组全量、回执心跳开关、
未知实体/请求、合法空分组、Token 鉴权、真实 raw 目录。

运行并查看每条用例的完整输入/输出：

    pytest tests/test_a04_mcp_query.py -s -vv
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from app import a04_query_service, mcp_server

FIXTURE = Path(__file__).parent / "fixtures" / "a04_offline_sample.json"
RUN_ID = "20261217T062035.317336Z_eec0cea5"
REQUEST_ID = "a168a3d3-7d3a-420f-880c-4ce3e3a995b7"
TOKEN = "tok_ext_agent"
DENIED_TOKEN = "tok_denied"


@pytest.fixture(autouse=True)
def fixture_mode(monkeypatch):
    """除专门测 raw 的用例，其余默认加载离线夹具。"""
    monkeypatch.setenv("AEROWEAVER_A04_FIXTURE", str(FIXTURE))
    monkeypatch.delenv("AEROWEAVER_A04_RAW_ROOT", raising=False)
    monkeypatch.delenv("AEROWEAVER_A04_TOKENS", raising=False)
    monkeypatch.setattr(a04_query_service, "_SERVICE", None)
    monkeypatch.setattr(a04_query_service, "_SERVICE_CONFIG", None)
    yield


def _entity(version: str, entity_id: str = "UAV_7") -> dict:
    return a04_query_service.query_entity_state(
        RUN_ID, entity_id=entity_id, version=version, token=TOKEN,
    )


def _show(case: str, tool: str, arguments: dict, result: dict) -> None:
    """在 pytest -s 下打印交付清单：用例、工具、输入、完整输出。"""
    print("\n" + "=" * 80)
    print(case)
    print(f"工具: {tool}")
    print("输入:")
    print(json.dumps(arguments, ensure_ascii=False, indent=2))
    print("输出:")
    print(json.dumps(result, ensure_ascii=False, indent=2))


def test_single_entity_version_contract():
    v1 = _entity("v1")
    v2 = _entity("v2")
    _show("用例1 · UAV_7 v1", "query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_7", "version": "v1", "token": TOKEN,
    }, v1)
    _show("用例1 · UAV_7 v2", "query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_7", "version": "v2", "token": TOKEN,
    }, v2)

    assert v1["ok"] is True and v1["code"] == "OK"
    assert v2["ok"] is True and v2["code"] == "OK"
    assert v1["version"] == "v1" and v2["version"] == "v2"
    assert v1["sim_time_s"] == 58.8
    assert v2["sim_time_s"] == 450.0
    assert v1["data"]["lat_deg"] != v2["data"]["lat_deg"]
    numeric = _entity("450")
    removed_version = _entity("v3")
    _show("用例1 · UAV_7 版本 450", "query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_7", "version": "450", "token": TOKEN,
    }, numeric)
    _show("用例1 · UAV_7 版本 v3", "query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_7", "version": "v3", "token": TOKEN,
    }, removed_version)
    assert numeric["code"] == "OK" and numeric["sim_time_s"] == 450.0
    assert removed_version["code"] == "UNKNOWN_ENTITY"
    assert v1["units"] == {"alt": "m", "speed": "m/s", "angle": "deg"}
    assert v1["source_ref"] == {"file": "raw/telemetry.csv", "record_seq": 133}
    assert v2["source_ref"] == {"file": "raw/telemetry.csv", "record_seq": 4945}
    assert v1["data"] == {
        "entity_id": "UAV_7",
        "group_id": "STRIKER",
        "lat_deg": pytest.approx(v1["data"]["lat_deg"]),
        "lon_deg": pytest.approx(v1["data"]["lon_deg"]),
        "alt_m": pytest.approx(v1["data"]["alt_m"]),
        "speed_mps": pytest.approx(v1["data"]["speed_mps"]),
    }


def test_group_returns_all_members_and_empty_group_is_distinct():
    red = a04_query_service.query_entity_state(
        RUN_ID, group_id="RED_IADS", version="latest", token=TOKEN,
    )
    army = a04_query_service.query_entity_state(
        RUN_ID, group_id="AR_GROUP", version="latest", token=TOKEN,
    )
    lower_group = a04_query_service.query_entity_state(
        RUN_ID, group_id="red_iads", version="latest", token=TOKEN,
    )
    empty = a04_query_service.query_entity_state(
        RUN_ID, group_id="DESTROYED_RED", version="v1", token=TOKEN,
    )
    destroyed_blue = a04_query_service.query_entity_state(
        RUN_ID, group_id="DESTROYED_BLUE", version="v1", token=TOKEN,
    )
    _show("用例2 · RED_IADS 分组", "query_entity_state", {
        "run_id": RUN_ID, "group_id": "RED_IADS", "version": "latest", "token": TOKEN,
    }, red)
    _show("用例2 · AR_GROUP 分组", "query_entity_state", {
        "run_id": RUN_ID, "group_id": "AR_GROUP", "version": "latest", "token": TOKEN,
    }, army)
    _show("用例2 · 小写 red_iads", "query_entity_state", {
        "run_id": RUN_ID, "group_id": "red_iads", "version": "latest", "token": TOKEN,
    }, lower_group)
    _show("用例5 · 合法空分组 DESTROYED_RED", "query_entity_state", {
        "run_id": RUN_ID, "group_id": "DESTROYED_RED", "version": "v1", "token": TOKEN,
    }, empty)
    _show("附加 · 毁伤蓝方组 DESTROYED_BLUE", "query_entity_state", {
        "run_id": RUN_ID, "group_id": "DESTROYED_BLUE", "version": "v1", "token": TOKEN,
    }, destroyed_blue)

    item_keys = {"entity_id", "group_id", "lat_deg", "lon_deg", "alt_m", "speed_mps"}
    assert red["code"] == "OK"
    assert red["sim_time_s"] == 450.0
    assert red["units"] == {"alt": "m", "speed": "m/s", "angle": "deg"}
    assert red["source_ref"] == {"file": "raw/telemetry.csv", "record_seq": 4945}
    assert {item["entity_id"] for item in red["data"]} == {"R_G01", "R_F01", "R_C01", "R_S01", "R_S02"}
    assert all(item["group_id"] == "RED_IADS" for item in red["data"])
    assert all(set(item) == item_keys for item in red["data"])
    assert army["code"] == "OK"
    assert army["sim_time_s"] == 450.0
    assert army["units"] == {"alt": "m", "speed": "m/s", "angle": "deg"}
    assert army["source_ref"] == {"file": "raw/telemetry.csv", "record_seq": 4945}
    assert {item["entity_id"] for item in army["data"]} == {"UAV_3", "UAV_4", "UAV_6"}
    assert len(army["data"]) == 3
    assert all(set(item) == item_keys for item in army["data"])
    assert lower_group["code"] == "OK"
    assert lower_group["sim_time_s"] == 450.0
    assert len(lower_group["data"]) == 5
    assert empty["ok"] is True and empty["code"] == "EMPTY_RESULT"
    assert empty["data"] == []
    assert "message" in empty
    assert destroyed_blue["code"] == "OK"
    assert destroyed_blue["sim_time_s"] == 58.8
    assert {item["entity_id"] for item in destroyed_blue["data"]} == {"UAV_2", "UAV_5"}
    assert all(item["group_id"] == "DESTROYED_BLUE" for item in destroyed_blue["data"])
    assert {item["destroyed_sim_time_s"] for item in destroyed_blue["data"]} == {40.0, 42.0}
    assert all(item["destroyed_source_ref"]["file"] == "raw/events.jsonl"
               for item in destroyed_blue["data"])


def test_receipt_filters_heartbeat_and_keeps_terminal_status():
    default = a04_query_service.query_request_receipt(
        RUN_ID, REQUEST_ID, False, TOKEN,
    )
    with_hb = a04_query_service.query_request_receipt(
        RUN_ID, REQUEST_ID, True, TOKEN,
    )
    _show("用例3 · 回执默认过滤心跳", "query_request_receipt", {
        "run_id": RUN_ID, "request_id": REQUEST_ID,
        "include_heartbeat": False, "token": TOKEN,
    }, default)
    _show("用例3 · 回执保留心跳", "query_request_receipt", {
        "run_id": RUN_ID, "request_id": REQUEST_ID,
        "include_heartbeat": True, "token": TOKEN,
    }, with_hb)

    assert default["code"] == "OK"
    assert default["status"] == "APPLIED"
    assert default["effective_sim_time_s"] == 61.7290099999971
    assert default["reason"] == "temporary_route_applied"
    assert default["source_ref"] == {"file": "raw/events.jsonl", "record_seq": 150}
    assert all(item["status"] != "LEASE_RENEWED" for item in default["history"])
    assert any(item["status"] == "LEASE_RENEWED" for item in with_hb["history"])
    assert len(with_hb["history"]) == len(default["history"]) + 1
    # 终态不会因为后来出现 RECEIVED 而退回 RECEIVED。
    assert default["history"][-1]["status"] == "RECEIVED"
    assert default["status"] == "APPLIED"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("query_entity_state", {
            "run_id": RUN_ID, "entity_id": "UAV_7", "token": "",
        }),
        ("query_entity_state", {
            "run_id": RUN_ID, "entity_id": "UAV_7", "token": DENIED_TOKEN,
        }),
        ("query_request_receipt", {
            "run_id": RUN_ID, "request_id": REQUEST_ID,
            "include_heartbeat": False, "token": "",
        }),
        ("sim_get_status", {
            "run_id": RUN_ID, "token": DENIED_TOKEN,
        }),
    ],
    ids=["entity-missing-token", "entity-invalid-token", "receipt-missing-token", "sim-invalid-token"],
)
def test_missing_or_invalid_token_is_unauthorized(tool, arguments, caplog):
    caplog.set_level(logging.WARNING, logger=a04_query_service.__name__)
    result = getattr(a04_query_service, tool)(**arguments)
    _show("用例6 · " + tool + " Token 拦截", tool, arguments, result)
    print("审计日志:", [line for line in caplog.text.splitlines() if "[MCP][DENY]" in line])
    assert result["ok"] is False
    assert result["code"] == "UNAUTHORIZED"
    assert "[MCP][DENY]" in caplog.text


def test_unknown_entity_request_group_and_version(caplog):
    caplog.set_level(logging.WARNING, logger=a04_query_service.__name__)
    unknown_entity = a04_query_service.query_entity_state(
        RUN_ID, entity_id="UAV_99", token=TOKEN,
    )
    unknown_request = a04_query_service.query_request_receipt(
        RUN_ID, "request-does-not-exist", token=TOKEN,
    )
    unknown_group = a04_query_service.query_entity_state(
        RUN_ID, group_id="NO_SUCH_GROUP", token=TOKEN,
    )
    unknown_version = a04_query_service.query_entity_state(
        RUN_ID, entity_id="UAV_7", version="v99", token=TOKEN,
    )
    _show("用例4 · 未知实体 UAV_99", "query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_99", "token": TOKEN,
    }, unknown_entity)
    _show("用例4 · 未知请求号", "query_request_receipt", {
        "run_id": RUN_ID, "request_id": "request-does-not-exist", "token": TOKEN,
    }, unknown_request)
    _show("用例4 · 未知分组", "query_entity_state", {
        "run_id": RUN_ID, "group_id": "NO_SUCH_GROUP", "token": TOKEN,
    }, unknown_group)
    _show("用例4 · 未知版本 v99", "query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_7", "version": "v99", "token": TOKEN,
    }, unknown_version)

    for result in (unknown_entity, unknown_request, unknown_group, unknown_version):
        assert result["code"] == "UNKNOWN_ENTITY"
        assert result["data"] is None
        assert result["ok"] is False


def test_selector_validation():
    both = a04_query_service.query_entity_state(
        RUN_ID, entity_id="UAV_7", group_id="STRIKER", token=TOKEN,
    )
    neither = a04_query_service.query_entity_state(RUN_ID, token=TOKEN)
    _show("附加 · entity_id 和 group_id 同时传", "query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_7", "group_id": "STRIKER", "token": TOKEN,
    }, both)
    _show("附加 · entity_id 和 group_id 都不传", "query_entity_state", {
        "run_id": RUN_ID, "token": TOKEN,
    }, neither)
    assert both["code"] == "UNKNOWN_ENTITY"
    assert neither["code"] == "UNKNOWN_ENTITY"


def test_sim_status_offline_fixture():
    result = a04_query_service.sim_get_status(RUN_ID, TOKEN)
    _show("附加 · fixture sim_get_status(run_id)", "sim_get_status", {
        "run_id": RUN_ID, "token": TOKEN,
    }, result)
    assert result["ok"] is True
    assert result["code"] == "OK"
    assert result["sim_time_s"] == 450.0
    assert result["sim_rate"] == 4.0
    assert result["ended"] is False
    assert result["alive"] is False
    assert result["mission_id"] == "fixture-mission-a04"
    assert result["mission_phase"] == "executing"
    assert result["mission_active"] is True


def test_sim_status_fixture_default_when_no_live_adapter(monkeypatch):
    from adapters import adapter_manager

    monkeypatch.setattr(adapter_manager, "get_primary_adapter", lambda: None)
    result = a04_query_service.sim_get_status(token=TOKEN)
    _show("附加 · fixture 无 run_id 且无在线适配器", "sim_get_status", {
        "run_id": None, "token": TOKEN,
    }, result)
    assert result["ok"] is True
    assert result["sim_time_s"] == 450.0
    assert result["mission_id"] == "fixture-mission-a04"


def test_live_status_uses_state_and_adapter(monkeypatch):
    import app.state as state_module
    from adapters import adapter_manager

    snapshot = {"sim": {"sim_time_s": 123.4, "sim_rate": 4.0, "ended": False}}
    adapter = SimpleNamespace(
        sim_alive=lambda: True,
        mission=SimpleNamespace(mission_id="live-mission", phase="executing"),
    )
    monkeypatch.setattr(state_module, "state", SimpleNamespace(get_world_snapshot=lambda: snapshot))
    monkeypatch.setattr(adapter_manager, "get_primary_adapter", lambda: adapter)

    service = a04_query_service.A04QueryService(valid_tokens={TOKEN})
    result = service.sim_get_status(token=TOKEN)
    print("测试环境: 假在线 adapter + 假 state（adapter 不是 sim_get_status 的入参）")
    _show("附加 · 假在线 adapter 的 sim_get_status", "sim_get_status", {
        "run_id": None, "token": TOKEN,
    }, result)
    assert result["ok"] is True
    assert result["sim_time_s"] == 123.4
    assert result["sim_rate"] == 4.0
    assert result["ended"] is False
    assert result["alive"] is True
    assert result["mission_id"] == "live-mission"
    assert result["mission_phase"] == "executing"
    assert result["mission_active"] is True


def test_live_run_id_is_not_a_query_source():
    entity = a04_query_service.query_entity_state(
        "live", entity_id="UAV_7", token=TOKEN,
    )
    receipt = a04_query_service.query_request_receipt(
        "live", REQUEST_ID, token=TOKEN,
    )
    _show("附加 · run_id=live 实体查询", "query_entity_state", {
        "run_id": "live", "entity_id": "UAV_7", "token": TOKEN,
    }, entity)
    _show("附加 · run_id=live 回执查询", "query_request_receipt", {
        "run_id": "live", "request_id": REQUEST_ID, "token": TOKEN,
    }, receipt)
    assert entity["code"] == "UNKNOWN_ENTITY"
    assert receipt["code"] == "UNKNOWN_ENTITY"


def test_kernel_mcp_contract_parity():
    direct = a04_query_service.query_entity_state(
        RUN_ID, entity_id="UAV_7", version="v1", token=TOKEN,
    )
    via_mcp = mcp_server.query_entity_state(
        RUN_ID, entity_id="UAV_7", version="v1", token=TOKEN,
    )
    _show("架构 · 直接内核调用", "a04_query_service.query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_7", "version": "v1", "token": TOKEN,
    }, direct)
    _show("架构 · MCP 工具函数转发", "mcp_server.query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_7", "version": "v1", "token": TOKEN,
    }, via_mcp)
    assert direct == via_mcp
    assert direct["code"] == "OK"


def test_mcp_protocol_registers_a04_tools():
    import anyio
    from mcp.shared.memory import create_connected_server_and_client_session

    async def _run():
        async with create_connected_server_and_client_session(mcp_server.mcp._mcp_server) as client:
            listing = await client.list_tools()
            names = {tool.name for tool in listing.tools}
            print("\n" + "=" * 80)
            print("架构 · MCP 协议注册工具")
            print("已注册工具:", ", ".join(sorted(names)))
            assert {"query_entity_state", "query_request_receipt", "sim_get_status"} <= names
            call = await client.call_tool(
                "query_entity_state",
                {"run_id": RUN_ID, "entity_id": "UAV_7", "version": "v1", "token": TOKEN},
            )
            return call

    call = anyio.run(_run)
    assert not getattr(call, "isError", False)
    content = "\n".join(str(getattr(block, "text", "")) for block in call.content)
    print("\n" + "=" * 80)
    print("架构 · MCP 协议调用 query_entity_state")
    print("输入:", json.dumps({
        "run_id": RUN_ID, "entity_id": "UAV_7", "version": "v1", "token": TOKEN,
    }, ensure_ascii=False, indent=2))
    print("输出:", content)
    assert "UAV_7" in content and '"code": "OK"' in content


def test_batch_client_injects_a04_token_for_legacy_callers(monkeypatch):
    import importlib.util

    import anyio

    script = Path(__file__).resolve().parents[1] / "scripts" / "experiments" / "batch_runner_mcp.py"
    spec = importlib.util.spec_from_file_location("batch_runner_mcp_a04_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv("AEROWEAVER_A04_TOKEN", raising=False)
    monkeypatch.setenv("AEROWEAVER_A04_TOKENS", TOKEN)

    class Session:
        seen: dict | None = None

        async def call_tool(self, name, arguments):
            self.seen = {"name": name, "arguments": dict(arguments)}
            return SimpleNamespace(isError=False, structuredContent={"ok": True})

    session = Session()

    async def _run():
        return await module.call_tool(session, "sim_get_status")

    result = anyio.run(_run)
    print("\n" + "=" * 80)
    print("用例6 · batch_runner_mcp 自动补 token（假 session）")
    print("工具: batch_runner_mcp.call_tool")
    print("输入: sim_get_status（调用方未显式传 token）")
    print("实际发送参数:", json.dumps(session.seen, ensure_ascii=False, indent=2))
    print("输出:", json.dumps(result, ensure_ascii=False, indent=2))
    assert result == {"ok": True}
    assert session.seen == {"name": "sim_get_status", "arguments": {"token": TOKEN}}


def test_raw_active_manifest_refreshes_new_frames(tmp_path):
    raw = tmp_path / "live" / "raw"
    raw.mkdir(parents=True)
    manifest = {
        "run_id": "live-run",
        "mission_id": "live-mission",
        "status": "recording",
        "telemetry_frames": 1,
        "last_sim_time_s": 58.8,
        "files": {"files_closed": False, "telemetry_csv": "telemetry.csv", "events_jsonl": "events.jsonl"},
    }
    manifest_path = raw / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    header = (
        "record_seq,run_id,sim_time_s,frame_seq,sim_rate,platform_name,"
        "lat_deg,lon_deg,alt_m,speed_mps\n"
    )
    telemetry_path = raw / "telemetry.csv"
    telemetry_path.write_text(
        header
        + "1,live-run,58.8,0,4.0,B_TRK1,24.0,120.0,5000.0,200.0\n",
        encoding="utf-8",
    )
    (raw / "events.jsonl").write_text("", encoding="utf-8")
    service = a04_query_service.A04QueryService(raw_root=raw, valid_tokens={TOKEN})

    first = service.query_entity_state("live-run", entity_id="UAV_7", version="latest", token=TOKEN)
    _show("用例7 · raw 刷新前沿", "query_entity_state", {
        "run_id": "live-run", "entity_id": "UAV_7", "version": "latest", "token": TOKEN,
    }, first)
    assert first["code"] == "OK"
    assert first["sim_time_s"] == 58.8

    # 模拟活跃录制：文件追加新帧，manifest 更新计数与 closed 状态。
    with telemetry_path.open("a", encoding="utf-8") as handle:
        handle.write("2,live-run,450.0,1,4.0,B_TRK1,24.5,120.5,5001.0,190.0\n")
    manifest.update({
        "status": "closed",
        "telemetry_frames": 2,
        "last_sim_time_s": 450.0,
        "files": {"files_closed": True, "telemetry_csv": "telemetry.csv", "events_jsonl": "events.jsonl"},
    })
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    second = service.query_entity_state("live-run", entity_id="UAV_7", version="latest", token=TOKEN)
    _show("用例7 · raw 追加新帧后", "query_entity_state", {
        "run_id": "live-run", "entity_id": "UAV_7", "version": "latest", "token": TOKEN,
    }, second)
    assert second["code"] == "OK"
    assert second["sim_time_s"] == 450.0
    assert second["data"]["lat_deg"] == 24.5
    sim = service.sim_get_status("live-run", token=TOKEN)
    _show("用例7 · raw sim_get_status", "sim_get_status", {
        "run_id": "live-run", "token": TOKEN,
    }, sim)
    assert sim["sim_time_s"] == 450.0
    assert sim["ended"] is True


def test_raw_source_contract(tmp_path, monkeypatch):
    raw = tmp_path / "round_01" / "raw"
    raw.mkdir(parents=True)
    manifest = {
        "run_id": "raw-test-run",
        "mission_id": "raw-test-mission",
        "status": "closed",
        "telemetry_frames": 2,
        "last_sim_time_s": 450.0,
        "files": {
            "files_closed": True,
            "telemetry_csv": "telemetry.csv",
            "events_jsonl": "events.jsonl",
        },
    }
    (raw / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    header = (
        "record_seq,run_id,sim_time_s,frame_seq,sim_rate,platform_name,"
        "lat_deg,lon_deg,alt_m,speed_mps,heading_deg\n"
    )
    telemetry = [
        (10, 58.8, 0, "B_AR-UAV1", 24.0, 120.0, 500.0, 200.0),
        (11, 58.8, 0, "B_TRK1", 24.1, 120.1, 5001.0, 201.0),
        (12, 58.8, 0, "R_C01", 24.2, 120.2, 700.0, 0.0),
        (20, 450.0, 1, "B_AR-UAV1", 24.3, 120.3, 500.0, 195.0),
        (21, 450.0, 1, "B_TRK1", 24.4, 120.4, 5010.0, 190.0),
        (22, 450.0, 1, "R_C01", 24.5, 120.5, 700.0, 0.0),
    ]
    lines = [header]
    for record_seq, sim_time, frame_seq, platform, lat, lon, alt, speed in telemetry:
        lines.append(
            f"{record_seq},raw-test-run,{sim_time},{frame_seq},4.0,{platform},"
            f"{lat},{lon},{alt},{speed},90.0\n"
        )
    (raw / "telemetry.csv").write_text("".join(lines), encoding="utf-8")

    raw_events = [
        {"record_seq": 100, "schema": "aei.afsim.control_result.v1",
         "payload": {"command_id": "req-raw", "seq": 0, "status": "RECEIVED", "sim_time_s": 60.0, "reason": "command_received"}},
        {"record_seq": 101, "schema": "aei.afsim.control_result.v1",
         "payload": {"command_id": "req-raw", "seq": 1, "status": "APPLIED", "sim_time_s": 61.0, "reason": "temporary_route_applied"}},
        {"record_seq": 102, "schema": "aei.afsim.control_result.v1",
         "payload": {"command_id": "req-raw", "seq": 2, "status": "RECEIVED", "sim_time_s": 62.0, "reason": "command_received"}},
        {"record_seq": 103, "schema": "aei.afsim.control_result.v1",
         "payload": {"command_id": "req-raw", "seq": 3, "status": "LEASE_RENEWED", "sim_time_s": 63.0, "reason": "lease_renewed"}},
    ]
    (raw / "events.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in raw_events),
        encoding="utf-8",
    )
    (raw / "mission_state.jsonl").write_text(
        json.dumps({"type": "meta", "sim_rate": 4.0}) + "\n"
        + json.dumps({"type": "snapshot", "phase": "complete"}) + "\n",
        encoding="utf-8",
    )

    monkeypatch.delenv("AEROWEAVER_A04_FIXTURE", raising=False)
    monkeypatch.setenv("AEROWEAVER_A04_RAW_ROOT", str(raw))
    monkeypatch.setenv("AEROWEAVER_A04_TOKENS", TOKEN)

    v1 = a04_query_service.query_entity_state(
        "raw-test-run", entity_id="UAV_7", version="v1", token=TOKEN,
    )
    _show("用例7 · raw v1", "query_entity_state", {
        "run_id": "raw-test-run", "entity_id": "UAV_7", "version": "v1", "token": TOKEN,
    }, v1)
    latest = a04_query_service.query_entity_state(
        "raw-test-run", entity_id="UAV_7", version="latest", token=TOKEN,
    )
    _show("用例7 · raw latest", "query_entity_state", {
        "run_id": "raw-test-run", "entity_id": "UAV_7", "version": "latest", "token": TOKEN,
    }, latest)
    t_nearest = a04_query_service.query_entity_state(
        "raw-test-run", entity_id="UAV_7", version="t=58.8", token=TOKEN,
    )
    _show("用例7 · raw t=58.8", "query_entity_state", {
        "run_id": "raw-test-run", "entity_id": "UAV_7", "version": "t=58.8", "token": TOKEN,
    }, t_nearest)
    numeric_time = a04_query_service.query_entity_state(
        "raw-test-run", entity_id="UAV_7", version="450", token=TOKEN,
    )
    _show("用例7 · raw 450", "query_entity_state", {
        "run_id": "raw-test-run", "entity_id": "UAV_7", "version": "450", "token": TOKEN,
    }, numeric_time)
    group = a04_query_service.query_entity_state(
        "raw-test-run", group_id="AR_GROUP", version="v1", token=TOKEN,
    )
    _show("用例7 · raw AR_GROUP", "query_entity_state", {
        "run_id": "raw-test-run", "group_id": "AR_GROUP", "version": "v1", "token": TOKEN,
    }, group)
    receipt = a04_query_service.query_request_receipt("raw-test-run", "req-raw", token=TOKEN)
    sim = a04_query_service.sim_get_status("raw-test-run", token=TOKEN)
    _show("用例7 · raw 回执", "query_request_receipt", {
        "run_id": "raw-test-run", "request_id": "req-raw", "token": TOKEN,
    }, receipt)
    _show("用例7 · raw sim_get_status", "sim_get_status", {
        "run_id": "raw-test-run", "token": TOKEN,
    }, sim)

    assert v1["code"] == "OK"
    assert v1["sim_time_s"] == 58.8
    assert v1["data"]["lat_deg"] == 24.1
    assert latest["sim_time_s"] == 450.0
    assert latest["data"]["lat_deg"] == 24.4
    assert t_nearest["sim_time_s"] == 58.8
    assert numeric_time["code"] == "OK"
    assert numeric_time["sim_time_s"] == 450.0
    assert group["code"] == "OK"
    assert [item["entity_id"] for item in group["data"]] == ["UAV_2"]
    assert group["data"][0]["group_id"] == "AR_GROUP"
    assert receipt["status"] == "APPLIED"
    assert all(item["status"] != "LEASE_RENEWED" for item in receipt["history"])
    assert receipt["source_ref"] == {"file": "raw/events.jsonl", "record_seq": 101}
    assert sim["sim_time_s"] == 450.0
    assert sim["ended"] is True
    assert sim["alive"] is False
    assert sim["mission_phase"] == "complete"
    assert sim["mission_active"] is False

    # 查询工具即使在线适配器存在，当前 run 的 latest 也必须继续读 raw。
    from adapters import adapter_manager

    live_adapter = SimpleNamespace(
        sim_alive=lambda: True,
        mission=SimpleNamespace(mission_id="live-mission", phase="executing"),
        _recorder=SimpleNamespace(run_dir=str(tmp_path / "raw-test-run")),
    )
    monkeypatch.setattr(adapter_manager, "get_primary_adapter", lambda: live_adapter)

    current_latest = a04_query_service.query_entity_state(
        "raw-test-run", entity_id="UAV_7", version="latest", token=TOKEN,
    )
    _show("用例7 · 当前 run latest 仍读 raw", "query_entity_state", {
        "run_id": "raw-test-run", "entity_id": "UAV_7", "version": "latest", "token": TOKEN,
    }, current_latest)
    assert current_latest["code"] == "OK"
    assert current_latest["source_ref"] == {"file": "raw/telemetry.csv", "record_seq": 20}

    # sim_get_status 的 run_id 等于当前录制 run 时，走原有在线状态逻辑。
    current_status = a04_query_service.sim_get_status("raw-test-run", token=TOKEN)
    _show("用例7 · 当前 run 的 sim_get_status 走在线状态", "sim_get_status", {
        "run_id": "raw-test-run", "token": TOKEN,
    }, current_status)
    assert current_status["code"] == "OK"
    assert current_status["mission_id"] == "live-mission"
    assert current_status["mission_phase"] == "executing"
    assert current_status["alive"] is True

    # 不是当前录制 run 的 run_id，仍然读 raw，即使在线适配器存在。
    live_adapter._recorder = SimpleNamespace(run_dir=str(tmp_path / "other-run"))
    raw_status = a04_query_service.sim_get_status("raw-test-run", token=TOKEN)
    _show("用例7 · 非当前 run 的 sim_get_status 走 raw", "sim_get_status", {
        "run_id": "raw-test-run", "token": TOKEN,
    }, raw_status)
    assert raw_status["code"] == "OK"
    assert raw_status["mission_phase"] == "complete"

def test_raw_destroyed_red_group_from_killed_events(tmp_path, monkeypatch):
    raw = tmp_path / "round_01" / "raw"
    raw.mkdir(parents=True)
    manifest = {
        "run_id": "destroyed-run",
        "mission_id": "destroyed-mission",
        "status": "closed",
        "telemetry_frames": 2,
        "last_sim_time_s": 100.0,
        "files": {
            "files_closed": True,
            "telemetry_csv": "telemetry.csv",
            "events_jsonl": "events.jsonl",
        },
    }
    (raw / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    header = (
        "record_seq,run_id,sim_time_s,frame_seq,sim_rate,platform_name,"
        "lat_deg,lon_deg,alt_m,speed_mps\n"
    )
    rows = [
        (10, 50.0, 0, "R_S01", 24.2, 120.2, 700.0, 0.0),
        (11, 50.0, 0, "B_TRK1", 24.1, 120.1, 5001.0, 201.0),
        (20, 100.0, 1, "B_TRK1", 24.4, 120.4, 5010.0, 190.0),
    ]
    lines = [header]
    for record_seq, sim_time, frame_seq, platform, lat, lon, alt, speed in rows:
        lines.append(
            f"{record_seq},destroyed-run,{sim_time},{frame_seq},4.0,{platform},"
            f"{lat},{lon},{alt},{speed}\n"
        )
    (raw / "telemetry.csv").write_text("".join(lines), encoding="utf-8")
    events = [
        {
            "record_seq": 30,
            "schema": "aei.afsim.weapon_event.v1",
            "payload": {
                "event_type": "KILLED",
                "target_platform_name": "R_S01",
                "sim_time_s": 60.0,
            },
        },
        {
            "record_seq": 31,
            "schema": "aei.afsim.weapon_event.v1",
            "payload": {
                "event_type": "KILLED",
                "target_platform_name": "B_TRK1",
                "sim_time_s": 60.0,
            },
        },
    ]
    (raw / "events.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in events), encoding="utf-8"
    )

    monkeypatch.delenv("AEROWEAVER_A04_FIXTURE", raising=False)
    monkeypatch.setenv("AEROWEAVER_A04_RAW_ROOT", str(raw))
    monkeypatch.setenv("AEROWEAVER_A04_TOKENS", TOKEN)

    before = a04_query_service.query_entity_state(
        "destroyed-run", group_id="DESTROYED_RED", version="t=50", token=TOKEN,
    )
    _show("附加 · DESTROYED_RED t=50（KILLED 之前）", "query_entity_state", {
        "run_id": "destroyed-run", "group_id": "DESTROYED_RED", "version": "t=50", "token": TOKEN,
    }, before)
    after = a04_query_service.query_entity_state(
        "destroyed-run", group_id="DESTROYED_RED", version="t=100", token=TOKEN,
    )
    _show("附加 · DESTROYED_RED t=100（KILLED 之后）", "query_entity_state", {
        "run_id": "destroyed-run", "group_id": "DESTROYED_RED", "version": "t=100", "token": TOKEN,
    }, after)
    live_red = a04_query_service.query_entity_state(
        "destroyed-run", group_id="RED_IADS", version="t=100", token=TOKEN,
    )
    _show("附加 · RED_IADS t=100（不再包含已消失节点）", "query_entity_state", {
        "run_id": "destroyed-run", "group_id": "RED_IADS", "version": "t=100", "token": TOKEN,
    }, live_red)
    blue_before = a04_query_service.query_entity_state(
        "destroyed-run", group_id="DESTROYED_BLUE", version="t=50", token=TOKEN,
    )
    _show("附加 · DESTROYED_BLUE t=50（KILLED 之前）", "query_entity_state", {
        "run_id": "destroyed-run", "group_id": "DESTROYED_BLUE", "version": "t=50", "token": TOKEN,
    }, blue_before)
    blue_after = a04_query_service.query_entity_state(
        "destroyed-run", group_id="DESTROYED_BLUE", version="t=100", token=TOKEN,
    )
    _show("附加 · DESTROYED_BLUE t=100（KILLED 之后）", "query_entity_state", {
        "run_id": "destroyed-run", "group_id": "DESTROYED_BLUE", "version": "t=100", "token": TOKEN,
    }, blue_after)

    assert before["code"] == "EMPTY_RESULT" and before["data"] == []
    assert after["code"] == "OK"
    assert after["source_ref"] == {"file": "raw/telemetry.csv", "record_seq": 20}
    assert [item["entity_id"] for item in after["data"]] == ["R_S01"]
    item = after["data"][0]
    assert item["group_id"] == "DESTROYED_RED"
    assert item["lat_deg"] == 24.2
    assert item["destroyed_sim_time_s"] == 60.0
    assert item["destroyed_source_ref"] == {"file": "raw/events.jsonl", "record_seq": 30}
    # 蓝方 KILLED 不算红方毁伤；R_S01 已不在遥测帧，RED_IADS 不再包含它。
    assert live_red["code"] == "EMPTY_RESULT"

    # 蓝方 KILLED 进入 DESTROYED_BLUE；B_TRK1 在本帧仍有遥测。
    assert blue_before["code"] == "EMPTY_RESULT" and blue_before["data"] == []
    assert blue_after["code"] == "OK"
    assert [item["entity_id"] for item in blue_after["data"]] == ["UAV_7"]
    blue_item = blue_after["data"][0]
    assert blue_item["lat_deg"] == 24.4
    assert blue_item["destroyed_sim_time_s"] == 60.0
    assert blue_item["destroyed_source_ref"] == {
        "file": "raw/events.jsonl", "record_seq": 31,
    }


def test_raw_destroyed_groups_include_awimpact_and_active_groups_exclude_destroyed(tmp_path, monkeypatch):
    raw = tmp_path / "round_01" / "raw"
    raw.mkdir(parents=True)
    manifest = {
        "run_id": "awimpact-run",
        "mission_id": "awimpact-mission",
        "status": "closed",
        "telemetry_frames": 2,
        "last_sim_time_s": 100.0,
        "files": {
            "files_closed": True,
            "telemetry_csv": "telemetry.csv",
            "events_jsonl": "events.jsonl",
        },
    }
    (raw / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    header = (
        "record_seq,run_id,sim_time_s,frame_seq,sim_rate,platform_name,"
        "lat_deg,lon_deg,alt_m,speed_mps\n"
    )
    rows = [
        (10, 50.0, 0, "R_S01", 24.20, 120.20, 700.0, 0.0),
        (10, 50.0, 0, "R_S02", 24.30, 120.30, 800.0, 0.0),
        (10, 50.0, 0, "R_C01", 24.40, 120.40, 900.0, 0.0),
        (10, 50.0, 0, "B_AR-UAV1", 24.10, 120.10, 5000.0, 201.0),
        (10, 50.0, 0, "B_AR-UAV5", 24.50, 120.50, 5000.0, 201.0),
        (10, 50.0, 0, "B_ISR1", 24.00, 120.00, 10000.0, 200.0),
        (20, 100.0, 1, "R_C01", 24.41, 120.41, 900.0, 0.0),
        (20, 100.0, 1, "B_ISR1", 24.01, 120.01, 10000.0, 200.0),
    ]
    lines = [header]
    for record_seq, sim_time, frame_seq, platform, lat, lon, alt, speed in rows:
        lines.append(
            f"{record_seq},awimpact-run,{sim_time},{frame_seq},4.0,{platform},"
            f"{lat},{lon},{alt},{speed}\n"
        )
    (raw / "telemetry.csv").write_text("".join(lines), encoding="utf-8")
    events = [
        {
            "record_seq": 15,
            "schema": "aei.afsim.script_ack.v1",
            "payload": {
                "method": "AwImpact",
                "argument": "R_S01",
                "platform_name": "B_AR-UAV1",
                "status": "OK",
                "sim_time_s": 60.0,
            },
        },
        {
            "record_seq": 16,
            "schema": "aei.afsim.script_ack.v1",
            "payload": {
                "method": "AwImpact",
                "argument": "R_S02",
                "platform_name": "B_AR-UAV5",
                "status": "OK",
                "sim_time_s": 70.0,
            },
        },
        {
            "record_seq": 17,
            "schema": "aei.afsim.weapon_event.v1",
            "payload": {
                "event_type": "KILLED",
                "target_platform_name": "R_C01",
                "sim_time_s": 80.0,
            },
        },
    ]
    (raw / "events.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in events), encoding="utf-8"
    )

    monkeypatch.delenv("AEROWEAVER_A04_FIXTURE", raising=False)
    monkeypatch.setenv("AEROWEAVER_A04_RAW_ROOT", str(raw))
    monkeypatch.setenv("AEROWEAVER_A04_TOKENS", TOKEN)

    red_before = a04_query_service.query_entity_state(
        "awimpact-run", group_id="RED_IADS", version="t=50", token=TOKEN,
    )
    red_after = a04_query_service.query_entity_state(
        "awimpact-run", group_id="RED_IADS", version="t=100", token=TOKEN,
    )
    destroyed_red = a04_query_service.query_entity_state(
        "awimpact-run", group_id="DESTROYED_RED", version="t=100", token=TOKEN,
    )
    destroyed_blue = a04_query_service.query_entity_state(
        "awimpact-run", group_id="DESTROYED_BLUE", version="t=100", token=TOKEN,
    )
    ar_after = a04_query_service.query_entity_state(
        "awimpact-run", group_id="AR_GROUP", version="t=100", token=TOKEN,
    )
    isr_after = a04_query_service.query_entity_state(
        "awimpact-run", group_id="ISR_GROUP", version="t=100", token=TOKEN,
    )
    red_s02_before = a04_query_service.query_entity_state(
        "awimpact-run", entity_id="R_S02", version="t=50", token=TOKEN,
    )
    red_s02_after = a04_query_service.query_entity_state(
        "awimpact-run", entity_id="R_S02", version="t=100", token=TOKEN,
    )
    blue_uav2_after = a04_query_service.query_entity_state(
        "awimpact-run", entity_id="UAV_2", version="t=100", token=TOKEN,
    )

    _show("附加 · RED_IADS t=50", "query_entity_state", {
        "run_id": "awimpact-run", "group_id": "RED_IADS", "version": "t=50", "token": TOKEN,
    }, red_before)
    _show("附加 · RED_IADS t=100（已毁伤/已撞击后）", "query_entity_state", {
        "run_id": "awimpact-run", "group_id": "RED_IADS", "version": "t=100", "token": TOKEN,
    }, red_after)
    _show("附加 · DESTROYED_RED KILLED + AwImpact", "query_entity_state", {
        "run_id": "awimpact-run", "group_id": "DESTROYED_RED", "version": "t=100", "token": TOKEN,
    }, destroyed_red)
    _show("附加 · DESTROYED_BLUE 包含 AwImpact 执行者", "query_entity_state", {
        "run_id": "awimpact-run", "group_id": "DESTROYED_BLUE", "version": "t=100", "token": TOKEN,
    }, destroyed_blue)
    _show("附加 · AR_GROUP t=100（排除 AwImpact 执行者）", "query_entity_state", {
        "run_id": "awimpact-run", "group_id": "AR_GROUP", "version": "t=100", "token": TOKEN,
    }, ar_after)
    _show("附加 · ISR_GROUP t=100（存活组保留）", "query_entity_state", {
        "run_id": "awimpact-run", "group_id": "ISR_GROUP", "version": "t=100", "token": TOKEN,
    }, isr_after)
    _show("附加 · 单实体 R_S02 t=50（毁伤前）", "query_entity_state", {
        "run_id": "awimpact-run", "entity_id": "R_S02", "version": "t=50", "token": TOKEN,
    }, red_s02_before)
    _show("附加 · 单实体 R_S02 t=100（AwImpact 后应为空）", "query_entity_state", {
        "run_id": "awimpact-run", "entity_id": "R_S02", "version": "t=100", "token": TOKEN,
    }, red_s02_after)
    _show("附加 · 单实体 UAV_2 t=100（AwImpact 后应为空）", "query_entity_state", {
        "run_id": "awimpact-run", "entity_id": "UAV_2", "version": "t=100", "token": TOKEN,
    }, blue_uav2_after)

    assert red_before["code"] == "OK"
    assert {item["entity_id"] for item in red_before["data"]} == {"R_C01", "R_S01", "R_S02"}
    assert red_after["code"] == "EMPTY_RESULT" and red_after["data"] == []
    assert red_s02_before["code"] == "OK"
    assert red_s02_before["data"]["entity_id"] == "R_S02"
    assert red_s02_after["code"] == "EMPTY_RESULT" and red_s02_after["data"] == []
    assert blue_uav2_after["code"] == "EMPTY_RESULT" and blue_uav2_after["data"] == []

    assert destroyed_red["code"] == "OK"
    assert {item["entity_id"] for item in destroyed_red["data"]} == {
        "R_C01", "R_S01", "R_S02",
    }
    red_times = {item["entity_id"]: item["destroyed_sim_time_s"] for item in destroyed_red["data"]}
    assert red_times == {"R_C01": 80.0, "R_S01": 60.0, "R_S02": 70.0}

    assert destroyed_blue["code"] == "OK"
    assert {item["entity_id"] for item in destroyed_blue["data"]} == {"UAV_2", "UAV_6"}
    blue_times = {item["entity_id"]: item["destroyed_sim_time_s"] for item in destroyed_blue["data"]}
    assert blue_times == {"UAV_2": 60.0, "UAV_6": 70.0}

    assert ar_after["code"] == "EMPTY_RESULT" and ar_after["data"] == []
    assert isr_after["code"] == "OK"
    assert [item["entity_id"] for item in isr_after["data"]] == ["UAV_1"]


@pytest.mark.parametrize(
    ("tool", "arguments", "expected_code"),
    [
        ("query_entity_state", {
            "run_id": RUN_ID, "entity_id": "UAV_7", "version": "v1", "token": TOKEN,
        }, "OK"),
        ("query_entity_state", {
            "run_id": RUN_ID, "group_id": "RED_IADS", "version": "latest", "token": TOKEN,
        }, "OK"),
        ("query_entity_state", {
            "run_id": RUN_ID, "group_id": "DESTROYED_RED", "version": "v1", "token": TOKEN,
        }, "EMPTY_RESULT"),
        ("query_entity_state", {
            "run_id": RUN_ID, "entity_id": "UAV_2", "version": "v1", "token": TOKEN,
        }, "EMPTY_RESULT"),
        ("query_entity_state", {
            "run_id": RUN_ID, "entity_id": "UAV_99", "token": TOKEN,
        }, "UNKNOWN_ENTITY"),
        ("query_entity_state", {
            "run_id": RUN_ID, "entity_id": "UAV_7", "token": "",
        }, "UNAUTHORIZED"),
        ("query_request_receipt", {
            "run_id": RUN_ID, "request_id": REQUEST_ID,
            "include_heartbeat": False, "token": TOKEN,
        }, "OK"),
        ("query_request_receipt", {
            "run_id": RUN_ID, "request_id": "request-does-not-exist", "token": TOKEN,
        }, "UNKNOWN_ENTITY"),
        ("query_request_receipt", {
            "run_id": RUN_ID, "request_id": REQUEST_ID, "token": "",
        }, "UNAUTHORIZED"),
        ("sim_get_status", {
            "run_id": RUN_ID, "token": TOKEN,
        }, "OK"),
        ("sim_get_status", {
            "run_id": RUN_ID, "token": DENIED_TOKEN,
        }, "UNAUTHORIZED"),
    ],
    ids=[
        "entity-ok", "group-ok", "group-empty", "entity-destroyed", "entity-unknown", "entity-unauthorized",
        "receipt-ok", "receipt-unknown", "receipt-unauthorized",
        "status-ok", "status-unauthorized",
    ],
)
def test_kernel_mcp_four_state_parity(tool, arguments, expected_code):
    direct = getattr(a04_query_service, tool)(**arguments)
    via_mcp = getattr(mcp_server, tool)(**arguments)
    _show("架构 · 直接内核 / MCP 四态一致性 " + expected_code, tool, arguments, direct)
    print("MCP 工具入口输出一致:", direct == via_mcp)
    assert direct == via_mcp
    assert direct["code"] == expected_code


def test_fixture_destroyed_single_entity_is_empty():
    for entity_id in ("UAV_2", "UAV_5"):
        result = a04_query_service.query_entity_state(
            RUN_ID, entity_id=entity_id, version="v1", token=TOKEN,
        )
        _show("附加 · fixture 已毁伤单实体 " + entity_id, "query_entity_state", {
            "run_id": RUN_ID, "entity_id": entity_id, "version": "v1", "token": TOKEN,
        }, result)
        assert result["code"] == "EMPTY_RESULT"
        assert result["data"] == []
        assert "暂无存活记录" in result["message"]

    alive = a04_query_service.query_entity_state(
        RUN_ID, entity_id="UAV_3", version="v1", token=TOKEN,
    )
    _show("附加 · fixture 存活单实体 UAV_3", "query_entity_state", {
        "run_id": RUN_ID, "entity_id": "UAV_3", "version": "v1", "token": TOKEN,
    }, alive)
    assert alive["code"] == "OK"


def test_raw_awimpact_ack_marks_destroyed_without_disappearance(tmp_path, monkeypatch):
    raw = tmp_path / "round_01" / "raw"
    raw.mkdir(parents=True)
    manifest = {
        "run_id": "awimpact-abort-run",
        "mission_id": "awimpact-abort-mission",
        "status": "closed",
        "telemetry_frames": 2,
        "last_sim_time_s": 100.0,
        "files": {
            "files_closed": True,
            "telemetry_csv": "telemetry.csv",
            "events_jsonl": "events.jsonl",
        },
    }
    (raw / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    header = (
        "record_seq,run_id,sim_time_s,frame_seq,sim_rate,platform_name,"
        "lat_deg,lon_deg,alt_m,speed_mps\n"
    )
    rows = [
        (10, 50.0, 0, "B_AR-UAV1", 24.10, 120.10, 5000.0, 201.0),
        (10, 50.0, 0, "R_S01", 24.20, 120.20, 700.0, 0.0),
        (10, 50.0, 0, "B_ISR1", 24.00, 120.00, 10000.0, 200.0),
        (20, 100.0, 1, "B_AR-UAV1", 24.11, 120.11, 5000.0, 201.0),
        (20, 100.0, 1, "R_S01", 24.21, 120.21, 700.0, 0.0),
        (20, 100.0, 1, "B_ISR1", 24.01, 120.01, 10000.0, 200.0),
    ]
    lines = [header]
    for record_seq, sim_time, frame_seq, platform, lat, lon, alt, speed in rows:
        lines.append(
            f"{record_seq},awimpact-abort-run,{sim_time},{frame_seq},4.0,{platform},"
            f"{lat},{lon},{alt},{speed}\n"
        )
    (raw / "telemetry.csv").write_text("".join(lines), encoding="utf-8")
    events = [
        {
            "record_seq": 15,
            "schema": "aei.afsim.script_ack.v1",
            "payload": {
                "method": "AwImpact",
                "argument": "R_S01",
                "platform_name": "B_AR-UAV1",
                "status": "OK",
                "reason": "script_scheduled",
                "sim_time_s": 60.0,
            },
        },
    ]
    (raw / "events.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in events), encoding="utf-8"
    )

    monkeypatch.delenv("AEROWEAVER_A04_FIXTURE", raising=False)
    monkeypatch.setenv("AEROWEAVER_A04_RAW_ROOT", str(raw))
    monkeypatch.setenv("AEROWEAVER_A04_TOKENS", TOKEN)

    destroyed_red = a04_query_service.query_entity_state(
        "awimpact-abort-run", group_id="DESTROYED_RED", version="t=100", token=TOKEN,
    )
    destroyed_blue = a04_query_service.query_entity_state(
        "awimpact-abort-run", group_id="DESTROYED_BLUE", version="t=100", token=TOKEN,
    )
    red_iads = a04_query_service.query_entity_state(
        "awimpact-abort-run", group_id="RED_IADS", version="t=100", token=TOKEN,
    )

    _show("附加 · AwImpact ack 但双平台仍在：DESTROYED_RED", "query_entity_state", {
        "run_id": "awimpact-abort-run", "group_id": "DESTROYED_RED",
        "version": "t=100", "token": TOKEN,
    }, destroyed_red)
    _show("附加 · AwImpact ack 但双平台仍在：DESTROYED_BLUE", "query_entity_state", {
        "run_id": "awimpact-abort-run", "group_id": "DESTROYED_BLUE",
        "version": "t=100", "token": TOKEN,
    }, destroyed_blue)
    _show("附加 · AwImpact ack 但双平台仍在：RED_IADS", "query_entity_state", {
        "run_id": "awimpact-abort-run", "group_id": "RED_IADS",
        "version": "t=100", "token": TOKEN,
    }, red_iads)

    assert [item["entity_id"] for item in destroyed_red["data"]] == ["R_S01"]
    assert [item["entity_id"] for item in destroyed_blue["data"]] == ["UAV_2"]
    assert red_iads["code"] == "EMPTY_RESULT" and red_iads["data"] == []


def test_raw_awimpact_ack_marks_both_sides_regardless_of_telemetry(tmp_path, monkeypatch):
    raw = tmp_path / "round_01" / "raw"
    raw.mkdir(parents=True)
    manifest = {
        "run_id": "awimpact-actor-only-run",
        "mission_id": "awimpact-actor-only-mission",
        "status": "closed",
        "telemetry_frames": 2,
        "last_sim_time_s": 100.0,
        "files": {
            "files_closed": True,
            "telemetry_csv": "telemetry.csv",
            "events_jsonl": "events.jsonl",
        },
    }
    (raw / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    header = (
        "record_seq,run_id,sim_time_s,frame_seq,sim_rate,platform_name,"
        "lat_deg,lon_deg,alt_m,speed_mps\n"
    )
    rows = [
        (10, 50.0, 0, "B_AR-UAV1", 24.10, 120.10, 5000.0, 201.0),
        (10, 50.0, 0, "R_S01", 24.20, 120.20, 700.0, 0.0),
        (10, 50.0, 0, "B_ISR1", 24.00, 120.00, 10000.0, 200.0),
        (20, 100.0, 1, "R_S01", 24.21, 120.21, 700.0, 0.0),
        (20, 100.0, 1, "B_ISR1", 24.01, 120.01, 10000.0, 200.0),
    ]
    lines = [header]
    for record_seq, sim_time, frame_seq, platform, lat, lon, alt, speed in rows:
        lines.append(
            f"{record_seq},awimpact-actor-only-run,{sim_time},{frame_seq},4.0,{platform},"
            f"{lat},{lon},{alt},{speed}\n"
        )
    (raw / "telemetry.csv").write_text("".join(lines), encoding="utf-8")
    events = [
        {
            "record_seq": 15,
            "schema": "aei.afsim.script_ack.v1",
            "payload": {
                "method": "AwImpact",
                "argument": "R_S01",
                "platform_name": "B_AR-UAV1",
                "status": "OK",
                "reason": "script_scheduled",
                "sim_time_s": 60.0,
            },
        },
    ]
    (raw / "events.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in events), encoding="utf-8"
    )

    monkeypatch.delenv("AEROWEAVER_A04_FIXTURE", raising=False)
    monkeypatch.setenv("AEROWEAVER_A04_RAW_ROOT", str(raw))
    monkeypatch.setenv("AEROWEAVER_A04_TOKENS", TOKEN)

    destroyed_red = a04_query_service.query_entity_state(
        "awimpact-actor-only-run", group_id="DESTROYED_RED", version="t=100", token=TOKEN,
    )
    destroyed_blue = a04_query_service.query_entity_state(
        "awimpact-actor-only-run", group_id="DESTROYED_BLUE", version="t=100", token=TOKEN,
    )
    red_iads = a04_query_service.query_entity_state(
        "awimpact-actor-only-run", group_id="RED_IADS", version="t=100", token=TOKEN,
    )

    _show("附加 · actor 消失但 target 存活：DESTROYED_RED", "query_entity_state", {
        "run_id": "awimpact-actor-only-run", "group_id": "DESTROYED_RED",
        "version": "t=100", "token": TOKEN,
    }, destroyed_red)
    _show("附加 · actor 消失但 target 存活：DESTROYED_BLUE", "query_entity_state", {
        "run_id": "awimpact-actor-only-run", "group_id": "DESTROYED_BLUE",
        "version": "t=100", "token": TOKEN,
    }, destroyed_blue)
    _show("附加 · actor 消失但 target 存活：RED_IADS", "query_entity_state", {
        "run_id": "awimpact-actor-only-run", "group_id": "RED_IADS",
        "version": "t=100", "token": TOKEN,
    }, red_iads)

    assert [item["entity_id"] for item in destroyed_red["data"]] == ["R_S01"]
    assert [item["entity_id"] for item in destroyed_blue["data"]] == ["UAV_2"]
    assert red_iads["code"] == "EMPTY_RESULT" and red_iads["data"] == []


def test_raw_awimpact_uses_record_seq_when_sim_time_inverted(tmp_path, monkeypatch):
    raw = tmp_path / "round_01" / "raw"
    raw.mkdir(parents=True)
    manifest = {
        "run_id": "awimpact-record-order-run",
        "mission_id": "awimpact-record-order-mission",
        "status": "closed",
        "telemetry_frames": 2,
        "last_sim_time_s": 55.0,
        "files": {
            "files_closed": True,
            "telemetry_csv": "telemetry.csv",
            "events_jsonl": "events.jsonl",
        },
    }
    (raw / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    header = (
        "record_seq,run_id,sim_time_s,frame_seq,sim_rate,platform_name,"
        "lat_deg,lon_deg,alt_m,speed_mps\n"
    )
    rows = [
        (10, 50.0, 0, "B_AR-UAV1", 24.10, 120.10, 5000.0, 201.0),
        (10, 50.0, 0, "R_S01", 24.20, 120.20, 700.0, 0.0),
        (10, 50.0, 0, "B_ISR1", 24.00, 120.00, 10000.0, 200.0),
        (20, 55.0, 1, "B_ISR1", 24.01, 120.01, 10000.0, 200.0),
    ]
    lines = [header]
    for record_seq, sim_time, frame_seq, platform, lat, lon, alt, speed in rows:
        lines.append(
            f"{record_seq},awimpact-record-order-run,{sim_time},{frame_seq},4.0,{platform},"
            f"{lat},{lon},{alt},{speed}\n"
        )
    (raw / "telemetry.csv").write_text("".join(lines), encoding="utf-8")
    events = [
        {
            "record_seq": 15,
            "schema": "aei.afsim.script_ack.v1",
            "payload": {
                "method": "AwImpact",
                "argument": "R_S01",
                "platform_name": "B_AR-UAV1",
                "status": "OK",
                "reason": "script_scheduled",
                "sim_time_s": 60.0,
            },
        },
    ]
    (raw / "events.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in events), encoding="utf-8"
    )

    monkeypatch.delenv("AEROWEAVER_A04_FIXTURE", raising=False)
    monkeypatch.setenv("AEROWEAVER_A04_RAW_ROOT", str(raw))
    monkeypatch.setenv("AEROWEAVER_A04_TOKENS", TOKEN)

    destroyed_red = a04_query_service.query_entity_state(
        "awimpact-record-order-run", group_id="DESTROYED_RED", version="latest", token=TOKEN,
    )
    destroyed_blue = a04_query_service.query_entity_state(
        "awimpact-record-order-run", group_id="DESTROYED_BLUE", version="latest", token=TOKEN,
    )
    red_iads = a04_query_service.query_entity_state(
        "awimpact-record-order-run", group_id="RED_IADS", version="latest", token=TOKEN,
    )

    _show("附加 · Ack sim_time 晚于消失帧：DESTROYED_RED", "query_entity_state", {
        "run_id": "awimpact-record-order-run", "group_id": "DESTROYED_RED",
        "version": "latest", "token": TOKEN,
    }, destroyed_red)
    _show("附加 · Ack sim_time 晚于消失帧：DESTROYED_BLUE", "query_entity_state", {
        "run_id": "awimpact-record-order-run", "group_id": "DESTROYED_BLUE",
        "version": "latest", "token": TOKEN,
    }, destroyed_blue)
    _show("附加 · Ack sim_time 晚于消失帧：RED_IADS", "query_entity_state", {
        "run_id": "awimpact-record-order-run", "group_id": "RED_IADS",
        "version": "latest", "token": TOKEN,
    }, red_iads)

    assert [item["entity_id"] for item in destroyed_red["data"]] == ["R_S01"]
    assert [item["entity_id"] for item in destroyed_blue["data"]] == ["UAV_2"]
    assert red_iads["code"] == "EMPTY_RESULT"


def test_raw_awimpact_event_after_latest_frame_is_not_included(tmp_path, monkeypatch):
    raw = tmp_path / "round_01" / "raw"
    raw.mkdir(parents=True)
    manifest = {
        "run_id": "awimpact-no-after-run",
        "mission_id": "awimpact-no-after-mission",
        "status": "recording",
        "telemetry_frames": 1,
        "last_sim_time_s": 50.0,
        "files": {
            "files_closed": False,
            "telemetry_csv": "telemetry.csv",
            "events_jsonl": "events.jsonl",
        },
    }
    (raw / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    header = (
        "record_seq,run_id,sim_time_s,frame_seq,sim_rate,platform_name,"
        "lat_deg,lon_deg,alt_m,speed_mps\n"
    )
    rows = [
        (10, 50.0, 0, "B_AR-UAV1", 24.10, 120.10, 5000.0, 201.0),
        (10, 50.0, 0, "R_S01", 24.20, 120.20, 700.0, 0.0),
        (10, 50.0, 0, "B_ISR1", 24.00, 120.00, 10000.0, 200.0),
    ]
    lines = [header]
    for record_seq, sim_time, frame_seq, platform, lat, lon, alt, speed in rows:
        lines.append(
            f"{record_seq},awimpact-no-after-run,{sim_time},{frame_seq},4.0,{platform},"
            f"{lat},{lon},{alt},{speed}\n"
        )
    (raw / "telemetry.csv").write_text("".join(lines), encoding="utf-8")
    events = [
        {
            "record_seq": 15,
            "schema": "aei.afsim.script_ack.v1",
            "payload": {
                "method": "AwImpact",
                "argument": "R_S01",
                "platform_name": "B_AR-UAV1",
                "status": "OK",
                "reason": "script_scheduled",
                "sim_time_s": 60.0,
            },
        },
    ]
    (raw / "events.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in events), encoding="utf-8"
    )

    monkeypatch.delenv("AEROWEAVER_A04_FIXTURE", raising=False)
    monkeypatch.setenv("AEROWEAVER_A04_RAW_ROOT", str(raw))
    monkeypatch.setenv("AEROWEAVER_A04_TOKENS", TOKEN)

    destroyed_red = a04_query_service.query_entity_state(
        "awimpact-no-after-run", group_id="DESTROYED_RED", version="latest", token=TOKEN,
    )
    red_iads = a04_query_service.query_entity_state(
        "awimpact-no-after-run", group_id="RED_IADS", version="latest", token=TOKEN,
    )

    _show("附加 · latest 还没有 after 帧：DESTROYED_RED", "query_entity_state", {
        "run_id": "awimpact-no-after-run", "group_id": "DESTROYED_RED",
        "version": "latest", "token": TOKEN,
    }, destroyed_red)
    _show("附加 · latest 还没有 after 帧：RED_IADS", "query_entity_state", {
        "run_id": "awimpact-no-after-run", "group_id": "RED_IADS",
        "version": "latest", "token": TOKEN,
    }, red_iads)

    assert destroyed_red["code"] == "EMPTY_RESULT" and destroyed_red["data"] == []
    assert [item["entity_id"] for item in red_iads["data"]] == ["R_S01"]
