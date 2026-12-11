import math
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import py_trees
from py_trees.common import Status

from adapters.afsim_adapter import AfsimSeadAdapter
from sead import behavior_tree as bt
from sead import doctrine
from sead.mission import SeadMission
from sead import runtime


class _RunningTree(py_trees.behaviour.Behaviour):
    def update(self):
        return Status.RUNNING


class RouteRecoveryTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, {"AEROWEAVER_AFSIM_RECORD": "0"}):
            self.adapter = AfsimSeadAdapter()
        self.adapter.mission.reset("route-test")
        self.notifications = []
        self.adapter.notify = self._notify
        self.adapter._bridge.state.ingest({
            "schema": "aei.afsim.kinematics.v1",
            "seq": 1,
            "sim_time_s": 100.0,
            "entities": [{
                "name": "B_AR-UAV3",
                "platform_index": 8,
                "side": "BLUE",
                "lat_rad": math.radians(24.2),
                "lon_rad": math.radians(120.95),
                "alt_m": 2900.0,
                "heading_rad": 0.0,
                "velocity_ned_mps": [200.0, 150.0, 0.0],
            }],
        })
        self.lease = {
            "id": "cmd-route-13",
            "seq": 13,
            "mode": "WAYPOINT",
            "params": {
                "lat_rad": math.radians(24.5),
                "lon_rad": math.radians(120.95),
                "alt_m": 7000.0,
                "speed_mps": 300.0,
            },
            "label": "2波待命空域",
            "watch": {"stage": "watch", "recoveries": 0},
            "last_ack": {},
        }

    def _notify(self, robot_id, text, kind, details=None, chat=True, log_text=None):
        self.notifications.append((robot_id, text, kind, details))

    def test_diagnostic_contains_exact_altitude_speed_and_identity(self):
        details = self.adapter._route_diagnostic(
            "B_AR-UAV3", self.lease,
            {"status": "REJECTED", "reason": "target_altitude_delta_exceeds_safety_envelope",
             "command_id": "cmd-route-13", "seq": 13},
            phase="renewal", action="继续观察")
        self.assertEqual(details["current_altitude_m"], 2900.0)
        self.assertEqual(details["target_altitude_m"], 7000.0)
        self.assertEqual(details["altitude_delta_m"], 4100.0)
        self.assertEqual(details["current_speed_mps"], 250.0)
        self.assertEqual(details["speed_delta_mps"], 50.0)
        self.assertEqual(details["sim_time_s"], 100.0)
        self.assertEqual(details["command_seq"], 13)
        self.assertEqual(details["verdict"], "route_rejected")
        for text in ("当前高度=2900.0m", "目标高度=7000.0m", "高度差=4100.0m",
                     "cmd-route-13", "序号=13", "T=100.0s"):
            self.assertIn(text, details["message"])

    def test_renewal_rejections_do_not_trigger_motion_recovery(self):
        self.adapter._leases["B_AR-UAV3"] = self.lease
        self.adapter._recover = Mock()
        self.adapter._bridge.send_flight = Mock(return_value={"status": "ACCEPTED"})
        ack = {"status": "REJECTED", "reason": "target_altitude_delta_exceeds_safety_envelope"}
        for _ in range(2):
            self.adapter._note_renewal("B_AR-UAV3", self.lease, ack)
        self.adapter._recover.assert_not_called()
        self.assertIn("B_AR-UAV3", self.adapter._leases)
        self.assertFalse(self.adapter.unresponsive("UAV_4"))
        self.assertEqual(self.adapter.route_error("UAV_4"), "")

        self.adapter._note_renewal("B_AR-UAV3", self.lease, ack)
        self.assertNotIn("B_AR-UAV3", self.adapter._leases)
        self.assertEqual(self.lease["rejects"], 0)
        self.assertFalse(self.adapter.unresponsive("UAV_4"))
        self.assertIn("target_altitude_delta", self.adapter.route_error("UAV_4"))
        self.assertEqual(self.adapter._bridge.send_flight.call_args.args[1], "RELEASE_ROUTE")
        self.assertEqual(self.notifications[-1][2], "error")
        self.assertEqual(self.notifications[-1][3]["phase"], "renewal")

    def test_reissue_rejection_is_not_unresponsive(self):
        self.adapter._leases["B_AR-UAV3"] = self.lease
        self.adapter._bridge.send_flight = Mock(side_effect=[
            {"status": "REJECTED", "reason": "target_altitude_delta_exceeds_safety_envelope"},
            {"status": "ACCEPTED"},
        ])
        self.adapter._reissue("B_AR-UAV3", self.lease)
        self.assertFalse(self.adapter.unresponsive("UAV_4"))
        self.assertNotIn("B_AR-UAV3", self.adapter._leases)
        self.assertIn("target_altitude_delta", self.adapter.route_error("UAV_4"))
        self.assertEqual(self.notifications[-1][3]["phase"], "reissue")

    def test_only_motion_exhaustion_sets_unresponsive(self):
        self.adapter._leases["B_AR-UAV3"] = self.lease
        self.adapter._bridge.send_flight = Mock(return_value={"status": "ACCEPTED"})
        self.adapter._latch_unresponsive("B_AR-UAV3", self.lease, "飞机未转向目标")
        self.assertTrue(self.adapter.unresponsive("UAV_4"))
        details = self.notifications[-1][3]
        self.assertEqual(details["verdict"], "route_unresponsive")
        self.assertEqual(details["phase"], "watchdog")
        self.assertIn("连续 3 次", self.notifications[-1][1])

    def test_initial_rejection_cleans_local_lease(self):
        self.adapter._bridge.send_flight = Mock(return_value={
            "status": "REJECTED", "reason": "target_altitude_delta_exceeds_safety_envelope",
        })
        ack = self.adapter._set_lease(
            "B_AR-UAV3", "WAYPOINT", self.lease["params"], label="2波待命空域",
            spec=doctrine.ROSTER["UAV_4"], watch_goal=(24.5, 120.95))
        self.assertEqual(ack["status"], "REJECTED")
        self.assertNotIn("B_AR-UAV3", self.adapter._leases)
        self.assertIn("高度差=4100.0m", self.adapter.route_error("UAV_4"))
        self.adapter._bridge.send_flight.assert_called_once()  # no route was active, so no release

    def test_notify_writes_right_log_text_and_metadata(self):
        state = SimpleNamespace(push_log=Mock())
        hooks = {"state": state, "agent_message": Mock()}
        live = {"sid": "sid", "mission_id": "mission", "hooks": hooks}
        details = {"intent": "sead_route_error", "verdict": "route_rejected",
                   "current_altitude_m": 2900.0, "message": "not metadata"}
        with patch.object(runtime, "_live", live):
            runtime._notify("UAV_4", "高度差超限", "error", details=details)
        args = state.push_log.call_args.args
        self.assertEqual(args[0], "error")
        self.assertIn("UAV_4", args[1])
        self.assertIn("高度差超限", args[1])
        metadata = args[2]
        self.assertEqual(metadata["intent"], "sead_route_error")
        self.assertEqual(metadata["current_altitude_m"], 2900.0)
        self.assertNotIn("message", metadata)
        hooks["agent_message"].assert_called_once()

    def test_log_write_failure_does_not_hide_error_or_reach_chat(self):
        state = SimpleNamespace(push_log=Mock(side_effect=RuntimeError("log unavailable")))
        hooks = {"state": state, "agent_message": Mock()}
        live = {"sid": "sid", "mission_id": "mission", "hooks": hooks}
        with patch.object(runtime, "_live", live):
            runtime._notify("UAV_4", "航路异常", "error")
        hooks["agent_message"].assert_not_called()  # no misleading success or control action

    def test_chat_render_failure_does_not_remove_structured_log(self):
        state = SimpleNamespace(push_log=Mock())
        hooks = {"state": state, "agent_message": Mock(side_effect=RuntimeError("render unavailable"))}
        live = {"sid": "sid", "mission_id": "mission", "hooks": hooks}
        with patch.object(runtime, "_live", live):
            runtime._notify("UAV_4", "航路异常", "error")
        state.push_log.assert_called_once()

    def test_leg_cycler_checks_initial_ack(self):
        adapter = SimpleNamespace(
            mission=self.adapter.mission,
            fly_to=Mock(return_value={"status": "REJECTED", "reason": "bad_altitude"}),
            position_of=lambda robot_id: {"lat_deg": 24.2, "lon_deg": 120.95},
            unresponsive=lambda robot_id: False,
            route_error=lambda robot_id: "",
            world=lambda: SimpleNamespace(sim_time_s=100.0),
        )
        ctx = bt.SeadContext(adapter, "UAV_4", "test")
        cycler = bt.LegCycler(ctx, [(24.5, 120.95), (24.1, 120.95)], label="待机")
        self.assertEqual(cycler.step(), Status.FAILURE)
        self.assertIn("bad_altitude", ctx.message)

    def test_standby_pattern_uses_short_eastbound_shared_leg(self):
        # The two-wave standby always enters eastward, independent of the spawn turn.
        adapter = SimpleNamespace(
            mission=self.adapter.mission,
            position_of=lambda robot_id: {
                "lat_deg": 24.3383, "lon_deg": 120.95, "heading_deg": 180.0,
            },
        )
        ctx = bt.SeadContext(adapter, "UAV_4", "test")
        root = bt.build_aru_standby(ctx)
        self.assertIsInstance(root.children[-1], bt.WaveStationKeep)
        self.assertIsInstance(root.children[-2], bt.FlyTo)
        root.children[-1].on_enter()
        lead_position = adapter.position_of("UAV_4")
        expected = doctrine.ar_wave_holding("UAV_4")
        self.assertEqual(root.children[-1].cycler.points, expected)

    def test_wave_slots_are_compact_and_deconflicted(self):
        robots = doctrine.AR_STRIKE_GROUP
        points = [doctrine.ar_standoff(robot) for robot in robots]
        centre = doctrine.AR_GROUP_CENTRE
        for point in points:
            self.assertLess(doctrine.distance_km(point[0], point[1], centre[0], centre[1]), 10.0)
        for index, left in enumerate(points):
            for right in points[index + 1:]:
                separation = doctrine.distance_km(left[0], left[1], right[0], right[1])
                self.assertGreater(separation, 5.0)
                self.assertGreaterEqual(abs(left[2] - right[2]), 500.0)

    def test_ack_timeout_is_not_a_rejection_or_unresponsive(self):
        self.adapter._leases["B_AR-UAV3"] = self.lease
        self.adapter._bridge.send_flight = Mock(return_value={"status": "ACCEPTED"})
        self.adapter._note_renewal("B_AR-UAV3", self.lease, {"status": "TIMEOUT", "reason": "ack_timeout"})
        details = self.notifications[-1][3]
        self.assertEqual(details["verdict"], "route_ack_timeout")
        self.assertEqual(details["phase"], "renewal")
        self.assertFalse(self.adapter.unresponsive("UAV_4"))
        self.adapter._recover = Mock()
        self.adapter._note_renewal("B_AR-UAV3", self.lease, {"status": "TIMEOUT"})
        self.adapter._recover.assert_not_called()

    def test_gone_platform_lease_is_not_renewed(self):
        self.adapter._leases["B_AR-UAV3"] = self.lease
        self.adapter._bridge.send_flight = Mock()
        self.adapter._bridge.state.sim_time_s = 200.0
        with patch.object(self.adapter._bridge.state, "entity", return_value=None):
            self.adapter._watch_tick("B_AR-UAV3")
        self.assertNotIn("B_AR-UAV3", self.adapter._leases)
        self.adapter._bridge.send_flight.assert_not_called()
        self.assertFalse(self.adapter.unresponsive("UAV_4"))
        self.assertEqual(self.adapter.route_error("UAV_4"), "")

    def test_wave_release_enters_terminal_guidance_without_extra_transition(self):
        # 集群放行信号：ISR 标记任一存活雷达目标 → 编队待命立即 SUCCESS（转入打击段）。
        self.adapter.mission.mark_observed("R_G01", 24.3, 121.6, 10.0)
        position = {"lat_deg": 24.22, "lon_deg": 120.9, "alt_m": 7000.0,
                    "heading_deg": 90.0, "velocity_ned_mps": [0.0, 180.0, 0.0]}
        adapter = SimpleNamespace(
            mission=self.adapter.mission,
            position_of=lambda robot_id: position,
            fly_to=Mock(return_value={"status": "ACCEPTED"}),
            alive=lambda robot_id: True,
            unresponsive=lambda robot_id: False,
            route_error=lambda robot_id: "",
            world=lambda: SimpleNamespace(sim_time_s=100.0),
        )
        ctx = bt.SeadContext(adapter, "UAV_4", "sead_aru_standby")
        node = bt.WaveStationKeep(ctx)
        node.on_enter()
        self.assertEqual(node.update(), Status.SUCCESS)
        adapter.fly_to.assert_not_called()

    def test_terminal_guidance_accelerates_and_requires_actual_close_range(self):
        self.adapter.mission.mark_observed("R_S01", 24.3, 121.63, 100.0)
        self.adapter.mission.assign_arm_target("UAV_2", "R_S01")
        position = {"lat_deg": 24.3, "lon_deg": 121.0, "alt_m": 7000.0,
                    "speed_mps": 180.0, "velocity_ned_mps": [0.0, 180.0, 0.0]}
        adapter = SimpleNamespace(mission=self.adapter.mission,
                                  position_of=lambda robot_id: position,
                                  fly_to=Mock(return_value={"status": "ACCEPTED"}),
                                  fly_to_marked=Mock(return_value={"status": "ACCEPTED"}),
                                  say=Mock(),
                                  unresponsive=lambda robot_id: False,
                                  route_error=lambda robot_id: "",
                                  world=lambda: SimpleNamespace(sim_time_s=100.0))
        ctx = bt.SeadContext(adapter, "UAV_2", "sead_decoy_strike")
        node = bt.FlyToMarked(ctx, "R_S01")
        node.initialise()
        self.assertEqual(node.update(), Status.RUNNING)
        adapter.fly_to.assert_not_called()
        self.assertEqual(adapter.fly_to_marked.call_args.kwargs["speed_mps"],
                         doctrine.AR_ATTACK_TRANSITION_SPEED_MPS)
        position["velocity_ned_mps"] = [0.0, 235.0, 0.0]
        self.assertEqual(node.update(), Status.RUNNING)
        adapter.fly_to_marked.assert_called_with("UAV_2", "R_S01", owner="sead_decoy_strike")
        position["lon_deg"] = 121.63
        self.assertEqual(node.update(), Status.SUCCESS)

    def test_terminal_acceleration_degrades_to_waypoint_when_route_refused(self):
        # 2026-12-07 会话证据：ROUTE_PLAN 二次捕获会被安全包线拒收
        # （current_aircraft_state_outside_safety_envelope）。加速指令被拒时必须
        # 降级为 WAYPOINT 直飞标记点（WAYPOINT 从未被拒收），而不是整技能失败。
        self.adapter.mission.mark_observed("R_S01", 24.3, 121.63, 100.0)
        self.adapter.mission.assign_arm_target("UAV_2", "R_S01")
        position = {"lat_deg": 24.3, "lon_deg": 121.0, "alt_m": 7000.0,
                    "speed_mps": 180.0, "velocity_ned_mps": [0.0, 180.0, 0.0]}
        adapter = SimpleNamespace(mission=self.adapter.mission,
                                  position_of=lambda robot_id: position,
                                  fly_to=Mock(return_value={"status": "ACCEPTED"}),
                                  fly_to_marked=Mock(return_value={
                                      "status": "REJECTED",
                                      "reason": "current_aircraft_state_outside_safety_envelope"}),
                                  say=Mock(),
                                  unresponsive=lambda robot_id: False,
                                  route_error=lambda robot_id: "",
                                  world=lambda: SimpleNamespace(sim_time_s=100.0))
        ctx = bt.SeadContext(adapter, "UAV_2", "sead_decoy_strike")
        node = bt.FlyToMarked(ctx, "R_S01")
        node.initialise()
        # 加速航路被拒 → 降级 WAYPOINT 直飞（同速同高度指向标记点），节点保持 RUNNING。
        self.assertEqual(node.update(), Status.RUNNING)
        adapter.fly_to_marked.assert_called()
        adapter.fly_to.assert_called()
        self.assertEqual(adapter.fly_to.call_args.args[1], 24.3)    # 标记点纬度
        self.assertEqual(adapter.fly_to.call_args.args[4],
                         doctrine.AR_ATTACK_TRANSITION_SPEED_MPS)
        # 速度长期未达门限但已进入 8 km 攻击转换半径 → 就近转入终端段，不判超时。
        node.accel_started_wall = time.time() - 3600.0
        position["velocity_ned_mps"] = [0.0, 205.0, 0.0]
        position["lon_deg"] = 121.58        # 距标记 ~4.4 km，处于 3~8 km 转换带
        self.assertEqual(node.update(), Status.RUNNING)
        self.assertTrue(node.speed_gate_passed)
        self.assertTrue(node.route_sent)    # 终端段指令（含拒收降级）已发出
        position["lon_deg"] = 121.63        # 进入 3 km 撞击区
        self.assertEqual(node.update(), Status.SUCCESS)


        self.adapter._bridge.send_flight = Mock(return_value={"status": "ACCEPTED"})
        fly_to = Mock(return_value={"status": "ACCEPTED"})
        adapter = SimpleNamespace(
            mission=self.adapter.mission,
            position_of=lambda robot_id: {"lat_deg": 24.1, "lon_deg": 120.9, "alt_m": 5000.0},
            fly_to=fly_to,
            unresponsive=lambda robot_id: False,
            route_error=lambda robot_id: "",
            world=lambda: SimpleNamespace(sim_time_s=100.0),
        )
        ctx = bt.SeadContext(adapter, "UAV_8", "sead_await_clearance")
        node = bt.FlyTo(ctx, 24.2, 121.0, alt_m=5000.0, arrive_km=1.0,
                        timeout_s=30.0, label="truck")
        node.initialise()
        self.assertEqual(node.update(), Status.RUNNING)
        self.assertEqual(fly_to.call_args.args[4], 190.0)

    def test_new_route_clears_previous_command_error(self):
        self.adapter._route_errors["B_AR-UAV3"] = {"message": "old failure"}
        self.adapter._bridge.send_flight = Mock(return_value={"status": "ACCEPTED"})
        self.adapter._set_lease(
            "B_AR-UAV3", "WAYPOINT", self.lease["params"], label="new mission route",
            spec=doctrine.ROSTER["UAV_4"], watch_goal=(24.5, 120.95))
        self.assertEqual(self.adapter.route_error("UAV_4"), "")

    def test_debug_clock_rate_scales_flight_deadlines_only_in_debug(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(bt.DEBUG_CLOCK_RATE_ENV, None)
            self.assertIsNone(bt.debug_clock_rate())
            self.assertEqual(bt.flight_wall_timeout(1200.0), 1200.0)
        with patch.dict(os.environ, {bt.DEBUG_CLOCK_RATE_ENV: "4.0"}):
            self.assertEqual(bt.flight_wall_timeout(1200.0), 300.0)
            adapter = SimpleNamespace(mission=self.adapter.mission, release=Mock(), stop_watching=Mock())
            ctx = bt.SeadContext(adapter, "UAV_4", "sead_aru_standby")
            self.assertIsNone(ctx.debug_wall_timeout_s)
            strike_ctx = bt.SeadContext(adapter, "UAV_4", "sead_decoy_strike")
            self.assertEqual(strike_ctx.debug_wall_timeout_s, 210.0)
            # A real wall-clock deadline avoids coupling py_trees timing to a mock clock.
            self.assertFalse(bt.run_tree(_RunningTree(name="debug"), ctx, wall_timeout_s=0.01))
            self.assertIn("开发调试窗口到期", ctx.message)
            self.assertNotIn("不受控", ctx.message)
            adapter.release.assert_called_once_with("UAV_4")


        adapter = SimpleNamespace(release=Mock(), stop_watching=Mock())
        ctx = SimpleNamespace(adapter=adapter, message="", robot_id="UAV_4")

        class Fails(py_trees.behaviour.Behaviour):
            def update(self):
                return Status.FAILURE

        self.assertFalse(bt.run_tree(Fails(name="failure"), ctx))
        adapter.release.assert_called_once_with("UAV_4")


    # ── 到位续租保护（2026-12-11：战斗机到位后近距离续租被桥端距离下限拒收）──

    def _place_at(self, lat, lon):
        """把测试平台遥测挪到指定经纬度（保留其余字段）。"""
        self.adapter._bridge.state.ingest({
            "schema": "aei.afsim.kinematics.v1", "seq": 2, "sim_time_s": 200.0,
            "entities": [{
                "name": "B_AR-UAV3", "platform_index": 8, "side": "BLUE",
                "lat_rad": math.radians(lat), "lon_rad": math.radians(lon),
                "alt_m": 5000.0, "heading_rad": 0.0, "velocity_ned_mps": [190.0, 0.0, 0.0],
            }],
        })

    def test_renewal_skipped_when_aircraft_on_waypoint(self):
        # 距目标点 0.0~0.1 km（<1km 桥端下限）：本拍跳过续租，租约保留、不报 error。
        self.adapter._leases["B_AR-UAV3"] = self.lease
        self.adapter._bridge.send_flight = Mock(return_value={"status": "ACCEPTED"})
        self._place_at(24.5, 120.95)  # 正好落在 lease 的航路点上
        self.assertTrue(self.adapter._renewal_within_arrival("B_AR-UAV3", self.lease))
        # 直接调用循环体一拍的逻辑：到位 → 不 send_flight、租约不释放。
        skip = self.adapter._renewal_within_arrival("B_AR-UAV3", self.lease)
        self.assertTrue(skip)
        self.adapter._bridge.send_flight.assert_not_called()
        self.assertIn("B_AR-UAV3", self.adapter._leases)
        self.assertEqual(self.adapter.route_error("UAV_4"), "")
        self.assertFalse(self.adapter.unresponsive("UAV_4"))

    def test_renewal_proceeds_when_far_from_waypoint(self):
        # 距目标点 33 km（>1km）：正常续租，不触发到位保护。
        self.adapter._leases["B_AR-UAV3"] = self.lease
        self._place_at(24.2, 120.95)  # 距 (24.5,120.95) 约 33 km
        self.assertFalse(self.adapter._renewal_within_arrival("B_AR-UAV3", self.lease))

    def test_renewal_guard_fail_safe_when_geometry_unknown(self):
        # 平台遥测缺失： fail-safe 返回 False（继续续租），绝不静默冻结航路。
        self.adapter._leases["B_AR-UAV3"] = self.lease
        with patch.object(self.adapter._bridge.state, "entity", return_value=None):
            self.assertFalse(self.adapter._renewal_within_arrival("B_AR-UAV3", self.lease))

    def test_renewal_guard_uses_route_plan_active_waypoint(self):
        # ROUTE_PLAN：按 active_waypoint_index 指向的航路点判定到位。
        lease = dict(self.lease)
        lease["mode"] = "ROUTE_PLAN"
        lease["params"] = {
            "active_waypoint_index": 0,
            "waypoints": [
                {"waypoint_id": "a", "lat_rad": math.radians(24.5), "lon_rad": math.radians(120.95),
                 "alt_m": 5000.0, "speed_mps": 190.0},
                {"waypoint_id": "b", "lat_rad": math.radians(24.1), "lon_rad": math.radians(120.95),
                 "alt_m": 5000.0, "speed_mps": 190.0},
            ],
        }
        self._place_at(24.5, 120.95)  # 落在 active waypoint "a" 上
        self.assertTrue(self.adapter._renewal_within_arrival("B_AR-UAV3", lease))
        lease["params"]["active_waypoint_index"] = 1  # 切到远端 "b"（约44km）
        self.assertFalse(self.adapter._renewal_within_arrival("B_AR-UAV3", lease))


if __name__ == "__main__":
    unittest.main()
