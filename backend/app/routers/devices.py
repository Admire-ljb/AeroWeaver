"""通用设备协议路由（server.py L2032-2262 平移）。

DEVICE_PROTOCOL：注册/注销、一次性 state/sensor 上报、技能映射、onboarding、
动作下发（socketio 定向推送 device_action）。
"""

from __future__ import annotations

import json
import secrets
import time

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, ConfigDict

from app.state import state
from app.compat.emit import emit
from app.routers.common import jsonify

router = APIRouter()

_REQUIRED_DEVICE_FIELDS = ("device_id", "device_type", "capabilities", "sensors", "protocol")


class DeviceRegisterRequest(BaseModel):
    # 空默认：缺失字段由路由内既有的 MISSING_FIELDS 业务 400 检查接管（行为对齐旧版）
    model_config = ConfigDict(extra="allow")

    device_id: str = ""
    device_type: str = ""
    capabilities: list[str] = []
    sensors: list[str] = []
    protocol: str = "custom"
    metadata: dict = {}


class DeviceSensorRequest(BaseModel):
    # 空默认 + extra 透传：缺失字段由路由内 MISSING_FIELDS 业务 400 检查接管
    model_config = ConfigDict(extra="allow")

    sensor_type: str = ""
    sensor_id: str = ""
    timestamp: float | None = None


class DeviceActionRequest(BaseModel):
    # 空默认：action 缺失由路由内 MISSING_FIELDS 业务 400 检查接管
    model_config = ConfigDict(extra="allow")

    action: str = ""
    action_id: str | None = None
    params: dict = {}
    timeout: float = 30.0


def _device_to_public(device: dict) -> dict:
    """Return the public DEVICE_PROTOCOL representation for one registered device."""
    return {
        "device_id": device["device_id"],
        "device_type": device["device_type"],
        "capabilities": device.get("capabilities", []),
        "sensors": device.get("sensors", []),
        "protocol": device.get("protocol", "custom"),
        "metadata": device.get("metadata", {}),
        "status": device.get("status", "online"),
        "last_heartbeat": device.get("last_heartbeat"),
        "state": device.get("state", {}),
        "latest_sensor": device.get("latest_sensor"),
    }


def _get_bearer_token(request: Request) -> str | None:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    return auth.split(" ", 1)[1].strip() or None


def _check_device_token(device_id: str, request: Request) -> tuple[dict | None, tuple | None]:
    """Validate Authorization: Bearer token for a device route."""
    token = _get_bearer_token(request)
    with state._device_lock:
        device = state.devices.get(device_id)
        expected = state.device_tokens.get(device_id)
    if not device:
        return None, (jsonify({"ok": False, "error": f"设备 {device_id} 未注册", "code": "DEVICE_NOT_FOUND"}, 404))
    if not token or token != expected:
        return None, (jsonify({"ok": False, "error": "Token 无效或缺失", "code": "INVALID_TOKEN"}, 401))
    return device, None


def _sync_device_to_world(device: dict) -> None:
    """Expose protocol devices in the WorldModel so the regular UI can render them."""
    if not state.world_model:
        return
    dev_state = device.get("state", {}) or {}
    position = dev_state.get("position") or {}
    pos = [
        float(position.get("north", 0.0)),
        float(position.get("east", 0.0)),
        float(position.get("down", 0.0)),
    ]
    state.world_model.update_world_state({
        "robots": {
            device["device_id"]: {
                "robot_type": device.get("device_type", "CUSTOM"),
                "position": pos,
                "battery": dev_state.get("battery", 100.0),
                "status": dev_state.get("status", device.get("status", "online")),
                "in_air": dev_state.get("in_air", False),
                "armed": dev_state.get("armed", False),
                "sensor_status": {sensor: True for sensor in device.get("sensors", [])},
            }
        }
    })
    emit("world_state", state.get_world_snapshot())


@router.post("/api/device/register")
def api_device_register(payload: DeviceRegisterRequest = DeviceRegisterRequest()):
    """Register a generic DEVICE_PROTOCOL device and issue its bearer token."""
    data = payload.model_dump()
    missing = [field for field in _REQUIRED_DEVICE_FIELDS if not data.get(field)]
    if missing:
        return jsonify({"ok": False, "error": f"缺少必填字段: {', '.join(missing)}", "code": "MISSING_FIELDS"}, 400)

    device_id = str(data["device_id"]).strip()
    if not device_id:
        return jsonify({"ok": False, "error": "device_id 不能为空", "code": "MISSING_FIELDS"}, 400)

    now = time.time()
    token = f"aw_{device_id}_{secrets.token_hex(8)}"
    with state._device_lock:
        if device_id in state.devices:
            return jsonify({"ok": False, "error": f"设备 {device_id} 已注册", "code": "DEVICE_ALREADY_EXISTS"}, 409)
        state.device_tokens[device_id] = token
        state.devices[device_id] = {
            "device_id": device_id,
            "device_type": data["device_type"],
            "capabilities": list(data.get("capabilities", [])),
            "sensors": list(data.get("sensors", [])),
            "protocol": data.get("protocol", "custom"),
            "metadata": data.get("metadata", {}),
            "status": "online",
            "last_heartbeat": now,
            "state": {"timestamp": now, "status": "idle", "battery": 100.0},
            "latest_sensor": None,
        }
        device = dict(state.devices[device_id])

    _sync_device_to_world(device)
    state.push_log("success", f"设备注册成功: {device_id}")
    return jsonify({"ok": True, "device_id": device_id, "token": token, "message": "设备注册成功"}, 201)


@router.delete("/api/device/{device_id}")
def api_device_delete(device_id: str, request: Request):
    """Unregister a DEVICE_PROTOCOL device."""
    device, error = _check_device_token(device_id, request)
    if error:
        return error
    with state._device_lock:
        state.devices.pop(device_id, None)
        state.device_tokens.pop(device_id, None)
        state.device_sids.pop(device_id, None)
    if state.world_model:
        snapshot = state.world_model.get_world_state()
        robots = snapshot.get("robots", {})
        robots.pop(device_id, None)
        # WorldModel has no delete helper; replace robots through a direct update-compatible reset.
        state.world_model._state["robots"] = robots
        state.world_model._state["timestamp"] = time.time()
        emit("world_state", state.get_world_snapshot())
    state.push_log("info", f"设备已注销: {device_id}")
    return jsonify({"ok": True, "device_id": device_id, "message": "设备已注销"})


@router.post("/api/device/{device_id}/state")
def api_device_state(device_id: str, request: Request, payload: dict = Body(default={})):
    """Accept one-shot DEVICE_PROTOCOL state reports."""
    device, error = _check_device_token(device_id, request)
    if error:
        return error
    data = payload
    now = float(data.get("timestamp") or time.time())
    with state._device_lock:
        stored = state.devices[device_id]
        stored["last_heartbeat"] = now
        stored["status"] = "online"
        stored["state"] = {**stored.get("state", {}), **data, "timestamp": now}
        device = dict(stored)
    _sync_device_to_world(device)
    emit("device_state", {"device_id": device_id, **device.get("state", {})})
    return jsonify({"ok": True, "device_id": device_id})


@router.post("/api/device/{device_id}/sensor")
def api_device_sensor(device_id: str, request: Request, payload: DeviceSensorRequest = DeviceSensorRequest()):
    """Accept one-shot DEVICE_PROTOCOL sensor reports."""
    device, error = _check_device_token(device_id, request)
    if error:
        return error
    data = payload.model_dump()
    sensor_type = data.get("sensor_type")
    sensor_id = data.get("sensor_id")
    if not sensor_type or not sensor_id:
        return jsonify({"ok": False, "error": "sensor_type 和 sensor_id 不能为空", "code": "MISSING_FIELDS"}, 400)
    data["timestamp"] = float(data.get("timestamp") or time.time())
    with state._device_lock:
        stored = state.devices[device_id]
        stored["last_heartbeat"] = data["timestamp"]
        stored["latest_sensor"] = data
        device = dict(stored)
    emit("device_sensor", {"device_id": device_id, **data})
    return jsonify({"ok": True, "device_id": device_id})


@router.get("/api/devices")
def api_devices():
    """List registered DEVICE_PROTOCOL devices."""
    with state._device_lock:
        devices = [_device_to_public(device) for device in state.devices.values()]
    return jsonify({"ok": True, "devices": devices, "count": len(devices)})


@router.get("/api/device/{device_id}/skills")
def api_device_skills(device_id: str):
    """Return a lightweight capability-to-skill mapping for device onboarding demos."""
    with state._device_lock:
        device = state.devices.get(device_id)
    if not device:
        return jsonify({"ok": False, "error": f"设备 {device_id} 未注册", "code": "DEVICE_NOT_FOUND"}, 404)
    capabilities = set(device.get("capabilities", []))
    hard = []
    perception = []
    if "fly" in capabilities:
        hard.extend(["takeoff", "land", "fly_to", "hover"])
    if "drive" in capabilities:
        hard.extend(["move", "stop"])
    if "grab" in capabilities:
        hard.extend(["grab", "release"])
    if "camera" in capabilities:
        perception.extend(["observe", "detect_object"])
    if "lidar" in capabilities:
        perception.extend(["scan_area"])
    return jsonify({"ok": True, "device_id": device_id, "skills": {"hard": hard, "perception": perception, "soft": []}})


@router.post("/api/device/{device_id}/onboard")
def api_device_onboard(device_id: str, request: Request):
    """Mark a registered demo device as onboarded for the lightweight client page."""
    device, error = _check_device_token(device_id, request)
    if error:
        return error
    with state._device_lock:
        state.devices[device_id].setdefault("metadata", {})["onboarded"] = True
    return jsonify({"ok": True, "device_id": device_id, "message": "设备档案已创建"})


@router.post("/api/device/{device_id}/action")
def api_device_action(device_id: str, payload: DeviceActionRequest = DeviceActionRequest()):
    """Send a DEVICE_PROTOCOL device_action event to an authenticated device socket."""
    data = payload.model_dump()
    action = data.get("action")
    if not action:
        return jsonify({"ok": False, "error": "action 不能为空", "code": "MISSING_FIELDS"}, 400)
    with state._device_lock:
        device = state.devices.get(device_id)
        sid = state.device_sids.get(device_id)
    if not device:
        return jsonify({"ok": False, "error": f"设备 {device_id} 未注册", "code": "DEVICE_NOT_FOUND"}, 404)
    if not sid:
        return jsonify({"ok": False, "error": f"设备 {device_id} 离线", "code": "DEVICE_OFFLINE"}, 503)
    action_payload = {
        "action_id": data.get("action_id") or f"act_{int(time.time() * 1000)}",
        "device_id": device_id,
        "action": action,
        "params": data.get("params", {}),
        "timeout": float(data.get("timeout", 30.0)),
    }
    emit("device_action", action_payload, to=sid)
    return jsonify({"ok": True, **action_payload})
