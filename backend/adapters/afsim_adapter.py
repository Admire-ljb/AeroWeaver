"""afsim_adapter.py
AFSIM 适配器 —— 把 AeroWeaver 的“技能”接到 AFSIM 的 P6DOF 固定翼无人机上。

    技能(Skill) ──调用──→ AfsimSeadAdapter ──UDP/JSON──→ aei_state_bridge ──XIO──→ aei_p6dof_control.dll ──→ P6DOF

职责边界（与 Afsim_AEI 的 A3 分层相同）：
    - 适配器只做“语义指令 + 租约 + 状态回传”，不替技能做战术决策；
    - 飞行指令是导航级的（航路点 / 高度 / 速度），自动驾驶仪内环在 AFSIM 里；
    - 每条飞行指令带租约，由后台线程持续续租；租约失效时 AFSIM 自动回到
      场景自带的默认待机航线（安全兜底，等价于失去指挥即返航待机）；
    - 打击 / 撞击等动作通过脚本通道调用场景里的 Aw* 方法，由仿真事件队列执行，
      结果以 AFSIM 的权威事件（WEAPON_FIRED / 平台消失）为准；
    - 航路是否真的生效由看门狗按飞机自身的运动判定：P6DOF 在其场景航线开始转弯的
      前后一小段时间里会无视新下的临时航线，而且此后一直无视，桥和插件却照样回
      ACCEPTED / 已应用。唯一可靠的恢复办法是先释放航路、再重新下发。

显示坐标系：WorldModel 的 1 个单位 = 1 km，原点在红方节点簇中心（见 sead/doctrine.py）。
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from adapters.aei_bridge import AeiBridgeClient
from adapters.afsim_recorder import AfsimRecorder
from adapters.sim_adapter import ActionResult, GPSPosition, Position, SimAdapter, VehicleState
from sead import doctrine
from sead.mission import SeadMission

logger = logging.getLogger(__name__)

RENEW_INTERVAL_S = 0.5          # wall-clock lease renewal period (lease is 8 s of sim time)

# Route-effectiveness watchdog (simulation seconds unless noted).
# "Progress" is measured from the last confirmed checkpoint, never from a sliding minimum:
# at a 1 s tick an aircraft closing at 0.15 km per tick would otherwise never look better
# than its own running best and every healthy route would be judged stale.
WATCH_GRACE_SIM_S = 15.0        # the first moments after a command prove nothing
WATCH_STALL_SIM_S = 50.0        # no genuine progress for this long => the route is not being flown
WATCH_RANGE_STEP_KM = 1.0       # progress = 1 km closer than at the last checkpoint ...
WATCH_BEARING_STEP_DEG = 10.0   # ... or the bearing error shrank by this much (covers wide turns)
WATCH_GOAL_MERGE_KM = 3.0       # a new waypoint this close to the old goal continues the same watch
WATCH_MAX_RECOVERIES = 2        # release + re-command attempts before the aircraft is called uncontrollable
RECOVER_SETTLE_SIM_S = 5.0      # the scenario route must be resumed this long before the re-command
RECOVER_SETTLE_WALL_MAX_S = 10.0
RENEW_MAX_REJECTIONS = 3        # finite, reported lease failures; never a motion verdict

# Bridge safety floor (FlightCommandStateMachine: rangeM < safety_min_waypoint_range_m=1000
# ⇒ REJECTED waypoint_range_outside_safety_envelope). Once the aircraft is essentially on the
# commanded point, re-renewing that same near waypoint is pointless and is exactly what the
# bridge refuses — observed on the strike fighters the moment they reached the standoff anchor
# (range 0.0~0.1 km), which then dropped the lease, failed the behaviour tree and triggered a
# useless LLM replan. Skip the renewal while inside this radius; the behaviour tree advances to
# the next leg (a fresh, far-enough command) on its own. Lease + watchdog stay alive meanwhile.
RENEW_SKIP_WITHIN_KM = 1.0

# Loss detection for the operator's display (wall-clock seconds).
FIRST_FRAMES = 20               # a roster platform missing once the bridge has published this many frames is gone
LOSS_CONFIRM_S = 2.0            # ... and it stays missing for this long while others are still published


class AfsimSeadAdapter(SimAdapter):
    name = "afsim"
    description = "AFSIM DEAD cluster via aei_state_bridge (ISR + AR-UAV + heavy fighters, lease-based external control)"
    supported_vehicles = ["fixedwing"]

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._robot_context = threading.local()
        self._active_robot = doctrine.ROBOT_IDS[0]
        self._connected = False
        self.mission = SeadMission()
        # operator-facing channel, installed by the server (keeps this module free of server imports)
        self.notify = None
        state_port = int(os.getenv("AEI_BRIDGE_STATE_PORT", "19001"))
        command_port = int(os.getenv("AEI_BRIDGE_COMMAND_PORT", "19002"))
        bridge_host = os.getenv("AEI_BRIDGE_HOST", "127.0.0.1")
        default_record_root = Path(__file__).resolve().parents[2] / "results" / "afsim_runs"
        self._recorder = AfsimRecorder(
            os.getenv("AEROWEAVER_AFSIM_RECORD_DIR", str(default_record_root)),
            source={"host": bridge_host, "state_port": state_port, "command_port": command_port},
        )
        self._bridge = AeiBridgeClient(
            state_port=state_port,
            command_port=command_port,
            host=bridge_host,
            on_event=self._recorder.enqueue,
        )
        self._leases: dict[str, dict] = {}
        self._lease_stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._last_positions: dict[str, dict] = {}
        self._sensor_armed = False
        self._last_seen_sim_time: float | None = None   # 检测仿真实例重启（sim_time 回退）
        # Platforms whose routes stayed ineffective after every recovery attempt.
        self._unresponsive: set[str] = set()
        self._route_errors: dict[str, dict] = {}
        self._absent_since: dict[str, float] = {}   # platform -> first time it was missing from the frames
        self._lost: set[str] = set()                # platforms confirmed gone from the simulation
        # The bridge requires a strictly increasing seq per (platform, session) stream,
        # across NEW commands as well as renewals — never restart at 1.
        self._flight_seq: dict[str, int] = {}
        # 任务控制锁：_start_mission 置位后，任务前待命驻留（idle_hold）的航路指令
        # 一律拒收、现存待命租约立即丢弃——待命驻留与任务树争夺同一架飞机的控制权
        # 是 2026-12-06 UAV_6 "慢半拍/自己飞偏" 事故的根因，这里从控制层根除。
        self._mission_control = False
        # ISR 标记拒收去重键（每个 节点×拒因 只打一条诊断日志）。
        self._mark_reject_seen: set = set()

    # ═══════════════════════════════ lifecycle ═══════════════════════════════
    def connect(self, connection_str: str = "", timeout: float = 15.0) -> bool:
        if self._connected:
            return True
        try:
            self._recorder.start()
            self._bridge.start()
        except OSError as exc:
            self._bridge.stop()
            self._recorder.close()
            logger.error("AfsimSeadAdapter: cannot bind bridge ports: %s", exc)
            return False
        self._connected = True
        self._lease_stop.clear()
        for target, name in ((self._lease_loop, "afsim-lease"), (self._watch_loop, "afsim-watch")):
            thread = threading.Thread(target=target, daemon=True, name=name)
            thread.start()
            self._threads.append(thread)
        logger.info("AfsimSeadAdapter connected: waiting for aei_state_bridge state on UDP %s",
                    self._bridge.state_port)
        return True

    def disconnect(self) -> None:
        self._lease_stop.set()
        for thread in self._threads:
            thread.join(timeout=1.5)
        self._threads.clear()
        self._bridge.stop()
        self._recorder.close()
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected
    # 仿真存活检查：桥是否有 AFSIM 状态流（仿真是否在运行）；技能执行与监督循环的前置检查
    def sim_alive(self) -> bool:
        """True while the AFSIM bridge is publishing simulation frames."""
        return self._bridge.state.sim_alive(4.0)

    def sim_status(self) -> dict:
        """End-of-run flag + last simulation time for the UI (world_state.sim)."""
        state = self._bridge.state
        return {
            "ended": state.sim_ended(5.0),
            "sim_time_s": round(float(state.sim_time_s or 0.0), 1),
            "sim_rate": round(float(state.sim_rate if state.sim_rate is not None else 1.0), 2),
        }

    def set_recording_mission(self, mission_id: str) -> None:
        """把 AeroWeaver 的 mission_id 写进本段录制 manifest（指标按 ID 对齐）。"""
        self._recorder.set_mission(mission_id)

    def sequence_snapshot(self) -> dict[str, dict]:
        """Capture highest issued flight & bridge command sequences for safe reconnect."""
        with self._lock:
            flight = dict(self._flight_seq)
        return {
            "flight": flight,
            "bridge": self._bridge.sequence_snapshot(),
        }

    def restore_sequences(self, snapshot: dict | None) -> None:
        """Restore sequence floors onto a newly created adapter so seq stays monotonic."""
        if not isinstance(snapshot, dict):
            return
        flight = snapshot.get("flight")
        if isinstance(flight, dict):
            with self._lock:
                for platform, value in flight.items():
                    try:
                        seq = int(value)
                    except (TypeError, ValueError):
                        continue
                    if seq > self._flight_seq.get(platform, 0):
                        self._flight_seq[platform] = seq
        bridge = snapshot.get("bridge")
        if isinstance(bridge, dict):
            self._bridge.restore_sequences(bridge)

    # ═══════════════════════════════ robot binding ═══════════════════════════════
    def set_active_robot(self, robot_id: str) -> None:
        owner = getattr(self._robot_context, "robot_id", None)
        if owner is not None:
            return
        with self._lock:
            self._active_robot = str(robot_id or doctrine.ROBOT_IDS[0])

    def get_active_robot(self) -> str:
        return getattr(self._robot_context, "robot_id", self._active_robot)

    @contextmanager
    def bind_robot(self, robot_id: str):
        previous = getattr(self._robot_context, "robot_id", None)
        self._robot_context.robot_id = str(robot_id)
        try:
            yield self
        finally:
            if previous is None:
                del self._robot_context.robot_id
            else:
                self._robot_context.robot_id = previous

    # ═══════════════════════════════ telemetry ═══════════════════════════════
    @staticmethod
    def _entity_position(entity: dict | None, fallback: dict | None) -> list[float]:
        source = entity or fallback
        if not source:
            return [0.0, 0.0, 0.0]
        return doctrine.to_display(source["lat_deg"], source["lon_deg"], source["alt_m"])

    def get_robot_snapshot(self) -> dict:
        """Fleet telemetry in WorldModel units: one entry per roster aircraft.

        ``role`` is fixed by the scenario roster.  ``alive`` turns False once AFSIM has
        stopped publishing a platform for ``LOSS_CONFIRM_S`` while other platforms are
        still published (shot down, or a decoy drone that completed its strike).  It
        stays True before the first frames and after the end of a simulation, when
        AFSIM removes every platform at once — that is not a loss.
        """
        state = self._bridge.state
        now = time.monotonic()
        frames_flowing = state.sim_alive(2.0)
        published = sum(1 for name in doctrine.MAPPED_PLATFORMS if state.entity(name) is not None)
        snapshot = {}
        with self._lock:
            leases = {name: dict(lease) for name, lease in self._leases.items()}
        for robot_id in doctrine.ROBOT_IDS:
            spec = doctrine.ROSTER[robot_id]
            platform = spec["platform"]
            entity = state.entity(platform)
            present = entity is not None
            if present:
                with self._lock:
                    self._last_positions[platform] = entity
                    self._absent_since.pop(platform, None)
                    self._lost.discard(platform)
            with self._lock:
                last = self._last_positions.get(platform)
                seen_before = last is not None
                if not present and platform not in self._lost and (seen_before or state.frames >= FIRST_FRAMES):
                    since = self._absent_since.setdefault(platform, now)
                    if frames_flowing and published > 0 and now - since >= LOSS_CONFIRM_S:
                        self._lost.add(platform)
                alive = platform not in self._lost
            if last is None:
                # Not on the bridge yet: the scenario spawn, so the console can show the fleet.
                lat, lon, alt = doctrine.SPAWN[robot_id]
                last = {"lat_deg": lat, "lon_deg": lon, "alt_m": alt, "heading_deg": 0.0,
                        "velocity_ned_mps": [0.0, 0.0, 0.0]}
            vn, ve, vd = (last.get("velocity_ned_mps") or [0.0, 0.0, 0.0])
            speed = math.sqrt(vn * vn + ve * ve + vd * vd)
            lease = leases.get(platform) or {}
            snapshot[robot_id] = {
                "platform": platform,
                "role": spec["kind"],
                "position": self._entity_position(entity, last),
                "velocity": [round(vn / 1000.0, 4), round(ve / 1000.0, 4), round(vd / 1000.0, 4)],
                "heading_deg": float(last.get("heading_deg") or 0.0),
                "speed_mps": round(speed, 1),
                "altitude_m": round(float(last.get("alt_m") or 0.0), 1),
                "lat_deg": round(float(last.get("lat_deg") or 0.0), 4),
                "lon_deg": round(float(last.get("lon_deg") or 0.0), 4),
                "battery": 1.0,
                "armed": present,
                "in_air": present,
                "alive": alive,
                "moving": present,
                "motion_mode": lease.get("label", "scenario_hold"),
                "target": lease.get("target_display"),
                "command_status": lease.get("last_ack", {}).get("status", ""),
            }
        return snapshot

    def _active_entity(self) -> dict | None:
        platform = self.platform_of(self.get_active_robot())
        return self._bridge.state.entity(platform)

    def get_state(self) -> VehicleState:
        robot_id = self.get_active_robot()
        telemetry = self.get_robot_snapshot().get(robot_id, {})
        position = telemetry.get("position", [0.0, 0.0, 0.0])
        return VehicleState(
            armed=bool(telemetry.get("armed", False)),
            in_air=bool(telemetry.get("in_air", False)),
            mode=str(telemetry.get("motion_mode", "scenario_hold")),
            position_ned=Position(position[0], position[1], position[2]),
            position_gps=None,
            battery_voltage=12.6,
            battery_percent=100.0,
            heading_deg=float(telemetry.get("heading_deg", 0.0)),
            velocity=list(telemetry.get("velocity", [0.0, 0.0, 0.0])),
        )

    def get_position(self) -> Position:
        telemetry = self.get_robot_snapshot().get(self.get_active_robot(), {})
        north, east, down = telemetry.get("position", [0.0, 0.0, 0.0])
        return Position(float(north), float(east), float(down))

    def get_gps(self) -> GPSPosition:
        lat, lon, alt = doctrine.from_display(self.get_position().to_list())
        return GPSPosition(lat, lon, alt)

    def get_battery(self) -> tuple:
        return (12.6, 1.0)

    def is_armed(self) -> bool:
        return bool(self.get_robot_snapshot().get(self.get_active_robot(), {}).get("armed", False))

    def is_in_air(self) -> bool:
        return bool(self.get_robot_snapshot().get(self.get_active_robot(), {}).get("in_air", False))

    # ═══════════════════════════════ SimAdapter flight API ═══════════════════════════════
    # AFSIM owns take-off / landing; these map the generic contract onto leases.
    def arm(self) -> ActionResult:
        return ActionResult(True, "AFSIM 平台始终处于受控状态")

    def disarm(self) -> ActionResult:
        return ActionResult(True, "AFSIM 平台无解锁概念")

    def takeoff(self, altitude: float = 5.0) -> ActionResult:
        return ActionResult(True, "平台已在空中（场景初始状态）")

    def land(self) -> ActionResult:
        return ActionResult(False, "固定翼 SEAD 场景不支持降落")

    def fly_to_ned(self, north: float, east: float, down: float, speed: float = 2.0) -> ActionResult:
        lat, lon, alt = doctrine.from_display([north, east, down])
        return self.fly_to(lat, lon, alt, max(float(speed), 150.0), label="fly_to")

    def hover(self, duration: float = 5.0) -> ActionResult:
        # Fixed-wing aircraft cannot hover: hold the current leg for the requested time.
        deadline = time.monotonic() + float(duration)
        while time.monotonic() < deadline and not self.mission.cancelled():
            time.sleep(0.2)
        return ActionResult(True, "保持当前航路")

    def return_to_launch(self) -> ActionResult:
        self.release()
        return ActionResult(True, "已释放外部航路，恢复场景默认待机航线")

    def fly_to_gps(self, lat: float, lon: float, alt: float, speed: float = 2.0) -> ActionResult:
        return self.fly_to(lat, lon, alt, max(float(speed), 150.0), label="fly_to")

    def reset_robot_pose(self, robot_id: str, position: list, *, in_air: bool = True) -> ActionResult:
        # AFSIM owns the initial scene; the commander's initialization list is ignored.
        robot_id = str(robot_id)
        telemetry = self.get_robot_snapshot().get(robot_id, {})
        return ActionResult(True, "AFSIM 场景位姿由仿真负责", {"position": telemetry.get("position")})

    def set_operating_bounds(self, bounds: dict, robot_ids=None) -> dict:
        return dict(bounds or {})

    def clear_operating_bounds(self) -> None:
        return None

    # ═══════════════════════════════ SEAD control API ═══════════════════════════════
    @staticmethod
    def platform_of(robot_id: str) -> str:
        spec = doctrine.ROSTER.get(str(robot_id))
        if spec is None:
            raise KeyError(f"unknown SEAD robot {robot_id}")
        return spec["platform"]

    def world(self):
        return self._bridge.state

    # 位置与存活查询：平台实时位置（经纬度 / 航向）、是否存活（被击落、完成撞击均为不存活）、距指定点距离、全队快照（含运动模式 / 在线状态）
    def position_of(self, robot_id: str) -> dict | None:
        """Live geodetic fix of one robot's platform (None when the platform is gone)."""
        return self._bridge.state.entity(self.platform_of(robot_id))

    def alive(self, robot_id: str) -> bool:
        # 被武器事件击毁的平台可能以残骸形式重新出现在状态流里（entities 重新收录），
        # is_present 会随之翻真——必须同时排除 KILLED 记录，否则树/驻留循环会向残骸下指令。
        platform = self.platform_of(robot_id)
        return (self._bridge.state.is_present(platform)
                and not self._bridge.state.was_killed(platform))

    @property
    def mission_control_active(self) -> bool:
        return self._mission_control

    def begin_mission_control(self) -> None:
        """任务启动瞬间调用：控制权整体移交任务行为树。

        - 丢弃全部 idle_hold 租约：后台续租泵停止重发待命航点（事故中待命点以
          15-30 sim-s 的节奏持续重发，把执行任务的飞机反复拽回待命柱）。
        - 置位任务控制锁：此后 fly_to/fly_to_marked 拒收 idle_hold 来源的指令。
        不发送 RELEASE_ROUTE：飞机保持当前临时航路，数秒内由任务树接管。"""
        with self._lock:
            self._mission_control = True
            dropped = [p for p, lease in self._leases.items() if lease.get("owner") == "idle_hold"]
            for platform in dropped:
                self._leases.pop(platform, None)
        if dropped:
            logger.info("[afsim] mission control: dropped %d idle_hold lease(s): %s",
                        len(dropped), ",".join(dropped))

    def range_km(self, robot_id: str, lat: float, lon: float) -> float | None:
        entity = self.position_of(robot_id)
        if entity is None:
            return None
        return doctrine.distance_km(entity["lat_deg"], entity["lon_deg"], lat, lon)
    # 失控判定：判定"航路多次未生效、飞机不受控"，中止无效等待；树结束时停止监视，防止把继续飞行误判为失效
    def unresponsive(self, robot_id: str) -> bool:
        """True only after the motion watchdog exhausts real recovery attempts."""
        return self.platform_of(robot_id) in self._unresponsive

    def route_error(self, robot_id: str) -> str:
        """The most recent command/lease error, without calling it a motion failure."""
        return str(self._route_errors.get(self.platform_of(robot_id), {}).get("message") or "")

    def clear_unresponsive(self) -> None:
        """A new mission: give every aircraft a clean verdict record."""
        with self._lock:
            self._unresponsive.clear()
            self._route_errors.clear()
# 全机基础工具：
    # 飞往航点：下发单个航路点（含标签 / 目标 / 终点参数）。同一航段只下发一次，租约由后台自动续期；安全层可拒收（REJECTED，带原因）；看门狗判定航路是否真的生效
    def fly_to(self, robot_id: str, lat: float, lon: float, alt_m: float, speed_mps: float,
               *, label: str = "waypoint", target: str = "", goal=None,
               owner: str = "mission") -> dict:
        """Command one robot to a waypoint (lat/lon deg, altitude m, speed m/s).

        ``goal`` is the point the aircraft must close on when it differs from the
        commanded waypoint (the firing point tracked while closing on ``target``).
        ``owner`` tags the lease with its controller (behavior-tree skill name); a
        pre-mission idle-hold request is refused outright once the mission owns
        control.  Returns the bridge acknowledgement — which says nothing about
        whether the route is being flown; the watchdog judges that.  The lease is
        renewed in the background until replaced or released.
        """
        if owner == "idle_hold" and self._mission_control:
            return {"status": "REJECTED", "reason": "mission_in_progress"}
        platform = self.platform_of(robot_id)
        spec = doctrine.ROSTER[robot_id]
        # Stay inside the bridge/plugin safety envelope (alt 1000-15000 m, speed 120-350 m/s).
        alt_m = min(max(float(alt_m), 1000.0), 15000.0)
        speed_mps = min(max(float(speed_mps), 120.0), 350.0)
        lat, lon = float(lat), float(lon)
        params = {
            "lat_rad": math.radians(lat),
            "lon_rad": math.radians(lon),
            "alt_m": alt_m,
            "speed_mps": speed_mps,
        }
        return self._set_lease(platform, "WAYPOINT", params, label=label, target=target,
                               target_display=doctrine.to_display(lat, lon, alt_m), spec=spec,
                               watch_goal=goal or (lat, lon), owner=owner)

    def fly_to_marked(self, robot_id: str, target: str, *, speed_mps: float | None = None,
                      owner: str = "mission") -> dict:
        """One fixed lead-in-to-target route, using only the current ISR mark."""
        if owner == "idle_hold" and self._mission_control:
            return {"status": "REJECTED", "reason": "mission_in_progress"}
        marked = self.mission.marked_position(target)
        position = self.position_of(robot_id)
        if marked is None or position is None:
            return {"status": "REJECTED", "reason": "missing_isr_mark_or_platform"}
        range_km = doctrine.distance_km(position["lat_deg"], position["lon_deg"], *marked)
        if range_km <= doctrine.ARM_IMPACT_RANGE_KM:
            return {"status": "ACCEPTED", "reason": "terminal_range_reached"}
        north, east = doctrine.to_km_offsets(position["lat_deg"], position["lon_deg"], *marked)
        lead = min(2.0, range_km * 0.4)
        lead_lat, lead_lon = doctrine.offset_km(position["lat_deg"], position["lon_deg"],
                                               north * lead / range_km, east * lead / range_km)
        spec = doctrine.ROSTER[robot_id]
        alt_m, speed_mps = spec["alt_m"], spec["speed_mps"] if speed_mps is None else speed_mps
        waypoints = []
        for waypoint_id, lat, lon in (("lead", lead_lat, lead_lon), ("target", *marked)):
            waypoints.append({"waypoint_id": waypoint_id, "lat_rad": math.radians(lat),
                              "lon_rad": math.radians(lon), "alt_m": alt_m, "speed_mps": speed_mps})
        params = {"plan_id": f"aru_{target.lower()}", "active_waypoint_index": 0,
                  "waypoints": waypoints}
        return self._set_lease(self.platform_of(robot_id), "ROUTE_PLAN", params,
                               label=f"AR-UAV终端引导-{target}", target=target,
                               target_display=doctrine.to_display(*marked, alt_m), spec=spec,
                               watch_goal=marked, owner=owner)

    def _next_flight_seq(self, platform: str) -> int:
        with self._lock:
            self._flight_seq[platform] = self._flight_seq.get(platform, 0) + 1
            return self._flight_seq[platform]

    def _set_lease(self, platform: str, mode: str, params: dict, *, label: str, target: str = "",
                   target_display=None, spec: dict | None = None, watch_goal=None,
                   owner: str = "mission") -> dict:
        with self._lock:
            previous = self._leases.get(platform)
            lease = {
                "mode": mode,
                "params": params,
                "owner": owner,
                "id": str(uuid.uuid4()),
                "seq": self._next_flight_seq(platform),
                "label": label,
                "target": target,
                "target_display": target_display,
                "last_ack": {},
                "rejects": 0,
                "set_wall": time.time(),
                # Every waypoint is judged by the aircraft's own motion.
                "watch": (self._new_watch(platform, watch_goal, previous)
                          if mode in ("WAYPOINT", "ROUTE_PLAN") and watch_goal else None),
            }
        # Do not answer for a platform AFSIM no longer has.
        if not self._bridge.state.is_present(platform):
            lease["last_ack"] = {"status": "REJECTED", "reason": "platform_not_present"}
        else:
            lease["last_ack"] = self._bridge.send_flight(platform, mode, params, command_id=lease["id"],
                                                         seq=lease["seq"], timeout=1.0)
        with self._lock:
            self._route_errors.pop(platform, None)
            self._leases[platform] = lease
        ack = lease["last_ack"]
        if ack.get("status") != "ACCEPTED":
            logger.warning("[afsim] %s %s rejected: %s", platform, mode, ack.get("reason"))
            self._drop_route(platform, lease, ack, phase="initial",
                             action="初始指令未被接受，未建立本地租约", release=False)
        else:
            # 正常确认是高频技术报文（巡逻每到端点重飞都会有一条）：只进日志，不进指挥通信。
            self._report_route(platform, lease, ack, phase="initial",
                               action="航路已接受，后台按相同参数续租", chat=False)
        return dict(ack)

    def _route_diagnostic(self, platform: str, lease: dict, ack: dict, *,
                          phase: str, action: str) -> dict:
        """Keep the values needed to diagnose a route decision in text and metadata."""
        entity = self._bridge.state.entity(platform) or {}
        params = lease.get("params") or {}
        velocity = entity.get("velocity_ned_mps") or [0.0, 0.0, 0.0]
        current_speed = math.sqrt(sum(float(value) ** 2 for value in velocity[:3]))
        current_alt = entity.get("alt_m")
        target_alt = params.get("alt_m")
        target_speed = params.get("speed_mps")
        alt_delta = abs(float(target_alt) - float(current_alt)) if target_alt is not None and current_alt is not None else None
        speed_delta = abs(float(target_speed) - current_speed) if target_speed is not None else None
        status = str(ack.get("status") or "TIMEOUT")
        verdict = "route_ack_timeout" if status in ("TIMEOUT", "NO_ACK") else "route_rejected"
        robot_id = doctrine.PLATFORM_TO_ROBOT.get(platform, platform)
        fields = [
            f"阶段={phase}", f"状态={status}", f"原因={ack.get('reason') or 'no_ack'}",
            f"仿真T={self._sim_time():.1f}s" if self._sim_time() is not None else "仿真T=未知",
            f"命令ID={ack.get('command_id') or lease.get('id')}",
            f"序号={ack.get('seq') or lease.get('seq')}",
        ]
        details = {
            "intent": "sead_route_diagnostic", "verdict": verdict,
            "phase": phase, "action": action, "platform": platform,
            "command_id": ack.get("command_id") or lease.get("id"),
            "command_seq": ack.get("seq") or lease.get("seq"),
            "status": status, "reason": ack.get("reason") or "no_ack",
            "sim_time_s": self._sim_time(), "current_altitude_m": current_alt,
            "target_altitude_m": target_alt, "altitude_delta_m": alt_delta,
            "current_speed_mps": current_speed, "target_speed_mps": target_speed,
            "speed_delta_mps": speed_delta,
        }
        for key, label, value, unit in (
            ("current_altitude_m", "当前高度", current_alt, "m"),
            ("target_altitude_m", "目标高度", target_alt, "m"),
            ("altitude_delta_m", "高度差", alt_delta, "m"),
            ("current_speed_mps", "当前速度", current_speed, "m/s"),
            ("target_speed_mps", "目标速度", target_speed, "m/s"),
            ("speed_delta_mps", "速度差", speed_delta, "m/s"),
        ):
            if value is not None:
                fields.append(f"{label}={float(value):.1f}{unit}")
        if "altitude_delta" in details["reason"]:
            fields.append("高度差上限=4000.0m")
            details["altitude_delta_limit_m"] = 4000.0
        elif "speed_delta" in details["reason"]:
            fields.append("速度差上限=120.0m/s")
            details["speed_delta_limit_mps"] = 120.0
        fields.append(f"处理={action}")
        details["message"] = f"{robot_id}（{platform}）航路指令：" + "，".join(fields) + "。"
        return details

    def _report_route(self, platform: str, lease: dict, ack: dict, *,
                      phase: str, action: str, kind: str = "info",
                      terminal: bool = False, chat: bool = True,
                      brief: str | None = None) -> dict:
        """聊天侧只显示 brief（精简文案），日志保留全字段诊断（details['message']）。"""
        details = self._route_diagnostic(platform, lease, ack, phase=phase, action=action)
        if terminal:
            details["intent"] = "sead_route_error"
            self._route_errors[platform] = details
        robot_id = doctrine.PLATFORM_TO_ROBOT.get(platform, platform)
        self.say(robot_id, brief or details["message"], kind, details=details,
                 chat=chat, log_text=details["message"])
        return details

    def _drop_route(self, platform: str, lease: dict, ack: dict, *,
                    phase: str, action: str, release: bool) -> None:
        """A failed command owns no live lease; it is not evidence of a stuck aircraft."""
        robot_id = doctrine.PLATFORM_TO_ROBOT.get(platform, platform)
        status = str(ack.get("status") or "TIMEOUT")
        reason = str(ack.get("reason") or "no_ack")
        closing = (
            self._lease_stop.is_set()
            or not self._connected
            or self.mission.cancelled()
        )
        if closing and reason == "bridge client not started":
            logger.debug(
                "%s route drop ignored during shutdown/cancel (phase=%s, reason=%s)",
                robot_id, phase, reason,
            )
        else:
            brief = (f"{robot_id} 初始航路指令未被接受（{status}/{reason}），未建立航路。"
                     if phase == "initial"
                     else f"{robot_id} 恢复重发未被接受（{status}/{reason}），已停止该航路（不判定为运动失控）。")
            self._report_route(platform, lease, ack, phase=phase, action=action,
                               kind="error", terminal=True, brief=brief)
        with self._lock:
            lease["watch"] = None
            lease["rejects"] = 0
            if self._leases.get(platform) is lease:
                del self._leases[platform]
        if release and self._bridge.state.is_present(platform):
            self._bridge.send_flight(platform, "RELEASE_ROUTE", {}, command_id=str(uuid.uuid4()),
                                     seq=self._next_flight_seq(platform), timeout=0.8)

    # ---- route-effectiveness watchdog ---------------------------------------------
    def _sim_time(self) -> float | None:
        value = self._bridge.state.sim_time_s
        return None if value is None else float(value)

    @staticmethod
    def _bearing_error(entity: dict, goal) -> float:
        return doctrine.angle_diff_deg(
            doctrine.bearing_deg(entity["lat_deg"], entity["lon_deg"], goal[0], goal[1]),
            float(entity.get("heading_deg") or 0.0))

    def _new_watch(self, platform: str, goal, previous: dict | None) -> dict:
        """Fresh verdict state for one destination, or a continuation when the destination
        barely moved (the firing point is re-aimed every few seconds while closing)."""
        goal = (float(goal[0]), float(goal[1]))
        sim = self._sim_time()
        entity = self._bridge.state.entity(platform)
        watch = {
            "goal": goal,
            "since_sim": sim,            # simulation time the destination was first commanded
            "last_progress_sim": sim,    # simulation time of the last confirmed progress
            "ref_range_km": None,        # range at the last checkpoint (command time, or last progress)
            "ref_off_deg": None,         # bearing error at the last checkpoint
            "recoveries": 0,
            "stage": "watch",            # watch | settling (released, re-command pending)
            "settle_sim": None,
            "settle_wall": 0.0,
        }
        if entity is not None:
            watch["ref_range_km"] = doctrine.distance_km(entity["lat_deg"], entity["lon_deg"], *goal)
            watch["ref_off_deg"] = self._bearing_error(entity, goal)
        old = (previous or {}).get("watch")
        if old and doctrine.distance_km(old["goal"][0], old["goal"][1], *goal) <= WATCH_GOAL_MERGE_KM:
            for key in ("since_sim", "last_progress_sim", "recoveries"):
                watch[key] = old[key]
        return watch

    def _watch_tick(self, platform: str) -> None:
        """Judge one lease by the aircraft's motion (runs in the lease-loop thread)."""
        with self._lock:
            lease = self._leases.get(platform)
            watch = lease.get("watch") if lease else None
            if watch is None:
                return
            entity = self._bridge.state.entity(platform)
            sim = self._sim_time()
            if watch["stage"] == "settling":
                settled = (
                    sim is not None and watch["settle_sim"] is not None
                    and sim - watch["settle_sim"] >= RECOVER_SETTLE_SIM_S
                ) or time.time() - watch["settle_wall"] >= RECOVER_SETTLE_WALL_MAX_S
                if settled:
                    self._reissue(platform, lease)
                return
            if entity is None or sim is None:
                if entity is None:
                    # The AFSIM platform is gone; stop its background lease silently.
                    self._leases.pop(platform, None)
                return
            since_sim = watch.get("since_sim")
            last_progress_sim = watch.get("last_progress_sim")
            if since_sim is None or last_progress_sim is None:
                return
            if sim - since_sim < WATCH_GRACE_SIM_S:
                return
            goal = watch["goal"]
            range_km = doctrine.distance_km(entity["lat_deg"], entity["lon_deg"], *goal)
            off_deg = self._bearing_error(entity, goal)
            progressed = False
            if range_km <= watch["ref_range_km"] - WATCH_RANGE_STEP_KM:
                watch["ref_range_km"] = range_km      # a new checkpoint: 1 km closer than before
                progressed = True
            if off_deg <= watch["ref_off_deg"] - WATCH_BEARING_STEP_DEG:
                watch["ref_off_deg"] = off_deg        # a new checkpoint: 10 deg better aligned
                progressed = True
            if progressed:
                watch["last_progress_sim"] = sim
            elif sim - last_progress_sim >= WATCH_STALL_SIM_S:
                self._recover(platform, lease, "飞机未转向目标")

    def _recover(self, platform: str, lease: dict, reason: str) -> None:
        """The temporary route is not being flown: release it, then command the same
        waypoint again (a plain new route stays ignored)."""
        watch = lease["watch"]
        lease["rejects"] = 0
        robot_id = doctrine.PLATFORM_TO_ROBOT.get(platform, platform)
        if watch["recoveries"] >= WATCH_MAX_RECOVERIES:
            self._latch_unresponsive(platform, lease, reason)
            return
        watch["recoveries"] += 1
        watch["stage"] = "settling"
        watch["settle_sim"] = self._sim_time()
        watch["settle_wall"] = time.time()
        if self._bridge.state.is_present(platform):
            self._bridge.send_flight(platform, "RELEASE_ROUTE", {}, command_id=str(uuid.uuid4()),
                                     seq=self._next_flight_seq(platform), timeout=0.8)
        # 自动恢复进行中：只进日志；恢复失败（耗尽次数）才会以告警进入指挥通信。
        self.say(robot_id, f"{robot_id} 航路未生效（{reason}），已释放航路，准备重新下发"
                           f"（第 {watch['recoveries']} 次）。", chat=False)

    def _reissue(self, platform: str, lease: dict) -> None:
        """Settling is over: the same waypoint again, as a brand-new command."""
        watch = lease["watch"]
        robot_id = doctrine.PLATFORM_TO_ROBOT.get(platform, platform)
        command_id = str(uuid.uuid4())
        seq = self._next_flight_seq(platform)
        ack = self._bridge.send_flight(platform, lease["mode"], lease["params"], command_id=command_id,
                                       seq=seq, timeout=1.0)
        lease.update({"id": command_id, "seq": seq, "last_ack": ack, "rejects": 0, "set_wall": time.time()})
        if ack.get("status") != "ACCEPTED":
            self._drop_route(platform, lease, ack, phase="reissue",
                             action="恢复重发未被接受，停止该航路；不判定为运动失控", release=True)
            return
        sim = self._sim_time()
        entity = self._bridge.state.entity(platform)
        watch["stage"] = "watch"
        watch["since_sim"] = sim
        watch["last_progress_sim"] = sim
        if entity is not None:
            watch["ref_range_km"] = doctrine.distance_km(entity["lat_deg"], entity["lon_deg"], *watch["goal"])
            watch["ref_off_deg"] = self._bearing_error(entity, watch["goal"])
        # 恢复重发成功：自动恢复闭环完成，全字段诊断进日志即可，不打扰指挥官。
        self.say(robot_id, f"{robot_id} 已重新下发航路（{lease['label']}），恢复执行。", chat=False)
        self._report_route(platform, lease, ack, phase="reissue",
                           action="恢复重发已接受，重新观察真实运动进展", chat=False)

    def _latch_unresponsive(self, platform: str, lease: dict, reason: str) -> None:
        """Every recovery failed: stop commanding the aircraft and say so."""
        self._unresponsive.add(platform)
        lease["watch"] = None
        lease["rejects"] = 0
        robot_id = doctrine.PLATFORM_TO_ROBOT.get(platform, platform)
        text = (f"{robot_id} 航路连续 {WATCH_MAX_RECOVERIES + 1} 次未生效（{reason}），"
                "判定为不受控，已交回场景航线。")
        ack = dict(lease.get("last_ack") or {"status": "TIMEOUT", "reason": "motion_watchdog_exhausted"})
        details = self._route_diagnostic(platform, lease, ack, phase="watchdog", action=text)
        details.update({"intent": "sead_route_error", "verdict": "route_unresponsive"})
        # 单机看门狗兜底降级：已安全交回场景航线，进告警（warning）而非系统错误（error）。
        self.say(robot_id, text, "warning", details=details, log_text=details["message"])
        # Hand the aircraft back to its own scenario route and stop renewing.
        if self._leases.get(platform) is lease:
            del self._leases[platform]
        if self._bridge.state.is_present(platform):
            self._bridge.send_flight(platform, "RELEASE_ROUTE", {}, command_id=str(uuid.uuid4()),
                                     seq=self._next_flight_seq(platform), timeout=0.8)

    def _renewal_within_arrival(self, platform: str, lease: dict) -> bool:
        """True when the aircraft is already on the commanded waypoint (≤ RENEW_SKIP_WITHIN_KM).

        Renewing such a near waypoint is refused by the bridge's minimum-range floor and would
        otherwise cascade into lease-drop → tree FAILURE → a pointless LLM replan. WAYPOINT reads
        the point straight from params; ROUTE_PLAN uses the active waypoint, else the watchdog
        goal. Returns False (keep renewing) whenever the geometry is unknown — fail-safe to the
        old behaviour rather than silently freezing a route that still needs its lease.
        """
        if lease.get("mode") not in ("WAYPOINT", "ROUTE_PLAN"):
            return False
        entity = self._bridge.state.entity(platform)
        if entity is None:
            return False
        goal = None
        params = lease.get("params") or {}
        if lease["mode"] == "WAYPOINT":
            if "lat_rad" in params and "lon_rad" in params:
                goal = (math.degrees(params["lat_rad"]), math.degrees(params["lon_rad"]))
        else:
            waypoints = params.get("waypoints") or []
            index = int(params.get("active_waypoint_index") or 0)
            if 0 <= index < len(waypoints):
                wp = waypoints[index]
                goal = (math.degrees(wp["lat_rad"]), math.degrees(wp["lon_rad"]))
        if goal is None:
            watch = lease.get("watch") or {}
            goal = watch.get("goal")
        if not goal:
            return False
        range_km = doctrine.distance_km(entity["lat_deg"], entity["lon_deg"], goal[0], goal[1])
        return range_km <= RENEW_SKIP_WITHIN_KM

    def _note_renewal(self, platform: str, lease: dict, ack: dict) -> None:
        drop = False
        terminal = False
        with self._lock:
            # Skip a lease that was replaced while this renewal was in flight.
            if self._leases.get(platform) is not lease:
                return
            lease["last_ack"] = ack
            if ack.get("status") == "ACCEPTED":
                lease["rejects"] = 0
                return
            lease["rejects"] = lease.get("rejects", 0) + 1
            drop = lease["rejects"] >= RENEW_MAX_REJECTIONS
            terminal = drop
        # Rejection says nothing about physical progress. Only the motion watchdog
        # below may initiate release/re-command or declare an aircraft unresponsive.
        robot_id = doctrine.PLATFORM_TO_ROBOT.get(platform, platform)
        action = (f"续租连续 {lease['rejects']} 次异常，释放该航路；不将其记为运动失控"
                  if drop else f"续租异常 {lease['rejects']}/{RENEW_MAX_REJECTIONS}；先保留当前航路并继续观察")
        brief = (f"{robot_id} 航路续租连续 {RENEW_MAX_REJECTIONS} 次异常，已释放该航路（不判定为运动失控）。"
                 if drop
                 else f"{robot_id} 航路续租异常 {lease['rejects']}/{RENEW_MAX_REJECTIONS}，保留航路继续观察。")
        self._report_route(platform, lease, ack, phase="renewal", action=action,
                           kind="error", terminal=terminal, brief=brief)
        if drop:
            with self._lock:
                lease["rejects"] = 0
                if self._leases.get(platform) is lease:
                    del self._leases[platform]
            self.release_platform(platform)

    # ---- lease release ----------------------------------------------------------------
    # 释放外部航路：把飞机交还场景默认航线（用于"返航 / 中止"指令、任务后召回）
    def release(self, robot_id: str | None = None) -> None:
        """Drop the lease: AFSIM resumes the scenario's default holding route."""
        robot_id = robot_id or self.get_active_robot()
        platform = self.platform_of(robot_id)
        with self._lock:
            lease = self._leases.pop(platform, None)
        if lease and self._bridge.state.is_present(platform):
            self._bridge.send_flight(platform, "RELEASE_ROUTE", {}, command_id=str(uuid.uuid4()),
                                     seq=self._next_flight_seq(platform), timeout=1.0)

    def release_platform(self, platform: str) -> None:
        """Drop and explicitly release the lease of one platform name."""
        with self._lock:
            self._leases.pop(platform, None)
        if self._bridge.state.is_present(platform):
            self._bridge.send_flight(platform, "RELEASE_ROUTE", {}, command_id=str(uuid.uuid4()),
                                     seq=self._next_flight_seq(platform), timeout=0.8)

    def request_stop(self) -> None:
        """Operator stop: drop every external route (the scenario routes take over)."""
        with self._lock:
            platforms = list(self._leases)
            for platform in platforms:
                del self._leases[platform]
        for platform in platforms:
            if self._bridge.state.is_present(platform):
                self._bridge.send_flight(platform, "RELEASE_ROUTE", {}, command_id=str(uuid.uuid4()),
                                         seq=self._next_flight_seq(platform), timeout=0.8)

    def stop_watching(self, robot_id: str) -> None:
        """A behavior tree stopped waiting for its waypoint: judge that route no longer."""
        platform = self.platform_of(robot_id)
        with self._lock:
            lease = self._leases.get(platform)
            if not lease or not lease.get("watch"):
                return
            if lease["watch"]["stage"] == "settling":
                # The route was already released and the re-command is no longer wanted.
                del self._leases[platform]
            else:
                lease["watch"] = None

    def lease_status(self, robot_id: str) -> dict:
        platform = self.platform_of(robot_id)
        with self._lock:
            lease = self._leases.get(platform)
            return dict(lease or {})
    # 脚本通道调用：通用仿真脚本通道——AwFire / AwImpact / AwQuery* 等动作的唯一载体，带回执与超时（OK / REJECTED / TIMEOUT，AwQuery* 附返回值）
    def call_script(self, robot_id: str, method: str, argument: str = "", timeout: float = 4.0) -> dict:
        return self._bridge.call_script(self.platform_of(robot_id), method, argument, timeout=timeout)

    def query(self, robot_id: str, method: str, argument: str = "") -> str:
        ack = self.call_script(robot_id, method, argument)
        if ack.get("status") != "OK":
            raise RuntimeError(f"{robot_id}.{method} failed: {ack.get('status')} {ack.get('reason')}")
        return str(ack.get("return_value") or "")

    # 事件流订阅：订阅并等待权威武器事件（FIRED / KILLED 等 weapon_event），支持按开火平台名匹配过滤；事件计数句柄支持增量读取
    def wait_event(self, predicate, timeout: float, *, tick: float = 0.1) -> dict | None:
        """Wait for a state-stream event satisfying ``predicate(event)``."""
        state = self._bridge.state
        start_index = state.event_count()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for event in state.events_since(start_index):
                if predicate(event):
                    return event
            time.sleep(tick)
        return None
    # 可中断等待：任务中止前可被打断的等待（避免对持续失败的目标热循环空转），返回是否仍在任务中
    def sleep_unless_cancelled(self, seconds: float) -> bool:
        """Sleep in small steps; returns False when the mission was cancelled meanwhile."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.mission.cancelled():
                return False
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        return not self.mission.cancelled()
    # 数据链上报：向指挥官 / 编队上报消息（态势报告、请求清场、发射通报等），同时进入日志流水。
    # chat=False 只写日志（技术性 ACK）；log_text 让日志保留全字段诊断、聊天只显示精简文案。
    def say(self, robot_id: str, text: str, kind: str = "agent", *, details: dict | None = None,
            chat: bool = True, log_text: str | None = None) -> None:
        if self.notify is not None:
            try:
                self.notify(robot_id, text, kind, details=details, chat=chat, log_text=log_text)
            except Exception:
                logger.exception("notify failed")

    # ═══════════════════════════════ background loops ═══════════════════════════════
    def _lease_loop(self) -> None:
        while not self._lease_stop.wait(RENEW_INTERVAL_S):
            if not self._bridge.state.sim_alive(5.0):
                continue
            with self._lock:
                names = list(self._leases)
            for platform in names:
                with self._lock:
                    lease = self._leases.get(platform)
                    if lease is None:
                        continue
                    if self._mission_control and lease.get("owner") == "idle_hold":
                        # 任务已接管：待命租约残留也绝不续租（与 begin_mission_control 双保险）。
                        del self._leases[platform]
                        continue
                    watch = lease.get("watch")
                    settling = bool(watch) and watch["stage"] == "settling"
                    present = (self._bridge.state.is_present(platform)
                               and not self._bridge.state.was_killed(platform))
                    if not present:
                        # A consumed or shot-down platform has no control lease to renew.
                        del self._leases[platform]
                        continue
                    # 已到位（距目标点 ≤1km）的租约本拍跳过续租：桥端对 <1km 的近距离航路点
                    # 一律 REJECTED（safety_min_waypoint_range_m），到位后继续续租只会白白
                    # 触发拒收→释放→行为树失败→无意义的 LLM 重规划。租约与 watch 保留，
                    # 行为树 LegCycler 会切到下一段并下发新指令（不改动 watch.stage）。
                    skip_renewal = settling or self._renewal_within_arrival(platform, lease)
                    if not skip_renewal:
                        lease["seq"] = self._next_flight_seq(platform)
                # A settling or already-on-station lease is not renewed this tick.
                if not skip_renewal and present:
                    ack = self._bridge.send_flight(platform, lease["mode"], lease["params"],
                                                   command_id=lease["id"], seq=lease["seq"], timeout=0.8)
                    self._note_renewal(platform, lease, ack)
                self._watch_tick(platform)

    def _reset_for_new_simulation(self) -> None:
        """新 AFSIM 实例：只保留递增序号，重置控制/感知状态（雷达必须重新打开）。"""
        with self._lock:
            self._sensor_armed = False
            self._mission_control = False
            self._lost.clear()
            self._unresponsive.clear()
            self._absent_since.clear()
            self._last_positions.clear()
            self._route_errors.clear()
            self._leases.clear()
            self._mark_reject_seen.clear()
        logger.info("AFSIM 仿真实例已重启：重置雷达/租约/丢失/拒收状态，等待重新开雷达")

    def _watch_loop(self) -> None:
        """Mirror AFSIM truth into the mission blackboard (BDA evidence, node fixes)."""
        while not self._lease_stop.wait(1.0):
            state = self._bridge.state
            if not self.sim_alive():
                continue
            sim_time = state.sim_time_s
            # 仿真实例重启检测：sim_time 大幅回退 = 换了一个新的 AFSIM 实例。
            # 必须重置雷达/租约/丢失状态——否则 _sensor_armed 仍是 True（旧实例开过），
            # 新实例雷达保持 OFF，ISR 没有航迹，整轮空转（20 轮跑批的第 2 轮就是这样挂的）。
            if sim_time is not None:
                current = float(sim_time)
                if self._last_seen_sim_time is not None and current < self._last_seen_sim_time - 60.0:
                    self._reset_for_new_simulation()
                self._last_seen_sim_time = current
            # 双钟地基（2026-12-11）：每帧把仿真钟回填黑板，事件未显式给 sim_time 时兜底。
            # 2026-12-14：同时回填该帧的收包墙钟，使"兜底值"也知道自己是何时学到的。
            frame_wall = state.last_frame_received_wall or None
            self.mission.observe_sim_time(sim_time, wall=frame_wall)
            for node in doctrine.NODES:
                entity = state.entity(node)
                if entity:
                    self.mission.set_node_position(node, entity["lat_deg"], entity["lon_deg"])
                if self._node_destroyed(node):
                    # 双钟真值（2026-12-14）：优先用 KILLED 报文自带的仿真时刻 +
                    # 该报文收包墙钟；报文缺失（AR 撞击靠平台消失判定）时退到
                    # 本帧的两个钟——仍是同一帧同源，不是循环顶部的旧广播钟。
                    killed_sim = state.killed_sim.get(node)
                    killed_wall = state.killed_wall.get(node)
                    self.mission.mark_destroyed(
                        node, by=self._destroyed_by(node),
                        sim_time=killed_sim if killed_sim is not None else sim_time,
                        wall=killed_wall if killed_wall is not None else frame_wall)
            # Terminal AR-UAV state is driven by AFSIM presence, not outer retries.
            # Once a first-wave aircraft is gone, it cannot block the second wave.
            for robot_id in doctrine.AR_WAVES[1]:
                if state.was_removed(doctrine.ROSTER[robot_id]["platform"]):
                    self.mission.finish_arm_assignment(
                        robot_id, sim_time=sim_time, wall=frame_wall)
            # ISR sensor must read as open at the bridge before its tracks are forwarded.
            if not self._sensor_armed and state.is_present("B_ISR1"):
                self._bridge.send_sensor("B_ISR1", "geo", "RADAR_ON",
                                         command_id=str(uuid.uuid4()),
                                         seq=self._bridge._next_seq("sensor", "B_ISR1"), timeout=1.0)
                self._sensor_armed = True
            self._refresh_isr_marks(state, sim_time)

    def _refresh_isr_marks(self, state, sim_time: float | None) -> None:
        """Convert fresh B_ISR1/geo tracks into mission marks, never RF/ESM claims."""
        if sim_time is None:
            return
        snapshot = state.snapshot()
        by_index = {int(entity.get("index") or 0): name
                    for name, entity in snapshot["entities"].items()}
        for track in snapshot["tracks"].values():
            node = by_index.get(int(track.get("target_index") or 0))
            if node not in doctrine.NODES:
                continue
            # 雷达载荷是桥端发布的全网共享航迹集：红方传感器也会跟踪我方飞机（SAM
            # 站锁定来袭 AR-UAV 是标准动作），所以航迹里可能出现"索引指向红方节点、
            # 位置却是我方机动平台"的错误关联条目（2026-12-07 会话：UAV_2 追着这种
            # 幻影标记向东狂奔 ~130 km）。地面防空节点既不长翅膀也不挪窝——双重
            # 物理门锚定真值。注意高度门限取 3500 m 而非更低：本场景有地形，红方
            # 节点航迹的 alt_m 是海拨地形高度（实测 R_S01 处 ~600 m，evt 武器终点
            # 佐证），而我方所有飞机飞行高度 ≥5000 m——3500 m 恰好分隔两族。
            track_lat, track_lon = float(track["lat_deg"]), float(track["lon_deg"])
            track_alt = float(track.get("alt_m") or 0.0)
            spec = doctrine.NODES[node]
            drift_km = doctrine.distance_km(track_lat, track_lon, spec["lat"], spec["lon"])
            if track_alt > 3500.0 or drift_km > 15.0:
                # 首次拒收打一条诊断日志：真标记被误拒时这就是第一现场。
                reason_key = (node, track_alt > 3500.0)
                if reason_key not in self._mark_reject_seen:
                    self._mark_reject_seen.add(reason_key)
                    logger.warning("[afsim] ISR 标记拒收 %s：alt=%.0f m，距冻结几何 %.1f km"
                                   "——判定为错误关联航迹，不写入黑板", node, track_alt, drift_km)
                continue
            update_time = float(track.get("update_time_s") or 0.0)
            frame_time = float(track.get("sim_time_s") or 0.0)
            age = float(sim_time) - update_time
            if age < -0.5 or age > doctrine.ISR_MARK_FRESHNESS_S:
                continue
            if frame_time and float(sim_time) - frame_time > doctrine.ISR_MARK_FRESHNESS_S:
                continue
            # 双钟真值（2026-12-14）：仿真钟用航迹自带的 update_time_s（传感器更新那一刻），
            # 墙钟用该帧到达桥的时刻；不再用轮询循环的广播钟（会晚 ≤1s）。
            first = self.mission.mark_observed(
                node, float(track["lat_deg"]), float(track["lon_deg"]),
                update_time or float(sim_time),
                wall=track.get("received_wall"),
                source="B_ISR1/geo (geometric track)")
            if first:
                self.say("UAV_1", f"ISR 几何航迹已标记 {node}（{doctrine.NODES[node]['label']}），"
                                  "已将目标位置与标记时间写入任务黑板。")

    def _node_destroyed(self, node: str) -> bool:
        """Battle-damage evidence for a red node.

        A node killed by a weapon stays in the simulation as a broken hulk and is proven
        by its KILLED event; a node deleted by a decoy drone's impact disappears right
        after that impact was commanded.  A platform that merely disappears proves
        nothing: when a simulation ends, AFSIM removes every platform at once.
        """
        state = self._bridge.state
        if state.was_killed(node):
            return True
        return state.was_removed(node) and node in self.mission.arm_impact

    def _destroyed_by(self, node: str) -> str:
        """Attribute a destroyed node to the blue robot that engaged it.

        PlatformBroken-triggered KILLED events carry no firing platform, so the
        shooter is taken from the latest FIRED/HIT event against that node.
        """
        firing = ""
        for event in self._bridge.state.events_since(0):
            if event.get("kind") != "weapon_event":
                continue
            if event.get("target_platform_name") != node:
                continue
            name = str(event.get("firing_platform_name") or "")
            if name:
                firing = name
        if not firing:
            firing = self.mission.arm_impact.get(node, "")
        return doctrine.PLATFORM_TO_ROBOT.get(firing, firing)
