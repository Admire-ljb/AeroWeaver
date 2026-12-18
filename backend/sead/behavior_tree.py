"""sead/behavior_tree.py
SEAD 无人机行为树（py_trees）—— 每个技能就是一棵树，树的每个节点只依据
AFSIM 的权威反馈（平台位置、武器事件、节点存活）推进阶段。

与 Afsim_AEI 空战行为树相同的工程约定：
    - 节点幂等下发：同一航段只下发一次航路点，租约由适配器后台续期；
    - 失败即事实：节点失败时在 ctx.message 里写明“为什么不行”，交给上层的
      重试 / 重规划处理，绝不假装成功；
    - 中止优先：每个节点先检查任务中止标志；
    - 交战规则硬约束：重型战斗机的开火节点前必须有“已获清场许可”条件节点。

两条补充约定（2026-11-25 实战后）：
    - 节点每次进入都会重新初始化（py_trees 的 Retry 重试时同样调用 initialise），
      每次发射 / 每个航段的“一次性状态”在 on_enter 里重置，补射才会真的重发；
    - 航路是否真的生效由适配器的看门狗判定（桥和插件的回执不可信），飞机不受控时
      所有飞行节点立即失败，不再对着一个不会到达的航点空等。
"""

from __future__ import annotations

import os
import time

import py_trees
from py_trees import decorators
from py_trees.behaviour import Behaviour
from py_trees.common import Status
from py_trees.composites import Sequence, Selector

from sead import doctrine

TICK_SECONDS = 0.25
DEBUG_CLOCK_RATE_ENV = "AEROWEAVER_DEBUG_CLOCK_RATE"


def debug_clock_rate() -> float | None:
    """Development playback also bounds real time spent in flight behavior nodes.

    Normal missions keep their original wall-time limits. In debug mode the
    AFSIM clock rate translates those budgets to a comparable wall-time scale.
    """
    try:
        rate = float(os.getenv(DEBUG_CLOCK_RATE_ENV, ""))
    except ValueError:
        return None
    return rate if rate > 1.0 else None


def flight_wall_timeout(timeout_s: float) -> float:
    rate = debug_clock_rate()
    return timeout_s / rate if rate else timeout_s


def wall_clock() -> float:
    """Mission deadline clock; kept module-local for deterministic regression tests."""
    return time.monotonic()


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
        self.debug_wall_timeout_s = (None if skill_name in {
            "sead_recon_patrol", "sead_aru_standby", "sead_standoff_hold", "sead_await_clearance",
        } else 210.0) if debug_clock_rate() else None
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
    # 态势上报：向指挥官周期上报红方节点状态变化与毁伤评估结论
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
        error = getattr(self.adapter, "route_error", lambda robot_id: "")(self.robot_id)
        if error:
            return error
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
        ack = self.ctx.adapter.fly_to(self.ctx.robot_id, lat, lon, self.ctx.alt_m, self.ctx.speed_mps,
                                      label=self.label, owner=self.ctx.skill_name)
        if ack.get("status") != "ACCEPTED":
            raise RuntimeError(f"{self.label}初始航路未被接受：{ack.get('status')} {ack.get('reason')}")
        self.commanded = True

    def step(self) -> Status:
        """Issue / advance the current leg. RUNNING while cycling, FAILURE if the aircraft is gone."""
        ctx = self.ctx
        position = ctx.position()
        if position is None:
            ctx.message = "平台已损失"
            return Status.FAILURE
        if ctx.mission.is_recalled(ctx.robot_id):
            # 指挥官单机返航：停止重发本机航路，交给场景默认航线。
            ctx.message = "已单机返航（释放外部航路控制）"
            return Status.SUCCESS
        reason = ctx.grounded(respect_cancel=self.respect_cancel)
        if reason:
            ctx.message = reason
            return Status.FAILURE
        if not self.commanded:
            if self.ctx.skill_name == "sead_aru_standby":
                self.ctx.speed_mps = doctrine.ar_formation_speed(self.ctx.robot_id, self.ctx.position())
            try:
                self._fly_current()
            except RuntimeError as exc:
                ctx.message = str(exc)
                return Status.FAILURE
            ctx.log(f"→ {self.label}：前往航段 {self.index + 1}/{len(self.points)} "
                    f"({self.points[self.index][0]:.3f}N,{self.points[self.index][1]:.3f}E)")
            return Status.RUNNING
        lat, lon = self.points[self.index]
        range_km = doctrine.distance_km(position["lat_deg"], position["lon_deg"], lat, lon)
        if range_km <= self.switch_radius_km:
            self.index = (self.index + 1) % len(self.points)
            self.legs_flown += 1
            try:
                self._fly_current()
            except RuntimeError as exc:
                ctx.message = str(exc)
                return Status.FAILURE
            ctx.log(f"↻ {self.label}：到达端点，转向航段 {self.index + 1}/{len(self.points)}")
        return Status.RUNNING


# ═══════════════════════════════ nodes ═══════════════════════════════
# 平台存活自检
class PlatformAlive(SeadNode):
    def update(self) -> Status:
        if self.aborted():
            return Status.FAILURE
        if self.ctx.adapter.alive(self.ctx.robot_id):
            return Status.SUCCESS
        if self.ctx.kind == "arm":
            self.ctx.mission.finish_arm_assignment(self.ctx.robot_id)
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


class TargetMarked(SeadNode):
    """AR-UAV may approach only after a genuine, latched ISR geometric mark."""

    def __init__(self, ctx: SeadContext, target: str) -> None:
        super().__init__(ctx, f"ISR已标记雷达目标-{target}")
        self.target = target

    def update(self) -> Status:
        if self.aborted():
            return Status.FAILURE
        if not doctrine.target_allowed(self.ctx.kind, self.target):
            return self.ctx.fail(self, f"{self.target} 不是 AR-UAV 可攻击的雷达载体")
        if not self.ctx.adapter.alive(self.ctx.robot_id):
            return self.ctx.fail(self, "平台已损失")
        if self.ctx.mission.is_marked(self.target):
            return Status.SUCCESS
        return Status.RUNNING


class ClaimArTarget(SeadNode):
    def __init__(self, ctx: SeadContext, target: str) -> None:
        super().__init__(ctx, f"认领雷达目标-{target}")
        self.target = target

    def update(self) -> Status:
        if self.aborted():
            return Status.FAILURE
        claimed = self.ctx.mission.claim_next(self.ctx.robot_id, sim_time=self.ctx.sim_time())
        if claimed == self.target:
            return Status.SUCCESS
        return self.ctx.fail(self, f"{self.target} 已被摧毁/被友机认领，或目标类型不匹配")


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
        self.timeout_s = flight_wall_timeout(timeout_s)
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
        if ctx.skill_name == "sead_aru_standby" and ctx.mission.any_marked_radar():
            # 预案机例外（2026-12-09）：自己的预案目标未标记时不提前脱离集结飞行——
            # 保持前往编队待命航线，到编队后由 WaveStationKeep 按预案逐目标放行。
            seed = ctx.mission.seed_target(ctx.robot_id)
            if seed is None or ctx.mission.is_marked(seed):
                ctx.speed_mps = doctrine.ROSTER[ctx.robot_id]["speed_mps"]
                return ctx.done(self, "ISR 已标记存活雷达目标，集群结束集结转入打击段")
        if ctx.skill_name == "sead_aru_standby":
            ctx.speed_mps = doctrine.ar_formation_speed(ctx.robot_id, position)
        if ctx.mission.is_recalled(ctx.robot_id):
            return ctx.fail(self, "指挥官已下达单机返航，停止抵近并退出当前作战任务")
        range_km = doctrine.distance_km(position["lat_deg"], position["lon_deg"], self.lat, self.lon)
        if range_km <= self.arrive_km:
            return ctx.done(self, f"到达 {self.name}（距离 {range_km:.1f} km）")
        if not self.commanded:
            ack = ctx.adapter.fly_to(ctx.robot_id, self.lat, self.lon, self.alt_m, ctx.speed_mps,
                                     label=self.name, owner=ctx.skill_name)
            ctx.log(f"→ 前往 {self.name} ({self.lat:.3f}N,{self.lon:.3f}E,{self.alt_m:.0f}m)，"
                    f"当前距离 {range_km:.1f} km，指令 {ack.get('status')}")
            if ack.get("status") == "REJECTED":
                return ctx.fail(self, f"飞行指令被安全层拒收：{ack.get('reason')}")
            self.commanded = True
        if self.elapsed() > self.timeout_s:
            return ctx.fail(self, f"前往 {self.name} 超时（{self.timeout_s:.0f}s 内未到达，剩余 {range_km:.1f} km）")
        return Status.RUNNING


class FlyToMarked(FlyTo):
    """Accelerate within the bridge envelope, then close on the ISR-marked target."""

    ACCEL_REISSUE_S = 10.0        # 加速航路重发周期：随前飞位置重建，保持捕获包线有效
    ACCEL_SIM_BUDGET_S = 150.0    # 实测加速率 ~0.33 m/s²（180→230 需 ~150 仿真秒）

    def __init__(self, ctx: SeadContext, target: str) -> None:
        self.target = target
        self.last_aim_wall = 0.0
        self.accel_started_wall: float | None = None
        self.route_sent = False
        self.acceleration_sent = False
        self.speed_gate_passed = False
        super().__init__(ctx, 0.0, 0.0, alt_m=ctx.alt_m,
                         arrive_km=0.6,
                         timeout_s=1200.0, label=f"抵近已标记雷达目标{target}")

    def _command_attack_speed(self) -> Status | None:
        """(Re)send the acceleration route toward the live mark.

        The bridge re-captures ROUTE_PLAN from the aircraft's current state and
        occasionally refuses a re-issue (current_aircraft_state_outside_safety_
        envelope); degrade to a plain waypoint on the mark instead of failing
        the whole strike run — WAYPOINT has never been envelope-refused.
        """
        ack = self.ctx.adapter.fly_to_marked(self.ctx.robot_id, self.target,
                                             speed_mps=doctrine.AR_ATTACK_TRANSITION_SPEED_MPS,
                                             owner=self.ctx.skill_name)
        if ack.get("status") != "ACCEPTED":
            ack = self.ctx.adapter.fly_to(self.ctx.robot_id, self.lat, self.lon,
                                          self.ctx.alt_m, doctrine.AR_ATTACK_TRANSITION_SPEED_MPS,
                                          label=f"终端加速直飞-{self.target}", owner=self.ctx.skill_name)
            if ack.get("status") == "REJECTED":
                return self.ctx.fail(self, f"终端加速指令未被接受：{ack.get('reason')}")
        return None

    def update(self) -> Status:
        if self.ctx.mission.is_recalled(self.ctx.robot_id):
            return self.ctx.fail(self, "指挥官已下达单机返航，停止抵近并退出当前作战任务")
        marked = self.ctx.mission.marked_position(self.target)
        if marked is None:
            return self.ctx.fail(self, "缺少真实 ISR 标记位置，禁止撞击")
        position = self.ctx.position()
        if position is None:
            return self.ctx.fail(self, "平台已损失")
        self.lat, self.lon = marked
        # 友机撞击已在飞（认领者已进终端段）：跟进机不再陪跑突防，立即转跟进待命
        # （失败→执行循环退避重认领，目标被友机摧毁即改派）；认领者中途战损时由
        # Impact 复核晋升接管（2026-12-08，此前跟进机全程突防到 3 km 才被所有权
        # 复核拒绝，指挥官看到"朝目标飞又往回飞"）。
        impact_owner = self.ctx.mission.arm_impact.get(self.target)
        if impact_owner not in (None, self.ctx.robot_id):
            return self.ctx.fail(self, f"{self.target} 由友机撞击在飞，本机停止突防转入跟进待命")
        range_km = doctrine.distance_km(position["lat_deg"], position["lon_deg"], self.lat, self.lon)
        if range_km <= doctrine.ARM_IMPACT_RANGE_KM:
            return self.ctx.done(self, f"进入 {self.target} 终端撞击区（水平距离 {range_km:.2f} km）")
        if self.aborted():
            return Status.FAILURE
        self.ctx.speed_mps = doctrine.ROSTER[self.ctx.robot_id]["speed_mps"]
        velocity = position.get("velocity_ned_mps") or [0.0, 0.0, 0.0]
        current_speed = sum(float(value) ** 2 for value in velocity[:3]) ** 0.5
        # 加速门限取指令速度的 87.5%（210）：仿真自驾驶对 240 指令的稳定值随高度/
        # 转弯在 226-232 间浮动，且实测加速率 ~0.33 m/s²。旧 228 硬门限 + 30 墙秒
        # 窗口在 4x 调试倍率下数学上不可达（180→228 需 ~145 仿真秒 = 36 墙秒，
        # 2026-12-07 五机全部以 226.3 m/s 判"加速超时"，无一进入终端段）。
        # 210 仍显著高于编队速度 180，足以支撑终端俯冲。
        acceleration_floor_mps = doctrine.AR_ATTACK_TRANSITION_SPEED_MPS * 0.875
        if current_speed < acceleration_floor_mps and not self.speed_gate_passed:
            if self.accel_started_wall is None:
                self.accel_started_wall = time.time()
            if time.time() - self.last_aim_wall > self.ACCEL_REISSUE_S:
                self.last_aim_wall = time.time()
                failure = self._command_attack_speed()
                if failure is not None:
                    return failure
                if not self.acceleration_sent:
                    self.acceleration_sent = True
                    self.ctx.say(f"{self.ctx.robot_id} 从编队速度受控加速至 240 m/s，再进入终端撞击路线。")
            if time.time() - self.accel_started_wall > flight_wall_timeout(self.ACCEL_SIM_BUDGET_S):
                if range_km > doctrine.AR_ATTACK_TRANSITION_RADIUS_KM:
                    return self.ctx.fail(self, f"终端加速超时，当前速度 {current_speed:.1f} m/s")
                # 已进入攻击转换半径：带当前速度就近转入终端段（俯冲继续加速），
                # 不再让速度门阻塞撞击。
                self.speed_gate_passed = True
                self.ctx.say(f"{self.ctx.robot_id} 加速未达门限但已进入 {self.target} 转换半径，直接进入终端段。")
            else:
                return Status.RUNNING
        if not self.route_sent:
            self.route_sent = True
            ack = self.ctx.adapter.fly_to_marked(self.ctx.robot_id, self.target,
                                                 owner=self.ctx.skill_name)
            self.last_aim_wall = time.time()
            if ack.get("status") != "ACCEPTED":
                ack = self.ctx.adapter.fly_to(self.ctx.robot_id, self.lat, self.lon,
                                              self.ctx.alt_m, doctrine.AR_ATTACK_TRANSITION_SPEED_MPS,
                                              label=f"终端直飞-{self.target}", owner=self.ctx.skill_name)
                if ack.get("status") == "REJECTED":
                    return self.ctx.fail(self, f"终端航路未被接受：{ack.get('reason')}")
        if self.elapsed() > self.timeout_s:
            return self.ctx.fail(self, f"抵近 {self.target} 超时，剩余 {range_km:.2f} km")
        return Status.RUNNING


class GoToStandoffUnlessCleared(FlyTo):
    """Reach the standoff anchor, unless clearance already arrived: a cleared truck
    goes straight on to its strike instead of flying back to the anchor first."""

    def update(self) -> Status:
        if not self.aborted() and self.ctx.mission.strike_permitted():
            return self.ctx.done(self, "已获清场许可，无需前往待机位")
        return super().update()

# 前沿线巡逻保持：沿固定前沿线南北往返（两点循环，8km 切换半径），直至全部红方节点被摧毁；任务完成后仍保持该巡逻线直至返航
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
        ctx = self.ctx
        # 到达防区外待机位且尚未清场：记录独立的“就绪”时间锚点。指标用它量
        # “到达待机位→请求清场”，不能拿“雷达网清空”当起点（两者无先后规则）。
        if not ctx.mission.strike_permitted() and not ctx.mission.all_destroyed():
            if ctx.mission.should_request(f"clearance_ready:{ctx.robot_id}"):
                ctx.mission.log(
                    f"{ctx.robot_id}（{ctx.platform}）到达防区外待机位，弹药就绪",
                    sim_time=ctx.sim_time(), kind="request",
                    action="clearance_ready", robot=ctx.robot_id,
                )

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
                # 请求落黑板事件流水（kind=request，双钟）：MCP 消费方（批处理/指标采集）
                # 据此自动下达清场并量测"请求→清场→首打"时延，此前只走聊天通道。
                ctx.mission.log(
                    f"{ctx.robot_id}（{ctx.platform}）请求清场许可：弹药就绪，"
                    f"等待指挥官下达“清场”指令（存活红方节点 {len(alive)} 个）",
                    sim_time=ctx.sim_time(), kind="request", action="clearance_request",
                    robot=ctx.robot_id,
                )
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
        self.timeout_s = flight_wall_timeout(timeout_s)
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
                               label=f"抵近{self.target}", target=self.target, goal=(tlat, tlon),
                               owner=ctx.skill_name)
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
        if ctx.mission.is_recalled(ctx.robot_id):
            return ctx.fail(self, "指挥官已下达单机返航，禁止再次发射")
        if not ctx.mission.strike_permitted():
            return ctx.fail(self, "清场许可已撤回，取消发射")
        if not doctrine.target_allowed(ctx.kind, self.target):
            return ctx.fail(self, f"{self.target} 不属于本机型可打击的目标集合")
        if self.sent_wall is None:
            self.event_index = ctx.adapter.world().event_count()
            ack = ctx.adapter.call_script(ctx.robot_id, "AwFire", self.target)
            if ack.get("status") != "OK":
                return ctx.fail(self, f"发射指令未被仿真接受：{ack.get('status')} {ack.get('reason')}")
            self.sent_wall = time.time()
            return Status.RUNNING
        for event in ctx.adapter.world().events_since(self.event_index):
            if (event.get("kind") == "weapon_event" and event.get("event_type") == "FIRED"
                    and event.get("firing_platform_name") == ctx.platform
                    and event.get("target_platform_name") == self.target):
                # 开火登记进黑板：BDA 待判窗口以仿真时间为基准，态势页据此显示"打击中"。
                # 双钟真值（2026-12-14）：sim 取 FIRED 报文自带时刻，wall 取该报文到达时刻，
                # 不再用"看到它的这一刻"的广播钟（会晚一帧）。
                payload_sim = event.get("sim_time_s")
                ctx.mission.record_shot(
                    self.target, ctx.robot_id,
                    float(payload_sim) if payload_sim is not None else ctx.sim_time(),
                    wall=event.get("_received_wall"))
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
            if ctx.mission.is_recalled(ctx.robot_id):
                return ctx.fail(self, "指挥官已下达单机返航，取消撞击并退出作战任务")
            if ctx.position() is None:
                return ctx.fail(self, "平台已损失")
            world = ctx.adapter.world()
            if (ctx.mission.target_destroyed(self.target) or world.was_removed(self.target)
                    or world.was_killed(self.target)):
                return ctx.fail(self, f"{self.target} 已在撞击前被确认摧毁")
            if (ctx.mission.claims.get(self.target) != ctx.robot_id
                    and ctx.mission.paired.get(ctx.robot_id) == self.target):
                # 跟进机晋升（2026-12-08）：登记认领者已不在位（认领被释放，或认领者
                # 战损/消耗）时，跟到跟前的本机接管认领完成撞击；认领者健康在飞时仍
                # 让位（所有者优先生效，本机由 FlyToMarked 的"友机撞击在飞"提前退出）。
                owner = ctx.mission.claims.get(self.target)
                if owner is None or not ctx.adapter.alive(owner):
                    if ctx.mission.promote_follow_claim(self.target, ctx.robot_id):
                        ctx.say(f"{ctx.robot_id} 认领友机已不在位，跟进晋升接管 {self.target} 撞击。")
            if not ctx.mission.try_begin_arm_impact(self.target, ctx.robot_id,
                                                    sim_time=ctx.sim_time()):
                return ctx.fail(self, f"{self.target} 未通过雷达类型、ISR 标记或撞击所有权复核")
            ack = ctx.adapter.call_script(ctx.robot_id, "AwImpact", self.target)
            if ack.get("status") != "OK":
                ctx.mission.cancel_arm_impact(self.target, ctx.robot_id, sim_time=ctx.sim_time())
                return ctx.fail(self, f"撞击指令未被仿真接受：{ack.get('status')} {ack.get('reason')}")
            ctx.say(f"{ctx.robot_id}（AR-UAV/{ctx.platform}）抵近 {self.target}，执行反辐射撞击。")
            # The terminal action ends the first-wave occupancy immediately; the
            # generic skill executor need not finish before wave 2 is released.
            ctx.mission.finish_arm_assignment(ctx.robot_id)
            self.sent_wall = time.time()
            return Status.RUNNING
        if not ctx.adapter.alive(ctx.robot_id):
            return ctx.done(self, f"已对 {self.target} 完成撞击")
        if time.time() - self.sent_wall > 8.0:
            ctx.mission.cancel_arm_impact(self.target, ctx.robot_id, sim_time=ctx.sim_time())
            return ctx.fail(self, f"撞击未生效（{self.target} 可能已毁）")
        return Status.RUNNING


# ═══════════════════════════════ trees ═══════════════════════════════
def _mission_over(ctx: SeadContext) -> bool:
    return ctx.mission.all_destroyed()


def standoff_pattern(point, half_leg_km: float | None = None) -> list[tuple[float, float]]:
    """North/south station-keeping legs around the standoff anchor."""
    lat, lon = point[0], point[1]
    leg = doctrine.STANDOFF_LEG_KM if half_leg_km is None else half_leg_km
    return [
        doctrine.offset_km(lat, lon, leg, 0.0),
        doctrine.offset_km(lat, lon, -leg, 0.0),
    ]


def build_isr_patrol(ctx: SeadContext, points=None) -> Behaviour:
    """Patrol the fixed front line until every red node is destroyed (the post-mission
    holding pattern in runtime._post_mission_hold then keeps the ISR on the same line)."""
    return Sequence("侦察机前沿巡逻", memory=True, children=[
        PlatformAlive(ctx, "平台存活"),
        StationKeep(ctx, list(points or doctrine.ISR_PATROL), until=lambda: _mission_over(ctx),
                    name="前沿巡逻"),
    ])

class WaveStationKeep(SeadNode):
    """Shared east-west holding leg with fixed wingman offsets, until the group is released.

    放行语义（2026-12-09 预案式初始认领，指挥官确认门升级 (b) 案）：
    - 预案机（seed_preplan 登记）：自己的预案目标被 ISR 标记才脱离编队进入打击段；
      预案目标被友机摧毁 → 撤销预案转动态段；预案目标超时未标记且其他雷达已有标记
      → 撤销预案转动态认领/跟进（ROE 不变：未标记目标不可接近，回退只在传感链路
      已被证明工作时发生）。
    - 未预案机沿用集群门：任一存活雷达被标记即放行（动态认领/跟进路径不变）。
    """

    def __init__(self, ctx: SeadContext) -> None:
        super().__init__(ctx, "反辐射集群编队待命")
        self.cycler: LegCycler | None = None
        self.seed_timeout_s = flight_wall_timeout(doctrine.AR_SEED_MARK_TIMEOUT_SIM_S)

    def on_enter(self) -> None:
        ctx = self.ctx
        self.cycler = None
        if self._release_reason() is not None:
            return  # already releasable: skip straight to the strike segment
        self.cycler = LegCycler(ctx, doctrine.ar_wave_holding(ctx.robot_id), label=self.name)

    def _release_reason(self) -> str | None:
        """放行条件满足时返回放行文案（同时完成预案撤销等副作用），否则 None。"""
        ctx = self.ctx
        seed = ctx.mission.seed_target(ctx.robot_id)
        if seed is None:
            if ctx.mission.any_marked_radar():
                return "ISR 已标记存活雷达目标，集群脱离编队进入打击段"
            return None
        if ctx.mission.target_destroyed(seed):
            ctx.mission.seed_fallback(ctx.robot_id, sim_time=ctx.sim_time(),
                                      reason="seed_target_destroyed")
            return f"预案目标 {seed} 已被友机摧毁，转动态认领其余存活雷达目标"
        if ctx.mission.is_marked(seed):
            return f"预案目标 {seed} 已被 ISR 标记，本机脱离编队进入打击段"
        if (ctx.mission.any_other_marked_radar(seed)
                and self.entered_wall is not None
                and time.time() - self.entered_wall > self.seed_timeout_s):
            ctx.mission.seed_fallback(ctx.robot_id, sim_time=ctx.sim_time())
            return f"预案目标 {seed} 超时未标记（其他雷达已有标记），转动态认领/跟进"
        return None

    def update(self) -> Status:
        ctx = self.ctx
        if self.aborted():
            return Status.FAILURE
        if ctx.mission.all_destroyed():
            return ctx.done(self, "任务已完成，结束编队待命")
        release = self._release_reason()
        if release is not None:
            if ctx.position() is None:
                return ctx.fail(self, "平台已损失")
            ctx.speed_mps = doctrine.ROSTER[ctx.robot_id]["speed_mps"]
            return ctx.done(self, release)
        return self.cycler.step() if self.cycler is not None else Status.FAILURE


def build_aru_standby(ctx: SeadContext) -> Behaviour:
    """Assemble as one strike group, then hold a shared racetrack until group release."""
    point = doctrine.ar_standoff(ctx.robot_id)
    ctx.alt_m = float(point[2])
    ctx.speed_mps = doctrine.AR_FORMATION_MAX_SPEED_MPS
    return Sequence("反辐射集群进入集结点", memory=True, children=[
        PlatformAlive(ctx, "平台存活"),
        FlyTo(ctx, point[0], point[1], alt_m=point[2], arrive_km=doctrine.ARRIVE_RADIUS_KM,
              timeout_s=1200.0, label="集群编队集结"),
        WaveStationKeep(ctx),
    ])


def build_arm_strike(ctx: SeadContext, target: str) -> Behaviour:
    """Legacy function name; executes an ISR-marked AR-UAV radar-carrier impact."""
    strike = Sequence("AR-UAV反辐射雷达目标撞击", memory=True, children=[
        PlatformAlive(ctx, "平台存活"),
        TargetAlive(ctx, target),
        TargetMarked(ctx, target),
        ClaimArTarget(ctx, target),
        FlyToMarked(ctx, target),
        TargetAlive(ctx, target, name=f"{target}抵近后仍存活"),
        Impact(ctx, target),
    ])
    return Selector("AR-UAV撞击或友机已摧毁", memory=True, children=[
        strike,
        TargetDestroyed(ctx, target, name=f"{target}摧毁确认（兜底）"),
    ])


def build_striker_hold(ctx: SeadContext, point) -> Behaviour:
    lat, lon, alt = point
    ctx.alt_m = float(alt)
    return Sequence("重型战斗机防区外就位", memory=True, children=[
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
    return Sequence("重型战斗机待机-等待清场", memory=True, children=[
        PlatformAlive(ctx, "平台存活"),
        GoToStandoffUnlessCleared(ctx, lat, lon, alt_m=alt, arrive_km=doctrine.ARRIVE_RADIUS_KM,
                                  timeout_s=1200.0, label="防区外待机位"),
        HoldForClearance(ctx, standoff_pattern(point)),
    ])


def build_striker_strike(ctx: SeadContext, target: str) -> Behaviour:
    strike = Sequence(f"重型战斗机打击-{target}", memory=True, children=[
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
    return Selector(f"重型战斗机打击-{target}", memory=True, children=[
        strike,
        TargetDestroyed(ctx, target, name=f"{target}摧毁确认（兜底）"),
    ])


def run_tree(root: Behaviour, ctx: SeadContext, *, wall_timeout_s: float | None = None) -> bool:
    """Tick one tree to completion. Returns True on SUCCESS, False on FAILURE/abort/timeout."""
    tree = py_trees.trees.BehaviourTree(root)
    deadline = None if wall_timeout_s is None else wall_clock() + wall_timeout_s
    try:
        while True:
            tree.tick()
            if root.status != Status.RUNNING:
                break
            if deadline is not None and wall_clock() > deadline:
                ctx.message = f"开发调试窗口到期：本技能墙钟执行超过 {wall_timeout_s:.0f} 秒；不是失控判定"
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
        # Do not leave a rejected/timed-out route renewing after its skill failed.
        # A successful hand-off (e.g. the next skill or post-mission hold) owns the lease.
        if root.status != Status.SUCCESS:
            release = getattr(ctx.adapter, "release", None)
            if callable(release):
                try:
                    release(ctx.robot_id)
                except Exception:
                    pass
    if root.status == Status.SUCCESS:
        return True
    if not ctx.message:
        ctx.message = f"行为树失败（终止节点：{getattr(root.tip(), 'name', root.name)}）"
    return False
