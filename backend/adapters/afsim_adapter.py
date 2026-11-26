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

from adapters.aei_bridge import AeiBridgeClient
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
NEAR_WAYPOINT_KM = 1.5          # a renewal rejected this close to its waypoint means "arrived"

# Loss detection for the operator's display (wall-clock seconds).
FIRST_FRAMES = 20               # a roster platform missing once the bridge has published this many frames is gone
LOSS_CONFIRM_S = 2.0            # ... and it stays missing for this long while others are still published


class AfsimSeadAdapter(SimAdapter):
    name = "afsim"
    description = "AFSIM SEAD cluster via aei_state_bridge (P6DOF fixed-wing UAVs, lease-based external control)"
    supported_vehicles = ["fixedwing"]

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._robot_context = threading.local()
        self._active_robot = doctrine.ROBOT_IDS[0]
        self._connected = False
        self.mission = SeadMission()
        # operator-facing channel, installed by the server (keeps this module free of server imports)
        self.notify = None
        self._bridge = AeiBridgeClient(
            state_port=int(os.getenv("AEI_BRIDGE_STATE_PORT", "19001")),
            command_port=int(os.getenv("AEI_BRIDGE_COMMAND_PORT", "19002")),
            host=os.getenv("AEI_BRIDGE_HOST", "127.0.0.1"),
        )
        self._leases: dict[str, dict] = {}
        self._lease_stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._last_positions: dict[str, dict] = {}
        self._sensor_armed = False
        # Platforms whose routes stayed ineffective after every recovery attempt.
        self._unresponsive: set[str] = set()
        self._absent_since: dict[str, float] = {}   # platform -> first time it was missing from the frames
        self._lost: set[str] = set()                # platforms confirmed gone from the simulation
        # The bridge requires a strictly increasing seq per (platform, session) stream,
        # across NEW commands as well as renewals — never restart at 1.
        self._flight_seq: dict[str, int] = {}

    # ═══════════════════════════════ lifecycle ═══════════════════════════════
    def connect(self, connection_str: str = "", timeout: float = 15.0) -> bool:
        if self._connected:
            return True
        try:
            self._bridge.start()
        except OSError as exc:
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
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    def sim_alive(self) -> bool:
        """True while the AFSIM bridge is publishing simulation frames."""
        return self._bridge.state.sim_alive(4.0)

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

    def position_of(self, robot_id: str) -> dict | None:
        """Live geodetic fix of one robot's platform (None when the platform is gone)."""
        return self._bridge.state.entity(self.platform_of(robot_id))

    def alive(self, robot_id: str) -> bool:
        return self._bridge.state.is_present(self.platform_of(robot_id))

    def range_km(self, robot_id: str, lat: float, lon: float) -> float | None:
        entity = self.position_of(robot_id)
        if entity is None:
            return None
        return doctrine.distance_km(entity["lat_deg"], entity["lon_deg"], lat, lon)

    def unresponsive(self, robot_id: str) -> bool:
        """True once the platform kept ignoring every recovered route."""
        return self.platform_of(robot_id) in self._unresponsive

    def clear_unresponsive(self) -> None:
        """A new mission: give every aircraft a clean verdict record."""
        with self._lock:
            self._unresponsive.clear()

    def fly_to(self, robot_id: str, lat: float, lon: float, alt_m: float, speed_mps: float,
               *, label: str = "waypoint", target: str = "", goal=None) -> dict:
        """Command one robot to a waypoint (lat/lon deg, altitude m, speed m/s).

        ``goal`` is the point the aircraft must close on when it differs from the
        commanded waypoint (the firing point tracked while closing on ``target``).
        Returns the bridge acknowledgement — which says nothing about whether the
        route is being flown; the watchdog judges that.  The lease is renewed in the
        background until replaced or released.
        """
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
                               watch_goal=goal or (lat, lon))

    def _next_flight_seq(self, platform: str) -> int:
        with self._lock:
            self._flight_seq[platform] = self._flight_seq.get(platform, 0) + 1
            return self._flight_seq[platform]

    def _set_lease(self, platform: str, mode: str, params: dict, *, label: str, target: str = "",
                   target_display=None, spec: dict | None = None, watch_goal=None) -> dict:
        with self._lock:
            previous = self._leases.get(platform)
            lease = {
                "mode": mode,
                "params": params,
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
                          if mode == "WAYPOINT" and watch_goal else None),
            }
        # Do not answer for a platform AFSIM no longer has.
        if not self._bridge.state.is_present(platform):
            lease["last_ack"] = {"status": "REJECTED", "reason": "platform_not_present"}
        else:
            lease["last_ack"] = self._bridge.send_flight(platform, mode, params, command_id=lease["id"],
                                                         seq=lease["seq"], timeout=1.0)
        with self._lock:
            self._leases[platform] = lease
        if lease["last_ack"].get("status") != "ACCEPTED":
            logger.warning("[afsim] %s %s rejected: %s", platform, mode, lease["last_ack"].get("reason"))
        return dict(lease["last_ack"])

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
            if entity is None or sim is None or sim - watch["since_sim"] < WATCH_GRACE_SIM_S:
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
            elif sim - watch["last_progress_sim"] >= WATCH_STALL_SIM_S:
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
        self.say(robot_id, f"{robot_id} 航路未生效（{reason}），已释放航路，准备重新下发"
                           f"（第 {watch['recoveries']} 次）。")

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
            self._latch_unresponsive(platform, lease, f"重发被拒收（{ack.get('reason')}）")
            return
        sim = self._sim_time()
        entity = self._bridge.state.entity(platform)
        watch["stage"] = "watch"
        watch["since_sim"] = sim
        watch["last_progress_sim"] = sim
        if entity is not None:
            watch["ref_range_km"] = doctrine.distance_km(entity["lat_deg"], entity["lon_deg"], *watch["goal"])
            watch["ref_off_deg"] = self._bearing_error(entity, watch["goal"])
        self.say(robot_id, f"{robot_id} 已重新下发航路（{lease['label']}），恢复执行。")

    def _latch_unresponsive(self, platform: str, lease: dict, reason: str) -> None:
        """Every recovery failed: stop commanding the aircraft and say so."""
        self._unresponsive.add(platform)
        lease["watch"] = None
        robot_id = doctrine.PLATFORM_TO_ROBOT.get(platform, platform)
        self.say(robot_id, f"{robot_id} 航路连续 {WATCH_MAX_RECOVERIES + 1} 次未生效（{reason}），"
                           "判定为不受控，已交回场景航线。")
        # Hand the aircraft back to its own scenario route and stop renewing.
        if self._leases.get(platform) is lease:
            del self._leases[platform]
        if self._bridge.state.is_present(platform):
            self._bridge.send_flight(platform, "RELEASE_ROUTE", {}, command_id=str(uuid.uuid4()),
                                     seq=self._next_flight_seq(platform), timeout=0.8)

    def _far_from_waypoint(self, platform: str, lease: dict) -> bool:
        params = lease.get("params") or {}
        entity = self._bridge.state.entity(platform)
        if entity is None or "lat_rad" not in params or "lon_rad" not in params:
            return False
        range_km = doctrine.distance_km(
            entity["lat_deg"], entity["lon_deg"],
            math.degrees(float(params["lat_rad"])), math.degrees(float(params["lon_rad"])))
        return range_km > NEAR_WAYPOINT_KM

    def _note_renewal(self, platform: str, lease: dict, ack: dict) -> None:
        drop = False
        with self._lock:
            # Skip a lease that was replaced while this renewal was in flight.
            if self._leases.get(platform) is not lease:
                return
            lease["last_ack"] = ack
            if ack.get("status") != "REJECTED":
                lease["rejects"] = 0
                return
            lease["rejects"] = lease.get("rejects", 0) + 1
            if lease.get("watch") and self._far_from_waypoint(platform, lease):
                # An aircraft that really flies its route never drifts out of its waypoint
                # envelope: the route is not being flown.
                self._recover(platform, lease, f"续租被拒收（{ack.get('reason')}）")
            else:
                # e.g. the aircraft is now inside the minimum waypoint range of a route
                # it has finished: release instead of spamming the bridge.
                drop = lease["rejects"] >= 3
        if drop:
            self.release_platform(platform)

    # ---- lease release ----------------------------------------------------------------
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

    def call_script(self, robot_id: str, method: str, argument: str = "", timeout: float = 4.0) -> dict:
        return self._bridge.call_script(self.platform_of(robot_id), method, argument, timeout=timeout)

    def query(self, robot_id: str, method: str, argument: str = "") -> str:
        ack = self.call_script(robot_id, method, argument)
        if ack.get("status") != "OK":
            raise RuntimeError(f"{robot_id}.{method} failed: {ack.get('status')} {ack.get('reason')}")
        return str(ack.get("return_value") or "")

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

    def sleep_unless_cancelled(self, seconds: float) -> bool:
        """Sleep in small steps; returns False when the mission was cancelled meanwhile."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.mission.cancelled():
                return False
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        return not self.mission.cancelled()

    def say(self, robot_id: str, text: str, kind: str = "agent") -> None:
        if self.notify is not None:
            try:
                self.notify(robot_id, text, kind)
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
                    watch = lease.get("watch")
                    settling = bool(watch) and watch["stage"] == "settling"
                    if not settling:
                        lease["seq"] = self._next_flight_seq(platform)
                # A settling lease is not renewed: its route was released on purpose.
                if not settling and self._bridge.state.is_present(platform):
                    ack = self._bridge.send_flight(platform, lease["mode"], lease["params"],
                                                   command_id=lease["id"], seq=lease["seq"], timeout=0.8)
                    self._note_renewal(platform, lease, ack)
                self._watch_tick(platform)

    def _watch_loop(self) -> None:
        """Mirror AFSIM truth into the mission blackboard (BDA evidence, node fixes)."""
        while not self._lease_stop.wait(1.0):
            state = self._bridge.state
            if not self.sim_alive():
                continue
            sim_time = state.sim_time_s
            for node in doctrine.NODES:
                entity = state.entity(node)
                if entity:
                    self.mission.set_node_position(node, entity["lat_deg"], entity["lon_deg"])
                if self._node_destroyed(node):
                    self.mission.mark_destroyed(node, by=self._destroyed_by(node), sim_time=sim_time)
            # ISR sensor must read as open at the bridge before its tracks are forwarded.
            if not self._sensor_armed and state.is_present("B_ISR1"):
                self._bridge.send_sensor("B_ISR1", "geo", "RADAR_ON",
                                         command_id=str(uuid.uuid4()),
                                         seq=self._bridge._next_seq("sensor", "B_ISR1"), timeout=1.0)
                self._sensor_armed = True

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
