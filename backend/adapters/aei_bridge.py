"""aei_bridge.py
AEI AFSIM 桥的传输层 —— AeroWeaver 与 AFSIM 之间唯一的线上协议实现。

链路（与 Afsim_AEI 的 A3/A4/A5 线上契约完全一致，全部 UDP + JSON）：

    AeroWeaver ──(UDP command_port)──→ aei_state_bridge ──(XIO)──→ aei_p6dof_control.dll ──→ AFSIM P6DOF
    AeroWeaver ←──(UDP state_port)──── aei_state_bridge ←──(XIO)──  仿真状态 / 航迹 / 武器事件 / 控制结果

三类命令：
    flight_command.v1   语义飞行指令（航路点 / 航路计划 / 释放），带租约，需持续续租
    sensor_command.v1   传感器开机 / 关机
    script_command.v1   调用平台脚本方法（SEAD 扩展：AwFire / AwImpact / AwQuery*）

设计约束（来自桥的严格校验，改动前请先读 AFSIM_dev/aei_state_bridge/source）：
    - command_id / session_id 必须是规范小写 UUID；seq 必须在同一 (source, session) 流内单调递增；
    - ttl_ms ∈ [200, 10000]；每条指令都要有回执，拒收也会回执；
    - 桥按 (source_id, session_id) 记录流且流总数有上限，所以 session_id 必须按
      “平台 + 命令类别” 固定，不能每条命令换一个；
    - 续租 = 用同一个 command_id 重发（seq 递增），插件只延长租约、不重挂航路。
"""

from __future__ import annotations

import json
import math
import socket
import threading
import time
import uuid
from typing import Any, Callable

FLIGHT_SCHEMA = "aei.afsim.flight_command.v1"
SENSOR_SCHEMA = "aei.afsim.sensor_command.v1"
SCRIPT_SCHEMA = "aei.afsim.script_command.v1"

_SESSION_NAMESPACE = uuid.UUID("3f6a1c2e-8b4d-4e5f-9a6b-7c8d9e0f1a2b")


def _safe_id(value: Any) -> str:
    text = str(value or "")
    return "".join(ch for ch in text if ch.isalnum() or ch in "_.:-")[:64]


def platform_session_id(platform: str, stream: str) -> str:
    """Stable per-(platform, stream) session id so the bridge's stream table stays bounded."""
    return str(uuid.uuid5(_SESSION_NAMESPACE, f"{stream}:{platform}"))


def geo_distance_m(lat1_deg: float, lon1_deg: float, lat2_deg: float, lon2_deg: float) -> float:
    """Great-circle distance on a spherical Earth (same model as the bridge's safety check)."""
    lat1, lat2 = math.radians(lat1_deg), math.radians(lat2_deg)
    dlat = lat2 - lat1
    dlon = math.radians(lon2_deg - lon1_deg)
    hav = math.sin(0.5 * dlat) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(0.5 * dlon) ** 2
    return 2.0 * 6371000.0 * math.asin(math.sqrt(min(1.0, max(0.0, hav))))


def initial_bearing_deg(lat1_deg: float, lon1_deg: float, lat2_deg: float, lon2_deg: float) -> float:
    lat1, lat2 = math.radians(lat1_deg), math.radians(lat2_deg)
    dlon = math.radians(lon2_deg - lon1_deg)
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return math.degrees(math.atan2(x, y)) % 360.0


class BridgeState:
    """Thread-safe latest snapshot of everything the bridge publishes."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.sim_time_s: float | None = None
        self.sim_rate: float = 1.0
        self.entities: dict[str, dict] = {}
        self.tracks: dict[str, dict] = {}
        self.control: dict = {}
        self.frames: int = 0
        self.last_frame_wall: float = 0.0
        # 双钟地基（2026-12-14）：epoch 墙钟 + 帧号。凡是从"当前帧"派生的事实
        # （节点消失、位置、兜底仿真钟）都用这一对打戳，保证同一帧的两个钟同源。
        self.last_frame_received_wall: float = 0.0
        self.last_sim_advance_wall: float = 0.0   # wall time the remote sim clock last advanced
        self.removed: set[str] = set()        # platforms that disappeared (deleted in AFSIM)
        self.killed: set[str] = set()         # targets of a KILLED weapon event
        # 双钟真值（2026-12-14）：KILLED 报文自带事件仿真时刻，收包瞬间再记一个墙钟。
        # 黑板写 destroy 事件时取这两个值，不再用 1s 轮询循环顶部的广播钟（≤1s 旧）。
        self.killed_sim: dict[str, float] = {}
        self.killed_wall: dict[str, float] = {}
        self.events: list[dict] = []          # bounded weapon/control event log
        self.last_results: dict[str, dict] = {}   # command_id -> latest control result

    # ---- snapshot -----------------------------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            return {
                "sim_time_s": self.sim_time_s,
                "sim_rate": self.sim_rate,
                "frames": self.frames,
                "frame_received_wall": self.last_frame_received_wall,
                "entities": {name: dict(data) for name, data in self.entities.items()},
                "tracks": {key: dict(data) for key, data in self.tracks.items()},
                "removed": set(self.removed),
                "killed": set(self.killed),
                "killed_sim": dict(self.killed_sim),
                "killed_wall": dict(self.killed_wall),
                "control": dict(self.control),
            }

    def sim_alive(self, max_age_s: float = 3.0) -> bool:
        with self._lock:
            return self.frames > 0 and (time.monotonic() - self.last_frame_wall) <= max_age_s

    def sim_ended(self, plateau_s: float = 5.0) -> bool:
        """True while frames keep arriving but the remote sim clock stopped advancing.

        At end_time AFSIM keeps the XIO stream alive at the frozen sim_time (with
        surviving platforms still published), so the reliable finished signature is a
        simulation-clock plateau under live frame flow. A manual Warlock pause shows
        the same signature; the UI banner states the clock stopped, not why.
        """
        with self._lock:
            if self.frames <= 0:
                return False
            if (time.monotonic() - self.last_frame_wall) > plateau_s + 2.0:
                return False  # frames stopped entirely: bridge lost, not a finished run
            return (time.monotonic() - self.last_sim_advance_wall) >= plateau_s

    def entity(self, name: str) -> dict | None:
        with self._lock:
            data = self.entities.get(name)
            return dict(data) if data else None

    def is_present(self, name: str) -> bool:
        """True while the platform still exists in AFSIM (was seen and not removed)."""
        with self._lock:
            return name in self.entities

    def was_killed(self, name: str) -> bool:
        """True once a KILLED weapon event named this platform as its target."""
        with self._lock:
            return name in self.killed

    def was_removed(self, name: str) -> bool:
        """True once a platform that had been published disappeared from the state stream."""
        with self._lock:
            return name in self.removed

    def events_since(self, index: int) -> list[dict]:
        with self._lock:
            return [dict(event) for event in self.events[index:]]

    def event_count(self) -> int:
        with self._lock:
            return len(self.events)

    # ---- ingest -------------------------------------------------------------------
    @staticmethod
    def _kinematic_frame(message: dict) -> tuple[dict[str, dict], float] | None:
        """Validated entities and simulation time of one kinematics frame (None when unusable).

        Right after WSF disconnects the bridge still publishes a few frames carrying an
        uninitialized simulation time; those must never reach a skill.
        """
        try:
            sim_time = float(message.get("sim_time_s"))
            entities = {}
            for item in message.get("entities") or []:
                name = str(item.get("name") or "")
                if not name:
                    continue
                values = [float(item.get(key) or 0.0) for key in ("lat_rad", "lon_rad", "alt_m", "heading_rad")]
                values += [float(v) for v in (item.get("velocity_ned_mps") or [0.0, 0.0, 0.0])]
                if not all(math.isfinite(value) for value in values):
                    return None
                entities[name] = {
                    "name": name,
                    "side": str(item.get("side") or ""),
                    "index": int(item.get("platform_index") or 0),
                    "lat_deg": math.degrees(values[0]),
                    "lon_deg": math.degrees(values[1]),
                    "alt_m": values[2],
                    "heading_deg": math.degrees(values[3]) % 360.0,
                    "velocity_ned_mps": values[4:7],
                }
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(sim_time) and 0.0 <= sim_time < 1e6):
            return None
        return entities, sim_time

    def ingest(self, message: dict) -> None:
        schema = str(message.get("schema") or "")
        with self._lock:
            if schema == "aei.afsim.kinematics.v1":
                frame = self._kinematic_frame(message)
                if frame is None:
                    return
                fresh, sim_time = frame
                if self.sim_time_s is not None and sim_time < self.sim_time_s - 60.0:
                    # A new simulation started behind the same bridge.
                    self.entities.clear()
                    self.removed.clear()
                    self.killed.clear()
                names = set(fresh)
                self.entities.update(fresh)
                # A platform that was published before and is now gone was deleted in AFSIM.
                for name in list(self.entities):
                    if name not in names and self.frames > 0:
                        del self.entities[name]
                        self.removed.add(name)
                if self.sim_time_s is None or sim_time > self.sim_time_s or sim_time < self.sim_time_s - 60.0:
                    # Clock advanced (or a new run jumped in) — the end-of-run plateau
                    # detector keys off this wall-clock stamp.
                    self.last_sim_advance_wall = time.monotonic()
                self.sim_time_s = sim_time
                self.sim_rate = float(message.get("sim_rate") or 1.0)
                self.control = dict(message.get("control") or {})
                for result in message.get("control_results") or []:
                    self._note_result(result)
                self.frames += 1
                self.last_frame_wall = time.monotonic()
                self.last_frame_received_wall = time.time()
            elif schema == "aei.afsim.radar.v2":
                radar_wall = time.time()      # 本帧到达的墙钟（供 ISR 标记双钟使用）
                self.tracks = {
                    str(track.get("track_key")): {
                        "lat_deg": math.degrees(float(track.get("lat_rad") or 0.0)),
                        "lon_deg": math.degrees(float(track.get("lon_rad") or 0.0)),
                        "alt_m": float(track.get("alt_m") or 0.0),
                        "target_index": int(track.get("target_platform_index") or 0),
                        "update_time_s": float(track.get("update_time_s") or 0.0),
                        "sim_time_s": float(message.get("sim_time_s") or 0.0),
                        "quality": float(track.get("track_quality") or 0.0),
                        "received_wall": radar_wall,
                    }
                    for track in (message.get("radar_tracks") or [])
                    if track.get("track_key") is not None
                }
            elif schema == "aei.afsim.control_result.v1":
                self._note_result(message)
                self._push_event({"kind": "control_result", **message})
            elif schema == "aei.afsim.weapon_event.v1":
                if str(message.get("event_type")) == "KILLED":
                    target = str(message.get("target_platform_name") or "")
                    if target:
                        self.killed.add(target)
                        # 事件真值：仿真钟取报文自带值，墙钟取收包这一刻（只记首次）。
                        try:
                            event_sim = float(message.get("sim_time_s"))
                        except (TypeError, ValueError):
                            event_sim = None
                        if event_sim is not None and math.isfinite(event_sim):
                            self.killed_sim[target] = event_sim
                        self.killed_wall.setdefault(target, time.time())
                self._push_event({"kind": "weapon_event", **message})
            elif schema == "aei.afsim.script_ack.v1":
                self._push_event({"kind": "script_result", **message})

    def _note_result(self, result: dict) -> None:
        command_id = str(result.get("command_id") or "")
        if command_id:
            self.last_results[command_id] = dict(result)

    def _push_event(self, event: dict) -> None:
        # 收包线程：给每条事件盖一个到达墙钟。与报文自带的 sim_time_s 组成双钟真值，
        # 消费方（黑板 / 脚本）优先用它，而不是自己轮询到那一刻的钟。
        event.setdefault("_received_wall", time.time())
        self.events.append(event)
        if len(self.events) > 2000:
            del self.events[:1000]


class AeiBridgeClient:
    """UDP command/ack sockets plus the state subscriber for one aei_state_bridge."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        state_port: int = 19001,
        command_port: int = 19002,
        source_id: str = "aeroweaver",
        on_event: Callable[[dict], None] | None = None,
    ) -> None:
        self.host = host
        self.state_port = int(state_port)
        self.command_port = int(command_port)
        self.source_id = _safe_id(source_id) or "aeroweaver"
        self.state = BridgeState()
        self._on_event = on_event
        self._state_socket: socket.socket | None = None
        self._command_socket: socket.socket | None = None
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._send_lock = threading.Lock()
        self._waiters: dict[str, dict] = {}
        self._waiters_lock = threading.Lock()
        self._seq_lock = threading.Lock()
        self._seq: dict[tuple[str, str], int] = {}

    # ---- lifecycle -----------------------------------------------------------------
    def start(self) -> None:
        self._state_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._state_socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        self._state_socket.bind(("0.0.0.0", self.state_port))
        self._state_socket.settimeout(0.5)
        self._command_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._command_socket.bind(("0.0.0.0", 0))
        self._command_socket.settimeout(0.5)
        self._stop.clear()
        for target, name in ((self._state_loop, "aei-state"), (self._ack_loop, "aei-ack")):
            thread = threading.Thread(target=target, daemon=True, name=name)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=1.5)
        self._threads.clear()
        for sock in (self._state_socket, self._command_socket):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        self._state_socket = None
        self._command_socket = None

    # ---- receive loops -------------------------------------------------------------
    def _drain(self, sock: socket.socket | None, *, acks: bool) -> None:
        while not self._stop.is_set():
            if sock is None:
                return
            try:
                data, _addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                message = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(message, dict):
                continue
            if acks:
                self._handle_datagram(message)
            else:
                self.state.ingest(message)
            if self._on_event is not None:
                try:
                    self._on_event(message)
                except Exception:
                    pass

    def _state_loop(self) -> None:
        self._drain(self._state_socket, acks=False)

    def _ack_loop(self) -> None:
        self._drain(self._command_socket, acks=True)

    def _handle_datagram(self, message: dict) -> None:
        """Route one datagram arriving on the command socket (acks and final results)."""
        schema = str(message.get("schema") or "")
        if schema not in (
            "aei.afsim.flight_command_ack.v1",
            "aei.afsim.sensor_command_ack.v1",
            "aei.afsim.script_ack.v1",
        ):
            return
        self.state.ingest(message)
        command_id = str(message.get("command_id") or "")
        if not command_id:
            return
        with self._waiters_lock:
            waiter = self._waiters.get(command_id)
        if waiter is None:
            return
        with waiter["lock"]:
            waiter["acks"].append(dict(message))

    # ---- command builders ----------------------------------------------------------
    def _next_seq(self, stream: str, platform: str) -> int:
        key = (stream, platform)
        with self._seq_lock:
            self._seq[key] = self._seq.get(key, 0) + 1
            return self._seq[key]

    def sequence_snapshot(self) -> dict[tuple[str, str], int]:
        """Return a shallow copy of per-(stream, platform) highest issued sequences."""
        with self._seq_lock:
            return dict(self._seq)

    def restore_sequences(self, snapshot: dict[tuple[str, str], int] | None) -> None:
        """Raise per-(stream, platform) sequence floors so recreated clients never regress."""
        if not isinstance(snapshot, dict):
            return
        with self._seq_lock:
            for key, value in snapshot.items():
                try:
                    seq = int(value)
                except (TypeError, ValueError):
                    continue
                if seq > self._seq.get(key, 0):
                    self._seq[key] = seq

    def _send(self, payload: dict, command_id: str, timeout: float, *, is_final) -> dict:
        """Send one command and wait for its final ack.

        A command is retransmitted (same command_id, so the simulation side stays
        idempotent) while no ack at all has arrived.  Once the bridge has answered,
        the caller's ``is_final`` predicate decides whether the simulation-side
        outcome is still outstanding.
        """
        waiter = {"lock": threading.Lock(), "acks": []}
        with self._waiters_lock:
            self._waiters[command_id] = waiter
        try:
            sock = self._command_socket
            if sock is None:
                return {"status": "REJECTED", "reason": "bridge client not started"}
            data = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
            if len(data) > 4096:
                return {"status": "REJECTED", "reason": "command exceeds 4096 bytes"}
            deadline = time.monotonic() + timeout
            next_send = 0.0
            attempts = 0
            while True:
                now = time.monotonic()
                with waiter["lock"]:
                    acks = list(waiter["acks"])
                final = next((ack for ack in acks if is_final(ack)), None)
                if final is not None:
                    return final
                if now >= deadline:
                    break
                # Retransmit only while the bridge has not answered at all.
                if not acks and attempts < 3 and now >= next_send:
                    attempts += 1
                    with self._send_lock:
                        sock.sendto(data, (self.host, self.command_port))
                    next_send = now + 0.5
                time.sleep(0.01)
            if acks:
                return {**acks[-1], "status": "TIMEOUT", "reason": "simulation result not received"}
            return {"status": "TIMEOUT", "reason": "bridge did not answer"}
        finally:
            with self._waiters_lock:
                self._waiters.pop(command_id, None)

    @staticmethod
    def _any_ack(_message: dict) -> bool:
        return True

    @staticmethod
    def _script_final(message: dict) -> bool:
        # ACCEPTED = bridge forwarded it; the simulation-side verdict is the final one.
        return str(message.get("status")) != "ACCEPTED"

    def _envelope(self, stream: str, platform: str, command_id: str, seq: int, ttl_ms: int) -> dict:
        return {
            "command_id": command_id,
            "source_id": self.source_id,
            "session_id": platform_session_id(platform, stream),
            "seq": int(seq),
            "issued_at_unix_ms": int(time.time() * 1000),
            "ttl_ms": int(ttl_ms),
        }

    def send_flight(
        self,
        platform: str,
        mode: str,
        parameters: dict,
        *,
        command_id: str,
        seq: int,
        ttl_ms: int = 8000,
        timeout: float = 1.5,
    ) -> dict:
        """Send one flight command. Renewal = same command_id with a higher seq."""
        payload = self._envelope("flight", platform, command_id, seq, ttl_ms)
        payload.update({
            "schema": FLIGHT_SCHEMA,
            "platform_name": platform,
            "mode": str(mode),
            "parameters": dict(parameters or {}),
        })
        return self._send(payload, command_id, timeout, is_final=self._any_ack)

    def send_sensor(
        self, platform: str, sensor: str, mode: str, *, command_id: str, seq: int,
        ttl_ms: int = 5000, timeout: float = 1.5,
    ) -> dict:
        payload = self._envelope("sensor", platform, command_id, seq, ttl_ms)
        payload["source_id"] = self.source_id
        payload.update({
            "schema": SENSOR_SCHEMA,
            "platform_name": platform,
            "sensor_name": sensor,
            "mode": str(mode),
        })
        return self._send(payload, command_id, timeout, is_final=self._any_ack)

    def call_script(self, platform: str, method: str, argument: str = "", *, timeout: float = 4.0) -> dict:
        """Invoke a platform script method and wait for the simulation-side outcome.

        Returns the final ack: status OK / NO_PLATFORM / NO_METHOD / SCRIPT_ERROR /
        REJECTED / TIMEOUT, plus ``return_value`` for AwQuery* methods.
        """
        command_id = str(uuid.uuid4())
        payload = self._envelope("script", platform, command_id, self._next_seq("script", platform), 5000)
        payload.update({
            "schema": SCRIPT_SCHEMA,
            "platform_name": platform,
            "method": _safe_id(method),
            "argument": _safe_id(argument),
        })
        return self._send(payload, command_id, timeout, is_final=self._script_final)
