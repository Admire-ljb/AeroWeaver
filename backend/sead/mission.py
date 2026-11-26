"""sead/mission.py
一次“指挥官下令的 SEAD 任务”的共享任务状态。

它不是记忆模块（zeroshot：不跨任务学习），而是一次任务运行期内所有无人机
行为树共享的“作战黑板”：交战规则（清场许可 / 暂停 / 中止）、目标节点存活、
目标认领（防止两辆卡车打同一个节点），以及给操作员看的事件流水。
"""

from __future__ import annotations

import threading
import time

from sead import doctrine

CLEARANCE_WORDS = (
    "清场", "批准", "同意", "允许", "开火", "放手", "执行打击", "清除", "可以打",
    "开始打击", "批准开火", "clearance", "cleared", "engage", "open fire", "approved",
)
HOLD_WORDS = ("暂停", "保持待机", "继续待机", "先待机", "不要开火", "暂不开火", "不准开火", "hold", "stand by")
ABORT_WORDS = ("返航", "中止", "终止任务", "退出战斗", "放弃任务", "abort", "rtb", "recall")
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
    groups = (("ABORT", ABORT_WORDS), ("CLEARANCE", CLEARANCE_WORDS),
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
        self.reset()

    # ---- lifecycle -----------------------------------------------------------------
    def reset(self, mission_id: str | None = None) -> None:
        with self._lock:
            self.mission_id = mission_id
            self.phase = "idle" if mission_id is None else "executing"
            self.clearance = False
            self.clearance_wall: float | None = None
            self.clearance_text = ""
            self.hold = False
            self.abort = False
            self.cancel = threading.Event()
            self.hold_stop = threading.Event()   # stops the post-mission holding patterns
            self.arm_targets: dict[str, str] = dict(doctrine.ARM_DEFAULT_TARGET)
            self.claims: dict[str, str] = {}
            self.preferred: dict[str, str] = {}
            self.node_alive: dict[str, bool] = {node: True for node in doctrine.NODES}
            self.node_destroyed_by: dict[str, str] = {}
            self.node_destroyed_sim: dict[str, float] = {}
            self.events: list[dict] = []
            self.requests_sent: set[str] = set()
            self.started_wall: float | None = None
            self.commander_source = ""
            self.plan_source: dict[str, str] = {}
            self.arm_impact: dict[str, str] = {}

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
    def grant_clearance(self, text: str = "") -> bool:
        with self._lock:
            if self.clearance:
                return False
            self.clearance = True
            self.clearance_wall = time.time()
            self.clearance_text = str(text or "")
            self.hold = False
            self._log("order", f"指挥官下达清场指令：{self.clearance_text}")
            return True

    def order_hold(self) -> bool:
        with self._lock:
            if self.hold:
                return False
            self.hold = True
            self._log("order", "指挥官下达暂停指令：炸弹卡车保持待机")
            return True

    def order_abort(self) -> None:
        with self._lock:
            self.abort = True
            self.cancel.set()
            self.hold_stop.set()
            self._log("order", "指挥官下达中止指令：全体返航（恢复默认待机航线）")

    def strike_permitted(self) -> bool:
        """Trucks may only launch after an explicit operator clearance."""
        return self.clearance and not self.hold and not self.cancel.is_set()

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

    def mark_destroyed(self, node: str, by: str = "", sim_time: float | None = None) -> bool:
        """Record battle damage; returns True only on the first report for that node."""
        with self._lock:
            if node not in self.node_alive or not self.node_alive[node]:
                return False
            self.node_alive[node] = False
            self.node_destroyed_by[node] = by
            self.node_destroyed_sim[node] = float(sim_time) if sim_time is not None else -1.0
            label = doctrine.NODES[node]["label"]
            self._log("bda", f"{node}（{label}）确认摧毁" + (f"，打击者 {by}" if by else ""),
                      sim_time=sim_time)
            return True

    def target_destroyed(self, node: str) -> bool:
        with self._lock:
            return node in self.node_alive and not self.node_alive[node]

    def alive_nodes(self) -> list[str]:
        with self._lock:
            return [node for node in doctrine.NODE_PRIORITY if self.node_alive.get(node, False)]

    def all_destroyed(self) -> bool:
        return not self.alive_nodes()

    def set_preferred(self, robot: str, node: str | None) -> None:
        """Remember the target the commander named for this striker (None clears it)."""
        with self._lock:
            if node and node in doctrine.NODES and node not in self.preferred.values():
                self.preferred[robot] = node
            else:
                self.preferred.pop(robot, None)

    def claimable(self, robot: str) -> str | None:
        """The node this striker may take next, without claiming it (None when there is none)."""
        preferred = self.preferred.get(robot)
        if preferred and self.node_alive.get(preferred, False) and self.claims.get(preferred) in (None, robot):
            return preferred
        alive = [node for node in doctrine.NODE_PRIORITY if self.node_alive.get(node, False)]
        candidates = [node for node in alive if self.claims.get(node) in (None, robot)]
        return candidates[0] if candidates else None

    def claim_next(self, robot: str) -> str | None:
        """Exclusive target claim for a striker: the commander-named node first, then priority order."""
        with self._lock:
            target = self.claimable(robot)
            if target is not None:
                self.claims[target] = robot
            return target

    def claim(self, node: str, robot: str) -> bool:
        with self._lock:
            owner = self.claims.get(node)
            if owner is not None and owner != robot:
                return False
            self.claims[node] = robot
            return True

    def release_claim(self, node: str, robot: str) -> None:
        with self._lock:
            if self.claims.get(node) == robot:
                del self.claims[node]

    def assign_arm_target(self, robot: str, node: str | None) -> None:
        with self._lock:
            if node:
                self.arm_targets[robot] = node

    def arm_target(self, robot: str) -> str:
        with self._lock:
            return self.arm_targets.get(robot) or ""

    # ---- operator-facing bookkeeping ------------------------------------------------
    def log(self, text: str, sim_time: float | None = None, kind: str = "info") -> None:
        with self._lock:
            self._log(kind, text, sim_time=sim_time)

    def _log(self, kind: str, text: str, sim_time: float | None = None) -> None:
        self.events.append({
            "kind": kind,
            "text": text,
            "wall": round(time.time(), 3),
            "sim_time_s": None if sim_time is None else round(float(sim_time), 1),
        })
        if len(self.events) > 600:
            del self.events[:200]

    def should_request(self, key: str) -> bool:
        """True once per key, so a waiting agent asks the operator a single time."""
        with self._lock:
            if key in self.requests_sent:
                return False
            self.requests_sent.add(key)
            return True

    def summary(self) -> dict:
        with self._lock:
            destroyed = [node for node in doctrine.NODE_PRIORITY if not self.node_alive.get(node, True)]
            return {
                "mission_id": self.mission_id,
                "phase": self.phase,
                "clearance": self.clearance,
                "hold": self.hold,
                "aborted": self.abort,
                "nodes_total": len(doctrine.NODES),
                "nodes_destroyed": destroyed,
                "nodes_alive": [n for n in doctrine.NODE_PRIORITY if n not in destroyed],
                "node_destroyed_by": dict(self.node_destroyed_by),
                "commander_source": self.commander_source,
                "plan_source": dict(self.plan_source),
            }
