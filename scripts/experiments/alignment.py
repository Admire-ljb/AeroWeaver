"""录制目录 ↔ mission_id 对齐（实验一 / 实验二共用，避免两份重复实现）。

录制 manifest 由适配器在任务启动时打上 mission_id（`AfsimRecorder.set_mission`）。
注意其语义边界：
  * 一个适配器连接 = 一个录制目录；同一仿真实例上连跑多轮时，manifest 只保留
    **最新** mission_id → 复用仿真（--allow-sim-reuse）时多轮会指向同一目录；
  * 录制关闭（AEROWEAVER_AFSIM_RECORD=0）时目录不存在，状态如实记 disabled。

因此返回的是结构化状态而非"空字符串碰运气"：
    {"dir": str, "status": "ok" | "not-found" | "disabled" | "no-mission-id"}
"""

from __future__ import annotations

import json
import os
from pathlib import Path

STATUS_OK = "ok"
STATUS_NOT_FOUND = "not-found"
STATUS_DISABLED = "disabled"
STATUS_NO_MISSION = "no-mission-id"


def find_recording(record_root: str | os.PathLike, mission_id: str) -> dict:
    """按 mission_id 反查 AFSIM 录制目录（只读扫描 manifest）。"""
    mission = str(mission_id or "")
    root = Path(record_root)
    if not mission:
        return {"dir": "", "status": STATUS_NO_MISSION}
    if not root.is_dir():
        return {"dir": "", "status": STATUS_DISABLED}
    for manifest in sorted(root.glob("*/manifest.json")):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except Exception:                                     # noqa: BLE001
            continue
        if str(data.get("mission_id") or "") == mission:
            return {"dir": str(manifest.parent), "status": STATUS_OK}
    return {"dir": "", "status": STATUS_NOT_FOUND}


def shared_recordings(dirs: list[str]) -> dict[str, list[int]]:
    """同一个录制目录被多轮命中 → 说明这几轮混在一份录制里（不可当作独立数据）。"""
    seen: dict[str, list[int]] = {}
    for index, directory in enumerate(dirs, start=1):
        if directory:
            seen.setdefault(directory, []).append(index)
    return {directory: rounds for directory, rounds in seen.items() if len(rounds) > 1}
