"""确认门权威状态：历史 PENDING 卡不得因切页/新标签页而重新可操作。"""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from brain.uav_agent_context import UAVAgentContextStore
from sead import runtime


@pytest.fixture(autouse=True)
def isolated_confirmation_state():
    old_pending = runtime._PENDING_PLAN
    old_decisions = runtime._PLAN_DECISIONS.copy()
    runtime._PENDING_PLAN = None
    runtime._PLAN_DECISIONS = {}
    try:
        yield
    finally:
        runtime._PENDING_PLAN = old_pending
        runtime._PLAN_DECISIONS = old_decisions


def _hooks(active=False):
    return {
        "state": SimpleNamespace(push_log=Mock()),
        "commander_reply": Mock(),
        "mission_active": lambda: active,
        "emit": Mock(),
    }


def _pending(plan_id):
    return {
        "plan_id": plan_id,
        "result": {"operator_report": "方案", "description": "DEAD"},
        "message": "启动 DEAD",
        "display_message": "启动 DEAD",
        "sid": "sid",
    }


def test_confirmation_is_shared_after_card_is_processed():
    hooks = _hooks(active=True)
    runtime._PENDING_PLAN = _pending("plan-a")
    with patch.object(runtime, "_start_mission") as start:
        runtime.confirm_pending_plan(hooks, approved=True, plan_id="plan-a")
        start.assert_called_once()
    state = runtime.plan_confirmation_snapshot(hooks)
    assert state == {
        "pending_plan_id": "",
        "decisions": {"plan-a": "confirmed"},
        "mission_active": True,
    }
    assert hooks["emit"].call_args.args[0] == "plan_confirmation_state"


def test_repeated_confirmation_does_not_start_mission_twice():
    hooks = _hooks(active=True)
    runtime._PENDING_PLAN = _pending("plan-b")
    runtime._PLAN_DECISIONS = {"plan-a": "confirmed"}
    with patch.object(runtime, "_start_mission") as start:
        runtime.confirm_pending_plan(hooks, approved=True, plan_id="plan-a")
        start.assert_not_called()
    assert runtime.pending_plan_snapshot()["plan_id"] == "plan-b"
    assert "已处理" in hooks["commander_reply"].call_args.args[2]


def test_old_card_cannot_confirm_a_newer_pending_plan():
    hooks = _hooks()
    runtime._PENDING_PLAN = _pending("plan-new")
    with patch.object(runtime, "_start_mission") as start:
        runtime.confirm_pending_plan(hooks, approved=True, plan_id="plan-old")
        start.assert_not_called()
    assert runtime.pending_plan_snapshot()["plan_id"] == "plan-new"
    assert "新方案取代" in hooks["commander_reply"].call_args.args[2]


def test_new_plan_keeps_previous_decisions_and_cancels_only_itself():
    hooks = _hooks()
    runtime._PENDING_PLAN = _pending("plan-new")
    runtime._PLAN_DECISIONS = {"plan-old": "confirmed"}
    runtime.confirm_pending_plan(hooks, approved=False, plan_id="plan-new")
    state = runtime.plan_confirmation_snapshot(hooks)
    assert state["decisions"] == {"plan-old": "confirmed", "plan-new": "cancelled"}
    assert state["pending_plan_id"] == ""


def test_pending_plan_reaches_real_emitter_with_matching_plan_id():
    """run_commander_input → 真实 commander_reply：不允许 **extra 丢 plan_id。"""
    from app.services import task_runner

    sent = []
    original_emit = task_runner.emit
    original_message_emit = task_runner._emit_uav_agent_message
    task_runner.emit = lambda event, payload, **kwargs: sent.append((event, payload))
    task_runner._emit_uav_agent_message = lambda *args, **kwargs: sent.append(("message", kwargs))
    try:
        hooks = task_runner._sead_hooks()
        hooks["adapter"] = lambda: SimpleNamespace(
            mission=SimpleNamespace(phase="idle", hold_stop=Mock()))
        result = {
            "type": "mission", "assignments": [{"robot_id": "UAV_1", "task": "巡逻"}],
            "operator_report": "任务方案",
        }
        with patch("sead.runtime._commander_plan", return_value=result):
            runtime.run_commander_input(
                hooks, message="启动 DEAD", display_message="启动 DEAD", mode="auto", sid="test-sid",
            )
        plan_id = runtime.pending_plan_snapshot()["plan_id"]
        reply = next(payload for event, payload in sent if event == "ai_chat_reply")
        message = next(payload for event, payload in sent if event == "message")
        assert reply["intent"] == "PENDING"
        assert reply["plan_id"] == plan_id
        assert message["plan_id"] == plan_id
    finally:
        task_runner.emit = original_emit
        task_runner._emit_uav_agent_message = original_message_emit


def test_plan_id_is_preserved_in_visible_message_history():
    contexts = UAVAgentContextStore()
    event = contexts.record_message(
        "COMMANDER", "COMMANDER", "Operator", "任务方案",
        intent="PENDING", plan_id="plan-a",
    )
    assert event["plan_id"] == "plan-a"
    assert contexts.snapshot()["messages"][0]["plan_id"] == "plan-a"
    assert contexts.record_message("UAV_1", "UAV_1", "Operator", "汇报")["plan_id"] == ""
