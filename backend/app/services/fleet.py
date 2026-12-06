"""机队读取与缩扩编同步（server.py L931-935, L1209-1305, L2285-2458 平移重构）。

原版 _handle_fleet_request 依赖 flask request/app_context；此处把服务逻辑
（返回 (响应体, 状态码)）与 HTTP 层剥开，线上 JSON 契约不变。
"""

import logging
import os
import time

logger = logging.getLogger(__name__)

from app.state import (
    state,
    _AIRSIM_POOL_SIZE,
    _adapter_connected,
    _fleet_sync_lock,
    _persist_fleet_count,
)
from app.compat.emit import emit
from app.services.registries import _build_robot_registry
from app.services.catalog import _get_skill_catalog, _get_system_status

def _vehicle_sort_key(name: str):
    import re
    text = str(name or "")
    match = re.search(r"(\d+)$", text)
    return (int(match.group(1)) if match else 10**9, text)


def _synchronize_mock_fleet(count: int, positions=None) -> dict:
    """Resize the in-memory fleet and keep world, runtime, and adapter in sync."""
    count = max(1, min(int(count), min(_AIRSIM_POOL_SIZE, 10)))
    positions = list(positions or [])
    requested_positions = {}
    for index, entry in enumerate(positions):
        if isinstance(entry, dict):
            robot_id = str(entry.get("robot_id") or f"UAV_{index + 1}").replace("-", "_")
            position = entry.get("position")
        else:
            robot_id = f"UAV_{index + 1}"
            position = entry
        if isinstance(position, (list, tuple)) and len(position) >= 3:
            try:
                requested_positions[robot_id] = [float(value) for value in position[:3]]
            except (TypeError, ValueError):
                pass

    existing = state.world_model.get_world_state().get("robots", {})
    previous_uav_ids = {
        robot_id
        for robot_id, robot in existing.items()
        if str(robot.get("robot_type", "")).upper() == "UAV"
    }
    active_ids = [f"UAV_{index + 1}" for index in range(count)]
    formation = [
        [0, 0, 0], [18, 0, 0], [18, 18, 0], [0, 18, 0],
        [36, 0, 0], [36, 18, 0], [0, 36, 0], [18, 36, 0],
        [36, 36, 0], [54, 0, 0],
    ]

    robots = {}
    for index, robot_id in enumerate(active_ids):
        current = dict(existing.get(robot_id) or {})
        position = requested_positions.get(robot_id)
        if position is None:
            position = list(current.get("position") or formation[index])
        current.update({
            "robot_type": "UAV",
            "position": position,
            "battery": float(current.get("battery", max(55.0, 92.0 - index * 3.0))),
            "status": current.get("status", "idle"),
            "in_air": bool(current.get("in_air", False)),
            "sensor_status": {
                "camera": False,
                "lidar": False,
                "microphone": False,
            },
        })
        robots[robot_id] = current

    non_uav = {
        robot_id: robot
        for robot_id, robot in existing.items()
        if str(robot.get("robot_type", "")).upper() != "UAV"
    }
    state.world_model._state["robots"] = {**non_uav, **robots}
    state.world_model._state["timestamp"] = time.time()

    active_set = set(active_ids)
    for robot_id in active_ids:
        if robot_id not in state.robot_registries:
            registry, _ = _build_robot_registry(robot_id, "UAV")
            state.robot_registries[robot_id] = registry
    for robot_id in list(state.robot_registries):
        if str(robot_id).upper().startswith("UAV_") and robot_id not in active_set:
            state.robot_registries.pop(robot_id, None)
    if state.runtime:
        state.runtime._robot_registries = state.robot_registries
        state.runtime._executor._robot_registries = state.robot_registries

    from adapters.adapter_manager import get_adapter
    adapter = get_adapter()
    seed_fleet = getattr(adapter, "seed_fleet", None) if adapter else None
    if callable(seed_fleet):
        seed_fleet(robots)
    retain_fleet = getattr(adapter, "retain_fleet", None) if adapter else None
    if callable(retain_fleet):
        retain_fleet(active_ids)

    if state.current_robot not in active_set:
        state.current_robot = active_ids[0]

    return {
        "ok": True,
        "adapter": "mock",
        "active_count": count,
        "pool_size": min(_AIRSIM_POOL_SIZE, 10),
        "ready_pool_size": min(_AIRSIM_POOL_SIZE, 10),
        "activated": sorted(active_set - previous_uav_ids, key=_vehicle_sort_key),
        "deactivated": sorted(previous_uav_ids - active_set, key=_vehicle_sort_key),
        "fleet": [
            {"robot_id": robot_id, "position": robots[robot_id]["position"]}
            for robot_id in active_ids
        ],
        "restarted": False,
    }


def get_fleet_overview() -> dict:
    """GET /api/fleet 响应体（原 _handle_fleet_request GET 分支）。"""
    robots = (state.get_world_snapshot().get("robots") or {})
    fleet = [
        {
            "robot_id": robot_id,
            "position": robot.get("position", [0, 0, 0]),
            "vehicle": robot.get("airsim_vehicle"),
        }
        for robot_id, robot in sorted(robots.items(), key=lambda item: _vehicle_sort_key(item[0]))
        if str(robot_id).upper().startswith("UAV_")
    ]
    return {
        "ok": True,
        "count": len(fleet),
        "pool_size": _AIRSIM_POOL_SIZE,
        "ready_pool_size": int(getattr(state, "_airsim_pool_vehicle_count", 0)),
        "fleet": fleet,
        "syncing": _fleet_sync_lock.locked(),
    }


def handle_fleet_sync(
    payload: dict,
    *,
    allow_during_ai=False,
    allowed_busy_robots=None,
) -> tuple[dict, int]:
    """POST /api/fleet 服务逻辑（原 _handle_fleet_request POST 分支）。"""
    from app.services.telemetry import _sync_airsim_fleet_to_world

    sim_adapter = os.getenv("SIM_ADAPTER", "mock").lower()
    if sim_adapter not in ("airsim", "airsim_physics", "mock"):
        return {"ok": False, "error": "Fleet synchronization requires Mock or AirSim"}, 409
    if state.is_executing and not allow_during_ai:
        return {"ok": False, "error": "Cannot resize the fleet while a skill or mission is executing"}, 409

    allowed_busy = {str(robot_id) for robot_id in (allowed_busy_robots or [])}
    busy_robots = set(state.executing_robot_snapshot()) - allowed_busy
    if busy_robots:
        return {
            "ok": False,
            "error": f"Cannot resize while UAVs are executing: {', '.join(sorted(busy_robots))}",
        }, 409
    if not _fleet_sync_lock.acquire(blocking=False):
        return {"ok": False, "error": "Fleet synchronization is already running"}, 409

    try:
        count = max(1, min(int(payload.get("count", 1)), min(_AIRSIM_POOL_SIZE, 10)))
        positions = payload.get("fleet") or payload.get("positions") or []

        if sim_adapter == "mock":
            result = _synchronize_mock_fleet(count, positions)
            state._desired_airsim_fleet_count = count
            try:
                _persist_fleet_count(count)
            except OSError as exc:
                logger.warning("Could not persist active fleet count: %s", exc)
            emit("world_state", state.get_world_snapshot())
            emit("skill_catalog", _get_skill_catalog())
            emit("system_status", _get_system_status())
            state.push_log(
                "success",
                f"Mock active fleet synchronized: {count}/{min(_AIRSIM_POOL_SIZE, 10)} UAV(s)",
            )
            return result, 200

        from adapters.adapter_manager import get_adapter
        adapter = get_adapter()
        if adapter is None or not _adapter_connected(adapter):
            return {"ok": False, "error": "AirSim adapter is not connected"}, 503

        vehicles = list(getattr(adapter, "_vehicle_names", []) or [])
        if not vehicles:
            client = getattr(adapter, "_client", None)
            try:
                vehicles = list(client.list_vehicles() or []) if client else []
            except Exception:
                vehicles = []
        vehicles = sorted(
            [str(name) for name in vehicles if str(name).strip()],
            key=_vehicle_sort_key,
        )
        if not vehicles:
            return {"ok": False, "error": "AirSim returned no vehicles"}, 502
        if count > len(vehicles):
            return {
                "ok": False,
                "error": f"Requested {count} UAVs but AirSim exposes only {len(vehicles)}",
                "available_vehicles": vehicles,
            }, 409

        settle_fleet = getattr(adapter, "settle_active_fleet", None)
        if not callable(settle_fleet):
            return {
                "ok": False,
                "error": "The active AirSim adapter does not support standard fleet reset",
            }, 501
        settle_result = settle_fleet(count)
        if not settle_result.success:
            return {
                "ok": False,
                "error": f"AirSim fleet reset failed: {settle_result.message}",
                "vehicles": vehicles[:count],
            }, 502

        result = {
            "ok": True,
            "adapter": getattr(adapter, "name", "airsim"),
            "active_count": count,
            "pool_size": len(vehicles),
            "ready_pool_size": len(vehicles),
            "fleet": [
                {
                    "robot_id": f"UAV_{index}",
                    "vehicle": vehicle,
                    "active": True,
                }
                for index, vehicle in enumerate(vehicles[:count], start=1)
            ],
            "activation": settle_result.data or {},
            "restarted": False,
        }

        state._desired_airsim_fleet_count = count
        try:
            _persist_fleet_count(count)
        except OSError as exc:
            logger.warning("Could not persist active AirSim fleet count: %s", exc)
        if adapter:
            _sync_airsim_fleet_to_world(adapter)

        result["actual_vehicles"] = vehicles
        emit("world_state", state.get_world_snapshot())
        emit("skill_catalog", _get_skill_catalog())
        emit("system_status", _get_system_status())
        state.push_log(
            "success",
            f"AirSim active fleet synchronized: {count}/{_AIRSIM_POOL_SIZE} UAV(s); "
            f"restart={'yes' if result.get('restarted') else 'no'}",
        )
        return result, 200
    except (TypeError, ValueError) as exc:
        return {"ok": False, "error": f"Invalid fleet request: {exc}"}, 400
    finally:
        _fleet_sync_lock.release()


def _resize_fleet_from_skill(count, reason="", robot_id="UAV_1"):
    """Run the shared fleet API for an audited LLM-issued resource decision."""
    payload, status_code = handle_fleet_sync(
        {"count": count},
        allow_during_ai=True,
        allowed_busy_robots={robot_id},
    )
    payload = dict(payload)
    payload["status_code"] = int(status_code)
    payload["reason"] = str(reason or "")
    if payload.get("ok"):
        state.push_log(
            "info",
            f"LLM selected {payload.get('active_count', count)} active UAV(s): {reason}",
            {"skill": "set_fleet_size", "robot": robot_id},
        )
    return payload
