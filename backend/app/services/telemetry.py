"""遥测同步 / AirSim 机队读取 / 被动感知启动（server.py L931-1497 平移）。"""

import asyncio
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

from app.state import state, _adapter_connected, _adapter_reconnect_lock
from app.compat.emit import emit, emit_proxy
from app.services.registries import _build_robot_registry
from app.services.catalog import _get_skill_catalog, _get_system_status
from app.services.fleet import _vehicle_sort_key

def _state_from_airsim_raw(
    adapter,
    vehicle_name: str,
    fallback_state=None,
    refresh_clearance: bool = True,
):
    """Read one AirSim vehicle and normalize it into WorldModel robot fields."""
    read_clearance = getattr(adapter, "get_ground_clearance", None)
    ground_clearance = (
        read_clearance(vehicle_name)
        if refresh_clearance and callable(read_clearance)
        else None
    )
    if ground_clearance is None:
        ground_clearance = getattr(adapter, "_ground_clearance", {}).get(vehicle_name)
    primary = getattr(adapter, "_vehicle_name", "")
    if vehicle_name == primary and fallback_state is not None and getattr(fallback_state, "position_ned", None):
        pos = fallback_state.position_ned
        in_air = bool(getattr(fallback_state, "in_air", False))
        battery = float(getattr(fallback_state, "battery_percent", 100.0) or 100.0)
        return (
            [round(pos.north, 2), round(pos.east, 2), round(pos.down, 2)],
            in_air,
            battery,
            ground_clearance,
        )

    client = getattr(adapter, "_client", None)
    if not client:
        return None
    if hasattr(client, "sim_get_object_pose"):
        pose = client.sim_get_object_pose(vehicle_name) or {}
        raw_pos = pose.get("position", {})
    else:
        raw = client.get_multirotor_state(vehicle_name) or {}
        raw_pos = raw.get("kinematics_estimated", {}).get("position", {})
    x = float(raw_pos.get("x_val", 0.0))
    y = float(raw_pos.get("y_val", 0.0))
    z = float(raw_pos.get("z_val", 0.0))
    return (
        [round(x, 2), round(y, 2), round(z, 2)],
        z < -1.0,
        100.0,
        ground_clearance,
    )


def _parallel_airsim_fleet_samples(
    adapter,
    vehicles,
    refresh_clearance: bool = True,
):
    """Read all active vehicle poses concurrently over independent RPC sockets."""
    from concurrent.futures import ThreadPoolExecutor
    from adapters.airsim_rpc import AirSimDirectClient

    if not vehicles:
        return {}

    if not hasattr(adapter, "_telemetry_client_lock"):
        adapter._telemetry_client_lock = threading.Lock()
    if not hasattr(adapter, "_telemetry_clients"):
        adapter._telemetry_clients = {}
    if not hasattr(adapter, "_telemetry_pool"):
        adapter._telemetry_pool = ThreadPoolExecutor(
            max_workers=12,
            thread_name_prefix="airsim-pose",
        )

    host = getattr(adapter, "_airsim_host", os.getenv("AIRSIM_HOST", "127.0.0.1"))
    port = int(getattr(adapter, "_airsim_port", os.getenv("AIRSIM_PORT", "41451")))
    endpoint = (host, port)
    distance_sensor = os.getenv("AIRSIM_BOTTOM_DISTANCE_SENSOR", "BottomDistance")

    def _client_for(vehicle_name):
        with adapter._telemetry_client_lock:
            entry = adapter._telemetry_clients.get(vehicle_name)
            if entry and entry[:2] == endpoint:
                return entry[2]
            if entry:
                try:
                    entry[2].close()
                except Exception:
                    pass
            client = AirSimDirectClient(host, port, timeout=2.0)
            if not client.connect():
                raise ConnectionError(
                    f"AirSim telemetry connection failed for {vehicle_name}"
                )
            adapter._telemetry_clients[vehicle_name] = (*endpoint, client)
            return client

    def _drop_client(vehicle_name, client):
        with adapter._telemetry_client_lock:
            entry = adapter._telemetry_clients.get(vehicle_name)
            if entry and entry[2] is client:
                adapter._telemetry_clients.pop(vehicle_name, None)
        try:
            client.close()
        except Exception:
            pass

    def _read_one(vehicle_name):
        client = _client_for(vehicle_name)
        try:
            pose = client.sim_get_object_pose(vehicle_name) or {}
            raw_pos = pose.get("position", {})
            x = float(raw_pos.get("x_val", 0.0))
            y = float(raw_pos.get("y_val", 0.0))
            z = float(raw_pos.get("z_val", 0.0))

            ground_clearance = getattr(
                adapter,
                "_ground_clearance",
                {},
            ).get(vehicle_name)
            if refresh_clearance:
                reading = client.get_distance_sensor_data(
                    distance_sensor,
                    vehicle_name,
                ) or {}
                try:
                    distance = float(reading.get("distance"))
                    maximum = float(
                        reading.get("max_distance", 100.0) or 100.0
                    )
                except (TypeError, ValueError):
                    distance = None
                    maximum = 100.0
                if distance is not None and 0.0 < distance < maximum * 0.95:
                    ground_clearance = round(distance, 3)
                    adapter._ground_clearance[vehicle_name] = ground_clearance

            return (
                [round(x, 2), round(y, 2), round(z, 2)],
                z < -1.0,
                100.0,
                ground_clearance,
            )
        except Exception:
            _drop_client(vehicle_name, client)
            raise

    futures = {
        vehicle: adapter._telemetry_pool.submit(_read_one, vehicle)
        for vehicle in vehicles
    }
    samples = {}
    for vehicle, future in futures.items():
        try:
            samples[vehicle] = future.result(timeout=2.5)
        except Exception as exc:
            logger.debug("Parallel AirSim telemetry failed for %s: %s", vehicle, exc)
    return samples


def _sync_airsim_fleet_to_world(
    adapter,
    fallback_state=None,
    refresh_clearance: bool = True,
) -> bool:
    """Replace UAV robots with the real AirSim vehicle inventory and positions."""
    if not state.world_model:
        return False
    client = getattr(adapter, "_client", None)
    if not client:
        return False

    vehicles = list(getattr(adapter, "_vehicle_names", []) or [])
    if not vehicles:
        try:
            vehicles = list(client.list_vehicles() or [])
        except Exception:
            vehicles = []
    primary = getattr(adapter, "_vehicle_name", "")
    if primary and primary not in vehicles:
        vehicles.insert(0, primary)
    vehicles = sorted([str(v) for v in vehicles if str(v).strip()], key=_vehicle_sort_key)
    if not vehicles:
        return False
    state._airsim_pool_vehicle_count = len(vehicles)
    active_count = max(
        1,
        min(int(getattr(state, "_desired_airsim_fleet_count", 1)), len(vehicles)),
    )
    vehicles = vehicles[:active_count]
    parallel_samples = _parallel_airsim_fleet_samples(
        adapter,
        vehicles,
        refresh_clearance=refresh_clearance,
    )

    existing = state.world_model.get_world_state().get("robots", {})
    robots = {}
    for index, vehicle in enumerate(vehicles):
        robot_id = f"UAV_{index + 1}"
        try:
            parsed = parallel_samples.get(vehicle)
            if parsed is None:
                parsed = _state_from_airsim_raw(
                    adapter,
                    vehicle,
                    fallback_state=fallback_state,
                    refresh_clearance=refresh_clearance,
                )
        except Exception as exc:
            logger.debug("AirSim fleet state read failed for %s: %s", vehicle, exc)
            parsed = None
        if not parsed:
            continue
        position, in_air, battery, ground_clearance = parsed
        current = existing.get(robot_id, {})
        status = (
            "executing"
            if state.is_robot_executing(robot_id)
            else ("airborne" if in_air else "idle")
        )
        robots[robot_id] = {
            "robot_type": "UAV",
            "position": position,
            "battery": battery,
            "status": status,
            "in_air": in_air,
            "armed": True,
            "source": "airsim",
            "airsim_vehicle": vehicle,
            "ground_clearance": ground_clearance,
            "sensor_status": {
                "camera": True,
                "lidar": True,
                "distance": ground_clearance is not None,
                "imu": True,
                "gps": True,
            },
        }

    if not robots:
        return False

    non_uav = {
        rid: data
        for rid, data in existing.items()
        if not str(rid).upper().startswith("UAV_")
    }
    state.world_model._state["robots"] = {**non_uav, **robots}
    state.world_model._state["timestamp"] = time.time()

    live_ids = set(robots.keys())
    for robot_id in live_ids:
        if robot_id not in state.robot_registries:
            reg, _ = _build_robot_registry(robot_id, "UAV")
            state.robot_registries[robot_id] = reg
    for robot_id in list(state.robot_registries.keys()):
        if str(robot_id).upper().startswith("UAV_") and robot_id not in live_ids:
            state.robot_registries.pop(robot_id, None)
    if state.runtime:
        state.runtime._robot_registries = state.robot_registries
        state.runtime._executor._robot_registries = state.robot_registries

    if state.current_robot not in live_ids:
        state.current_robot = sorted(live_ids, key=_vehicle_sort_key)[0]

    signature = tuple((rid, data["airsim_vehicle"]) for rid, data in sorted(robots.items()))
    if getattr(state, "_airsim_fleet_signature", None) != signature:
        state._airsim_fleet_signature = signature
        logger.info("AirSim fleet synced: %s", ", ".join(f"{rid}={data['airsim_vehicle']}" for rid, data in sorted(robots.items())))
        emit("skill_catalog", _get_skill_catalog())
        emit("system_status", _get_system_status())
    return True
_telemetry_handle = None  # spawn_task 句柄，停机期 cancel


def stop_telemetry_sync() -> None:
    global _telemetry_handle
    if _telemetry_handle is not None:
        _telemetry_handle.cancel()
        _telemetry_handle = None


def _start_telemetry_sync():
    """后台持续读取仿真遥测数据，同步到 WorldModel 并推送前端。"""
    initial_sim_adapter = os.getenv("SIM_ADAPTER", "mock").lower()
    default_position_hz = 30.0 if initial_sim_adapter == "mock" else (10.0 if initial_sim_adapter in ("airsim", "airsim_physics") else 2.0)
    try:
        position_hz = float(
            os.getenv("AEROWEAVER_MOCK_TELEMETRY_HZ" if initial_sim_adapter == "mock" else "AIRSIM_TELEMETRY_HZ", str(default_position_hz))
        )
    except (TypeError, ValueError):
        position_hz = default_position_hz
    try:
        clearance_hz = float(os.getenv("AIRSIM_CLEARANCE_HZ", "2"))
    except (TypeError, ValueError):
        clearance_hz = 2.0
    position_hz = max(1.0, min(position_hz, 30.0))
    clearance_hz = max(0.5, min(clearance_hz, position_hz))
    position_interval = 1.0 / position_hz
    clearance_interval = 1.0 / clearance_hz

    _tick_state = {"reconnect_attempts": 0, "last_clearance_refresh": 0.0}
    _MAX_RECONNECT_INTERVAL = 30  # 最大重连间隔(秒)

    def _sync_once() -> float:
        """执行一次遥测 tick（同步体），返回距下一个 tick 的秒数。

        阻塞语义保持不变：适配器 RPC 读取与重连退避（time.sleep(wait)）都在
        asyncio.to_thread 的工作线程里执行；各分支返回值对齐原 while 循环的
        continue/睡眠语义（重连分支 0.0 = 立即进入下一 tick）。
        """
        from adapters.adapter_manager import get_adapter

        loop_started = time.monotonic()
        # The UI can switch between mock and AirSim after startup.
        sim_adapter = os.getenv("SIM_ADAPTER", "mock").lower()

        # Adapter switches must not retain the previous backend's cadence.
        try:
            current_hz = float(os.getenv("AEROWEAVER_MOCK_TELEMETRY_HZ", "30")) if sim_adapter == "mock" else float(os.getenv("AIRSIM_TELEMETRY_HZ", "10"))
        except ValueError:
            current_hz = 30.0 if sim_adapter == "mock" else 10.0
        position_interval = 1.0 / max(1.0, min(current_hz, 30.0))

        try:
            if getattr(state, "adapter_restarting", False):
                _tick_state["reconnect_attempts"] = 0
                return position_interval
            adapter = get_adapter()
            if adapter and not _adapter_connected(adapter):
                # mavsdk_server 可能崩了，尝试自动重连
                _tick_state["reconnect_attempts"] += 1
                attempts = _tick_state["reconnect_attempts"]
                wait = min(5 * attempts, _MAX_RECONNECT_INTERVAL)
                if attempts <= 3 or attempts % 10 == 0:
                    logger.warning(f"Adapter ?????{wait}?????{attempts}???...")
                    state.push_log("warning", f"?? Adapter ????????? (?{attempts}?)...")
                time.sleep(wait)
                conn_str = ""
                timeout = 15
                if sim_adapter in ("airsim", "airsim_physics", "mavsdk"):
                    conn_str = f"{os.getenv('AIRSIM_HOST', '127.0.0.1')}:{os.getenv('AIRSIM_PORT', '41451')}"
                elif sim_adapter == "px4":
                    conn_str = os.getenv("PX4_MAVSDK_URL", "udp://:14540")
                    timeout = int(os.getenv("PX4_CONNECT_TIMEOUT", "60"))
                elif sim_adapter == "gazebo_direct":
                    conn_str = os.getenv("GAZEBO_DIRECT_CONNECTION", "")
                with _adapter_reconnect_lock:
                    if getattr(state, "adapter_restarting", False) or get_adapter() is not adapter:
                        _tick_state["reconnect_attempts"] = 0
                        return 0.0
                    if _adapter_connected(adapter):
                        ok = True
                    else:
                        ok = adapter.connect(connection_str=conn_str, timeout=timeout) if conn_str else adapter.connect(timeout=timeout)
                if ok:
                    logger.info("Adapter ??????")
                    state.push_log("success", "? Adapter ??????")
                    _tick_state["reconnect_attempts"] = 0
                return 0.0
            if adapter and _adapter_connected(adapter):
                _tick_state["reconnect_attempts"] = 0
                if sim_adapter in ("airsim", "airsim_physics"):
                    now = time.monotonic()
                    refresh_clearance = (
                        now - _tick_state["last_clearance_refresh"] >= clearance_interval
                    )
                    if refresh_clearance:
                        _tick_state["last_clearance_refresh"] = now
                    if _sync_airsim_fleet_to_world(
                        adapter,
                        refresh_clearance=refresh_clearance,
                    ):
                        emit("world_state", state.get_world_snapshot())
                        elapsed = time.monotonic() - loop_started
                        return max(0.0, position_interval - elapsed)

                if sim_adapter in ("mock", "afsim"):
                    get_snapshot = getattr(adapter, "get_robot_snapshot", None)
                    fleet = get_snapshot() if callable(get_snapshot) else {}
                    available = state.world_model.get_world_state().get("robots", {})
                    update = {"robots": {}}
                    if sim_adapter == "afsim" and getattr(adapter, "sim_alive", lambda: False)():
                        # Sensing and BDA precede tasking: keep the same authoritative
                        # target snapshot available to both the briefing and the UI.
                        from sead.runtime import _engagements_snapshot, _targets_snapshot
                        update["targets"] = _targets_snapshot(adapter)
                        # 交战投影（谁在打谁+相位）：与 targets 同源同拍，态势页画瞄线。
                        update["engagements"] = _engagements_snapshot(adapter)
                    if sim_adapter == "afsim":
                        # Surface end-of-run explicitly: AFSIM purges the world at
                        # end_time, so a frozen map without this flag just looks stale.
                        sim_status = getattr(adapter, "sim_status", None)
                        if callable(sim_status):
                            update["sim"] = sim_status()
                    for robot_id, telemetry in fleet.items():
                        if robot_id not in available:
                            continue
                        raw_battery = float(telemetry.get("battery", 1.0))
                        battery = raw_battery * 100.0 if raw_battery <= 1.0 else raw_battery
                        moving = bool(telemetry.get("moving", False))
                        in_air = bool(telemetry.get("in_air", False))
                        update["robots"][robot_id] = {
                            "battery": round(max(0.0, min(100.0, battery)), 1),
                            "position": [round(float(value), 2) for value in telemetry.get("position", [0, 0, 0])[:3]],
                            "in_air": in_air,
                            "velocity": list(telemetry.get("velocity", [0, 0, 0])),
                            # Body heading (compass degrees) from the AFSIM bridge drives the map
                            # icon rotation; speed lets the frontend hold course when parked.
                            "heading_deg": float(telemetry.get("heading_deg") or 0.0),
                            "speed_mps": float(telemetry.get("speed_mps") or 0.0),
                            "altitude_m": float(telemetry.get("altitude_m")) if telemetry.get("altitude_m") is not None else None,
                            "lat_deg": float(telemetry.get("lat_deg")) if telemetry.get("lat_deg") is not None else None,
                            "lon_deg": float(telemetry.get("lon_deg")) if telemetry.get("lon_deg") is not None else None,
                            "status": "executing" if moving or state.is_robot_executing(robot_id) else ("airborne" if in_air else "idle"),
                            # A roster-based adapter (AFSIM SEAD) also reports the role and whether the
                            # platform is still in the simulation; other adapters leave both at the default.
                            "role": str(telemetry.get("role") or ""),
                            "alive": bool(telemetry.get("alive", True)),
                            "platform_present": bool(telemetry.get("in_air", False)),
                        }
                    if update["robots"]:
                        state.world_model.update_world_state(update)
                        emit("world_state", state.get_world_snapshot())
                        if sim_adapter == "afsim":
                            alive_ids = [
                                rid for rid, info in update["robots"].items()
                                if info.get("alive", True)
                            ]
                            changed, active_links = state.agent_contexts.prune_dead_links(alive_ids)
                            if changed:
                                emit("uav_comm_links", {"mission_id": "", "links": active_links})
                    elapsed = time.monotonic() - loop_started
                    return max(0.0, position_interval - elapsed)

                st = adapter.get_state()
                robot_id = "UAV_1"
                update = {"robots": {robot_id: {}}}

                if st.battery_percent > 0:
                    raw = st.battery_percent
                    # MAVSDK remaining_percent: 通常 0-100
                    # 但 PX4 SITL 有时返回异常值, 做多层兜底
                    if raw > 100:
                        pct = raw / 100.0   # 可能是 0-10000 的万分比
                        if pct > 100:
                            pct = 100.0     # 仍然超 100, 封顶
                    elif raw <= 1.0:
                        pct = raw * 100.0   # 0-1 范围, 转百分比
                    else:
                        pct = raw           # 正常 0-100
                    pct = max(0.0, min(100.0, round(pct, 1)))
                    update["robots"][robot_id]["battery"] = pct
                if st.position_ned:
                    p = st.position_ned
                    update["robots"][robot_id]["position"] = [round(p.north, 2), round(p.east, 2), round(p.down, 2)]
                # in_air 始终更新（执行期间 LLM 也需要知道飞行状态）
                update["robots"][robot_id]["in_air"] = st.in_air
                if not state.is_robot_executing(robot_id):
                    update["robots"][robot_id]["status"] = "airborne" if st.in_air else "idle"

                state.world_model.update_world_state(update)
                emit("world_state", state.get_world_snapshot())
        except Exception:
            pass
        elapsed = time.monotonic() - loop_started
        return max(0.0, position_interval - elapsed)

    async def telemetry_loop():
        while state.initialized:
            interval = await asyncio.to_thread(_sync_once)
            # 重连分支返回 0.0：垫一个下限避免热旋转（原 continue 语义为立即下一 tick）
            await asyncio.sleep(max(0.05, interval))

    global _telemetry_handle
    from app.compat.loop import spawn_task

    _telemetry_handle = spawn_task(telemetry_loop(), name="telemetry-sync")
    state.push_log(
        "info",
        (
            f"Telemetry synchronization started "
            f"({position_hz:g}Hz position, {clearance_hz:g}Hz distance/status)"
        ),
    )


def _start_passive_perception():
    """启动被动感知引擎：定期 VLM 分析摄像头画面，更新 WorldModel。"""
    try:
        from perception.passive_perception import PassivePerception
        from perception.vlm_analyzer import get_analyzer, init_analyzer
        from skills.perception_skills import set_passive_perception
        from adapters.adapter_manager import get_adapter as _get_adapter_fn

        analyzer = get_analyzer()
        if analyzer is None:
            analyzer = init_analyzer()

        engine = PassivePerception(
            adapter_getter=_get_adapter_fn,
            world_model=state.world_model,
            vlm_analyzer=analyzer,
            socketio=emit_proxy,
            interval_seconds=8.0,  # 每 8 秒分析一次（避免 VLM API 过载）
        )
        engine.start()
        set_passive_perception(engine)
        state.push_log("info", "👁️ 被动感知引擎已启动 (8s/次)")
        logger.info("被动感知引擎已启动")
    except Exception as e:
        logger.warning(f"被动感知引擎启动失败: {e}")
        state.push_log("warn", f"⚠️ 被动感知引擎未启动: {e}")
