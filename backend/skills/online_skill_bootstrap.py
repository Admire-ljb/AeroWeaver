"""Runtime integration for safe, executable online composite Skills.

FastAPI 迁移版：不再 sys.modules 反查 server 模块，改为显式依赖 app.*：
  - ``install()`` 只在 FastAPI 应用就绪（``app.WEB_READY``）后执行补丁，
    普通 ``import skills``（如 pytest 纯单元测试）与旧版"找不到 server 即
    跳过"语义一致，不打任何补丁；
  - 复合技能 REST 路由改为模块级 APIRouter，由 app.main include；
  - 原 ``_install_execution_scope``（包装 server._execution_robot_ids 的补丁）
    并入 ``app.services.task_runner._execution_robot_ids`` 本体。
"""

from __future__ import annotations

from copy import deepcopy
import json
import re
import sys
import threading

_INSTALLED = False


def _web_ready() -> bool:
    app_module = sys.modules.get("app")
    return bool(app_module and getattr(app_module, "WEB_READY", False))


def _state():
    from app.state import state

    return state


def _component_names(state) -> set[str]:
    from skills.composite_skill import OnlineCompositeSkill

    names = set()
    for registry in state.robot_registries.values():
        for metadata in registry.list_skills():
            name = str(metadata.get("name") or "")
            skill = registry.get_skill(name)
            if (
                name
                and name != "create_composite_skill"
                and not isinstance(skill, OnlineCompositeSkill)
            ):
                names.add(name)
    return names


def _register_definition(state, definition: dict) -> list[str]:
    from skills.composite_skill import OnlineCompositeSkill

    supported = set(definition.get("robot_type") or ["UAV"])
    world = state.get_world_snapshot().get("robots", {})
    registered = []
    for robot_id, registry in state.robot_registries.items():
        robot_type = str(world.get(robot_id, {}).get("robot_type", "UAV")).upper()
        if robot_type not in supported:
            continue
        if registry.get_skill(definition["name"]) is not None:
            raise ValueError(
                f"Skill '{definition['name']}' is already registered for {robot_id}"
            )
        previous = registry.auto_generate_doc
        registry.auto_generate_doc = False
        try:
            accepted = registry.register_skill(OnlineCompositeSkill(definition))
        finally:
            registry.auto_generate_doc = previous
        if accepted:
            registered.append(robot_id)
    if not registered:
        raise ValueError(
            "Composite Skill is not compatible with the active adapter skill profile"
        )
    return registered


def _create_definition(state, definition: dict) -> dict:
    from skills.composite_skill_manager import get_composite_skill_manager

    if not state.initialized:
        raise RuntimeError("System must be initialized before creating an executable Skill")
    manager = get_composite_skill_manager()
    normalized = manager.create_skill(
        definition,
        allowed_skills=_component_names(state),
    )
    registered = []
    try:
        registered = _register_definition(state, normalized)
    except Exception:
        for registry in state.robot_registries.values():
            registry.unregister_skill(normalized["name"])
        manager.remove_skill(normalized["name"])
        raise
    state.push_log(
        "success",
        f"Online executable Skill registered: {normalized['name']} "
        f"({len(registered)} robot(s))",
    )
    from app.compat.emit import emit
    from app.services.catalog import _get_skill_catalog

    emit("skill_catalog", _get_skill_catalog())
    return {
        "ok": True,
        "name": normalized["name"],
        "definition": normalized,
        "registered_robots": registered,
    }


def _remove_definition(state, name: str) -> bool:
    from skills.composite_skill_manager import get_composite_skill_manager

    manager = get_composite_skill_manager()
    removed = manager.remove_skill(name)
    for registry in state.robot_registries.values():
        registry.unregister_skill(name)
    if removed:
        state.push_log("info", f"Online executable Skill removed: {name}")
        from app.compat.emit import emit
        from app.services.catalog import _get_skill_catalog

        emit("skill_catalog", _get_skill_catalog())
    return removed


def _parse_json_object(raw) -> dict:
    cleaned = str(raw or "").strip()
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", cleaned)
        if not match:
            raise ValueError("The model did not return a JSON definition")
        value = json.loads(match.group())
    if not isinstance(value, dict):
        raise ValueError("The generated definition must be a JSON object")
    return value


def _generate_definition(state, name: str, requirement: str) -> dict:
    from llm_client import get_client

    allowed = _component_names(state)
    catalog = []
    for registry in state.robot_registries.values():
        for entry in registry.get_skill_catalog():
            if entry.get("name") in allowed:
                catalog.append({
                    "name": entry.get("name"),
                    "description": entry.get("description"),
                    "input_schema": entry.get("input_schema") or {},
                })
        if catalog:
            break
    prompt = (
        "Create one safe executable composite Skill definition.\n"
        f"Requested name: {name}\n"
        f"Requirement: {requirement}\n\n"
        "Available component skills:\n"
        f"{json.dumps(catalog, ensure_ascii=False)}\n\n"
        "Return only one JSON object containing name, description, robot_type, "
        "input_schema, defaults, steps, terminal_on_success, and completion_summary. "
        "Each of the 1-12 steps contains skill, robot, and parameters. Use only exact "
        "component skill names above. Use $robot_id for the selected robot and exact "
        "$input.field strings for public inputs. Prefer one existing swarm skill for a "
        "swarm operation. Never include Python, shell, imports, URLs, source code, file "
        "operations, or network operations."
    )
    raw = get_client(module="planner").chat(
        [
            {
                "role": "system",
                "content": "Design validated JSON recipes from registered robot skills.",
            },
            {"role": "user", "content": prompt},
        ],
        temperature=0.2,
        max_tokens=1400,
    )
    definition = _parse_json_object(raw)
    definition["name"] = name
    definition.setdefault("description", requirement)
    return definition


def _install_registry_hook() -> None:
    from skills.composite_skill import (
        CreateCompositeSkill,
        OnlineCompositeSkill,
        configure_composite_creator,
    )
    from skills.composite_skill_manager import get_composite_skill_manager
    from skills.registry import SkillRegistry

    if getattr(SkillRegistry, "_online_composite_hook", False):
        return

    original_init = SkillRegistry.__init__

    def patched_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        if not getattr(self, "include_online_composite", True):
            return
        previous = self.auto_generate_doc
        self.auto_generate_doc = False
        try:
            self.register_skill(CreateCompositeSkill())
            for definition in get_composite_skill_manager().list_definitions():
                self.register_skill(OnlineCompositeSkill(definition))
        finally:
            self.auto_generate_doc = previous

    def unregister_skill(self, name: str) -> bool:
        return self._registry.pop(str(name or "").strip(), None) is not None

    SkillRegistry.__init__ = patched_init
    SkillRegistry.unregister_skill = unregister_skill
    SkillRegistry._online_composite_hook = True
    configure_composite_creator(
        lambda definition: _create_definition(_state(), definition)
    )


def _install_runtime_hook() -> None:
    from runtime.agent_runtime import AgentRuntime
    from skills.composite_skill import configure_composite_dispatcher

    if getattr(AgentRuntime, "_online_composite_hook", False):
        return
    original_init = AgentRuntime.__init__

    def patched_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        configure_composite_dispatcher(self.dispatch_skill)

    AgentRuntime.__init__ = patched_init
    AgentRuntime._online_composite_hook = True


def _cross_offsets(count: int, spacing: float):
    spacing = max(float(spacing), 4.0)
    if count < 1:
        return []
    raw = [(0.0, 0.0)]
    directions = ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))
    for index in range(1, count):
        direction_n, direction_e = directions[(index - 1) % 4]
        layer = (index - 1) // 4 + 1
        raw.append((direction_n * layer * spacing, direction_e * layer * spacing))
    mean_n = sum(point[0] for point in raw) / count
    mean_e = sum(point[1] for point in raw) / count
    return [(point[0] - mean_n, point[1] - mean_e) for point in raw]


def _install_cross_formation() -> None:
    from skills import swarm_skills

    if getattr(swarm_skills, "_online_cross_hook", False):
        return
    original_offsets = swarm_skills.formation_offsets
    original_search = swarm_skills.SwarmAreaSearch.execute
    cross_context = threading.local()

    def formation_offsets(count, formation, spacing):
        kind = str(formation or "").strip().lower()
        if kind in {"cross", "plus"} or (
            kind == "line" and getattr(cross_context, "active", False)
        ):
            return _cross_offsets(count, spacing)
        return original_offsets(count, formation, spacing)

    def search_execute(self, input_data):
        requested = str((input_data or {}).get("formation") or "").strip().lower()
        if requested not in {"cross", "plus", "\u5341\u5b57", "\u5341\u5b57\u5f62"}:
            return original_search(self, input_data)
        translated = deepcopy(input_data or {})
        translated["formation"] = "line"
        cross_context.active = True
        try:
            result = original_search(self, translated)
        finally:
            cross_context.active = False
        if getattr(result, "success", False):
            output = result.output or {}
            output["formation"] = "cross"
            output["formation_preserved"] = True
            if output.get("completion_summary"):
                output["completion_summary"] = str(output["completion_summary"]).replace(
                    "line formation", "cross formation"
                )
            if output.get("completion_summary_zh"):
                output["completion_summary_zh"] = str(
                    output["completion_summary_zh"]
                ).replace(
                    "\u76f4\u7ebf \u7f16\u961f", "\u5341\u5b57\u5f62\u7f16\u961f"
                ).replace(
                    "\u76f4\u7ebf\u7f16\u961f", "\u5341\u5b57\u5f62\u7f16\u961f"
                )
        return result

    swarm_skills.formation_offsets = formation_offsets
    swarm_skills.SwarmAreaSearch.execute = search_execute
    schema = swarm_skills.SwarmAreaSearch.input_schema
    schema["formation"] = "coverage | triangle | cross | circle | line | v"
    swarm_skills._online_cross_hook = True


def _install_agent_guards() -> None:
    from brain import agent_loop

    AgentLoop = agent_loop.AgentLoop
    if getattr(AgentLoop, "_online_composite_hook", False):
        return
    original_init = AgentLoop.__init__

    def patched_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        callback = self.on_thinking

        def safe_thinking(iteration, output):
            if isinstance(output, dict) and output.get("action") is None:
                output = dict(output)
                output["action"] = {}
            callback(iteration, output)

        self.on_thinking = safe_thinking

    AgentLoop.__init__ = patched_init
    AgentLoop._online_composite_hook = True
    cross_pattern = re.compile(
        r"cross\s+formation|plus\s+formation|\u5341\u5b57(?:\u5f62|\u9635\u5217|\u7f16\u961f)?",
        re.IGNORECASE,
    )
    if not any(item[0] == "cross" for item in agent_loop._FORMATION_GOAL_PATTERNS):
        agent_loop._FORMATION_GOAL_PATTERNS += (("cross", cross_pattern),)
    agent_loop.AGENT_SYSTEM_PROMPT += (
        "\n\nOnline executable Skill rules:\n"
        "- When the operator explicitly asks to add or create a reusable Skill, call "
        "create_composite_skill once.\n"
        "- Composite steps may only use registered skills. Never generate Python, shell, "
        "imports, or file/network operations.\n"
        "- Do not create duplicates when an existing skill already provides the behavior.\n"
        "- A newly created Skill is available to subsequent tasks immediately."
    )


try:
    from pydantic import BaseModel as _PydanticBaseModel
except ImportError:  # pragma: no cover - non-web unit test environments
    _PydanticBaseModel = object  # type: ignore[assignment]


class CompositeGenerateRequest(_PydanticBaseModel):
    name: str = ""
    requirement: str = ""


def _build_router():
    """复合技能 REST 路由（旧版 _install_routes 动态注册的等价 APIRouter）。"""
    from fastapi import APIRouter, Body  # collection POST 保留 dict（definition 透传语义）

    from app.routers.common import jsonify
    from skills.composite_skill_manager import get_composite_skill_manager

    router = APIRouter()

    @router.get("/api/skills/composite")
    def composite_collection_get():
        skills = get_composite_skill_manager().list_definitions()
        return jsonify({"ok": True, "count": len(skills), "skills": skills})

    @router.post("/api/skills/composite")
    def composite_collection_post(payload: dict = Body(default={})):
        state = _state()
        if state.is_executing:
            return jsonify({
                "ok": False,
                "error": "Cannot change executable Skills while a mission is running",
            }, 409)
        data = payload
        definition = data.get("definition") if isinstance(data.get("definition"), dict) else data
        try:
            return jsonify(_create_definition(state, definition), 201)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}, 400)

    @router.post("/api/skills/composite/generate")
    def composite_generate(payload: CompositeGenerateRequest = CompositeGenerateRequest()):
        state = _state()
        if state.is_executing:
            return jsonify({
                "ok": False,
                "error": "Cannot change executable Skills while a mission is running",
            }, 409)
        data = payload.model_dump()
        name = str(data.get("name") or "").strip()
        requirement = str(data.get("requirement") or "").strip()
        if not name or not requirement:
            return jsonify({"ok": False, "error": "name and requirement are required"}, 400)
        try:
            definition = _generate_definition(state, name, requirement)
            return jsonify(_create_definition(state, definition), 201)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}, 400)

    @router.get("/api/skills/composite/{name}")
    def composite_detail_get(name: str):
        definition = get_composite_skill_manager().get_definition(name)
        if definition is None:
            return jsonify({"ok": False, "error": "Skill not found"}, 404)
        return jsonify({"ok": True, "definition": definition})

    @router.delete("/api/skills/composite/{name}")
    def composite_detail_delete(name: str):
        state = _state()
        definition = get_composite_skill_manager().get_definition(name)
        if state.is_executing:
            return jsonify({
                "ok": False,
                "error": "Cannot change executable Skills while a mission is running",
            }, 409)
        if definition is None:
            return jsonify({"ok": False, "error": "Skill not found"}, 404)
        _remove_definition(state, name)
        return jsonify({"ok": True, "removed": name})

    return router


router = _build_router()


def install() -> None:
    """应用启动时显式调用（app.main）；skills/__init__ 的自动调用在
    FastAPI 应用未就绪时静默跳过，与旧版语义一致。"""
    global _INSTALLED
    if _INSTALLED or not _web_ready():
        return
    _INSTALLED = True
    _install_registry_hook()
    _install_runtime_hook()
    _install_cross_formation()
    _install_agent_guards()
