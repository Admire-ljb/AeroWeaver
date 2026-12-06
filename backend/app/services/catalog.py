"""技能目录 / 系统状态快照（server.py L1934-2025 平移）。"""

import os

from app.state import state

def _get_skill_catalog(robot_id: str = None) -> dict:
    """
    返回技能表。
    - robot_id 指定时：返回该机器人的技能列表（list）
    - robot_id 为 None 时：返回所有机器人的技能表字典 {robot_id: [skills]}
    """
    if not state.robot_registries:
        return {} if robot_id is None else []
    if robot_id:
        reg = state.robot_registries.get(robot_id)
        return reg.get_skill_catalog() if reg else []
    return {
        rid: reg.get_skill_catalog()
        for rid, reg in state.robot_registries.items()
    }


def _build_skill_inventory_reply(message: str):
    """Return an exact live-registry answer for skill-count questions."""
    text = str(message or "").strip()
    lowered = text.lower()
    mentions_skills = "技能" in text or "skill" in lowered
    asks_for_count = any(token in lowered for token in (
        "多少", "几个", "数量", "总数", "how many", "count", "number of",
    ))
    if not (mentions_skills and asks_for_count):
        return None

    catalog = _get_skill_catalog()
    if not isinstance(catalog, dict) or not catalog:
        return "当前还没有机器人技能注册表。" if "技能" in text else "No robot skill registry is currently available."

    per_robot = {
        str(robot_id): len(skills) if isinstance(skills, list) else 0
        for robot_id, skills in catalog.items()
    }
    unique_names = {
        str(skill.get("name"))
        for skills in catalog.values() if isinstance(skills, list)
        for skill in skills if isinstance(skill, dict) and skill.get("name")
    }
    robot_count = len(per_robot)
    total_instances = sum(per_robot.values())
    current_robot = state.current_robot if state.current_robot in per_robot else next(iter(per_robot))
    current_count = per_robot[current_robot]
    counts_are_equal = len(set(per_robot.values())) == 1

    if "技能" in text:
        if counts_are_equal:
            return (
                f"当前 {current_robot} 注册了 {current_count} 个可用技能。"
                f"系统共有 {robot_count} 架已注册无人机，每架技能目录一致；"
                f"按技能名称去重为 {len(unique_names)} 个，机器人-技能实例总数为 {total_instances} 个。"
            )
        details = "，".join(f"{robot_id}: {count}" for robot_id, count in per_robot.items())
        return (
            f"当前各无人机注册技能数量为：{details}。"
            f"按技能名称去重为 {len(unique_names)} 个，机器人-技能实例总数为 {total_instances} 个。"
        )

    if counts_are_equal:
        return (
            f"{current_robot} currently has {current_count} registered skills. "
            f"All {robot_count} registered UAVs share the same catalog: {len(unique_names)} unique skill names "
            f"and {total_instances} robot-skill instances in total."
        )
    details = ", ".join(f"{robot_id}: {count}" for robot_id, count in per_robot.items())
    return (
        f"Registered skill counts are {details}. There are {len(unique_names)} unique skill names "
        f"and {total_instances} robot-skill instances in total."
    )


def _get_system_status() -> dict:
    executing_robots = state.executing_robot_snapshot()
    mission = state.mission_progress.snapshot()
    mission_status = str(mission.get("status") or "idle")
    mission_active = bool(mission.get("mission_id")) and mission_status not in {
        "idle", "complete", "partial", "cancelled", "timeout",
    }
    return {
        "initialized": state.initialized,
        "mode": state.mode,
        "is_executing": state.is_executing or bool(executing_robots) or mission_active,
        "ai_executing": state.is_executing or mission_active,
        "executing_robots": executing_robots,
        "current_robot": state.current_robot,
        "mission_active": mission_active,
        "mission_id": mission.get("mission_id", ""),
        "mission_status": mission_status,
        "sim_adapter": os.getenv("SIM_ADAPTER", "mock").strip().lower(),
    }
