"""系统初始化与适配器连接（server.py L668-928 平移）。"""

import logging
import os
import threading

logger = logging.getLogger(__name__)

from app.state import state
from app.compat.emit import emit
from app.services.registries import (
    _MOCK_HIDDEN_SENSOR_SKILLS,
    _configured_uav_count,
    _build_robot_registry,
    _refresh_robot_skill_profiles,
    _skill_profile_name,
)
from app.services.catalog import _get_skill_catalog, _get_system_status
from app.services.telemetry import _start_passive_perception, _start_telemetry_sync
from app.services.sensor_streams import _start_airsim_camera_stream, _start_sensor_bridge

def _initial_robot_specs() -> list[tuple[str, str, list, float]]:
    """Build the initial robot roster.

    Mock mode is used by the demo UI, so it starts with a visible multi-UAV
    formation. Real adapters stay single-UAV unless explicitly configured.
    """
    sim_adapter = os.getenv("SIM_ADAPTER", "mock").lower()
    if sim_adapter == "afsim":
        # AFSIM SEAD fleet: 1 ISR + 5 anti-radiation drones + 2 heavy fighters.
        from sead.doctrine import ROSTER, SPAWN, to_display
        return [
            (rid, "UAV", to_display(*SPAWN[rid]), 100.0)
            for rid in sorted(ROSTER, key=lambda value: int(value.split("_")[1]))
        ]
    if sim_adapter in ("airsim", "airsim_physics", "mock"):
        count = state._desired_airsim_fleet_count
    else:
        count = _configured_uav_count(1)
    formation = [
        [0, 0, 0],
        [18, 0, 0],
        [18, 18, 0],
        [0, 18, 0],
        [36, 0, 0],
        [36, 18, 0],
        [0, 36, 0],
        [18, 36, 0],
        [36, 36, 0],
        [54, 0, 0],
        [54, 18, 0],
        [54, 36, 0],
    ]
    return [
        (f"UAV_{i + 1}", "UAV", formation[i % len(formation)], max(55.0, 92.0 - i * 3.0))
        for i in range(count)
    ]


def _do_init():
    """在后台线程中初始化所有模块，避免阻塞 HTTP 响应。"""
    global state
    try:
        state.push_log("info", "系统初始化中...")

        from memory.world_model import WorldModel
        from memory.episodic_memory import EpisodicMemory
        from memory.skill_memory import SkillMemory
        from runtime.agent_runtime import AgentRuntime
        from memory.reflection_engine import ReflectionEngine
        from memory.skill_evolution import SkillEvolution

        # ── 世界模型 ─────────────────────────────────────────────────────────
        state.world_model = WorldModel()
        robots_init = _initial_robot_specs()
        startup_profile = _skill_profile_name()
        for rid, rtype, pos, bat in robots_init:
            state.world_model.register_robot(rid, rtype, initial_position=pos, battery=bat)
            if startup_profile == "mock":
                state.world_model.update_world_state({
                    "robots": {
                        rid: {
                            "sensor_status": {
                                "camera": False,
                                "lidar": False,
                                "microphone": False,
                            }
                        }
                    }
                })
        state.push_log("success", f"飞机初始化 ({', '.join(r[0] for r in robots_init)})")

        # ── 每台机器人独立注册表 ─────────────────────────────────────────────
        # 同类型的两台 UAV 各自拥有独立的 Skill 实例，执行历史互不干扰
        state.robot_registries = {}
        for rid, rtype, _, _ in robots_init:
            reg, count = _build_robot_registry(rid, rtype)
            state.robot_registries[rid] = reg
            state.push_log("info", f"  {rid} ({rtype}): 注册 {count} 个技能")

        total = sum(len(r) for r in state.robot_registries.values())
        state.push_log("success", f"技能注册完成：{len(state.robot_registries)} 个飞行智能体，共 {total} 个技能实例")
        if startup_profile == "mock":
            state.push_log(
                "info",
                "Mock 能力配置已启用：未连接相机、LiDAR、麦克风和 VLM，"
                "相关感知技能已在初始化阶段隐藏",
                {
                    "intent": "skill_profile",
                    "adapter": "mock",
                    "hidden_skills": sorted(_MOCK_HIDDEN_SENSOR_SKILLS),
                },
            )

        # ── 记忆模块 ─────────────────────────────────────────────────────────
        # AEROWEAVER_ZEROSHOT=1: no experience memory, reflection, skill evolution
        # or experience retrieval — every decision is made from the current state only.
        zeroshot = os.getenv("AEROWEAVER_ZEROSHOT", "0") == "1"
        state.episodic_memory = EpisodicMemory()
        state.skill_memory = SkillMemory()
        if zeroshot:
            state.swarm_experience_memory = None
            state.mission_progress.set_experience_memory(None)
            state.push_log("info", "Zeroshot 模式：经验记忆 / 反思 / 技能进化 / 经验检索全部关闭")
        else:
            from memory.swarm_experience import SwarmExperienceMemory
            state.swarm_experience_memory = SwarmExperienceMemory()
            state.mission_progress.set_experience_memory(state.swarm_experience_memory)
            state.push_log("success", "shared multi-UAV experience memory initialized")

        # ── 反思引擎 + 技能进化 ──────────────────────────────────────────────
        reflection_engine = None
        skill_evolution = None
        if not zeroshot:
            try:
                from llm_client import get_client
                reflection_client = get_client(module="planner")
                reflection_engine = ReflectionEngine(
                    llm_client=reflection_client,
                    skill_memory=state.skill_memory,
                )
                skill_evolution = SkillEvolution(persist=True)
                state.push_log("success", "反思引擎 + 技能进化模块已加载")
            except Exception as e:
                reflection_engine = None
                skill_evolution = None
                state.push_log("warning", f"反思引擎加载失败(非致命): {e}")

        # ── 运行时（传入 per-robot 注册表字典）───────────────────────────────
        state.runtime = AgentRuntime(
            state.robot_registries,
            state.world_model,
            state.episodic_memory,
            state.skill_memory,
            reflection_engine=reflection_engine,
            skill_evolution=skill_evolution,
            swarm_experience_memory=state.swarm_experience_memory,
        )

        # ── 经验向量存储 ──────────────────────────────────────────────────────
        try:
            if zeroshot:
                raise RuntimeError("disabled by AEROWEAVER_ZEROSHOT=1")
            from memory.vector_store import VectorStore
            state.experience_store = VectorStore(collection="experiences")
            state.push_log("success", "经验向量存储已初始化")
        except Exception as e:
            state.experience_store = None
            state.push_log("warning", f"经验向量存储加载失败(非致命): {e}")

        state.initialized = True

        state.push_log("success", "✅ 系统初始化完成，等待设备接入")
        state.push_log("info", "💡 仿真设备: cd simulator && python sim_client.py")

        # 推送初始世界状态
        emit("world_state", state.get_world_snapshot())
        emit("skill_catalog", _get_skill_catalog())
        emit("system_status", _get_system_status())

        # 连接仿真适配器
        _try_connect_adapter()

    except Exception as e:
        logger.exception("初始化失败")
        state.push_log("error", f"初始化失败: {e}")


def _try_connect_adapter():
    """通过 adapter_manager 连接仿真环境，连上后启动遥测同步线程。"""
    def _connect():
        try:
            from adapters.adapter_manager import init_startup_adapter as init_adapter, get_adapter
            import os
            sim_adapter = os.getenv("SIM_ADAPTER", "mock").strip().lower() or "mock"


            if sim_adapter == "airsim":
                host = os.getenv("AIRSIM_HOST", "127.0.0.1")
                port = os.getenv("AIRSIM_PORT", "41451")
                conn_str = f"{host}:{port}"
                state.push_log("info", f"Connecting to AirSim adapter ({conn_str})...")
                ok = init_adapter("airsim", connection_str=conn_str, timeout=15)
            elif sim_adapter == "airsim_physics":
                host = os.getenv("AIRSIM_HOST", "127.0.0.1")
                port = os.getenv("AIRSIM_PORT", "41451")
                conn_str = f"{host}:{port}"
                state.push_log("info", f"Connecting to AirSim Physics adapter ({conn_str})...")
                ok = init_adapter("airsim_physics", connection_str=conn_str, timeout=15)
            elif sim_adapter == "mavsdk":
                host = os.getenv("AIRSIM_HOST", "127.0.0.1")
                port = os.getenv("AIRSIM_PORT", "41451")
                conn_str = f"{host}:{port}"
                state.push_log("info", f"Connecting to MAVSDK+AirSim hybrid adapter (AirSim={conn_str})...")
                ok = init_adapter("mavsdk", connection_str=conn_str, timeout=20)
            elif sim_adapter == "afsim":
                state.push_log("info", "Using AFSIM SEAD adapter (aei_state_bridge, P6DOF external control)...")
                ok = init_adapter("afsim", timeout=5)
            elif sim_adapter == "mock":
                state.push_log("info", "Using mock adapter (no hardware)...")
                ok = init_adapter("mock", timeout=5)
            elif sim_adapter == "gazebo_direct":
                state.push_log("info", "Using Gazebo direct adapter (set_pose demo control)...")
                conn_str = os.getenv("GAZEBO_DIRECT_CONNECTION", "")
                ok = init_adapter("gazebo_direct", connection_str=conn_str, timeout=10)
            else:
                state.push_log("info", "Connecting to PX4 adapter (MAVSDK)...")
                ok = init_adapter("px4", connection_str=os.getenv("PX4_MAVSDK_URL", "udp://:14540"), timeout=int(os.getenv("PX4_CONNECT_TIMEOUT", "60")))

            adapter = get_adapter()
            if ok and getattr(adapter, "name", "") == "mock":
                if sim_adapter != "mock":
                    state.push_log("warning", "AirSim unavailable; Mock/MPE control is active")
                sim_adapter = "mock"
                os.environ["SIM_ADAPTER"] = "mock"
            if adapter is not None:
                _refresh_robot_skill_profiles(getattr(adapter, "name", sim_adapter))
            if ok:
                if sim_adapter == "mock":
                    seed_fleet = getattr(adapter, "seed_fleet", None)
                    if callable(seed_fleet) and state.world_model:
                        seed_fleet(state.world_model.get_world_state().get("robots", {}))
                state.push_log("success", f"✅ Adapter connected: {adapter.name}")
                if sim_adapter in ("airsim", "airsim_physics"):
                    settle_fleet = getattr(adapter, "settle_active_fleet", None)
                    if callable(settle_fleet):
                        settle_result = settle_fleet(state._desired_airsim_fleet_count)
                        if settle_result.success:
                            state.push_log(
                                "success",
                                f"Active UAVs hovering at {settle_result.data.get('ground_clearance', {})}",
                            )
                        else:
                            state.push_log(
                                "warning",
                                f"Initial UAV descent unavailable: {settle_result.message}",
                            )
            else:
                state.push_log("warn", f"Adapter degraded to: {adapter.name}")
            _start_telemetry_sync()
            emit("world_state", state.get_world_snapshot())
            emit("skill_catalog", _get_skill_catalog())
            emit("system_status", _get_system_status())

            # Start simulator-specific sensor streaming.
            # AirSim frames are read via RPC; PX4+Gazebo frames/LiDAR are read
            # from Gazebo Transport topics by sim.gz_sensor_bridge.
            if sim_adapter in ("airsim", "airsim_physics") and ok:
                _start_airsim_camera_stream()
                # 启动被动感知引擎
                _start_passive_perception()
            elif sim_adapter in ("px4", "gazebo", "gz", "gazebo_direct") or os.getenv("AEROWEAVER_FORCE_GZ_SENSOR_BRIDGE") == "1":
                # Gazebo camera/LiDAR topics are independent from MAVSDK control connectivity.
                # Start the sensor bridge even if the PX4 adapter is still connecting or degraded,
                # so the Web UI can show the AeroWeaver modified UAV sensors as soon as Gazebo is up.
                _start_sensor_bridge()

        except Exception as e:
            state.push_log("warn", f"Adapter initialization failed: {e}")

    t = threading.Thread(target=_connect, daemon=True)
    t.start()
