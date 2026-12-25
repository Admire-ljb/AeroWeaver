"""app/mcp_server.py — AeroWeaver 指挥侧 MCP Server（四类工具组的第一批）。

四类工具组（按消费领域划分，同一端点 /mcp 下用工具名前缀区分）：
  commander_*  大模型应用侧：看态势 + 下命令（本批 8 个）
  platform_*   AFSIM 侧：飞机状态 / 几何 / 传感器 / 裁决 —— 全部只读（后续批次）
  sim_*        仿真侧：仿真时间状态；回放为待建新能力（后续批次）
  query_*      A04 只读查询：实体/分组状态、指令回执（内核 app/a04_query_service.py）
  ue_*         UE 侧：图像数据（包装 sensors.py 中继；条件成熟后入组）

三条铁律（与设计文档第十章一致）：
  1) 指令工具只吃枚举/ID，薄封装既有入口（task_runner._run_commander_input /
     confirm_sead_pending / sead.runtime.run_agent_input）——确定性校验、人在回路
     确认门、日志、界面气泡全部沿用，不另开第二条指令通路；
  2) 通道层（fly_to / release / call_script / 事件流）与步骤层（终端加速 / 抵近 /
     撞击）永不对外——几何与时序归黑板与行为树；
  3) 交战裁决是仿真事实（KILLED 事件驱动写黑板），只读暴露，不做成可调用工具。

MCP 来源的每条动作都带 [MCP] 前缀日志：审计上与界面操作同构。
"""

from __future__ import annotations

import threading
from typing import Any

from mcp.server.fastmcp import FastMCP

from app import a04_query_service

mcp = FastMCP(
    "aeroweaver",
    streamable_http_path="/",   # 由 main.py mount 到 /mcp，子应用内路由取根
)

# 跟进命令枚举 → 规范词（与 classify_followup 词组一一对应；规范词走 socket 同款
# 通路 run_commander_input，黑板改写/逐机航路/回复文本/日志全部一致）。
_ORDER_WORDS = {
    "CLEARANCE": "清场",
    "HOLD": "暂停",
    "RTB": "返航",
    "ABORT": "中止",
    "STATUS": "汇报战况",
}


def _source_log(tool: str, detail: str = "") -> None:
    """MCP 来源标记：每条动作一条 [MCP] 前缀日志，界面与日志可追溯。"""
    try:
        from app.state import state
        state.push_log("info", f"[MCP] {tool}" + (f"：{detail}" if detail else ""))
    except Exception:
        pass


def _sead_mission():
    """当前 DEAD 任务黑板；AFSIM 适配器未激活时返回 None。"""
    from adapters.adapter_manager import get_primary_adapter
    return getattr(get_primary_adapter(), "mission", None)


# ══ commander_*：大模型应用侧（第一批）══════════════════════════════════════
@mcp.tool()
def commander_get_situation() -> dict:
    """全队态势快照：机队（位置/速度/航向/角色/存活）、红方目标（存活/已摧毁·战果归属）、交战投影（谁在打谁+相位）、仿真状态。只读。"""
    _source_log("commander_get_situation")
    from app.state import state
    return {"ok": True, "world": state.get_world_snapshot()}


@mcp.tool()
def commander_get_mission_state() -> dict:
    """任务黑板摘要：交战规则（清场/暂停/返航）、认领与毁伤登记汇总、战况事实文本、待确认的任务方案（如有）。只读。"""
    _source_log("commander_get_mission_state")
    from sead.runtime import _facts_text, pending_plan_snapshot
    sead = _sead_mission()
    if sead is None:
        return {"ok": False, "error": "DEAD 任务黑板不存在（AFSIM 适配器未激活）"}
    info = sead.summary()
    return {
        "ok": True,
        "summary": info,
        "facts": _facts_text(info, sead),
        "pending_plan": pending_plan_snapshot(),
    }


@mcp.tool()
def commander_get_agent_context(robot_id: str | None = None) -> dict:
    """每机技能上下文：受领子任务、技能计划、执行状态（与网页"技能"页签同源）。robot_id 缺省返回全队。只读。"""
    _source_log("commander_get_agent_context", robot_id or "全部")
    from sead import agent_ctx
    snapshots = agent_ctx.all_snapshots()
    if robot_id:
        key = str(robot_id).upper().replace("-", "_")
        snapshots = {k: v for k, v in snapshots.items() if k == key}
    return {"ok": True, "agents": snapshots}


@mcp.tool()
def commander_get_events(limit: int = 50, kind: str | None = None) -> dict:
    """任务事件流水尾部（指令/毁伤/传感器等，带仿真时刻）。kind 可选过滤；limit 上限 200。只读。"""
    _source_log("commander_get_events", f"limit={limit} kind={kind or '全部'}")
    sead = _sead_mission()
    if sead is None:
        return {"ok": False, "error": "DEAD 任务黑板不存在（AFSIM 适配器未激活）"}
    return {"ok": True, "events": sead.events_tail(limit=limit, kind=kind)}


@mcp.tool()
def commander_issue_mission(message: str) -> dict:
    """下发全局 DEAD 任务（自然语言一句话）。走 AI智能参谋既有通路：任务分解生成后
    进入待确认槽（人在回路），须再调 commander_confirm_mission(approved=true) 才执行。
    本调用立即受理返回（参谋分解耗时约 15~30s，经 commander_get_mission_state 轮询）。"""
    _source_log("commander_issue_mission", str(message or "")[:80])
    text = str(message or "").strip()
    if not text:
        return {"ok": False, "error": "任务指令不能为空"}
    from app.services import task_runner
    threading.Thread(
        target=task_runner._run_commander_input, args=(text, text, "auto", ""),
        daemon=True, name="mcp-commander-input").start()
    return {
        "ok": True,
        "accepted": True,
        "note": "任务分解生成后进入待确认槽；commander_get_mission_state 的 pending_plan "
                "非空即就绪，commander_confirm_mission(approved=true) 后才开始执行。",
    }


@mcp.tool()
def commander_confirm_mission(approved: bool, plan_id: str = "") -> dict:
    """确认或取消指定任务分解；plan_id 为空时兼容当前槽，旧卡 id 不会误确认新方案。"""
    _source_log("commander_confirm_mission", "approved" if approved else "cancelled")
    from app.services import task_runner
    task_runner.confirm_sead_pending(bool(approved), sid="", plan_id=str(plan_id or ""))
    return {"ok": True, "approved": bool(approved),
            "note": "确认后任务开始执行；取消后槽清空。槽空时后端会诚实回执。"}


@mcp.tool()
def commander_issue_order(order: str) -> dict:
    """任务中跟进命令（枚举，确定性执行）：CLEARANCE=清场（允许战斗机开火）/ HOLD=暂停
    （禁火不禁飞）/ RTB=返航（全体飞回出生空域）/ ABORT=中止（恢复默认待机航线）/
    STATUS=汇报战况。映射到与界面完全相同的黑板动作与回复。"""
    word = _ORDER_WORDS.get(str(order or "").strip().upper())
    if word is None:
        return {"ok": False, "error": f"order 必须是 {' | '.join(_ORDER_WORDS)} 之一"}
    _source_log("commander_issue_order", f"{order} → {word}")
    from app.services import task_runner
    task_runner._run_commander_input(word, word, "auto", "")
    return {"ok": True, "order": str(order).strip().upper(), "canonical": word}


@mcp.tool()
def commander_recall_robot(robot_id: str) -> dict:
    """单机返航：指定飞机（UAV_1~8，接受 UAV-1 写法）飞回出生空域，其余飞机不受影响。
    与界面单机"返航"同一条通路；清场/暂停类交战规则无单机 API，不在此列。"""
    key = str(robot_id or "").upper().replace("-", "_")
    from sead import doctrine
    if key not in doctrine.ROSTER:
        return {"ok": False, "error": f"robot_id 必须是 UAV_1~UAV_8 之一（收到 {robot_id!r}）"}
    _source_log("commander_recall_robot", key)
    from sead.runtime import run_agent_input
    run_agent_input(key, "返航", "返航", "")
    return {"ok": True, "robot_id": key, "order": "RTB",
            "note": "返航航路已下发，态势页任务卡同步显示返航状态。"}


# ══ A04 query_*：只读查询（内核在 app/a04_query_service.py，这里只做薄封装）══


@mcp.tool()
def query_entity_state(
    run_id: str,
    entity_id: str | None = None,
    group_id: str | None = None,
    version: str = "latest",
    token: str = "",
) -> dict:
    """查某个 run 里单实体或分组的位姿状态。entity_id / group_id 二选一；
    version 支持 latest、v1、v2 或 t=58.8。只读，不修改任何文件。"""
    _source_log("query_entity_state", f"run_id={run_id} version={version}")
    return a04_query_service.query_entity_state(
        run_id,
        entity_id=entity_id,
        group_id=group_id,
        version=version,
        token=token,
    )


@mcp.tool()
def query_request_receipt(
    run_id: str,
    request_id: str,
    include_heartbeat: bool = False,
    token: str = "",
) -> dict:
    """查一条指令的回执终态与状态轨迹；include_heartbeat=False 时过滤 LEASE_RENEWED。只读。"""
    _source_log("query_request_receipt", f"run_id={run_id} request_id={request_id}")
    return a04_query_service.query_request_receipt(
        run_id,
        request_id,
        include_heartbeat=include_heartbeat,
        token=token,
    )


# ══ sim_*：仿真侧（第三批，先落地状态查询）══════════════════════════════════


@mcp.tool()
def sim_get_status(run_id: str | None = None, token: str = "") -> dict:
    """仿真时钟与任务状态：sim_time_s / sim_rate / ended / alive / mission_id /
    mission_phase / mission_active。run_id 为空或等于当前录制 run 时读当前在线仿真；
    其它 run_id 读离线 fixture/raw。只读；批处理与指标采集靠它判断"仿真结束/任务在跑"。"""
    _source_log("sim_get_status", f"run_id={run_id or ''}")
    return a04_query_service.sim_get_status(run_id=run_id, token=token)


# ══ 后续批次占位（骨架，不注册工具）═════════════════════════════════════════
# platform_*：单机详情+租约 / 传感器态势图 / 只读几何换算（全部只读，第二批）。
# sim_*：回放为待建新能力，录制链路成熟后再入组（第四批）。
# ue_*：相机通道列表 / 机视角 JPEG / 场景图（包装 sensors.py 中继，第四批）。
# 通道层与步骤层工具（fly_to / release / call_script / 终端加速 / 抵近 / 撞击）
# 永不对外注册——几何与时序归黑板与行为树，适配器无逐机授权。


def create_mcp_app():
    """供 main.py 挂载的 streamable-HTTP ASGI 子应用（/mcp）。"""
    return mcp.streamable_http_app()


# ── 会话管理器生命周期 ────────────────────────────────────────────────────────
# 外层 socketio.ASGIApp 带 on_startup/on_shutdown 时，不向挂载的子应用转发 lifespan
# （engineio/async_drivers/asgi.py 的 lifespan 分支），FastMCP streamable 子应用自带
# 的 lifespan 因此不会运行——会话管理器由外层 startup/shutdown 回调手动起停。

_MCP_LIFECYCLE: dict[str, Any] = {"stop": None, "task": None}


async def start_session_manager() -> None:
    """在外层 ASGI 应用的 startup 回调里启动 MCP 会话管理器（阻塞到就绪）。"""
    import asyncio

    stop: asyncio.Event = asyncio.Event()
    ready: asyncio.Event = asyncio.Event()

    async def _runner() -> None:
        async with mcp.session_manager.run():
            ready.set()
            await stop.wait()

    task = asyncio.get_running_loop().create_task(_runner())
    await asyncio.wait_for(ready.wait(), timeout=10.0)
    _MCP_LIFECYCLE["stop"] = stop
    _MCP_LIFECYCLE["task"] = task


async def stop_session_manager() -> None:
    """外层 shutdown 回调里收尾；管理器未启动（AEROWEAVER_MCP=0）时静默返回。"""
    import asyncio

    stop, task = _MCP_LIFECYCLE.get("stop"), _MCP_LIFECYCLE.get("task")
    if stop is None:
        return
    stop.set()
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=10.0)
    except Exception:
        pass
    _MCP_LIFECYCLE.update({"stop": None, "task": None})
