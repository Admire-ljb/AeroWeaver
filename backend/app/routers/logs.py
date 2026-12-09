"""日志缓冲路由（server.py L2985-2989 平移）。"""

from __future__ import annotations

from fastapi import APIRouter

from app.state import state
from app.routers.common import jsonify

router = APIRouter()


@router.get("/api/logs")
def api_logs():
    """返回最近的日志缓冲。"""
    with state._log_lock:
        return jsonify(state.log_buffer[-100:])
