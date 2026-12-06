"""后台线程 helper。

替代 flask-socketio 的 ``socketio.start_background_task(fn, *args)``——
迁移后所有后台工作仍与旧版一致地跑在 daemon 线程里（一期不引入 asyncio 化），
线程内的推送统一走 ``app.compat.emit.emit``。
"""

from __future__ import annotations

import threading


def spawn_thread(name, target, *args, daemon=True, **kwargs):
    """启动 daemon 线程并返回 Thread 对象（等价于旧版 start_background_task）。"""
    thread = threading.Thread(
        target=target, name=name, args=args, kwargs=kwargs, daemon=daemon
    )
    thread.start()
    return thread
