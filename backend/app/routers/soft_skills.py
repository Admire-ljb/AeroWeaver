"""软技能（LLM 生成技能文档）管理路由（server.py L2634-2786 平移）。"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.state import state
from app.services.registries import _skill_profile_name
from app.routers.common import jsonify

router = APIRouter()


class SoftSkillCreateRequest(BaseModel):
    name: str = ""
    content: str = ""


class SoftSkillGenerateRequest(BaseModel):
    pattern: dict | None = None


class SoftSkillRetireRequest(BaseModel):
    dry_run: bool = True


def _soft_skill_available_for_active_profile(name: str) -> bool:
    """Return whether the current adapter profile exposes a document Skill."""
    registries = list(state.robot_registries.values())
    if registries:
        return any(registry.allows_soft_skill(name) for registry in registries)
    return _skill_profile_name() != "mock"


def _soft_skill_profile_error():
    return jsonify({
        "ok": False,
        "msg": "Document Skills are disabled for the active Mock adapter profile.",
        "adapter_profile": "mock",
    }, 409)


@router.get("/api/skills/soft")
def api_soft_skills():
    if not _soft_skill_available_for_active_profile("__soft_skill_catalog__"):
        return jsonify({"ok": True, "skills": [], "count": 0})
    """返回所有软技能列表和摘要。"""
    from skills.soft_skill_manager import get_soft_skill_manager
    mgr = get_soft_skill_manager()
    skills = []
    for name in mgr.list_skills():
        if not _soft_skill_available_for_active_profile(name):
            continue
        info = mgr._cache.get(name, {})
        skills.append({
            "name": name,
            "title": info.get("title", name),
            "summary": info.get("summary", ""),
            "path": info.get("path", ""),
        })
    return jsonify({"ok": True, "skills": skills, "count": len(skills)})


@router.get("/api/skills/soft/patterns")
def api_soft_skill_patterns(min_count: Optional[str] = Query(default=None)):
    """检测重复模式, 返回可能生成新软技能的候选模式。"""
    from skills.dynamic_skill_gen import detect_patterns
    from memory.task_log import TaskLogger
    tl = TaskLogger()
    logs = tl.get_all_logs()
    min_count = int(min_count if min_count is not None else 3)
    patterns = detect_patterns(logs, min_count=min_count)
    return jsonify({"ok": True, "patterns": patterns, "total_logs": len(logs)})


@router.get("/api/skills/soft/{name}")
def api_soft_skill_detail(name: str):
    if not _soft_skill_available_for_active_profile(name):
        return _soft_skill_profile_error()
    """获取单个软技能的完整文档。"""
    from skills.soft_skill_manager import get_soft_skill_manager
    mgr = get_soft_skill_manager()
    doc = mgr.get_skill_doc(name)
    if not doc:
        return jsonify({"ok": False, "msg": f"软技能 '{name}' 不存在"}, 404)
    return jsonify({"ok": True, "name": name, "content": doc})


@router.post("/api/skills/soft")
def api_create_soft_skill(payload: SoftSkillCreateRequest = SoftSkillCreateRequest()):
    """手动创建软技能文档。body: {"name": str, "content": str}"""
    from skills.soft_skill_manager import get_soft_skill_manager
    mgr = get_soft_skill_manager()
    data = payload.model_dump()
    name = data.get("name", "").strip()
    content = data.get("content", "").strip()
    if not name or not content:
        return jsonify({"ok": False, "msg": "name 和 content 不能为空"}, 400)
    if not _soft_skill_available_for_active_profile(name):
        return _soft_skill_profile_error()
    if mgr.skill_exists(name):
        return jsonify({"ok": False, "msg": f"软技能 '{name}' 已存在"}, 409)
    path = mgr.create_skill(name, content)
    return jsonify({"ok": True, "name": name, "path": path})


@router.delete("/api/skills/soft/{name}")
def api_delete_soft_skill(name: str):
    """删除(淘汰)软技能。"""
    from skills.soft_skill_manager import get_soft_skill_manager
    mgr = get_soft_skill_manager()
    if not mgr.skill_exists(name):
        return jsonify({"ok": False, "msg": f"软技能 '{name}' 不存在"}, 404)
    mgr.remove_skill(name)
    return jsonify({"ok": True, "name": name, "msg": "已淘汰"})


@router.post("/api/skills/soft/generate")
def api_generate_soft_skill(payload: SoftSkillGenerateRequest = SoftSkillGenerateRequest()):
    """
    根据指定的模式自动生成软技能文档。
    body: {"pattern": {"pattern": [...], "count": N, ...}}
    """
    from skills.soft_skill_manager import get_soft_skill_manager
    from skills.dynamic_skill_gen import generate_soft_skill_doc
    from llm_client import get_client

    if not _soft_skill_available_for_active_profile("__generated_soft_skill__"):
        return _soft_skill_profile_error()

    mgr = get_soft_skill_manager()
    data = payload.model_dump()
    pattern = data.get("pattern")
    if not pattern:
        return jsonify({"ok": False, "msg": "缺少 pattern 字段"}, 400)

    try:
        client = get_client(module="doc_generator")
        result = generate_soft_skill_doc(
            pattern=pattern,
            llm_client=client,
            existing_skills=mgr.list_skills(),
        )
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)}, 500)

    if result is None:
        return jsonify({"ok": False, "msg": "LLM 建议跳过或生成失败"})

    path = mgr.create_skill(result["name"], result["content"])
    return jsonify({"ok": True, "name": result["name"], "path": path})


@router.post("/api/skills/soft/retire")
def api_retire_soft_skills(payload: SoftSkillRetireRequest = SoftSkillRetireRequest()):
    """
    检查并淘汰不合格的软技能。
    body: {"dry_run": true/false}  默认 dry_run=true
    """
    from skills.soft_skill_manager import get_soft_skill_manager
    from skills.dynamic_skill_gen import get_retirement_candidates, retire_skills

    mgr = get_soft_skill_manager()
    data = payload.model_dump()
    dry_run = data.get("dry_run", True)

    # 尝试获取 skill_evolution (可能不存在)
    skill_evolution = None
    if state.runtime and hasattr(state.runtime, '_skill_evolution'):
        skill_evolution = state.runtime._skill_evolution

    candidates = get_retirement_candidates(mgr, skill_evolution)
    if dry_run:
        return jsonify({"ok": True, "dry_run": True, "candidates": candidates})
    else:
        retired = retire_skills(mgr, candidates, dry_run=False)
        return jsonify({"ok": True, "dry_run": False, "retired": retired, "count": len(retired)})
