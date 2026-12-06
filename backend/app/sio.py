"""Socket.IO ASGI 服务（替代 flask-socketio 的 SocketIO 实例）。

协议不变：前端 socket.io-client 4.x 依旧连 ``/socket.io``（经 vite 代理到
本服务），default namespace "/"，事件名与负载与旧版完全一致。
"""

from __future__ import annotations

import socketio

from app.compat import emit as _emit_compat

sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins="*",
    logger=False,
    engineio_logger=False,
)

# 让 compat.emit 拿到 AsyncServer 实例（任意线程可广播）
_emit_compat.bind_server(sio)


def register_events() -> None:
    """注册全部 19 个 Socket.IO 事件 handler（import 副作用完成 @sio.on 装饰）。"""
    from app.events import device_events, ui_events  # noqa: F401


register_events()
