"""sead/agent_ctx.py — 每机智能体上下文快照（供网页端 Skill 面板查看）。

SEAD 运行时为每架无人机记录两件事：
  - selection  选择上下文：指挥官分给它的子任务原文、完整的规划指令（含允许技能列表）、
               LLM 原始返回、校验后的计划（LLM 计划或默认计划）；
  - execution  执行状态：当前正在运行计划里的哪个技能、结束状态与摘要。

纯被动记录：不参与、也不改变任何决策。网页端通过 /api/agents/context 读取。
"""

from __future__ import annotations

import json
import threading
import time

_LOCK = threading.Lock()
_CTX: dict[str, dict] = {}
_MAX_TEXT = 4000  # keep raw LLM replies bounded

_SEAD_SKILL_NAMES = {
    "sead_recon_patrol", "sead_aru_standby", "sead_decoy_strike",
    "sead_standoff_hold", "sead_await_clearance", "sead_strike",
}


def reset() -> None:
    """New mission: forget the previous round's contexts."""
    with _LOCK:
        _CTX.clear()


def _clip(response) -> str:
    try:
        text = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False, default=str)
    except Exception:
        text = str(response)
    return text[:_MAX_TEXT]


def record_selection(robot_id: str, *, task: str, kind: str, allowed: list[str],
                     directive: str, response, plan, source: str) -> None:
    with _LOCK:
        _CTX.setdefault(str(robot_id), {}).update({
            "task": str(task or ""),
            "kind": str(kind or ""),
            "allowed": [str(name) for name in allowed],
            "directive": str(directive or ""),
            "raw_reply": _clip(response),
            "plan": json.loads(json.dumps(plan, ensure_ascii=False, default=str)) if plan else [],
            "plan_source": str(source or ""),
            "initial_plan_source": str(source or ""),
            "selected_at": time.time(),
        })


def record_dynamic_dispatch(robot_id: str, *, task: str, plan, note: str = "") -> None:
    """Record a blackboard-driven target claim/dispatch without erasing initial LLM selection."""
    with _LOCK:
        ctx = _CTX.setdefault(str(robot_id), {})
        ctx.update({
            "task": str(task or ""),
            "plan": json.loads(json.dumps(plan, ensure_ascii=False, default=str)) if plan else [],
            "dynamic_note": str(note or ""),
        })
        if not ctx.get("plan_source"):
            ctx["plan_source"] = "fallback"


def record_execution(robot_id: str, *, skill: str, parameters: dict | None = None,
                     status: str, summary: str | None = None,
                     replans: int | None = None) -> None:
    """status: 'running'/'rtb' starts (or refreshes) the entry; 'done'/'failed' closes it.

    'rtb' marks a recalled aircraft flying home (fleet card shows 返航中).
    replans: 本条执行链的累计重规划次数（指标：每机重规划次数）；None 表示不更新。
    """
    with _LOCK:
        ctx = _CTX.setdefault(str(robot_id), {})
        now = time.time()
        state = ctx.setdefault("execution", {})
        if status in ("running", "rtb"):
            state.update({
                "skill": str(skill or ""),
                "parameters": json.loads(json.dumps(parameters or {}, ensure_ascii=False, default=str)),
                "status": status,
                "summary": None,
                "started_at": now,
            })
        elif state.get("skill") == str(skill or "") and state.get("status") == "running":
            state.update({
                "status": "done" if status == "done" else "failed",
                "summary": str(summary or "")[:300],
                "ended_at": now,
                "duration_s": round(now - float(state.get("started_at") or now), 1),
            })
        if replans is not None:
            try:
                state["replans"] = max(0, int(replans))
            except (TypeError, ValueError):
                pass


def snapshot(robot_id: str) -> dict:
    with _LOCK:
        state = _CTX.get(str(robot_id))
        return json.loads(json.dumps(state, ensure_ascii=False)) if state else {}


def all_snapshots() -> dict[str, dict]:
    with _LOCK:
        return json.loads(json.dumps(_CTX, ensure_ascii=False))


def is_sead_skill(name: str) -> bool:
    return str(name or "") in _SEAD_SKILL_NAMES
