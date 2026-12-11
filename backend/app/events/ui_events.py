"""UI 客户端 Socket.IO 事件（server.py L3532-6319 的 UI 面事件平移）。

flask-socketio → python-socketio(asgi) 的签名差异：
  - handler 首参显式拿到 ``sid``（旧版用 flask ``request.sid``）；
  - 旧版裸 ``emit(...)``（回当前客户端）→ ``await sio.emit(..., room=sid)``；
  - 旧版广播 ``socketio.emit(...)``（线程上下文）→ compat ``emit(...)``；
  - 含阻塞 RPC 的 handler 丢进 ``asyncio.to_thread``，避免卡事件循环。
"""

from __future__ import annotations

import asyncio
import logging
import os

logger = logging.getLogger(__name__)

from app.sio import sio
from app.state import state, _adapter_connected
from app.compat.emit import emit
from app.compat.tasks import spawn_thread
from app.services.catalog import (
    _build_skill_inventory_reply,
    _get_skill_catalog,
    _get_system_status,
)
from app.services.mode import _set_operation_mode
from app.services.registries import _build_robot_registry
from app.services.telemetry import _sync_airsim_fleet_to_world
from app.services.fleet import _vehicle_sort_key
from app.services.task_runner import (
    _emit_uav_agent_message,
    _emit_uav_agent_reply,
    _execution_robot_ids,
    _stop_current_task,
    run_ai_task,
    run_manual_skill,
    send_initial_state,
)
from app.services.chat_service import uav_agent_reply


@sio.on("connect")
async def on_connect(sid, environ):
    logger.info("客户端连接: %s", sid)
    spawn_thread("initial-state", send_initial_state, sid)
    if os.getenv("SIM_ADAPTER", "mock").strip().lower() == "afsim":
        # DEAD 主路径：首个客户端连接后启动一次任务前待命驻留（桥接管会清场景航路）。
        from app.services.task_runner import start_sead_idle_hold
        spawn_thread("sead-idle-hold-start", start_sead_idle_hold)
        # 新页面/重连后恢复权威确认状态，历史 PENDING 文书不能重新变成可操作按钮。
        from sead.runtime import plan_confirmation_snapshot
        from app.services.task_runner import _sead_hooks
        await sio.emit("plan_confirmation_state", plan_confirmation_snapshot(_sead_hooks()), room=sid)


@sio.on("disconnect")
async def on_disconnect(sid):
    logger.info("客户端断开: %s", sid)
    with state._device_lock:
        stale = [device_id for device_id, linked_sid in state.device_sids.items() if linked_sid == sid]
        for device_id in stale:
            state.device_sids.pop(device_id, None)


@sio.on("set_mode")
async def on_set_mode(sid, data=None):
    """Keep the mode change ordered with the following Socket.IO task event."""
    result = _set_operation_mode(str((data or {}).get("mode", "manual")))
    await sio.emit("mode_changed", result, room=sid)


@sio.on("execute_skill")
async def on_execute_skill(sid, data=None):
    """
    手动模式：执行单个技能。
    data: {
        "robot_id": "UAV_1",
        "skill_name": "takeoff",
        "parameters": {"altitude": 5.0}
    }
    """
    if not state.initialized:
        await sio.emit("skill_result", {"ok": False, "error": "系统未初始化"}, room=sid)
        return

    if state.mode != "manual":
        await sio.emit("skill_result", {"ok": False, "error": "当前不是手动模式"}, room=sid)
        return

    if state.is_executing:
        await sio.emit("skill_result", {"ok": False, "error": "自主任务正在执行，请稍候"}, room=sid)
        return

    data = data or {}
    robot_id = data.get("robot_id", state.current_robot)
    skill_name = data.get("skill_name", "")
    parameters = dict(data.get("parameters", {}) or {})

    if not skill_name:
        await sio.emit("skill_result", {"ok": False, "error": "skill_name 不能为空"}, room=sid)
        return

    execution_robot_ids = _execution_robot_ids(robot_id, skill_name, parameters)
    available_robots = (
        state.world_model.get_world_state().get("robots", {})
        if state.world_model
        else {}
    )
    missing_robots = [
        reserved_robot
        for reserved_robot in execution_robot_ids
        if reserved_robot not in available_robots
    ]
    if missing_robots:
        await sio.emit("skill_result", {
            "ok": False,
            "error": f"未注册的无人机: {', '.join(missing_robots)}",
            "robot": robot_id,
            "robots": execution_robot_ids,
            "skill": skill_name,
            "code": "ROBOT_NOT_FOUND",
        }, room=sid)
        return

    reserved, busy_robots = state.try_begin_robot_executions(execution_robot_ids)
    if not reserved:
        await sio.emit("skill_result", {
            "ok": False,
            "error": f"{', '.join(busy_robots)} 正在执行技能，请等待完成",
            "robot": robot_id,
            "robots": execution_robot_ids,
            "skill": skill_name,
            "code": "ROBOT_BUSY",
        }, room=sid)
        return

    if skill_name in _SWARM_SKILL_NAMES:
        parameters["robot_ids"] = execution_robot_ids
    emit("system_status", _get_system_status())

    # 在后台线程执行，避免阻塞 Socket.IO 事件循环
    try:
        spawn_thread(
            f"skill-{skill_name}-{robot_id}",
            run_manual_skill,
            skill_name, robot_id, parameters, execution_robot_ids,
        )
    except Exception:
        state.end_robot_executions(execution_robot_ids)
        emit("system_status", _get_system_status())
        raise


@sio.on("select_robot")
async def on_select_robot(sid, data=None):
    """切换当前选中机器人。"""
    robot_id = (data or {}).get("robot_id", "UAV_1")
    state.current_robot = robot_id
    await sio.emit("system_status", _get_system_status(), room=sid)


@sio.on("ai_task")
async def on_ai_task(sid, data=None):
    """
    AI 模式：提交自然语言任务，让 LLM 规划并执行。
    data: {"task": "搜索北部区域，发现目标后拍照记录", "use_tools": false}
    """
    if not state.initialized:
        await sio.emit("ai_plan_result", {"ok": False, "error": "系统未初始化"}, room=sid)
        return

    task = str((data or {}).get("task") or "").strip()
    inventory_reply = _build_skill_inventory_reply(task)
    if inventory_reply:
        await sio.emit("ai_chat_reply", {
            "ok": True,
            "intent": "CHAT",
            "reply": inventory_reply,
            "message": task,
            "source": "live_skill_catalog",
        }, room=sid)
        return

    if state.mode != "ai":
        await sio.emit("ai_plan_result", {"ok": False, "error": "请先切换到 AI 模式"}, room=sid)
        return

    # ── Check LLM configuration before executing ──
    try:
        import config as cfg
        provider_name = cfg.ACTIVE_PROVIDER
        provider_cfg = cfg.PROVIDERS.get(provider_name, {})
        api_key = provider_cfg.get("api_key", "")
        if not api_key or api_key in ("", "your-llm-api-key-here", "your-key-here"):
            await sio.emit("ai_plan_result", {
                "ok": False,
                "error": f"LLM 未配置: 当前 provider [{provider_name}] 的 API Key 为空。请先在 .env 文件中配置 API Key，或通过界面右上角 ⚙️ 添加模型。"
            }, room=sid)
            return
    except Exception:
        pass

    if state.is_executing:
        # 执行中: 注入用户消息
        task = (data or {}).get("task", "")
        if task and state._current_agent_loop:
            state._current_agent_loop.inject_user_message(task)
            await sio.emit("ai_plan_result", {"ok": True, "injected": True, "message": f"已注入指令: {task[:50]}"}, room=sid)
        else:
            await sio.emit("ai_plan_result", {"ok": False, "error": "正在执行中，请稍候"}, room=sid)
        return

    task = (data or {}).get("task", "")
    use_tools = (data or {}).get("use_tools", False)

    if not task:
        await sio.emit("ai_plan_result", {"ok": False, "error": "任务描述不能为空"}, room=sid)
        return

    state._ai_stop_event.clear()
    # 在后台线程执行 AgentLoop（旧版 on_ai_task._run_ai 提升为 run_ai_task）
    spawn_thread("ai-task", run_ai_task, task)


@sio.on("ai_chat")
async def on_ai_chat(sid, data=None):
    """Route one operator message to one independently stateful UAV agent."""
    if not state.initialized:
        await sio.emit("ai_chat_reply", {"ok": False, "error": "系统未初始化"}, room=sid)
        return

    data = data or {}
    message = str(data.get("message") or "").strip()
    display_message = str(data.get("display_message") or message).strip()
    task_area = data.get("task_area")
    if not message:
        await sio.emit("ai_chat_reply", {"ok": False, "error": "消息不能为空"}, room=sid)
        return

    interaction_mode = str(data.get("mode") or "auto").strip().lower()
    if interaction_mode not in {"auto", "chat", "mission"}:
        interaction_mode = "auto"

    from brain.uav_agent_context import normalize_robot_id
    robot_id = normalize_robot_id(data.get("robot_id") or "COMMANDER")
    if robot_id == "COMMANDER":
        logger.info("Global input received: mode=%s sid=%s", interaction_mode, sid)
        state.agent_contexts.ensure(robot_id)
        _emit_uav_agent_message(
            robot_id,
            "Operator",
            robot_id,
            display_message,
            kind="operator",
            intent="TASK" if interaction_mode != "chat" else "CHAT",
            sid=sid,
        )
        spawn_thread(
            "commander-input",
            _run_commander_input,
            message, display_message, interaction_mode, sid, task_area,
        )
        return

    robots = state.world_model.get_world_state().get("robots", {})
    if robot_id not in robots or robot_id not in state.robot_registries:
        await sio.emit("ai_chat_reply", {
            "ok": False,
            "error": f"Agent {robot_id} 未注册",
            "robot_id": robot_id,
        }, room=sid)
        return

    logger.info("Agent message received: robot=%s mode=%s sid=%s", robot_id, interaction_mode, sid)
    state.agent_contexts.ensure(robot_id)
    _emit_uav_agent_message(
        robot_id,
        "Operator",
        robot_id,
        display_message,
        kind="operator",
        intent="TASK" if interaction_mode == "auto" else "CHAT",
        sid=sid,
    )

    # AFSIM SEAD：单机输入走 SEAD 单机通路（返航/状态 → 确定性指令；其余 → 该机
    # 上下文 LLM 对话），不再落入通用 mock 式技能计划路径（AFSIM 下禁止经聊天执行技能）。
    from skills.cognitive_skills import AskUser
    ask_user_pending = bool(AskUser._answer_event) and not AskUser._answer_event.is_set()
    if os.getenv("SIM_ADAPTER", "mock").lower() == "afsim" and not ask_user_pending:
        from sead.runtime import run_agent_input
        spawn_thread(
            "sead-agent-input",
            run_agent_input,
            robot_id, message, display_message, sid,
        )
        return

    if ask_user_pending:
        AskUser.receive_answer(message)
        state.agent_contexts.append_history(robot_id, "user", message)
        answer_reply = f"Answer received: {display_message[:80]}"
        state.agent_contexts.append_history(robot_id, "assistant", answer_reply)
        state.push_log(
            "info",
            f"Operator answered pending question for {robot_id}: {display_message[:80]}",
            {"intent": "ask_user_answer", "robot_id": robot_id},
        )
        _emit_uav_agent_reply(
            robot_id,
            sid,
            answer_reply,
            intent="ANSWER",
            message=display_message,
        )
        return

    inventory_reply = _build_skill_inventory_reply(message)
    if inventory_reply:
        state.agent_contexts.append_history(robot_id, "user", message)
        state.agent_contexts.append_history(robot_id, "assistant", inventory_reply)
        _emit_uav_agent_reply(
            robot_id,
            sid,
            inventory_reply,
            intent="CHAT",
            message=display_message,
            source="live_skill_catalog",
        )
        return

    # LLM 回复在后台线程生成（旧版 on_ai_chat._reply 提升为 uav_agent_reply）
    spawn_thread(
        "agent-reply",
        uav_agent_reply,
        message, display_message, robot_id, interaction_mode, sid,
    )


@sio.on("staff_plan_confirm")
async def on_staff_plan_confirm(sid, data=None):
    """人在回路：指挥官确认/取消待执行的任务分解（前端确认操作条）。"""
    approved = bool((data or {}).get("approved"))
    plan_id = str((data or {}).get("plan_id") or "")
    from app.services.task_runner import confirm_sead_pending
    spawn_thread("sead-plan-confirm", confirm_sead_pending, approved, sid, plan_id)
    await sio.emit("ai_chat_reply", {"ok": True, "received": True}, room=sid)


@sio.on("stop_execution")
async def on_stop_execution(sid, data=None):
    """Stop the complete active task, including every assigned UAV."""
    data = data or {}
    result = await asyncio.to_thread(
        _stop_current_task,
        str(data.get("reason") or "Operator stopped the current task."),
    )
    await sio.emit("global_stop_result", result, room=sid)


@sio.on("velocity_control")
async def on_velocity_control(sid, data=None):
    """
    驾驶舱实时速度控制 (Body 坐标系)。
    data: {"forward": 0, "right": 0, "down": 0, "yaw_rate": 0}
    所有值为 m/s 或 deg/s，0 = 停止。
    """
    await asyncio.to_thread(_velocity_control_sync, sid, data or {})


def _velocity_control_sync(sid, data):
    """旧版 on_velocity_control 主体（阻塞适配器 RPC → 线程池执行）。"""
    if not state.initialized:
        emit("velocity_result", {"ok": False, "error": "系统未初始化"}, to=sid)
        return

    from adapters.adapter_manager import get_adapter
    adapter = get_adapter()
    if not adapter or not _adapter_connected(adapter):
        emit("velocity_result", {"ok": False, "error": "适配器未连接"}, to=sid)
        return

    fwd = float(data.get("forward", 0))
    right = float(data.get("right", 0))
    down = float(data.get("down", 0))
    yaw = float(data.get("yaw_rate", 0))

    robot_id = data.get("robot_id") or state.current_robot
    set_velocity_for = getattr(adapter, "set_velocity_body_for", None)
    stop_velocity_for = getattr(adapter, "stop_velocity_for", None)

    # 全 0 = 停止
    if callable(set_velocity_for):
        if fwd == 0 and right == 0 and down == 0 and yaw == 0:
            result = stop_velocity_for(robot_id)
        else:
            result = set_velocity_for(robot_id, fwd, right, down, yaw_rate=yaw)
    else:
        set_active_robot = getattr(adapter, "set_active_robot", None)
        if callable(set_active_robot):
            set_active_robot(robot_id)
        if fwd == 0 and right == 0 and down == 0 and yaw == 0:
            result = adapter.stop_velocity()
        else:
            result = adapter.set_velocity_body(fwd, right, down, yaw_rate=yaw)
    emit("velocity_result", {
        "ok": result.success,
        "robot_id": robot_id,
        "msg": result.message,
    }, to=sid)


@sio.on("get_telemetry")
async def on_get_telemetry(sid, data=None):
    """返回实时遥测数据（位置/速度/电池/姿态）。"""
    await asyncio.to_thread(_get_telemetry_sync, sid, data)


def _get_telemetry_sync(sid, data=None):
    """旧版 on_get_telemetry 主体（阻塞适配器 RPC → 线程池执行）。"""
    if not state.initialized:
        emit("telemetry", {}, to=sid)
        return
    from adapters.adapter_manager import get_adapter
    adapter = get_adapter()
    if not adapter or not _adapter_connected(adapter):
        emit("telemetry", {}, to=sid)
        return
    try:
        data = data or {}
        robot_id = data.get("robot_id") or state.current_robot
        vehicle_for_robot = getattr(adapter, "vehicle_for_robot", None)
        client = getattr(adapter, "_client", None)
        if callable(vehicle_for_robot) and client and hasattr(client, "sim_get_object_pose"):
            vehicle = vehicle_for_robot(robot_id)
            pose = client.sim_get_object_pose(vehicle) or {}
            raw_position = pose.get("position", {})
            north = float(raw_position.get("x_val", 0.0))
            east = float(raw_position.get("y_val", 0.0))
            down = float(raw_position.get("z_val", 0.0))
            emit("telemetry", {
                "robot_id": robot_id,
                "vehicle": vehicle,
                "position": {
                    "north": round(north, 2),
                    "east": round(east, 2),
                    "down": round(down, 2),
                },
                "altitude": round(-down, 2),
                "battery": 100.0,
                "in_air": down < -1.0,
                "armed": True,
            }, to=sid)
            return

        pos = adapter.get_position()
        bat = adapter.get_battery()
        in_air = adapter.is_in_air()
        armed = adapter.is_armed()
        emit("telemetry", {
            "position": {"north": round(pos.north, 2), "east": round(pos.east, 2), "down": round(pos.down, 2)},
            "altitude": round(-pos.down, 2),
            "battery": round(min(bat[1], 100) if bat[1] > 1 else bat[1] * 100, 1) if bat else None,
            "in_air": in_air,
            "armed": armed,
        }, to=sid)
    except Exception as e:
        logger.warning("遥测获取失败: %s", e)
        emit("telemetry", {}, to=sid)


@sio.on("get_world_state")
async def on_get_world_state(sid, data=None):
    await sio.emit("world_state", state.get_world_snapshot(), room=sid)


@sio.on("get_skill_catalog")
async def on_get_skill_catalog(sid, data=None):
    await sio.emit("skill_catalog", _get_skill_catalog(), room=sid)


@sio.on("update_robot_position")
async def on_update_robot_position(sid, data=None):
    """
    更新机器人位置（供仿真器推送位置更新）。
    data: {"robot_id": "UAV_1", "position": [x, y, z], "battery": 90.0}
    """
    if not state.world_model:
        return
    data = data or {}
    robot_id = data.get("robot_id")
    if not robot_id:
        return
    update = {"robots": {robot_id: {}}}
    if "position" in data:
        update["robots"][robot_id]["position"] = data["position"]
    if "battery" in data:
        update["robots"][robot_id]["battery"] = data["battery"]
    if "status" in data:
        update["robots"][robot_id]["status"] = data["status"]
    state.world_model.update_world_state(update)
    emit("world_state", state.get_world_snapshot())


@sio.on("register_robot")
async def on_register_robot(sid, data=None):
    """
    动态注册新机器人（无需重启服务）。
    data: {
        "robot_id": "UAV_2",
        "robot_type": "UAV",          # "UAV" | "UGV" | ...
        "initial_position": [0, 0, 0],
        "battery": 100.0
    }
    新机器人注册后广播 robot_joined 事件，前端自动渲染新卡片。
    """
    # 阻塞部分（适配器 RPC + 注册表构建）丢线程池执行
    await asyncio.to_thread(_register_robot_sync, sid, data or {})


def _register_robot_sync(sid, data):
    """旧版 on_register_robot 主体（线程池执行，推送走 compat emit）。"""
    if not state.initialized or not state.world_model:
        emit("register_robot_result", {"ok": False, "error": "系统未初始化"}, to=sid)
        return

    robot_id = data.get("robot_id", "").strip()
    robot_type = data.get("robot_type", "UAV").upper()
    position = data.get("initial_position", [0, 0, 0])
    battery = float(data.get("battery", 100.0))

    if not robot_id:
        emit("register_robot_result", {"ok": False, "error": "robot_id 不能为空"}, to=sid)
        return

    if os.getenv("SIM_ADAPTER", "mock").lower() in ("airsim", "airsim_physics") and robot_type == "UAV":
        try:
            from adapters.adapter_manager import get_adapter
            adapter = get_adapter()
            client = getattr(adapter, "_client", None) if adapter else None
            vehicles = list(client.list_vehicles() or []) if client else []
            primary = getattr(adapter, "_vehicle_name", "")
            if primary and primary not in vehicles:
                vehicles.insert(0, primary)
            live_robot_ids = {
                f"UAV_{idx + 1}"
                for idx, _vehicle in enumerate(sorted([str(v) for v in vehicles if str(v).strip()], key=_vehicle_sort_key))
            }
            if robot_id not in live_robot_ids:
                if adapter and client:
                    _sync_airsim_fleet_to_world(adapter)
                    emit("world_state", state.get_world_snapshot())
                emit("register_robot_result", {
                    "ok": False,
                    "robot_id": robot_id,
                    "error": f"{robot_id} not present in AirSim vehicles",
                    "live_robot_ids": sorted(live_robot_ids, key=_vehicle_sort_key),
                }, to=sid)
                return
        except Exception as exc:
            logger.debug("AirSim register_robot guard failed: %s", exc)

    # 已存在则只更新状态，不重复广播 robot_joined
    world = state.world_model.get_world_state()
    already_exists = robot_id in world.get("robots", {})

    state.world_model.register_robot(robot_id, robot_type,
                                     initial_position=position,
                                     battery=battery)

    # 为新机器人构建独立技能注册表（已存在则重建，保持最新）
    reg, count = _build_robot_registry(robot_id, robot_type)
    state.robot_registries[robot_id] = reg
    # 注入到 runtime 的 executor
    if state.runtime:
        state.runtime._robot_registries[robot_id] = reg
        state.runtime._executor._robot_registries[robot_id] = reg

    state.push_log("info", f"{'更新' if already_exists else '新增'}机器人: {robot_id} ({robot_type})")
    emit("register_robot_result", {"ok": True, "robot_id": robot_id, "already_existed": already_exists}, to=sid)

    # 只有真正新加入的机器人才广播 robot_joined
    if not already_exists:
        robot_info = {
            "robot_id": robot_id,
            "robot_type": robot_type,
            "position": position,
            "battery": battery,
        }
        emit("robot_joined", robot_info)
        state.push_log("success", f"✅ 机器人 {robot_id} ({robot_type}) 已加入编队")

    # 广播最新世界状态
    emit("world_state", state.get_world_snapshot())


# ui_events 内 ai_chat 需要的指挥官链路（task_runner 提供实现）
from app.services.task_runner import _run_commander_input  # noqa: E402
from app.services.task_runner import _SWARM_SKILL_NAMES  # noqa: E402,F401
