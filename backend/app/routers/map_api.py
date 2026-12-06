"""世界地图地标路由（server.py L6498-6517 平移）。"""

from __future__ import annotations

import os

from fastapi import APIRouter

from app.routers.common import jsonify

router = APIRouter()

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@router.get("/api/map/landmarks")
def api_map_landmarks():
    """返回 WORLD_MAP.md 中的地标列表 (NED 坐标)"""
    import re as _re
    map_path = os.path.join(_BACKEND_DIR, "robot_profile", "WORLD_MAP.md")
    landmarks = []
    if os.path.exists(map_path):
        text = open(map_path, "r", encoding="utf-8").read()
        # 解析表格行: | name | (n, e) | desc |
        for m in _re.finditer(r"\|\s*(.+?)\s*\|\s*\((-?[\d.]+),\s*(-?[\d.]+)\)\s*\|\s*(.+?)\s*\|", text):
            name = m.group(1).strip().strip("|").strip()
            if name in ("物体", "地标", "---", ""):
                continue
            landmarks.append({
                "name": name,
                "n": float(m.group(2)),
                "e": float(m.group(3)),
                "desc": m.group(4).strip(),
            })
    return jsonify({"landmarks": landmarks})
