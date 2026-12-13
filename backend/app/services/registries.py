"""每机 SkillRegistry 构建（server.py L494-665 平移）。"""

import os

from app.state import state
from app.compat.emit import emit
from app.services.catalog import _get_skill_catalog

_MOCK_SKILL_NAMES = frozenset({
    "takeoff", "land", "fly_to", "fly_relative", "hover", "change_altitude",
    "get_position", "get_battery", "return_to_launch", "look_around",
    "mark_location", "get_marks",
    "swarm_area_search", "swarm_rendezvous", "swarm_formation_hold",
    "swarm_orbit_hold", "swarm_perimeter_patrol", "swarm_waypoint_inspection",
    "swarm_relay_deploy", "swarm_escort_route", "set_fleet_size",
    "teleport_initialize",
    "steer_velocity",
    "run_python", "http_request", "read_file", "write_file",
    "report", "alert", "ask_user", "update_map", "create_composite_skill",
})
from sim.mock_tasks import SKILL_NAMES as _MOCK_TASK_SKILL_NAMES
_MOCK_SKILL_NAMES = _MOCK_SKILL_NAMES | _MOCK_TASK_SKILL_NAMES

_MOCK_HIDDEN_SENSOR_SKILLS = frozenset({
    "observe", "perceive", "detect_object", "recognize_speech",
    "fuse_perception", "scan_area", "get_sensor_data", "orbit_inspect",
})


def _skill_profile_name(adapter_name: str | None = None) -> str:
    configured = str(adapter_name or os.getenv("SIM_ADAPTER", "mock")).strip().lower()
    if configured == "afsim":
        return "sead"
    return "mock" if configured == "mock" else "default"


def _build_sead_registry(robot_id: str, robot_type: str):
    """AFSIM tactical profile: only the behavior-tree skills this airframe can perform."""
    from skills.registry import SkillRegistry
    from skills.cognitive_skills import Report
    from skills.sead_skills import SEAD_SKILL_FACTORIES, doctrine_kind

    kind = doctrine_kind(robot_id)
    reg = SkillRegistry(
        auto_generate_doc=False,
        allowed_skill_names=None,
        soft_skill_names=set(),
        include_online_composite=False,
    )
    reg.adapter_profile = "sead"
    for SkillClass in [*SEAD_SKILL_FACTORIES, Report]:
        instance = SkillClass()
        kinds = getattr(instance, "sead_kinds", None)
        if not kinds or kind in kinds:
            reg.register_skill(instance)
    return reg, len(reg)


def _build_robot_registry(
    robot_id: str,
    robot_type: str,
    *,
    adapter_name: str | None = None,
):
    """
    为单台机器人构建独立的 SkillRegistry，只注册该机器人类型支持的技能。
    每次调用都返回全新的实例（含独立的 Skill 对象），执行历史互不干扰。

    robot_type 匹配规则：
        skill.robot_type 为空列表 → 对所有类型可见（感知技能）
        否则 → robot_type 必须在列表中
    """
    from skills.registry import SkillRegistry
    from skills.motor_skills import (
        Takeoff, Land, FlyTo, Hover, GetPosition, GetBattery, ReturnToLaunch, ChangeAltitude,
        FlyRelative, LookAround, MarkLocation, GetMarks, OrbitInspect,
    )
    from skills.swarm_skills import (
        SwarmAreaSearch, SwarmRendezvous, SwarmFormationHold, SwarmOrbitHold,
    )
    from skills.mission_skills import (
        SwarmPerimeterPatrol, SwarmWaypointInspection,
        SwarmRelayDeploy, SwarmEscortRoute,
    )
    from skills.fleet_skills import SetFleetSize, configure_fleet_resize_handler
    from skills.scenario_skills import SteerVelocity, TeleportInitialize
    from app.services.fleet import _resize_fleet_from_skill
    configure_fleet_resize_handler(_resize_fleet_from_skill)
    from skills.cognitive_skills import (
        RunPython, HttpRequest, ReadFile, WriteFile,
        Report, Alert, AskUser, UpdateMap,
    )

    profile = _skill_profile_name(adapter_name)
    if profile == "sead":
        return _build_sead_registry(robot_id, robot_type)

    # 全量技能工厂（每次都 new 出新实例，避免共享状态）
    ALL_SKILL_FACTORIES = [
        Takeoff, Land, FlyTo, FlyRelative, Hover, ChangeAltitude,
        GetPosition, GetBattery, ReturnToLaunch,
        LookAround, MarkLocation, GetMarks, OrbitInspect,
        SwarmAreaSearch, SwarmRendezvous, SwarmFormationHold, SwarmOrbitHold,
        SwarmPerimeterPatrol, SwarmWaypointInspection,
        SwarmRelayDeploy, SwarmEscortRoute, SetFleetSize, TeleportInitialize,
        # 认知技能（信息层）
        RunPython, HttpRequest, ReadFile, WriteFile,
        # 通信技能（主动交互）
        Report, Alert, AskUser, UpdateMap,
    ]

    if profile != "mock":
        from skills.perception_skills import (
            DetectObject, RecognizeSpeech, FusePerception, ScanArea,
            GetSensorData, Observe, Perceive,
        )
        ALL_SKILL_FACTORIES.extend([
            DetectObject, RecognizeSpeech, FusePerception, ScanArea,
            GetSensorData, Observe, Perceive,
        ])
    else:
        ALL_SKILL_FACTORIES.append(SteerVelocity)
        from skills.mock_task_skills import task_skill_factories
        ALL_SKILL_FACTORIES.extend(task_skill_factories())

    reg = SkillRegistry(
        auto_generate_doc=False,
        allowed_skill_names=_MOCK_SKILL_NAMES if profile == "mock" else None,
        soft_skill_names=set() if profile == "mock" else None,
    )
    reg.adapter_profile = profile
    for SkillClass in ALL_SKILL_FACTORIES:
        instance = SkillClass()
        rt = instance.robot_type  # list, e.g. ["UAV"] or ["UAV","UGV"] or []
        if not rt or robot_type in rt:
            reg.register_skill(instance)

    return reg, len(reg)


def _refresh_robot_skill_profiles(adapter_name: str) -> None:
    """Rebuild registries if the connected adapter differs from startup config."""
    profile = _skill_profile_name(adapter_name)
    if state.robot_registries and all(
        getattr(registry, "adapter_profile", "default") == profile
        for registry in state.robot_registries.values()
    ):
        return
    world = state.world_model.get_world_state().get("robots", {}) if state.world_model else {}
    if profile == "mock" and state.world_model:
        for robot_id in world:
            state.world_model.update_world_state({
                "robots": {
                    robot_id: {
                        "sensor_status": {
                            "camera": False,
                            "lidar": False,
                            "microphone": False,
                        }
                    }
                }
            })
    rebuilt = {}
    for robot_id, robot in world.items():
        robot_type = str(robot.get("robot_type") or "UAV").upper()
        rebuilt[robot_id] = _build_robot_registry(
            robot_id,
            robot_type,
            adapter_name=adapter_name,
        )[0]
    state.robot_registries = rebuilt
    if state.runtime:
        state.runtime._robot_registries = rebuilt
        state.runtime._executor._robot_registries = rebuilt
    emit("skill_catalog", _get_skill_catalog())
    state.push_log("info", f"Adapter skill profile applied: {profile}")


def _configured_uav_count(default: int) -> int:
    """Read the requested UAV count with a small, UI-friendly safety bound."""
    raw = os.getenv("AEROWEAVER_UAV_COUNT") or os.getenv("MOCK_UAV_COUNT") or str(default)
    try:
        count = int(raw)
    except (TypeError, ValueError):
        count = default
    return max(1, min(count, 12))
