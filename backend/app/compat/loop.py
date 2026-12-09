"""主事件循环调度桥：让 daemon 线程把协程投递到 uvicorn 主循环执行。

- ``submit_loop(coro) -> concurrent.futures.Future``：``.result()/.done()/.cancel()``
  与 ThreadPoolExecutor 的 Future 同名同语义（有意为之——mock 任务的 pending
  轮询代码可零改动换实现）；
- ``spawn_task(coro)``：fire-and-forget，供常驻循环（遥测/broadcaster）使用；
- 无主循环（pytest / 停机期）时 ``submit_loop`` 回退为 ``asyncio.run`` 就地执行，
  包装成已完成 Future，保证测试与停机期的确定性。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading

logger = logging.getLogger(__name__)

_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    """startup 钩子调用（与 app.compat.emit.bind_loop 同时绑定）。"""
    global _loop
    with _loop_lock:
        _loop = loop


def get_loop() -> asyncio.AbstractEventLoop | None:
    return _loop


def _loop_usable() -> bool:
    return _loop is not None and not _loop.is_closed()


def _log_task_done(future: concurrent.futures.Future) -> None:
    exc = future.exception()
    if exc is not None and not isinstance(exc, asyncio.CancelledError):
        logger.error("后台协程任务异常: %s: %s", type(exc).__name__, exc)


def submit_loop(coro) -> concurrent.futures.Future:
    """把协程投递到主事件循环，返回 concurrent Future。

    主循环不可用时回退：在当前线程 ``asyncio.run`` 就地执行并包装成
    已完成 Future（同步调用方语义不变，测试无需事件循环）。
    """
    if _loop_usable():
        try:
            return asyncio.run_coroutine_threadsafe(coro, _loop)
        except RuntimeError:
            pass  # 循环正在关闭：走回退
    future: concurrent.futures.Future = concurrent.futures.Future()
    try:
        future.set_result(asyncio.run(coro))
    except BaseException as exc:  # noqa: BLE001 - 异常原样交给 Future
        future.set_exception(exc)
    return future


def spawn_task(coro, name: str | None = None) -> concurrent.futures.Future | None:
    """fire-and-forget：把常驻协程（遥测/broadcaster）投到主循环。

    返回 concurrent Future 供停机期 ``cancel()``；无主循环时返回 None。
    """
    if not _loop_usable():
        logger.warning("spawn_task(%s) 丢弃：主事件循环不可用", name or coro)
        return None
    try:
        future = asyncio.run_coroutine_threadsafe(coro, _loop)
    except RuntimeError:
        return None
    if name:
        logger.info("常驻协程已启动: %s", name)
    future.add_done_callback(_log_task_done)
    return future
