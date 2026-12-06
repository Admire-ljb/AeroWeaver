"""记忆系统路由（server.py L6335-6466 平移）。

trajectory 相关 5 个路由由 memory/trajectory_api 以 APIRouter 形式挂载
（步骤 5 改造后从本文件 include）。
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.state import state
from app.routers.common import jsonify

router = APIRouter()


class MemorySearchRequest(BaseModel):
    query: str = ""
    top_k: int = 10

_memory_manager_singleton = None


def _get_memory_manager():
    """记忆管理器单例，避免重复初始化"""
    global _memory_manager_singleton
    if _memory_manager_singleton is None:
        from memory.memory_manager import MemoryManager
        _memory_manager_singleton = MemoryManager()
    return _memory_manager_singleton


def _get_swarm_experience_memory():
    """Return the persistent shared experience store used by AgentLoop."""
    return getattr(state, "swarm_experience_memory", None)


def _swarm_record_item(record, *, score: float = 0.0) -> dict:
    outcome = "success" if record.success else "failure"
    observed_return = f"{record.return_value:.2f}" if record.return_value is not None else "unavailable"
    return {
        "text": (
            f"{record.role} (instance={record.agent_id}) / {record.skill}: {outcome} | "
            f"return={observed_return} | "
            f"mission={record.mission_id}"
        ),
        "score": round(float(score), 6),
        "layer": "swarm_experience",
        "metadata": asdict(record),
    }


@router.get("/api/memory/stats")
def api_memory_stats():
    """记忆系统统计"""
    try:
        mm = _get_memory_manager()
        swarm = _get_swarm_experience_memory()
        swarm_stats = swarm.stats() if swarm else {
            "records": 0,
            "events": 0,
            "missions": 0,
            "success_rate": 0.0,
        }
        return jsonify({
            "ok": True,
            "layers": {
                "working": {"count": len(mm.working.get_recent(100)), "label": "Working"},
                "episodic": {"count": mm.episodic.count(), "label": "Episodic"},
                "skill": {"count": mm.skill.count(), "label": "Skill"},
                "world": {"count": mm.world.count(), "label": "World"},
                "swarm_experience": {
                    "count": swarm_stats["records"],
                    "label": "Shared Swarm Experience",
                    "events": swarm_stats["events"],
                    "missions": swarm_stats["missions"],
                    "success_rate": swarm_stats["success_rate"],
                },
            },
            "swarm_experience": swarm_stats,
        })
    except Exception:
        return jsonify({"ok": True, "layers": {
            "working": {"count": 0, "label": "Working"},
            "episodic": {"count": 0, "label": "Episodic"},
            "skill": {"count": 0, "label": "Skill"},
            "world": {"count": 0, "label": "World"},
            "swarm_experience": {"count": 0, "label": "Shared Swarm Experience"},
        }})


@router.get("/api/memory/recent")
def api_memory_recent():
    """最近记忆"""
    try:
        mm = _get_memory_manager()
        items = [
            {"text": str(item), "score": 0, "layer": "working", "metadata": {}}
            for item in mm.working.get_recent(20)
        ]
        swarm = _get_swarm_experience_memory()
        if swarm:
            items.extend(
                _swarm_record_item(record)
                for record in reversed(swarm.records()[-20:])
            )
        return jsonify({"ok": True, "items": items[:40]})
    except Exception:
        return jsonify({"ok": True, "items": []})


@router.post("/api/memory/search")
def api_memory_search(payload: MemorySearchRequest = MemorySearchRequest()):
    """记忆语义搜索"""
    data = payload.model_dump()
    query = data.get("query", "")
    top_k = data.get("top_k", 10)
    if not query:
        return jsonify({"ok": False, "error": "query 不能为空"}, 400)
    try:
        mm = _get_memory_manager()
        items = mm.recall(query, top_k=top_k)
        results = [
            {"text": i.text, "score": i.score, "layer": i.metadata.get("layer", "unknown"),
             "metadata": i.metadata} for i in items
        ]
        swarm = _get_swarm_experience_memory()
        if swarm:
            results.extend(
                _swarm_record_item(record, score=score)
                for score, record in swarm.retrieve(task=query, state=query, top_k=top_k)
            )
        results.sort(key=lambda item: float(item.get("score", 0.0)), reverse=True)
        return jsonify({"ok": True, "query": query, "items": results[:max(1, int(top_k) * 2)]})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}, 500)


@router.get("/api/memory/swarm-experience")
def api_swarm_experience(limit: Optional[str] = Query(default=None)):
    """Inspect shared swarm experience without exposing model configuration."""
    memory = _get_swarm_experience_memory()
    if memory is None:
        return jsonify({"ok": True, "stats": {"records": 0, "events": 0, "missions": 0}, "records": []})
    try:
        raw_limit = limit if limit is not None else "40"
        limit = max(1, min(int(raw_limit), 200))
    except (TypeError, ValueError):
        limit = 40
    records = [asdict(record) for record in memory.records()[-limit:]]
    return jsonify({"ok": True, "stats": memory.stats(), "records": records})
