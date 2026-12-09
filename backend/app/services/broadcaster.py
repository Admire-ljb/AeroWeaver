"""世界状态定时推送（server.py L6327-6331 平移；二期自线程迁移到事件循环）。"""

import asyncio
import logging
import os

logger = logging.getLogger(__name__)

from app.state import state
from app.compat.emit import emit

_handle = None  # spawn_task 返回的 concurrent Future，停机期 cancel


def start() -> None:
    """startup 钩子调用：把广播循环投到主事件循环。"""
    global _handle
    from app.compat.loop import spawn_task

    _handle = spawn_task(broadcast_loop(), name="world-state-broadcaster")


def stop() -> None:
    """shutdown 钩子调用。"""
    global _handle
    if _handle is not None:
        _handle.cancel()
        _handle = None


async def broadcast_loop():
    """每 2 秒广播一次 world_state（非 mock/airsim 适配器才发，L6330 条件）。"""
    while True:
        await asyncio.sleep(2)
        if state.initialized and os.getenv("SIM_ADAPTER", "mock").lower() not in {"mock", "airsim", "airsim_physics"}:
            emit("world_state", state.get_world_snapshot())
