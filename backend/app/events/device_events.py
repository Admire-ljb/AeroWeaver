"""设备命名空间 Socket.IO 事件（server.py L3567-3643 平移）。"""

from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

from app.sio import sio
from app.state import state
from app.routers.devices import _sync_device_to_world


@sio.on("device_connect")
async def on_device_connect(sid, data=None):
    """Authenticate a DEVICE_PROTOCOL Socket.IO device connection."""
    device_id = (data or {}).get("device_id")
    token = (data or {}).get("token")
    with state._device_lock:
        expected = state.device_tokens.get(device_id)
        device = state.devices.get(device_id)
        if device and expected and token == expected:
            state.device_sids[device_id] = sid
            device["status"] = "online"
            device["last_heartbeat"] = time.time()
            ok = True
        else:
            ok = False
    if not ok:
        await sio.emit("device_connected", {"ok": False, "device_id": device_id, "error": "Token 无效或设备未注册", "code": "INVALID_TOKEN"}, room=sid)
        return
    await sio.emit("device_connected", {"ok": True, "device_id": device_id, "message": "WebSocket 已认证"}, room=sid)
    state.push_log("info", f"设备 WebSocket 已认证: {device_id}")


@sio.on("heartbeat")
async def on_device_heartbeat(sid, data=None):
    device_id = (data or {}).get("device_id")
    now = float((data or {}).get("timestamp") or time.time())
    with state._device_lock:
        device = state.devices.get(device_id)
        if device:
            device["last_heartbeat"] = now
            device["status"] = "online"
    await sio.emit("heartbeat_ack", {"device_id": device_id, "timestamp": time.time()}, room=sid)


@sio.on("device_state")
async def on_device_state(sid, data=None):
    device_id = (data or {}).get("device_id")
    if not device_id:
        await sio.emit("device_state_ack", {"ok": False, "error": "device_id 不能为空", "code": "MISSING_FIELDS"}, room=sid)
        return
    now = float((data or {}).get("timestamp") or time.time())
    with state._device_lock:
        if device_id not in state.devices:
            await sio.emit("device_state_ack", {"ok": False, "device_id": device_id, "error": "设备未注册", "code": "DEVICE_NOT_FOUND"}, room=sid)
            return
        stored = state.devices[device_id]
        stored["last_heartbeat"] = now
        stored["status"] = "online"
        stored["state"] = {**stored.get("state", {}), **(data or {}), "timestamp": now}
        device = dict(stored)
    _sync_device_to_world(device)
    await sio.emit("device_state_ack", {"ok": True, "device_id": device_id}, room=sid)


@sio.on("device_sensor")
async def on_device_sensor(sid, data=None):
    device_id = (data or {}).get("device_id")
    if not device_id:
        await sio.emit("device_sensor_ack", {"ok": False, "error": "device_id 不能为空", "code": "MISSING_FIELDS"}, room=sid)
        return
    payload = dict(data or {})
    payload["timestamp"] = float(payload.get("timestamp") or time.time())
    with state._device_lock:
        if device_id not in state.devices:
            await sio.emit("device_sensor_ack", {"ok": False, "device_id": device_id, "error": "设备未注册", "code": "DEVICE_NOT_FOUND"}, room=sid)
            return
        stored = state.devices[device_id]
        stored["last_heartbeat"] = payload["timestamp"]
        stored["latest_sensor"] = payload
    await sio.emit("device_sensor_ack", {"ok": True, "device_id": device_id}, room=sid)


@sio.on("action_result")
async def on_device_action_result(sid, data=None):
    """Receive action execution result from a protocol device."""
    state.push_log("info", f"设备动作回报: {(data or {}).get('device_id')}:{(data or {}).get('action_id')}", {"device_action_result": data or {}})
    await sio.emit("action_result_ack", {"ok": True, "action_id": (data or {}).get("action_id")}, room=sid)
