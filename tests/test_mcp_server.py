"""指挥侧 MCP 工具组契约测试（app/mcp_server.py，第一批 commander_* 8 工具）。

约定：指令工具薄封装既有入口（task_runner / sead.runtime），测试全部用 monkeypatch
验证"调用了谁、参数是什么"；只读工具验证返回结构。协议冒烟经 SDK 内存客户端确认
工具清单与端到端调用。"""

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import mcp_server
from sead.mission import SeadMission


def _fake_state(snapshot=None):
    return SimpleNamespace(get_world_snapshot=lambda: snapshot if snapshot is not None else {})


class McpCommanderToolsTests(unittest.TestCase):
    def setUp(self):
        self.mission = SeadMission()
        self.mission.reset("test-mcp")

    # ── 只读工具 ─────────────────────────────────────────────────────────────
    def test_get_situation_returns_world_snapshot(self):
        snapshot = {"robots": {"UAV_1": {"position": [1.0, 2.0, -8.0]}}, "targets": [],
                    "engagements": [], "sim": {}}
        with patch("app.state.state", _fake_state(snapshot)):
            result = mcp_server.commander_get_situation()
        self.assertTrue(result["ok"])
        self.assertEqual(result["world"]["robots"]["UAV_1"]["position"], [1.0, 2.0, -8.0])

    def test_get_mission_state_without_blackboard_is_honest(self):
        with patch("adapters.adapter_manager.get_primary_adapter", return_value=SimpleNamespace()):
            result = mcp_server.commander_get_mission_state()
        self.assertFalse(result["ok"])
        self.assertIn("AFSIM", result["error"])

    def test_get_mission_state_shape_and_pending_plan(self):
        import sead.runtime as rt
        self.mission.grant_clearance("清场")
        self.mission.mark_destroyed("R_S01", by="UAV_2", sim_time=20.0)
        pending = {"result": {"operator_report": "战报文本", "description": "DEAD 任务"},
                   "message": "启动 DEAD", "display_message": "启动 DEAD", "sid": ""}
        adapter = SimpleNamespace(mission=self.mission)
        with patch("adapters.adapter_manager.get_primary_adapter", return_value=adapter), \
                patch.object(rt, "_PENDING_PLAN", pending):
            result = mcp_server.commander_get_mission_state()
        self.assertTrue(result["ok"])
        self.assertTrue(result["summary"]["clearance"])
        self.assertIn("R_S01", result["facts"])
        self.assertEqual(result["pending_plan"]["operator_report"], "战报文本")

    def test_pending_plan_snapshot_empty_slot(self):
        import sead.runtime as rt
        with patch.object(rt, "_PENDING_PLAN", None):
            self.assertIsNone(rt.pending_plan_snapshot())

    def test_get_agent_context_filters_robot(self):
        data = {"UAV_1": {"kind": "isr"}, "UAV_2": {"kind": "arm"}}
        with patch("sead.agent_ctx.all_snapshots", return_value=data):
            everything = mcp_server.commander_get_agent_context()
            only_one = mcp_server.commander_get_agent_context("uav-2")   # 显示写法也接受
        self.assertTrue(everything["ok"])
        self.assertEqual(set(everything["agents"]), {"UAV_1", "UAV_2"})
        self.assertEqual(set(only_one["agents"]), {"UAV_2"})

    def test_get_events_filters_kind_and_limits(self):
        self.mission.log("指挥官下达清场指令：清场", kind="order")
        self.mission.log("R_S01（SAM 阵地 1）确认摧毁", kind="bda")
        adapter = SimpleNamespace(mission=self.mission)
        with patch("adapters.adapter_manager.get_primary_adapter", return_value=adapter):
            everything = mcp_server.commander_get_events(limit=10)
            only_orders = mcp_server.commander_get_events(limit=10, kind="order")
        self.assertTrue(everything["ok"])
        self.assertEqual(len(everything["events"]), 2)
        self.assertTrue(all(e["kind"] == "order" for e in only_orders["events"]))

    # ── 指令工具（枚举 + 薄封装既有入口）─────────────────────────────────────
    def test_issue_order_maps_enum_to_canonical_word(self):
        with patch("app.services.task_runner._run_commander_input") as run:
            result = mcp_server.commander_issue_order("clearance")   # 大小写不敏感
        run.assert_called_once()
        self.assertEqual(run.call_args[0][0], "清场")
        self.assertEqual(run.call_args[0][2], "auto")
        self.assertTrue(result["ok"])

    def test_issue_order_rejects_unknown_enum(self):
        with patch("app.services.task_runner._run_commander_input") as run:
            result = mcp_server.commander_issue_order("NUKE")
        self.assertFalse(result["ok"])
        run.assert_not_called()

    def test_confirm_mission_delegates_to_sead_pending(self):
        with patch("app.services.task_runner.confirm_sead_pending") as confirm:
            result = mcp_server.commander_confirm_mission(True)
        confirm.assert_called_once_with(True, sid="", plan_id="")
        self.assertTrue(result["ok"])

    def test_issue_mission_runs_commander_path_in_background(self):
        done = threading.Event()

        def fake_input(message, display_message, mode, sid, task_area=None):
            self.assertEqual(message, "打击全部红方节点")
            self.assertEqual(mode, "auto")
            done.set()

        with patch("app.services.task_runner._run_commander_input", side_effect=fake_input):
            result = mcp_server.commander_issue_mission("打击全部红方节点")
        self.assertTrue(result["ok"])
        self.assertTrue(result["accepted"])
        self.assertTrue(done.wait(2.0), "任务分解线程未执行")

    def test_issue_mission_rejects_empty_message(self):
        result = mcp_server.commander_issue_mission("  ")
        self.assertFalse(result["ok"])

    def test_recall_robot_normalizes_and_delegates(self):
        with patch("sead.runtime.run_agent_input") as run_agent:
            result = mcp_server.commander_recall_robot("UAV-7")
        run_agent.assert_called_once_with("UAV_7", "返航", "返航", "")
        self.assertTrue(result["ok"])

    def test_recall_robot_rejects_unknown_id(self):
        with patch("sead.runtime.run_agent_input") as run_agent:
            result = mcp_server.commander_recall_robot("UAV_99")
        self.assertFalse(result["ok"])
        run_agent.assert_not_called()


class McpProtocolSmokeTests(unittest.TestCase):
    """协议冒烟：经 SDK 内存客户端 list_tools + 端到端 call_tool。"""

    def test_protocol_lists_commander_tools_and_calls_read_tool(self):
        import anyio
        from mcp.shared.memory import create_connected_server_and_client_session

        async def _run():
            async with create_connected_server_and_client_session(mcp_server.mcp._mcp_server) as client:
                listing = await client.list_tools()
                names = {tool.name for tool in listing.tools}
                expected = {
                    "commander_get_situation", "commander_get_mission_state",
                    "commander_get_agent_context", "commander_get_events",
                    "commander_issue_mission", "commander_confirm_mission",
                    "commander_issue_order", "commander_recall_robot",
                }
                if not expected <= names:
                    raise AssertionError(f"tools missing: {expected - names}")
                call = await client.call_tool("commander_get_situation", {})
                return call

        with patch("app.state.state", _fake_state({"robots": {}, "targets": []})):
            call = anyio.run(_run)
        self.assertFalse(getattr(call, "isError", False))
        self.assertTrue(any("commander_get_situation" in str(block) or "ok" in str(block)
                            for block in call.content))


if __name__ == "__main__":
    unittest.main()
