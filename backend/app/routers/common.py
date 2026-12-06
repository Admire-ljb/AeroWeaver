"""路由层公共工具。"""

from __future__ import annotations

from fastapi.responses import JSONResponse


def jsonify(_payload=None, status_code: int = 200, **kw):
    """flask jsonify 兼容：保留 (响应体, 状态码) 语义，响应 JSON 形状不变。

    用法与旧版一致：``jsonify({...})``、``jsonify({...}, 404)``、``jsonify(ok=False)``。
    """
    content = kw if _payload is None else _payload
    return JSONResponse(status_code=status_code, content=content)
