"""运行模式切换（server.py L2946-2967 平移）。

REST /api/mode 与 Socket.IO set_mode 事件共用这一权威切换入口。
"""

from __future__ import annotations

from app.state import state
from app.compat.emit import emit
from app.services.catalog import _get_system_status


def _set_operation_mode(new_mode: str, reason: str = "") -> dict:
    """Apply one authoritative mode transition for REST and Socket.IO callers."""
    if new_mode not in ("manual", "ai"):
        return {"ok": False, "msg": "mode 必须是 manual 或 ai"}

    with state._mode_lock:
        previous = state.mode
        state.mode = new_mode
        if new_mode == "manual":
            state._ai_stop_event.set()
            # 任务运行边界的清理在 task_runner 中定义（步骤 4 落位后生效）
            from app.services.task_runner import _clear_mission_operating_bounds
            _clear_mission_operating_bounds()
        else:
            state._ai_stop_event.clear()

    emit("system_status", _get_system_status())
    if previous != new_mode:
        if new_mode == "manual":
            state.push_log("info", "已切换到手动模式，UAV Agent 自主执行已停止")
        else:
            suffix = f"：{reason}" if reason else ""
            state.push_log("info", f"已切换到自主模式，控制权归属各 UAV Agent{suffix}")
    return {"ok": True, "mode": state.mode, "changed": previous != new_mode}
