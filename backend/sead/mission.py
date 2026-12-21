"""sead/mission.py
一次“指挥官下令的 SEAD 任务”的共享任务状态。

它不是记忆模块（zeroshot：不跨任务学习），而是一次任务运行期内所有无人机
行为树共享的“作战黑板”：交战规则（清场许可 / 暂停 / 中止）、目标节点存活、
目标认领（防止两架重型战斗机打同一个节点），以及给操作员看的事件流水。
"""

from __future__ import annotations

import math
import threading
import time

from sead import doctrine

CLEARANCE_WORDS = (
    "清场", "批准", "同意", "允许", "开火", "放手", "执行打击", "清除", "可以打",
    "开始打击", "批准开火", "clearance", "cleared", "engage", "open fire", "approved",
)
HOLD_WORDS = ("暂停", "保持待机", "继续待机", "先待机", "不要开火", "暂不开火", "不准开火", "hold", "stand by")
# 返航是正式指令（2026-12-07）：全体存活飞机返回出生空域待命并在态势页同步显示
# 返航状态；此前"返航"混在 ABORT 里只释放航路，任务卡停留在旧战果状态。
RTB_WORDS = ("返航", "回航", "回家", "rtb", "recall", "return home")
ABORT_WORDS = ("中止", "终止任务", "退出战斗", "放弃任务", "abort")
STATUS_WORDS = ("状态", "战况", "战果", "汇报", "进展", "status", "situation", "report")
NEGATION_MARKERS = ("不要", "不准", "暂不", "先别", "别", "不得")


def classify_followup(text: str) -> str | None:
    """Map a mid-mission commander message to an order; None when it is not an order.

    Deterministic keyword rule on purpose: rules of engagement (especially
    “open fire”) must not depend on a sampled LLM answer.  Unrecognised text is
    left to the conversational path.
    """
    lowered = str(text or "").lower()
    for marker in NEGATION_MARKERS:
        for word in CLEARANCE_WORDS:
            token = marker + word
            if token in lowered or token in str(text):
                return "HOLD"
    groups = (("RTB", RTB_WORDS), ("ABORT", ABORT_WORDS), ("CLEARANCE", CLEARANCE_WORDS),
              ("HOLD", HOLD_WORDS), ("STATUS", STATUS_WORDS))
    for order, words in groups:
        if any(word in lowered for word in words):
            return order
    return None


class SeadMission:
    """Thread-safe mission blackboard shared by every UAV behavior tree."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._node_positions: dict[str, tuple[float, float]] = {}
        self._observation_evidence: dict[str, dict] = {}
        # 双钟地基（2026-12-11）：适配器每帧回填仿真钟，事件未显式给 sim_time 时兜底。
        # 任务期间跨 reset() 保留（预案/确认事件发生在 reset 之后、首帧之前）。
        self._last_sim_time: float | None = None
        # 这个仿真钟是"什么时候"学到的（epoch 墙钟，来自该帧的收包时刻）。
        # 事件走兜底时会一并记下来，供下游判断这个值有多旧。
        self._last_sim_wall: float | None = None
        # 指挥侧时延锚点（参谋分解耗时 = pending_ready_wall - issued_wall）。
        # 与 snapshot 快照一致：reset() 不清，否则开局 summary 丢掉本轮下达/就绪时刻。
        self.issued_wall: float | None = None
        self.pending_ready_wall: float | None = None
        self.reset()

    # ---- lifecycle -----------------------------------------------------------------
    def reset(self, mission_id: str | None = None, *, scenario_id: str = "dead") -> None:
        with self._lock:
            self.mission_id = mission_id
            self.scenario_id = str(scenario_id or "dead").strip().lower()
            self.phase = "idle" if mission_id is None else "executing"
            self.clearance = False
            self.clearance_wall: float | None = None
            self.clearance_text = ""
            self.hold = False
            self.abort = False
            self.cancel = threading.Event()
            self.hold_stop = threading.Event()   # stops the post-mission holding patterns
            self.arm_targets: dict[str, str] = {}
            self.seeded: dict[str, str] = {}          # 预案初始认领（robot→node，2026-12-09）
            self.seed_fallbacks: dict[str, str] = {}   # 预案超时回退登记（robot→node，未标记前不再领回）
            self.claims: dict[str, str] = {}
            # 认领按机种分表：R_S01/R_S02 既是 AR 的撞击目标也是重型战斗机的打击目标，
            # 两类打击互补并行（撞雷达 + 投弹），互不阻塞对方的认领（2026-12-06 清场
            # 响应一快一慢事故：AR 认领饿死了战斗机的 claimable）。
            self.striker_claims: dict[str, str] = {}
            self.paired: dict[str, str] = {}   # 跟进配对：全部雷达被认领时的共打成员（不占独占认领位）
            self.preferred: dict[str, str] = {}
            self.node_alive: dict[str, bool] = {node: True for node in doctrine.NODES}
            self.node_destroyed_by: dict[str, str] = {}
            self.node_destroyed_sim: dict[str, float] = {}
            self.node_destroyed_wall: dict[str, float] = {}
            self.marked_nodes: dict[str, dict] = {}
            if mission_id is None:
                # Only an explicitly reset/new scenario drops prior observations.
                self._observation_evidence.clear()
            self.events: list[dict] = []
            self.requests_sent: set[str] = set()
            self.started_wall: float | None = None
            self.commander_source = ""
            # 参谋第二段“命令渲染”LLM 的来源：llm / deterministic_fallback / not_attempted
            self.commander_render_source = ""
            self.plan_source: dict[str, str] = {}
            # 开局首次技能选择的来源：只在首次 _select_skills 落一次，后续动态认领/清剿不覆盖。
            # 用于区分“开局 LLM 失败回退”和“开局 LLM 成功、后续由黑板动态派单”。
            self.initial_plan_source: dict[str, str] = {}
            # 每机每次失败重规划的 LLM 结果（按发生顺序）：llm_ok / llm_failed
            self.replan_llm_results: dict[str, list[str]] = {}
            self.arm_impact: dict[str, str] = {}
            self.shots: dict[str, dict] = {}   # 战斗机开火登记（node→最近一发，供 BDA 待判投影）
            self.recalled: set[str] = set()   # 指挥官单机返航（巡逻循环据此停发航路）
            self.rtb = False                  # 全局返航已下达（2026-12-07 正式化）

    def cancel_mission(self) -> None:
        with self._lock:
            self.cancel.set()
            self.hold_stop.set()
            self.phase = "cancelled"

    def finish_mission(self) -> None:
        """All nodes are destroyed: every behavior tree returns.  Surviving aircraft then
        keep their station patterns (see runtime._post_mission_hold) until they are recalled."""
        with self._lock:
            self.cancel.set()

    def stop_reason(self) -> str:
        """Operator-facing wording for why flying nodes were told to return."""
        with self._lock:
            if self.abort:
                return "任务已中止（返航）"
            if self.phase == "complete":
                return "任务已完成"
            if self.phase == "timeout":
                return "仿真已结束"
            return "任务已停止"

    def cancelled(self) -> bool:
        return self.cancel.is_set()

    # ---- rules of engagement -------------------------------------------------------
    def grant_clearance(self, text: str = "", sim_time: float | None = None) -> bool:
        with self._lock:
            # A repeated clearance after HOLD is a real resume order, not a no-op.
            changed = not self.clearance or self.hold
            if not self.clearance:
                self.clearance_wall = time.time()
            self.clearance = True
            self.clearance_text = str(text or "")
            self.hold = False
            if changed:
                self._log("order", f"指挥官下达清场指令：{self.clearance_text}",
                          sim_time=sim_time, action="clearance")
            return changed

    def order_rtb(self, sim_time: float | None = None) -> bool:
        """返航（正式指令）：全体存活飞机返回出生空域待命。

        记录全局返航标志、召回全体（各机驻留循环据此停发航路）、撤销全部打击
        认领。实际归航航路由调用方（runtime._followup）逐机下发 fly_to 出生点。
        """
        with self._lock:
            changed = not self.rtb
            self.rtb = True
            self.recalled.update(doctrine.ROSTER)
            self.claims.clear()
            self.striker_claims.clear()
            self.paired.clear()
            self.seeded.clear()
            self.seed_fallbacks.clear()
            if changed:
                self._log("order", "指挥官下达返航指令：全体存活飞机返回出生空域待命",
                          sim_time=sim_time, action="rtb")
            return changed

    def order_hold(self, sim_time: float | None = None) -> bool:
        with self._lock:
            if self.hold:
                return False
            self.hold = True
            self._log("order", "指挥官下达暂停指令：重型战斗机保持待机",
                      sim_time=sim_time, action="hold")
            return True

    def order_abort(self, sim_time: float | None = None) -> None:
        with self._lock:
            self.abort = True
            self.cancel.set()
            self.hold_stop.set()
            self._log("order", "指挥官下达中止指令：全体返航（恢复默认待机航线）",
                      sim_time=sim_time, action="abort")

    # ---- per-UAV recall -------------------------------------------------------------
    def recall(self, robot_id: str, sim_time: float | None = None) -> bool:
        """单机返航＝退出当前作战关系并返回出生空域，不只是停发巡逻航路。

        认领、跟进、预案与战斗机偏好全部撤销，目标可供其他存活飞机接棒。
        已发生的 arm_impact/shots 保留作真实 BDA 证据，不伪装成从未交战。
        """
        with self._lock:
            fresh = robot_id not in self.recalled
            self.recalled.add(robot_id)
            released = {node for node, owner in self.claims.items() if owner == robot_id}
            released.update(node for node, owner in self.striker_claims.items() if owner == robot_id)
            released.update(node for node, owner in self.paired.items() if owner == robot_id)
            released.update(node for node, owner in self.arm_targets.items() if owner == robot_id)
            released.update(node for node, owner in self.preferred.items() if owner == robot_id)
            released.update(node for node, owner in self.seeded.items() if owner == robot_id)
            released.update(node for node, owner in self.seed_fallbacks.items() if owner == robot_id)
            for claim_map in (self.claims, self.striker_claims):
                for node, owner in list(claim_map.items()):
                    if owner == robot_id:
                        del claim_map[node]
            self.paired.pop(robot_id, None)
            self.arm_targets.pop(robot_id, None)
            self.preferred.pop(robot_id, None)
            self.seeded.pop(robot_id, None)
            self.seed_fallbacks.pop(robot_id, None)
            if fresh:
                detail = ("，退出 " + "、".join(sorted(released)) + " 作战任务并释放认领；目标可由友机接棒"
                          if released else "，退出当前作战任务")
                self._log("order", f"指挥官单机返航指令：{robot_id}{detail}，返回出生空域待命",
                          sim_time=sim_time, action="recall", robot=robot_id)
            return fresh

    def is_recalled(self, robot_id: str) -> bool:
        with self._lock:
            return robot_id in self.recalled

    def strike_permitted(self) -> bool:
        """Trucks may only launch after an explicit operator clearance."""
        return self.clearance and not self.hold and not self.cancel.is_set()

    def radar_clear(self) -> bool:
        """Confirmed destruction of every radar-bearing node; never inferred from tracks."""
        with self._lock:
            return all(not self.node_alive.get(node, False) for node in doctrine.RADAR_TARGET_PRIORITY)

    def surviving_radars(self) -> list[str]:
        with self._lock:
            return [node for node in doctrine.RADAR_TARGET_PRIORITY if self.node_alive.get(node, False)]

    # ---- targets -------------------------------------------------------------------
    def set_node_position(self, node: str, lat: float, lon: float) -> None:
        with self._lock:
            self._node_positions[node] = (float(lat), float(lon))

    def node_position(self, node: str) -> tuple[float, float]:
        with self._lock:
            live = self._node_positions.get(node)
        if live:
            return live
        spec = doctrine.NODES[node]
        return spec["lat"], spec["lon"]

    def mark_destroyed(self, node: str, by: str = "", sim_time: float | None = None,
                       wall: float | None = None) -> bool:
        """Record battle damage; returns True only on the first report for that node.

        sim_time / wall 应传 KILLED 报文的仿真时刻与桥收包墙钟（真值），
        而不是调用方所在轮询周期的广播钟。
        """
        with self._lock:
            if node not in self.node_alive or not self.node_alive[node]:
                return False
            self.node_alive[node] = False
            self.node_destroyed_by[node] = by
            self.node_destroyed_sim[node] = float(sim_time) if sim_time is not None else -1.0
            if wall is not None:
                self.node_destroyed_wall[node] = float(wall)
            label = doctrine.NODES[node]["label"]
            self._log("bda", f"{node}（{label}）确认摧毁" + (f"，打击者 {by}" if by else ""),
                      sim_time=sim_time, wall=wall, action="destroy", node=node, robot=by)
            return True

    def target_destroyed(self, node: str) -> bool:
        with self._lock:
            return node in self.node_alive and not self.node_alive[node]

    def mark_observed(self, node: str, lat: float, lon: float, sim_time: float,
                      *, wall: float | None = None,
                      source: str = "B_ISR1/geo") -> bool:
        """Latch a genuine ISR track; return True only for the first valid mark.

        sim_time 应传航迹自带的 update_time_s（传感器更新时刻），wall 应传该帧
        到达桥的墙钟——两者都是真值，不要用轮询循环的广播钟。
        """
        with self._lock:
            if node not in doctrine.NODES or not self.node_alive.get(node, False):
                return False
            first = node not in self.marked_nodes
            entry = self.marked_nodes.setdefault(node, {
                "first_marked_sim": float(sim_time), "source": source,
            })
            entry.update({
                "lat": float(lat), "lon": float(lon),
                "last_marked_sim": float(sim_time), "source": source,
            })
            if wall is not None:
                entry["first_marked_wall"] = entry.get("first_marked_wall", float(wall))
                entry["last_marked_wall"] = float(wall)
            self._observation_evidence[node] = dict(entry)
            if first:
                self._log("sensor", f"ISR 几何航迹标记 {node}（{doctrine.NODES[node]['label']}）",
                          sim_time=sim_time, wall=wall, action="isr_mark", node=node)
            return first

    def is_marked(self, node: str) -> bool:
        with self._lock:
            return node in self.marked_nodes

    def marked_position(self, node: str) -> tuple[float, float] | None:
        with self._lock:
            entry = self.marked_nodes.get(node)
            return (float(entry["lat"]), float(entry["lon"])) if entry else None

    def alive_nodes(self) -> list[str]:
        with self._lock:
            return [node for node in doctrine.NODE_PRIORITY if self.node_alive.get(node, False)]

    def all_destroyed(self) -> bool:
        return not self.alive_nodes()

    def set_preferred(self, robot: str, node: str | None) -> None:
        """Remember a role-valid commander preference; None clears it."""
        with self._lock:
            if robot in self.recalled:
                self.preferred.pop(robot, None)
                return
            if node and doctrine.target_allowed("striker", node) and node not in self.preferred.values():
                self.preferred[robot] = node
            else:
                self.preferred.pop(robot, None)

    def _claim_map(self, robot: str) -> dict[str, str]:
        """认领表按机种分表：AR 撞击与战斗机投弹对同一目标的打击互补，互不阻塞。"""
        return self.claims if doctrine.ROSTER.get(robot, {}).get("kind") == "arm" else self.striker_claims

    def claimable(self, robot: str) -> str | None:
        """Return one alive, role-valid, unclaimed target without claiming it."""
        with self._lock:
            if robot in self.recalled:
                return None
            kind = doctrine.ROSTER.get(robot, {}).get("kind", "")
            priority = (doctrine.RADAR_TARGET_PRIORITY if kind == "arm"
                        else doctrine.STRIKER_TARGET_PRIORITY if kind == "striker" else [])
            claim_map = self._claim_map(robot)
            preferred = (self.arm_targets.get(robot) if kind == "arm" else self.preferred.get(robot))
            if preferred:
                if (doctrine.target_allowed(kind, preferred) and self.node_alive.get(preferred, False)
                        and claim_map.get(preferred) in (None, robot)):
                    return preferred
                # An explicitly assigned AR-UAV never silently changes to another target.
                if kind == "arm":
                    # 跟进配对例外：受领目标存活且已入跟进组 → 即便被友机独占认领也可打
                    if self.node_alive.get(preferred, False) and self.paired.get(robot) == preferred:
                        return preferred
                    if self.node_alive.get(preferred, False):
                        return None
                    # 受领目标已被友机摧毁（2026-12-07 修复）：集群战法下 arm_targets 是本机
                    # 的上一认领而非指挥官硬指派，目标已毁即作废，继续按优先序认领其余存活
                    # 雷达——否则本机永久领不到目标（战斗机清场扩权后会与 AR 共打同一雷达）。
            alive = [node for node in priority if self.node_alive.get(node, False)]
            # 预案超时回退的目标：未标记前本机不再重复领回（ROE 以标记为前提，认了也只能
            # 滞留等待）；一旦被标记仍可领回。其余机器不受影响，可正常认领该目标。
            abandoned = self.seed_fallbacks.get(robot)
            candidates = [node for node in alive
                          if claim_map.get(node) in (None, robot)
                          and not (abandoned == node and not self.is_marked(node))]
            # 已探测目标优先（稳定排序：同组内保持优先序）——认领未标记目标只会让
            # 打击树在 TargetMarked 上滞留，marked-first 让回退机立即加入真实打击。
            candidates.sort(key=lambda node: 0 if self.is_marked(node) else 1)
            return candidates[0] if candidates else None

    def claim_next(self, robot: str, sim_time: float | None = None) -> str | None:
        """Atomically claim the preferred or next role-valid target.

        事件只在 claim() 内落一次（action=claim）；跟进配对不占独占认领位，不落 claim。
        """
        with self._lock:
            if robot in self.recalled:
                return None
            target = self.claimable(robot)
            if target is not None:
                if self.claim(target, robot, sim_time=sim_time):
                    if doctrine.ROSTER.get(robot, {}).get("kind") == "arm":
                        self.arm_targets[robot] = target
                    return target
                if self.paired.get(robot) == target:
                    # 跟进配对：不占用独占认领位，登记受领目标即视为认领成功
                    self.arm_targets[robot] = target
                    return target
            return None

    def pair_follow_target(self, robot: str) -> str | None:
        """全部存活雷达均被友机独占认领时，把本机编入跟进组与认领者共打同一目标。

        5 机对 4 雷达的编制下，第五架不再滞留编队掩护位干等队友战损——立即随队
        跟进：选当前打击机数最少的目标（并列取目标优先序靠前），不占用独占认领
        位；认领友机被击落或撞击未中释放认领后，本机可自然晋升为独占认领者。"""
        with self._lock:
            if robot in self.recalled or doctrine.ROSTER.get(robot, {}).get("kind") != "arm":
                return None
            alive = [node for node in doctrine.RADAR_TARGET_PRIORITY
                     if self.node_alive.get(node, False)]
            if not alive:
                return None
            if self.claimable(robot) is not None:
                return None          # 本机还有可独占认领的目标：走正常认领，不配对
                # （按本机视角判断而非全局：预案回退释放的目标对回退机不可领，应允许跟进）
            owners: dict[str, int] = {}
            for other, node in self.arm_targets.items():
                if other != robot and node in alive and self.node_alive.get(node, False):
                    owners[node] = owners.get(node, 0) + 1
            # 已标记目标优先跟进：跟到友机真实打击的目标上才能立即进入打击段；
            # 未标记目标只会让跟进机在 TargetMarked 上滞留（预案回退同理）。
            best = min(alive, key=lambda node: (0 if self.is_marked(node) else 1,
                                                owners.get(node, 0),
                                                doctrine.RADAR_TARGET_PRIORITY.index(node)))
            self.paired[robot] = best
            self.arm_targets[robot] = best
            return best

    def claim(self, node: str, robot: str, sim_time: float | None = None) -> bool:
        with self._lock:
            if robot in self.recalled:
                return False
            kind = doctrine.ROSTER.get(robot, {}).get("kind", "")
            if not doctrine.target_allowed(kind, node) or not self.node_alive.get(node, False):
                return False
            claim_map = self._claim_map(robot)
            owner = claim_map.get(node)
            if owner is not None and owner != robot:
                return False
            claim_map[node] = robot
            # 认领簿真实变动才落事件（重复认领同目标不重复记账）。
            if owner != robot:
                self._log("engagement", f"{robot} 认领 {node}",
                          sim_time=sim_time, action="claim", node=node, robot=robot)
            return True

    def release_claim(self, node: str, robot: str, sim_time: float | None = None,
                      wall: float | None = None) -> None:
        with self._lock:
            released = False
            for claim_map in (self.claims, self.striker_claims):
                if claim_map.get(node) == robot:
                    del claim_map[node]
                    released = True
            if released:
                self._log("engagement", f"{robot} 释放 {node} 认领",
                          sim_time=sim_time, wall=wall,
                          action="release", node=node, robot=robot)

    def assign_arm_target(self, robot: str, node: str | None,
                          sim_time: float | None = None) -> bool:
        with self._lock:
            if doctrine.ROSTER.get(robot, {}).get("kind") != "arm":
                return False
            if node is None:
                self.arm_targets.pop(robot, None)
                return True
            if not doctrine.target_allowed("arm", node):
                return False
            previous = self.arm_targets.get(robot)
            self.arm_targets[robot] = node
            # 只有"改派"（有旧目标且不同）才是变更轨迹上的 reassign。
            if previous and previous != node:
                self._log("engagement", f"{robot} 改派 {previous} → {node}",
                          sim_time=sim_time, action="reassign", node=node, robot=robot)
            return True

    def arm_target(self, robot: str) -> str:
        with self._lock:
            return self.arm_targets.get(robot) or ""

    # ---- preplanned engagement (预案式初始认领，2026-12-09) ---------------------------
    def seed_preplan(self, plan: dict[str, str | None]) -> dict[str, str]:
        """把确认卡〔目标预案〕落进认领簿：AR 机独占认领预案目标（claims + arm_targets），
        战斗机登记清场后首打偏好（preferred）。非法机型/目标/已毁节点跳过；
        存活校验由调用方完成（黑板不持有适配器）。返回实际生效的 {robot: node}。
        执行期动态认领机制不废除：seed 只是认领簿的初始状态，改派/晋升/回退照常工作。
        """
        applied: dict[str, str] = {}
        with self._lock:
            for robot, node in (plan or {}).items():
                kind = doctrine.ROSTER.get(robot, {}).get("kind")
                if robot in self.recalled or kind not in ("arm", "striker") or not node:
                    continue
                if not doctrine.target_allowed(kind, node) or not self.node_alive.get(node, False):
                    continue
                if kind == "arm":
                    self.claims[node] = robot
                    self.arm_targets[robot] = node
                else:
                    self.preferred[robot] = node
                self.seeded[robot] = node
                applied[robot] = node
                self._log("plan", f"〔目标预案〕{robot} 初始认领 {node}"
                                  f"（{doctrine.NODES[node]['label']}）",
                          action="seed_applied", node=node, robot=robot)
        return applied

    def seed_target(self, robot: str) -> str | None:
        with self._lock:
            if robot in self.recalled:
                return None
            return self.seeded.get(robot)

    def seed_fallback(self, robot: str, sim_time: float | None = None, *,
                      reason: str = "unmarked_timeout") -> None:
        """预案目标无法按计划生效时撤销本机预案认领，转入动态认领/跟进。

        reason 供指标区分两种回退：unmarked_timeout（超时未被 ISR 标记，默认）与
        seed_target_destroyed（预案目标先被友机摧毁）。被标记后该目标重新可领。"""
        with self._lock:
            node = self.seeded.pop(robot, None)
            if node is None:
                return
            if self.claims.get(node) == robot and self.arm_impact.get(node) != robot:
                del self.claims[node]
            if self.arm_targets.get(robot) == node:
                del self.arm_targets[robot]
            self.seed_fallbacks[robot] = node
            if reason == "seed_target_destroyed":
                text = f"{robot} 预案目标 {node} 已被友机摧毁，撤销预案认领转动态认领"
            else:
                text = f"{robot} 预案目标 {node} 超时未标记，撤销预案认领转入动态认领/跟进"
            self._log("plan", text, sim_time=sim_time, action="seed_fallback",
                      reason=reason, node=node, robot=robot)

    def any_other_marked_radar(self, node: str) -> bool:
        """除 node 外是否还有已标记的存活雷达（预案超时回退的条件门）。"""
        with self._lock:
            return any(self.is_marked(other) for other in doctrine.RADAR_TARGET_PRIORITY
                       if other != node)

    # ---- AR-UAV strike-group release and terminal-impact ownership -------------------
    def any_marked_radar(self) -> bool:
        """集群放行信号：任一存活雷达目标已有有效 ISR 标记（5 机同时进入打击段）。"""
        with self._lock:
            return any(self.is_marked(node) for node in doctrine.RADAR_TARGET_PRIORITY)

    def finish_arm_assignment(self, robot: str, sim_time: float | None = None,
                              wall: float | None = None) -> None:
        """Mark the arm member terminal and release only claims with no impact in flight."""
        with self._lock:
            target = self.arm_targets.get(robot)
            if target and target not in self.arm_impact and self.node_alive.get(target, False):
                self.release_claim(target, robot, sim_time=sim_time, wall=wall)
            self.paired.pop(robot, None)

    def promote_follow_claim(self, node: str, robot: str) -> bool:
        """跟进机晋升为独占认领者（Impact 复核前调用，2026-12-08）。

        登记的认领者已不在位（认领被释放，或认领者战损/消耗后认领尚未释放）时，
        跟到跟前的跟进机接管认领完成撞击——否则"跟进修补"只是陪跑到终端被拒。
        认领者是否存活由调用方（Impact 节点查 adapter.alive）判断，黑板只管表。
        """
        with self._lock:
            if self.paired.get(robot) != node or not self.node_alive.get(node, False):
                return False
            owner = self.claims.get(node)
            if owner == robot:
                return True
            if owner is not None:
                del self.claims[node]
            self.claims[node] = robot
            self.arm_targets[robot] = node
            self.paired.pop(robot, None)
            self._log("info", f"{robot} 晋升为 {node} 独占认领者（原认领 {owner or '无'} 已不在位）")
            return True

    def try_begin_arm_impact(self, node: str, robot: str,
                             sim_time: float | None = None) -> bool:
        with self._lock:
            if (robot in self.recalled or not doctrine.target_allowed("arm", node)
                    or not self.node_alive.get(node, False)
                    or node not in self.marked_nodes or self.claims.get(node) != robot):
                return False
            owner = self.arm_impact.get(node)
            if owner not in (None, robot):
                return False
            fresh = owner != robot
            self.arm_impact[node] = robot
            if fresh:
                self._log("engagement", f"{robot} 对 {node} 开始撞击",
                          sim_time=sim_time, action="impact", node=node, robot=robot)
            return True

    def cancel_arm_impact(self, node: str, robot: str, sim_time: float | None = None) -> None:
        with self._lock:
            if self.arm_impact.get(node) == robot:
                del self.arm_impact[node]
                self._log("engagement", f"{robot} 取消对 {node} 的撞击",
                          sim_time=sim_time, action="cancel_impact", node=node, robot=robot)

    # ---- strike-in-progress projection (态势页"打击中·待战果评估"的数据源) -----------
    def record_shot(self, node: str, robot: str, sim_time: float,
                    wall: float | None = None) -> None:
        """Register a fighter glide-bomb launch: keeps only the latest shot per node.

        补射覆盖旧登记——BDA 待判窗口永远以最新一发为基准（与 Assess 节点语义一致）。
        sim_time 应传 FIRED 报文自带时刻，wall 应传该报文到达时刻（真值）。
        """
        with self._lock:
            self.shots[node] = {
                "robot": str(robot), "sim_time": float(sim_time),
                **({"wall": float(wall)} if wall is not None else {}),
            }
            self._log("engagement", f"{robot} 对 {node} 发射滑翔弹",
                      sim_time=sim_time, wall=wall, action="shot", node=node, robot=robot)

    def engagement_snapshot(self) -> dict:
        """Locked copies of the engagement tables for read-only projections."""
        with self._lock:
            return {
                "claims": dict(self.claims),
                "striker_claims": dict(self.striker_claims),
                "paired": dict(self.paired),
                "arm_impact": dict(self.arm_impact),
                "shots": {node: dict(entry) for node, entry in self.shots.items()},
                "seeded": dict(self.seeded),
                "recalled": sorted(self.recalled),
            }

    # ---- operator-facing bookkeeping ------------------------------------------------
    def observe_sim_time(self, sim_time: float | None,
                         wall: float | None = None) -> None:
        """每帧回填仿真钟（适配器 _watch_loop 调用）。

        事件未显式携带 sim_time 时回退到这里最近一次观测值——这样改派/规则指令等
        "调用点拿不到 ctx.sim_time()" 的事件也能带上仿真钟，wall 仍按各自发生时刻。

        wall 传该帧的收包墙钟：它与 sim_time 同源（同一帧），下游据此可知这个
        仿真钟值是"什么时候"学到的。
        """
        if sim_time is None:
            return
        try:
            value = float(sim_time)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value):
            return
        with self._lock:
            self._last_sim_time = value
            if wall is not None:
                try:
                    wall_value = float(wall)
                except (TypeError, ValueError):
                    wall_value = None
                self._last_sim_wall = wall_value if wall_value and math.isfinite(wall_value) else None

    def log(self, text: str, sim_time: float | None = None, kind: str = "info",
            **extra) -> None:
        with self._lock:
            self._log(kind, text, sim_time=sim_time, **extra)

    def _log(self, kind: str, text: str, sim_time: float | None = None,
             wall: float | None = None, **extra) -> None:
        """Append one event with the double clock (wall + sim_time_s).

        sim_time 缺省回退最近一次 observe_sim_time()；**extra 原样并入事件字典
        （action/node/robot/reason…），供指标采集按结构化字段消费。

        wall 缺省取"写入这一刻"；由轮询线程补写的事件必须显式传入**事件真正到达
        的那一刻**（桥收包时记下的墙钟），否则时间戳会比真实发生晚一个轮询周期。

        sim_time 不再圆整（2026-12-14）：报文自带的时刻是仿真步长级的真值，
        保留一位小数会把 981.03 砍成 981.0，白丢 0.03 仿真秒。显示精度由消费方决定。
        """
        with self._lock:
            if sim_time is None:
                sim_time = self._last_sim_time
            event = {
                "kind": kind,
                "text": text,
                "wall": round(time.time() if wall is None else float(wall), 3),
                "sim_time_s": None if sim_time is None else float(sim_time),
            }
            event.update(extra)
            self.events.append(event)
            if len(self.events) > 600:
                del self.events[:200]

    def should_request(self, key: str) -> bool:
        """True once per key, so a waiting agent asks the operator a single time."""
        with self._lock:
            if key in self.requests_sent:
                return False
            self.requests_sent.add(key)
            return True

    def observation_evidence(self) -> dict:
        """Read-only copy of observations retained for status/attribution displays."""
        with self._lock:
            return dict(self._observation_evidence)

    def events_tail(self, limit: int = 50, kind: str | None = None) -> list[dict]:
        """事件流水尾部拷贝（指挥侧 MCP 工具用）；kind 可过滤（order/bda/sensor/info…）。"""
        with self._lock:
            items = self.events if kind is None else [e for e in self.events if e.get("kind") == kind]
            return [dict(e) for e in items[-max(1, min(int(limit), 200)):]]

    def set_plan_source(self, robot_id: str, source: str, *, initial: bool = False) -> None:
        """Record the latest plan source; initial=True freezes the first-selection source.

        source 取值（新增语义，旧值仍兼容）：
            llm                   LLM 选出的计划通过校验
            llm_invalid_fallback  LLM 计划不可用，使用默认计划
            dynamic_claim         AR 集群由黑板动态认领生成的确定性计划
            mopup                 战斗机清场后由黑板清剿认领生成的确定性计划
            fallback              旧数据/旧路径的通用确定性来源
        """
        robot = str(robot_id or "")
        value = str(source or "")
        with self._lock:
            self.plan_source[robot] = value
            if initial:
                self.initial_plan_source.setdefault(robot, value)

    def record_replan_llm(self, robot_id: str, *, ok: bool) -> None:
        """Append one failed-step replan outcome: llm_ok (valid plan) or llm_failed."""
        robot = str(robot_id or "")
        with self._lock:
            self.replan_llm_results.setdefault(robot, []).append(
                "llm_ok" if ok else "llm_failed"
            )

    def summary(self) -> dict:
        with self._lock:
            destroyed = [node for node in doctrine.NODE_PRIORITY if not self.node_alive.get(node, True)]
            return {
                "mission_id": self.mission_id,
                "phase": self.phase,
                "clearance": self.clearance,
                "human_clearance": self.clearance,
                "radar_clear": self.radar_clear(),
                "surviving_radars": self.surviving_radars(),
                "marked_nodes": {node: dict(entry) for node, entry in self.marked_nodes.items()},
                "hold": self.hold,
                "aborted": self.abort,
                "nodes_total": len(doctrine.NODES),
                "nodes_destroyed": destroyed,
                "nodes_alive": [n for n in doctrine.NODE_PRIORITY if n not in destroyed],
                "node_destroyed_by": dict(self.node_destroyed_by),
                # 双钟（2026-12-14）：毁伤时刻的仿真钟与墙钟并排给出，供指标直接取用。
                "node_destroyed_sim": dict(self.node_destroyed_sim),
                "node_destroyed_wall": dict(self.node_destroyed_wall),
                "commander_source": self.commander_source,
                "commander_render_source": self.commander_render_source,
                "plan_source": dict(self.plan_source),
                "initial_plan_source": dict(self.initial_plan_source),
                "replan_llm_results": {
                    robot: list(outcomes)
                    for robot, outcomes in self.replan_llm_results.items()
                },
                "preplan": dict(self.seeded),
                "preplan_fallback": dict(self.seed_fallbacks),
                "recalled": sorted(self.recalled),
                # 指挥侧时延口径（指标采集/批处理消费）：下达 → 方案就绪 → 任务开跑。
                # 字段缺失（None）时下游不得自行编造，宁可留空。
                "mission_issued_wall": getattr(self, "issued_wall", None),
                "pending_ready_wall": getattr(self, "pending_ready_wall", None),
                "mission_started_wall": getattr(self, "started_wall", None),
            }
