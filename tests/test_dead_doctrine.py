import math
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from adapters.afsim_adapter import AfsimSeadAdapter
from sead import behavior_tree as bt
from sead import doctrine
from sead.mission import SeadMission
from sead.runtime import (
    _facts_text,
    _targets_snapshot,
    default_plan,
    fallback_commander_result,
    normalize_commander_result,
    validate_plan,
)


class DeadDoctrineTests(unittest.TestCase):
    def setUp(self):
        self.mission = SeadMission()
        self.mission.reset("test-dead")

    def test_target_policy_and_fallback_cover_all_nodes(self):
        for node in ("R_S01", "R_S02", "R_F01", "R_G01"):
            self.assertTrue(doctrine.target_allowed("arm", node), node)
        self.assertFalse(doctrine.target_allowed("arm", "R_C01"))
        for node in ("R_S01", "R_S02", "R_C01"):
            self.assertTrue(doctrine.target_allowed("striker", node), node)
        for node in ("R_F01", "R_G01"):
            self.assertFalse(doctrine.target_allowed("striker", node), node)
        self.assertFalse(doctrine.target_allowed("isr", "R_S01"))
        self.assertEqual(set(doctrine.RADAR_TARGET_PRIORITY + doctrine.STRIKER_TARGET_PRIORITY),
                         set(doctrine.NODE_PRIORITY))

        result = fallback_commander_result("启动 DEAD")
        self.assertIn("DEAD", result["operator_report"])
        self.assertIn("AR-UAV", result["operator_report"])
        tasks = {item["robot_id"]: item["task"] for item in result["assignments"]}
        self.assertIn("R_S01", tasks["UAV_2"])
        self.assertIn("R_S02", tasks["UAV_3"])
        for robot in doctrine.AR_WAVES[2]:
            self.assertNotIn("R_C01", tasks[robot])
            self.assertIn("待命", tasks[robot])

    def test_commander_wrong_type_and_duplicate_targets_are_rebuilt(self):
        result = normalize_commander_result({
            "assignments": [
                {"robot_id": "UAV_2", "task": "撞击 R_C01"},
                {"robot_id": "UAV_3", "task": "撞击 R_C01"},
                {"robot_id": "UAV_4", "task": "擅自撞击 R_C01"},
            ],
            "operator_report": "未经校验的错误文本",
        }, "启动 DEAD")
        tasks = {item["robot_id"]: item["task"] for item in result["assignments"]}
        self.assertIn("R_S01", tasks["UAV_2"])
        self.assertIn("R_S02", tasks["UAV_3"])
        self.assertNotIn("撞击 R_C01", tasks["UAV_2"])
        self.assertNotIn("撞击 R_C01", tasks["UAV_3"])
        self.assertNotIn("R_C01", tasks["UAV_4"])
        self.assertNotEqual(result["operator_report"], "未经校验的错误文本")
        self.assertIn("UAV_2", result["operator_report"])

        valid = normalize_commander_result({"assignments": [
            {"robot_id": "UAV_2", "task": "撞击 R_F01"},
            {"robot_id": "UAV_3", "task": "撞击 R_G01"},
        ]}, "启动 DEAD")
        valid_tasks = {item["robot_id"]: item["task"] for item in valid["assignments"]}
        self.assertIn("R_F01", valid_tasks["UAV_2"])
        self.assertIn("R_G01", valid_tasks["UAV_3"])

    def test_local_plan_cannot_retarget_or_use_command_post(self):
        self.mission.assign_arm_target("UAV_2", "R_S01")
        for bad_target in ("R_C01", "R_S02"):
            steps = [{"skill": "sead_decoy_strike", "parameters": {"target": bad_target}}]
            self.assertIsNone(validate_plan("UAV_2", steps, self.mission), bad_target)

        valid = validate_plan("UAV_2", [
            {"skill": "sead_decoy_strike", "parameters": {"target": "R_S01"}},
            {"skill": "sead_decoy_strike", "parameters": {"target": "R_S01"}},
        ], self.mission)
        self.assertEqual([step["skill"] for step in valid],
                         ["sead_aru_standby", "sead_decoy_strike"])
        self.assertEqual(valid[1]["parameters"]["target"], "R_S01")
        default = default_plan("UAV_2", self.mission)
        self.assertEqual(default[0]["skill"], "sead_aru_standby")
        self.assertEqual(default[1]["parameters"]["target"], "R_S01")

        # A second-wave reserve cannot invent a strike before receiving a target.
        invalid_reserve = [{"skill": "sead_decoy_strike", "parameters": {"target": "R_F01"}}]
        self.assertIsNone(validate_plan("UAV_4", invalid_reserve, self.mission))
        self.assertEqual([step["skill"] for step in default_plan("UAV_4", self.mission)],
                         ["sead_aru_standby"])

    def test_atomic_claims_and_terminal_impact_gates(self):
        self.mission.assign_arm_target("UAV_2", "R_S01")
        self.assertEqual(self.mission.claim_next("UAV_2"), "R_S01")
        self.assertEqual(self.mission.claim_next("UAV_4"), "R_S02")
        self.assertFalse(self.mission.claim("R_C01", "UAV_6"))
        self.assertFalse(self.mission.try_begin_arm_impact("R_S01", "UAV_2"))
        self.mission.mark_observed("R_S01", 24.3, 121.6, 10.0)
        self.assertTrue(self.mission.try_begin_arm_impact("R_S01", "UAV_2"))
        self.assertFalse(self.mission.try_begin_arm_impact("R_S01", "UAV_3"))
        self.mission.cancel_arm_impact("R_S01", "UAV_2")
        self.assertNotIn("R_S01", self.mission.arm_impact)

        # Trucks skip radar-only nodes and targets already owned by AR-UAVs.
        self.mission.set_preferred("UAV_7", "R_G01")
        self.assertNotIn("UAV_7", self.mission.preferred)
        self.assertEqual(self.mission.claim_next("UAV_7"), "R_C01")

    def test_wave_release_and_claim_cleanup(self):
        self.mission.assign_arm_target("UAV_2", "R_S01")
        self.mission.claim_next("UAV_2")
        self.assertFalse(self.mission.ar_wave_released("UAV_4"))
        self.mission.finish_arm_assignment("UAV_2")
        self.assertFalse(self.mission.ar_wave_released("UAV_4"))
        self.assertNotIn("R_S01", self.mission.claims)
        self.mission.finish_arm_assignment("UAV_3")
        self.assertTrue(self.mission.ar_wave_released("UAV_4"))
        self.assertTrue(self.mission.ar_wave_released("UAV_6"))
        self.assertTrue(self.mission.ar_wave_released("UAV_2"))

    def test_clearance_resume_and_radar_clear_are_independent(self):
        self.assertFalse(self.mission.strike_permitted())
        self.assertTrue(self.mission.grant_clearance("清场"))
        self.assertTrue(self.mission.strike_permitted())
        self.assertTrue(self.mission.order_hold())
        self.assertFalse(self.mission.strike_permitted())
        self.assertTrue(self.mission.grant_clearance("清场"))
        self.assertTrue(self.mission.strike_permitted())
        self.assertFalse(self.mission.radar_clear())
        for node in doctrine.RADAR_TARGET_PRIORITY:
            self.mission.mark_destroyed(node, by="test", sim_time=20.0)
        self.assertTrue(self.mission.radar_clear())
        self.assertFalse(self.mission.all_destroyed())
        self.mission.mark_destroyed("R_C01", by="test", sim_time=21.0)
        self.assertTrue(self.mission.all_destroyed())

    def test_report_facts_use_ar_uav_not_missile_or_suicide_wording(self):
        self.mission.mark_destroyed("R_S01", by="UAV_2", sim_time=20.0)
        facts = _facts_text(self.mission.summary(), self.mission)
        self.assertIn("AR-UAV（反辐射无人机）", facts)
        self.assertNotIn("反辐射自杀无人机", facts)
        self.assertIn("雷达网", facts)

    def test_real_isr_track_marks_are_fresh_and_positioned(self):
        with patch.dict(os.environ, {"AEROWEAVER_AFSIM_RECORD": "0"}):
            adapter = AfsimSeadAdapter()
        adapter.mission = self.mission
        state = adapter._bridge.state
        names = ["R_G01", "R_F01", "R_C01", "R_S01", "R_S02"]
        state.ingest({
            "schema": "aei.afsim.kinematics.v1",
            "seq": 1,
            "sim_time_s": 100.0,
            "entities": [{
                "name": name,
                "platform_index": index,
                "side": "RED",
                "lat_rad": math.radians(24.0 + index / 100),
                "lon_rad": math.radians(121.0 + index / 100),
                "alt_m": 0.0,
                "heading_rad": 0.0,
                "velocity_ned_mps": [0.0, 0.0, 0.0],
            } for index, name in enumerate(names, start=1)],
        })
        state.ingest({
            "schema": "aei.afsim.radar.v2",
            "sim_time_s": 100.0,
            "radar_tracks": [
                {"track_key": "fresh-radar", "target_platform_index": 1,
                 "lat_rad": math.radians(24.01), "lon_rad": math.radians(121.01),
                 "update_time_s": 99.5},
                {"track_key": "stale-radar", "target_platform_index": 2,
                 "lat_rad": math.radians(24.02), "lon_rad": math.radians(121.02),
                 "update_time_s": 80.0},
                {"track_key": "fresh-command", "target_platform_index": 3,
                 "lat_rad": math.radians(24.03), "lon_rad": math.radians(121.03),
                 "update_time_s": 100.0},
            ],
        })
        adapter._refresh_isr_marks(state, 100.0)
        self.assertTrue(self.mission.is_marked("R_G01"))
        self.assertFalse(self.mission.is_marked("R_F01"))
        # CP can be marked for situational awareness but never becomes AR-UAV eligible.
        self.assertTrue(self.mission.is_marked("R_C01"))
        self.assertFalse(doctrine.target_allowed("arm", "R_C01"))
        marked = self.mission.marked_position("R_G01")
        self.assertAlmostEqual(marked[0], 24.01)
        self.assertAlmostEqual(marked[1], 121.01)
        entry = self.mission.marked_nodes["R_G01"]
        self.assertIn("geometric track", entry["source"])
        self.assertEqual(entry["last_marked_sim"], 100.0)
        self.mission.reset("test-dead")
        targets = _targets_snapshot(adapter)
        self.assertEqual(next(item for item in targets if item["target_id"] == "R_G01")["observed"], True)
        self.assertEqual(next(item for item in targets if item["target_id"] == "R_F01")["observed"], False)
        self.assertEqual(next(item for item in targets if item["target_id"] == "R_G01")["status"], "alive")
        self.mission.mark_destroyed("R_G01", by="UAV_4", sim_time=110.0)
        target = next(item for item in _targets_snapshot(adapter) if item["target_id"] == "R_G01")
        self.assertEqual(target["status"], "destroyed")
        self.assertEqual(target["destroyed_by"], "UAV_4")

    def test_target_marked_node_waits_for_real_mark(self):
        class FakeAdapter:
            def __init__(self, mission):
                self.mission = mission

            def world(self):
                return SimpleNamespace(sim_time_s=100.0)

            def unresponsive(self, robot_id):
                return False

            def alive(self, robot_id):
                return True

        ctx = bt.SeadContext(FakeAdapter(self.mission), "UAV_2", "test")
        node = bt.TargetMarked(ctx, "R_S01")
        node.initialise()
        self.assertEqual(node.update(), bt.Status.RUNNING)
        self.mission.mark_observed("R_S01", 24.3, 121.6, 100.0)
        self.assertEqual(node.update(), bt.Status.SUCCESS)
        invalid = bt.TargetMarked(ctx, "R_C01")
        invalid.initialise()
        self.assertEqual(invalid.update(), bt.Status.FAILURE)

    def test_skill_entry_rejects_command_post_before_running_tree(self):
        fake = SimpleNamespace(mission=self.mission, get_active_robot=lambda: "UAV_2")
        from skills.sead_skills import SeadDecoyStrike
        with patch("skills.sead_skills._adapter", return_value=fake):
            result = SeadDecoyStrike().execute({"target": "R_C01"})
        self.assertFalse(result.success)
        self.assertIn("禁止攻击指挥所", result.error_msg)


if __name__ == "__main__":
    unittest.main()
