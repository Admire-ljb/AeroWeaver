"""sead/runtime.py
DEAD 任务编排（sead 为历史包名）——AI智能参谋分解、单机智能体规划、行为树执行。

一次任务的完整流转（zeroshot：不读写任何经验/反思模块）：

    操作员自然语言命令
      → 参谋LLM 任务分解（brain.commander + DEAD 战场简报）        [1 次 LLM]
          失败/不可用 → 确定性默认任务分解
      → 每架无人机 LLM 技能选择（unified_chat，只见本机技能表）           [每机 1 次 LLM]
          计划不可执行 → 该机默认技能计划
      → Executor 派发技能 → 行为树驱动 AFSIM 适配器
      → 任务中的后续命令（清场 / 暂停 / 返航 / 战况）走确定性规则
      → 全部红方节点确认摧毁后，参谋LLM 生成战报                    [1 次 LLM]

设计原则（沿用 Afsim_AEI）：LLM 只是“建议者”，任何 LLM 输出都要过确定性校验，
校验不过就回退到默认计划；交战规则（开火许可）绝不交给采样结果决定。
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time

from sead import doctrine
from sead.mission import classify_followup

logger = logging.getLogger(__name__)

SEAD_SKILLS = {
    "isr": {"sead_recon_patrol"},
    # Legacy role/skill keys; product-facing names are AR-UAV and DEAD.
    "arm": {"sead_aru_standby", "sead_decoy_strike"},
    "striker": {"sead_standoff_hold", "sead_await_clearance", "sead_strike"},
}
COGNITIVE_PASSTHROUGH = {"report"}
# 展示用：plan_source 的取值 → 简短中文标签
PLAN_SOURCE_LABELS = {
    "llm": "LLM",
    "llm_invalid_fallback": "默认",
    "dynamic_claim": "动态认领",
    "mopup": "清剿认领",
    "fallback": "默认",
}
# One-word orders the console offers as buttons; alone they never start a mission.
QUICK_ORDERS = ("清场", "暂停", "汇报战况", "返航")
_QUESTION_WORDS = ("什么", "为什么", "怎么", "如何", "是否", "能不能", "哪", "解释", "介绍", "吗",
                    "what", "why", "how", "who", "which", "?", "？")
_NODE_TOKEN = re.compile(r"R[\s_\-]*[A-Z]{1,5}[\s_\-]*\d{1,2}", re.I)

# Operator-facing channel of the live mission (installed by start_mission).
_live_lock = threading.Lock()
_live: dict = {"sid": None, "mission_id": None, "hooks": None}
# 每场任务 8 机技能选择耗时聚合（_start_mission 清零，第 8 机完成时上报日志页）
_SKILL_TIMING: dict[str, float] = {}
_SKILL_TIMING_LOCK = threading.Lock()
# 人在回路：拟制完成、等待指挥官确认执行的任务分解（单槽，新任务覆盖旧 pending）
_PENDING_PLAN: dict | None = None
_PENDING_LOCK = threading.Lock()
# 与待确认槽分离：确认后槽清空，历史卡的处理结果仍须供所有页面恢复。
_PLAN_DECISIONS: dict[str, str] = {}
_PLAN_DECISIONS_MAX = 64


# ═══════════════════════════════ commander brief ═══════════════════════════════
def _active_pack(scenario_id: str | None = None, message: str = ""):
    from scenarios.registry import get_scenario_pack

    return get_scenario_pack(scenario_id, message=message)


def commander_brief(uav_states: dict | None, *, scenario_id: str | None = None, message: str = "") -> str:
    """Domain context appended to AeroWeaver's commander system prompt.

    uav_states = 存活机队视图（runtime._alive_uav_states，KILLED 残骸已排除）：
    我方编成段由此实时生成——编成=存活机（带机型/平台），已损失机不进编成、
    单列一行告知 LLM（分配契约锚定存活清单，normalize 同步过滤，三层一致）；
    None/空 → 回退全量 ROSTER（等价历史行为，防遥测抖动）。
    全文其余部分仍不含实时坐标/电量等易变状态：前缀 KV 缓存只在"编成变化事件"
    （损失）后失效一次，两次事件之间逐字节稳定。
    """
    pack = _active_pack(scenario_id, message)
    if uav_states:
        alive_ids = [rid for rid in doctrine.ROBOT_IDS if rid in uav_states]
        lost_ids = [rid for rid in doctrine.ROBOT_IDS if rid not in alive_ids]
    else:
        alive_ids, lost_ids = list(doctrine.ROBOT_IDS), []
    roster = []
    for robot_id in alive_ids:
        spec = doctrine.ROSTER[robot_id]
        roster.append(f"- {robot_id} = {spec['callsign']}（平台 {spec['platform']}）")
    nodes = []
    for node in doctrine.NODE_PRIORITY:
        spec = doctrine.NODES[node]
        nodes.append(f"- {node} {spec['label']}，位置[km 北, km 东]={doctrine.to_display(spec['lat'], spec['lon'])[:2]}")
    return pack.build_commander_brief(roster, lost_ids, nodes, alive_count=len(alive_ids))


def looks_like_question(text: str) -> bool:
    stripped = str(text or "").strip()
    if not stripped:
        return False
    if stripped.endswith(("?", "？")):
        return True
    return any(word in stripped for word in _QUESTION_WORDS)


def extract_node(text: str) -> str | None:
    from skills.sead_skills import normalize_node

    for match in _NODE_TOKEN.finditer(str(text or "")):
        node = normalize_node(match.group(0))
        if node:
            return node
    return normalize_node(text)


def default_task(robot_id: str, *, scenario_id: str | None = None) -> str:
    kind = doctrine.ROSTER[robot_id]["kind"]
    pack = _active_pack(scenario_id)
    role_spec = pack.role_spec(kind)
    if role_spec and role_spec.default_task:
        return role_spec.default_task
    if kind == "isr":
        return ("侦察机前出至防区外高空巡逻，建立任务空域态势感知；通过真实 B_ISR1/geo "
                "几何航迹发现并标记红方节点，为 AR-UAV 提供雷达目标位置并承担毁伤评估。")
    if kind == "arm":
        return ("反辐射突击集群成员（UAV_2~UAV_6 共 5 机）：受令后随集群向东机动至任务区东南"
                "集结点编队待命；ISR 标记任一存活雷达目标后集群同时进入打击段，各机动态认领"
                "存活雷达目标实施反辐射撞击；目标被友机摧毁或撞击未中自动改打其余存活雷达；"
                "禁止攻击无雷达的指挥所。")
    return ("重型战斗机：在防区外高空待机；未收到指挥官明确“清场”指令前禁止开火；清场后清剿全部"
            "残余红方节点 R_S01/R_S02/R_F01/R_G01/R_C01（含未被摧毁的雷达载体），已摧毁目标自动跳过。")


def _operator_report(assignments: list[dict], *, scenario_id: str | None = None) -> str:
    """Build the visible assignment report from validated assignments, not LLM prose."""
    pack = _active_pack(scenario_id)
    lines = [f"已接收 {pack.name} 作战命令。经机型、目标类型和波次校验后的任务分解："]
    for item in assignments:
        lines.append(f"• {item['robot_id']}：{item['task'].splitlines()[0]}")
    lines.append("• 全体保持数据链畅通；反辐射无人机未获真实 ISR 标记不得进入撞击段，重型战斗机未获人工清场不得开火。")
    return "\n".join(lines)


def _target_plan_text(plan: dict[str, str | None]) -> str:
    """确认卡〔目标预案〕段：确定性拼接自 doctrine 配对与节点表（与执行同源，零 LLM）。

    展示的是"确认时刻真实存在并将被执行的初始认领"——具体交战随执行动态修正，
    修正过程由态势页交战连线实时投影（claimed/paired/striking/impacting）。"""
    lines = ["〔目标预案（开局初始认领；执行期按标记与存活动态修正）〕"]
    for robot, node in (plan or {}).items():
        if node:
            lines.append(f"• {robot} → {node}（{doctrine.NODES[node]['label']}）")
        else:
            kind = doctrine.ROSTER.get(robot, {}).get("kind")
            lines.append(f"• {robot} → {'补位跟进（随集群共打）' if kind == 'arm' else '机动清剿（清场后按存活目标动态认领）'}")
    lines.append("• 规则：预案目标经 ISR 标记后本机即进入打击段；超时未标记自动转动态认领/跟进；"
                 "目标被友机摧毁或撞击未中自动改派存活目标")
    return "\n".join(lines)


def fallback_commander_result(message: str, live_robot_ids=None, *, scenario_id: str | None = None) -> dict:
    """Deterministic scenario decomposition used when the staff LLM is unavailable/invalid.

    live_robot_ids：存活机队键集（None=全部 ROSTER）；编成分配与数据链对端过滤到存活集。
    budget_note：仅在 pack.supports_movement_budget 为 True 时生成；DEAD/SEAD 默认不注入。
    """
    from brain.commander import budget_instruction_text

    pack = _active_pack(scenario_id, message)
    live = set(live_robot_ids) if live_robot_ids is not None else set(doctrine.ROBOT_IDS)
    assignments = []
    for robot_id in doctrine.ROBOT_IDS:
        if robot_id not in live:
            continue
        peers = [other for other in doctrine.ROBOT_IDS if other != robot_id and other in live]
        assignments.append({
            "robot_id": robot_id,
            "task": default_task(robot_id, scenario_id=pack.scenario_id),
            "role": doctrine.ROSTER[robot_id]["kind"],
            "coordination_peers": peers,
        })
    metrics = list(pack.metrics) if pack.metrics else [
        {"key": "nodes_destroyed_pct", "label": "红方节点摧毁率", "unit": "%",
         "target": 100, "measurement": "completion_pct"}
    ]
    termination_conditions = list(pack.termination_conditions) if pack.termination_conditions else [
        {"id": "all_nodes_destroyed", "description": "5 个红方防空节点全部确认摧毁"},
        {"id": "datalink_kept", "description": "任务期间全体无人机保持数据链畅通"},
    ]
    return {
        "type": "mission",
        "scenario_id": pack.scenario_id,
        "description": str(message or "")[:300],
        "summary": pack.mission_summary or "ISR 真实航迹标记；反辐射突击集群（5 机）东进编队后动态打击存活雷达载体；重型战斗机在人工清场后清剿全部残余红方单元（含漏网雷达载体）。",
        "operator_report": _operator_report(assignments, scenario_id=pack.scenario_id),
        "budget_note": budget_instruction_text(40.0) if pack.supports_movement_budget else "",
        "target_plan": doctrine.preplan_pairing(),
        "target_plan_text": _target_plan_text(doctrine.preplan_pairing()),
        "assignments": assignments,
        "metrics": metrics,
        "termination_conditions": termination_conditions,
        "initialization": [],
        "movement_budget_m": 40.0 if pack.supports_movement_budget else 0.0,
        "max_world_steps": 48,
        "scenario": {"type": "generic", "scenario_id": pack.scenario_id},
        "task_area": None,
    }


def normalize_commander_result(result: dict, message: str, live_robot_ids=None, *, scenario_id: str | None = None) -> dict:
    """Force staff-LLM output into the active scenario's role/type/strike-group contract."""
    from brain.commander import budget_instruction_text

    pack = _active_pack(scenario_id, message)
    live = set(live_robot_ids) if live_robot_ids is not None else set(doctrine.ROBOT_IDS)
    budget_instruction = str(result.get("budget_instruction") or "")
    by_robot = {}
    for item in result.get("assignments") or []:
        if not isinstance(item, dict):
            continue
        robot_id = str(item.get("robot_id") or "").upper()
        if robot_id in doctrine.ROSTER and robot_id not in by_robot:
            by_robot[robot_id] = item
    assignments = []
    for robot_id in doctrine.ROBOT_IDS:
        if robot_id not in live:
            continue
        kind = doctrine.ROSTER[robot_id]["kind"]
        item = by_robot.get(robot_id) or {}
        task = str(item.get("task") or "").strip() or default_task(robot_id, scenario_id=pack.scenario_id)
        if budget_instruction and task.endswith(budget_instruction):
            task = task[: -len(budget_instruction)].rstrip()
        if kind == "arm":
            # 集群战法：目标由执行段动态认领，任务文本不写死编号（与执行保持一致）。
            task = default_task(robot_id, scenario_id=pack.scenario_id)
        elif kind == "striker":
            node = extract_node(task)
            if node and not doctrine.target_allowed(kind, node):
                task = default_task(robot_id, scenario_id=pack.scenario_id)
        assignments.append({
            "robot_id": robot_id,
            "task": task,
            "role": kind,
            "coordination_peers": [other for other in doctrine.ROBOT_IDS
                                   if other != robot_id and other in live],
        })
    fallback = fallback_commander_result(message, scenario_id=pack.scenario_id)
    target_plan = doctrine.preplan_pairing()
    budget_note = budget_instruction if budget_instruction else (
        budget_instruction_text(float(result.get("movement_budget_m") or 15.0))
        if pack.supports_movement_budget
        else ""
    )
    return {
        "type": "mission",
        "scenario_id": pack.scenario_id,
        "description": str(result.get("description") or message)[:300],
        "summary": fallback["summary"],
        "operator_report": _operator_report(assignments, scenario_id=pack.scenario_id),
        "budget_note": budget_note,
        "target_plan": target_plan,
        "target_plan_text": _target_plan_text(target_plan),
        "assignments": assignments,
        "metrics": fallback["metrics"],
        "termination_conditions": fallback["termination_conditions"],
        "initialization": [],
        "movement_budget_m": float(result.get("movement_budget_m") or 40.0) if pack.supports_movement_budget else 0.0,
        "max_world_steps": 48,
        "scenario": {"type": "generic", "scenario_id": pack.scenario_id},
        "task_area": None,
    }


# ═══════════════════════════════ per-UAV skill selection ═══════════════════════════════
def _allowed_skills_for(kind: str, scenario_id: str | None = None) -> list[str]:
    pack = _active_pack(scenario_id)
    configured = pack.allowed_skills_for(kind)
    return sorted(configured) if configured else sorted(SEAD_SKILLS[kind])


def default_plan(robot_id: str, mission) -> list[dict]:
    kind = doctrine.ROSTER[robot_id]["kind"]
    scenario_id = getattr(mission, "scenario_id", None)
    role_spec = _active_pack(scenario_id).role_spec(kind)
    if role_spec and role_spec.default_plan:
        return [
            {
                "step": int(step.get("step") or index),
                "skill": str(step["skill"]),
                "robot": robot_id,
                "parameters": dict(step.get("parameters") or {}),
            }
            for index, step in enumerate(role_spec.default_plan, start=1)
        ]
    if kind == "isr":
        return [{"step": 1, "skill": "sead_recon_patrol", "robot": robot_id, "parameters": {}}]
    if kind == "arm":
        # 集群战法：先集结编队，打击目标由执行段动态认领（不预先写死）。
        return [{"step": 1, "skill": "sead_aru_standby", "robot": robot_id, "parameters": {}}]
    return [
        {"step": 1, "skill": "sead_standoff_hold", "robot": robot_id, "parameters": {}},
        {"step": 2, "skill": "sead_await_clearance", "robot": robot_id, "parameters": {}},
    ]


def validate_plan(robot_id: str, steps, mission, *, allow_standoff_hold: bool = False) -> list[dict] | None:
    """Keep only role/type-valid, commander-bound and executable steps."""
    from skills.sead_skills import normalize_node

    kind = doctrine.ROSTER[robot_id]["kind"]
    allowed = SEAD_SKILLS[kind] | COGNITIVE_PASSTHROUGH
    cleaned: list[dict] = []
    seen = set()
    for index, step in enumerate(steps or [], start=1):
        if not isinstance(step, dict):
            continue
        skill = str(step.get("skill") or "").strip()
        if skill not in allowed:
            continue
        parameters = dict(step.get("parameters") or {})
        target = ""
        if skill == "sead_decoy_strike":
            # 集群战法：AR 打击目标由执行段动态认领，LLM 计划中的打击步骤一律剔除。
            continue
        elif skill == "sead_standoff_hold" and not allow_standoff_hold:
            # 初始选技阶段剔除冗余中间待命；重规划恢复阶段允许用 sead_standoff_hold 退回安全待机线。
            continue
        elif skill == "sead_strike":
            requested = normalize_node(parameters.get("target"))
            target = requested or mission.preferred.get(robot_id) or mission.claimable(robot_id) or ""
            if not target or not doctrine.target_allowed(kind, target):
                continue
            parameters = {"target": target}
        else:
            parameters = {}
        key = (skill, target)
        if key in seen:
            continue
        seen.add(key)
        cleaned.append({"step": index, "skill": skill, "robot": robot_id, "parameters": parameters})
    if not any(step["skill"] in SEAD_SKILLS[kind] for step in cleaned):
        return None
    if kind == "arm":
        if not any(step["skill"] == "sead_aru_standby" for step in cleaned):
            cleaned.insert(0, {"step": 0, "skill": "sead_aru_standby", "robot": robot_id,
                               "parameters": {}})
    if kind == "striker":
        if any(step["skill"] == "sead_strike" for step in cleaned) and not any(
                step["skill"] == "sead_await_clearance" for step in cleaned):
            first = next(i for i, step in enumerate(cleaned) if step["skill"] == "sead_strike")
            cleaned.insert(first, {"step": 0, "skill": "sead_await_clearance", "robot": robot_id, "parameters": {}})
    for index, step in enumerate(cleaned, start=1):
        step["step"] = index
    return cleaned


def plan_text(robot_id: str, steps) -> str:
    kind = doctrine.ROSTER[robot_id]["kind"]
    parts = []
    for step in steps:
        target = step.get("parameters", {}).get("target")
        parts.append(f"{step['skill']}({target})" if target else step["skill"])
    return f"{robot_id}（{doctrine.KIND_LABEL[kind]}）技能计划：" + " → ".join(parts)


# ═══════════════════════════════ commander entry ═══════════════════════════════
def run_commander_input(hooks: dict, *, message: str, display_message: str, mode: str, sid: str) -> None:
    """Entry point installed by server._run_commander_input when SIM_ADAPTER=afsim."""
    global _PENDING_PLAN
    state = hooks["state"]
    sead = hooks["adapter"]().mission
    # After a finished mission the survivors still fly their holding patterns, so a
    # recall (or a status request) stays an order instead of becoming a new mission.
    # 只有"短命令"才当跟进指令：完整任务书里常含"清场"等词，按关键词路由会把
    # 新一轮任务误判成 CLEARANCE（第 2 轮起 plan-timeout 的根因）。
    stripped = str(message or "").strip()
    holding = sead.phase in ("complete", "timeout") and not sead.hold_stop.is_set()
    followup = classify_followup(message)
    if hooks["mission_active"]() or (holding and followup and len(stripped) <= 20):
        _followup(hooks, message=message, display_message=display_message, sid=sid)
        return
    if stripped in QUICK_ORDERS:
        hooks["commander_reply"]("COMMANDER", sid, f"当前没有进行中的 DEAD 任务，“{stripped}”未执行。",
                                 intent="CHAT", message=display_message)
        return
    inventory_reply = hooks["inventory_reply"](message)
    if inventory_reply:
        hooks["commander_reply"]("COMMANDER", sid, inventory_reply, intent="CHAT", message=display_message)
        return
    conversational = mode == "chat" or (mode == "auto" and looks_like_question(message))
    # 时延口径起点：参谋分解耗时 = pending_ready_wall − mission_issued_wall（指标采集用）。
    sead.issued_wall = time.time()
    result = _commander_plan(hooks, message, conversational, sid=sid)
    if result.get("type") == "chat":
        state.agent_contexts.append_history("COMMANDER", "user", message)
        state.agent_contexts.append_history("COMMANDER", "assistant", str(result.get("reply") or ""))
        hooks["commander_reply"]("COMMANDER", sid, str(result.get("reply") or "AI智能参谋已就绪。"),
                                 intent="CHAT", message=display_message)
        return
    # 人在回路：拟制完成后不自动执行，等待指挥官在确认操作条上批准（新任务覆盖旧 pending）。
    plan_id = f"plan-{int(time.time() * 1000)}-{secrets.token_hex(3)}"
    with _PENDING_LOCK:
        _PENDING_PLAN = {
            "plan_id": plan_id,
            "result": result,
            "message": message,
            "display_message": display_message,
            "sid": sid,
        }
        sead.pending_ready_wall = time.time()
    if hooks.get("emit"):
        hooks["emit"]("plan_confirmation_state", plan_confirmation_snapshot(hooks))
    state.push_log("info", "任务分解已生成，等待指挥官确认执行", {"intent": "sead_pending"})
    hooks["commander_reply"]("COMMANDER", sid, result["operator_report"], intent="PENDING",
                             message=display_message, plan_id=plan_id)


def _alive_uav_states(hooks: dict) -> dict:
    """存活机队视图：注册机队按 adapter.alive 过滤（KILLED 残骸不参与）。

    三个消费点的统一存活锚点（2026-12-09 简报实时编成）：
    - commander_brief 编成段（LLM① 输入的"我方编成"）
    - handle_global_input 的 robot_states（_normalize_mission 校验/补齐锚点）
    - normalize_commander_result 的 live_robot_ids（assignments/peers 过滤到存活集）"""
    uav_states = hooks["uav_states"]() or {}
    try:
        adapter = hooks["adapter"]()
        alive = {rid: st for rid, st in uav_states.items() if adapter.alive(rid)}
    except Exception:
        return uav_states
    return alive or uav_states


def _commander_plan(hooks: dict, message: str, conversational: bool, sid: str = "") -> dict:
    from brain.commander import handle_global_input, render_order_reply
    from llm_client import get_client

    state = hooks["state"]
    emit_fn = hooks.get("emit")
    pack = _active_pack(message=message)

    def _stream_mark(payload: dict) -> None:
        """One commander_stream frame to the operator's socket (best-effort)."""
        if emit_fn and sid:
            try:
                emit_fn("commander_stream", payload, to=sid)
            except Exception:
                pass

    _stream_mark({"stage": "planning", "done": False})
    plan_started = time.monotonic()
    try:
        uav_states = _alive_uav_states(hooks)
        brief_text = commander_brief(uav_states, scenario_id=pack.scenario_id, message=message)
        with state.agent_contexts.conversation_lock("COMMANDER"):
            history = state.agent_contexts.history("COMMANDER")
            result = handle_global_input(
                message, history, get_client(module="planner"), uav_states,
                force_mission=not conversational, conversation_only=conversational,
                task_area=None, domain_brief=brief_text,
                scenario_pack=pack, brief_text=brief_text,
            )
        plan_seconds = time.monotonic() - plan_started
    except Exception as exc:
        plan_seconds = time.monotonic() - plan_started
        logger.exception("SEAD commander LLM failed")
        state.push_log("warning", f"参谋LLM 规划失败（{plan_seconds:.1f}s），回退到确定性任务分解：{exc}")
        result = None
    if conversational:
        _stream_mark({"done": True})
        return {"type": "chat", "reply": str((result or {}).get("reply") or
                                             _status_text(hooks) + "\n（可用指挥命令：清场 / 暂停 / 返航 / 汇报战况）")}
    if not result or result.get("type") != "mission" or not result.get("assignments"):
        normalized = fallback_commander_result(message, live_robot_ids=list(uav_states), scenario_id=pack.scenario_id)
        source = "deterministic_fallback"
    else:
        normalized = normalize_commander_result(result, message, live_robot_ids=list(uav_states), scenario_id=pack.scenario_id)
        source = "llm"
    # 第二次调用：基于校验后的分配流式生成正式作战命令正文（纯文本流式）。
    # 确定性兜底：渲染失败或漏掉任一分配机时，回退到既有 operator_report 模板文本。
    fallback_reply = normalized["operator_report"]
    _stream_mark({"stage": "reply", "done": False})
    rendered = None
    render_seconds = 0.0
    if source == "llm":
        def _on_reply(delta: str) -> None:
            if delta:
                _stream_mark({"stage": "reply", "delta": delta, "done": False})

        render_started = time.monotonic()
        rendered = render_order_reply(get_client(module="planner"), normalized, on_chunk=_on_reply)
        render_seconds = time.monotonic() - render_started
        if rendered:
            missing = [
                robot_id for robot_id in (item.get("robot_id") for item in normalized.get("assignments") or [])
                if robot_id and robot_id not in rendered and robot_id.replace("_", "-") not in rendered
            ]
            if missing:
                logger.warning("参谋回复渲染缺少 %s，回退确定性文本", missing)
                rendered = None
    # 第二段命令渲染的实际来源：大模型成功 / 大模型失败后回退 / 分解未用 LLM 因而未尝试。
    render_source = (
        ("llm" if rendered else "deterministic_fallback")
        if source == "llm" else "not_attempted"
    )
    if not rendered:
        _stream_mark({"stage": "reply", "delta": fallback_reply, "done": False})
        rendered = fallback_reply
    # 〔目标预案〕段（确定性拼接，与执行同源）：确认卡/命令文书向指挥官展示的
    # 是确认时刻真实存在、确认后将作为开局认领簿生效的初始配对。
    plan_text = normalized.get("target_plan_text")
    if not plan_text:
        normalized["target_plan"] = doctrine.preplan_pairing()
        plan_text = _target_plan_text(normalized["target_plan"])
        normalized["target_plan_text"] = plan_text
    budget_note = str(normalized.get("budget_note") or "") if pack.supports_movement_budget else ""
    normalized["operator_report"] = (rendered
                                     + (f"\n\n{budget_note}" if budget_note else "")
                                     + (f"\n\n{plan_text}" if plan_text else "")
                                     + f"\n\n〔任务分解来源：{'参谋LLM' if source == 'llm' else '确定性回退（LLM 输出不可用）'}；想定：{pack.short_name}〕")
    normalized["source"] = source
    normalized["commander_render_source"] = render_source
    state.push_log("info",
                   f"{pack.short_name} 任务分解完成（来源：{source}）——参谋规划耗时：任务分配 {plan_seconds:.1f}s、"
                   f"命令渲染 {render_seconds:.1f}s、合计 {plan_seconds + render_seconds:.1f}s",
                   {"intent": "sead_commander", "source": source, "scenario_id": pack.scenario_id,
                    "plan_seconds": round(plan_seconds, 1), "render_seconds": round(render_seconds, 1)})
    _stream_mark({"done": True})
    return normalized


# ═══════════════════════════════ mission start ═══════════════════════════════
def _seed_preplan_with_events(sead, plan: dict[str, str | None], is_alive) -> dict[str, str]:
    """落 plan 事件后把预案交给黑板。

    存活配对走 seed_preplan（逐条主黑板落 action="seed_applied"）；
    被存活过滤掉的配对在此落 action="seed_skipped", reason="platform_dead"
    （指标：预案生效/跳过计数）。返回实际生效的 {robot: node}。
    """
    seedable: dict[str, str] = {}
    for robot_id, node in (plan or {}).items():
        if is_alive(robot_id):
            seedable[robot_id] = node
            continue
        sead._log("plan", f"预案配对跳过：{robot_id}→{node}（平台已阵亡或不可用）",
                  action="seed_skipped", reason="platform_dead",
                  node=node, robot=robot_id)
    return sead.seed_preplan(seedable)


def _start_mission(hooks: dict, result: dict, *, message: str, display_message: str, sid: str,
                   order_reply: bool = True, confirm_text: str | None = None) -> None:
    state = hooks["state"]
    adapter = hooks["adapter"]()
    mission_id = f"mission-{int(time.time() * 1000)}-{secrets.token_hex(3)}"
    assignments = result["assignments"]
    robot_ids = [item["robot_id"] for item in assignments]

    from sead import agent_ctx
    agent_ctx.reset()   # a new mission starts with fresh per-UAV context snapshots

    state._ai_stop_event.clear()
    hooks["set_mode"]("ai", "DEAD mission accepted")

    # Prepare the SEAD blackboard first: if anything below raises, no AeroWeaver
    # mission has been opened yet and the operator gets a clear error.
    sead = adapter.mission
    scenario_id = str(result.get("scenario_id") or _active_pack(message=message).scenario_id)
    try:
        sead.reset(mission_id, scenario_id=scenario_id)
        adapter.clear_unresponsive()
        # 控制权整体移交：丢弃任务前待命驻留的租约并锁死其指令通道，
        # 否则续租泵会持续把待命航点重发进任务航路（UAV_6 偏航事故根因）。
        adapter.begin_mission_control()
        sead.commander_source = str(result.get("source") or "")
        sead.commander_render_source = str(result.get("commander_render_source") or "")
        sead.started_wall = time.time()
        # 录制对齐：把 mission_id 写进本段 AFSIM 录制 manifest（best-effort，不阻断任务）。
        tag_recording = getattr(adapter, "set_recording_mission", None)
        if callable(tag_recording):
            try:
                tag_recording(mission_id)
            except Exception:
                logger.warning("recording manifest mission tag failed: %s", mission_id)
        for item in assignments:
            robot_id = item["robot_id"]
            kind = doctrine.ROSTER[robot_id]["kind"]
            node = extract_node(item["task"]) if kind == "striker" else None
            if kind == "striker":
                # 集群战法：AR 目标由执行段动态认领，仅 striker 保留 LLM 偏好目标。
                sead.set_preferred(robot_id, node)
        # 预案式初始认领（2026-12-09）：确认卡〔目标预案〕在开局落进认领簿——AR 机
        # 独占认领预案目标、战斗机登记首打偏好；开机即死（无法到场）的飞机跳过，
        # 其预案目标保持无主可动态认领。执行期动态认领/改派机制原样保留为修正层。
        plan = result.get("target_plan") or doctrine.preplan_pairing()
        applied = _seed_preplan_with_events(sead, plan, adapter.alive)
        if applied:
            sead.log("目标预案生效（开局初始认领）：" + "、".join(
                f"{robot}→{node}" for robot, node in sorted(applied.items())), kind="order")
        sead.log("任务开始：" + str(result.get("description") or display_message), kind="mission")
        # 确认事件（指标：人在回路确认时延）：必须落在上面的 sead.reset(mission_id) 之后，
        # 否则会被新任务的空事件表清掉；也在各机执行线程启动之前，事件顺序稳定。
        if confirm_text is not None:
            sead.log(f"指挥官确认任务分解并开始执行：{confirm_text}",
                     kind="order", action="confirm")
    except Exception as exc:
        logger.exception("SEAD blackboard preparation failed")
        hooks["commander_reply"]("COMMANDER", sid, f"任务启动失败（DEAD 状态初始化）：{exc}",
                                 intent="ERROR", message=display_message)
        return

    try:
        links = state.agent_contexts.establish_links(robot_ids, mission_id)
        hooks["emit"]("uav_comm_links", {"mission_id": mission_id, "links": links}, to=sid)
        state.mission_progress.start(
            mission_id=mission_id,
            description=result.get("description") or display_message,
            strategy=result.get("summary") or "",
            assignments=assignments,
            metrics=result.get("metrics") or [],
            movement_budget_m=float(result.get("movement_budget_m") or 40.0),
            termination_conditions=result.get("termination_conditions") or [],
            operator_report=result["operator_report"],
            max_world_steps=48,
            scenario={"type": "generic"},
        )
        state.mission_progress.set_status(mission_id, "assigned")
    except Exception as exc:
        logger.exception("SEAD mission could not be opened in AeroWeaver")
        hooks["commander_reply"]("COMMANDER", sid, f"任务启动失败（任务管理器）：{exc}",
                                 intent="ERROR", message=display_message)
        return

    with _live_lock:
        _live.update({"sid": sid, "mission_id": mission_id, "hooks": hooks})
    adapter.notify = _notify

    state.agent_contexts.append_history("COMMANDER", "user", message)
    state.agent_contexts.append_history("COMMANDER", "assistant", result["operator_report"])
    hooks["emit_progress"](sid)
    hooks["emit"]("system_status", hooks["system_status"]())
    if order_reply:
        # 确认门路径（order_reply=False）已在 PENDING 气泡里展示过全文，不重复发送。
        hooks["commander_reply"]("COMMANDER", sid, result["operator_report"], intent="COMMAND",
                                 message=display_message, mission_id=mission_id)
    state.push_log("success", "DEAD 任务开始：" + str(result.get("description") or display_message),
                   {"intent": "mission_start", "mission_id": mission_id, "robot_ids": robot_ids})

    if not adapter.sim_alive():
        hooks["commander_reply"](
            "COMMANDER", sid,
            "⚠️ 尚未收到 AFSIM 仿真状态流：请确认已运行 run_sead_aw.ps1（Warlock + 桥）。",
            intent="WARN", message=display_message, mission_id=mission_id)
    # The ISR plans first so situational awareness starts as early as possible.
    with _SKILL_TIMING_LOCK:
        _SKILL_TIMING.clear()
    for item in sorted(assignments, key=lambda a: doctrine.ROBOT_IDS.index(a["robot_id"])):
        threading.Thread(target=_run_assignment, args=(hooks, item, sid, mission_id),
                         daemon=True, name=f"sead-{item['robot_id']}").start()
    threading.Thread(target=_supervise, args=(hooks, sid, mission_id), daemon=True,
                     name="sead-supervisor").start()


_IDLE_HOLD_STARTED = False


def start_idle_hold_once(hooks: dict) -> None:
    """桥连接后启动一次任务前待命驻留（进程级单例）。"""
    global _IDLE_HOLD_STARTED
    with _PENDING_LOCK:
        if _IDLE_HOLD_STARTED:
            return
        _IDLE_HOLD_STARTED = True
    threading.Thread(target=_idle_hold, args=(hooks,), daemon=True,
                     name="sead-idle-hold").start()


def _idle_hold(hooks: dict) -> None:
    """任务前空闲驻留：桥激活 control_platform 会清掉场景出生航路，飞机沿当前
    航向直飞漂移出任务区——后端主动下发待命往返（ISR 前沿线 / AR 出生往返柱 /
    重型战斗机防区外），确认门审阅期与任务前持续生效，任务启动后让位给任务线程。"""
    from sead import behavior_tree as bt

    adapter = hooks["adapter"]()
    for _ in range(90):
        if adapter.sim_alive():
            break
        if hooks["mission_active"]():
            return
        time.sleep(1.0)
    cyclers: dict[str, bt.LegCycler] = {}
    deadline = time.monotonic() + 120.0
    while not hooks["mission_active"]() and time.monotonic() < deadline:
        missing = [r for r in doctrine.ROBOT_IDS if r not in cyclers]
        for robot_id in missing:
            position = adapter.position_of(robot_id)
            if position is None:
                continue
            kind = doctrine.ROSTER[robot_id]["kind"]
            heading = float(position.get("heading_deg") or 0.0)
            if kind == "isr":
                points = doctrine.cycle_from(doctrine.ISR_PATROL, position["lat_deg"], position["lon_deg"], heading)
                label = "前沿巡逻"
            elif kind == "arm":
                points = doctrine.cycle_from(doctrine.ar_idle_hold(robot_id), position["lat_deg"], position["lon_deg"], heading)
                label = "待命往返"
            else:
                anchor = doctrine.STRIKER_STANDOFF[robot_id]
                points = doctrine.cycle_from(bt.standoff_pattern(anchor), position["lat_deg"], position["lon_deg"], heading)
                label = "防区外待机"
            cyclers[robot_id] = bt.LegCycler(bt.SeadContext(adapter, robot_id, "idle_hold"),
                                             points, label=label, respect_cancel=False)
        if not missing:
            break
        time.sleep(1.0)
    while not (hooks["mission_active"]() or adapter.mission_control_active):
        if not adapter.sim_alive():
            return                      # 仿真结束
        for robot_id, cycler in list(cyclers.items()):
            if not adapter.alive(robot_id):
                continue
            try:
                cycler.step()
            except RuntimeError as exc:
                # 任务控制锁拒收（mission_in_progress）属预期让位，不算故障。
                logger.warning("idle hold stood down for %s: %s", robot_id, exc)
                cyclers.pop(robot_id, None)
            except Exception:
                logger.exception("idle hold cycler failed for %s", robot_id)
                cyclers.pop(robot_id, None)
        time.sleep(0.5)


def pending_plan_snapshot() -> dict | None:
    """待确认槽只读快照（指挥侧 MCP 工具用）；无待确认方案时返回 None。

    只暴露指挥官关心的字段（战报文本/任务描述/原始指令），不透出内部字段。"""
    with _PENDING_LOCK:
        pending = _PENDING_PLAN
        if not pending:
            return None
        result = pending.get("result") or {}
        return {
            "plan_id": str(pending.get("plan_id") or ""),
            "operator_report": str(result.get("operator_report") or ""),
            "description": str(result.get("description") or ""),
            "message": str(pending.get("message") or ""),
            "target_plan": result.get("target_plan") or {},
        }


def plan_confirmation_snapshot(hooks: dict | None = None) -> dict:
    """确认卡的权威状态：供新连接、切页及其他标签页恢复同一份事实。

    PENDING 消息是历史文书，不因其仍在消息库就永远可操作。确认/取消结果覆盖该
    plan_id；其后生成的新 pending 则是新卡，可独立审阅。没有后端 id 的旧消息由
    mission_active 在前端兜底，避免升级前遗留卡片在执行中重新长出确认按钮。
    """
    with _PENDING_LOCK:
        pending = _PENDING_PLAN
        return {
            "pending_plan_id": str((pending or {}).get("plan_id") or ""),
            "decisions": dict(_PLAN_DECISIONS),
            "mission_active": bool(hooks and hooks["mission_active"]()),
        }


def confirm_pending_plan(hooks: dict, *, approved: bool, sid: str = "", plan_id: str = "") -> None:
    """人在回路：确认/取消指定任务卡；结果持久于后端并广播给全部标签页。

    plan_id 防止旧卡误确认新方案；同一卡重复点击只回执，不重复启动任务。
    """
    global _PENDING_PLAN
    state = hooks["state"]
    decision = "confirmed" if approved else "cancelled"
    with _PENDING_LOCK:
        pending = _PENDING_PLAN
        current_id = str((pending or {}).get("plan_id") or "")
        if (plan_id and str(plan_id) in _PLAN_DECISIONS) or (pending and current_id in _PLAN_DECISIONS):
            error = "该任务方案已处理，不会重复执行。"
        elif plan_id and current_id and str(plan_id) != current_id:
            error = "该方案已被新方案取代，请审阅最新任务卡。"
        else:
            error = ""
            if pending and current_id:
                _PLAN_DECISIONS[current_id] = decision
                while len(_PLAN_DECISIONS) > _PLAN_DECISIONS_MAX:
                    _PLAN_DECISIONS.pop(next(iter(_PLAN_DECISIONS)))
            _PENDING_PLAN = None
    # 快照会再次获取 _PENDING_LOCK；emit/回执也绝不放在锁内执行。
    if error:
        if hooks.get("emit"):
            hooks["emit"]("plan_confirmation_state", plan_confirmation_snapshot(hooks))
        hooks["commander_reply"]("COMMANDER", sid, error, intent="CHAT")
        return
    target_sid = (pending or {}).get("sid") or sid
    if hooks.get("emit"):
        hooks["emit"]("plan_confirmation_state", plan_confirmation_snapshot(hooks))
    if not pending:
        hooks["commander_reply"]("COMMANDER", sid, "当前没有待确认的任务计划。", intent="CHAT")
        return
    if approved:
        hooks["commander_reply"]("COMMANDER", target_sid, "已确认，任务开始执行。", intent="ORDER",
                                 message=pending.get("display_message") or "")
        # 确认事件由 _start_mission 在黑板 reset 之后落盘（见 confirm_text 参数）——
        # 在这里落会被 sead.reset() 清掉，导致指标缺确认锚点。
        description = str((pending.get("result") or {}).get("description")
                          or pending.get("display_message") or "")
        _start_mission(hooks, pending["result"], message=pending.get("message") or "",
                       display_message=pending.get("display_message") or "",
                       sid=target_sid, order_reply=False, confirm_text=description)
    else:
        state.push_log("info", "指挥官取消任务分解，未执行", {"intent": "sead_pending"})
        hooks["commander_reply"]("COMMANDER", target_sid, "已取消该任务分解，未执行。",
                                 intent="CHAT", message=pending.get("display_message") or "")


def _notify(robot_id: str, text: str, kind: str, details: dict | None = None,
            chat: bool = True, log_text: str | None = None) -> None:
    """Operator-facing channel for behavior trees (installed on the adapter).

    chat=False 的技术性报文（航路 ACK 正常确认等）只进日志流水，不进指挥通信；
    log_text 允许日志保留全字段诊断而聊天只显示精简文案。"""
    with _live_lock:
        live = dict(_live)
    hooks = live.get("hooks")
    if not hooks:
        return
    try:
        metadata = {"intent": "sead_agent", "robot_id": robot_id}
        if details:
            metadata.update({key: value for key, value in details.items() if key != "message"})
        level = kind if kind in ("info", "success", "warning", "error") else "info"
        hooks["state"].push_log(level, f"[{robot_id}] {log_text or text}", metadata)
        if chat:
            hooks["agent_message"](robot_id, "COMMANDER", text, live.get("sid"),
                                   mission_id=live.get("mission_id") or "", kind="agent", inject=True)
    except Exception:
        logger.exception("SEAD notify failed")


# ═══════════════════════════════ per-UAV assignment ═══════════════════════════════
def _run_assignment(hooks: dict, assignment: dict, sid: str, mission_id: str) -> None:
    state = hooks["state"]
    adapter = hooks["adapter"]()
    sead = adapter.mission
    robot_id = assignment["robot_id"]
    task = assignment["task"]
    kind = doctrine.ROSTER[robot_id]["kind"]
    peers = [p for p in assignment.get("coordination_peers") or [] if p != robot_id]
    state.agent_contexts.update_task(robot_id, task, "planning")
    hooks["agent_message"]("COMMANDER", robot_id, task, sid, mission_id=mission_id,
                           kind="assignment", inject=False)
    # 建链报文：只维护链路图与日志，不再把 100+ 字重复任务文本 inject 进友机 LLM 历史（省 ~5000 token）。
    for peer in peers:
        hooks["agent_message"](robot_id, peer,
                               f"数据链已建立（受领任务：{task.splitlines()[0]}）",
                               sid, mission_id=mission_id, kind="peer", inject=False, chat=False)
    # 受领确认回告指挥官（中文一句话；单机视图只落在发言机自己的视图）。
    hooks["agent_message"](robot_id, "COMMANDER",
                           f"已建立数据链（与其余 {len(peers)} 机互通），受领任务：{task.splitlines()[0]}",
                           sid, mission_id=mission_id, kind="agent", inject=True)
    # 每机重规划次数（指标）：聚合本机每次 execute_plan 返回的 execution["replans"]
    # （AR 集群接续段与战斗机清剿段会多次执行计划，计数应为累计值）。
    executions_run = 0
    replan_total = 0
    try:
        state.mission_progress.record_decision(mission_id, robot_id)
        hooks["emit_progress"](sid)
        steps, source = _select_skills(hooks, robot_id, task, peers=peers)
        sead.set_plan_source(robot_id, source, initial=True)
        hooks["agent_message"](robot_id, "COMMANDER",
                               plan_text(robot_id, steps) + f"（技能选择来源：{'LLM' if source == 'llm' else '默认计划'}）",
                               sid, mission_id=mission_id, kind="agent", inject=True)
        state.mission_progress.record_plan(mission_id, robot_id, 0.0)
        state.agent_contexts.update_task(robot_id, task, "executing")
        execution = hooks["execute_plan"](task, steps, sid, robot_id, reply_to="COMMANDER") or {}
        executions_run += 1
        replan_total += _execution_replans(execution)
        success = bool(execution.get("success"))
        summary = str(execution.get("summary") or "")

        # 反辐射突击集群：集结编队（standby）返回后进入动态接续段——循环认领存活
        # 雷达目标逐一撞击；目标被友机抢先摧毁（树 SUCCESS）或撞击未中（FAILURE，
        # 技能收尾已释放认领）时自动改打其余存活雷达；全部雷达被友机认领时编入
        # 跟进组随队共打（不滞留待命）；全部雷达摧毁则本机转掩护位结束。
        if kind == "arm" and success and adapter.alive(robot_id) and not sead.cancelled():
            from sead import agent_ctx

            cluster_deadline = time.monotonic() + 2400.0   # 集群段安全上限
            fail_streak = 0
            while (not sead.cancelled() and adapter.alive(robot_id)
                   and not sead.is_recalled(robot_id)
                   and time.monotonic() < cluster_deadline):
                if all(sead.target_destroyed(node) for node in doctrine.RADAR_TARGET_PRIORITY):
                    success = True
                    summary = (summary + "；" if summary else "") + "全部存活雷达目标已摧毁，本机转编队掩护位"
                    break
                target = sead.claim_next(robot_id, sim_time=_sim_now(adapter))
                if not target:
                    # 5 机对 4 雷达：全部雷达被友机独占认领时编入跟进组随队打击，
                    # 不再滞留编队掩护位干等队友战损（UAV_6 "慢半拍" 的直接来源）。
                    target = sead.pair_follow_target(robot_id)
                if not target:
                    if sead.claimable(robot_id):
                        continue            # 刚被队友抢认领 → 立即重试
                    time.sleep(2.0)         # 队友打击进行中：编队掩护位等待
                    continue
                task = task + f"\n〔集群动态认领：{target}（{doctrine.NODES[target]['label']}）〕"
                steps = [{"step": 1, "skill": "sead_decoy_strike", "robot": robot_id,
                          "parameters": {"target": target}}]
                sead.set_plan_source(robot_id, "dynamic_claim")
                agent_ctx.record_dynamic_dispatch(
                    robot_id, task=task, plan=steps,
                    note="集群动态认领由任务黑板确定性分配，无需再次调用 LLM。")
                state.agent_contexts.update_task(robot_id, task, "executing")
                if sead.paired.get(robot_id) == target:
                    hooks["agent_message"](robot_id, "COMMANDER",
                                           f"{robot_id} 全部雷达已被友机认领，编入跟进组与友机共打 {target}，随队立即进入打击段。",
                                           sid, mission_id=mission_id, kind="agent", inject=True)
                else:
                    hooks["agent_message"](robot_id, "COMMANDER",
                                           f"{robot_id} 集群动态认领存活雷达目标 {target}，目标类型与认领校验通过。",
                                           sid, mission_id=mission_id, kind="agent", inject=True)
                execution = hooks["execute_plan"](task, steps, sid, robot_id, reply_to="COMMANDER") or {}
                executions_run += 1
                replan_total += _execution_replans(execution)
                success = bool(execution.get("success"))
                summary = str(execution.get("summary") or "")
                if sead.arm_impact.get(target) == robot_id:
                    break                   # 本机撞击已在飞（终端段），等 AwImpact 结果
                # 友机撞击在飞（跟进机被 FlyToMarked 提前劝退的形态）不跳出：照常
                # 释放/退避后重认领，目标被友机摧毁即按黑板改派下一目标（2026-12-08）。
                # 未消耗且树结束（被友机摧毁 SUCCESS / 撞击未中 FAILURE）→ 释放认领后改打下一目标
                sead.release_claim(target, robot_id)
                if not success and adapter.alive(robot_id) and not sead.cancelled():
                    # 快速失败退避：撞击未中或标记暂失效时按 10s→20s→30s 递增等待，
                    # 避免每几秒重领-重发一条终端航路的指令风暴（UAV_6 事故形态）。
                    fail_streak += 1
                    _hold_between_runs(adapter, robot_id)
                    time.sleep(min(10.0 * fail_streak, 30.0))
                else:
                    fail_streak = 0

        if kind == "striker":
            success, summary, mopup_replans = _truck_mopup(
                hooks, robot_id, task, sid, mission_id, success, summary)
            replan_total += mopup_replans
        elif kind == "arm":
            target = sead.arm_target(robot_id)
            if target and sead.target_destroyed(target):
                success = True
            if not adapter.alive(robot_id):
                success, summary = True, (summary or "平台已消耗") + "；AR-UAV 撞击任务已终止"
        state.mission_progress.record_result(mission_id, robot_id, success, 0.0, summary)
        ready = sead.all_destroyed() or kind == "arm"
        state.mission_progress.record_termination_vote(
            mission_id, robot_id, ready,
            summary if ready else "仍在执行自身子任务",
            [node for node in doctrine.NODE_PRIORITY if sead.target_destroyed(node)],
            [] if ready else ["等待全部红方节点确认摧毁"],
        )
        state.agent_contexts.update_task(robot_id, task, "ready" if ready else "continuing")
    except Exception as exc:
        if state._ai_stop_event.is_set() or sead.cancelled():
            state.agent_contexts.update_task(robot_id, task, "cancelled")
            return
        logger.exception("DEAD assignment failed for %s", robot_id)
        state.agent_contexts.update_task(robot_id, task, "error")
        state.mission_progress.record_result(mission_id, robot_id, False, 0.0, str(exc))
    finally:
        if kind == "arm":
            sead.finish_arm_assignment(robot_id)
        # 每机重规划计数落 agent_ctx（指标：uavs.csv 的 replans；面板只读展示）。
        # 合成 skill 名不会命中正在运行的技能，故只更新 replans 字段，不改执行状态。
        if executions_run:
            try:
                from sead import agent_ctx
                agent_ctx.record_execution(robot_id, skill="sead_assignment",
                                           status="done", replans=replan_total)
            except Exception:
                logger.exception("record replans failed for %s", robot_id)
        hooks["emit_progress"](sid)


def _peer_summary(peers: list[str] | None, robot_id: str) -> str:
    """Compact one-line peer role summary instead of repeating full task paragraphs."""
    ids = [rid for rid in (peers or doctrine.ROBOT_IDS) if rid != robot_id and rid in doctrine.ROSTER]
    if not ids:
        return ""
    grouped: list[tuple[str, list[str]]] = []
    for rid in ids:
        label = doctrine.ROSTER[rid]["callsign"]
        if grouped and grouped[-1][0] == label:
            grouped[-1][1].append(rid)
        else:
            grouped.append((label, [rid]))
    parts = []
    for label, members in grouped:
        span = f"{members[0]}~{members[-1]}" if len(members) > 2 else "、".join(members)
        parts.append(f"{span}({label})")
    return "，".join(parts)


def _execution_replans(execution: dict | None) -> int:
    """executor 返回的 execution["replans"] → 非负整数（缺字段/脏值按 0）。"""
    try:
        return max(0, int((execution or {}).get("replans") or 0))
    except (TypeError, ValueError):
        return 0


def _select_skills(hooks: dict, robot_id: str, task: str, *, peers: list[str] | None = None) -> tuple[list[dict], str]:
    """One LLM call: the UAV chooses skills from its own skill table. Validated, else default plan."""
    from sead import agent_ctx

    mission = hooks["adapter"]().mission
    scenario_id = getattr(mission, "scenario_id", None)
    pack = _active_pack(scenario_id)
    kind = doctrine.ROSTER[robot_id]["kind"]
    allowed = _allowed_skills_for(kind, scenario_id)
    peer_text = _peer_summary(peers, robot_id)
    budget_note = _budget_note(hooks, hooks["state"].mission_progress.mission_id()) if pack.supports_movement_budget else ""
    directive = _planning_directive(
        task, kind, allowed, budget_note=budget_note,
        peer_summary=peer_text, scenario_id=pack.scenario_id,
    )
    response = None
    steps = None
    plan_started = time.monotonic()
    try:
        try:
            response = hooks["agent_plan"](
                robot_id, directive,
                plan_only=True, scenario_pack=pack, robot_role=kind,
                allowed_skills=allowed, max_tokens=300,
            )
        except TypeError:
            # Backward compatibility for test mocks that only accept (robot_id, directive)
            response = hooks["agent_plan"](robot_id, directive)
        steps = response.get("plan") if response and response.get("type") == "plan" else None
    except Exception:
        logger.exception("UAV skill-selection LLM failed for %s", robot_id)
        steps = None
    finally:
        elapsed = time.monotonic() - plan_started
        logger.info("%s %s 技能选择耗时 %.1fs", pack.short_name, robot_id, elapsed)
        with _SKILL_TIMING_LOCK:
            _SKILL_TIMING[robot_id] = elapsed
            complete = len(_SKILL_TIMING) >= len(doctrine.ROBOT_IDS)
            values = list(_SKILL_TIMING.values())
        if complete:
            hooks["state"].push_log(
                "info",
                f"8 机技能选择耗时：最长 {max(values):.1f}s / 合计 {sum(values):.1f}s（并行）",
                {"intent": "sead_plan_timing",
                 "max_seconds": round(max(values), 1), "total_seconds": round(sum(values), 1)},
            )
    # Local models cannot overwrite the commander-assigned target on the blackboard.
    validated = validate_plan(robot_id, steps, mission)
    if validated is None:
        try:
            hooks["state"].push_log("info",
                f"{robot_id} 的 LLM 技能计划不可执行，改用默认计划。LLM 返回类型={response.get('type') if response else None}；"
                f"计划={json.dumps(steps, ensure_ascii=False)[:300] if steps else None}",
                {"intent": "sead_plan_fallback", "robot_id": robot_id})
        except Exception:
            pass
        validated, source = default_plan(robot_id, mission), "llm_invalid_fallback"
    else:
        source = "llm"
    # Console Skill panel: keep what this agent was told, asked, answered and plans to do.
    agent_ctx.record_selection(
        robot_id, task=task, kind=kind, allowed=allowed, directive=directive,
        response=response, plan=validated, source=source)
    return validated, source


def _budget_note(hooks: dict, mission_id: str) -> str:
    """共享决策预算段（仅在 supports_movement_budget=True 的想定下生效）。"""
    if not mission_id:
        return ""
    try:
        from brain.commander import budget_instruction_text

        budget = float(hooks["state"].mission_progress.movement_budget(mission_id) or 0.0)
        return budget_instruction_text(budget) if budget > 0 else ""
    except Exception:
        return ""


def _planning_directive(
    task: str,
    kind: str,
    allowed: list[str],
    budget_note: str = "",
    *,
    peer_summary: str = "",
    scenario_id: str | None = None,
) -> str:
    """Build a concise, high-signal user directive for Call 3 (zero duplicated prose)."""
    pack = _active_pack(scenario_id)
    extra: list[str] = []
    if budget_note and pack.supports_movement_budget:
        extra.append(budget_note)
    if peer_summary:
        extra.insert(0, f"友机编成：{peer_summary}")
    lines = [f"受领任务：{task}"]
    lines.extend(extra)
    lines.append(f"允许技能：{', '.join(allowed)}")
    return "\n".join(lines)


def _truck_mopup(hooks: dict, robot_id: str, task: str, sid: str, mission_id: str,
                 success: bool, summary: str) -> tuple[bool, str, int]:
    """Engage residual role-valid targets; pause and resume without losing the mission.

    返回 (success, summary, replans)：replans 是本段各次 execute_plan 的重规划次数之和，
    由 _run_assignment 汇总进 agent_ctx（指标：每机重规划次数）。"""
    state = hooks["state"]
    adapter = hooks["adapter"]()
    sead = adapter.mission
    notes = [summary] if summary else []
    idle_announced = False
    waiting_announced = False
    replans = 0
    while (not sead.cancelled() and hooks["mission_active"]() and adapter.alive(robot_id)
           and not sead.is_recalled(robot_id) and not sead.all_destroyed()):
        if not sead.strike_permitted():
            if not waiting_announced:
                waiting_announced = True
                hooks["agent_message"](robot_id, "COMMANDER",
                                       f"{robot_id} 保持防区外待机，等待人工清场或暂停解除。",
                                       sid, mission_id=mission_id, kind="agent", inject=True)
            held = hooks["execute_plan"](
                task, [{"step": 1, "skill": "sead_await_clearance", "robot": robot_id, "parameters": {}}],
                sid, robot_id, reply_to="COMMANDER") or {}
            replans += _execution_replans(held)
            notes.append(str(held.get("summary") or "防区外等待清场"))
            if not held.get("success"):
                break
            waiting_announced = False
            continue
        target = sead.claim_next(robot_id, sim_time=_sim_now(adapter))
        if not target:
            if not idle_announced:
                idle_announced = True
                if sead.strike_permitted():
                    detail = ("清场已生效，残余红方单元已全部摧毁，本机打击任务完成；"
                              "在防区外待命，可下令返航。")
                else:
                    detail = "暂无可认领的残余红方目标，在防区外保持待机。"
                hooks["agent_message"](robot_id, "COMMANDER",
                                       f"{robot_id} {detail}",
                                       sid, mission_id=mission_id, kind="agent", inject=True)
            held = hooks["execute_plan"](
                task, [{"step": 1, "skill": "sead_standoff_hold", "robot": robot_id, "parameters": {}}],
                sid, robot_id, reply_to="COMMANDER") or {}
            replans += _execution_replans(held)
            if not held.get("success"):
                notes.append(str(held.get("summary") or "防区外待机中断"))
                break
            notes.append(str(held.get("summary") or "防区外待机"))
            idle_announced = False
            continue
        state.mission_progress.record_decision(mission_id, robot_id)
        # 清剿续战与 AR 集群接续循环同构：每轮认领都更新技能页的规划记录与任务卡，
        # 否则"本次规划候选（任务记录）"永远停在初始分解的"待机等待清场"，指挥官
        # 看不到本机实际受领的滑翔弹打击目标（2026-12-08 指挥官报告）。
        kind = doctrine.ROSTER[robot_id]["kind"]
        task = task + f"\n〔清剿动态认领：{target}（{doctrine.NODES[target]['label']}）〕"
        steps = [{"step": 1, "skill": "sead_strike", "robot": robot_id, "parameters": {"target": target}}]
        sead.set_plan_source(robot_id, "mopup")
        from sead import agent_ctx
        agent_ctx.record_dynamic_dispatch(
            robot_id, task=task, plan=steps,
            note="清剿续战由任务黑板确定性认领，无需再次调用 LLM。")
        state.agent_contexts.update_task(robot_id, task, "executing")
        hooks["agent_message"](robot_id, "COMMANDER",
                               f"{robot_id} 继续打击残余红方目标 {target}。",
                               sid, mission_id=mission_id, kind="agent", inject=True)
        execution = hooks["execute_plan"](
            task, steps, sid, robot_id, reply_to="COMMANDER") or {}
        replans += _execution_replans(execution)
        if execution.get("success") or sead.target_destroyed(target):
            sead.release_claim(target, robot_id)
        notes.append(str(execution.get("summary") or f"{target} 打击结束"))
        if not execution.get("success"):
            sead.release_claim(target, robot_id)
            if not adapter.sleep_unless_cancelled(15.0):
                break
    return success, "；".join(notes), replans


# ═══════════════════════════════ follow-up orders ═══════════════════════════════
def _hold_between_runs(adapter, robot_id: str) -> None:
    """退避窗口内给 AR 一条朝集结方向的滞留航路。

    打击失败后若不补指令，租约到期飞机会回落场景默认往返航线（出生柱北飞——
    2026-12-07 指挥官看到"往西北飞"的直接来源）。朝集结点滞留 8 km 既防止
    航路回落，也把飞机拉出红方接战包线，为下一次认领保持节奏。
    """
    try:
        position = adapter.position_of(robot_id)
        if not position:
            return
        lat, lon = position["lat_deg"], position["lon_deg"]
        n, e = doctrine.to_km_offsets(lat, lon, doctrine.AR_GROUP_CENTRE[0], doctrine.AR_GROUP_CENTRE[1])
        dist = (n * n + e * e) ** 0.5 or 1.0
        scale = min(8.0, dist) / dist
        hold_lat, hold_lon = doctrine.offset_km(lat, lon, n * scale, e * scale)
        adapter.fly_to(robot_id, hold_lat, hold_lon, doctrine.AR_GROUP_CENTRE[2],
                       doctrine.AR_ATTACK_TRANSITION_SPEED_MPS, label="打击间隙滞留",
                       owner="cluster_backoff")
    except Exception:
        logger.debug("strike-gap hold failed for %s", robot_id, exc_info=True)


def _status_text(hooks: dict) -> str:
    sead = hooks["adapter"]().mission
    info = sead.summary()
    destroyed = [f"{node}（{doctrine.NODES[node]['label']}，{info['node_destroyed_by'].get(node) or '?'}）"
                 for node in info["nodes_destroyed"]]
    alive = [f"{node}（{doctrine.NODES[node]['label']}）" for node in info["nodes_alive"]]
    clearance = "已下达" if info["clearance"] else "未下达（重型战斗机禁止开火）"
    fleet = []
    snapshot = hooks["adapter"]().get_robot_snapshot()
    for robot_id in doctrine.ROBOT_IDS:
        item = snapshot.get(robot_id) or {}
        state_text = "在线" if item.get("alive") else "已损失/已消耗"
        fleet.append(f"{robot_id} {item.get('motion_mode', '')} {state_text}")
    radar_clear = bool(info["radar_clear"])
    radar_state = "已清除" if radar_clear else "尚未全部清除（存活：" + "、".join(info["surviving_radars"]) + "）"
    marked = len(info.get("marked_nodes") or {})
    return (
        f"【DEAD 战况】红方节点 {len(info['nodes_destroyed'])}/{info['nodes_total']} 已摧毁；"
        f"人工清场指令：{clearance}；雷达网：{radar_state}；ISR 有效标记累计：{marked} 个节点。\n"
        + ("已摧毁：" + "、".join(destroyed) + "\n" if destroyed else "")
        + ("仍存活：" + "、".join(alive) + "\n" if alive else "")
        + "我方：" + "；".join(fleet)
    )


def _sim_now(adapter) -> float | None:
    """读适配器当前仿真钟（桥 10Hz 更新），供指挥指令打时间戳，避免黑板 1 秒缓存误差。"""
    try:
        value = adapter.world().sim_time_s
    except Exception:
        return None
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _followup(hooks: dict, *, message: str, display_message: str, sid: str) -> None:
    state = hooks["state"]
    adapter = hooks["adapter"]()
    sead = adapter.mission
    order = classify_followup(message)
    intent = "ORDER"
    if order == "CLEARANCE" and sead.phase == "complete":
        # A finished mission needs no clearance; the fighters are back on their standoff pattern.
        reply = "任务已完成：全部红方节点均已摧毁，无需再下达清场指令。"
        hooks["commander_reply"]("COMMANDER", sid, reply, intent="ORDER", message=display_message,
                                 mission_id=sead.mission_id or "")
        return
    if order == "CLEARANCE":
        # 清场回复必须如实反映当前可打击目标集：反辐射集群可能已把 SAM 阵地打完，
        # 只剩指挥所甚至什么都不剩——这时"获准开火"式回复会误导指挥官。
        fresh = sead.grant_clearance(message, sim_time=_sim_now(adapter))
        destroyed_by = sead.summary().get("node_destroyed_by") or {}
        ground_targets = [node for node in doctrine.STRIKER_TARGET_PRIORITY
                          if not sead.target_destroyed(node)]
        if ground_targets:
            target_text = "、".join(f"{node}（{doctrine.NODES[node]['label']}）" for node in ground_targets)
            reply = (f"清场指令已下达：重型战斗机获准开火，可打击目标：{target_text}；"
                     "将自动抵近、毁伤评估并在未命中时补射。" if fresh else
                     f"清场许可此前已生效，重型战斗机正在打击序列中（可打击目标：{target_text}）。")
            if not sead.radar_clear():
                reply += ("\n注意：雷达网尚未全部清除，仍存活雷达载体："
                          + "、".join(sead.surviving_radars())
                          + "。重型战斗机已将其一并纳入清剿序列，本次清场按您的人工指挥决策执行。")
        else:
            attribution = "、".join(f"{node}（{destroyed_by.get(node) or '?'} 战果）"
                                   for node in doctrine.NODE_PRIORITY
                                   if sead.target_destroyed(node))
            reply = (f"清场指令已下达；红方节点已全部摧毁（{attribution}），"
                     "重型战斗机已无空地打击目标。" if fresh else
                     f"清场许可此前已生效；红方节点已全部摧毁（{attribution}），本次无新增打击任务。")
            reply += "\n重型战斗机保持防区外待命，可下令返航。"
    elif order == "HOLD":
        fresh = sead.order_hold(sim_time=_sim_now(adapter))
        reply = "暂停指令已下达：重型战斗机保持待机，不再发射。" if fresh else "重型战斗机已处于待机状态。"
    elif order == "RTB":
        # 返航（正式指令，2026-12-07）：全体存活飞机真飞回出生空域，并在执行记录
        # /任务卡同步"返航中"状态——此前"返航"混在 ABORT 里只释放航路，界面停留
        # 在旧战果状态（指挥官看到打完返航后卡片仍显示"滑翔弹打击·已完成"）。
        sead.order_rtb(sim_time=_sim_now(adapter))
        from sead import agent_ctx

        snapshot_map = adapter.get_robot_snapshot()
        returning = []
        for robot_id in doctrine.ROBOT_IDS:
            item = snapshot_map.get(robot_id) or {}
            if not item.get("alive"):
                continue
            spec = doctrine.SPAWN[robot_id]
            try:
                ack = adapter.fly_to(robot_id, spec[0], spec[1], spec[2],
                                     doctrine.ROSTER[robot_id]["speed_mps"],
                                     label="返航-出生空域", owner="rtb")
            except Exception:
                logger.exception("RTB fly_to failed for %s", robot_id)
                ack = {"status": "REJECTED", "reason": "fly_to_failed"}
            agent_ctx.record_execution(robot_id, skill="sead_rtb", status="rtb",
                                       summary="返航：返回出生空域待命")
            state.agent_contexts.update_task(robot_id, "返航：返回出生空域待命", "rtb")
            returning.append(f"{robot_id}（指令{ack.get('status')}）")
        if returning:
            reply = ("返航指令已下达：" + "、".join(returning)
                     + " 正在返回出生空域，态势页已同步显示返航状态；到达后按出生航线巡回待命。")
            if not sead.all_destroyed():
                reply += "\n注意：任务尚未全部完成，各机行为树仍可能重新受领目标。"
        else:
            reply = "当前没有存活的飞机可以返航。"
    elif order == "ABORT":
        sead.order_abort()
        for robot_id in doctrine.ROBOT_IDS:
            try:
                adapter.release(robot_id)
            except Exception:
                pass
        reply = "中止指令已下达：全体无人机释放外部航路，恢复默认待机航线（等效返航）。"
    elif order == "STATUS":
        reply = _status_text(hooks)
    else:
        intent = "CHAT"
        reply = _converse(hooks, message, sid=sid)
    state.agent_contexts.append_history("COMMANDER", "user", message)
    state.agent_contexts.append_history("COMMANDER", "assistant", reply)
    state.push_log("info", f"指挥官后续指令（{order or '对话'}）：{display_message}",
                   {"intent": "sead_followup", "order": order})
    hooks["commander_reply"]("COMMANDER", sid, reply, intent=intent, message=display_message,
                             mission_id=sead.mission_id or "")


def _converse(hooks: dict, message: str, sid: str = "") -> str:
    from brain.commander import CommanderNarrativeStream, handle_global_input
    from llm_client import get_client

    emit_fn = hooks.get("emit")

    def _stream_mark(payload: dict) -> None:
        if emit_fn and sid:
            try:
                emit_fn("commander_stream", payload, to=sid)
            except Exception:
                pass

    narrative = CommanderNarrativeStream()

    def _on_chunk(delta: str) -> None:
        visible = narrative.feed(delta) if delta else ""
        if visible:
            _stream_mark({"stage": "reply", "delta": visible, "done": False})

    _stream_mark({"stage": "reply", "done": False})
    try:
        with hooks["state"].agent_contexts.conversation_lock("COMMANDER"):
            result = handle_global_input(
                message, hooks["state"].agent_contexts.history("COMMANDER"), get_client(module="planner"),
                hooks["uav_states"](), conversation_only=True, task_area=None,
                domain_brief=commander_brief(_alive_uav_states(hooks)) + "\n\n当前战况：\n" + _status_text(hooks),
                on_chunk=_on_chunk,
            )
        reply = str(result.get("reply") or "").strip()
        if reply:
            return reply
    except Exception:
        logger.exception("SEAD conversation LLM failed")
    finally:
        _stream_mark({"done": True})
    return _status_text(hooks) + "\n（可用指挥命令：清场 / 暂停 / 返航 / 汇报战况）"


# ═══════════════════════════════ per-UAV operator input ═══════════════════════════════
def _agent_status_text(robot_id: str, hooks: dict) -> str:
    """一行该机状态：任务/阶段 + 实时位置与运动（来自 AFSIM 状态流）。"""
    state = hooks["state"]
    context = state.agent_contexts.ensure(robot_id)
    task = str(context.get("last_task") or "").strip() or "未分配任务"
    status = str(context.get("status") or "idle")
    own = state.world_model.get_world_state().get("robots", {}).get(robot_id, {})
    position = own.get("position") or []
    line = f"{robot_id} 当前任务：{task}（阶段={status}）"
    if position:
        line += f"；位置[km 北,km 东,-高度]={position}"
    heading = own.get("heading_deg")
    speed = own.get("speed_mps")
    if heading is not None:
        line += f"；航向={float(heading):.0f}°"
    if speed is not None:
        line += f"；速度={float(speed):.0f}m/s"
    return line


def run_agent_input(robot_id: str, message: str, display_message: str, sid: str) -> None:
    """SEAD 单机通路：指挥官在某架 UAV 的视图里下达本机指令或提问。

    返航/中止 → 仅释放该机外部航路（真实返航，其余无人机不受影响）；状态 → 一行该机
    状态；清场/暂停类交战规则无单机 API → 诚实引导走 AI智能参谋；其余文本 → 该机上下文
    LLM 对话（chat 模式，不触发技能计划执行）。"""
    with _live_lock:
        live = dict(_live)
    hooks = live.get("hooks")
    if not hooks:
        # 没有进行中的 SEAD 任务：退回通用单机对话（chat 模式，无执行副作用）。
        from app.services.chat_service import uav_agent_reply
        uav_agent_reply(message, display_message, robot_id, "chat", sid)
        return

    state = hooks["state"]
    adapter = hooks["adapter"]()
    sead = adapter.mission
    order = classify_followup(message)
    intent = "COMM"
    if order in ("ABORT", "RTB"):
        fresh = sead.recall(robot_id, sim_time=_sim_now(adapter))
        context = state.agent_contexts.ensure(robot_id)
        from sead import agent_ctx

        if order == "RTB":
            # 单机返航：真飞回出生空域（与全局返航一致），同步执行记录与任务卡。
            spec = doctrine.SPAWN[robot_id]
            try:
                adapter.fly_to(robot_id, spec[0], spec[1], spec[2],
                               doctrine.ROSTER[robot_id]["speed_mps"],
                               label="返航-出生空域", owner="rtb")
            except Exception:
                logger.exception("Per-UAV RTB fly_to failed: %s", robot_id)
            agent_ctx.record_execution(robot_id, skill="sead_rtb", status="rtb",
                                       summary="返航：返回出生空域待命")
            state.agent_contexts.update_task(robot_id, "返航：返回出生空域待命", "rtb")
            reply = ("返航指令已下达：本机正在返回出生空域，态势页已同步返航状态。"
                     if fresh else "本机此前已收到返航指令，正在返回出生空域。")
        else:
            try:
                adapter.release(robot_id)
            except Exception:
                logger.exception("Per-UAV release failed: %s", robot_id)
            state.agent_contexts.update_task(robot_id, context.get("last_task", ""), "rtb")
            reply = ("返航指令已下达：本机已释放外部航路控制，恢复场景默认航线，其余无人机不受影响。"
                     if fresh else "本机此前已收到返航指令，正在恢复场景默认航线。")
    elif order == "STATUS":
        reply = _agent_status_text(robot_id, hooks)
    elif order in ("CLEARANCE", "HOLD"):
        reply = "本机不支持单独下达清场/暂停：交战规则由 AI智能参谋统一管理，请选中 AI智能参谋下达。"
        intent = "ANSWER"
    else:
        # 其余文本 → 该机上下文 LLM 对话（无技能执行副作用）。
        from app.services.chat_service import uav_agent_reply
        uav_agent_reply(message, display_message, robot_id, "chat", sid)
        return

    state.agent_contexts.append_history(robot_id, "user", message)
    state.agent_contexts.append_history(robot_id, "assistant", reply)
    state.push_log("info", f"单机指令（{robot_id}，{order or '对话'}）：{display_message}",
                   {"intent": "sead_agent_input", "order": order, "robot_id": robot_id})
    hooks["commander_reply"](robot_id, sid, reply, intent=intent, message=display_message,
                             mission_id=sead.mission_id or "")


# ═══════════════════════════════ supervision ═══════════════════════════════
def _post_mission_hold(hooks: dict, mission_id: str) -> None:
    """After the mission: surviving aircraft keep their station patterns until recalled.

    Nothing is released to the scenario routes (their last legs run south-west out
    over the sea): the ISR stays on its front line and the trucks on the standoff
    racetrack, until 返航 / stop / the end of the simulation / a new mission.
    """
    from py_trees.common import Status

    from sead import behavior_tree as bt

    adapter = hooks["adapter"]()
    sead = adapter.mission
    cyclers: dict[str, bt.LegCycler] = {}
    for robot_id in doctrine.ROBOT_IDS:
        kind = doctrine.ROSTER[robot_id]["kind"]
        if kind == "arm":
            continue        # expended by design
        position = adapter.position_of(robot_id)
        if position is None:
            continue
        heading = float(position.get("heading_deg") or 0.0)
        if kind == "isr":
            points = doctrine.cycle_from(doctrine.ISR_PATROL, position["lat_deg"], position["lon_deg"], heading)
            label = "前沿巡逻"
        else:
            anchor = doctrine.STRIKER_STANDOFF[robot_id]
            points = doctrine.cycle_from(bt.standoff_pattern(anchor), position["lat_deg"], position["lon_deg"], heading)
            label = "防区外待机"
        cyclers[robot_id] = bt.LegCycler(bt.SeadContext(adapter, robot_id, "post_mission_hold"),
                                         points, label=label, respect_cancel=False)
    lost_since: float | None = None
    while not sead.hold_stop.wait(0.5):
        if sead.mission_id != mission_id:
            return                      # a new mission owns the aircraft now
        if not adapter.sim_alive():
            lost_since = lost_since or time.time()
            if time.time() - lost_since > 5.0:
                return                  # simulation ended
            continue
        lost_since = None
        for robot_id, cycler in list(cyclers.items()):
            if sead.is_recalled(robot_id):
                # 单机返航：该机脱离待机循环，立即释放外部航路——但返航指令
                # （_followup / run_agent_input）已给该机装上 owner="rtb" 的归航航路时
                # 不释放：本循环 0.5s 一拍，若落在返航空路装好之后会把刚下发的归航
                # 航路撤掉，飞机回落场景默认航线（2026-12-07 修复）。
                try:
                    lease = adapter.lease_status(robot_id) if hasattr(adapter, "lease_status") else {}
                    if (lease or {}).get("owner") != "rtb":
                        adapter.release(robot_id)
                except Exception:
                    logger.exception("could not release %s", robot_id)
                del cyclers[robot_id]
                continue
            if cycler.step() != Status.RUNNING:
                del cyclers[robot_id]   # platform gone or no longer controllable
    # Recalled or stopped: hand the aircraft back to their scenario routes.
    for robot_id in cyclers:
        try:
            adapter.release(robot_id)
        except Exception:
            logger.exception("could not release %s", robot_id)


def _facts_text(info: dict, sead) -> str:
    """Deterministic, AFSIM-grounded facts; the only input the LLM may narrate."""
    by = info["node_destroyed_by"]
    lines = []
    for node in doctrine.NODE_PRIORITY:
        label = doctrine.NODES[node]["label"]
        if node in info["nodes_destroyed"]:
            lines.append(f"{node}（{label}）已摧毁，打击者 {by.get(node) or '未知'}")
        else:
            lines.append(f"{node}（{label}）仍存活")
    kind_of = {node: doctrine.ROSTER.get(who, {}).get("kind", "") for node, who in by.items()}
    arm_kills = [node for node in doctrine.NODE_PRIORITY if kind_of.get(node) == "arm"]
    truck_kills = [node for node in doctrine.NODE_PRIORITY if kind_of.get(node) == "striker"]
    lines.append(f"AR-UAV（反辐射无人机）撞击摧毁的节点：{'、'.join(arm_kills) or '无'}")
    lines.append(f"重型战斗机滑翔弹摧毁的节点：{'、'.join(truck_kills) or '无'}")
    lines.append(f"清场指令：{'已下达' if info['clearance'] else '未下达'}")
    lines.append(f"雷达网：{'全部雷达载体已确认摧毁' if info['radar_clear'] else '尚未全部清除：' + '、'.join(info['surviving_radars'])}")
    return chr(10).join(lines)


def _llm_narrative(facts: str, *, scenario_id: str | None = None) -> str:
    """参谋LLM restates the verified facts in the operator's language (or nothing)."""
    from llm_client import get_client

    pack = _active_pack(scenario_id)
    prompt = (
        f"你是AI智能参谋，向指挥官汇报 {pack.short_name} 任务结果。只能使用下面【事实】里的信息，用指挥官的语言写 3 到 5 句战报；"
        "不得添加、推测或改写任何事实（例如谁击毁了哪个节点、清场是否下达）。"
    )
    try:
        raw = get_client(module="planner").chat(
            [{"role": "system", "content": prompt}, {"role": "user", "content": "【事实】" + chr(10) + facts}],
            temperature=0.1, max_tokens=400,
        )
        return str(raw or "").strip()
    except Exception:
        logger.exception("SEAD narrative LLM failed")
        return ""


def _targets_snapshot(adapter) -> list[dict]:
    sead = adapter.mission
    info = sead.summary()
    observations = sead.observation_evidence()
    targets = []
    for node in doctrine.NODE_PRIORITY:
        destroyed = sead.target_destroyed(node)
        lat, lon = sead.node_position(node)
        bridge_entity = None
        try:
            bridge_entity = adapter._bridge.state.entity(node)
        except Exception:
            bridge_entity = None
        alt_m = float((bridge_entity or {}).get("alt_m") or 0.0)
        marked = node in observations
        targets.append({
            "target_id": node,
            "target_type": doctrine.NODES[node]["target_type"],
            "label": f"{node} {doctrine.NODES[node]['label']}" + ("（已摧毁）" if destroyed else ""),
            "position": doctrine.to_display(lat, lon, 0.0),
            "lat_deg": round(float(lat), 4),
            "lon_deg": round(float(lon), 4),
            "alt_m": round(alt_m, 1),
            "confidence": 0.0 if destroyed else 1.0,
            "side": "red",
            "status": "destroyed" if destroyed else "alive",
            "observed": marked,
            "source": observations.get(node, {}).get("source", ""),
            "observed_sim_time_s": observations.get(node, {}).get("last_marked_sim"),
            "destroyed_by": info["node_destroyed_by"].get(node, ""),
        })
    return targets


def _engagements_snapshot(adapter) -> list[dict]:
    """黑板交战表的态势页投影：谁正在打谁 + 打击相位。

    phase 语义（连线样式与"打击中"徽标都按此区分）：
      claimed   认领待打（虚线）
      paired    跟进共打（点线，不占独占认领位）
      striking  战斗机已发射·BDA 待判窗口内（实线亮色，目标显示"打击中"）
      impacting 反辐射机撞击在飞（实线脉冲，目标显示"打击中"）
    已摧毁目标不出条目（连线消失=战果确认）；阵亡/返航飞机不出认领与抵近连线。
    返航前已发射的武器仅以 weapon_inflight 保留 BDA 待评估事实，不代表该机仍参战。
    """
    sead = adapter.mission
    tables = sead.engagement_snapshot()
    recalled = set(tables.get("recalled") or sead.recalled)
    try:
        sim_time = float(adapter.world().sim_time_s)
    except Exception:
        sim_time = 0.0

    def alive(robot: str) -> bool:
        try:
            return bool(adapter.alive(robot))
        except Exception:
            return False

    def role(robot: str) -> str:
        return doctrine.ROSTER.get(robot, {}).get("kind", "")

    engagements: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(robot: str, node: str, phase: str) -> None:
        key = (robot, node)
        if key in seen or not alive(robot) or robot in recalled or sead.target_destroyed(node):
            return
        seen.add(key)
        engagements.append({"robot": robot, "target": node, "role": role(robot), "phase": phase})

    # AR：独占认领；arm_impact 在飞 → impacting。
    for node, robot in tables["claims"].items():
        phase = "impacting" if tables["arm_impact"].get(node) == robot else "claimed"
        add(robot, node, phase)
    # 战斗机：独占认领；最新一发仍在 BDA 窗口内 → striking。
    for node, robot in tables["striker_claims"].items():
        shot = tables["shots"].get(node)
        in_bda = bool(shot) and (sim_time - float(shot["sim_time"])) < doctrine.BDA_WINDOW_SIM_S
        add(robot, node, "striking" if in_bda else "claimed")
    # 跟进组（robot→node）：不覆盖独占认领/撞击在飞条目。
    for robot, node in tables["paired"].items():
        add(robot, node, "paired")
    # 已发射弹药的 BDA 是仿真事实，独立于"飞机当前是否仍执行打击任务"。
    # 返航后认领线消失，仅目标侧短期保留弹药在飞·待评估，不画飞机参战连线。
    for node, shot in tables["shots"].items():
        robot = shot.get("robot")
        if robot in recalled and not sead.target_destroyed(node):
            if sim_time - float(shot["sim_time"]) < doctrine.BDA_WINDOW_SIM_S:
                engagements.append({"robot": robot, "target": node, "role": role(robot),
                                    "phase": "weapon_inflight"})
    return engagements


def _final_report(hooks: dict, sid: str, mission_id: str, *, timed_out: bool) -> None:
    state = hooks["state"]
    adapter = hooks["adapter"]()
    sead = adapter.mission
    pack = _active_pack(getattr(sead, "scenario_id", None))
    info = sead.summary()
    by = info["node_destroyed_by"]
    lines = [f"• {node}（{doctrine.NODES[node]['label']}）—— {by.get(node) or '未确认打击者'}"
             for node in info["nodes_destroyed"]]
    for node in info["nodes_alive"]:
        lines.append(f"• {node}（{doctrine.NODES[node]['label']}）—— 仍存活")
    source = "参谋LLM" if info["commander_source"] == "llm" else "确定性回退"
    plans = "、".join(
        f"{rid}:{PLAN_SOURCE_LABELS.get(src, '默认')}"
        for rid, src in sorted(info["plan_source"].items())
    )
    report = (
        (f"【{pack.short_name} 任务战报】" + ("仿真时间耗尽，任务未全部完成。" if timed_out else "全部红方节点确认摧毁，任务完成。") + "\n")
        + "\n".join(lines) + "\n"
        + f"节点摧毁 {len(info['nodes_destroyed'])}/{info['nodes_total']}；"
        + f"任务分解来源：{source}；各机技能选择来源：{plans}。"
    )
    # The LLM may only restate the verified facts above; the fact list stays authoritative.
    narrative = _llm_narrative(_facts_text(info, sead), scenario_id=pack.scenario_id)
    if narrative:
        report += "\n\n【AI智能参谋综述（参谋LLM，依据 AFSIM 核实的事实；如有出入以上述清单为准）】\n" + narrative
    sead.phase = "timeout" if timed_out else "complete"
    state.push_log("success" if not timed_out else "warn", report,
                   {"intent": "sead_final_report", "mission_id": mission_id})
    hooks["commander_reply"]("COMMANDER", sid, report, intent="REPORT",
                             message=f"{pack.short_name} 任务战报", mission_id=mission_id)


def _supervise(hooks: dict, sid: str, mission_id: str) -> None:
    state = hooks["state"]
    adapter = hooks["adapter"]()
    sead = adapter.mission
    saw_sim = False
    lost_sim_wall = None
    reported = False
    while True:
        if not hooks["mission_active"]() and reported:
            return
        if sead.all_destroyed() and not reported:
            sead.phase = "complete"
            # Every behavior tree returns now.  Nothing is released to the scenario
            # routes: the survivors hold their station patterns until they are recalled.
            sead.finish_mission()
            time.sleep(2.0)
            threading.Thread(target=_post_mission_hold, args=(hooks, mission_id), daemon=True,
                             name="sead-hold").start()
            for robot_id in doctrine.ROBOT_IDS:
                state.mission_progress.record_termination_vote(
                    mission_id, robot_id, True, "全部红方节点确认摧毁",
                    [node for node in doctrine.NODE_PRIORITY], [])
            state.agent_contexts.update_task("COMMANDER", state.mission_progress.snapshot().get("description", ""), "complete")
            _final_report(hooks, sid, mission_id, timed_out=False)
            hooks["emit_progress"](sid)
            reported = True
            return
        if sead.cancelled() and not reported:
            sead.phase = "cancelled"
            hooks["commander_reply"]("COMMANDER", sid, "任务已中止。", intent="ORDER",
                                     message="任务中止", mission_id=mission_id)
            reported = True
            return
        if adapter.sim_alive():
            saw_sim = True
            lost_sim_wall = None
            # The telemetry thread already publishes targets before tasking; avoid
            # overwriting a fresher observation with a second, older read here.
        elif saw_sim:
            lost_sim_wall = lost_sim_wall or time.time()
        if lost_sim_wall is not None and time.time() - lost_sim_wall > 15.0 and not reported:
            sead.cancel_mission()
            state.mission_progress.timeout(mission_id, "AFSIM 仿真已结束，红方节点未全部摧毁。")
            agent_items = state.mission_progress.snapshot().get("agents") or []
            task_by_robot = {
                str(item.get("robot_id")): str(item.get("task") or "")
                for item in (agent_items.values() if isinstance(agent_items, dict) else agent_items)
                if isinstance(item, dict)
            }
            for robot_id in doctrine.ROBOT_IDS:
                state.agent_contexts.update_task(robot_id, task_by_robot.get(robot_id, ""), "cancelled")
            _final_report(hooks, sid, mission_id, timed_out=True)
            hooks["emit_progress"](sid)
            reported = True
            return
        time.sleep(1.0)

