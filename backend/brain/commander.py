"""Central mission commander for decomposing global tasks across UAV agents."""

from __future__ import annotations

import json
import logging
import math
import os
import re

logger = logging.getLogger(__name__)


def _log_raw_reply(stage: str, raw) -> None:
    """LLM 原始输出落盘到文件日志（解析/整形前）：指挥官数据流核验用，不推界面。

    环境开关 AEROWEAVER_LOG_LLM_RAW=0 可关闭——单测的 FakeClient 输出不该
    污染当日取证日志（tests/conftest.py 默认关闭）。"""
    if os.getenv("AEROWEAVER_LOG_LLM_RAW", "1").strip().lower() in ("0", "false", "off"):
        return
    try:
        logger.info("[%s] 原始输出：\n%s", stage, str(raw or "").strip())
    except Exception:
        pass

from brain.uav_agent_context import normalize_robot_id
from memory.roles import infer_role, normalize_role
from brain.pursuit_mission import (
    build_pursuit_initialization,
    normalize_area_bounds,
    parse_pursuit_spec,
)


def _extract_json(text: str) -> dict | None:
    text = str(text or "").strip()
    candidates = []
    fenced = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text, re.I)
    if fenced:
        candidates.append(fenced.group(1))
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            continue
    return None


class CommanderNarrativeStream:
    """Incrementally decode the operator-facing narrative out of the commander's JSON token stream.

    The commander LLM emits a JSON object whose ``operator_report`` / ``reply`` /
    ``summary`` field carries the human-readable narrative. :meth:`feed` consumes raw
    LLM deltas and returns only the newly visible plain-text characters of the first
    such field; partial escape sequences (``\\n``, ``\\uXXXX`` …) are held back until
    complete, and everything after the field's closing quote is ignored. Used by the
    conversation-only path (sead.runtime._converse) so chat replies stream as plain
    text instead of raw JSON.
    """

    _FIELD_PATTERN = re.compile(r'"(?:operator_report|reply|summary)"\s*:\s*"')
    _ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}

    def __init__(self) -> None:
        self._buffer = ""        # not yet decoded tail of the raw stream
        self._phase = "find"     # find -> string -> done
        self._escape = False     # last char was a backslash inside the string
        self._unicode = None     # pending hex digits of a \uXXXX escape ("" while collecting)

    def feed(self, delta: str) -> str:
        """Consume one raw LLM delta, return newly visible narrative characters."""
        if self._phase == "done" or not delta:
            return ""
        self._buffer += delta
        if self._phase == "find":
            match = self._FIELD_PATTERN.search(self._buffer)
            if match is None:
                # Keep a tail that could still complete into the field header.
                self._buffer = self._buffer[-28:]
                return ""
            self._phase = "string"
            self._buffer = self._buffer[match.end():]
        return self._decode_string()

    def _decode_string(self) -> str:
        out: list[str] = []
        i, n = 0, len(self._buffer)
        while i < n:
            if self._unicode is not None:
                take = self._buffer[i:i + 4 - len(self._unicode)]
                self._unicode += take
                i += len(take)
                if len(self._unicode) < 4:
                    break
                try:
                    out.append(chr(int(self._unicode, 16)))
                except ValueError:
                    pass
                self._unicode = None
                self._escape = False
                continue
            ch = self._buffer[i]
            if self._escape:
                self._escape = False
                if ch == "u":
                    self._unicode = ""
                    i += 1
                    continue
                mapped = self._ESCAPES.get(ch)
                if mapped:
                    out.append(mapped)
                i += 1
                continue
            if ch == "\\":
                self._escape = True
                i += 1
                continue
            if ch == '"':
                self._phase = "done"
                self._buffer = ""
                break
            out.append(ch)
            i += 1
        if self._phase != "done":
            self._buffer = self._buffer[i:]
        return "".join(out)


def _robot_summary(robot_states: dict) -> str:
    rows = []
    for robot_id, state in sorted(robot_states.items()):
        rows.append(
            f"- {robot_id}: position={state.get('position', [0, 0, 0])}, "
            f"battery={state.get('battery', '?')}%, status={state.get('status', 'idle')}, "
            f"in_air={state.get('in_air', False)}"
        )
    return "\n".join(rows)


def _commander_prompt(robot_states: dict, force_mission: bool, domain_brief: str | None = None) -> str:
    robot_ids = sorted(robot_states)
    mode_rule = (
        "The operator explicitly selected execution mode. Return type=mission."
        if force_mission
        else "Decide whether the input is a conversation/question or an executable global mission."
    )
    if domain_brief:
        # DEAD 专属精简契约：system 前缀完全静态（不嵌实时坐标，本地推理可命中前缀缓存）；
        # coordination_peers / initialization / metrics / termination_conditions / movement_budget_m /
        # max_world_steps / scenario 由 sead.normalize_commander_result 确定性补齐，LLM 不再输出。
        # 机队清单不再单列（2026-12-09 上下文工程：与简报编成段合并）——编成=末尾简报的
        # 实时存活清单（commander_brief 由 _alive_uav_states 喂入，已损失机单列告知），
        # 任务规则引用之；对话契约仅在对话模式给出（执行模式下 mode_rule 已锁定 type=mission）。
        mode_rule_zh = (
            "操作员已明确选择执行模式：返回 type=mission。"
            if force_mission
            else "请自行判断输入是对话/提问，还是可执行的全局任务。"
        )
        chat_block = (
            ""
            if force_mission
            else '对话场景只返回 JSON：\n{"type":"chat","reply":"简短的中文回答"}\n\n'
        )
        prompt = f"""你是 AI 智能参谋，整个系统的中枢协调者。
你没有物理机体、没有技能执行器，也无权直接控制任何一架飞机。
你只能分配目标与约束；分配完成后，每架飞机独立观察、规划并向自己的机体派发技能。
严禁为任何飞机输出技能名、动作计划、速度或直接飞行指令。
{mode_rule_zh}

{chat_block}DEAD（摧毁敌方防空）任务只返回 JSON——除以下字段外不得输出任何其他字段
（coordination_peers / initialization / metrics / termination_conditions /
movement_budget_m / max_world_steps / scenario 由系统确定性填充）：
{{
  "type":"mission",
  "description":"面向指挥官的任务描述，简体中文，不超过60字",
  "assignments":[
    {{"robot_id":"UAV_1","task":"简体中文一句话可执行子任务，不超过40字"}}
  ]
}}

任务规则：
- assignments 必须覆盖末尾简报的"我方编成"清单：每机恰好一条，不重复、不遗漏。
- 每条 task 是一句简体中文可执行子任务，不超过 40 字；编号（UAV_1、R_S01 等）保留原样不翻译。
- 交战规则、目标类型约束、集群分工以末尾战场简报为准；简报与本规则的冲突以简报为准。
- 只输出一个 JSON 对象：不要输出解释文字、技能名、航路点、坐标或多余字段。
"""
        prompt += "\n\n" + domain_brief
        return prompt
    prompt = f"""You are the AI STAFF ASSISTANT, the central coordinator of AeroWeaver.
You have no physical body, no skill runtime, and no authority to control a UAV.
You may initialize the pre-mission scene and assign goals, constraints, and peers only.
After assignment, each UAV independently observes, plans, and dispatches skills to its own body.
Never emit a skill name, action plan, velocity, or direct flight command for any UAV.
{mode_rule}

Active UAV agents:
{_robot_summary(robot_states)}

For conversation, return JSON only:
{{"type":"chat","reply":"your concise answer"}}

For a mission, return JSON only:
{{
  "type":"mission",
  "description":"operator-facing mission description, written in Simplified Chinese",
  "summary":"short global strategy, written in Simplified Chinese",
  "operator_report":"brief mission-start report in the operator's language",
  "movement_budget_m":15,
  "max_world_steps":48,
  "initialization":[
    {{"robot_id":"UAV_1","position":[0,0,-5]}}
  ],
  "metrics":[
    {{"key":"coverage","label":"Area coverage","unit":"%","target":100,"measurement":"coverage_pct"}}
  ],
  "termination_conditions":[
    {{"id":"coverage_complete","description":"The assigned search region has been covered and observations reported"}},
    {{"id":"agent_consensus","description":"Every active UAV reports no unresolved local task or safety issue"}}
  ],
  "assignments":[
    {{"robot_id":"UAV_1","task":"one executable subtask sentence in Simplified Chinese","coordination_peers":["UAV_2"]}}
  ],
  "scenario":{{
    "type":"generic",
    "pursuers":[],
    "evader":"",
    "pursuer_speed_mps":14,
    "evader_speed_mps":9,
    "speed_ratio_by_robot":{{}},
    "speed_mps_by_robot":{{}},
    "capture_radius_m":6,
    "max_rounds":16,
    "decision_interval_s":0.75,
    "communication_range_m":55,
    "sensor_range_m":85,
    "collision_radius_m":5,
    "required_capture_agents":2,
    "fast_tactical":true
  }}
}}

Mission rules:
- Treat initialization poses as one-time scene-reset data, never as in-mission control actions.
- Assign goals and constraints, not step-by-step skill plans. UAV agents choose their own actions.
- Language contract: description, summary, operator_report, and every assignments[].task must be written in Simplified Chinese for the commander interface. Keep hardware identifiers verbatim (e.g. UAV_1, R_S01) and never translate them.
- Assign exactly one useful, non-duplicated subtask to every active UAV listed under "Active UAV agents".
- Provide one distinct, collision-safe initialization pose for every UAV. Down must be negative.
- Set one shared movement_budget_m (5-40 m) for this decision round. Every assigned UAV should move that aggregate distance unless its subtask is already complete or a safety constraint requires holding.
- Keep per-UAV movement distances equal or approximately equal; the runtime will rescale translational paths to the shared budget.
- Choose 2-5 measurable, task-relevant metrics. measurement should use one of: coverage_pct, completion_pct, active_uavs, communication_links, communication_health_pct, minimum_separation_m, distance_balance_pct, world_steps.
- Define 2-5 concrete completion conditions before execution begins and set max_world_steps as a hard timeout.
- First classify the operator request and encode all task semantics in the structured JSON above; Python will not infer mission roles or speed phrases from the original text.
- For a pursuit task set scenario.type to pursuit, list exact available UAV IDs in pursuers and evader, and put explicit speed meaning in speed_ratio_by_robot or speed_mps_by_robot.
- For example, “UAV1-UAV3 chase UAV4; UAV4 is twice as fast” means speed_ratio_by_robot={{"UAV_4":2.0}} and speed_mps_by_robot={{"UAV_4":28.0}} when pursuer_speed_mps is 14.
- A pursuit task must identify pursuers and an evader; capture distance is the completion condition and max_world_steps is the timeout condition.
- Mission termination requires every active UAV agent to independently vote that these conditions and its own assignment are satisfied.
- The operator_report must explain the task, starting distribution, success criteria, and chosen metrics. Do not mention internal skill counts.
- Respect each UAV's current position and battery.
- Each UAV plans and controls only its own body.
- Use coordination_peers for agents that must exchange state or deconflict motion.
- Include concrete regions, relative sectors, coordinates, altitude, separation, or completion criteria when the operator supplied them.
- Do not invent unavailable UAV identifiers.
"""
    # Optional domain context (e.g. a SEAD battlefield brief) supplied by a back end.
    if domain_brief:
        prompt += "\n\n" + domain_brief
    return prompt


def _canonical_mission_robot_id(value, available_robot_ids) -> str:
    """Accept both UAV1 and UAV_1 in model-produced initialization JSON."""
    candidate = normalize_robot_id(value)
    available = set(available_robot_ids or [])
    if candidate in available:
        return candidate
    match = re.fullmatch(r"UAV_?(\d+)", candidate)
    if match:
        alias = f"UAV_{int(match.group(1))}"
        if alias in available:
            return alias
    return candidate


def budget_instruction_text(movement_budget: float, area_bounds: dict | None = None) -> str:
    """共享决策预算指令的单源文本（预算行 + 任务硬边界行）。

    消费点：_normalize_mission（随 result.budget_instruction 下发）、sead 整形层
    （从任务文本剥离后改挂 ③〔规划要求〕与确认卡全局一行）、运行时指令重建
    （mission_progress 的预算值）。措辞只此一处，防三处漂移。"""
    text = (
        f"共享决策-本轮机动预算：{float(movement_budget):.1f} m。"
        "除非子任务已完成或安全需要原地保持，否则请在该总机动距离内规划行动；"
        "运行时将对每架移动的无人机执行同样的预算。"
    )
    if area_bounds:
        text += (
            "\n任务硬边界："
            f"北=[{area_bounds['north_min']}, {area_bounds['north_max']}]，"
            f"东=[{area_bounds['east_min']}, {area_bounds['east_max']}]。"
            "所有目标与中间机动必须保持在边界内。"
        )
    return text


def _normalize_mission(parsed: dict, task: str, robot_states: dict, task_area=None) -> dict:
    robot_ids = sorted(robot_states)
    area_bounds = normalize_area_bounds(task_area)
    scenario_input = parsed.get("scenario") if isinstance(parsed.get("scenario"), dict) else {}
    pursuit_spec = parse_pursuit_spec(scenario_input, robot_ids)
    scenario_area = normalize_area_bounds(scenario_input.get("area_bounds"))
    if area_bounds is None:
        area_bounds = scenario_area
    if pursuit_spec and area_bounds:
        pursuit_spec["area_bounds"] = area_bounds
    if pursuit_spec:
        robot_ids = list(pursuit_spec["participants"])
    try:
        movement_budget = min(max(float(parsed.get("movement_budget_m", 15.0)), 5.0), 40.0)
    except (TypeError, ValueError):
        movement_budget = 15.0
    if pursuit_spec:
        movement_budget = round(
            float(pursuit_spec["pursuer_speed_mps"])
            * float(pursuit_spec["decision_interval_s"]),
            2,
        )

    by_robot = {}
    for assignment in parsed.get("assignments") or []:
        if not isinstance(assignment, dict):
            continue
        robot_id = normalize_robot_id(assignment.get("robot_id"))
        if robot_id not in robot_states or robot_id in by_robot:
            continue
        peers = []
        for peer in assignment.get("coordination_peers") or []:
            peer_id = normalize_robot_id(peer)
            if peer_id in robot_states and peer_id != robot_id and peer_id not in peers:
                peers.append(peer_id)
        subtask = str(assignment.get("task") or "").strip()
        if subtask:
            by_robot[robot_id] = {
                "robot_id": robot_id,
                "task": subtask,
                "role": normalize_role(assignment.get("role"), default=infer_role(task=subtask)),
                "coordination_peers": peers,
            }

    total = max(1, len(robot_ids))
    for index, robot_id in enumerate(robot_ids):
        if robot_id in by_robot:
            continue
        peer = robot_ids[(index + 1) % total] if total > 1 else None
        by_robot[robot_id] = {
            "robot_id": robot_id,
            "task": (
                f"Global mission: {task}\n"
                f"You are sector agent {index + 1}/{total}. Cover a distinct sector, "
                "maintain safe separation, report observations, and coordinate before crossing another sector."
            ),
            "coordination_peers": [peer] if peer else [],
            "role": infer_role(task=task),
        }

    initialization = {}
    accepted_positions = []
    requested_initialization = parsed.get("initialization") or []
    if isinstance(requested_initialization, dict):
        requested_initialization = [requested_initialization]
    if pursuit_spec:
        # Keep explicit operator/LLM poses first, then fill only missing UAVs
        # from the randomized pursuit layout. This makes a requested UAV1
        # start pose authoritative while preserving safe defaults for peers.
        randomized_initialization = build_pursuit_initialization(pursuit_spec)
        requested_ids = set()
        explicit_initialization = []
        for item in requested_initialization:
            if not isinstance(item, dict):
                continue
            robot_id = _canonical_mission_robot_id(item.get("robot_id"), robot_states)
            raw_position = list(item.get("position") or [])
            if robot_id not in pursuit_spec["participants"] or len(raw_position) < 3:
                continue
            try:
                [float(value) for value in raw_position[:3]]
            except (TypeError, ValueError):
                continue
            if robot_id in requested_ids:
                continue
            requested_ids.add(robot_id)
            explicit_initialization.append({
                "robot_id": robot_id,
                "position": raw_position[:3],
            })
        proposed_initialization = explicit_initialization + [
            item for item in randomized_initialization
            if item.get("robot_id") not in requested_ids
        ]
    else:
        proposed_initialization = requested_initialization
    for item in proposed_initialization:
        if not isinstance(item, dict):
            continue
        robot_id = normalize_robot_id(item.get("robot_id"))
        raw_position = list(item.get("position") or [])
        if robot_id not in robot_states or robot_id in initialization or len(raw_position) < 3:
            continue
        try:
            position = [float(value) for value in raw_position[:3]]
        except (TypeError, ValueError):
            continue
        if area_bounds:
            position[0] = min(area_bounds["north_max"], max(area_bounds["north_min"], position[0]))
            position[1] = min(area_bounds["east_max"], max(area_bounds["east_min"], position[1]))
        position[2] = min(-3.0, max(-60.0, position[2]))
        if any(sum((position[i] - other[i]) ** 2 for i in range(3)) < 25.0 for other in accepted_positions):
            continue


        initialization[robot_id] = position
        accepted_positions.append(position)

    columns = max(1, math.ceil(total ** 0.5))
    rows = max(1, math.ceil(total / columns))
    for index, robot_id in enumerate(robot_ids):
        if robot_id in initialization:
            continue
        if area_bounds:
            north_span = area_bounds["north_max"] - area_bounds["north_min"]
            east_span = area_bounds["east_max"] - area_bounds["east_min"]
            position = [
                area_bounds["north_min"] + (index // columns + 0.5) * north_span / rows,
                area_bounds["east_min"] + (index % columns + 0.5) * east_span / columns,
                -5.0,
            ]
        else:
            position = [
                float((index % columns) * 12),
                float((index // columns) * 12),
                -5.0,
            ]
        while any(sum((position[i] - other[i]) ** 2 for i in range(3)) < 25.0 for other in accepted_positions):
            if area_bounds:
                raise ValueError("The selected mission area is too small for safe UAV initialization.")
            position[0] += 12.0
        initialization[robot_id] = position
        accepted_positions.append(position)

    metric_rows = []
    allowed_measurements = {
        "coverage_pct", "completion_pct", "active_uavs", "communication_links",
        "communication_health_pct", "minimum_separation_m", "distance_balance_pct",
        "world_steps", "capture_distance_m", "round_index", "remaining_world_steps",
    }
    for metric in parsed.get("metrics") or []:
        if not isinstance(metric, dict):
            continue
        measurement = str(metric.get("measurement") or metric.get("key") or "").strip()
        if measurement not in allowed_measurements:
            continue
        key = str(metric.get("key") or measurement).strip()
        if not key or any(item["key"] == key for item in metric_rows):
            continue
        metric_rows.append({
            "key": key,
            "label": str(metric.get("label") or key.replace("_", " ").title()),
            "unit": str(metric.get("unit") or ""),
            "target": metric.get("target"),
            "measurement": measurement,
            "current": metric.get("current", 0),
        })
        if len(metric_rows) >= 5:
            break

    termination_conditions = []
    for index, condition in enumerate(parsed.get("termination_conditions") or []):
        if isinstance(condition, str):
            description = condition.strip()
            condition_id = f"condition_{index + 1}"
        elif isinstance(condition, dict):
            description = str(condition.get("description") or condition.get("condition") or "").strip()
            condition_id = str(condition.get("id") or f"condition_{index + 1}").strip()
        else:
            continue
        if not description or any(item["description"] == description for item in termination_conditions):
            continue
        normalized_condition = {"id": condition_id, "description": description}
        if isinstance(condition, dict):
            for key in ("measurement", "operator", "target", "hard"):
                if key in condition:
                    normalized_condition[key] = condition[key]
        termination_conditions.append(normalized_condition)
        if len(termination_conditions) >= 5:
            break
    if pursuit_spec:
        termination_conditions = [
            {
                "id": "capture",
                "description": (
                    f"At least {pursuit_spec['required_capture_agents']} pursuers come within {pursuit_spec['capture_radius_m']:.1f} m "
                    f"of {pursuit_spec['evader']}."
                ),
                "measurement": "capture_distance_m",
                "operator": "<=",
                "target": pursuit_spec["capture_radius_m"],
                "hard": True,
            },
            {
                "id": "step_timeout",
                "description": (
                    f"Stop without capture after {pursuit_spec['max_world_steps']} agent world steps."
                ),
                "measurement": "world_steps",
                "operator": ">=",
                "target": pursuit_spec["max_world_steps"],
                "hard": True,
            },
        ]
        metric_rows = [
            {
                "key": "capture_distance",
                "label": "Closest pursuer",
                "unit": "m",
                "target": pursuit_spec["capture_radius_m"],
                "measurement": "capture_distance_m",
                "current": 0,
            },
            {
                "key": "world_step",
                "label": "World steps",
                "unit": "",
                "target": pursuit_spec["max_world_steps"],
                "measurement": "world_steps",
                "current": 0,
            },
            {
                "key": "separation",
                "label": "Minimum separation",
                "unit": "m",
                "target": pursuit_spec["collision_radius_m"],
                "measurement": "minimum_separation_m",
                "current": 0,
            },
            {
                "key": "communications",
                "label": "Local links",
                "unit": "",
                "target": max(1, len(robot_ids) - 1),
                "measurement": "communication_links",
                "current": 0,
            },
        ]
    elif not termination_conditions:
        termination_conditions = [
            {
                "id": "assignments_complete",
                "description": "Every UAV has completed its assigned subtask and reported local evidence.",
            },
            {
                "id": "no_unresolved_risk",
                "description": "Every UAV reports no unresolved safety or coordination issue.",
            },
        ]

    budget_instruction = "\n" + budget_instruction_text(movement_budget, area_bounds)
    if pursuit_spec:
        for robot_id in robot_ids:
            role = "evader" if robot_id == pursuit_spec["evader"] else "pursuer"
            if role == "evader":
                subtask = (
                    f"You are the evader. Avoid {', '.join(pursuit_spec['pursuers'])}, remain inside "
                    "the mission arena, use only local observations and peer messages, and choose your "
                    "own persistent movement direction each world round."
                )
            else:
                subtask = (
                    f"You are a pursuer. Cooperatively capture {pursuit_spec['evader']} within "
                    f"{pursuit_spec['capture_radius_m']:.1f} m. Use local observations and peer messages "
                    "to choose your own persistent movement direction and avoid collisions."
                )
            by_robot[robot_id] = {
                "robot_id": robot_id,
                "task": subtask,
                "coordination_peers": [peer for peer in robot_ids if peer != robot_id],
                "role": role,
            }

    assignments = []
    for robot_id in robot_ids:
        assignment = by_robot[robot_id]
        assignments.append({
            **assignment,
            "task": assignment["task"] + budget_instruction,
            "initial_position": initialization[robot_id],
        })

    description = str(parsed.get("description") or task).strip()
    summary = str(parsed.get("summary") or "AI Staff Assistant distributed the global mission across all active UAVs.")
    operator_report = str(parsed.get("operator_report") or "").strip()
    if pursuit_spec:
        distribution = ", ".join(
            f"{robot_id} at {initialization[robot_id]}"
            for robot_id in robot_ids
        )
        speed_profile = ", ".join(
            f"{robot_id}={float(pursuit_spec.get('speed_mps_by_robot', {}).get(robot_id, pursuit_spec['evader_speed_mps'] if robot_id == pursuit_spec['evader'] else pursuit_spec['pursuer_speed_mps'])):.1f} m/s"
            for robot_id in robot_ids
        )
        operator_report = (
            f"Pursuit mission: {', '.join(pursuit_spec['pursuers'])} will pursue "
            f"{pursuit_spec['evader']} from the configured start poses.\n"
            f"Speed profile: {speed_profile}\n"
            f"Initial UAV distribution: {distribution}\n"
            "Each UAV keeps an isolated context, exchanges state only over current local links, "
            "and maintains its chosen velocity until it turns or the mission terminates.\n"
            f"Success: at least {pursuit_spec['required_capture_agents']} pursuers within {pursuit_spec['capture_radius_m']:.1f} m. "
            f"Timeout: {pursuit_spec['max_world_steps']} agent world steps."
        )
    elif not operator_report:
        distribution = ", ".join(
            f"{robot_id} at {initialization[robot_id]}"
            for robot_id in robot_ids
        )
        operator_report = (
            f"Mission: {description}\n"
            f"Initial UAV distribution: {distribution}\n"
            f"Strategy: {summary}\n"
            f"Shared movement budget: {movement_budget:.1f} m per moving agent decision.\n"
            "Termination conditions: "
            + "; ".join(item["description"] for item in termination_conditions)
        )

    try:
        generic_max_world_steps = int(parsed.get("max_world_steps", max(12, total * 6)))
    except (TypeError, ValueError):
        generic_max_world_steps = max(12, total * 6)
    generic_max_world_steps = min(max(generic_max_world_steps, total), 240)

    return {
        "type": "mission",
        "description": description,
        "summary": summary,
        "operator_report": operator_report,
        "budget_instruction": budget_instruction.strip(),
        "movement_budget_m": movement_budget,
        "max_world_steps": int(
            pursuit_spec["max_world_steps"]
            if pursuit_spec
            else generic_max_world_steps
        ),
        "scenario": pursuit_spec or ({"type": "generic", "area_bounds": area_bounds} if area_bounds else {}),
        "task_area": area_bounds,
        "initialization": [
            {"robot_id": robot_id, "position": initialization[robot_id]}
            for robot_id in robot_ids
        ],
        "metrics": metric_rows,
        "termination_conditions": termination_conditions,
        "assignments": assignments,
    }


def handle_global_input(
    user_input: str,
    history: list[dict],
    llm_client,
    robot_states: dict,
    *,
    force_mission: bool = False,
    conversation_only: bool = False,
    task_area=None,
    domain_brief: str | None = None,
    on_chunk=None,
) -> dict:
    """Return either a Commander reply or one assignment per active UAV.

    ``on_chunk`` receives raw LLM deltas while the JSON streams; callers use it to
    stream the operator-facing narrative (see CommanderNarrativeStream). The returned
    dict is only built after the full payload has been parsed and normalized.
    """
    system_prompt = _commander_prompt(
        robot_states, force_mission and not conversation_only, domain_brief
    )
    if conversation_only:
        system_prompt += "\nConversation-only mode is active. Always return type=chat and do not dispatch a mission."
    messages = [{"role": "system", "content": system_prompt}]
    # 历史瘦身：assistant 条目存的是完整命令/战报长文，注入只保留开头摘要——
    # 界面气泡已有全文，历史只服务 LLM 上下文，200 字足够延续语义。
    for item in history[-16:]:
        if item.get("role") not in {"user", "assistant"} or not item.get("content"):
            continue
        content = str(item["content"])
        if item["role"] == "assistant" and len(content) > 200:
            content = content[:200] + "……（摘要截断）"
        messages.append({"role": item["role"], "content": content})
    messages.append({"role": "user", "content": user_input})

    if domain_brief and force_mission and not conversation_only:
        # DEAD 结构化契约：字段已最小化，低温降低 JSON 变异率，小上限约束输出规模
        raw = llm_client.chat(messages, temperature=0.2, max_tokens=900, on_chunk=on_chunk)
    else:
        raw = llm_client.chat(messages, temperature=0.4, max_tokens=1600, on_chunk=on_chunk)
    # 原始输出落盘（指挥官要核验"实际真正的 LLM 输出"）：解析/整形前的原文进文件日志，
    # 只进 logs/<date>.log 不推界面（push_log 会污染操作员日志面板）。
    _log_raw_reply("LLM① 任务分解", raw)
    parsed = _extract_json(raw) or {}
    if conversation_only or (
        parsed.get("type") == "chat" and not force_mission
    ):
        reply = str(parsed.get("reply") or raw or "AI Staff Assistant is ready.").strip()
        return {"type": "chat", "reply": reply, "assignments": []}
    return _normalize_mission(parsed, user_input, robot_states, task_area=task_area)


def _compress_assignments_for_render(assignments: list[dict]) -> list[dict]:
    """②输入 payload 的集群压缩：连续同文本任务合并为一条（robots 字段列机群）。

    DEAD 预案下 5 架 arm 机的任务文本完全一致——逐机重复只为让模型看到 5 遍同
    一段话，压缩后省 ~200 token 且不损失任何事实（逐机清单由系统拼接上屏，不经模型）。"""
    grouped: list[dict] = []
    for item in assignments or []:
        task = str(item.get("task") or "")
        rid = str(item.get("robot_id") or "")
        if grouped and grouped[-1]["task"] == task:
            grouped[-1]["robots"].append(rid)
        else:
            grouped.append({"robots": [rid], "task": task})
    return [
        {"robots": "、".join(entry["robots"]) if len(entry["robots"]) > 1 else entry["robots"][0],
         "task": entry["task"]}
        for entry in grouped
    ]


def render_order_reply(llm_client, normalized: dict, on_chunk=None) -> str | None:
    """混合渲染 DEAD 正式命令（DEAD 路径专用）。

    LLM 只产出受令确认与全局策略综述（≤3 句，流式上屏）；逐机任务列表由系统
    从校验后的 assignments 直接拼接续流——零转述误差，输出 token 从 ~500 降到
    ~120。LLM 开头失败返回 None，调用方回退确定性 operator_report 模板。
    """
    assignments = normalized.get("assignments") or []
    if not assignments:
        return None
    payload = {
        "mission": normalized.get("description") or "",
        "assignments": _compress_assignments_for_render(assignments),
    }
    system_prompt = (
        "你是AI智能参谋，负责起草将向各飞机下达的正式任务命令，并向指挥官回执。"
        "基于下面【已校验任务分配】，只输出回执的受令确认与全局策略综述：\n"
        "- 2 到 3 句简体中文；第一句确认受令，其余概述全局策略与协同要点。\n"
        "- 不要逐条复述各机任务（系统随后会另起一段列出任务分解清单）；不要自己罗列编号清单。\n"
        "- 只使用分配里的事实，不得添加目标编号、阶段或承诺；不输出 JSON 或 markdown。"
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "【已校验任务分配】\n" + json.dumps(payload, ensure_ascii=False)},
    ]
    try:
        opening = str(llm_client.chat(
            messages, temperature=0.3, max_tokens=200, on_chunk=on_chunk,
        ) or "").strip()
    except Exception:
        return None
    _log_raw_reply("LLM② 命令渲染", opening)
    if not opening:
        return None
    bullets = "\n\n任务分解：\n" + "\n".join(
        f"• {item.get('robot_id')}：{item.get('task')}" for item in assignments
    )
    if on_chunk:
        on_chunk(bullets)
    return opening + bullets


def build_progress_report(mission_snapshot: dict, llm_client, phase: str) -> str:
    """Turn structured mission telemetry into a concise operator-facing briefing."""
    prompt = """You are the AeroWeaver AI Staff Assistant reporting mission progress to an operator.
Use the same language as the mission description. Report only operationally meaningful facts:
- current task and strategy;
- UAV spatial distribution and per-UAV role/status;
- task-relevant metric values versus targets;
- the declared termination conditions and each UAV's READY/CONTINUE vote;
- risks, deviations, and the next coordination action.
Never report the mission as complete unless termination_consensus is true.
Do not mention skill step counts, replanning counts, prompts, JSON, or internal implementation.
Use 3-6 concise sentences."""
    payload = {
        "phase": str(phase),
        "mission": mission_snapshot,
    }
    raw = llm_client.chat(
        [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        temperature=0.3,
        max_tokens=700,
    )
    parsed = _extract_json(raw)
    if parsed and parsed.get("reply"):
        return str(parsed["reply"]).strip()
    return str(raw or "").strip()
