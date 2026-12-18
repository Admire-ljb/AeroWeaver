# -*- coding: utf-8 -*-
"""实验指标后端双钟事件契约测试（2026-12-11）。

覆盖 DESIGN.md §2 事件规范：engagement（claim/impact/cancel_impact/release/reassign/shot）、
plan（seed_applied/seed_fallback/seed_skipped）、order（clearance/hold/rtb/abort/recall/confirm）
的 wall + sim_time_s 双钟与 action/node/robot 结构化字段，以及 observe_sim_time 兜底、
events_tail 拷贝语义、agent_ctx 的每机 replans 字段。
"""

from types import SimpleNamespace
import threading
import time

from sead import agent_ctx, doctrine
from sead.mission import SeadMission


def _mission() -> SeadMission:
    mission = SeadMission()
    mission.reset("test-experiment-events")
    return mission


def _events(mission: SeadMission, kind: str, action: str | None = None) -> list[dict]:
    events = mission.events_tail(limit=200, kind=kind)
    if action is None:
        return events
    return [event for event in events if event.get("action") == action]


def _last(mission: SeadMission, kind: str, action: str | None = None) -> dict:
    matches = _events(mission, kind, action)
    assert matches, f"缺少事件 kind={kind!r} action={action!r}；实际={mission.events_tail(20)}"
    return matches[-1]


# ── engagement：claim / impact / cancel_impact / release / reassign / shot ─────────


def test_engagement_events_carry_action_node_robot_and_double_clock():
    mission = _mission()
    mission.observe_sim_time(63.4)

    # 初始受领不落 reassign（只有"改派"才是变更轨迹）。
    assert mission.assign_arm_target("UAV_2", "R_S01")
    assert _events(mission, "engagement", "reassign") == []

    before = time.time()
    assert mission.claim_next("UAV_2", sim_time=63.4) == "R_S01"
    claim = _last(mission, "engagement", "claim")
    assert claim["node"] == "R_S01"
    assert claim["robot"] == "UAV_2"
    assert claim["sim_time_s"] == 63.4
    assert isinstance(claim["wall"], float) and before - 1.0 <= claim["wall"] <= time.time() + 1.0

    # 重复认领同目标不再记账（认领簿没有变动）。
    claim_count = len(_events(mission, "engagement", "claim"))
    assert mission.claim("R_S01", "UAV_2", sim_time=64.0)
    assert len(_events(mission, "engagement", "claim")) == claim_count

    # 改派：旧目标 R_S01 → 新目标 R_S02。
    assert mission.assign_arm_target("UAV_2", "R_S02", sim_time=64.5)
    reassign = _last(mission, "engagement", "reassign")
    assert (reassign["node"], reassign["robot"], reassign["sim_time_s"]) == ("R_S02", "UAV_2", 64.5)

    spec = doctrine.NODES["R_S01"]
    mission.mark_observed("R_S01", spec["lat"], spec["lon"], sim_time=70.0)
    assert mission.try_begin_arm_impact("R_S01", "UAV_2", sim_time=71.5)
    impact = _last(mission, "engagement", "impact")
    assert (impact["action"], impact["node"], impact["robot"], impact["sim_time_s"]) == (
        "impact", "R_S01", "UAV_2", 71.5)

    mission.cancel_arm_impact("R_S01", "UAV_2", sim_time=72.0)
    cancel = _last(mission, "engagement", "cancel_impact")
    assert (cancel["node"], cancel["robot"], cancel["sim_time_s"]) == ("R_S01", "UAV_2", 72.0)

    # 释放：不显式给 sim_time 时回退最近一次 observe_sim_time()。
    mission.observe_sim_time(73.0)
    mission.release_claim("R_S01", "UAV_2")
    release = _last(mission, "engagement", "release")
    assert (release["node"], release["robot"], release["sim_time_s"]) == ("R_S01", "UAV_2", 73.0)

    # 战斗机打击链：shot 自带 sim_time（BDA 窗口基准）。
    mission.record_shot("R_C01", "UAV_7", 100.04)
    shot = _last(mission, "engagement", "shot")
    assert (shot["action"], shot["node"], shot["robot"]) == ("shot", "R_C01", "UAV_7")
    assert shot["sim_time_s"] == 100.04
    assert "wall" in shot and "text" in shot


# ── plan：seed_applied / seed_fallback / seed_skipped ────────────────────────────


def test_plan_seed_events_applied_fallback_and_skipped():
    from sead.runtime import _seed_preplan_with_events

    mission = _mission()
    mission.observe_sim_time(30.0)

    applied = _seed_preplan_with_events(
        mission,
        {"UAV_2": "R_S01", "UAV_7": "R_C01", "UAV_4": "R_S02"},
        lambda robot: robot != "UAV_4",           # 开机即死的飞机被存活过滤
    )
    assert applied == {"UAV_2": "R_S01", "UAV_7": "R_C01"}

    applied_events = _events(mission, "plan", "seed_applied")
    assert {(event["robot"], event["node"]) for event in applied_events} == {
        ("UAV_2", "R_S01"), ("UAV_7", "R_C01")}
    assert all(event["sim_time_s"] == 30.0 for event in applied_events)

    skipped = _events(mission, "plan", "seed_skipped")
    assert len(skipped) == 1
    assert (skipped[0]["robot"], skipped[0]["node"]) == ("UAV_4", "R_S02")
    assert skipped[0]["reason"] == "platform_dead"
    assert skipped[0]["sim_time_s"] == 30.0

    # 未标记超时回退（默认 reason）。
    mission.seed_fallback("UAV_2")
    fallback = _last(mission, "plan", "seed_fallback")
    assert (fallback["robot"], fallback["node"]) == ("UAV_2", "R_S01")
    assert fallback["reason"] == "unmarked_timeout"
    assert fallback["sim_time_s"] == 30.0

    # 预案目标先被友机摧毁的回退：reason 区分，便于指标分开计数。
    mission.seed_preplan({"UAV_3": "R_S02"})
    mission.seed_fallback("UAV_3", sim_time=41.0, reason="seed_target_destroyed")
    destroyed = _last(mission, "plan", "seed_fallback")
    assert (destroyed["robot"], destroyed["node"], destroyed["sim_time_s"]) == (
        "UAV_3", "R_S02", 41.0)
    assert destroyed["reason"] == "seed_target_destroyed"


# ── bda / sensor：既有事件补结构化字段（B 采集器不再靠中文文本匹配） ─────────────


def test_bda_and_sensor_events_carry_structured_fields():
    mission = _mission()
    spec = doctrine.NODES["R_S01"]

    assert mission.mark_observed("R_S01", spec["lat"], spec["lon"], sim_time=70.0)
    sensor = _last(mission, "sensor")
    assert (sensor["action"], sensor["node"], sensor["sim_time_s"]) == ("isr_mark", "R_S01", 70.0)
    assert "ISR 几何航迹标记 R_S01" in sensor["text"]      # text 保持原样

    # 重复标记不重复落事件（既有语义不变）。
    assert mission.mark_observed("R_S01", spec["lat"], spec["lon"], sim_time=71.0) is False
    assert len(_events(mission, "sensor")) == 1

    assert mission.mark_destroyed("R_S01", by="UAV_2", sim_time=80.0)
    bda = _last(mission, "bda")
    assert (bda["action"], bda["node"], bda["robot"], bda["sim_time_s"]) == (
        "destroy", "R_S01", "UAV_2", 80.0)
    assert "确认摧毁" in bda["text"] and "UAV_2" in bda["text"]

    # 重复 BDA 不重复落事件。
    assert mission.mark_destroyed("R_S01", by="UAV_7", sim_time=81.0) is False
    assert len(_events(mission, "bda")) == 1


# ── order：规则指令补 sim/action ────────────────────────────────────────────────


def test_order_events_carry_sim_time_and_action():
    mission = _mission()

    mission.observe_sim_time(40.0)
    assert mission.grant_clearance("清场")
    mission.observe_sim_time(41.0)
    assert mission.order_hold()
    mission.observe_sim_time(42.0)
    assert mission.order_rtb()
    mission.observe_sim_time(43.0)
    mission.order_abort()

    orders = _events(mission, "order")
    observed = [(event["action"], event["sim_time_s"]) for event in orders]
    assert observed == [("clearance", 40.0), ("hold", 41.0), ("rtb", 42.0),
                        ("abort", 43.0)]
    assert all(isinstance(event["wall"], float) for event in orders)

    # 重复暂停不是新指令：不落第二条 hold 事件。
    assert mission.order_hold() is False
    assert len(_events(mission, "order", "hold")) == 1

    # 单机返航（rtb 已全体召回，单机指令要用新黑板验证）。
    recalled = _mission()
    recalled.observe_sim_time(44.0)
    assert recalled.recall("UAV_7")
    recall = _last(recalled, "order", "recall")
    assert (recall["robot"], recall["sim_time_s"]) == ("UAV_7", 44.0)
    assert isinstance(recall["wall"], float)


def test_confirm_event_survives_mission_reset_and_is_readable(monkeypatch):
    """确认事件必须在 _start_mission 的 sead.reset() 之后落盘（否则被清空）。

    走真实 confirm_pending_plan + _start_mission（执行/监督线程打桩），断言
    mission 启动后 events_tail 仍能读到 action=confirm 且带 wall+sim+任务描述。
    """
    import sead.runtime as rt

    mission = _mission()
    mission.log("旧任务残留事件", kind="info")
    mission.observe_sim_time(55.5)
    previous_mission_id = mission.mission_id

    class _Contexts:
        def establish_links(self, robot_ids, mission_id):
            return []

        def append_history(self, robot_id, role, text):
            pass

    class _Progress:
        def start(self, **kwargs):
            self.started = kwargs

        def set_status(self, *args, **kwargs):
            pass

    state = SimpleNamespace(
        _ai_stop_event=threading.Event(),
        agent_contexts=_Contexts(),
        mission_progress=_Progress(),
        push_log=lambda *args, **kwargs: None,
    )
    adapter = SimpleNamespace(
        mission=mission,
        clear_unresponsive=lambda: None,
        begin_mission_control=lambda: None,
        alive=lambda robot_id: True,
        sim_alive=lambda: True,
    )
    hooks = {
        "state": state,
        "adapter": lambda: adapter,
        "set_mode": lambda *args, **kwargs: None,
        "emit": lambda *args, **kwargs: None,
        "emit_progress": lambda *args, **kwargs: None,
        "mission_active": lambda: False,
        "commander_reply": lambda *args, **kwargs: None,
        "system_status": lambda: {},
    }
    # 只验证黑板事件：不启动真实逐机执行/监督线程。
    monkeypatch.setattr(rt, "_run_assignment", lambda *args, **kwargs: None)
    monkeypatch.setattr(rt, "_supervise", lambda *args, **kwargs: None)
    monkeypatch.setattr(rt, "_PENDING_PLAN", {
        "result": {
            "assignments": [{"robot_id": "UAV_1", "task": "前沿侦察"}],
            "description": "DEAD 打击预案 A",
            "operator_report": "战报",
            "target_plan": {"UAV_2": "R_S01"},
        },
        "message": "启动 DEAD",
        "display_message": "启动 DEAD",
        "sid": "",
    })

    rt.confirm_pending_plan(hooks, approved=True)

    assert mission.mission_id and mission.mission_id != previous_mission_id
    events = mission.events_tail(limit=200)
    assert not any(event["text"] == "旧任务残留事件" for event in events)  # reset 已清旧事件
    confirm = [event for event in events
               if event.get("kind") == "order" and event.get("action") == "confirm"]
    assert len(confirm) == 1
    assert "DEAD 打击预案 A" in confirm[0]["text"]
    assert confirm[0]["sim_time_s"] == 55.5
    assert isinstance(confirm[0]["wall"], float)


# ── 双钟地基：observe_sim_time / _log(extra) / events_tail 拷贝 ─────────────────


def test_observe_sim_time_backfills_only_when_event_has_no_sim_time():
    mission = _mission()

    mission.log("观测前", kind="info")
    assert mission.events_tail(1, "info")[-1]["sim_time_s"] is None

    mission.observe_sim_time(12.34)
    mission.log("观测后", kind="info")
    # 不圆整（2026-12-14）：仿真钟保留原值，显示精度交给消费方。
    assert mission.events_tail(1, "info")[-1]["sim_time_s"] == 12.34

    mission.log("显式优先", sim_time=99.96, kind="info")
    assert mission.events_tail(1, "info")[-1]["sim_time_s"] == 99.96

    # 脏值（None/字符串/NaN/inf）不得污染兜底值。
    for bad in (None, "x", "nan", float("nan"), float("inf"), float("-inf")):
        mission.observe_sim_time(bad)
    mission.log("兜底仍在", kind="info")
    assert mission.events_tail(1, "info")[-1]["sim_time_s"] == 12.34


def test_log_merges_extra_keys_and_events_tail_returns_copies():
    mission = _mission()
    mission._log("engagement", "UAV_2 认领 R_S01", sim_time=10.0,
                 action="claim", node="R_S01", robot="UAV_2", reason="unit")

    event = mission.events_tail(1)[0]
    assert event["action"] == "claim"
    assert event["node"] == "R_S01"
    assert event["robot"] == "UAV_2"
    assert event["reason"] == "unit"
    assert event["sim_time_s"] == 10.0

    event["text"] = "被外部改写"
    assert mission.events_tail(1)[0]["text"] == "UAV_2 认领 R_S01"


# ── 每机重规划：agent_ctx replans 字段 + 执行器 fail-safe 事件 helper ────────────


def test_agent_ctx_records_replans_without_breaking_execution_status():
    agent_ctx.reset()
    try:
        agent_ctx.record_execution("UAV_2", skill="fly_to", status="running")
        agent_ctx.record_execution("UAV_2", skill="fly_to", status="done",
                                   summary="到达", replans=2)
        execution = agent_ctx.snapshot("UAV_2")["execution"]
        assert execution["replans"] == 2
        assert execution["status"] == "done"
        assert execution["summary"] == "到达"

        # None 不更新；负值/脏值按 0，且不抛。
        agent_ctx.record_execution("UAV_2", skill="fly_to", status="done")
        assert agent_ctx.snapshot("UAV_2")["execution"]["replans"] == 2
        agent_ctx.record_execution("UAV_3", skill="x", status="done", replans=-5)
        assert agent_ctx.snapshot("UAV_3")["execution"]["replans"] == 0
        agent_ctx.record_execution("UAV_3", skill="x", status="done", replans="bad")
        assert agent_ctx.snapshot("UAV_3")["execution"]["replans"] == 0
    finally:
        agent_ctx.reset()


def test_replan_event_helper_writes_kind_replan_and_never_raises(monkeypatch):
    from app.services import task_runner

    mission = _mission()
    mission.observe_sim_time(88.0)
    monkeypatch.setattr("adapters.adapter_manager.get_primary_adapter",
                        lambda: SimpleNamespace(mission=mission))
    task_runner._log_sead_event(
        "replan", "UAV_2 第 1/3 次重规划：fly_to 失败（超时）",
        robot="UAV_2", attempt=1, reason="step_failed", failed_step="fly_to", error="超时")
    event = mission.events_tail(1, "replan")[-1]
    assert event["kind"] == "replan"
    assert (event["robot"], event["attempt"]) == ("UAV_2", 1)
    assert event["sim_time_s"] == 88.0
    assert isinstance(event["wall"], float)

    # 无适配器 / 适配器无黑板 / 取适配器抛错：全部静默，绝不抛进执行流程。
    monkeypatch.setattr("adapters.adapter_manager.get_primary_adapter", lambda: None)
    task_runner._log_sead_event("replan", "no adapter")
    monkeypatch.setattr("adapters.adapter_manager.get_primary_adapter",
                        lambda: SimpleNamespace())     # 没有 mission 属性
    task_runner._log_sead_event("replan", "no mission")

    def _boom():
        raise RuntimeError("adapter manager down")

    monkeypatch.setattr("adapters.adapter_manager.get_primary_adapter", _boom)
    task_runner._log_sead_event("replan", "boom")
