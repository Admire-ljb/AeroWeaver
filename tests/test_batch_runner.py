# -*- coding: utf-8 -*-
"""batch_runner 的端到端契约测试（FastMCP 内存假后台，不依赖 AFSIM / 后端）。

覆盖：
  * 1 轮产出 raw/ 原料与批次 rounds.csv / summary.json；
  * mission_state.jsonl 的 meta + 逐拍快照；
  * 事件按 kind 分别取（7 类逐一调用，绝不一次拉全量）；
  * 熔断 / 退出码 / 轮间仿真门 / 录制对齐。

跑法（验收两条命令之一）：
    python -m pytest tests/test_batch_runner.py -q --no-header
    python tests/test_batch_runner.py --demo <输出目录>
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "experiments"))

import batch_runner_mcp   # noqa: E402
import alignment          # noqa: E402
import batch_runner       # noqa: E402

NODES = ["R_S01", "R_CP1"]
MISSION_ID = "mission-fake-1"
REQUEST_TEXT = "UAV_7（B-2）请求清场许可：等待指挥官下达“清场”指令（存活红方节点 2 个）"
SIM_BASE = 100.0
TOTAL_STEPS = 5

TARGET_PLAN = {"UAV_2": "R_S01", "UAV_5": "R_S12", "UAV_7": "R_CP1"}


def make_fake_mcp(*, with_events=True, plan_never_ready=False, sim_ends_after_mission=True,
                  agent_ctx_replans=True, wall_anchors=False, pending_after=2,
                  terminal_phase="complete"):
    """假指挥后台：只实现 /mcp 契约（状态机足够驱动 batch_runner 的整轮链路）。

    状态机（每次 commander_get_mission_state 推进一步）：
      1 R_S01 认领（AR） → 2 撞击 → 3 R_S01 摧毁 + R_CP1 认领（战斗机）
      → 4 R_CP1 发射 + 请求清场 → 5 R_CP1 摧毁（全毁）
    """
    fake = FastMCP("fake-aeroweaver")
    state = {
        "ticks": 0, "step": 0, "confirmed": False, "clearance": False,
        "orders": [], "issued": [], "confirm_calls": [], "event_kinds": [],
        "events": [], "seq": 0, "wall0": time.time(),
    }

    def emit(step: int, kind: str, **fields) -> dict:
        state["seq"] += 1
        event = {
            "kind": kind,
            "text": fields.pop("text", ""),
            "wall": round(state["wall0"] + state["seq"] * 0.1, 3),
            "sim_time_s": round(SIM_BASE + step * 10, 1),
        }
        event.update(fields)
        if with_events:
            state["events"].append(event)
        return event

    def destroyed() -> list[str]:
        dead: list[str] = []
        if state["step"] >= 3:
            dead.append("R_S01")
        if state["step"] >= TOTAL_STEPS:
            dead.append("R_CP1")
        return dead

    def done() -> bool:
        return state["step"] >= TOTAL_STEPS

    def phase() -> str:
        if not state["confirmed"]:
            return "idle"
        return terminal_phase if done() else "executing"

    def summary() -> dict:
        if not state["confirmed"]:
            return {}
        dead = destroyed()
        payload = {
            "mission_id": MISSION_ID,
            "phase": phase(),
            "clearance": state["clearance"],
            "radar_clear": "R_S01" in dead,
            "nodes_total": len(NODES),
            "nodes_destroyed": dead,
            "nodes_alive": [node for node in NODES if node not in dead],
            "node_destroyed_by": {node: ("UAV_2" if node == "R_S01" else "UAV_7")
                                  for node in dead},
            "commander_source": "deterministic_fallback",
            "plan_source": {"UAV_2": "llm", "UAV_7": "default"},
            "preplan": {"UAV_2": "R_S01"},
            "preplan_fallback": {"UAV_7": "R_CP1"},
            "marked_nodes": {"R_S01": {"first_marked_sim": 130.0, "source": "B_ISR1/geo"}},
        }
        if wall_anchors:
            # 智能体 A 后端自报的指挥侧锚点（summary 字段，只有 wall 无 sim）。
            payload.update({
                "mission_issued_wall": state["wall0"],
                "pending_ready_wall": state["wall0"] + 18.5,
                "mission_started_wall": state["wall0"] + 19.5,
            })
        return payload

    def engagements() -> list[dict]:
        if not state["confirmed"]:
            return []
        step = state["step"]
        if step == 1:
            return [{"robot": "UAV_2", "target": "R_S01", "role": "arm", "phase": "claimed"}]
        if step == 2:
            return [{"robot": "UAV_2", "target": "R_S01", "role": "arm", "phase": "impacting"}]
        if step == 3:
            return [{"robot": "UAV_7", "target": "R_CP1", "role": "striker", "phase": "claimed"}]
        if step == 4:
            return [{"robot": "UAV_7", "target": "R_CP1", "role": "striker", "phase": "striking"}]
        return []

    def advance() -> None:
        if state["step"] >= TOTAL_STEPS:
            return
        state["step"] += 1
        step = state["step"]
        if step == 1:
            emit(step, "engagement", action="claim", node="R_S01", robot="UAV_2",
                 text="UAV_2 认领 R_S01")
        elif step == 2:
            emit(step, "engagement", action="impact", node="R_S01", robot="UAV_2",
                 text="UAV_2 开始撞击 R_S01")
        elif step == 3:
            emit(step, "bda", action="destroy", node="R_S01", robot="UAV_2", reason="destroyed",
                 text="R_S01 被 UAV_2 摧毁")
            emit(step, "engagement", action="claim", node="R_CP1", robot="UAV_7",
                 text="UAV_7 认领 R_CP1")
        elif step == 4:
            emit(step, "engagement", action="shot", node="R_CP1", robot="UAV_7",
                 text="UAV_7 对 R_CP1 发射")
            emit(step, "request", action="clearance_request", robot="UAV_7", text=REQUEST_TEXT)
        elif step == TOTAL_STEPS:
            emit(step, "bda", action="destroy", node="R_CP1", robot="UAV_7", reason="destroyed",
                 text="R_CP1 被 UAV_7 摧毁")

    @fake.tool()
    def commander_issue_mission(message: str) -> dict:
        state["issued"].append(message)
        return {"ok": True, "accepted": True}

    @fake.tool()
    def commander_confirm_mission(approved: bool) -> dict:
        state["confirm_calls"].append(bool(approved))
        if not approved:
            # 轮首清槽：槽清空、进度归零，模拟后端 pending 单槽语义。
            state["confirmed"] = False
            state["step"] = 0
            state["ticks"] = 0
            return {"ok": True, "approved": False}
        state["confirmed"] = True
        state["step"] = 0
        emit(0, "plan", action="seed_applied", node="R_S01", robot="UAV_2",
             text="〔目标预案〕UAV_2 初始认领 R_S01")
        emit(0, "plan", action="seed_skipped", node="R_S12", robot="UAV_5", reason="node_dead",
             text="UAV_5 预案目标 R_S12 已毁，跳过")
        emit(0, "plan", action="seed_fallback", node="R_CP1", robot="UAV_7", reason="timeout",
             text="UAV_7 预案目标 R_CP1 超时未标记，回退")
        emit(0, "sensor", action="isr_mark", node="R_S01", robot="UAV_1",
             text="UAV_1 标记 R_S01")
        emit(0, "replan", robot="UAV_2", reason="target_marked",
             text="UAV_2 重规划：目标已标记")
        emit(0, "replan", robot="UAV_2", reason="wave_switch",
             text="UAV_2 重规划：换波次")
        return {"ok": True, "approved": True}

    @fake.tool()
    def commander_get_mission_state() -> dict:
        state["ticks"] += 1
        if not state["confirmed"]:
            if plan_never_ready:
                return {"ok": True, "summary": {}, "facts": "", "pending_plan": None}
            if state["ticks"] > pending_after:
                return {"ok": True, "summary": {}, "facts": "",
                        "pending_plan": {"operator_report": "战报", "description": "DEAD",
                                         "message": "打击全部红方节点",
                                         "target_plan": dict(TARGET_PLAN)}}
            return {"ok": True, "summary": {}, "facts": "", "pending_plan": None}
        advance()
        return {"ok": True, "summary": summary(), "facts": "", "pending_plan": None}

    @fake.tool()
    def commander_get_situation() -> dict:
        return {"ok": True, "world": {
            "robots": {"UAV_1": {"alive": True}, "UAV_2": {"alive": True},
                       "UAV_5": {"alive": True}, "UAV_7": {"alive": True}},
            "targets": [], "engagements": engagements(), "sim": {},
        }}

    @fake.tool()
    def commander_get_agent_context(robot_id: str | None = None) -> dict:
        base = state["wall0"]
        uav2_exec = {"skill": "sead_strike", "status": "done", "duration_s": 41.5,
                     "started_at": base + 2.0, "ended_at": base + 43.5}
        uav7_exec = {"skill": "sead_decoy_strike", "status": "done", "duration_s": 30.0,
                     "started_at": base + 3.0, "ended_at": base + 33.0}
        if agent_ctx_replans:
            uav2_exec["replans"] = 2
            uav7_exec["replans"] = 1
        agents = {
            "UAV_1": {"kind": "isr", "task": "前沿侦察标记", "plan_source": "llm",
                      "selected_at": base + 1.0,
                      "execution": {"skill": "sead_recon_patrol", "status": "done",
                                    "duration_s": 12.5}},
            "UAV_2": {"kind": "arm", "task": "反辐射撞击 R_S01", "plan_source": "llm",
                      "selected_at": base + 1.5, "execution": uav2_exec},
            "UAV_5": {"kind": "arm", "task": "待命", "plan_source": "fallback",
                      "selected_at": base + 1.6, "execution": {}},
            "UAV_7": {"kind": "striker", "task": "清场后打击 R_CP1", "plan_source": "default",
                      "selected_at": base + 1.7, "execution": uav7_exec},
        }
        if robot_id:
            key = str(robot_id).upper().replace("-", "_")
            agents = {name: value for name, value in agents.items() if name == key}
        return {"ok": True, "agents": agents}

    @fake.tool()
    def commander_get_events(limit: int = 50, kind: str | None = None) -> dict:
        state["event_kinds"].append(kind)
        events = [event for event in state["events"]
                  if kind is None or event.get("kind") == kind]
        return {"ok": True, "events": events[-max(1, min(int(limit), 200)):]}

    @fake.tool()
    def commander_issue_order(order: str) -> dict:
        word = str(order or "").strip().upper()
        if word not in {"CLEARANCE", "HOLD", "RTB", "ABORT", "STATUS"}:
            return {"ok": False,
                    "error": "order 必须是 CLEARANCE | HOLD | RTB | ABORT | STATUS 之一"}
        state["orders"].append(word)
        if word == "CLEARANCE":
            state["clearance"] = True
            emit(state["step"], "order", action="clearance", text="指挥官下达清场指令：清场")
        elif word == "RTB":
            emit(state["step"], "order", action="rtb", text="指挥官下达返航指令：返航")
        return {"ok": True, "order": word}

    @fake.tool()
    def sim_get_status(token: str = "") -> dict:
        complete = state["confirmed"] and done()
        return {
            "ok": True,
            "sim_time_s": round(SIM_BASE + state["step"] * 10, 1),
            "sim_rate": 8.0,
            "ended": bool(sim_ends_after_mission and complete),
            "alive": True,
            "mission_id": MISSION_ID if state["confirmed"] else "",
            "mission_phase": phase(),
            "mission_active": state["confirmed"] and not complete,
        }

    return fake, state


def factory_for(fake):
    def factory(_url=None):
        return create_connected_server_and_client_session(fake._mcp_server)
    return factory


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


class BatchRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def _run(self, fake, **overrides):
        kwargs = dict(
            rounds=1, poll_s=0.02, plan_timeout_s=5.0, mission_timeout_s=15.0,
            clearance_policy="on-request", clearance_grace_s=5.0,
            output_dir=self.root / "batch", record_root=self.root / "runs",
            condition="fake-baseline",
        )
        kwargs.update(overrides)
        options = batch_runner.BatchOptions(**kwargs)
        runner = batch_runner.BatchRunner(options, session_factory=factory_for(fake))
        summary = asyncio.run(runner.run())
        return runner, summary

    def test_single_round_writes_raw_and_one_csv_row(self):
        fake, state = make_fake_mcp()
        runner, summary = self._run(fake)
        self.assertEqual(summary["ok_rounds"], 1)
        self.assertEqual(batch_runner.exit_code(summary), 0)

        round_dir = runner.out_dir / "round_01"
        names = {path.name for path in round_dir.iterdir()}
        self.assertTrue(set(batch_runner.ROUND_FILES) <= names)
        raw = round_dir / "raw"
        for name in ("mission_state.jsonl", "llm_io.txt"):
            self.assertTrue((raw / name).is_file(), f"缺原料 {name}")
        # 每轮严格 5 个 raw 文件（录制关闭时只有这两个）；黑板事件折在快照里
        self.assertFalse((raw / "blackboard_events.jsonl").exists())
        self.assertFalse((raw / "recording_source.json").exists())
        self.assertTrue((round_dir / "metrics.csv").is_file(), "每轮 6 个文件含 metrics.csv")

        rows = read_rows(runner.out_dir / "rounds.csv")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ok"], "1")
        self.assertEqual(rows[0]["mission_id"], MISSION_ID)
        self.assertEqual(rows[0]["condition"], "fake-baseline")
        self.assertEqual(rows[0]["round_dir"], "round_01")
        self.assertEqual(rows[0]["recording_status"], "disabled")
        self.assertEqual(state["orders"], ["CLEARANCE", "RTB"])
        self.assertEqual(state["confirm_calls"], [False, True])
        self.assertTrue((runner.out_dir / "summary.json").exists())
        # 指标已迁走：本脚本不再产 round.json / nodes.csv / uavs.csv / clock.json / phases.csv
        for gone in ("round.json", "nodes.csv", "uavs.csv", "clock.json", "phases.csv"):
            self.assertFalse((round_dir / gone).exists(), f"{gone} 应已删除")

    def test_events_fetched_per_kind_and_logged_verbatim(self):
        fake, state = make_fake_mcp()
        runner, _ = self._run(fake)
        kinds_called = set(state["event_kinds"])
        self.assertNotIn(None, kinds_called, "禁止一次拉全量 200 条")
        self.assertEqual(kinds_called, set(batch_runner.EVENT_KINDS))

        lines = (runner.out_dir / "round_01" / "raw" / "mission_state.jsonl").read_text(
            encoding="utf-8").splitlines()
        events = []
        for line in lines[1:]:
            if line.strip():
                events.extend(json.loads(line).get("events_new") or [])
        self.assertGreaterEqual(len(events), 10)
        for event in events:
            self.assertIn("kind", event)
            self.assertIn("wall", event)
            self.assertIn("seq", event)
        seqs = [event["seq"] for event in events]
        self.assertEqual(len(seqs), len(set(seqs)), "seq 必须唯一")
        engagement = [event for event in events if event["kind"] == "engagement"]
        self.assertTrue(engagement)
        self.assertTrue(any(event.get("action") == "shot" for event in engagement))
        self.assertTrue(any(event["kind"] == "bda" for event in events))
        self.assertTrue(any(event["kind"] == "plan" for event in events))
        self.assertTrue(any(event["kind"] == "request" for event in events))
        keys = [(event.get("kind"), event.get("action"), event.get("node"),
                 event.get("robot"), event.get("wall"), event.get("text")) for event in events]
        self.assertEqual(len(keys), len(set(keys)))

    def test_mission_state_meta_and_snapshots(self):
        fake, _ = make_fake_mcp()
        runner, _ = self._run(fake)
        lines = (runner.out_dir / "round_01" / "raw" / "mission_state.jsonl").read_text(
            encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(lines), 2)
        meta = json.loads(lines[0])
        self.assertEqual(meta["type"], "meta")
        self.assertEqual(meta["mission_id"], MISSION_ID)
        for key in ("mission_issued_wall", "pending_ready_wall", "mission_started_wall"):
            self.assertIn(key, meta)
        self.assertIsNotNone(meta["pending_ready_wall"] - meta["mission_issued_wall"])
        snapshots = [json.loads(line) for line in lines[1:] if line.strip()]
        self.assertTrue(snapshots)
        last = snapshots[-1]
        self.assertEqual(last["phase"], "complete")
        self.assertEqual(len(last["destroyed_nodes"]), 2)
        self.assertEqual(last["alive_nodes"], [])
        self.assertIn("summary", last)
        self.assertIn("plan_source", last["summary"])

    def test_backend_wall_anchors_are_used_in_meta(self):
        fake, _ = make_fake_mcp(wall_anchors=True)
        runner, _ = self._run(fake)
        meta = json.loads((runner.out_dir / "round_01" / "raw" /
                           "mission_state.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(meta["anchors_source"]["pending_ready_wall"], "backend")
        self.assertAlmostEqual(meta["pending_ready_wall"] - meta["mission_issued_wall"], 18.5, 3)
        self.assertAlmostEqual(meta["mission_started_wall"] - meta["pending_ready_wall"], 1.0, 3)

    def test_replan_events_written_for_metrics(self):
        fake, _ = make_fake_mcp()
        runner, _ = self._run(fake)
        lines = (runner.out_dir / "round_01" / "raw" / "mission_state.jsonl").read_text(
            encoding="utf-8").splitlines()
        events = []
        for line in lines[1:]:
            if line.strip():
                events.extend(json.loads(line).get("events_new") or [])
        replans = [event for event in events if event["kind"] == "replan"]
        self.assertEqual(len(replans), 2)
        self.assertEqual({event["robot"] for event in replans}, {"UAV_2"})

    def test_consecutive_business_failures_abort_batch(self):
        fake, _ = make_fake_mcp(plan_never_ready=True, sim_ends_after_mission=False)
        runner, summary = self._run(fake, rounds=10, plan_timeout_s=0.15,
                                    max_consecutive_errors=2, allow_sim_reuse=True)
        self.assertEqual(summary["rounds"], 2)
        self.assertEqual(summary["failed_rounds"], 2)
        self.assertEqual(summary["aborted_reason"], "consecutive-failures")
        self.assertEqual(summary["status"], "aborted")
        self.assertEqual(batch_runner.exit_code(summary), 2)
        for index in (1, 2):
            round_dir = runner.out_dir / f"round_{index:02d}"
            self.assertTrue((round_dir / "raw").is_dir())
            record = runner.rounds[index - 1]
            self.assertEqual(record.reason, "plan-timeout")
            self.assertFalse(record.ok)
        self.assertEqual(len(read_rows(runner.out_dir / "rounds.csv")), 2)

    def test_second_round_aborts_when_sim_ended_without_restart(self):
        fake, _ = make_fake_mcp(sim_ends_after_mission=True)
        runner, summary = self._run(fake, rounds=2)
        self.assertEqual(summary["rounds"], 1, "仿真结束后不应在同场景上硬跑第二轮")
        self.assertEqual(summary["ok_rounds"], 1)
        self.assertEqual(summary["aborted_reason"], "sim-not-ready")

    def test_clearance_policies_immediate_and_grace(self):
        for policy, source in (("immediate", "immediate"), ("on-request", "grace")):
            with self.subTest(policy=policy):
                fake, state = make_fake_mcp(with_events=False, sim_ends_after_mission=False)
                runner, _ = self._run(fake, clearance_policy=policy, clearance_grace_s=0.0)
                record = runner.rounds[0]
                self.assertEqual(record.clearance_source, source)
                self.assertEqual(state["orders"][0], "CLEARANCE")
                self.assertIn("RTB", state["orders"])

    def test_mission_timeout_still_issues_rtb(self):
        fake, state = make_fake_mcp(terminal_phase="timeout")
        runner, summary = self._run(fake)
        record = runner.rounds[0]
        self.assertEqual(record.reason, "mission-timeout")
        self.assertFalse(record.ok)
        self.assertTrue(record.rtb_issued, "需求：超时后也要 issue_order(RTB)")
        self.assertEqual(state["orders"], ["CLEARANCE", "RTB"])
        self.assertEqual(summary["ok_rounds"], 0)
        self.assertEqual(batch_runner.exit_code(summary), 2)
        self.assertIn("issue_rtb", [step["event"] for step in record.timeline])

    def test_exit_code_semantics(self):
        self.assertEqual(batch_runner.exit_code(
            {"rounds_requested": 20, "ok_rounds": 20}), 0)
        self.assertEqual(batch_runner.exit_code(
            {"rounds_requested": 20, "ok_rounds": 19}), 1)
        self.assertEqual(batch_runner.exit_code(
            {"rounds_requested": 20, "ok_rounds": 0}), 2)

    def test_defaults_and_cli_contract(self):
        self.assertEqual(batch_runner.DEFAULT_ROUNDS, 20)
        args = batch_runner.build_parser().parse_args([])
        self.assertEqual(args.rounds, 20)
        options = batch_runner.options_from_args(args)
        self.assertEqual(options.rounds, 20)
        self.assertEqual(options.clearance_policy, "on-request")
        self.assertEqual(options.condition, "script-baseline")
        self.assertEqual(options.event_limit, 120)
        self.assertEqual(options.max_consecutive_errors, 3)
        args = batch_runner.build_parser().parse_args(["--a04-token", "tok_cli"])
        self.assertEqual(batch_runner.options_from_args(args).a04_token, "tok_cli")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as caught:
            batch_runner.main(["--help"])
        self.assertEqual(caught.exception.code, 0)

    def test_safe_injects_a04_token_for_status(self):
        async def fake_call(session, name, args=None):
            return {"name": name, "args": args}

        runner = batch_runner.BatchRunner(
            batch_runner.BatchOptions(a04_token="tok_test"),
        )
        with mock.patch.object(batch_runner, "call_tool", fake_call):
            auto = asyncio.run(runner._safe(object(), "sim_get_status"))
            explicit = asyncio.run(
                runner._safe(object(), "sim_get_status", {"token": "tok_explicit"})
            )
        self.assertEqual(auto["args"], {"token": "tok_test"})
        self.assertEqual(explicit["args"], {"token": "tok_explicit"})

    def test_recording_alignment_flags_shared_directory(self):
        runs = self.root / "runs"
        run_dir = runs / "20261210T000000Z_abcdef"
        run_dir.mkdir(parents=True)
        (run_dir / "manifest.json").write_text(
            json.dumps({"mission_id": MISSION_ID}), encoding="utf-8")
        fake, _ = make_fake_mcp(sim_ends_after_mission=False)
        runner, summary = self._run(fake, rounds=2, allow_sim_reuse=True)
        self.assertEqual(summary["ok_rounds"], 2)
        self.assertEqual(summary["shared_recordings"], {str(run_dir): [1, 2]})
        self.assertEqual(Path(runner.rounds[0].recording_dir), run_dir)
        self.assertTrue(runner.rounds[0].recording_shared)

    def test_stuck_stages_names_phase_per_undestroyed_target(self):
        snapshot = {"situation": {"world": {"engagements": [
            {"robot": "UAV_7", "target": "R_CP1", "phase": "striking"},
            {"robot": "UAV_2", "target": "R_S01", "phase": "claimed"},
        ]}}}
        stuck = batch_runner.BatchRunner._stuck_stages(snapshot, ["R_CP1", "R_S02"])
        self.assertEqual(stuck, [
            {"target": "R_CP1", "stage": "strike", "robot": "UAV_7"},
            {"target": "R_S02", "stage": "none", "robot": ""},
        ])
        self.assertEqual(batch_runner.BatchRunner._stuck_stages(snapshot, []), [])

    def test_terminal_reason_mapping(self):
        self.assertEqual(batch_runner.BatchRunner._terminal_reason(
            {"mission": {"summary": {"phase": "complete"}}, "sim": {}}), "mission-complete")
        self.assertEqual(batch_runner.BatchRunner._terminal_reason(
            {"mission": {"summary": {"phase": "timeout"}}, "sim": {}}), "mission-timeout")
        self.assertEqual(batch_runner.BatchRunner._terminal_reason(
            {"mission": {"summary": {"nodes_alive": [], "nodes_total": 5}}, "sim": {}}),
            "all-destroyed")
        self.assertEqual(batch_runner.BatchRunner._terminal_reason(
            {"mission": {"summary": {}}, "sim": {"ended": True, "mission_active": False}}),
            "sim-ended")


class HelperContractTests(unittest.TestCase):
    def test_alignment_statuses_and_shared_detection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            self.assertEqual(alignment.find_recording(root, "m1")["status"], "disabled")
            root.mkdir()
            self.assertEqual(alignment.find_recording(root, "m1")["status"], "not-found")
            self.assertEqual(alignment.find_recording(root, "")["status"], "no-mission-id")
            run = root / "20261210T000000Z_abcdef"
            run.mkdir()
            (run / "manifest.json").write_text(
                json.dumps({"mission_id": "m1"}), encoding="utf-8")
            found = alignment.find_recording(root, "m1")
            self.assertEqual(found["status"], "ok")
            self.assertEqual(Path(found["dir"]), run)
            self.assertEqual(alignment.shared_recordings([str(run), str(run), ""]),
                             {str(run): [1, 2]})

    def test_default_a04_token_prefers_token_then_whitelist(self):
        with mock.patch.dict(os.environ, {
            "AEROWEAVER_A04_TOKEN": "tok_client",
            "AEROWEAVER_A04_TOKENS": "tok_a,tok_b",
        }, clear=False):
            self.assertEqual(batch_runner_mcp.default_a04_token(), "tok_client")
        with mock.patch.dict(os.environ, {
            "AEROWEAVER_A04_TOKEN": "",
            "AEROWEAVER_A04_TOKENS": "tok_a,tok_b",
        }, clear=False):
            self.assertEqual(batch_runner_mcp.default_a04_token(), "tok_a")
        with mock.patch.dict(os.environ, {
            "AEROWEAVER_A04_TOKEN": "",
            "AEROWEAVER_A04_TOKENS": "",
        }, clear=False):
            self.assertEqual(batch_runner_mcp.default_a04_token(), "")

    def test_mcp_url_normalization_and_payload(self):
        self.assertEqual(batch_runner_mcp.normalize_url("http://127.0.0.1:5001/mcp"),
                         "http://127.0.0.1:5001/mcp/")
        self.assertEqual(batch_runner_mcp.normalize_url("http://127.0.0.1:5001/mcp/"),
                         "http://127.0.0.1:5001/mcp/")
        with self.assertRaises(ValueError):
            batch_runner_mcp.normalize_url("127.0.0.1:5001")

        class _Block:
            text = '{"ok": true, "events": []}'

        class _Result:
            isError = False
            structuredContent = None
            content = [_Block()]

        self.assertEqual(batch_runner_mcp.tool_payload(_Result()), {"ok": True, "events": []})

    def test_llm_io_block_latest_timestamp_format(self):
        iso_timestamp = "2026-12-18T13:40:00.123+08:00"
        current = f"╔══ {iso_timestamp} ══ chat·qwen ═════════════\nbody"

        self.assertIsNotNone(batch_runner._llm_io_block_epoch(current))


# ── 假后台单轮 demo（给 C 的冒烟入口，不碰 AFSIM / 后端）────────────────────
def _demo(output_dir: Path) -> int:
    fake, _state = make_fake_mcp(sim_ends_after_mission=False)
    options = batch_runner.BatchOptions(
        rounds=1, poll_s=0.02, plan_timeout_s=5.0, mission_timeout_s=15.0,
        clearance_policy="on-request", clearance_grace_s=5.0, condition="fake-demo",
        output_dir=output_dir, record_root=output_dir / "afsim_runs",
    )
    runner = batch_runner.BatchRunner(options, session_factory=factory_for(fake))
    summary = asyncio.run(runner.run())
    print(json.dumps({"batch_dir": summary["batch_dir"], "status": summary["status"],
                      "ok_rounds": summary["ok_rounds"], "rounds": summary["rounds"]},
                     ensure_ascii=False, indent=2))
    return batch_runner.exit_code(summary)


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--demo" in argv:
        index = argv.index("--demo")
        target = Path(argv[index + 1]).resolve() if len(argv) > index + 1 else Path.cwd()
        raise SystemExit(_demo(target))
    unittest.main()


if __name__ == "__main__":
    main()



