"""Commander LLM② (order rendering) success/fallback is recorded separately."""

from contextlib import contextmanager
from types import SimpleNamespace

import sead.runtime as rt


class _Contexts:
    @contextmanager
    def conversation_lock(self, _robot_id):
        yield

    def history(self, _robot_id):
        return []


def _hooks():
    state = SimpleNamespace(
        agent_contexts=_Contexts(),
        push_log=lambda *_args, **_kwargs: None,
    )
    adapter = SimpleNamespace(alive=lambda _rid: True)
    uav_states = {
        f"UAV_{index}": {
            "position": [0, 0, -8],
            "battery": 100,
            "status": "idle",
            "in_air": True,
        }
        for index in range(1, 9)
    }
    return {
        "state": state,
        "adapter": lambda: adapter,
        "uav_states": lambda: uav_states,
    }


def _run_plan(monkeypatch, rendered):
    normalized = {
        "assignments": [{"robot_id": "UAV_1", "task": "前沿侦察"}],
        "description": "测试任务",
        "operator_report": "确定性报告",
        "target_plan": {},
    }
    mission = {
        "type": "mission",
        "assignments": [{"robot_id": "UAV_1", "task": "前沿侦察"}],
        "description": "测试任务",
    }
    monkeypatch.setattr(
        "brain.commander.handle_global_input",
        lambda *_args, **_kwargs: mission,
    )
    monkeypatch.setattr(
        rt,
        "normalize_commander_result",
        lambda _result, _message, live_robot_ids=None, **_kwargs: dict(normalized),
    )
    monkeypatch.setattr(
        "brain.commander.render_order_reply",
        lambda *_args, **_kwargs: rendered,
    )
    monkeypatch.setattr("llm_client.get_client", lambda *_args, **_kwargs: object())
    return rt._commander_plan(_hooks(), "启动 DEAD", False, sid="")


def test_render_llm_success_is_recorded(monkeypatch):
    result = _run_plan(monkeypatch, "UAV_1 收到，开始执行。")
    assert result["commander_render_source"] == "llm"


def test_render_llm_failure_is_recorded(monkeypatch):
    result = _run_plan(monkeypatch, None)
    assert result["commander_render_source"] == "deterministic_fallback"
    assert result["operator_report"].startswith("确定性报告")
