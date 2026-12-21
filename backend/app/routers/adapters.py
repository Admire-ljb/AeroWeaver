"""仿真适配器路由（server.py L2461-2584 平移）。"""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter
from pydantic import BaseModel

logger = logging.getLogger(__name__)

from app.state import state, _adapter_connected
from app.compat.emit import emit
from app.services.sensor_streams import _pixel_streaming_config, _start_airsim_camera_stream
from app.services.registries import _refresh_robot_skill_profiles
from app.services.catalog import _get_skill_catalog, _get_system_status
from app.routers.common import jsonify

router = APIRouter()


class AdapterConnectRequest(BaseModel):
    adapter: str = "airsim"
    host: str = ""
    port: int | None = None


@router.get("/api/adapter/status")
def api_adapter_status():
    """Return the active control adapter status.

    This endpoint is intentionally separate from Gazebo sensor status: camera/LiDAR
    frames can be healthy while the flight-control adapter is disconnected. The UI
    and quickstart use this to avoid mistaking mock control for real PX4 control.
    """
    try:
        from adapters.adapter_manager import get_adapter
        adapter = get_adapter()
        if adapter is None:
            return jsonify({"ok": False, "adapter": None, "connected": False, "error": "adapter not initialized"})
        payload = {
            "ok": _adapter_connected(adapter),
            "adapter": getattr(adapter, "name", adapter.__class__.__name__),
            "description": getattr(adapter, "description", ""),
            "connected": _adapter_connected(adapter),
        }
        if str(payload["adapter"]).lower() in {"airsim", "airsim_openfly", "airsim_physics"}:
            payload["host"] = getattr(adapter, "_airsim_host", os.getenv("AIRSIM_HOST", "127.0.0.1"))
            payload["port"] = int(getattr(adapter, "_airsim_port", os.getenv("AIRSIM_PORT", "41451")))
            payload["connection"] = f"{payload['host']}:{payload['port']}"
        payload["pixel_streaming"] = _pixel_streaming_config()
        try:
            st = adapter.get_state()
            if st is None:
                payload["state"] = None
            else:
                payload["state"] = {
                    "armed": bool(st.armed),
                    "in_air": bool(st.in_air),
                    "mode": st.mode,
                    "position_ned": [st.position_ned.north, st.position_ned.east, st.position_ned.down] if st.position_ned else None,
                    "battery_percent": st.battery_percent,
                }
        except Exception as e:
            payload["state_error"] = str(e)
        return jsonify(payload)
    except Exception as e:
        return jsonify({"ok": False, "connected": False, "error": str(e)}, 500)


@router.post("/api/adapter/disconnect")
def api_adapter_disconnect():
    """Gracefully disconnect adapters before stopping the simulation stack.

    This closes the AFSIM recorder so manifest.json is finalized with
    status="closed" and files_closed=true before the backend process exits.
    """
    from adapters.adapter_manager import get_all_adapters

    disconnected = 0
    errors: list[str] = []
    for adapter in get_all_adapters():
        try:
            adapter.disconnect()
            disconnected += 1
        except Exception as exc:                              # noqa: BLE001
            errors.append(f"{getattr(adapter, 'name', adapter.__class__.__name__)}: {exc}")
    return jsonify({
        "ok": not errors,
        "disconnected": disconnected,
        "errors": errors,
    }, 200 if not errors else 500)


@router.post("/api/adapter/reconnect")
def api_adapter_reconnect():
    """Recreate the active adapter without restarting the backend process."""
    from adapters.adapter_manager import get_primary_adapter, switch_adapter

    adapter = get_primary_adapter()
    adapter_type = getattr(adapter, "name", "") or os.environ.get("SIM_ADAPTER", "")
    if not adapter_type:
        return jsonify({"ok": False, "error": "no active adapter"}, 409)
    try:
        ok = switch_adapter(adapter_type, connection_str="", timeout=30.0)
    except Exception as exc:                                  # noqa: BLE001
        logger.exception("Failed to reconnect adapter")
        return jsonify({"ok": False, "error": str(exc)}, 500)
    refreshed = get_primary_adapter()
    connected = _adapter_connected(refreshed)
    return jsonify({
        "ok": bool(ok and connected),
        "adapter": adapter_type,
        "connected": connected,
    }, 200 if (ok and connected) else 502)


@router.post("/api/adapter/connect")
def api_adapter_connect(payload: AdapterConnectRequest = AdapterConnectRequest()):
    """Explicitly switch between the default mock runtime and a UE4 AirSim backend."""
    if not state.initialized:
        return jsonify({"ok": False, "error": "Initialize the system before selecting a simulator"}, 409)
    if state.is_executing or state.executing_robot_snapshot():
        return jsonify({"ok": False, "error": "Stop the active mission before switching simulators"}, 409)

    data = payload.model_dump()
    requested = str(data.get("adapter") or "airsim").strip().lower()
    if requested not in {"mock", "airsim"}:
        return jsonify({"ok": False, "error": "adapter must be mock or airsim"}, 400)

    from adapters.adapter_manager import get_primary_adapter, switch_adapter

    if requested == "mock":
        try:
            ok = switch_adapter("mock", connection_str="mock://", timeout=5)
        except Exception as exc:
            ok = False
            error = str(exc)
        if not ok:
            return jsonify({"ok": False, "error": locals().get("error", "Mock adapter connection failed")}, 502)
        os.environ["SIM_ADAPTER"] = "mock"
        _refresh_robot_skill_profiles("mock")
        emit("world_state", state.get_world_snapshot())
        emit("skill_catalog", _get_skill_catalog())
        emit("system_status", _get_system_status())
        state.push_log("success", "Switched to MPE-style mock runtime")
        return jsonify({"ok": True, "adapter": "mock", "connected": True})

    host = str(data.get("host") or "").strip()
    if not host or len(host) > 253:
        return jsonify({"ok": False, "error": "Enter a valid UE4/AirSim host or IP address"}, 400)
    if any(ord(char) < 33 for char in host) or any(char in host for char in ("/", "?", "#", ":")) or "\\" in host:
        return jsonify({"ok": False, "error": "Host must be an IP address or hostname without a URL path"}, 400)
    try:
        port = int(data.get("port", os.getenv("AIRSIM_PORT", "41451")))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "AirSim port must be an integer"}, 400)
    if not 1 <= port <= 65535:
        return jsonify({"ok": False, "error": "AirSim port must be between 1 and 65535"}, 400)

    connection = f"{host}:{port}"
    try:
        ok = switch_adapter("airsim", connection_str=connection, timeout=15)
        error = "" if ok else "AirSim did not accept the RPC connection"
    except Exception as exc:
        ok = False
        error = str(exc)

    if not ok:
        try:
            switch_adapter("mock", connection_str="mock://", timeout=5)
            os.environ["SIM_ADAPTER"] = "mock"
            _refresh_robot_skill_profiles("mock")
            emit("world_state", state.get_world_snapshot())
            emit("skill_catalog", _get_skill_catalog())
        except Exception:
            logger.exception("Failed to restore mock adapter after AirSim connection failure")
        state.push_log("warning", f"AirSim connection failed for {host}:{port}; mock runtime retained")
        return jsonify({"ok": False, "adapter": "mock", "connected": True, "error": error}, 502)

    os.environ["SIM_ADAPTER"] = "airsim"
    os.environ["AIRSIM_HOST"] = host
    os.environ["AIRSIM_PORT"] = str(port)
    adapter = get_primary_adapter()
    _refresh_robot_skill_profiles(getattr(adapter, "name", "airsim"))
    _start_airsim_camera_stream()
    emit("world_state", state.get_world_snapshot())
    emit("skill_catalog", _get_skill_catalog())
    emit("system_status", _get_system_status())
    state.push_log("success", f"AirSim connected at {host}:{port}; UE4 backend is active")
    return jsonify({
        "ok": True,
        "adapter": getattr(adapter, "name", "airsim"),
        "connected": _adapter_connected(adapter),
        "host": host,
        "port": port,
    })
