import math
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from adapters.afsim_adapter import AfsimSeadAdapter
from sead import behavior_tree as bt
from sead import doctrine
from sead.mission import SeadMission
from sead.runtime import (
    _engagements_snapshot,
    _facts_text,
    _targets_snapshot,
    classify_followup,
    default_plan,
    fallback_commander_result,
    normalize_commander_result,
    validate_plan,
)


class DeadDoctrineTests(unittest.TestCase):
    def setUp(self):
        self.mission = SeadMission()
        self.mission.reset("test-dead")

    def test_rtb_order_and_wording(self):
        # 2026-12-07：返航从 ABORT 独立为正式指令——真飞回出生空域并在态势页
        # 同步"返航中"，不再只是释放航路。
        self.assertEqual(classify_followup("返航"), "RTB")
        self.assertEqual(classify_followup("全军回航待命"), "RTB")
        self.assertEqual(classify_followup("中止任务"), "ABORT")
        self.assertEqual(classify_followup("abort"), "ABORT")
        self.mission.assign_arm_target("UAV_2", "R_S01")
        self.assertEqual(self.mission.claim_next("UAV_2"), "R_S01")
        self.mission.order_rtb()
        self.assertTrue(self.mission.rtb)
        self.assertTrue(self.mission.is_recalled("UAV_7"))
        self.assertEqual(self.mission.claims, {})
        self.assertEqual(self.mission.striker_claims, {})
        self.assertEqual(self.mission.paired, {})

    def test_target_policy_and_fallback_cover_all_nodes(self):
        for node in ("R_S01", "R_S02", "R_F01", "R_G01"):
            self.assertTrue(doctrine.target_allowed("arm", node), node)
        self.assertFalse(doctrine.target_allowed("arm", "R_C01"))
        for node in ("R_S01", "R_S02", "R_C01"):
            self.assertTrue(doctrine.target_allowed("striker", node), node)
        # 清场扩权（2026-12-07）：重型战斗机清场后清剿全部残余红方单元，含独立雷达。
        for node in ("R_F01", "R_G01"):
            self.assertTrue(doctrine.target_allowed("striker", node), node)
        self.assertFalse(doctrine.target_allowed("isr", "R_S01"))
        self.assertEqual(set(doctrine.RADAR_TARGET_PRIORITY + doctrine.STRIKER_TARGET_PRIORITY),
                         set(doctrine.NODE_PRIORITY))

        result = fallback_commander_result("启动 DEAD")
        self.assertIn("DEAD", result["operator_report"])
        self.assertIn("AR-UAV", result["operator_report"])
        tasks = {item["robot_id"]: item["task"] for item in result["assignments"]}
        # 集群战法：AR 任务为集群级描述（不写死目标编号），禁止出现 R_C01。
        for robot in doctrine.AR_STRIKE_GROUP:
            self.assertIn("集群", tasks[robot])
            self.assertNotIn("R_C01", tasks[robot])
        self.assertIn("R_S01", tasks["UAV_7"])
        self.assertIn("R_C01", tasks["UAV_8"])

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
        # 集群战法：AR 任务文本一律改写为集群级描述（目标由执行段动态认领）。
        for robot in doctrine.AR_STRIKE_GROUP:
            self.assertIn("集群", tasks[robot])
            self.assertNotIn("R_C01", tasks[robot])
        self.assertNotEqual(result["operator_report"], "未经校验的错误文本")
        self.assertIn("UAV_2", result["operator_report"])

        valid = normalize_commander_result({"assignments": [
            {"robot_id": "UAV_2", "task": "撞击 R_F01"},
            {"robot_id": "UAV_3", "task": "撞击 R_G01"},
        ]}, "启动 DEAD")
        valid_tasks = {item["robot_id"]: item["task"] for item in valid["assignments"]}
        self.assertIn("集群", valid_tasks["UAV_2"])
        self.assertIn("集群", valid_tasks["UAV_3"])

    def test_local_plan_cannot_retarget_or_use_command_post(self):
        # 集群战法：LLM 计划里的 AR 打击步骤一律剔除（目标由执行段动态认领），
        # 只保留/补齐 sead_aru_standby。
        for bad_target in ("R_C01", "R_S01"):
            steps = [{"skill": "sead_decoy_strike", "parameters": {"target": bad_target}}]
            self.assertIsNone(validate_plan("UAV_2", steps, self.mission), bad_target)

        valid = validate_plan("UAV_2", [
            {"skill": "sead_decoy_strike", "parameters": {"target": "R_S01"}},
            {"skill": "sead_decoy_strike", "parameters": {"target": "R_S01"}},
        ], self.mission)
        # 打击步骤被剔除后无剩余 → 返回 None，由 _select_skills 回退默认计划（=[standby]）。
        self.assertIsNone(valid)
        default = default_plan("UAV_2", self.mission)
        self.assertEqual([step["skill"] for step in default], ["sead_aru_standby"])
        default = default_plan("UAV_4", self.mission)
        self.assertEqual([step["skill"] for step in default], ["sead_aru_standby"])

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

        # 认领按机种分表：AR 对 R_S01 的撞击认领不再阻塞战斗机的投弹打击（互补并行）；
        # 清场扩权后战斗机的 preferred 也允许雷达节点。
        self.mission.set_preferred("UAV_7", "R_G01")
        self.assertEqual(self.mission.preferred.get("UAV_7"), "R_G01")
        self.assertEqual(self.mission.claim_next("UAV_7"), "R_G01")
        self.assertEqual(self.mission.striker_claims["R_G01"], "UAV_7")
        self.mission.release_claim("R_G01", "UAV_7")
        self.mission.set_preferred("UAV_7", None)   # 清掉指挥官偏好后按 NODE_PRIORITY 顺序认领
        self.assertEqual(self.mission.claim_next("UAV_7"), "R_S01")
        self.assertEqual(self.mission.striker_claims["R_S01"], "UAV_7")
        self.assertEqual(self.mission.claims["R_S01"], "UAV_2")   # AR 认领位不受影响（分表互补）

    def test_engagement_snapshot_and_shot_registry(self):
        # 态势页交战投影（2026-12-07）：认领/跟进/已发射待评估/撞击在飞四个相位，
        # 已摧毁目标与阵亡飞机不出条目（连线消失=战果）。
        clock = {"sim": 120.0}
        adapter = SimpleNamespace(
            mission=self.mission,
            world=lambda: SimpleNamespace(sim_time_s=clock["sim"]),
            alive=lambda robot_id: True,
        )

        def phase_of(robot, target):
            return next((entry["phase"] for entry in _engagements_snapshot(adapter)
                         if entry["robot"] == robot and entry["target"] == target), None)

        # AR 独占认领 → claimed；进入终端撞击（arm_impact）→ impacting。
        self.mission.assign_arm_target("UAV_2", "R_S01")
        self.assertEqual(self.mission.claim_next("UAV_2"), "R_S01")
        self.assertEqual(phase_of("UAV_2", "R_S01"), "claimed")
        self.mission.mark_observed("R_S01", 24.3, 121.6, 10.0)
        self.assertTrue(self.mission.try_begin_arm_impact("R_S01", "UAV_2"))
        self.assertEqual(phase_of("UAV_2", "R_S01"), "impacting")

        # 战斗机认领 → claimed；开火登记后在 BDA 窗口内 → striking；窗口过期回落 claimed；
        # 补射覆盖旧登记（以最新一发为基准）。
        self.mission.set_preferred("UAV_7", "R_C01")
        self.assertEqual(self.mission.claim_next("UAV_7"), "R_C01")
        self.assertEqual(phase_of("UAV_7", "R_C01"), "claimed")
        self.mission.record_shot("R_C01", "UAV_7", 100.0)
        self.assertEqual(phase_of("UAV_7", "R_C01"), "striking")   # sim=120 ∈ [100, 250)
        clock["sim"] = 260.0
        self.assertEqual(phase_of("UAV_7", "R_C01"), "claimed")    # 超 150 s 待判窗口
        self.mission.record_shot("R_C01", "UAV_7", 259.0)
        self.assertEqual(phase_of("UAV_7", "R_C01"), "striking")
        tables = self.mission.engagement_snapshot()
        self.assertEqual(tables["shots"]["R_C01"], {"robot": "UAV_7", "sim_time": 259.0})

        # 跟进组 → paired；目标被摧毁后两条相关条目（认领者+跟进者）都消失。
        for robot, node in (("UAV_3", "R_S02"), ("UAV_4", "R_F01"), ("UAV_5", "R_G01")):
            self.mission.assign_arm_target(robot, node)
            self.assertEqual(self.mission.claim_next(robot), node)
        self.assertEqual(self.mission.pair_follow_target("UAV_6"), "R_S01")
        self.assertEqual(phase_of("UAV_6", "R_S01"), "paired")
        self.mission.mark_destroyed("R_S01", by="UAV_2", sim_time=130.0)
        entries = _engagements_snapshot(adapter)
        self.assertFalse(any(entry["target"] == "R_S01" for entry in entries))

        # 阵亡飞机（模拟 adapter.alive=False）不出条目，其余认领不受影响。
        adapter.alive = lambda robot_id: robot_id != "UAV_6"
        entries = _engagements_snapshot(adapter)
        self.assertFalse(any(entry["robot"] == "UAV_6" for entry in entries))
        self.assertEqual(phase_of("UAV_3", "R_S02"), "claimed")
        self.assertEqual(phase_of("UAV_7", "R_C01"), "striking")

    def test_freed_ar_uav_retargets_surviving_radar(self):
        # 集群战法（2026-12-07 修复）：本机认领的目标被友机先摧毁后，arm_targets 里
        # 的上一认领即作废，本机必须能改打其余存活雷达——此前它被当作"明确指派"
        # 而永远领不到目标（战斗机清场扩权后会与 AR 共打同一雷达，此情形更常见）。
        self.mission.assign_arm_target("UAV_2", "R_S01")
        self.assertEqual(self.mission.claim_next("UAV_2"), "R_S01")
        for robot, node in (("UAV_3", "R_S02"), ("UAV_4", "R_F01"), ("UAV_5", "R_G01")):
            self.assertEqual(self.mission.claim_next(robot), node)
        self.assertEqual(self.mission.pair_follow_target("UAV_6"), "R_S01")
        # R_S01 被战斗机战果摧毁：UAV_2（认领者）与 UAV_6（跟进者）都失去目标。
        self.mission.mark_destroyed("R_S01", by="UAV_7", sim_time=200.0)
        self.mission.release_claim("R_S01", "UAV_2")
        self.assertIsNone(self.mission.claim_next("UAV_2"))   # 暂无可领：三部存活雷达均被友机认领
        # UAV_4 被击落 → R_F01 存活且无人认领：UAV_2 立即接管，UAV_6 随后接不到（已归属）。
        self.mission.finish_arm_assignment("UAV_4")
        self.assertEqual(self.mission.claim_next("UAV_2"), "R_F01")
        self.assertEqual(self.mission.claims["R_F01"], "UAV_2")
        self.assertEqual(self.mission.arm_target("UAV_2"), "R_F01")

    def test_post_mission_hold_keeps_rtb_lease(self):
        # 任务完成后的返航（2026-12-07 修复）：保持循环 0.5s 一拍，对已召回飞机会
        # 释放外部航路——返航空路（owner="rtb"）已装好时必须原样保留，否则刚下达
        # 的返航被撤掉、飞机回落场景默认航线。
        from sead.runtime import _post_mission_hold

        class HoldAdapter:
            def __init__(self, mission):
                self.mission = mission
                self.leases = {"UAV_7": {"owner": "rtb"}, "UAV_8": {"owner": "post_mission_hold"}}
                self.released = []

            def position_of(self, robot_id):
                return None if robot_id == "UAV_1" else {"lat_deg": 24.22, "lon_deg": 121.05, "heading_deg": 90.0}

            def sim_alive(self):
                return True

            def lease_status(self, robot_id):
                return dict(self.leases.get(robot_id) or {})

            def release(self, robot_id=None):
                self.released.append(robot_id)

        self.mission.reset("test-hold")
        self.mission.finish_mission()            # 全部节点已摧毁：保持循环运行、hold_stop 未置位
        adapter = HoldAdapter(self.mission)
        self.mission.recall("UAV_7")
        self.mission.recall("UAV_8")
        timer = threading.Timer(0.8, self.mission.hold_stop.set)
        timer.start()
        try:
            _post_mission_hold({"adapter": lambda: adapter}, "test-hold")
        finally:
            timer.cancel()
        self.assertIn("UAV_8", adapter.released)      # 旧待机航路照常释放
        self.assertNotIn("UAV_7", adapter.released)   # 已装好的返航空路保留

    def test_world_snapshot_carries_engagements(self):
        # 交战投影必须随 world_state 下发（2026-12-07 修复）：快照按固定字段拼装，
        # 曾漏掉 engagements——遥测写进了世界模型，态势页连线却永远收不到数据。
        from app.state import AppState
        from memory.world_model import WorldModel

        app_state = AppState()
        app_state.world_model = WorldModel()
        app_state.world_model.update_world_state({
            "robots": {"UAV_2": {"position": [1.0, 2.0, -7.0]}},
            "targets": [{"target_id": "R_S01", "status": "alive"}],
            "engagements": [{"robot": "UAV_2", "target": "R_S01", "role": "arm", "phase": "claimed"}],
        })
        snapshot = app_state.get_world_snapshot()
        self.assertEqual(snapshot["engagements"], [{
            "robot": "UAV_2", "target": "R_S01", "role": "arm", "phase": "claimed"}])
        self.assertEqual(snapshot["robots"]["UAV_2"]["position"], [1.0, 2.0, -7.0])
        self.assertEqual(snapshot["targets"][0]["target_id"], "R_S01")

    def test_follow_promotion_takes_over_stale_claim(self):
        # 跟进修补落地（2026-12-08）：登记认领者不在位（认领未及释放的战损窗口）
        # 时，跟进到跟前的 UAV_6 晋升接管认领并可进入撞击；非跟进者不能晋升。
        for robot, node in (("UAV_2", "R_S01"), ("UAV_3", "R_S02"),
                            ("UAV_4", "R_F01"), ("UAV_5", "R_G01")):
            self.mission.assign_arm_target(robot, node)
            self.assertEqual(self.mission.claim_next(robot), node)
        self.mission.mark_observed("R_S01", 24.30, 121.633, 100.0)
        self.assertEqual(self.mission.pair_follow_target("UAV_6"), "R_S01")
        self.assertTrue(self.mission.promote_follow_claim("R_S01", "UAV_6"))
        self.assertEqual(self.mission.claims["R_S01"], "UAV_6")
        self.assertNotIn("UAV_6", self.mission.paired)
        self.assertEqual(self.mission.arm_target("UAV_6"), "R_S01")
        self.assertTrue(self.mission.try_begin_arm_impact("R_S01", "UAV_6"))
        # 晋升后不再具备跟进身份：不能二次晋升别的目标
        self.assertFalse(self.mission.promote_follow_claim("R_S02", "UAV_6"))
        # 已毁目标不可晋升
        self.mission.mark_destroyed("R_F01", by="UAV_7", sim_time=120.0)
        self.mission.release_claim("R_F01", "UAV_4")
        self.assertFalse(self.mission.promote_follow_claim("R_F01", "UAV_4"))

    def _impact_fixture(self, owner_alive):
        """跟进机 Impact 复核的公共夹具：4 雷达被认领 + UAV_6 跟进 R_S01。"""
        class FakeAdapter:
            def __init__(self, mission):
                self.mission = mission

            def world(self):
                return SimpleNamespace(sim_time_s=100.0, was_removed=lambda n: False,
                                       was_killed=lambda n: False)

            def position_of(self, robot_id):
                return {"lat_deg": 24.30, "lon_deg": 121.63, "alt_m": 7000.0,
                        "velocity_ned_mps": [0.0, 0.0, 0.0]}

            def alive(self, robot_id):
                return owner_alive(robot_id)

            def unresponsive(self, robot_id):
                return False

            def route_error(self, robot_id):
                return ""

            def say(self, robot_id, text):
                pass

            def call_script(self, robot_id, method, argument):
                return {"status": "OK"}

        for robot, node in (("UAV_2", "R_S01"), ("UAV_3", "R_S02"),
                            ("UAV_4", "R_F01"), ("UAV_5", "R_G01")):
            self.mission.assign_arm_target(robot, node)
            self.mission.claim_next(robot)
        self.mission.mark_observed("R_S01", 24.30, 121.633, 100.0)
        self.mission.pair_follow_target("UAV_6")
        return FakeAdapter(self.mission)

    def test_impact_promotes_paired_follower_when_owner_gone(self):
        # 认领者 UAV_2 已不在位（alive=False）：Impact 复核前晋升接管，撞击照常执行。
        adapter = self._impact_fixture(lambda robot_id: robot_id != "UAV_2")
        ctx = bt.SeadContext(adapter, "UAV_6", "test")
        node = bt.Impact(ctx, "R_S01")
        node.initialise()
        self.assertEqual(node.update(), bt.Status.RUNNING)   # 晋升 + AwImpact 受理
        self.assertEqual(self.mission.claims["R_S01"], "UAV_6")
        self.assertEqual(self.mission.arm_impact["R_S01"], "UAV_6")
        self.assertNotIn("UAV_6", self.mission.paired)

    def test_impact_defers_to_healthy_claim_owner(self):
        # 认领者健康在飞：不晋升（所有者优先生效），跟进机照旧被所有权复核拒绝。
        adapter = self._impact_fixture(lambda robot_id: True)
        ctx = bt.SeadContext(adapter, "UAV_6", "test")
        node = bt.Impact(ctx, "R_S01")
        node.initialise()
        self.assertEqual(node.update(), bt.Status.FAILURE)
        self.assertIn("未通过雷达类型、ISR 标记或撞击所有权复核", ctx.message)
        self.assertEqual(self.mission.claims["R_S01"], "UAV_2")
        self.assertNotIn("R_S01", self.mission.arm_impact)

    def test_fly_to_marked_stands_down_when_teammate_impact_in_flight(self):
        # 友机撞击已在飞：跟进机不再陪跑突防，FlyToMarked 立即劝退（2026-12-08）。
        class FakeAdapter:
            def __init__(self, mission):
                self.mission = mission

            def world(self):
                return SimpleNamespace(sim_time_s=100.0)

            def position_of(self, robot_id):
                return {"lat_deg": 24.30, "lon_deg": 121.40, "alt_m": 7000.0,
                        "velocity_ned_mps": [0.0, 300.0, 0.0]}

            def alive(self, robot_id):
                return True

            def unresponsive(self, robot_id):
                return False

            def route_error(self, robot_id):
                return ""

        self.mission.mark_observed("R_S01", 24.30, 121.633, 100.0)
        self.mission.arm_impact["R_S01"] = "UAV_2"
        adapter = FakeAdapter(self.mission)
        ctx = bt.SeadContext(adapter, "UAV_6", "test")
        node = bt.FlyToMarked(ctx, "R_S01")
        node.initialise()
        self.assertEqual(node.update(), bt.Status.FAILURE)
        self.assertIn("由友机撞击在飞", ctx.message)
        # 本机自己的撞击在飞不受影响（沿用原放行路径：距标记 3 km 内直接进终端）
        self.mission.arm_impact["R_S01"] = "UAV_6"
        near = FakeAdapter(self.mission)
        near.position_of = lambda robot_id: {"lat_deg": 24.30, "lon_deg": 121.633,
                                             "alt_m": 7000.0, "velocity_ned_mps": [0.0, 300.0, 0.0]}
        node2 = bt.FlyToMarked(bt.SeadContext(near, "UAV_6", "test"), "R_S01")
        node2.initialise()
        self.assertEqual(node2.update(), bt.Status.SUCCESS)

    def test_post_clearance_mopup_covers_surviving_radars(self):
        # 用户场景（2026-12-07）：反辐射机群未能摧毁全部雷达时，清场后重型战斗机
        # 依序清剿全部残余红方单元（含独立雷达），直到红方全灭才无目标可认领。
        self.mission.mark_destroyed("R_S01", "UAV_2")
        self.mission.mark_destroyed("R_S02", "UAV_3")
        self.assertEqual(self.mission.claim_next("UAV_7"), "R_F01")
        self.assertEqual(self.mission.striker_claims["R_F01"], "UAV_7")
        self.mission.mark_destroyed("R_F01", "UAV_7")
        self.mission.release_claim("R_F01", "UAV_7")
        self.assertEqual(self.mission.claim_next("UAV_7"), "R_C01")
        self.assertEqual(self.mission.claim_next("UAV_8"), "R_G01")
        self.mission.mark_destroyed("R_C01", "UAV_7")
        self.mission.mark_destroyed("R_G01", "UAV_8")
        self.mission.release_claim("R_C01", "UAV_7")
        self.mission.release_claim("R_G01", "UAV_8")
        self.assertIsNone(self.mission.claim_next("UAV_7"))
        self.assertTrue(self.mission.all_destroyed())

    def test_cluster_release_and_claim_cleanup(self):
        # 集群放行信号 = 任一存活雷达目标已被 ISR 标记（波次机制已废除）。
        self.assertFalse(self.mission.any_marked_radar())
        self.mission.assign_arm_target("UAV_2", "R_S01")
        self.mission.claim_next("UAV_2")
        self.assertFalse(self.mission.any_marked_radar())
        self.mission.mark_observed("R_S01", 24.3, 121.6, 10.0)
        self.assertTrue(self.mission.any_marked_radar())
        # finish_arm_assignment 释放无撞击在飞的认领。
        self.mission.finish_arm_assignment("UAV_2")
        self.assertNotIn("R_S01", self.mission.claims)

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
                # 真实地面航迹带地形海拔（R_G01 处 ~600 m，2026-12-07 实测）：
                # 高度门限 3500 m 必须放行它、只拦 5000 m 以上的我方飞机幻影。
                {"track_key": "fresh-radar", "target_platform_index": 1,
                 "lat_rad": math.radians(24.33), "lon_rad": math.radians(121.66),
                 "alt_m": 600.0, "update_time_s": 99.5},
                {"track_key": "stale-radar", "target_platform_index": 2,
                 "lat_rad": math.radians(24.35), "lon_rad": math.radians(121.68),
                 "alt_m": 0.0, "update_time_s": 80.0},
                {"track_key": "fresh-command", "target_platform_index": 3,
                 "lat_rad": math.radians(24.32), "lon_rad": math.radians(121.67),
                 "alt_m": 0.0, "update_time_s": 100.0},
                # 幻影航迹拒收（2026-12-07 事故形态）：红方传感器跟踪我方飞机时，
                # 航迹索引可能错误指向红方节点——7000 m 高空的"R_F01"和偏离冻结
                # 几何 80 km 的"R_F01"都是错误关联，绝不能落成标记。
                {"track_key": "phantom-airborne", "target_platform_index": 2,
                 "lat_rad": math.radians(24.35), "lon_rad": math.radians(121.68),
                 "alt_m": 7000.0, "update_time_s": 100.0},
                {"track_key": "phantom-far", "target_platform_index": 2,
                 "lat_rad": math.radians(24.35), "lon_rad": math.radians(122.60),
                 "alt_m": 0.0, "update_time_s": 100.0},
            ],
        })
        adapter._refresh_isr_marks(state, 100.0)
        self.assertTrue(self.mission.is_marked("R_G01"))
        self.assertFalse(self.mission.is_marked("R_F01"))
        # CP can be marked for situational awareness but never becomes AR-UAV eligible.
        self.assertTrue(self.mission.is_marked("R_C01"))
        self.assertFalse(doctrine.target_allowed("arm", "R_C01"))
        marked = self.mission.marked_position("R_G01")
        self.assertAlmostEqual(marked[0], 24.33)
        self.assertAlmostEqual(marked[1], 121.66)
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
