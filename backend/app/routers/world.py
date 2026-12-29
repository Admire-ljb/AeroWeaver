"""世界 / 技能目录 / SEAD 智能体视图路由（server.py L2585-2631 平移）。"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from app.state import state
from app.services.catalog import _get_skill_catalog
from app.services.registries import _skill_profile_name
from app.routers.common import jsonify

router = APIRouter()


@router.get(
    "/api/world",
    tags=["系统状态与实时态势"],
    summary="获取当前战场实时世界快照（机队 + 红方目标 + 交战状态）",
)
def api_world():
    """返回全体无人机实时经纬高/航向/存活状态、红方防空节点毁伤状态及当前交战投影。"""
    return jsonify(state.get_world_snapshot())


@router.get("/api/skills")
def api_skills(robot: Optional[str] = Query(default=None)):
    """返回全部机器人技能表 {robot_id: [skills]}，或指定机器人 ?robot=UAV_1。"""
    return jsonify(_get_skill_catalog(robot))


@router.get(
    "/api/agents/context",
    tags=["系统状态与实时态势"],
    summary="获取每架无人机的技能计划与执行上下文",
)
def api_agents_context():
    """SEAD 每机智能体视图：机体角色 + 本机技能表 + 本次任务选择上下文 + 执行状态。

    数据来自 sead/agent_ctx 的被动快照（选择时记录规划指令与 LLM 原始返回，
    执行时记录当前技能）。非 afsim profile 返回空 agents，前端面板仅 afsim 挂载。
    """
    profile = _skill_profile_name()
    if profile != "sead":
        return jsonify({"profile": profile, "agents": {}})
    from sead import agent_ctx, doctrine

    snapshots = agent_ctx.all_snapshots()
    selection_keys = ("task", "allowed", "directive", "raw_reply", "plan", "plan_source", "selected_at")
    agents = {}
    for rid in doctrine.ROSTER:
        registry = state.robot_registries.get(rid)
        if registry is None:
            continue
        roster = doctrine.ROSTER.get(rid) or {}
        catalog = registry.get_skill_catalog()
        for entry in catalog:
            entry["origin"] = "sead" if agent_ctx.is_sead_skill(entry.get("name")) else "cognitive"
        entry_snapshot = snapshots.get(rid, {})
        execution = dict(entry_snapshot.get("execution") or {})
        execution["is_sead_skill"] = agent_ctx.is_sead_skill(execution.get("skill", ""))
        agents[rid] = {
            "id": rid,
            "kind": roster.get("kind", ""),
            "role_label": roster.get("callsign") or roster.get("kind", ""),
            "skills": catalog,
            "selection": {key: entry_snapshot.get(key) for key in selection_keys},
            "execution": execution,
        }
    return jsonify({"profile": profile, "agents": agents})
