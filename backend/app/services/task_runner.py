"""任务执行引擎（server.py L3646-6089 的线程上下文函数平移）。

本模块全部函数都运行在 daemon 线程里（由 Socket.IO handler 经
spawn_thread 启动），推送统一走 app.compat.emit（线程安全）。
"""

import asyncio
import json
import logging
import math
import os
import secrets
import threading
import time

logger = logging.getLogger(__name__)

from brain.uav_agent_context import normalize_robot_id
from brain.mission_progress import balance_movement_plan
from memory.roles import infer_role
from runtime.uav_agent_runtime import UAVAgentRuntime

from app.state import state
from app.compat.emit import emit
from app.compat.loop import submit_loop
from app.services.catalog import (
    _build_skill_inventory_reply,
    _get_skill_catalog,
    _get_system_status,
)
from app.services.fleet import _vehicle_sort_key
from app.services.mode import _set_operation_mode

_SWARM_SKILL_NAMES = frozenset({
    "swarm_area_search",
    "swarm_perimeter_patrol",
    "swarm_waypoint_inspection",
    "swarm_relay_deploy",
    "swarm_escort_route",
    "swarm_rendezvous",
    "swarm_formation_hold",
    "swarm_orbit_hold",
})


def _execution_robot_ids(robot_id: str, skill_name: str, parameters: dict) -> list[str]:
    if skill_name not in _SWARM_SKILL_NAMES:
        # 在线复合技能扩展点（旧版 online_skill_bootstrap._install_execution_scope
        # 对本函数的 monkey-patch，迁移后并入本体）：包 swarm 技能的复合技能
        # 预定它用到的全部无人机。
        from skills.composite_skill_manager import get_composite_skill_manager
        definition = get_composite_skill_manager().get_definition(skill_name)
        if not definition:
            return [robot_id]
        swarm_step = next(
            (
                step
                for step in definition.get("steps", [])
                if step.get("skill") in _SWARM_SKILL_NAMES
            ),
            None,
        )
        if not swarm_step:
            return [robot_id]
        merged = dict(definition.get("defaults") or {})
        merged.update(parameters or {})
        skill_name = swarm_step["skill"]
        parameters = merged

    raw = parameters.get("robot_ids")
    if isinstance(raw, str):
        values = raw.replace(",", " ").replace(";", " ").split()
    elif isinstance(raw, (list, tuple, set)):
        values = list(raw)
    else:
        values = []

    available = state.world_model.get_world_state().get("robots", {}) if state.world_model else {}
    if not values:
        values = [
            rid
            for rid, robot in available.items()
            if str(robot.get("robot_type", "UAV")).upper() == "UAV"
        ]
    normalized = []
    for value in values:
        candidate = str(value or "").strip().replace("-", "_")
        if candidate and candidate not in normalized:
            normalized.append(candidate)
    if robot_id not in normalized:
        normalized.insert(0, robot_id)
    return sorted(normalized, key=_vehicle_sort_key)

def _record_manual_skill_experience(
    *,
    skill_name: str,
    robot_ids: list[str],
    parameters: dict,
    result,
) -> None:
    """Persist a manual UI skill execution in the shared swarm memory."""
    memory = getattr(state, "swarm_experience_memory", None)
    if memory is None:
        return

    mission_id = f"manual-{int(time.time() * 1000)}-{skill_name}"
    task = f"manual skill execution: {skill_name}"
    from memory.roles import infer_role
    success = bool(getattr(result, "success", False))
    try:
        reward = float(getattr(result, "reward", 0.0) or (1.0 if success else -1.0))
    except (TypeError, ValueError):
        reward = 1.0 if success else -1.0
    trace = {
        "quality": 1.0 if success else -0.5,
        "progress": 1.0 if success else 0.0,
        "cost_time": float(getattr(result, "cost_time", 0.0) or 0.0),
        "output": str(getattr(result, "output", "") or "")[:240],
        "error": str(getattr(result, "error_msg", "") or "")[:240],
    }
    try:
        memory.begin_mission(mission_id, task, robot_ids)
        world_state = state.world_model.get_world_state() if state.world_model else {}
        robots = world_state.get("robots", {}) if isinstance(world_state, dict) else {}
        for agent_id in robot_ids:
            agent_state = robots.get(agent_id, {}) if isinstance(robots, dict) else {}
            memory.record_step(
                mission_id=mission_id,
                task=task,
                state=json.dumps(agent_state, ensure_ascii=False, default=str),
                action_id=f"manual:{skill_name}",
                skill=skill_name,
                agent_id=agent_id,
                role=infer_role(skill=skill_name, task=task, metadata=parameters),
                success=success,
                reward=reward,
                trace=trace,
                metadata={"source": "manual_ui", "parameters": parameters},
            )
        memory.finalize_mission(
            mission_id=mission_id,
            success=success,
            votes={agent_id: success for agent_id in robot_ids},
            trace_summary={"progress": 1.0 if success else 0.0},
            overall_reward=reward,
        )
    except Exception as exc:
        logger.warning("manual skill experience write failed: %s", exc)
# ── AI 对话聊天 ──────────────────────────────────────────────────────────────

# 每架 UAV 拥有独立的 LLM 历史和可审计消息流。
def _get_uav_agent_snapshot():
    if state.world_model:
        robots = state.world_model.get_world_state().get("robots", {})
        for robot_id in robots:
            if str(robot_id).upper().startswith("UAV"):
                state.agent_contexts.ensure(robot_id)
    return state.agent_contexts.snapshot()


def _emit_uav_agent_message(robot_id, sender, receiver, content, *, kind="dialogue", intent="CHAT", sid=None,
                            plan_id=""):
    event = state.agent_contexts.record_message(
        robot_id,
        sender,
        receiver,
        content,
        kind=kind,
        intent=intent,
        plan_id=plan_id,
    )
    if sid:
        emit("uav_agent_message", event, to=sid)
    return event


def _emit_uav_agent_reply(robot_id, sid, reply, *, intent="CHAT", message="", ok=True,
                          plan_id="", **extra):
    payload = {
        "ok": ok,
        "intent": intent,
        "reply": reply,
        "message": message,
        "robot_id": robot_id,
        "plan_id": str(plan_id or ""),
        **extra,
    }
    emit("ai_chat_reply", payload, to=sid)
    if reply:
        _emit_uav_agent_message(
            robot_id,
            robot_id,
            "Operator",
            reply,
            kind="agent",
            intent=intent,
            sid=sid,
            plan_id=plan_id,
        )


def _active_uav_states():
    if not state.world_model:
        return {}
    robots = state.world_model.get_world_state().get("robots", {})
    return {
        robot_id: robot
        for robot_id, robot in robots.items()
        if str(robot_id).upper().startswith("UAV_") and robot_id in state.robot_registries
    }


def _emit_comm_links(sid, mission_id=""):
    emit("uav_comm_links", {
        "mission_id": mission_id,
        "links": state.agent_contexts.links(),
    }, to=sid)


def _send_agent_network_message(source, target, content, sid, *, mission_id="", kind="peer", inject=True, chat=True):
    source = normalize_robot_id(source)
    target = normalize_robot_id(target)
    if source.startswith("UAV_") and target.startswith("UAV_"):
        state.agent_contexts.touch_link(source, target, mission_id)
        _emit_comm_links(sid, mission_id)
        state.push_log(
            "info",
            f"Peer message {source} -> {target}: {content}",
            {"intent": "peer_message", "mission_id": mission_id, "source": source, "target": target, "kind": kind},
        )
    if not chat:
        # 技术性报文只进日志与 agent 上下文：不写入指挥通信消息库，不推送聊天事件。
        if not (source.startswith("UAV_") and target.startswith("UAV_")):
            state.push_log(
                "info",
                f"{source} -> {target}: {content}",
                {"intent": "agent_traffic", "mission_id": mission_id, "source": source, "target": target, "kind": kind},
            )
        if inject:
            state.agent_contexts.append_history(
                target,
                "user",
                f"[Message from {source}] {content}",
            )
        return None
    # Autonomous task traffic is part of the shared operational trace, so every
    # open console can observe result and peer messages in real time.
    # robot_id 语义 = 发言方（source）：单机视图按本机过滤，才不会串入其他机的消息。
    event_sid = sid if kind not in {"peer", "result"} else None
    event = _emit_uav_agent_message(
        source,
        source,
        target,
        content,
        kind=kind,
        intent="COMM",
        sid=event_sid,
    )
    if kind in {"peer", "result"}:
        emit("uav_agent_message", event)
        # Keep the visible trace recoverable for clients that connect during a
        # fast Mock episode or miss one polling packet.
        emit("uav_agent_snapshot", state.agent_contexts.snapshot())
    if inject:
        state.agent_contexts.append_history(
            target,
            "user",
            f"[Message from {source}] {content}",
        )
    return event


def _format_tactical_state_line(rid: str, rd: dict, *, unit: str = "km") -> str:
    pos = rd.get("position") or [0, 0, 0]
    try:
        n, e, d = float(pos[0]), float(pos[1]), float(pos[2])
        alt = -d
        pos_str = f"位置=(北{n:.2f}{unit}, 东{e:.2f}{unit}), 高度={alt:.2f}{unit}"
    except (IndexError, TypeError, ValueError):
        pos_str = f"位置={pos}"
    return (
        f"{rid}: {pos_str}, 电量={rd.get('battery', '?')}%, "
        f"状态={rd.get('status', '?')}, 在空={rd.get('in_air', '?')}"
    )


def _generate_uav_response(
    robot_id,
    message,
    *,
    conversation_only=False,
    plan_only=False,
    scenario_pack=None,
    robot_role="",
    allowed_skills=None,
    replan=False,
    max_tokens=None,
):
    from brain.chat_mode import unified_chat
    from llm_client import get_client

    robot_id = normalize_robot_id(robot_id)
    with state.agent_contexts.conversation_lock(robot_id):
        history = state.agent_contexts.history(robot_id)
        client = get_client(module="planner")

        perception_summary = ""
        try:
            from perception.daemon import get_daemon
            daemon = get_daemon()
            if daemon and daemon.is_running:
                perception_summary = daemon.get_summary()
        except ImportError:
            pass

        world_state = state.world_model.get_world_state()
        own_state = world_state.get("robots", {}).get(robot_id, {})
        tactical_mode = bool(plan_only or scenario_pack is not None)
        if tactical_mode:
            unit = getattr(scenario_pack, "coordinate_unit", "km") if scenario_pack is not None else "km"
            world_state_str = _format_tactical_state_line(robot_id, own_state, unit=unit)
        else:
            position = own_state.get("position", [0, 0, 0])
            peers = [rid for rid in world_state.get("robots", {}) if rid != robot_id]
            world_lines = [
                f"我的编号={robot_id}",
                f"我的位置={position}, 电量={own_state.get('battery', '?')}%, "
                f"状态={own_state.get('status', '?')}, 在空中={own_state.get('in_air', '?')}",
            ]
            if peers:
                world_lines.append(f"可通信智能体={', '.join(sorted(peers))}")
            world_state_str = "\n".join(world_lines)

        skill_table = ""
        registry = state.robot_registries.get(robot_id)
        if registry:
            try:
                from skills.skill_loader import build_skill_summary
                skill_table = build_skill_summary(
                    registry.get_skill_catalog(),
                    max_desc_chars=0 if tactical_mode else 30,
                    allowed_names=allowed_skills,
                    include_soft=not tactical_mode,
                )
            except Exception:
                pass

        camera_description = ""
        if not tactical_mode:
            try:
                from perception.daemon import get_daemon
                daemon = get_daemon()
                if daemon and daemon.is_running:
                    camera_description = daemon.get_detailed_summary().get("vlm", "")
            except Exception:
                pass

        result = unified_chat(
            user_input=message,
            chat_history=history,
            llm_client=client,
            skill_table=skill_table,
            perception_summary=perception_summary,
            world_state_str=world_state_str,
            camera_description=camera_description,
            conversation_only=conversation_only,
            robot_id=robot_id,
            plan_only=plan_only,
            scenario_pack=scenario_pack,
            robot_role=robot_role,
            replan=replan,
            max_tokens=max_tokens,
        )
        state.agent_contexts.append_history(robot_id, "user", message)
        state.agent_contexts.append_history(robot_id, "assistant", result["text"])
        return result


def _emit_execution_reply(robot_id, sid, reply, intent, task, reply_to):
    if reply_to == "Operator":
        _emit_uav_agent_reply(robot_id, sid, reply, intent=intent, message=task)


def _active_comm_link_count():
    return sum(link.get("status") == "active" for link in state.agent_contexts.links())
def _emit_commander_progress(sid):
    snapshot = state.mission_progress.snapshot(
        state.world_model.get_world_state() if state.world_model else {},
        _active_comm_link_count(),
    )
    emit("commander_progress", snapshot, to=sid)
    return snapshot


def _clear_mission_operating_bounds():
    from adapters.adapter_manager import get_adapter

    adapter = get_adapter()
    clear_bounds = getattr(adapter, "clear_operating_bounds", None)
    if callable(clear_bounds):
        clear_bounds()


def _configure_mission_operating_bounds(task_area, robot_ids):
    from adapters.adapter_manager import get_adapter
    from brain.pursuit_mission import normalize_area_bounds

    area = normalize_area_bounds(task_area)
    adapter = get_adapter()
    clear_bounds = getattr(adapter, "clear_operating_bounds", None)
    if callable(clear_bounds):
        clear_bounds()
    if not area:
        return None
    set_bounds = getattr(adapter, "set_operating_bounds", None)
    if not callable(set_bounds):
        raise RuntimeError(
            f"Adapter {getattr(adapter, 'name', 'unknown')} cannot enforce a hard mission boundary."
        )
    enforced = set_bounds(area, robot_ids)
    state.push_log(
        "info",
        (
            "Hard mission boundary enabled: "
            f"N=[{area['north_min']}, {area['north_max']}], "
            f"E=[{area['east_min']}, {area['east_max']}]."
        ),
        {"intent": "mission_boundary", "task_area": area, "robot_ids": list(robot_ids)},
    )
    return enforced


def _initialize_mission_scene(initialization, mission_id, sid):
    from skills.scenario_skills import scene_reset_window

    state.mission_progress.reset_for_scene(mission_id)
    with scene_reset_window(mission_id):
        for item in initialization:
            robot_id = normalize_robot_id(item.get("robot_id"))
            result = state.runtime.dispatch_skill({
                "skill": "teleport_initialize",
                "robot": robot_id,
                "parameters": {
                    "mission_id": mission_id,
                    "position": item.get("position"),
                    "in_air": True,
                },
            })
            if not result.success:
                raise RuntimeError(f"{robot_id} initialization failed: {result.error_msg}")
            initialized_position = list(
                (result.output or {}).get("position")
                or item.get("position")
                or [0.0, 0.0, -5.0]
            )[:3]
            state.world_model.update_world_state({
                "robots": {
                    robot_id: {
                        "position": initialized_position,
                        "in_air": True,
                        "status": "airborne",
                    }
                }
            })
    emit("world_state", state.get_world_snapshot())
    return _emit_commander_progress(sid)


def _publish_commander_progress_report(mission_id, phase, sid):
    try:
        from brain.commander import build_progress_report
        from llm_client import get_client

        snapshot = _emit_commander_progress(sid)
        if snapshot.get("mission_id") != mission_id:
            return
        report = build_progress_report(snapshot, get_client(module="planner"), phase)
        updated = state.mission_progress.set_report(mission_id, phase, report)
        if updated.get("latest_report") != report:
            return
        _emit_commander_progress(sid)
        # 参谋阶段报告进入聊天流（指挥通信页的面板已移除，聊天是唯一展示位）。
        event = _emit_uav_agent_message(
            "COMMANDER", "COMMANDER", "Operator", report, kind="agent", intent="REPORT", sid=sid,
        )
        emit("uav_agent_message", event)
        log_level = "success" if phase == "final" else "warn" if phase == "consensus" else "info"
        log_label = "任务完成报告" if phase == "final" else "终止共识报告" if phase == "consensus" else "任务进度报告"
        state.push_log(
            log_level,
            f"{log_label}: {report}",
            {"intent": "mission_progress", "mission_id": mission_id, "phase": phase},
        )
        state.agent_contexts.append_history("COMMANDER", "assistant", report)
        if phase == "final":
            _clear_mission_operating_bounds()
    except Exception:
        logger.exception("Commander progress report failed: mission=%s phase=%s", mission_id, phase)


def _schedule_commander_progress_report(mission_id, sid):
    snapshot = _emit_commander_progress(sid)
    agents = snapshot.get("agents") or []
    phase = None
    if snapshot.get("status") in {"complete", "partial", "timeout"}:
        phase = "final"
    elif snapshot.get("status") == "awaiting_consensus":
        phase = "consensus"
    elif agents and all(int(agent.get("decision_count") or 0) > 0 for agent in agents):
        phase = "planning"
    if phase and state.mission_progress.claim_report_phase(mission_id, phase):
        threading.Thread(
            target=_publish_commander_progress_report,
            args=(mission_id, phase, sid),
            daemon=True,
        ).start()


def _evaluate_uav_termination(robot_id, task, mission_id, execution):
    """Collect one private UAV judgment against the predeclared end conditions."""
    from brain.uav_agent_context import assess_termination
    from llm_client import get_client

    snapshot = state.mission_progress.snapshot(
        state.world_model.get_world_state() if state.world_model else {},
        _active_comm_link_count(),
    )
    own_state = _active_uav_states().get(robot_id, {})
    try:
        with state.agent_contexts.conversation_lock(robot_id):
            history = state.agent_contexts.history(robot_id)
            vote = assess_termination(
                robot_id=robot_id,
                assignment=task,
                termination_conditions=snapshot.get("termination_conditions") or [],
                execution_result=execution,
                own_state=own_state,
                history=history,
                llm_client=get_client(module="planner"),
            )
            marker = "READY" if vote.get("ready_to_end") else "CONTINUE"
            state.agent_contexts.append_history(
                robot_id,
                "assistant",
                f"[Termination vote: {marker}] {vote.get('reason', '')}",
            )
            return vote
    except Exception as exc:
        logger.exception("Termination assessment failed for %s", robot_id)
        return {
            "ready_to_end": False,
            "reason": f"Termination assessment failed: {exc}",
            "evidence": [],
            "unmet_conditions": [
                item.get("description", "")
                for item in snapshot.get("termination_conditions") or []
            ],
        }


def _mission_is_active(mission_id: str) -> bool:
    snapshot = state.mission_progress.snapshot()
    return (
        snapshot.get("mission_id") == mission_id
        and snapshot.get("status")
        not in {"idle", "complete", "partial", "cancelled", "timeout"}
    )


def _pursuit_adapter_state(adapter, participants) -> tuple[dict, dict]:
    get_snapshot = getattr(adapter, "get_robot_snapshot", None)
    fleet = get_snapshot() if callable(get_snapshot) else {}
    world = _active_uav_states()
    positions, velocities = {}, {}
    for robot_id in participants:
        telemetry = fleet.get(robot_id, {})
        robot = world.get(robot_id, {})
        positions[robot_id] = list(
            telemetry.get("position") or robot.get("position") or [0.0, 0.0, -8.0]
        )[:3]
        velocities[robot_id] = list(telemetry.get("velocity") or [0.0, 0.0, 0.0])[:3]
    return positions, velocities


def _sync_pursuit_world(adapter, participants) -> tuple[dict, dict]:
    positions, velocities = _pursuit_adapter_state(adapter, participants)
    if state.world_model:
        state.world_model.update_world_state({
            "robots": {
                robot_id: {
                    "position": [round(float(value), 2) for value in positions[robot_id]],
                    "velocity": [round(float(value), 2) for value in velocities[robot_id]],
                    "in_air": True,
                    "status": "executing" if _mission_is_active(state.mission_progress.mission_id()) else "airborne",
                }
                for robot_id in participants
            }
        })
    emit("world_state", state.get_world_snapshot())
    return positions, velocities


def _decide_pursuit_motion(robot_id, observation, scenario, previous_direction, round_index):
    from brain.pursuit_mission import encirclement_motion_decision, motion_decision_prompt, parse_motion_decision
    from llm_client import get_client

    if scenario.get("fast_tactical"):
        decision = encirclement_motion_decision(robot_id, observation, scenario)
        state.agent_contexts.append_history(
            robot_id,
            "assistant",
            f"[Pursuit world round {round_index}] {decision['message']}",
        )
        return decision
    prompt = motion_decision_prompt(robot_id, observation, scenario, previous_direction)
    try:
        with state.agent_contexts.conversation_lock(robot_id):
            history = state.agent_contexts.history(robot_id)
            messages = [{
                "role": "system",
                "content": (
                    f"You are {robot_id}. You decide motion only for your own UAV from local state. "
                    "Peer messages from earlier rounds are part of your private context."
                ),
            }]
            messages.extend(
                {"role": item["role"], "content": item["content"]}
                for item in history[-10:]
                if item.get("role") in {"user", "assistant"} and item.get("content")
            )
            messages.append({"role": "user", "content": prompt})
            raw = get_client(module="planner").chat(
                messages,
                temperature=0.35,
                max_tokens=500,
            )
            state.agent_contexts.append_history(
                robot_id,
                "user",
                f"[Pursuit world round {round_index}] Local state received; choose the next direction.",
            )
            state.agent_contexts.append_history(robot_id, "assistant", raw)
    except Exception as exc:
        logger.warning("Pursuit decision fallback for %s: %s", robot_id, exc)
        raw = ""
    return parse_motion_decision(raw, observation, scenario)


async def _adecide_pursuit_motion(robot_id, observation, scenario, previous_direction, round_index):
    """_decide_pursuit_motion 的协程版：LLM 走 achat 真异步（事件循环上零线程）。

    conversation_lock 是 threading.Lock，若操作员恰好在与同一架无人机聊天，
    直接在事件循环上 acquire 会卡住主循环——改为 to_thread 有界等待（30s），
    超时走确定性兜底（与异常路径一致）。
    """
    from brain.pursuit_mission import encirclement_motion_decision, motion_decision_prompt, parse_motion_decision
    from llm_client import get_client

    if scenario.get("fast_tactical"):
        decision = encirclement_motion_decision(robot_id, observation, scenario)
        state.agent_contexts.append_history(
            robot_id,
            "assistant",
            f"[Pursuit world round {round_index}] {decision['message']}",
        )
        return decision
    prompt = motion_decision_prompt(robot_id, observation, scenario, previous_direction)
    lock = state.agent_contexts.conversation_lock(robot_id)
    acquired = await asyncio.to_thread(lock.acquire, True, 30)
    if not acquired:
        logger.warning("Pursuit decision lock busy for %s; using deterministic fallback", robot_id)
        return parse_motion_decision("", observation, scenario)
    try:
        history = state.agent_contexts.history(robot_id)
        messages = [{
            "role": "system",
            "content": (
                f"You are {robot_id}. You decide motion only for your own UAV from local state. "
                "Peer messages from earlier rounds are part of your private context."
            ),
        }]
        messages.extend(
            {"role": item["role"], "content": item["content"]}
            for item in history[-10:]
            if item.get("role") in {"user", "assistant"} and item.get("content")
        )
        messages.append({"role": "user", "content": prompt})
        raw = await get_client(module="planner").achat(
            messages,
            temperature=0.35,
            max_tokens=500,
        )
        state.agent_contexts.append_history(
            robot_id,
            "user",
            f"[Pursuit world round {round_index}] Local state received; choose the next direction.",
        )
        state.agent_contexts.append_history(robot_id, "assistant", raw)
    except Exception as exc:
        logger.warning("Pursuit decision fallback for %s: %s", robot_id, exc)
        raw = ""
    finally:
        lock.release()
    return parse_motion_decision(raw, observation, scenario)


async def _apursuit_round(participants, observations, scenario, previous_directions, round_index):
    """一轮全部无人机的运动决策（asyncio.gather 替代每轮新建线程池）。"""
    from brain.pursuit_mission import parse_motion_decision

    decisions = {}
    results = await asyncio.gather(*(
        _adecide_pursuit_motion(
            robot_id,
            observations[robot_id],
            scenario,
            previous_directions.get(robot_id),
            round_index,
        )
        for robot_id in participants
    ), return_exceptions=True)
    for robot_id, result in zip(participants, results):
        if isinstance(result, BaseException):
            logger.exception("Pursuit agent decision failed: robot=%s", robot_id)
            decisions[robot_id] = parse_motion_decision("", observations[robot_id], scenario)
        else:
            decisions[robot_id] = result
    return decisions


async def _await_pursuit_deadline(deadline: float, mission_id: str) -> bool:
    """节拍等待（0.25s 分片检查停止条件，替代 0.08s 线程忙等）。返回是否请求停止。"""
    while True:
        if (
            state._ai_stop_event.is_set()
            or state.mode != "ai"
            or not _mission_is_active(mission_id)
        ):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        await asyncio.sleep(min(0.25, remaining))


def _run_pursuit_mission(assignments, scenario, sid, mission_id):
    """Run synchronized local-agent pursuit rounds with persistent Mock velocities."""
    from adapters.adapter_manager import get_adapter
    from brain.pursuit_mission import (
        build_local_observation,
        constrain_direction_to_area,
        direction_changed,
        evaluate_pursuit,
        pursuit_links,
    )

    participants = [normalize_robot_id(item) for item in scenario.get("participants") or []]
    assignment_by_robot = {
        normalize_robot_id(item.get("robot_id")): item
        for item in assignments or []
        if item.get("robot_id")
    }
    adapter = get_adapter()
    if not participants or adapter is None or not callable(getattr(adapter, "set_velocity_ned_for", None)):
        state.mission_progress.timeout(
            mission_id,
            "The pursuit runtime requires the Mock adapter persistent-velocity interface.",
        )
        _emit_commander_progress(sid)
        emit("system_status", _get_system_status())
        return

    reserved, busy = state.try_begin_robot_executions(participants)
    if not reserved:
        state.mission_progress.timeout(
            mission_id,
            f"Pursuit could not start because these UAVs are busy: {', '.join(busy)}",
        )
        _emit_commander_progress(sid)
        emit("system_status", _get_system_status())
        return

    previous_directions = {}
    try:
        for robot_id in participants:
            assignment = assignment_by_robot.get(robot_id, {})
            task = str(assignment.get("task") or "Pursuit mission")
            state.agent_contexts.update_task(robot_id, task, "planning")
            _send_agent_network_message(
                "COMMANDER",
                robot_id,
                task,
                sid,
                mission_id=mission_id,
                kind="assignment",
                inject=False,
            )
        state.mission_progress.set_status(mission_id, "executing")
        emit("system_status", _get_system_status())

        max_rounds = int(scenario.get("max_rounds", 16))
        decision_interval = float(scenario.get("decision_interval_s", 1.5))
        realtime_factor = max(0.1, float(getattr(adapter, "realtime_factor", 1.0)))
        for round_index in range(1, max_rounds + 1):
            if state._ai_stop_event.is_set() or state.mode != "ai" or not _mission_is_active(mission_id):
                return

            positions, velocities = _sync_pursuit_world(adapter, participants)
            current_progress = state.mission_progress.snapshot()
            outcome = evaluate_pursuit(
                positions,
                scenario,
                round_index=round_index - 1,
                world_step=current_progress.get("world_step", 0),
            )
            if outcome.get("status") == "complete":
                for robot_id in participants:
                    state.mission_progress.record_result(
                        mission_id, robot_id, True, 0.0, outcome.get("reason", "Capture reached.")
                    )
                    state.mission_progress.record_termination_vote(
                        mission_id,
                        robot_id,
                        True,
                        outcome.get("reason", "Capture reached."),
                        [str(outcome.get("evidence") or {})],
                        [],
                    )
                break

            local_pairs = pursuit_links(
                positions,
                participants,
                scenario.get("communication_range_m", 55.0),
            )
            links = state.agent_contexts.set_local_links(local_pairs, mission_id)
            emit("uav_comm_links", {"mission_id": mission_id, "links": links}, to=sid)
            observations = {
                robot_id: build_local_observation(robot_id, positions, velocities, scenario)
                for robot_id in participants
            }
            for robot_id in participants:
                state.mission_progress.record_decision(mission_id, robot_id)
                state.agent_contexts.update_task(
                    robot_id,
                    assignment_by_robot.get(robot_id, {}).get("task", "Pursuit mission"),
                    "deciding",
                )
            _emit_commander_progress(sid)

            # 并发决策上事件循环：asyncio.gather 替代每轮新建 ThreadPoolExecutor
            decisions = submit_loop(_apursuit_round(
                participants,
                observations,
                scenario,
                previous_directions,
                round_index,
            )).result()

            round_success = {}
            for robot_id in participants:
                decision = decisions[robot_id]
                direction = list(decision["direction"])
                previous = previous_directions.get(robot_id)
                if previous:
                    # Keep the persistent velocity model from reacting to a
                    # small target/observation change with an instant turn.
                    # A stronger attenuation is used for a true reversal.
                    previous_xy = [float(previous[0]), float(previous[1])]
                    current_xy = [float(direction[0]), float(direction[1])]
                    dot = previous_xy[0] * current_xy[0] + previous_xy[1] * current_xy[1]
                    alpha = 0.10 if dot < 0.0 else 0.24
                    blended = [
                        previous_xy[axis] * (1.0 - alpha) + current_xy[axis] * alpha
                        for axis in range(2)
                    ]
                    magnitude = math.hypot(*blended)
                    if magnitude > 1e-9:
                        direction = [blended[0] / magnitude, blended[1] / magnitude, 0.0]
                        direction = constrain_direction_to_area(
                            observations[robot_id].get("position"),
                            direction,
                            decision["speed_mps"],
                            decision_interval,
                            scenario.get("area_bounds"),
                        )
                decision = {**decision, "direction": direction}
                result = None
                changed = direction_changed(previous_directions.get(robot_id), direction)
                if changed:
                    result = UAVAgentRuntime(state.runtime, robot_id).dispatch_skill({
                        "robot": robot_id,
                        "skill": "steer_velocity",
                        "parameters": {
                            "direction": direction,
                            "speed_mps": decision["speed_mps"],
                        },
                    })
                    round_success[robot_id] = bool(result.success)
                    if result.success:
                        previous_directions[robot_id] = direction
                else:
                    round_success[robot_id] = True

                boundary_output = (
                    result.output
                    if result is not None and isinstance(result.output, dict)
                    else {}
                )
                boundary_message = str(boundary_output.get("boundary_message") or "").strip()
                boundary_suffix = ""
                if boundary_output.get("boundary_warning"):
                    boundary_suffix = f"; {boundary_message}"
                    state.push_log(
                        "warn",
                        f"{robot_id} boundary warning: {boundary_message}",
                        {
                            "intent": "boundary_warning",
                            "mission_id": mission_id,
                            "robot_id": robot_id,
                            "boundary": boundary_output,
                        },
                    )

                planned_distance = decision["speed_mps"] * decision_interval
                state.mission_progress.record_plan(mission_id, robot_id, planned_distance)
                state.agent_contexts.update_task(
                    robot_id,
                    assignment_by_robot.get(robot_id, {}).get("task", "Pursuit mission"),
                    "executing",
                )
                intent = (
                    f"Round {round_index}: {decision['message']} Direction={direction[:2]}, "
                    f"speed={decision['speed_mps']:.1f} m/s"
                    + ("; maintaining previous velocity." if not changed else "; steering updated.")
                    + boundary_suffix
                )
                _send_agent_network_message(
                    robot_id,
                    "COMMANDER",
                    intent,
                    sid,
                    mission_id=mission_id,
                    kind="agent",
                    inject=True,
                    chat=False,
                )
                for peer in observations[robot_id].get("communicable_peers") or []:
                    _send_agent_network_message(
                        robot_id,
                        peer,
                        intent,
                        sid,
                        mission_id=mission_id,
                        kind="peer",
                        inject=True,
                        chat=False,
                    )

            wall_deadline = time.monotonic() + decision_interval / realtime_factor
            # 节拍等待上事件循环（0.25s 分片精确睡眠，替代 0.08s 忙等）
            if submit_loop(_await_pursuit_deadline(wall_deadline, mission_id)).result():
                return

            next_positions, _next_velocities = _sync_pursuit_world(adapter, participants)
            progress = state.mission_progress.snapshot()
            outcome = evaluate_pursuit(
                next_positions,
                scenario,
                round_index=round_index,
                world_step=progress.get("world_step", 0),
            )
            evidence = outcome.get("evidence") or {}
            state.mission_progress.record_round(mission_id, round_index, evidence)
            for robot_id in participants:
                moved = math.dist(positions[robot_id], next_positions[robot_id])
                state.mission_progress.record_result(
                    mission_id,
                    robot_id,
                    round_success.get(robot_id, False),
                    moved,
                    (
                        f"World round {round_index}: moved {moved:.1f} m; "
                        f"closest capture distance {evidence.get('closest_distance_m', '?')} m."
                    ),
                )

            if outcome.get("status") == "complete":
                for robot_id in participants:
                    state.mission_progress.record_termination_vote(
                        mission_id,
                        robot_id,
                        True,
                        outcome.get("reason", "Capture condition reached."),
                        [str(evidence)],
                        [],
                    )
                    state.agent_contexts.update_task(
                        robot_id,
                        assignment_by_robot.get(robot_id, {}).get("task", "Pursuit mission"),
                        "ready",
                    )
            elif outcome.get("status") == "timeout":
                state.mission_progress.timeout(
                    mission_id,
                    outcome.get("reason", "Pursuit world-step limit reached."),
                    evidence,
                )
                for robot_id in participants:
                    state.agent_contexts.update_task(
                        robot_id,
                        assignment_by_robot.get(robot_id, {}).get("task", "Pursuit mission"),
                        "timeout",
                    )
            else:
                for robot_id in participants:
                    state.mission_progress.record_termination_vote(
                        mission_id,
                        robot_id,
                        False,
                        (
                            f"Capture distance is {evidence.get('closest_distance_m', '?')} m; "
                            f"continue toward <= {scenario.get('capture_radius_m', 5.0)} m."
                        ),
                        [str(evidence)],
                        ["Capture distance has not been reached."],
                    )

            state.push_log(
                "success" if outcome.get("status") == "complete" else "warn" if outcome.get("status") == "timeout" else "info",
                (
                    f"Pursuit round {round_index}/{max_rounds}: closest distance "
                    f"{evidence.get('closest_distance_m', '?')} m; status={outcome.get('status')}."
                ),
                {
                    "intent": "pursuit_progress",
                    "mission_id": mission_id,
                    "round_index": round_index,
                    "world_step": state.mission_progress.snapshot().get("world_step", 0),
                    **evidence,
                },
            )
            _emit_commander_progress(sid)
            _schedule_commander_progress_report(mission_id, sid)
            emit("system_status", _get_system_status())
            if outcome.get("status") in {"complete", "timeout"}:
                break

        final = state.mission_progress.snapshot()
        if final.get("status") not in {"complete", "partial", "cancelled", "timeout"}:
            positions, _ = _pursuit_adapter_state(adapter, participants)
            outcome = evaluate_pursuit(
                positions,
                scenario,
                round_index=max_rounds,
                world_step=final.get("world_step", 0),
            )
            state.mission_progress.timeout(
                mission_id,
                outcome.get("reason", "Pursuit decision limit reached."),
                outcome.get("evidence") or {},
            )
    except Exception as exc:
        logger.exception("Pursuit mission failed: mission=%s", mission_id)
        if _mission_is_active(mission_id):
            state.mission_progress.timeout(
                mission_id,
                f"Pursuit runtime stopped after an execution error: {exc}",
            )
    finally:
        _stop_all_adapter_motion(participants)
        state.end_robot_executions(participants)
        links = state.agent_contexts.set_local_links([], mission_id)
        emit("uav_comm_links", {"mission_id": mission_id, "links": links}, to=sid)
        _sync_pursuit_world(adapter, participants)
        _emit_commander_progress(sid)
        _schedule_commander_progress_report(mission_id, sid)
        emit("system_status", _get_system_status())


def _run_uav_agent_assignment(assignment, sid, mission_id):
    """Let one UAV repeatedly decide and act until it votes READY or pauses."""
    robot_id = normalize_robot_id(assignment.get("robot_id"))
    task = str(assignment.get("task") or "").strip()
    peers = [normalize_robot_id(item) for item in assignment.get("coordination_peers") or []]
    if not task or robot_id not in _active_uav_states():
        return

    state.agent_contexts.update_task(robot_id, task, "planning")
    _send_agent_network_message(
        "COMMANDER",
        robot_id,
        task,
        sid,
        mission_id=mission_id,
        kind="assignment",
        inject=False,
    )
    linked = [peer for peer in peers if peer != robot_id and peer in _active_uav_states()]
    for peer in linked:
        # 建链报文维护链路图与对方 LLM 上下文，但只进日志，不刷指挥通信。
        _send_agent_network_message(
            robot_id,
            peer,
            f"Communication link established. My assigned subtask: {task}",
            sid,
            mission_id=mission_id,
            kind="peer",
            inject=True,
            chat=False,
        )
    # 受领确认回告指挥官（中文，单机视图可见）。
    if linked:
        _send_agent_network_message(
            robot_id,
            "COMMANDER",
            f"已建立数据链（与其余 {len(linked)} 机互通），受领任务：{task.splitlines()[0]}",
            sid,
            mission_id=mission_id,
            kind="agent",
            inject=True,
        )

    try:
        mission_snapshot = state.mission_progress.snapshot()
        agent_count = max(1, len(mission_snapshot.get("agents") or []))
        max_world_steps = int(mission_snapshot.get("max_world_steps") or agent_count * 6)
        derived_rounds = max(1, math.ceil(max_world_steps / agent_count))
        configured_rounds = int(os.getenv("AEROWEAVER_AGENT_DECISION_ROUNDS", "0") or 0)
        max_rounds = min(24, configured_rounds if configured_rounds > 0 else derived_rounds)
        next_task = task
        for agent_round in range(1, max_rounds + 1):
            if (
                state._ai_stop_event.is_set()
                or state.mode != "ai"
                or not _mission_is_active(mission_id)
            ):
                state.agent_contexts.update_task(robot_id, task, "cancelled")
                return
            else:
                state.mission_progress.record_decision(mission_id, robot_id)
                _emit_commander_progress(sid)
                result = _generate_uav_response(robot_id, next_task)
                if (
                    state._ai_stop_event.is_set()
                    or state.mode != "ai"
                    or not _mission_is_active(mission_id)
                ):
                    state.agent_contexts.update_task(robot_id, task, "cancelled")
                    return
                _send_agent_network_message(
                    robot_id,
                    "COMMANDER",
                    result["text"],
                    sid,
                    mission_id=mission_id,
                    kind="agent",
                    inject=True,
                )
                if result.get("type") == "plan" and result.get("plan"):
                    current = _active_uav_states().get(robot_id, {}).get("position", [0, 0, -5])
                    balanced_plan, planned_distance = balance_movement_plan(
                        result["plan"],
                        current,
                        state.mission_progress.movement_budget(mission_id),
                    )
                    state.mission_progress.record_plan(mission_id, robot_id, planned_distance)
                    _schedule_commander_progress_report(mission_id, sid)
                    state.agent_contexts.update_task(robot_id, task, "executing")
                    execution = _execute_plan_from_chat(
                        task,
                        balanced_plan,
                        sid,
                        robot_id,
                        reply_to="COMMANDER",
                    ) or {}
                else:
                    failure = f"{robot_id} did not produce an executable skill plan."
                    execution = {"success": False, "moved_distance_m": 0.0, "summary": failure}
                    _send_agent_network_message(
                        robot_id,
                        "COMMANDER",
                        failure,
                        sid,
                        mission_id=mission_id,
                        kind="result",
                        inject=True,
                    )

                state.mission_progress.record_result(
                    mission_id,
                    robot_id,
                    bool(execution.get("success")),
                    execution.get("moved_distance_m", 0.0),
                    execution.get("summary", ""),
                )

            if (
                state._ai_stop_event.is_set()
                or state.mode != "ai"
                or not _mission_is_active(mission_id)
            ):
                state.agent_contexts.update_task(robot_id, task, "cancelled")
                return
            vote = _evaluate_uav_termination(robot_id, task, mission_id, execution)
            state.mission_progress.record_termination_vote(
                mission_id,
                robot_id,
                bool(vote.get("ready_to_end")),
                vote.get("reason", ""),
                vote.get("evidence") or [],
                vote.get("unmet_conditions") or [],
            )
            marker = "READY" if vote.get("ready_to_end") else "CONTINUE"
            vote_message = f"Termination vote {marker}: {vote.get('reason', '')}"
            _send_agent_network_message(
                robot_id,
                "COMMANDER",
                vote_message,
                sid,
                mission_id=mission_id,
                kind="termination_vote",
                inject=True,
                chat=False,
            )
            state.push_log(
                "success" if vote.get("ready_to_end") else "warn",
                f"{robot_id} 终止投票 {marker}: {vote.get('reason', '')}",
                {
                    "intent": "termination_vote",
                    "mission_id": mission_id,
                    "robot_id": robot_id,
                    "ready_to_end": bool(vote.get("ready_to_end")),
                    "agent_round": agent_round,
                },
            )
            _emit_commander_progress(sid)
            _schedule_commander_progress_report(mission_id, sid)
            emit("system_status", _get_system_status())
            if vote.get("ready_to_end"):
                state.agent_contexts.update_task(robot_id, task, "ready")
                return
            if (
                state._ai_stop_event.is_set()
                or state.mode != "ai"
                or not _mission_is_active(mission_id)
            ):
                return
            if agent_round < max_rounds:
                next_task = (
                    f"Continue your original assignment: {task}\n"
                    f"Your previous termination vote was CONTINUE because: {vote.get('reason', '')}\n"
                    "Address the unmet conditions using only your own skills, then reassess."
                )

        state.agent_contexts.update_task(robot_id, task, "awaiting_consensus")
        state.push_log(
            "warn",
            f"{robot_id} reached {max_rounds} decision rounds without a READY vote; mission remains open.",
            {"intent": "consensus_wait", "mission_id": mission_id, "robot_id": robot_id},
        )
        _emit_commander_progress(sid)
        _schedule_commander_progress_report(mission_id, sid)
        snapshot = state.mission_progress.snapshot()
        agents = snapshot.get("agents") or []
        if (
            _mission_is_active(mission_id)
            and agents
            and all(int(agent.get("decision_count") or 0) >= max_rounds for agent in agents)
        ):
            state.mission_progress.timeout(
                mission_id,
                f"Mission reached the configured limit of {snapshot.get('max_world_steps', max_world_steps)} agent world steps without satisfying all completion conditions.",
                {"world_step": snapshot.get("world_step", 0), "max_world_steps": max_world_steps},
            )
            _emit_commander_progress(sid)
            _schedule_commander_progress_report(mission_id, sid)
            emit("system_status", _get_system_status())
    except Exception as exc:
        if state._ai_stop_event.is_set():
            state.agent_contexts.update_task(robot_id, task, "cancelled")
            return
        logger.exception("UAV agent assignment failed for %s", robot_id)
        state.agent_contexts.update_task(robot_id, task, "error")
        state.mission_progress.record_result(mission_id, robot_id, False, 0.0, str(exc))
        state.mission_progress.record_termination_vote(
            mission_id,
            robot_id,
            False,
            f"Agent execution failed: {exc}",
            [],
            ["Resolve the execution failure before ending the mission."],
        )
        _send_agent_network_message(
            robot_id,
            "COMMANDER",
            f"Assignment failed: {exc}",
            sid,
            mission_id=mission_id,
            kind="result",
            inject=True,
        )
        _schedule_commander_progress_report(mission_id, sid)


def _sead_hooks() -> dict:
    """Server capabilities handed to the SEAD orchestrator (sead/ never imports server)."""
    from adapters.adapter_manager import get_adapter
    return {
        "state": state,
        "adapter": get_adapter,
        "mission_active": lambda: _mission_is_active(state.mission_progress.mission_id()),
        "uav_states": _active_uav_states,
        "inventory_reply": _build_skill_inventory_reply,
        "agent_plan": _generate_uav_response,
        "execute_plan": _execute_plan_from_chat,
        "agent_message": _send_agent_network_message,
        "commander_reply": _emit_uav_agent_reply,
        "emit_progress": _emit_commander_progress,
        "emit": emit,
        "set_mode": _set_operation_mode,
        "system_status": _get_system_status,
    }


def confirm_sead_pending(approved: bool, sid: str = "", plan_id: str = "") -> None:
    """人在回路：转发指挥官对指定任务分解的确认/取消（DEAD 确认门）。"""
    from sead.runtime import confirm_pending_plan
    confirm_pending_plan(_sead_hooks(), approved=bool(approved), sid=sid or "", plan_id=str(plan_id or ""))


def start_sead_idle_hold() -> None:
    """任务前待命驻留（进程级单例）：桥接管会清场景航路，后端下发待命往返防漂移。"""
    from sead.runtime import start_idle_hold_once
    start_idle_hold_once(_sead_hooks())


def _run_commander_input(message, display_message, interaction_mode, sid, task_area=None):
    if os.getenv("SIM_ADAPTER", "mock").strip().lower() == "afsim":
        # AFSIM SEAD back end: commander → per-UAV skill selection → behavior trees.
        from sead.runtime import run_commander_input
        run_commander_input(_sead_hooks(), message=message, display_message=display_message,
                            mode=interaction_mode, sid=sid)
        return
    # Recognize paper-aligned Mock task forms from the operator's natural language.
    if interaction_mode != "chat":
        try:
            from adapters.adapter_manager import get_adapter
            from sim.mock_task_api import (
                infer_task_id,
                infer_task_layout,
                infer_task_seed,
                llm_infer_task_layout,
            )
            adapter = get_adapter()
            parser_source = "llm"
            try:
                task_layout = (
                    llm_infer_task_layout(message, sorted(_active_uav_states()))
                    if getattr(adapter, "name", "") == "mock" else None
                ) or {}
                task_id = task_layout.get("scenario_id")
            except Exception as exc:
                parser_source = "rule_fallback"
                logger.warning("LLM task parser unavailable; using deterministic fallback: %s", exc)
                task_id = infer_task_id(message)
                task_layout = infer_task_layout(message, task_id)
            role_assignments = task_layout.get("role_assignments")
            role_counts = task_layout.get("role_counts", {})
            requested_fleet_size = task_layout.get("fleet_size")
            if role_assignments:
                requested_fleet_size = len(role_assignments)
            elif role_counts:
                # Preserve an explicit role-range request as a total fleet
                # request as well, so a later fleet sync cannot fall back to
                # the previous two/four-UAV roster.
                requested_fleet_size = max(
                    int(requested_fleet_size or 0),
                    sum(int(count) for count in role_counts.values()),
                )
            starter = getattr(state, "mock_task_start", None)
            if getattr(adapter, "name", "") == "mock" and callable(starter) and task_id:
                payload, status = starter({
                    "scenario_id": task_id,
                    "parser_source": parser_source,
                    "policy": "llm",
                    "seed": infer_task_seed(message),
                    "max_rounds": 120,
                    "task_area": task_area,
                    "role_counts": role_counts,
                    "role_assignments": role_assignments,
                    "fleet_size": requested_fleet_size,
                }, sid=sid)
                if status != 200:
                    _emit_uav_agent_reply("COMMANDER", sid, payload.get("error", "Mock task could not be started."), intent="ERROR", message=display_message, ok=False)
                    return
                task = payload["task"]
                role_summary = ", ".join(f"{count} {role}" for role, count in sorted(task.get("role_counts", {}).items()))
                reply = (
                    f"Initialized {task['title']} in the existing Mock runtime. "
                    f"AI Staff Assistant assigned {len(task['roles'])} body-bound local agents ({role_summary}); "
                    f"layout seed {task['seed']}; they will select skills from local observations "
                    f"and exchange directed peer messages. Task parser: {parser_source}."
                )
                state.agent_contexts.append_history("COMMANDER", "user", message)
                state.agent_contexts.append_history("COMMANDER", "assistant", reply)
                _emit_uav_agent_reply("COMMANDER", sid, reply, intent="COMMAND", message=display_message, mission_id=task.get("mission_id", ""))
                state.push_log("info", reply, {"intent": "mock_task_start", "task_id": task_id})
                return
        except Exception:
            logger.exception("Natural-language Mock task dispatch failed")

    from brain.commander import handle_global_input
    from llm_client import get_client

    commander_id = "COMMANDER"

    def _stream_mark(payload: dict) -> None:
        if sid:
            try:
                emit("commander_stream", payload, to=sid)
            except Exception:
                pass

    try:
        inventory_reply = _build_skill_inventory_reply(message)
        if inventory_reply:
            result = {"type": "chat", "reply": inventory_reply, "assignments": []}
            state.agent_contexts.append_history(commander_id, "user", message)
            state.agent_contexts.append_history(commander_id, "assistant", inventory_reply)
        else:
            _stream_mark({"stage": "planning", "done": False})
            try:
                with state.agent_contexts.conversation_lock(commander_id):
                    history = state.agent_contexts.history(commander_id)
                    result = handle_global_input(
                        message,
                        history,
                        get_client(module="planner"),
                        _active_uav_states(),
                        force_mission=interaction_mode == "mission",
                        conversation_only=interaction_mode == "chat",
                        task_area=task_area,
                    )
            finally:
                # 权威回复沿原路径发布；拟制状态在此收尾（chat/BUSY/mission 各分支共用）。
                _stream_mark({"done": True})
            state.agent_contexts.append_history(commander_id, "user", message)
            commander_reply = result.get("reply") or result.get("operator_report") or result.get("summary") or "Mission distributed."
            state.agent_contexts.append_history(commander_id, "assistant", commander_reply)

        if result.get("type") == "chat":
            _emit_uav_agent_reply(
                commander_id,
                sid,
                result.get("reply", "AI Staff Assistant is ready."),
                intent="CHAT",
                message=display_message,
            )
            return

        assignments = result.get("assignments") or []
        active_mission = state.mission_progress.snapshot()
        if (
            (
                active_mission.get("mission_id")
                and active_mission.get("status") not in {"idle", "complete", "partial", "cancelled", "timeout"}
            )
            or state.executing_robot_snapshot()
        ):
            reply = "A global mission is already active. Stop the current mission before starting another one."
            _emit_uav_agent_reply(
                commander_id,
                sid,
                reply,
                intent="BUSY",
                message=display_message,
            )
            return

        mission_id = f"mission-{int(time.time() * 1000)}-{secrets.token_hex(3)}"
        state._ai_stop_event.clear()
        _set_operation_mode("ai", "global mission accepted")
        robot_ids = [item.get("robot_id") for item in assignments]
        scenario = result.get("scenario") or {}
        links = (
            state.agent_contexts.set_local_links([], mission_id)
            if scenario.get("type") == "pursuit"
            else state.agent_contexts.establish_links(robot_ids, mission_id)
        )
        emit("uav_comm_links", {"mission_id": mission_id, "links": links}, to=sid)

        commander_reply = result.get("operator_report") or result.get("summary") or "Mission distributed."
        _configure_mission_operating_bounds(result.get("task_area"), robot_ids)
        state.mission_progress.start(
            mission_id=mission_id,
            description=result.get("description") or display_message,
            strategy=result.get("summary") or "",
            assignments=assignments,
            metrics=result.get("metrics") or [],
            movement_budget_m=result.get("movement_budget_m", 15.0),
            termination_conditions=result.get("termination_conditions") or [],
            operator_report=commander_reply,
            max_world_steps=result.get("max_world_steps", 0),
            scenario=scenario,
        )
        _initialize_mission_scene(result.get("initialization") or [], mission_id, sid)
        state.mission_progress.set_status(mission_id, "assigned")
        _emit_commander_progress(sid)
        emit("system_status", _get_system_status())
        _emit_uav_agent_reply(
            commander_id,
            sid,
            commander_reply,
            intent="COMMAND",
            message=display_message,
            mission_id=mission_id,
        )
        state.push_log(
            "info",
            "任务开始: "
            + str(result.get("description") or display_message)
            + "\n终止条件: "
            + "; ".join(
                str(item.get("description") or "")
                for item in result.get("termination_conditions") or []
            )
            + "\n初始报告: "
            + commander_reply,
            {
                "intent": "mission_start",
                "mission_id": mission_id,
                "robot_ids": robot_ids,
                "termination_conditions": result.get("termination_conditions") or [],
            },
        )
        if scenario.get("type") == "pursuit":
            threading.Thread(
                target=_run_pursuit_mission,
                args=(assignments, scenario, sid, mission_id),
                daemon=True,
                name=f"pursuit-{mission_id}",
            ).start()
        else:
            for assignment in assignments:
                threading.Thread(
                    target=_run_uav_agent_assignment,
                    args=(assignment, sid, mission_id),
                    daemon=True,
                ).start()
    except Exception as exc:
        logger.exception("Commander input failed")
        _stream_mark({"done": True})
        _emit_uav_agent_reply(
            commander_id,
            sid,
            f"AI Staff Assistant failed to process the global task: {exc}",
            intent="ERROR",
            message=display_message,
        )

def _run_agent_loop(goal, sid):
    """
    启动自主 Agent 循环。观察→思考→行动→反思, 直到目标达成。
    """
    if state.is_executing:
        # 先检查是否是对 ask_user 的回答
        from skills.cognitive_skills import AskUser
        if AskUser._answer_event and not AskUser._answer_event.is_set():
            AskUser.receive_answer(goal)
            emit("ai_chat_reply", {
                "ok": True, "intent": "ANSWER",
                "reply": f"✅ 已收到你的回答: \"{goal[:80]}\"",
                "message": goal,
            }, to=sid)
            return

        # 任务执行中, 注入用户消息到 AgentLoop
        if state._current_agent_loop:
            state._current_agent_loop.inject_user_message(goal)
            emit("ai_chat_reply", {
                "ok": True, "intent": "INJECT",
                "reply": f"收到, 已将你的指令注入到当前任务: \"{goal[:50]}\"",
                "message": goal,
            }, to=sid)
        else:
            emit("ai_chat_reply", {
                "ok": True, "intent": "CHAT",
                "reply": "我正在执行另一个任务, 请等我完成。",
                "message": goal,
            }, to=sid)
        return

    state.is_executing = True
    state._ai_stop_event.clear()
    emit("system_status", _get_system_status())

    try:
        from brain.agent_loop import AgentLoop
        from llm_client import get_client

        client = get_client(module="planner")
        reg = state.robot_registries.get(state.current_robot)

        def on_thinking(iteration, output):
            thinking = output.get("thinking", "")
            decision = output.get("decision", "")
            progress = output.get("goal_progress", "")
            action = output.get("action", {})
            reflection = output.get("reflection")
            # 新事件：结构化思考链
            emit("ai_thought", {
                "iteration": iteration,
                "thinking": thinking,
                "decision": decision,
                "reflection": reflection,
                "progress": progress,
                "skill": action.get("skill", ""),
                "parameters": action.get("parameters", {}),
            })
            emit("ai_thinking", {
                "phase": "thinking",
                "detail": f"[第{iteration}轮] {thinking}",
                "decision": decision,
            })
            # 把思考过程推送到聊天
            emit("ai_chat_reply", {
                "ok": True, "intent": "THINKING",
                "reply": f"💭 {thinking}" + (f"\n📊 {progress}" if progress else ""),
                "message": goal,
            }, to=sid)
            state.push_log("info", f"🧠 第{iteration}轮: {thinking}")

        def on_action(iteration, skill, params, result):
            status = "✅" if result.success else "❌"
            msg = f"{status} {skill}"
            if not result.success:
                msg += f" - {result.error_msg}"
            state.push_log("success" if result.success else "error", f"  {msg} ({result.cost_time:.1f}s)")
            emit("world_state", state.get_world_snapshot())

        def on_complete(success, summary):
            emit("ai_thinking", {"phase": "idle", "detail": ""})
            status = "✅ 目标达成" if success else "⚠️ 任务结束"
            state.push_log("success" if success else "warn", f"{status}: {summary[:80]}")
            emit("ai_chat_reply", {
                "ok": True, "intent": "RESULT",
                "reply": f"{status}\n{summary}",
                "message": goal,
            }, to=sid)

        loop = AgentLoop(
            goal=goal,
            llm_client=client,
            runtime=state.runtime,
            world_model=state.world_model,
            skill_registry=reg,
            max_iterations=50,
            on_thinking=on_thinking,
            on_action=on_action,
            on_complete=on_complete,
            on_stream=lambda token: emit("ai_stream", {"token": token, "done": False}),
            stop_event=state._ai_stop_event,
            experience_store=getattr(state, "experience_store", None),
            experience_memory=getattr(state, "swarm_experience_memory", None),
            agent_id=robot_id,
            agent_role=infer_role(task=goal),
            mission_id=state.mission_progress.mission_id() or None,
        )
        # 注入被动感知引擎引用
        try:
            from skills.perception_skills import _get_passive_perception
            loop._passive_engine = _get_passive_perception()
        except Exception:
            loop._passive_engine = None
        loop.run()
        emit("ai_stream", {"token": "", "done": True})

        # 推送执行报告
        summary = loop.get_summary()
        emit("ai_execution_report", {
            "ok": summary["failed"] == 0 and summary["total_actions"] > 0,
            "task": goal,
            "completed_steps": summary["successful"],
            "total_steps": summary["total_actions"],
            "replans": 0,
            "cost_time": sum(h.get("cost_time", 0) for h in summary["history"]),
            "step_results": [
                {"skill": h["skill"], "robot": "UAV_1", "success": h["success"],
                 "cost_time": h.get("cost_time", 0), "error": h.get("error")}
                for h in summary["history"]
            ],
            "agent_iterations": summary["iterations"],
        })
        emit("world_state", state.get_world_snapshot())
        emit("skill_catalog", _get_skill_catalog())

    except Exception as e:
        logger.exception("AgentLoop 异常")
        state.push_log("error", f"Agent 异常: {e}")
    finally:
        state.is_executing = False
        emit("system_status", _get_system_status())


def _log_sead_event(kind: str, text: str, **extra) -> None:
    """Fail-safe sink for SEAD blackboard events from the generic executor.

    指标采集需要每次真实重规划落一条 ``kind="replan"`` 事件；但执行器本身与仿真/
    适配器解耦（mock/gazebo/airsim 没有黑板，AFSIM 之外也没有 mission）。因此这里
    本地导入 adapter_manager（避免模块级循环导入），任何取不到黑板/字段异常都静默
    跳过——仪器化绝不允许把异常抛进无人机执行流程。
    """
    try:
        from adapters.adapter_manager import get_primary_adapter

        adapter = get_primary_adapter()
        mission = getattr(adapter, "mission", None)
        if mission is None:
            return
        mission._log(kind, text, **extra)
    except Exception:
        return


def _record_sead_replan_llm(robot_id: str, *, ok: bool) -> None:
    """Fail-safe sink: record whether a failed-step replan was produced by the LLM.

    Only the AFSIM/SEAD adapter has a blackboard summary; other adapters skip silently.
    """
    try:
        from adapters.adapter_manager import get_primary_adapter

        mission = getattr(get_primary_adapter(), "mission", None)
        if mission is not None:
            mission.record_replan_llm(robot_id, ok=ok)
    except Exception:
        return


def _execute_plan_from_chat(task, steps, sid, robot_id=None, reply_to="Operator"):
    """Execute one UAV agent's physical plan without blocking other UAVs."""
    robot_id = normalize_robot_id(robot_id or state.current_robot)
    if robot_id == "COMMANDER":
        reply = "AI Staff Assistant has no physical control authority; assign the task to a UAV agent."
        _emit_execution_reply(robot_id, sid, reply, "DENIED", task, reply_to)
        return {"success": False, "moved_distance_m": 0.0, "summary": reply}
    mission_snapshot = state.mission_progress.snapshot()
    mission_agents = mission_snapshot.get("agents") or {}
    # MissionProgressTracker snapshots expose agents as a list; tolerate a dict too.
    mission_agent = (
        mission_agents.get(robot_id, {})
        if isinstance(mission_agents, dict)
        else next((item for item in mission_agents if isinstance(item, dict)
                   and item.get("robot_id") == robot_id), {})
    )
    agent_role = str(mission_agent.get("role") or "agent")
    steps = [
        {**step, "robot": robot_id, "role": agent_role}
        for step in (steps or [])
        if isinstance(step, dict)
    ]
    reserved, busy = state.try_begin_robot_executions([robot_id])
    if not reserved:
        reply = f"{robot_id} 正在执行另一项任务，请稍后重试。"
        _emit_execution_reply(robot_id, sid, reply, "BUSY", task, reply_to)
        return {"success": False, "moved_distance_m": 0.0, "summary": reply}

    agent_runtime = UAVAgentRuntime(state.runtime, robot_id, role=agent_role)
    emit("system_status", _get_system_status())

    try:
        import time as _time
        MAX_REPLANS = 3
        replan_count = 0
        all_step_results = []
        final_success = False
        bt_self_healed = False
        mission_ended_cleanly = False
        def _movement_distance(results):
            total_distance = 0.0
            for executed_step, step_result in results:
                if executed_step.get("skill") not in {"fly_to", "fly_relative"}:
                    continue
                parameters = dict(executed_step.get("parameters") or {})
                commanded_distance = parameters.get("movement_segment_m")
                if commanded_distance is not None:
                    try:
                        if bool(getattr(step_result, "success", False)):
                            total_distance += max(0.0, float(commanded_distance))
                    except (TypeError, ValueError):
                        pass
                    continue
                output = dict(getattr(step_result, "output", {}) or {})
                distance = output.get("distance_traveled", output.get("distance", 0.0))
                try:
                    total_distance += max(0.0, float(distance or 0.0))
                except (TypeError, ValueError):
                    pass
            return total_distance


        while replan_count <= MAX_REPLANS:
            state.push_log("info", f"🚀 执行 {len(steps)} 步" + (f" (重规划第{replan_count}次)" if replan_count > 0 else ""))
            total = len(steps)
            completed = 0
            failed_step = None
            failed_error = None

            for i, step_data in enumerate(steps):
                if state._ai_stop_event.is_set():
                    break

                skill_name = step_data.get("skill", "?")
                step_num = step_data.get("step", i + 1)
                emit("ai_thinking", {
                    "phase": "executing",
                    "detail": f"执行步骤 {step_num}/{total}: {skill_name}",
                    "current_step": step_num,
                    "total_steps": total,
                    "skill": skill_name,
                })

                result = agent_runtime.dispatch_skill(step_data)
                all_step_results.append((step_data, result))

                robot_id = step_data.get("robot", state.current_robot)
                robot_reg = state.robot_registries.get(robot_id)
                if robot_reg:
                    robot_reg.update_execution_status(skill_name, result.success)

                if result.success:
                    completed += 1
                    state.push_log("success", f"✅ 步骤 {step_num}: {skill_name} ({result.cost_time:.1f}s)")
                else:
                    from adapters.adapter_manager import get_adapter
                    sead_mission = getattr(get_adapter(), "mission", None)
                    active_mid = mission_snapshot.get("mission_id")
                    err_text = str(result.error_msg or "")
                    mission_ended = (
                        state._ai_stop_event.is_set()
                        or (sead_mission is not None and sead_mission.cancelled())
                        or (bool(active_mid) and not _mission_is_active(active_mid))
                        or ("任务已完成" in err_text)
                    )
                    if mission_ended:
                        mission_ended_cleanly = True
                        state.push_log("info", f"步骤 {step_num}: {skill_name} 随任务结束退出（{err_text}）")
                        break
                    is_bt_self_healing = False
                    if sead_mission is not None:
                        from scenarios.registry import get_scenario_pack
                        tactical_pack = get_scenario_pack(getattr(sead_mission, "scenario_id", None))
                        is_bt_self_healing = str(skill_name or "") in tactical_pack.bt_self_healing_skills
                    failed_step = step_data
                    failed_error = result.error_msg
                    if is_bt_self_healing:
                        bt_self_healed = True
                        state.push_log("warning", f"⚠️ [战况] 步骤 {step_num}: {skill_name} - {err_text}（已交行为树/黑板接管）")
                    else:
                        state.push_log("error", f"❌ 步骤 {step_num}: {skill_name} - {result.error_msg}")
                    break

            if completed == total:
                final_success = True
                break
            if state._ai_stop_event.is_set():
                break

            # 重规划
            if failed_step and replan_count < MAX_REPLANS:
                from adapters.adapter_manager import get_adapter
                sead_mission = getattr(get_adapter(), "mission", None)
                tactical_pack = None
                if sead_mission is not None:
                    from scenarios.registry import get_scenario_pack
                    tactical_pack = get_scenario_pack(getattr(sead_mission, "scenario_id", None))
                    failed_name = str(failed_step.get("skill") or "")
                    if (
                        sead_mission.cancelled()
                        or sead_mission.is_recalled(robot_id)
                        or failed_name in tactical_pack.bt_self_healing_skills
                    ):
                        state.push_log(
                            "info",
                            f"{robot_id} 步骤 {failed_name} 由行为树/黑板循环接管自愈，跳过通用 LLM 重规划",
                        )
                        break

                replan_count += 1
                state.push_log("info", f"🔄 重规划 (第{replan_count}次)...")
                emit("ai_thinking", {"phase": "replanning", "detail": f"{failed_step.get('skill','?')} 失败, 重新规划..."})
                # 事件流水记一条 replan（指标：每机重规划次数 + 失败步骤归因）。
                _log_sead_event(
                    "replan",
                    f"{robot_id} 第 {replan_count}/{MAX_REPLANS} 次重规划："
                    f"{failed_step.get('skill', '?')} 失败（{failed_error or '未知原因'}）",
                    robot=robot_id, attempt=replan_count, reason="step_failed",
                    failed_step=failed_step.get("skill"), error=failed_error,
                )

                from brain.chat_mode import unified_chat
                from llm_client import get_client
                client = get_client(module="planner")

                world_state = state.world_model.get_world_state()
                history_str = "\n".join(f"  - {sd.get('skill','?')}: {'成功' if r.success else f'失败({r.error_msg})'}" for sd, r in all_step_results)
                if tactical_pack is not None:
                    from sead import doctrine
                    from sead.runtime import _peer_summary
                    unit = tactical_pack.coordinate_unit
                    w_lines = [
                        _format_tactical_state_line(rid, rd, unit=unit)
                        for rid, rd in sorted(world_state.get("robots", {}).items())
                    ]
                    role_key = doctrine.ROSTER.get(robot_id, {}).get("kind", agent_role)
                    allowed_names = tactical_pack.allowed_skills_for(role_key)
                    replan_msg = tactical_pack.build_replan_user_prompt(
                        task=task,
                        state_summary="\n".join(w_lines),
                        peer_summary=_peer_summary(None, robot_id),
                        history_str=history_str,
                        failed_skill=str(failed_step.get("skill") or "?"),
                        failed_error=str(failed_error or "执行失败"),
                    )
                    world_state_for_chat = ""
                else:
                    role_key = agent_role
                    allowed_names = None
                    w_lines = [f"{rid}: pos={rd.get('position')}, battery={rd.get('battery')}%, status={rd.get('status')}" for rid, rd in world_state.get("robots", {}).items()]
                    replan_msg = f"刚才执行任务\"{task}\"时, 出了问题:\n{history_str}\n\n请根据当前状态重新规划。已成功的步骤不需要重复。"
                    world_state_for_chat = "\n".join(w_lines)

                skill_table = ""
                reg = state.robot_registries.get(robot_id)
                if reg:
                    try:
                        from skills.skill_loader import build_skill_summary
                        skill_table = build_skill_summary(
                            reg.get_skill_catalog(),
                            max_desc_chars=0 if tactical_pack is not None else 30,
                            allowed_names=allowed_names,
                            include_soft=tactical_pack is None,
                        )
                    except Exception:
                        pass

                mission_id = state.mission_progress.mission_id()
                if reply_to == "COMMANDER" and mission_id:
                    state.mission_progress.record_decision(mission_id, robot_id)
                    _emit_commander_progress(sid)

                logger.info(
                    f"[重规划LLM] {robot_id} 第 {replan_count}/{MAX_REPLANS} 次——"
                    f"触发步骤 {failed_step.get('skill', '?')} 失败：{failed_error}\n"
                    f"[重规划LLM][输入] {replan_msg}"
                )
                replan_result = unified_chat(
                    user_input=replan_msg,
                    chat_history=[],
                    llm_client=client,
                    skill_table=skill_table,
                    world_state_str=world_state_for_chat,
                    robot_id=robot_id,
                    plan_only=True,
                    scenario_pack=tactical_pack,
                    robot_role=role_key,
                    replan=True,
                    max_tokens=400,
                )

                if replan_result["type"] == "plan" and replan_result["plan"]:
                    steps = replan_result["plan"]
                    # 重规划输出同样必须过计划校验（2026-12-08 补严）："LLM 输出一律过校验"
                    # 从此无例外——非法技能/目标在此剔除；剔除后为空按失败处理，不留
                    # 未校验步骤进入执行。
                    try:
                        from sead.runtime import validate_plan
                        if sead_mission is not None:
                            steps = validate_plan(
                                robot_id, steps, sead_mission, allow_standoff_hold=True
                            ) or []
                            if not steps:
                                state.push_log("warn", f"重规划步骤未通过计划校验（{robot_id}），按失败处理")
                                _record_sead_replan_llm(robot_id, ok=False)
                                break
                    except Exception:
                        state.push_log("warn", f"重规划校验异常（{robot_id}），按失败处理（fail-closed）")
                        _record_sead_replan_llm(robot_id, ok=False)
                        break
                    # LLM 成功产出并通过校验；若 unified_chat 返回的是本地单动作兜底，则不算 LLM 成功。
                    _record_sead_replan_llm(
                        robot_id, ok=not bool(replan_result.get("fallback"))
                    )
                    if reply_to == "COMMANDER" and mission_id:
                        current = world_state.get("robots", {}).get(robot_id, {}).get("position", [0, 0, -5])
                        movement_budget = state.mission_progress.movement_budget(mission_id)
                        remaining_budget = max(
                            0.0, movement_budget - _movement_distance(all_step_results)
                        )
                        if remaining_budget > 0.05:
                            steps, planned_distance = balance_movement_plan(
                                steps, current, remaining_budget
                            )
                        else:
                            steps = [step for step in steps if step.get("skill") not in {"fly_to", "fly_relative"}]
                            planned_distance = 0.0
                        state.mission_progress.record_plan(mission_id, robot_id, planned_distance)
                    state.push_log("info", f"📋 重规划: {len(steps)} 步 | {replan_result['text'][:60]}")
                    logger.info(
                        f"[重规划LLM][输出] {robot_id} 第 {replan_count} 次——"
                        f"{replan_result['text']}\n[重规划LLM][校验后计划] "
                        + "; ".join(f"{s.get('step')}. {s.get('skill')} {s.get('parameters', {})}" for s in steps)
                    )
                    emit("ai_plan_result", {"ok": True, "task": task, "reasoning": f"[重规划] {replan_result['text']}", "steps": steps})
                else:
                    logger.info(f"[重规划LLM][输出] {robot_id} 第 {replan_count} 次——未产生计划：{replan_result['text'][:80]}")
                    state.push_log("warn", f"重规划未产生计划: {replan_result['text'][:60]}")
                    _record_sead_replan_llm(robot_id, ok=False)
                    break
            else:
                if replan_count >= MAX_REPLANS:
                    state.push_log("error", f"已达最大重规划次数 ({MAX_REPLANS})")
                break

        emit("ai_thinking", {"phase": "idle", "detail": ""})

        total_completed = sum(1 for _, r in all_step_results if r.success)
        replan_note = f" (重规划{replan_count}次)" if replan_count > 0 else ""
        if final_success:
            state.push_log("success", f"✅ 成功 | 完成 {total_completed}/{len(all_step_results)} 步{replan_note}")
        elif mission_ended_cleanly:
            state.push_log("info", f"任务结束退出 | 完成 {total_completed}/{len(all_step_results)} 步{replan_note}")
        elif bt_self_healed:
            state.push_log("warning", f"⚠️ [战况] 阶段未击毁/已交黑板接管 | 完成 {total_completed}/{len(all_step_results)} 步{replan_note}")
        else:
            state.push_log("error", f"❌ 失败 | 完成 {total_completed}/{len(all_step_results)} 步{replan_note}")

        emit("ai_execution_report", {
            "ok": final_success, "task": task,
            "completed_steps": total_completed, "total_steps": len(all_step_results),
            "replans": replan_count,
            "cost_time": sum(r.cost_time for _, r in all_step_results),
            "step_results": [{"skill": sd.get("skill", "?"), "robot": sd.get("robot", robot_id), "success": r.success, "cost_time": r.cost_time, "error": r.error_msg if hasattr(r, "error_msg") else None} for sd, r in all_step_results],
        })

        # 把执行结果也推送到对话
        result_msg = f"{'任务完成' if final_success else '任务未完成'}: {total_completed}/{len(all_step_results)} 步成功{replan_note}"
        _emit_execution_reply(robot_id, sid, result_msg, "RESULT", task, reply_to)
        emit("world_state", state.get_world_snapshot())
        emit("skill_catalog", _get_skill_catalog())
        moved_distance = _movement_distance(all_step_results)
        return {
            "success": final_success,
            "moved_distance_m": round(moved_distance, 2),
            # 每机重规划次数（sead.runtime 汇总进 agent_ctx / uavs.csv）。
            "replans": replan_count,
            "summary": (
                f"{robot_id} executed its assigned motion and observation plan; "
                f"actual travel {moved_distance:.1f} m."
            ),
        }

    except Exception as e:
        logger.exception("对话任务执行异常")
        state.push_log("error", f"{robot_id} 执行异常: {e}")
        _emit_execution_reply(robot_id, sid, f"任务执行异常: {e}", "ERROR", task, reply_to)
        return {
            "success": False,
            "moved_distance_m": 0.0,
            "summary": f"{robot_id} execution error: {e}",
        }
    finally:
        final_agent_status = "cancelled" if state._ai_stop_event.is_set() else "idle"
        state.agent_contexts.update_task(robot_id, task, final_agent_status)
        state.end_robot_execution(robot_id)
        emit("system_status", _get_system_status())
def _stop_all_adapter_motion(robot_ids) -> list[str]:
    """Interrupt scripted motion and brake every UAV in the active task."""
    from adapters.adapter_manager import get_all_adapters, get_primary_adapter

    adapters = []
    seen = set()
    for adapter in get_all_adapters():
        if adapter is None or id(adapter) in seen:
            continue
        seen.add(id(adapter))
        adapters.append(adapter)

    stopped = []
    for adapter in adapters:
        request_stop = getattr(adapter, "request_stop", None)
        if callable(request_stop):
            try:
                request_stop()
            except Exception:
                logger.exception("Adapter motion interrupt failed")

    primary = get_primary_adapter()
    stop_for = getattr(primary, "stop_velocity_for", None) if primary else None
    if callable(stop_for):
        for robot_id in robot_ids:
            try:
                result = stop_for(robot_id)
                if getattr(result, "success", False):
                    stopped.append(str(robot_id))
            except Exception:
                logger.exception("Per-UAV braking failed: robot=%s", robot_id)

    for adapter in adapters:
        if adapter is primary and callable(stop_for):
            continue
        stop_velocity = getattr(adapter, "stop_velocity", None)
        if callable(stop_velocity):
            try:
                stop_velocity()
            except Exception:
                logger.exception("Adapter velocity stop failed")
    return sorted(set(stopped))


def _stop_current_task(reason="Operator stopped the current task.") -> dict:
    """Cancel the active task and stop every UAV without changing control mode."""
    plan_was_executing = bool(state.is_executing)
    had_agent_loop = state._current_agent_loop is not None
    mission = state.mission_progress.snapshot()
    mission_id = str(mission.get("mission_id") or "")
    mission_active = bool(mission_id) and mission.get("status") not in {
        "idle", "complete", "partial", "cancelled", "timeout",
    }
    mission_robot_ids = [
        str(agent.get("robot_id"))
        for agent in mission.get("agents") or []
        if agent.get("robot_id")
    ]
    executing_robot_ids = state.executing_robot_snapshot()
    robot_ids = sorted(set(mission_robot_ids + executing_robot_ids))
    if not robot_ids and (plan_was_executing or had_agent_loop):
        robot_ids = [state.current_robot]

    state._ai_stop_event.set()
    from adapters.adapter_manager import get_adapter
    sead_mission = getattr(get_adapter(), "mission", None)
    if sead_mission is not None and callable(getattr(sead_mission, "cancel_mission", None)):
        sead_mission.cancel_mission()
    stopped_robot_ids = _stop_all_adapter_motion(robot_ids)
    _clear_mission_operating_bounds()
    state.is_executing = False
    state._current_agent_loop = None

    if mission_active:
        state.mission_progress.cancel(mission_id, reason, cancelled_by="operator")
        for robot_id in mission_robot_ids:
            task = next(
                (
                    str(agent.get("task") or "")
                    for agent in mission.get("agents") or []
                    if str(agent.get("robot_id")) == robot_id
                ),
                "",
            )
            state.agent_contexts.update_task(robot_id, task, "cancelled")
        state.agent_contexts.update_task("COMMANDER", mission.get("description", ""), "cancelled")
        state.agent_contexts.establish_links([], mission_id)
        emit("uav_comm_links", {"mission_id": mission_id, "links": []})
        _emit_commander_progress(None)

    emit("ai_thinking", {"phase": "idle", "detail": ""})
    emit("ai_stream", {"token": "", "done": True})
    emit("world_state", state.get_world_snapshot())
    emit("system_status", _get_system_status())

    stopped = mission_active or bool(executing_robot_ids) or plan_was_executing or had_agent_loop
    message = (
        f"Current task stopped by the operator; {len(robot_ids)} UAV(s) were commanded to hold position."
        if stopped
        else "There is no active task to stop."
    )
    state.push_log(
        "warn" if stopped else "info",
        message,
        {
            "intent": "global_task_stop",
            "mission_id": mission_id,
            "robot_ids": robot_ids,
            "braked_robot_ids": stopped_robot_ids,
        },
    )
    return {
        "ok": True,
        "stopped": stopped,
        "mission_id": mission_id,
        "status": "cancelled" if mission_active else "idle",
        "robot_ids": robot_ids,
        "braked_robot_ids": stopped_robot_ids,
        "message": message,
    }


# ── 以下为 handler 内嵌函数提升（server.py L3537-3553, L3815-3869, L3952-4096）──

def send_initial_state(sid):
    """连接建立后向该客户端补发全量初始状态（旧版 on_connect._send_initial_state）。"""
    # Send initial events after the namespace connection is acknowledged.
    # Some Socket.IO clients reject event packets that arrive before the
    # connect ACK; browser clients are permissive, but the verifier uses
    # python-socketio and should exercise the same public endpoint reliably.
    time.sleep(0.05)
    emit("system_status", _get_system_status(), to=sid)
    emit("world_state", state.get_world_snapshot(), to=sid)
    emit("uav_comm_links", {"mission_id": "", "links": state.agent_contexts.links()}, to=sid)
    emit("uav_agent_snapshot", state.agent_contexts.snapshot(), to=sid)
    _emit_commander_progress(sid)
    if state.robot_registries:
        emit("skill_catalog", _get_skill_catalog(), to=sid)
    with state._log_lock:
        recent_logs = list(state.log_buffer[-50:])
    for entry in recent_logs:
        emit("log", entry, to=sid)


def run_manual_skill(skill_name, robot_id, parameters, execution_robot_ids):
    """后台线程：执行单个手动技能（旧版 on_execute_skill._run）。"""
    state.push_log(
        "info",
        f"▶ 执行: [{', '.join(execution_robot_ids)}] {skill_name}",
        {"skill": skill_name, "robot": robot_id, "robots": execution_robot_ids},
    )

    try:
        result = state.runtime.dispatch_skill({
            "step": 1,
            "skill": skill_name,
            "robot": robot_id,
            "parameters": parameters,
        })

        ok = result.success
        level = "success" if ok else "error"
        state.push_log(level, f"{'✅' if ok else '❌'} {skill_name} → {'成功' if ok else '失败: ' + result.error_msg}",
                       {"skill": skill_name, "robot": robot_id, "output": result.output})

        _record_manual_skill_experience(
            skill_name=skill_name,
            robot_ids=execution_robot_ids,
            parameters=parameters,
            result=result,
        )
        # 回写该机器人的技能执行状态（per-robot 隔离）
        robot_reg = state.robot_registries.get(robot_id)
        if robot_reg:
            robot_reg.update_execution_status(skill_name, ok)

        result_payload = {
            "ok": ok,
            "skill": skill_name,
            "robot": robot_id,
            "robots": execution_robot_ids,
            "output": result.output,
            "error": result.error_msg,
            "cost_time": result.cost_time,
            "logs": result.logs,
        }
        emit("skill_result", result_payload)

        # 推送更新后的世界状态
        emit("world_state", state.get_world_snapshot())
        emit("skill_catalog", _get_skill_catalog())

    except Exception as e:
        logger.exception("技能执行异常")
        state.push_log("error", f"技能执行异常: {e}")
        emit("skill_result", {"ok": False, "error": str(e), "skill": skill_name, "robot": robot_id})
    finally:
        state.end_robot_executions(execution_robot_ids)
        emit("system_status", _get_system_status())


def run_ai_task(task):
    """后台线程：AI 模式 AgentLoop 自主任务（旧版 on_ai_task._run_ai）。"""
    from app.services.chat_service import _generate_patrol_report

    state.is_executing = True
    emit("system_status", _get_system_status())
    state.push_log("info", f"🤖 AI 任务: {task}")

    try:
        # ai_task 是明确的任务执行入口，直接启动自主 Agent 循环
        # 对话/查询类请求走 ai_chat 入口；ai_task 始终执行 AgentLoop
        from llm_client import get_client
        client = get_client(module="planner")

        # 使用 AgentLoop 自主执行任务
        emit("ai_thinking", {"phase": "planning", "detail": "正在启动自主 Agent..."})
        state.push_log("info", "🧠 启动 Agent 自主循环...")

        from brain.agent_loop import AgentLoop
        reg = state.robot_registries.get(state.current_robot)

        def on_thinking(iteration, output):
            if output is None:
                output = {}
            thinking = output.get("thinking", "")
            decision = output.get("decision", "")
            action = output.get("action", {})
            progress = output.get("goal_progress", "")
            reflection = output.get("reflection")
            # 新事件：结构化思考链，前端展示每轮卡片
            emit("ai_thought", {
                "iteration": iteration,
                "thinking": thinking,
                "decision": decision,
                "reflection": reflection,
                "progress": progress,
                "skill": action.get("skill", ""),
                "parameters": action.get("parameters", {}),
            })
            emit("ai_thinking", {
                "phase": "thinking",
                "detail": f"[第{iteration}轮] {thinking}",
                "iteration": iteration,
                "decision": decision,
                "action": action,
                "progress": progress,
            })
            state.push_log("info", f"🧠 第{iteration}轮: {thinking}")

            # 同时把 thinking 作为清洁文本推到 stream (而不是原始 JSON token)
            emit("ai_stream", {"token": "", "done": True})  # 清空上一轮
            clean_text = f"[第{iteration}轮] {thinking}"
            if progress:
                clean_text += f"\n进度: {progress}"
            emit("ai_stream", {"token": clean_text, "done": False})

        def on_action(iteration, skill, params, result):
            status = "✅" if result.success else "❌"
            state.push_log(
                "success" if result.success else "error",
                f"  {status} {skill} ({result.cost_time:.1f}s)" + (f" - {result.error_msg}" if not result.success else ""),
            )
            emit("world_state", state.get_world_snapshot())

        final_result = {"success": False, "summary": ""}

        def on_complete(success, summary):
            final_result["success"] = success
            final_result["summary"] = summary
            emit("ai_thinking", {"phase": "idle", "detail": ""})
            # 把完成报告发到聊天框
            status_icon = "✅" if success else "❌"
            emit("ai_chat_reply", {
                "ok": True,
                "reply": f"{status_icon} 任务{'完成' if success else '未完成'}\n\n{summary}",
                "intent": "task_report",
            })

        # LLM streaming 回调 — 禁用原始 token 推送, thinking 内容由 on_thinking 以清洁文本推送
        def _on_stream(token):
            pass  # 不再推送碎片 JSON token

        loop = AgentLoop(
            goal=task,
            llm_client=client,
            runtime=state.runtime,
            world_model=state.world_model,
            skill_registry=reg,
            max_iterations=50,
            on_thinking=on_thinking,
            on_action=on_action,
            on_complete=on_complete,
            on_stream=_on_stream,
            stop_event=state._ai_stop_event,
            experience_store=getattr(state, "experience_store", None),
            experience_memory=getattr(state, "swarm_experience_memory", None),
            agent_id=state.current_robot,
            agent_role=infer_role(task=task),
            mission_id=state.mission_progress.mission_id() or None,
        )
        # 注入被动感知引擎引用
        try:
            from skills.perception_skills import _get_passive_perception
            loop._passive_engine = _get_passive_perception()
        except Exception:
            loop._passive_engine = None
        state._current_agent_loop = loop
        loop.run()
        state._current_agent_loop = None
        # 通知 streaming 结束
        emit("ai_stream", {"token": "", "done": True})

        # 推送执行报告
        summary = loop.get_summary()
        ok = final_result["success"]
        status_str = "✅ 目标达成" if ok else "❌ 任务未完成"
        state.push_log("success" if ok else "error",
            f"{status_str} | {summary['successful']}/{summary['total_actions']} 步成功 | {summary['iterations']} 轮思考")

        emit("ai_execution_report", {
            "ok": ok,
            "task": task,
            "completed_steps": summary["successful"],
            "total_steps": summary["total_actions"],
            "replans": 0,
            "cost_time": sum(h.get("cost_time", 0) for h in summary["history"]),
            "step_results": [
                {"skill": h["skill"], "robot": "UAV_1", "success": h["success"],
                 "cost_time": h.get("cost_time", 0), "error": h.get("error")}
                for h in summary["history"]
            ],
            "agent_iterations": summary["iterations"],
        })

        # 生成 HTML 巡检报告
        try:
            _generate_patrol_report(task, summary, final_result, ok)
        except Exception as rpt_e:
            logger.warning(f"报告生成失败: {rpt_e}")

    except Exception as e:
        logger.exception("AI 任务执行异常")
        state.push_log("error", f"AI 任务异常: {e}")
        emit("ai_plan_result", {"ok": False, "error": str(e)})
    finally:
        state.is_executing = False
        emit("system_status", _get_system_status())
