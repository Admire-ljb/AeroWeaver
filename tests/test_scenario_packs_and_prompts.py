"""Tests for ScenarioPack multi-scenario architecture and prompt/context hygiene."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.services import registries, task_runner
from app.state import state
from brain.chat_mode import unified_chat
from brain.commander import handle_global_input
from runtime.exector import ExecutionResult
from scenarios.registry import get_scenario_pack, list_scenario_packs, resolve_active_scenario_id
from sead import agent_ctx, doctrine, runtime as sead_runtime
from sead.mission import SeadMission
from skills.skill_loader import build_skill_summary


class _CaptureClient:
    def __init__(self, reply: str):
        self.reply = reply
        self.calls: list[dict] = []

    def chat(self, messages, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        return self.reply


def test_scenario_packs_register_dead_and_sead_and_resolve(monkeypatch):
    packs = list_scenario_packs()
    assert {"dead", "sead"} <= set(packs)

    monkeypatch.setenv("AEROWEAVER_SCENARIO", "auto")
    assert resolve_active_scenario_id("启动 SEAD 任务，压制敌方防空雷达") == "sead"
    assert resolve_active_scenario_id("启动 DEAD 任务，摧毁全部红方防空节点") == "dead"

    monkeypatch.setenv("AEROWEAVER_SCENARIO", "sead")
    assert get_scenario_pack().short_name == "SEAD"


def test_commander_prompt_merges_roe_without_conflict_and_supports_sead(monkeypatch):
    monkeypatch.setenv("AEROWEAVER_SCENARIO", "sead")
    pack = get_scenario_pack()
    brief = sead_runtime.commander_brief(None, scenario_id="sead")
    client = _CaptureClient(json.dumps({
        "type": "mission",
        "description": "压制敌方防空雷达网",
        "assignments": [{"robot_id": "UAV_1", "task": "前沿巡逻标记活动雷达"}],
    }))
    robots = {rid: {"position": [0, 0, -5], "battery": 100, "status": "idle"} for rid in doctrine.ROBOT_IDS}

    handle_global_input(
        "启动 SEAD 任务", [], client, robots,
        force_mission=True, domain_brief=brief, scenario_pack=pack, brief_text=brief,
    )

    system = client.calls[0]["messages"][0]["content"]
    assert "SEAD（压制敌方防空）" in system
    assert "交战与任务分解规则" in system
    assert "简报与本规则的冲突以简报为准" not in system
    assert "DEAD（摧毁敌方防空）任务只返回 JSON" not in system


def test_skill_summary_tactical_mode_keeps_full_desc_and_filters_noise():
    reg, _ = registries._build_sead_registry("UAV_2", "UAV")
    catalog = reg.get_skill_catalog()
    names = {item["name"] for item in catalog}
    assert "create_composite_skill" not in names
    assert "alert" not in names
    assert "ask_user" not in names
    assert "update_map" not in names

    tactical_summary = build_skill_summary(
        catalog, max_desc_chars=0, allowed_names={"sead_aru_standby", "sead_decoy_strike"}, include_soft=False
    )
    assert "..." not in tactical_summary
    assert "sead_aru_standby" in tactical_summary
    assert "sead_decoy_strike" in tactical_summary
    assert "report(" not in tactical_summary


def test_unified_chat_plan_only_has_no_airsim_rescue_pollution():
    pack = get_scenario_pack("dead")
    client = _CaptureClient('{"plan": [{"step": 1, "skill": "sead_aru_standby", "parameters": {}}]}')

    result = unified_chat(
        "受领任务：随集群东进集结", [], client,
        skill_table="  sead_aru_standby(无参数) -- 集结编队",
        world_state_str="UAV_2: 位置=(北9.47km, 东-18.94km), 高度=5.16km",
        robot_id="UAV_2",
        plan_only=True,
        scenario_pack=pack,
        robot_role="arm",
    )

    assert result["type"] == "plan"
    system = client.calls[0]["messages"][0]["content"]
    assert "搜救任务" not in system
    assert "observe" not in system
    assert "mark_location" not in system
    assert "先简要说明你的计划思路" not in system
    assert client.calls[0]["kwargs"]["max_tokens"] >= 300


def test_sead_select_skills_omits_budget_noise_and_preserves_llm_source(monkeypatch):
    monkeypatch.setenv("AEROWEAVER_SCENARIO", "dead")
    agent_ctx.reset()
    mission = SeadMission()
    mission.reset("m-1", scenario_id="dead")
    fake_adapter = SimpleNamespace(
        mission=mission,
        alive=lambda rid: True,
        begin_mission_control=lambda: None,
        clear_unresponsive=lambda: None,
    )
    captured = {}

    def fake_agent_plan(robot_id, directive, **kwargs):
        captured["directive"] = directive
        captured["kwargs"] = kwargs
        return {"type": "plan", "text": "收到", "plan": [{"step": 1, "skill": "sead_aru_standby", "parameters": {}}]}

    hooks = {
        "state": SimpleNamespace(
            agent_contexts=SimpleNamespace(update_task=lambda *a, **k: None),
            mission_progress=SimpleNamespace(
                mission_id=lambda: "m-1",
                movement_budget=lambda mid: 15.0,
                record_decision=lambda *a, **k: None,
                record_plan=lambda *a, **k: None,
            ),
            push_log=lambda *a, **k: None,
        ),
        "adapter": lambda: fake_adapter,
        "agent_plan": fake_agent_plan,
        "emit_progress": lambda *a, **k: None,
    }

    steps, source = sead_runtime._select_skills(hooks, "UAV_2", "随集群东进集结", peers=doctrine.ROBOT_IDS)
    assert source == "llm"
    assert steps == [{"step": 1, "skill": "sead_aru_standby", "robot": "UAV_2", "parameters": {}}]
    assert "15.0 m" not in captured["directive"]
    assert "友机编成：" in captured["directive"]
    assert captured["kwargs"]["plan_only"] is True

    agent_ctx.record_dynamic_dispatch(
        "UAV_2",
        task="动态认领 R_S01",
        plan=[{"step": 1, "skill": "sead_decoy_strike", "robot": "UAV_2", "parameters": {"target": "R_S01"}}],
    )
    snap = agent_ctx.snapshot("UAV_2")
    assert snap["plan_source"] == "llm"
    assert snap["plan"][0]["skill"] == "sead_decoy_strike"


def test_bt_self_healing_skips_llm_replan_while_envelope_error_uses_clean_replan(monkeypatch):
    mission = SeadMission()
    mission.reset("m-2", scenario_id="dead")
    fake_adapter = SimpleNamespace(mission=mission)

    monkeypatch.setattr(state, "world_model", SimpleNamespace(
        get_world_state=lambda: {"robots": {
            "UAV_2": {"position": [3.63, 37.5, -7.0], "battery": 100.0, "status": "error", "in_air": True},
            "UAV_8": {"position": [-12.17, -7.08, -5.0], "battery": 100.0, "status": "error", "in_air": True},
        }}
    ))
    reg2, _ = registries._build_sead_registry("UAV_2", "UAV")
    reg8, _ = registries._build_sead_registry("UAV_8", "UAV")
    monkeypatch.setattr(state, "robot_registries", {"UAV_2": reg2, "UAV_8": reg8})
    monkeypatch.setattr(state, "mission_progress", SimpleNamespace(
        mission_id=lambda: "",
        snapshot=lambda *a, **k: {"agents": {}},
        record_decision=lambda *a, **k: None,
        record_plan=lambda *a, **k: None,
    ))
    monkeypatch.setattr(state, "agent_contexts", SimpleNamespace(update_task=lambda *a, **k: None))
    monkeypatch.setattr(state, "push_log", lambda *a, **k: None)
    monkeypatch.setattr(task_runner, "emit", lambda *a, **k: None)

    replan_calls = []

    class _FakeRuntime:
        def __init__(self, responses):
            self.responses = list(responses)

        def dispatch_skill(self, step):
            return self.responses.pop(0)

    # 1) sead_decoy_strike is BT-self-healing -> must NOT call LLM replanning
    monkeypatch.setattr(state, "runtime", _FakeRuntime([
        ExecutionResult(success=False, skill="sead_decoy_strike", robot="UAV_2", error_msg="R_S01 仍然存活"),
    ]))
    with patch("adapters.adapter_manager.get_adapter", return_value=fake_adapter), \
         patch("brain.chat_mode.unified_chat", side_effect=lambda *a, **k: replan_calls.append((a, k))):
        res2 = task_runner._execute_plan_from_chat(
            "动态打击", [{"step": 1, "skill": "sead_decoy_strike", "parameters": {"target": "R_S01"}}],
            sid="s", robot_id="UAV_2", reply_to="COMMANDER",
        )
    assert res2["success"] is False
    assert replan_calls == []

    # 2) sead_await_clearance route rejection -> triggers clean unit-explicit plan_only replanning
    monkeypatch.setattr(state, "runtime", _FakeRuntime([
        ExecutionResult(success=False, skill="sead_await_clearance", robot="UAV_8", error_msg="waypoint_range_outside_safety_envelope"),
        ExecutionResult(success=True, skill="sead_standoff_hold", robot="UAV_8"),
    ]))

    def _fake_unified_chat(**kwargs):
        replan_calls.append(kwargs)
        return {"type": "plan", "text": "", "plan": [{"step": 1, "skill": "sead_standoff_hold", "robot": "UAV_8", "parameters": {}}]}

    with patch("adapters.adapter_manager.get_adapter", return_value=fake_adapter), \
         patch("llm_client.get_client", return_value=object()), \
         patch("brain.chat_mode.unified_chat", side_effect=_fake_unified_chat):
        res8 = task_runner._execute_plan_from_chat(
            "高空待机", [{"step": 1, "skill": "sead_await_clearance", "parameters": {}}],
            sid="s", robot_id="UAV_8", reply_to="COMMANDER",
        )
    assert res8["success"] is True
    assert len(replan_calls) == 1
    call = replan_calls[0]
    assert call["plan_only"] is True
    assert call["replan"] is True
    assert call["max_tokens"] == 400
    assert "高度=5.00km" in call["user_input"]
    assert "report(" not in call["skill_table"]
