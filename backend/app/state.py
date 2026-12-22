"""应用全局状态（自 server.py L108-218 原样平移）。

state 单例贯穿整个后端：server.py 的服务/路由/事件以及经注入拿到引用的
sead、mock_task_api 等模块都读写它。一期迁移保持字段与方法行为不变，
仅 push_log 的广播改走 app.compat.emit。
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Optional

from brain.uav_agent_context import UAVAgentContextStore
from brain.mission_progress import MissionProgressTracker

from app.compat.emit import emit

# ── 机队规模持久化（server.py L51-76 平移）──────────────────────────────────
_FLEET_STATE_PATH = os.environ.get(
    "AEROWEAVER_FLEET_STATE_PATH",
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        ".aeroweaver_fleet.json",
    ),
)
_AIRSIM_POOL_SIZE = max(1, min(int(os.getenv("AEROWEAVER_AIRSIM_POOL_SIZE", "10")), 12))


def _load_persisted_fleet_count() -> int:
    default = int(os.getenv("AEROWEAVER_UAV_COUNT", "4"))
    try:
        with open(_FLEET_STATE_PATH, "r", encoding="utf-8") as handle:
            default = int((json.load(handle) or {}).get("active_count", default))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        pass
    return max(1, min(default, _AIRSIM_POOL_SIZE))


def _persist_fleet_count(count: int) -> None:
    payload = {
        "active_count": max(1, min(int(count), _AIRSIM_POOL_SIZE)),
        "pool_size": _AIRSIM_POOL_SIZE,
        "updated_at": time.time(),
    }
    temp_path = f"{_FLEET_STATE_PATH}.tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(temp_path, _FLEET_STATE_PATH)


# ── 全局状态（server.py L112-216 平移）──────────────────────────────────────
class AppState:
    """应用全局状态，单例。"""

    def __init__(self):
        self.mode: str = "manual"          # "manual" | "ai"
        self.is_executing: bool = False    # AI/plan-level execution state
        self.executing_robots: set[str] = set()
        self._execution_lock = threading.Lock()
        self._mode_lock = threading.Lock()
        self.current_robot: str = "UAV_1"  # 当前选中的机器人
        self._desired_airsim_fleet_count: int = _load_persisted_fleet_count()

        # 核心模块（延迟初始化）
        # robot_registries: {robot_id → SkillRegistry}  每台机器人独立注册表，技能执行历史互不干扰
        self.robot_registries: dict = {}
        self.world_model = None
        self.episodic_memory = None
        self.skill_memory = None
        self.runtime = None
        self.initialized: bool = False
        self.adapter_restarting: bool = False  # 计划内重启适配器期间静音遥测自动重连
        self.experience_store = None  # VectorStore 单例，用于经验检索
        self.swarm_experience_memory = None  # Shared multi-UAV outcome/vote/trace memory

        # 传感器桥接
        self.sensor_bridge = None

        # AI 模式线程
        self._ai_stop_event = threading.Event()
        self._current_agent_loop = None  # 当前运行的 AgentLoop 实例
        self.agent_contexts = UAVAgentContextStore()
        self.mission_progress = MissionProgressTracker()

        # 通用设备协议状态（docs/DEVICE_PROTOCOL.md）
        # devices: device_id -> registered metadata/runtime state
        self.devices: dict = {}
        self.device_tokens: dict = {}
        self.device_sids: dict = {}
        self._device_lock = threading.Lock()

        # 执行日志缓冲（最多保留 200 条）
        self.log_buffer: list[dict] = []
        self._log_lock = threading.Lock()

    def try_begin_robot_execution(self, robot_id: str) -> bool:
        """Reserve one robot while allowing other robots to run concurrently."""
        reserved, _ = self.try_begin_robot_executions([robot_id])
        return reserved

    def try_begin_robot_executions(self, robot_ids) -> tuple[bool, list[str]]:
        """Atomically reserve all robots needed by a single or swarm skill."""
        requested = list(dict.fromkeys(str(item) for item in robot_ids if str(item)))
        with self._execution_lock:
            busy = sorted(set(requested) & self.executing_robots)
            if busy:
                return False, busy
            self.executing_robots.update(requested)
            return True, []

    def end_robot_execution(self, robot_id: str) -> None:
        self.end_robot_executions([robot_id])

    def end_robot_executions(self, robot_ids) -> None:
        with self._execution_lock:
            self.executing_robots.difference_update(str(item) for item in robot_ids)

    def executing_robot_snapshot(self) -> list[str]:
        with self._execution_lock:
            return sorted(self.executing_robots)

    def is_robot_executing(self, robot_id: str) -> bool:
        with self._execution_lock:
            return robot_id in self.executing_robots

    def push_log(self, level: str, msg: str, extra: dict = None):
        """追加日志并通过 WebSocket 广播（广播改走 app.compat.emit）。"""
        entry = {
            "ts": round(time.time() * 1000),
            "level": level,
            "msg": msg,
            **(extra or {}),
        }
        with self._log_lock:
            self.log_buffer.append(entry)
            if len(self.log_buffer) > 200:
                self.log_buffer.pop(0)
        emit("log", entry)

    def get_world_snapshot(self) -> dict:
        """返回当前世界状态（轻量版，供前端轮询/推送）。"""
        if not self.world_model:
            return {"robots": {}, "targets": []}
        state = self.world_model.get_world_state()
        from adapters.adapter_manager import get_adapter
        adapter = get_adapter()
        task = getattr(adapter, "mock_task", None)
        return {
            "robots": state.get("robots", {}),
            "targets": state.get("targets", []),
            # 交战投影（谁在打谁+相位）：与 robots/targets 同源下发，态势页画瞄线。
            "engagements": state.get("engagements", []),
            "sim": state.get("sim", {}),
            "timestamp": state.get("timestamp", 0),
            "mock_task": task.snapshot() if task else None,
        }


state = AppState()
# server.py L217-218 的模块级锁（机队同步 / 适配器重连）
_fleet_sync_lock = threading.Lock()
_adapter_reconnect_lock = threading.Lock()


def _adapter_connected(adapter) -> bool:
    """Return adapter connection state for method/property style adapters."""
    if adapter is None:
        return False
    connected = getattr(adapter, "is_connected", False)
    try:
        return bool(connected() if callable(connected) else connected)
    except Exception:
        return False
