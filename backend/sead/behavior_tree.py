"""sead/behavior_tree.py
SEAD 无人机行为树（py_trees）—— 每个技能就是一棵树，树的每个节点只依据
AFSIM 的权威反馈（平台位置、武器事件、节点存活）推进阶段。

与 Afsim_AEI 空战行为树相同的工程约定：
    - 节点幂等下发：同一航段只下发一次航路点，租约由适配器后台续期；
    - 失败即事实：节点失败时在 ctx.message 里写明“为什么不行”，交给上层的
      重试 / 重规划处理，绝不假装成功；
    - 中止优先：每个节点先检查任务中止标志；
    - 交战规则硬约束：炸弹卡车的开火节点前必须有“已获清场许可”条件节点。

两条补充约定（2026-11-25 实战后）：
    - 节点每次进入都会重新初始化（py_trees 的 Retry 重试时同样调用 initialise），
      每次发射 / 每个航段的“一次性状态”在 on_enter 里重置，补射才会真的重发；
    - 航路是否真的生效由适配器的看门狗判定（桥和插件的回执不可信），飞机不受控时
      所有飞行节点立即失败，不再对着一个不会到达的航点空等。
"""

from __future__ import annotations

import time

import py_trees
from py_trees import decorators
from py_trees.behaviour import Behaviour
from py_trees.common import Status
from py_trees.composites import Sequence, Selector

from sead import doctrine

TICK_SECONDS = 0.25


class SeadContext:
    """Execution context shared by every node of one tree (= one skill run)."""

    def __init__(self, adapter, robot_id: str, skill_name: str) -> None:
        self.adapter = adapter
        self.robot_id = str(robot_id)
        spec = doctrine.ROSTER[self.robot_id]
        self.platform = spec["platform"]
        self.kind = spec["kind"]
        self.alt_m = spec["alt_m"]
        self.speed_mps = spec["speed_mps"]
        self.skill_name = skill_name
        self.logs: list[str] = []
        self.output: dict = {}
        self.message = ""

    # ---- helpers -------------------------------------------------------------------
    @property
    def mission(self):
        return self.adapter.mission

    def cancelled(self) -> bool:
        return self.mission.cancelled()

    def sim_time(self) -> float:
        value = self.adapter.world().sim_time_s
        return float(value or 0.0)

    def log(self, text: str) -> None:
        self.logs.append(f"[{self.sim_time():7.1f}s] {text}")

    def say(self, text: str) -> None:
        self.log(text)
        self.adapter.say(self.robot_id, text)

    def fail(self, node: Behaviour, text: str) -> Status:
        self.message = text
        self.log(f"✗ {node.name}: {text}")
        return Status.FAILURE

    def done(self, node: Behaviour, text: str) -> Status:
        self.log(f"✓ {node.name}: {text}")
        return Status.SUCCESS

    def position(self) -> dict | None:
        return self.adapter.position_of(self.robot_id)

    def node_position(self, node: str) -> tuple[float, float]:
        return self.mission.node_position(node)

    def stop_reason(self) -> str:
        return self.mission.stop_reason()

    def grounded(self, *, respect_cancel: bool = True) -> str:
        """Why flying nodes must return now; empty while the aircraft may keep flying."""
        if respect_cancel and self.cancelled():
            return self.stop_reason()
        if self.adapter.unresponsive(self.robot_id):
            return "航路多次未生效，飞机不受控"
        return ""


class SeadNode(Behaviour):
    """Base class: context, abort check and wall-clock bookkeeping."""

    def __init__(self, ctx: SeadContext, name: str) -> None:
        super().__init__(name)
        self.ctx = ctx
        self.entered_wall: float | None = None

    def initialise(self) -> None:
        # py_trees calls initialise on every (re-)entry, e.g. for each Retry attempt:
        # per-attempt state must be rebuilt here or a restrike would never re-fire.
        self.entered_wall = time.time()
        self.on_enter()

    def on_enter(self) -> None:
        """Called each time the node is entered."""
        pass

    def aborted(self) -> bool:
        reason = self.ctx.grounded()
        if reason:
            self.ctx.message = reason
            return True
        return False

    def elapsed(self) -> float:
        return 0.0 if self.entered_wall is None else time.time() - self.entered_wall

    def update(self) -> Status:
        return Status.FAILURE


class LegCycler:
    """Plain-Python helper: fly a closed list of points, switching at each end."""

    def __init__(self, ctx: SeadContext, points, *, label: str,
                 switch_radius_km: float = doctrine.PATROL_SWITCH_RADIUS_KM,
                 respect_cancel: bool = True) -> None:
        self.ctx = ctx
        self.points = [tuple(point[:2]) for point in points]
        self.label = label
        self.switch_radius_km = switch_radius_km
        # The post-mission holding pattern keeps flying after the mission flag is set.
        self.respect_cancel = respect_cancel
        self.index = 0
        self.commanded = False
        self.legs_flown = 0

    def _fly_current(self) -> None:
        lat, lon = self.points[self.index]
        self.ctx.adapter.fly_to(self.ctx.robot_id, lat, lon, self.ctx.alt_m, self.ctx.speed_mps,
                                label=self.label)
        self.commanded = True

    def step(self) -> Status:
        """Issue / advance the current leg. RUNNING while cycling, FAILURE if the aircraft is gone."""
        ctx = self.ctx
        position = ctx.position()
        if position is None:
            ctx.message = "平台已损失"
            return Status.FAILURE
        reason = ctx.grounded(respect_cancel=self.respect_cancel)
        if reason:
            ctx.message = reason
            return Status.FAILURE
        if not self.commanded:
            self._fly_current()
            ctx.log(f"→ {self.label}：前往航段 {self.index + 1}/{len(self.points)} "
                    f"({self.points[self.index][0]:.3f}N,{self.points[self.index][1]:.3f}E)")
            return Status.RUNNING
        lat, lon = self.points[self.index]
        range_km = doctrine.distance_km(position["lat_deg"], position["lon_deg"], lat, lon)
        if range_km <= self.switch_radius_km:
            self.index = (self.index + 1) % len(self.points)
            self.legs_flown += 1
            self._fly_current()
            ctx.log(f"↻ {self.label}：到达端点，转向航段 {self.index + 1}/{len(self.points)}")
        return Status.RUNNING


# ═══════════════════════════════ nodes ═══════════════════════════════
class PlatformAlive(SeadNode):
    def update(self) -> Status:
        if self.aborted():
            return Status.FAILURE
        if self.ctx.adapter.alive(self.ctx.robot_id):
            return Status.SUCCESS
        return self.ctx.fail(self, "平台已损失（被击落或已完成撞击）")


class TargetAlive(SeadNode):
    def __init__(self, ctx: SeadContext, target: str, *, name: str | None = None) -> None:
        super().__init__(ctx, name or f"{target}仍未摧毁")
        self.target = target

    def update(self) -> Status:
        if self.aborted():
            return Status.FAILURE
        if self.ctx.mission.target_destroyed(self.target):
            return self.ctx.fail(self, f"{self.target} 已被摧毁，无需再打")
        return Status.SUCCESS


class TargetDestroyed(SeadNode):
    def __init__(self, ctx: SeadContext, target: str, *, name: str | None = None) -> None:
        super().__init__(ctx, name or f"{target}毁伤确认")
        self.target = target

    def update(self) -> Status:
        if self.ctx.mission.target_destroyed(self.target):
            return self.ctx.done(self, f"{self.target} 毁伤确认")
        return self.ctx.fail(self, f"{self.target} 仍然存活")


class ClearanceGranted(SeadNode):
    """Rules-of-engagement gate: hard precondition for every truck launch."""

    def update(self) -> Status:
        if self.aborted():
            return Status.FAILURE
        if self.ctx.mission.strike_permitted():
            return Status.SUCCESS
        return self.ctx.fail(self, "未获指挥官清场许可，禁止开火")


class FlyTo(SeadNode):
    """Fly to one waypoint and succeed inside ``arrive_km``."""

    def __init__(self, ctx: SeadContext, lat: float, lon: float, *, alt_m: float, arrive_km: float,
                 timeout_s: float, label: str) -> None:
        super().__init__(ctx, label)
        self.lat, self.lon, self.alt_m = float(lat), float(lon), float(alt_m)
        self.arrive_km = float(arrive_km)
        self.timeout_s = float(timeout_s)
        self.commanded = False

    def on_enter(self) -> None:
        self.commanded = False

    def update(self) -> Status:
        ctx = self.ctx
        if self.aborted():
            return Status.FAILURE
        position = ctx.position()
        if position is None:
            return ctx.fail(self, "平台已损失")
        range_km = doctrine.distance_km(position["lat_deg"], position["lon_deg"], self.lat, self.lon)
        if range_km <= self.arrive_km:
            return ctx.done(self, f"到达 {self.name}（距离 {range_km:.1f} km）")
        if not self.commanded:
            ack = ctx.adapter.fly_to(ctx.robot_id, self.lat, self.lon, self.alt_m, ctx.speed_mps,
                                     label=self.name)
            ctx.log(f"→ 前往 {self.name} ({self.lat:.3f}N,{self.lon:.3f}E,{self.alt_m:.0f}m)，"
                    f"当前距离 {range_km:.1f} km，指令 {ack.get('status')}")
            if ack.get("status") == "REJECTED":
                return ctx.fail(self, f"飞行指令被安全层拒收：{ack.get('reason')}")
            self.commanded = True
        if self.elapsed() > self.timeout_s:
            return ctx.fail(self, f"前往 {self.name} 超时（{self.timeout_s:.0f}s 内未到达，剩余 {range_km:.1f} km）")
        return Status.RUNNING


class GoToStandoffUnlessCleared(FlyTo):
    """Reach the standoff anchor, unless clearance already arrived: a cleared truck
    goes straight on to its strike instead of flying back to the anchor first."""

    def update(self) -> Status:
        if not self.aborted() and self.ctx.mission.strike_permitted():
            return self.ctx.done(self, "已获清场许可，无需前往待机位")
        return super().update()


class StationKeep(SeadNode):
    """Cycle through a closed list of points until ``until()`` becomes true."""

    def __init__(self, ctx: SeadContext, points, *, until, name: str) -> None:
        super().__init__(ctx, name)
        self.until = until
        self.points = list(points)
        self.cycler: LegCycler | None = None

    def on_enter(self) -> None:
        self.cycler = LegCycler(self.ctx, self.points, label=self.name)

    def update(self) -> Status:
        ctx = self.ctx
        if self.aborted():
            return Status.FAILURE
        if self.until():
            return ctx.done(self, f"{self.name}结束（共飞 {self.cycler.legs_flown} 段）")
        return self.cycler.step()


class HoldForClearance(SeadNode):
    """Station-keep on the standoff line and ask the commander once for clearance."""

    def __init__(self, ctx: SeadContext, points) -> None:
        super().__init__(ctx, "防区外待机-等待清场")
        self.points = list(points)
        self.requested = False
        self.cycler: LegCycler | None = None

    def on_enter(self) -> None:
        self.cycler = LegCycler(self.ctx, self.points, label="防区外待机")

    def update(self) -> Status:
        ctx = self.ctx
        if self.aborted():
            return Status.FAILURE
        if ctx.mission.strike_permitted():
            return ctx.done(self, "已获清场许可，转入打击")
        if ctx.mission.all_destroyed():
            return ctx.done(self, "全部红方节点已被摧毁，无需打击")
        if not self.requested:
            self.requested = True
            if ctx.mission.should_request("clearance"):
                alive = ctx.mission.alive_nodes()
                ctx.say(
                    f"{ctx.robot_id}（{ctx.platform}）已到达防区外待机位，弹药就绪。"
                    f"当前存活红方节点 {len(alive)} 个：{', '.join(alive) or '无'}。"
                    "等待指挥官下达“清场”指令。"
                )
        return self.cycler.step()


class HoldForWork(SeadNode):
    """Keep the standoff racetrack until there is a node this truck may claim.

    Before clearance the truck is simply on station (the caller decides what is next);
    once cleared, the hold ends as soon as a target is free instead of droning on
    along a finished route.
    """

    def __init__(self, ctx: SeadContext, point) -> None:
        super().__init__(ctx, "防区外待机-等待目标")
        self.points = standoff_pattern(point)
        self.cycler: LegCycler | None = None

    def on_enter(self) -> None:
        self.cycler = LegCycler(self.ctx, self.points, label="防区外待机")

    def update(self) -> Status:
        ctx = self.ctx
        mission = ctx.mission
        if self.aborted():
            return Status.FAILURE
        if mission.all_destroyed():
            return ctx.done(self, "全部红方节点已被摧毁，无需打击")
        if not mission.clearance:
            return ctx.done(self, "已到达防区外待机位")
        work = mission.strike_permitted() and mission.claimable(ctx.robot_id)
        if work:
            return ctx.done(self, f"有可打击目标 {work}，结束待机")
        return self.cycler.step()


class CloseToRange(SeadNode):
    """Push from the standoff line to a firing point short of the target."""

    def __init__(self, ctx: SeadContext, target: str, *, timeout_s: float = 900.0) -> None:
        super().__init__(ctx, f"抵近{target}至射程内")
        self.target = target
        self.timeout_s = float(timeout_s)
        self.last_aim_wall = 0.0

    def on_enter(self) -> None:
        self.last_aim_wall = 0.0

    def update(self) -> Status:
        ctx = self.ctx
        if self.aborted():
            return Status.FAILURE
        if ctx.mission.target_destroyed(self.target):
            # The wingman (or a decoy drone) got there first: stop closing at once.
            return ctx.fail(self, f"{self.target} 已被摧毁（友机战果），停止抵近")
        position = ctx.position()
        if position is None:
            return ctx.fail(self, "平台已损失")
        tlat, tlon = ctx.node_position(self.target)
        range_km = doctrine.distance_km(position["lat_deg"], position["lon_deg"], tlat, tlon)
        if range_km <= doctrine.FIRE_RANGE_KM:
            return ctx.done(self, f"{self.target} 进入射程（{range_km:.1f} km）")
        now = time.time()
        if now - self.last_aim_wall > 6.0:
            self.last_aim_wall = now
            # Aim point on the target→shooter line, ``standoff`` short of the target.
            standoff = min(doctrine.FIRING_STANDOFF_KM, max(range_km - 2.0, 1.0))
            scale = standoff / max(range_km, 1e-3)
            north_km, east_km = doctrine.to_km_offsets(tlat, tlon, position["lat_deg"], position["lon_deg"])
            aim = doctrine.offset_km(tlat, tlon, north_km * scale, east_km * scale)
            # The aiming point moves while closing, so the watchdog judges progress by the target.
            ctx.adapter.fly_to(ctx.robot_id, aim[0], aim[1], ctx.alt_m, ctx.speed_mps,
                               label=f"抵近{self.target}", target=self.target, goal=(tlat, tlon))
            ctx.log(f"→ 抵近 {self.target}：距离 {range_km:.1f} km，射击点 {aim[0]:.3f}N,{aim[1]:.3f}E")
        if self.elapsed() > self.timeout_s:
            return ctx.fail(self, f"抵近 {self.target} 超时（仍相距 {range_km:.1f} km）")
        return Status.RUNNING


class Fire(SeadNode):
    """Launch one glide bomb at ``target`` and confirm it with AFSIM's WEAPON_FIRED event."""

    def __init__(self, ctx: SeadContext, target: str) -> None:
        super().__init__(ctx, f"发射滑翔弹→{target}")
        self.target = target
        self.sent_wall: float | None = None
        self.event_index = 0

    def on_enter(self) -> None:
        # One launch per entry: a Retry attempt is a new shot, not a replay of the last one.
        self.sent_wall = None
        self.event_index = 0

    def update(self) -> Status:
        ctx = self.ctx
        if self.aborted():
            return Status.FAILURE
        if not ctx.mission.strike_permitted():
            return ctx.fail(self, "清场许可已撤回，取消发射")
        if self.sent_wall is None:
            self.event_index = ctx.adapter.world().event_count()
            ack = ctx.adapter.call_script(ctx.robot_id, "AwFire", self.target)
            if ack.get("status") != "OK":
                return ctx.fail(self, f"发射指令未被仿真接受：{ack.get('status')} {ack.get('reason')}")
            self.sent_wall = time.time()
            return Status.RUNNING
        for event in ctx.adapter.world().events_since(self.event_index):
            if (event.get("kind") == "weapon_event" and event.get("event_type") == "FIRED"
                    and event.get("firing_platform_name") == ctx.platform):
                ctx.say(f"{ctx.robot_id}（{ctx.platform}）已对 {self.target} 发射滑翔弹。")
                return ctx.done(self, f"对 {self.target} 发射 1 枚滑翔弹")
        if time.time() - self.sent_wall > 5.0:
            return ctx.fail(self, f"未检测到发射事件（{self.target} 已被摧毁、不在本机航迹/射程内或弹药耗尽）")
        return Status.RUNNING


class Assess(SeadNode):
    """Battle-damage assessment: keep station while the weapon flies, then judge the target."""

    def __init__(self, ctx: SeadContext, target: str) -> None:
        super().__init__(ctx, f"毁伤评估-{target}")
        self.target = target
        self.fired_sim: float | None = None
        self.cycler: LegCycler | None = None

    def on_enter(self) -> None:
        # The BDA window starts with this shot, not with the previous one.
        self.fired_sim = None
        position = self.ctx.position()
        self.cycler = None
        if position is not None:
            # Stand off north/south of the firing point while the weapon is in flight.
            self.cycler = LegCycler(self.ctx, [
                doctrine.offset_km(position["lat_deg"], position["lon_deg"], doctrine.STANDOFF_LEG_KM, 0.0),
                doctrine.offset_km(position["lat_deg"], position["lon_deg"], -doctrine.STANDOFF_LEG_KM, 0.0),
            ], label="射击后待机")

    def update(self) -> Status:
        ctx = self.ctx
        if self.aborted():
            return Status.FAILURE
        if self.fired_sim is None:
            self.fired_sim = ctx.sim_time()
        if ctx.mission.target_destroyed(self.target):
            return ctx.done(self, f"{self.target} 毁伤确认（命中）")
        if ctx.sim_time() - self.fired_sim >= doctrine.BDA_WINDOW_SIM_S:
            return ctx.fail(self, f"{self.target} 未命中（{doctrine.BDA_WINDOW_SIM_S:.0f}s 内无毁伤证据），需要补射")
        return self.cycler.step() if self.cycler is not None else Status.RUNNING


class Impact(SeadNode):
    """Anti-radiation drone: trigger the terminal impact on ``target``."""

    def __init__(self, ctx: SeadContext, target: str) -> None:
        super().__init__(ctx, f"撞击-{target}")
        self.target = target
        self.sent_wall: float | None = None

    def on_enter(self) -> None:
        self.sent_wall = None

    def update(self) -> Status:
        ctx = self.ctx
        if self.aborted():
            return Status.FAILURE
        if self.sent_wall is None:
            if ctx.position() is None:
                return ctx.fail(self, "平台已损失")
            ctx.mission.arm_impact[self.target] = ctx.robot_id
            ack = ctx.adapter.call_script(ctx.robot_id, "AwImpact", self.target)
            if ack.get("status") != "OK":
                return ctx.fail(self, f"撞击指令未被仿真接受：{ack.get('status')} {ack.get('reason')}")
            ctx.say(f"{ctx.robot_id}（{ctx.platform}）抵近 {self.target}，执行撞击。")
            self.sent_wall = time.time()
            return Status.RUNNING
        if not ctx.adapter.alive(ctx.robot_id):
            return ctx.done(self, f"已对 {self.target} 完成撞击")
        if time.time() - self.sent_wall > 8.0:
            return ctx.fail(self, f"撞击未生效（{self.target} 可能已毁）")
        return Status.RUNNING


# ═══════════════════════════════ trees ═══════════════════════════════
def _mission_over(ctx: SeadContext) -> bool:
    return ctx.mission.all_destroyed()


def standoff_pattern(point) -> list[tuple[float, float]]:
    """North/south station-keeping legs around the standoff anchor."""
    lat, lon = point[0], point[1]
    return [
        doctrine.offset_km(lat, lon, doctrine.STANDOFF_LEG_KM, 0.0),
        doctrine.offset_km(lat, lon, -doctrine.STANDOFF_LEG_KM, 0.0),
    ]


def build_isr_patrol(ctx: SeadContext, points=None) -> Behaviour:
    """Patrol the fixed front line until every red node is destroyed (the post-mission
    holding pattern in runtime._post_mission_hold then keeps the ISR on the same line)."""
    return Sequence("侦察机前沿巡逻", memory=True, children=[
        PlatformAlive(ctx, "平台存活"),
        StationKeep(ctx, list(points or doctrine.ISR_PATROL), until=lambda: _mission_over(ctx),
                    name="前沿巡逻"),
    ])


def build_arm_strike(ctx: SeadContext, target: str) -> Behaviour:
    lat, lon = ctx.node_position(target)
    return Sequence("反辐射无人机打击", memory=True, children=[
        PlatformAlive(ctx, "平台存活"),
        TargetAlive(ctx, target),
        FlyTo(ctx, lat, lon, alt_m=ctx.alt_m, arrive_km=doctrine.ARM_IMPACT_RANGE_KM,
              timeout_s=1200.0, label=f"突防至{target}"),
        Impact(ctx, target),
    ])


def build_striker_hold(ctx: SeadContext, point) -> Behaviour:
    lat, lon, alt = point
    ctx.alt_m = float(alt)
    return Sequence("炸弹卡车防区外就位", memory=True, children=[
        PlatformAlive(ctx, "平台存活"),
        GoToStandoffUnlessCleared(ctx, lat, lon, alt_m=alt, arrive_km=doctrine.ARRIVE_RADIUS_KM,
                                  timeout_s=1200.0, label="防区外待机位"),
        HoldForWork(ctx, point),
    ])


def build_striker_await(ctx: SeadContext, point) -> Behaviour:
    """Hold on the standoff line until the commander clears the trucks.

    The anchor leg lives inside this skill on purpose: a truck that is not yet cleared
    can never report "on station" or ask for clearance from anywhere but the standoff
    line.  A truck that is already cleared skips the leg instead of flying back.
    """
    ctx.alt_m = float(point[2])
    lat, lon, alt = point
    return Sequence("炸弹卡车待机-等待清场", memory=True, children=[
        PlatformAlive(ctx, "平台存活"),
        GoToStandoffUnlessCleared(ctx, lat, lon, alt_m=alt, arrive_km=doctrine.ARRIVE_RADIUS_KM,
                                  timeout_s=1200.0, label="防区外待机位"),
        HoldForClearance(ctx, standoff_pattern(point)),
    ])


def build_striker_strike(ctx: SeadContext, target: str) -> Behaviour:
    strike = Sequence(f"炸弹卡车打击-{target}", memory=True, children=[
        PlatformAlive(ctx, "平台存活"),
        TargetAlive(ctx, target),
        ClearanceGranted(ctx, "已获清场许可"),
        CloseToRange(ctx, target),
        # Re-checked after the approach: the wingman may have destroyed it meanwhile.
        TargetAlive(ctx, target, name=f"{target}抵近后仍存活"),
        decorators.Retry("未命中则补射", Sequence("发射并评估", memory=True, children=[
            Fire(ctx, target),
            Assess(ctx, target),
        ]), num_failures=doctrine.MAX_RESTRIKES + 1),   # py_trees counts the first shot too: 1 + 3
        TargetDestroyed(ctx, target),
    ])
    # Whoever destroyed the node, the strike is done: a target lost to the wingman on
    # the way in is a completed task, not a failure.
    return Selector(f"炸弹卡车打击-{target}", memory=True, children=[
        strike,
        TargetDestroyed(ctx, target, name=f"{target}摧毁确认（兜底）"),
    ])


def run_tree(root: Behaviour, ctx: SeadContext, *, wall_timeout_s: float | None = None) -> bool:
    """Tick one tree to completion. Returns True on SUCCESS, False on FAILURE/abort/timeout."""
    tree = py_trees.trees.BehaviourTree(root)
    deadline = None if wall_timeout_s is None else time.monotonic() + wall_timeout_s
    try:
        while True:
            tree.tick()
            if root.status != Status.RUNNING:
                break
            if deadline is not None and time.monotonic() > deadline:
                ctx.message = "行为树执行超时"
                break
            time.sleep(TICK_SECONDS)
    finally:
        # This tree no longer waits for any waypoint: the adapter must not judge the
        # last route "ineffective" while the aircraft just flies on.
        stop = getattr(ctx.adapter, "stop_watching", None)
        if callable(stop):
            try:
                stop(ctx.robot_id)
            except Exception:
                pass
    if root.status == Status.SUCCESS:
        return True
    if not ctx.message:
        ctx.message = f"行为树失败（终止节点：{getattr(root.tip(), 'name', root.name)}）"
    return False
