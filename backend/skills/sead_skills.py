"""sead_skills.py
DEAD（摧毁敌方防空）技能 —— 每个技能就是一棵行为树（sead/behavior_tree.py）。

在 AeroWeaver 里的位置：
    AI智能参谋/参谋LLM 负责任务分解；每架无人机的 LLM 从“本机技能表”里选技能；
    Executor 派发到这里；技能把技能参数翻译成行为树并驱动 AFSIM 适配器。

技能表按机型裁剪（注册时按 sead_kinds 过滤），LLM 只看得到自己身体能做的：
    侦察机 UAV_1      sead_recon_patrol
    反辐射无人机      sead_decoy_strike
    重型战斗机 UAV_7/8  sead_standoff_hold, sead_await_clearance, sead_strike
"""

from __future__ import annotations

import logging
import os
import time

from skills.base_skill import Skill, SkillResult

logger = logging.getLogger(__name__)


def _adapter():
    from adapters.adapter_manager import get_adapter
    from adapters.afsim_adapter import AfsimSeadAdapter

    adapter = get_adapter()
    if not isinstance(adapter, AfsimSeadAdapter):
        raise RuntimeError("DEAD 技能只能在 AFSIM DEAD 适配器下执行")
    return adapter

# 目标归一化：接受 R_S01 / s01 / SAM阵地1 / 监视雷达 等自然语言写法，返回规范节点编号；指挥官与每机 LLM 的目标解析共用
def normalize_node(value) -> str | None:
    """Accept R_S01 / s01 / SAM阵地1 / 监视雷达 ... and return the canonical node id."""
    from sead import doctrine

    text = str(value or "").strip()
    if not text:
        return None
    if text in doctrine.NODES:
        return text
    compact = text.replace(" ", "").replace("-", "_").upper()
    for node in doctrine.NODES:
        if compact in {node, node.replace("R_", ""), node.replace("_", "")}:
            return node
    for node, spec in doctrine.NODES.items():
        label = str(spec["label"]).replace(" ", "")
        if label in text.replace(" ", ""):
            return node
    return None


def _result(robot_id: str, skill: str, ctx, started: float) -> SkillResult:
    ok = bool(ctx.output.get("ok"))
    summary = ctx.output.get("summary") or ctx.message
    for line in ctx.logs:
        logger.info("[%s][%s] %s", robot_id, skill, line)
    return SkillResult(
        success=ok,
        output={
            "robot": robot_id,
            "skill": skill,
            "summary": summary,
            "logs": list(ctx.logs),
            **{k: v for k, v in ctx.output.items() if k not in {"ok", "summary"}},
        },
        error_msg="" if ok else (ctx.message or summary or "行为树执行失败"),
        cost_time=round(time.time() - started, 2),
        logs=list(ctx.logs),
    )


class SeadSkill(Skill):
    """Base: resolves the bound robot and runs one behavior tree."""

    skill_type = "hard"
    robot_type = ["UAV"]
    preconditions = []
    cost = 4.0
    sead_kinds: tuple[str, ...] = ()
    terminal_on_success = False

    def check_precondition(self, robot_state: dict) -> bool:
        try:
            adapter = _adapter()
        except RuntimeError:
            return False
        robot_id = adapter.get_active_robot()
        return doctrine_kind(robot_id) in self.sead_kinds

    def _fail_fast(self, robot_id: str, ctx, started: float, summary: str) -> SkillResult:
        from sead import agent_ctx

        ctx.output.update({"ok": False, "summary": summary})
        agent_ctx.record_execution(robot_id, skill=self.name, status="failed", summary=summary)
        return _result(robot_id, self.name, ctx, started)

    def _execute_tree(self, robot_id: str, root, ctx) -> SkillResult:
        started = time.time()
        adapter = _adapter()
        from sead import agent_ctx
        from sead.behavior_tree import debug_clock_rate

        if not adapter.sim_alive():
            adapter.say(robot_id, "等待 AFSIM 状态流就绪，暂不启动本机技能。")
            ready_deadline = started + (45.0 if debug_clock_rate() else 30.0)
            while time.time() < ready_deadline and not adapter.sim_alive():
                if adapter.mission.cancelled():
                    return self._fail_fast(robot_id, ctx, started, adapter.mission.stop_reason())
                time.sleep(0.25)
            if not adapter.sim_alive():
                return self._fail_fast(robot_id, ctx, started, "AFSIM 仿真未在运行（桥没有状态流）")
        # Console Skill panel: mark this skill as the agent's current activity.
        params = {k: v for k, v in ctx.output.items() if k in {"target"}}
        agent_ctx.record_execution(robot_id, skill=self.name, parameters=params, status="running")
        try:
            debug_rate = debug_clock_rate()
            if debug_rate and ctx.debug_wall_timeout_s is not None:
                adapter.say(robot_id,
                    f"开发调试模式：AFSIM {debug_rate:g} 倍速；本技能墙钟上限 {ctx.debug_wall_timeout_s:.0f} 秒，"
                    "超时只表示本轮技能未在调试窗口内完成，不等同于飞机失控。")
            ok = _run_tree(root, ctx)
        except Exception:
            logger.exception("SEAD skill %s failed for %s", self.name, robot_id)
            raise
        ctx.output["ok"] = ok
        if ok and "summary" not in ctx.output:
            ctx.output["summary"] = "行为树执行完成"
        agent_ctx.record_execution(
            robot_id, skill=self.name, status="done" if ok else "failed",
            summary=ctx.output.get("summary") or ctx.message)
        return _result(robot_id, self.name, ctx, started)


def doctrine_kind(robot_id: str) -> str:
    from sead import doctrine

    return doctrine.ROSTER.get(str(robot_id), {}).get("kind", "")


def _run_tree(root, ctx) -> bool:
    from sead.behavior_tree import run_tree

    return run_tree(root, ctx, wall_timeout_s=ctx.debug_wall_timeout_s)


class SeadReconPatrol(SeadSkill):
    name = "sead_recon_patrol"
    description = ("[侦察机] 在红方防区西侧的固定前沿线（约 121.12E，24.54N↔24.00N）上南北往返巡逻，"
                   "先飞离本机较近的线端；持续上报红方节点航迹、为重型战斗机提供毁伤评估，"
                   "直到全部红方节点被摧毁。无需参数。")
    input_schema = {}
    output_schema = {
        "legs_flown": "完成的巡逻段数",
        "nodes_destroyed": "任务结束时已确认摧毁的红方节点",
        "summary": "结果摘要",
    }
    sead_kinds = ("isr",)

    def execute(self, input_data: dict) -> SkillResult:
        adapter = _adapter()
        robot_id = adapter.get_active_robot()
        from sead import behavior_tree as bt
        from sead import doctrine

        position = adapter.position_of(robot_id)
        ctx = bt.SeadContext(adapter, robot_id, self.name)
        if position is None:
            position_deadline = time.time() + 20.0
            while position is None and time.time() < position_deadline and adapter.sim_alive():
                time.sleep(0.25)
                position = adapter.position_of(robot_id)
        if position is None:
            return self._fail_fast(robot_id, ctx, time.time(), "侦察机平台不在仿真中")
        # The patrol line is fixed by doctrine; only its entry end depends on where the ISR is.
        doctrine_points = doctrine.cycle_from(doctrine.ISR_PATROL, position["lat_deg"], position["lon_deg"],
                                              float(position.get("heading_deg") or 0.0))
        first_end = "北" if doctrine_points[0] == doctrine.ISR_PATROL[0] else "南"
        ctx.say(f"{robot_id} 开始执行前沿侦察巡逻：先飞{first_end}端，再沿固定前沿线南北往返。")
        root = bt.build_isr_patrol(ctx, doctrine_points)
        result = self._execute_tree(robot_id, root, ctx)

        def _finish(result: SkillResult) -> SkillResult:
            keeper = next((child for child in root.children if isinstance(child, bt.StationKeep)), None)
            legs = keeper.cycler.legs_flown if keeper and keeper.cycler else 0
            result.output["legs_flown"] = legs
            result.output["nodes_destroyed"] = [n for n in doctrine.NODE_PRIORITY if adapter.mission.target_destroyed(n)]
            return result

        return _finish(result)


class SeadAruStandby(SeadSkill):
    name = "sead_aru_standby"
    description = ("[反辐射无人机 AR-UAV] 随反辐射突击集群前往任务区东南集结点的编队槽位；长机与僚机保持"
                   "固定侧后方错位和高度分层，集结后沿同一盘旋航线协同待命。ISR 标记任一存活雷达目标后"
                   "集群同时进入打击段（打击目标由执行段动态认领）。无需参数。")
    input_schema = {}
    output_schema = {"released": "集群是否已获放行（ISR 已标记存活雷达）", "summary": "结果摘要"}
    sead_kinds = ("arm",)

    def execute(self, input_data: dict) -> SkillResult:
        adapter = _adapter()
        robot_id = adapter.get_active_robot()
        from sead import behavior_tree as bt
        from sead import doctrine

        ctx = bt.SeadContext(adapter, robot_id, self.name)
        point = doctrine.ar_standoff(robot_id)
        lead_id = doctrine.AR_WAVE_LEAD[1]
        role_text = "长机" if robot_id == lead_id else "僚机"
        ctx.say(f"{robot_id}（AR-UAV/{role_text}）随反辐射突击集群进入集结点编队槽位 "
                f"（{point[0]:.3f}N,{point[1]:.3f}E,{point[2]:.0f}m）；"
                "集群共享机动中心与盘旋航线，保持错位和高度分层，等待 ISR 标记后集群放行。")
        result = self._execute_tree(robot_id, bt.build_aru_standby(ctx), ctx)
        result.output["released"] = adapter.mission.any_marked_radar()
        return result


class SeadDecoyStrike(SeadSkill):
    name = "sead_decoy_strike"
    description = ("[反辐射无人机 AR-UAV] 对受领的雷达/雷达载体实施撞击；仅允许 "
                   "R_S01/R_S02/R_F01/R_G01，必须有真实 ISR 几何航迹标记并完成认领；"
                   "全部雷达被友机认领时自动编入跟进组与友机共打同一目标，不单独滞留待命。"
                   "禁止攻击无雷达的 R_C01 指挥所，不得自行改换目标。")
    input_schema = {
        "target": "必填且必须与受领目标一致：R_S01 / R_S02 / R_F01 / R_G01。",
    }
    output_schema = {"target": "目标节点", "impact": "是否完成撞击", "summary": "结果摘要"}
    sead_kinds = ("arm",)

    def execute(self, input_data: dict) -> SkillResult:
        adapter = _adapter()
        robot_id = adapter.get_active_robot()
        from sead import behavior_tree as bt

        target = normalize_node(input_data.get("target")) or adapter.mission.arm_target(robot_id)
        ctx = bt.SeadContext(adapter, robot_id, self.name)
        ctx.output["target"] = target
        if not target:
            return self._fail_fast(robot_id, ctx, time.time(), "没有认领到存活雷达目标；回到集群掩护位待命")
        from sead import doctrine
        if not doctrine.target_allowed("arm", target):
            return self._fail_fast(robot_id, ctx, time.time(),
                                   f"{target} 不是雷达载体；AR-UAV 禁止攻击指挥所")
        assigned = adapter.mission.arm_target(robot_id)
        if target != assigned:
            return self._fail_fast(robot_id, ctx, time.time(),
                                   f"目标 {target} 与受领目标 {assigned or '无'} 不一致，禁止擅自改换")
        ctx.say(f"{robot_id}（AR-UAV）受领反辐射撞击任务：目标 {target}；等待真实 ISR 标记。")
        result = self._execute_tree(robot_id, bt.build_arm_strike(ctx, target), ctx)
        result.output["impact"] = bool(result.success)
        if not result.success and target not in adapter.mission.arm_impact:
            adapter.mission.release_claim(target, robot_id)
        return result


class SeadStandoffHold(SeadSkill):
    name = "sead_standoff_hold"
    description = ("[重型战斗机] 飞到红方 SAM 防区外的固定待机位并沿待机航线（南北往返）保持，不进入敌防空区；"
                   "已获清场许可时，一旦出现可认领目标即结束。无需参数。")
    input_schema = {}
    output_schema = {"on_station": "是否到达待机位", "summary": "结果摘要"}
    sead_kinds = ("striker",)

    def execute(self, input_data: dict) -> SkillResult:
        adapter = _adapter()
        robot_id = adapter.get_active_robot()
        from sead import behavior_tree as bt
        from sead import doctrine

        # The standoff anchor is fixed by doctrine: a truck never holds where an LLM chose.
        point = doctrine.STRIKER_STANDOFF[robot_id]
        ctx = bt.SeadContext(adapter, robot_id, self.name)
        ctx.say(f"{robot_id} 前往防区外待机位（{point[0]:.3f}N,{point[1]:.3f}E,{point[2]:.0f}m）。")
        result = self._execute_tree(robot_id, bt.build_striker_hold(ctx, point), ctx)
        result.output["on_station"] = bool(result.success)
        return result


class SeadAwaitClearance(SeadSkill):
    name = "sead_await_clearance"
    description = ("[重型战斗机] 在防区外保持待机并向指挥官请求清场许可；收到指挥官的“清场”指令后本技能成功，"
                   "之后才允许使用 sead_strike 开火。")
    input_schema = {}
    output_schema = {"clearance": "是否已获清场许可", "summary": "结果摘要"}
    sead_kinds = ("striker",)

    def execute(self, input_data: dict) -> SkillResult:
        adapter = _adapter()
        robot_id = adapter.get_active_robot()
        from sead import behavior_tree as bt
        from sead import doctrine

        point = doctrine.STRIKER_STANDOFF[robot_id]
        ctx = bt.SeadContext(adapter, robot_id, self.name)
        result = self._execute_tree(robot_id, bt.build_striker_await(ctx, point), ctx)
        result.output["clearance"] = bool(adapter.mission.clearance)
        return result


class SeadStrike(SeadSkill):
    name = "sead_strike"
    description = ("[重型战斗机] 对指定红方节点发射滑翔弹（需已获清场许可，且目标在本机 40km 射程内，"
                   "技能会自动抵近到射程）。清场后允许打击全部存活红方节点（含未被反辐射机群摧毁的"
                   "雷达载体）。发射后进行毁伤评估，未命中自动补射，最多 4 发。")
    input_schema = {
        "target": "必填。清场后允许全部存活红方节点：R_S01 / R_S02 / R_F01 / R_G01 / R_C01。",
    }
    output_schema = {"target": "目标节点", "destroyed": "目标是否确认摧毁", "summary": "结果摘要"}
    sead_kinds = ("striker",)

    def execute(self, input_data: dict) -> SkillResult:
        adapter = _adapter()
        robot_id = adapter.get_active_robot()
        from sead import behavior_tree as bt

        target = normalize_node(input_data.get("target"))
        ctx = bt.SeadContext(adapter, robot_id, self.name)
        ctx.output["target"] = target
        if not target:
            return self._fail_fast(robot_id, ctx, time.time(), "没有指定目标节点编号")
        from sead import doctrine
        if not doctrine.target_allowed("striker", target):
            return self._fail_fast(robot_id, ctx, time.time(),
                                   f"{target} 不在重型战斗机清场打击集合内"
                                   "（R_S01/R_S02/R_F01/R_G01/R_C01）")
        if not adapter.mission.claim(target, robot_id):
            return self._fail_fast(robot_id, ctx, time.time(), f"{target} 已由友机认领，避免重复打击")
        ctx.say(f"{robot_id} 受领打击任务：对 {target} 发射滑翔弹。")
        result = self._execute_tree(robot_id, bt.build_striker_strike(ctx, target), ctx)
        result.output["destroyed"] = adapter.mission.target_destroyed(target)
        adapter.mission.release_claim(target, robot_id)
        return result


SEAD_SKILL_FACTORIES = [
    SeadReconPatrol, SeadAruStandby, SeadDecoyStrike, SeadStandoffHold, SeadAwaitClearance, SeadStrike,
]
