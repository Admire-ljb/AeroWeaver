"""线程安全的 Socket.IO 广播兼容层。

迁移前：flask-socketio 的 ``socketio.emit(...)``（threading 模式）可以从任意
线程直接调用，散布在 server.py 的 17 个后台线程、REST 路由，以及
skills/cognitive_skills、sead hooks、state.push_log 等 124+ 个调用点。

迁移后底层换成 python-socketio 的 AsyncServer（asgi 模式），``emit`` 是协程。
本模块把这一差异收口成一个与旧签名兼容的同步函数：

- 任意线程（路由线程池 / daemon 线程 / 技能模块）统一改调 ``emit``；
- 应用启动时把主事件循环绑定进来（``bind_loop``），工作线程的 emit 通过
  ``run_coroutine_threadsafe`` 调度到主循环执行；
- 事件循环线程内调用时退化为 ``ensure_future``，避免同线程重复调度；
- 应用停机后静默丢弃，与旧版"推送失败"的行为一致。
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

logger = logging.getLogger(__name__)

_server = None          # socketio.AsyncServer 实例，app.sio 启动时注入
_main_loop = None       # 主事件循环引用，startup 时绑定
_shutting_down = False  # shutdown 后丢弃新 emit


def bind_server(server) -> None:
    """注入 AsyncServer 实例（app.sio 模块加载时调用）。"""
    global _server
    _server = server


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    """注入主事件循环（startup 钩子调用，供工作线程调度）。"""
    global _main_loop
    _main_loop = loop


def shutdown() -> None:
    """应用停机：此后线程内的 emit 静默丢弃。"""
    global _shutting_down
    _shutting_down = True


async def _emit_coro(event, data, room):
    if room is not None:
        await _server.emit(event, data, room=room)
    else:
        await _server.emit(event, data)


def emit(event, data=None, room=None, to=None, **_ignored):
    """线程安全广播，签名兼容 flask-socketio 的 ``SocketIO.emit``。

    ``to=`` 与 ``room=`` 互为别名（与 flask-socketio 语义一致）；
    不带 room 即全命名空间广播。
    """
    if _server is None or _shutting_down:
        return
    target_room = room if room is not None else to
    coro = _emit_coro(event, data, target_room)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # 工作线程（路由线程池 / daemon 线程 / 技能模块）：调度到主循环
        if _main_loop is None or _main_loop.is_closed():
            logger.debug("emit(%s) 丢弃：主事件循环不可用", event)
            return
        try:
            asyncio.run_coroutine_threadsafe(coro, _main_loop)
        except RuntimeError:
            logger.debug("emit(%s) 丢弃：调度失败", event)
    else:
        # 已在事件循环线程内
        asyncio.ensure_future(coro)


# 对象形态的 emit 句柄：供期望拿到 "socketio 实例"（有 .emit 方法）的注入方
# 使用，例如 perception.passive_perception.PassivePerception(socketio=...)。
emit_proxy = SimpleNamespace(emit=emit)
