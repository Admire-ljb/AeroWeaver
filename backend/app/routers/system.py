"""系统级路由：init / status / fleet（server.py L2264-2458 平移）。"""

from __future__ import annotations

import threading

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel

from app.state import state
from app.services.catalog import _get_system_status
from app.services.init_service import _do_init
from app.services.fleet import get_fleet_overview, handle_fleet_sync
from app.routers.common import jsonify

router = APIRouter()


class FleetSyncRequest(BaseModel):
    """POST /api/fleet 请求体；数量越界由服务层既有 clamp 处理。"""

    count: int = 1
    fleet: list = []
    positions: list = []


@router.post("/api/init")
def api_init():
    """初始化系统（异步，通过 WebSocket 推送进度）。"""
    if state.initialized:
        return jsonify({"ok": True, "msg": "系统已初始化"})
    t = threading.Thread(target=_do_init, daemon=True)
    t.start()
    return jsonify({"ok": True, "msg": "初始化中，请监听 WebSocket log 事件"})


@router.get(
    "/api/status",
    tags=["系统状态与实时态势"],
    summary="查询后端初始化状态、运行模式与仿真适配器",
)
def api_status():
    """返回系统是否已初始化、当前控制模式（ai/manual）、仿真适配器（afsim/mock）及正在执行的无人机列表。"""
    return jsonify(_get_system_status())


@router.api_route("/api/fleet", methods=["GET", "POST"])
def api_fleet(request: Request, payload: FleetSyncRequest = FleetSyncRequest()):
    """Read or synchronize the active UAV fleet."""
    if request.method == "GET":
        return jsonify(get_fleet_overview())
    body, status_code = handle_fleet_sync(payload.model_dump())
    return jsonify(body, status_code)
