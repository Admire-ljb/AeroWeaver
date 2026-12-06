"""模式切换与日志路由（server.py L2970-2989 平移）。"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.services.mode import _set_operation_mode
from app.routers.common import jsonify

router = APIRouter()


class ModeRequest(BaseModel):
    mode: str = "manual"


@router.post("/api/mode")
def api_set_mode(payload: ModeRequest = ModeRequest()):
    """切换 manual / ai 模式。"""
    result = _set_operation_mode(str(payload.mode))
    return jsonify(result, (200 if result.get("ok") else 400))
