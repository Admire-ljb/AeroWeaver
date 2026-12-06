"""AirSim 相机流 / Gazebo 传感器桥推送（server.py L86-106, L232-448, L1500-1931 平移）。"""

import base64
import logging
import os
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

from app.state import state
from app.compat.emit import emit

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

AIRSIM_CAMERA_RELAY_URL = os.getenv(
    "AIRSIM_CAMERA_RELAY_URL",
    "http://127.0.0.1:8765",
).rstrip("/")
AIRSIM_CAMERA_RELAY_ENABLED = (
    os.getenv("AIRSIM_CAMERA_RELAY_ENABLED", "false").strip().lower()
    in {"1", "true", "yes", "on"}
    and bool(AIRSIM_CAMERA_RELAY_URL)
)
AIRSIM_RELAY_CHANNELS = frozenset(
    {"scene", "front", "rear", "left", "right", "down"}
)

_AIRSIM_CAMERA_STREAM_STARTED = False


def _pixel_streaming_config() -> dict:
    """Return the camera relay settings exposed by adapter-status."""
    return {
        "enabled": bool(AIRSIM_CAMERA_RELAY_ENABLED),
        "relay_url": AIRSIM_CAMERA_RELAY_URL if AIRSIM_CAMERA_RELAY_ENABLED else "",
        "channels": sorted(AIRSIM_RELAY_CHANNELS),
    }

AIRSIM_CAMERA_CANDIDATES = {
    "front": [os.getenv("AIRSIM_CAMERA_FRONT"), "0", "front_center", "front", "cam_front", "CameraFront", "FPV", "fpv"],
    "right": [os.getenv("AIRSIM_CAMERA_RIGHT"), "1", "front_right", "right", "cam_right", "CameraRight"],
    "left": [os.getenv("AIRSIM_CAMERA_LEFT"), "2", "front_left", "left", "cam_left", "CameraLeft"],
    "down": [os.getenv("AIRSIM_CAMERA_DOWN"), "3", "bottom_center", "bottom", "down", "cam_down", "CameraDown"],
    "rear": [os.getenv("AIRSIM_CAMERA_REAR"), "4", "back_center", "rear", "back", "cam_rear", "cam_back", "CameraRear", "CameraBack"],
}
AIRSIM_SCENE_CAMERA_CANDIDATES = [
    os.getenv("AIRSIM_SCENE_CAMERA"),
    os.getenv("AIRSIM_EXTERNAL_CAMERA"),
    "OverviewCamera",
    "overview",
    "global",
    "scene",
    "Scene",
    "external",
    "0",
]
_RESOLVED_AIRSIM_CAMERAS = {}
_RESOLVED_AIRSIM_SCENE_CAMERA = None
_LATEST_AIRSIM_FRAMES = {}
_LATEST_AIRSIM_SCENE = None
_LATEST_AIRSIM_FRAME_LOCK = threading.RLock()


def _camera_candidates(direction: str) -> list[str]:
    key = str(direction or "front").lower()
    raw_candidates = AIRSIM_CAMERA_CANDIDATES.get(key, AIRSIM_CAMERA_CANDIDATES["front"])
    seen = set()
    out = []
    resolved = _RESOLVED_AIRSIM_CAMERAS.get(key)
    for name in [resolved, *raw_candidates]:
        if name is None:
            continue
        name = str(name).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out or ["0"]


def _camera_name_for(direction: str) -> str:
    return _camera_candidates(direction)[0]


def _scene_camera_candidates() -> list[str]:
    seen = set()
    out = []
    for name in [_RESOLVED_AIRSIM_SCENE_CAMERA, *AIRSIM_SCENE_CAMERA_CANDIDATES]:
        if name is None:
            continue
        name = str(name).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out or ["0"]


def _airsim_image_to_jpeg_payload(
    response,
    camera_id: str,
    jpeg_quality: int = 92,
    max_width: Optional[int] = None,
    max_height: Optional[int] = None,
):
    import cv2
    import numpy as np

    h = int(response.get("height", 0) or 0)
    w = int(response.get("width", 0) or 0)
    data = response.get("image_data_uint8") or response.get("image_data", b"")
    if isinstance(data, str):
        data = base64.b64decode(data)
    elif isinstance(data, list):
        data = bytes(data)
    if h <= 0 or w <= 0 or not data or len(data) < h * w * 3:
        return None
    img = np.frombuffer(data, dtype=np.uint8)[:h * w * 3].reshape(h, w, 3)
    if max_width or max_height:
        scale = 1.0
        if max_width:
            scale = min(scale, float(max_width) / float(w))
        if max_height:
            scale = min(scale, float(max_height) / float(h))
        if 0 < scale < 1.0:
            next_w = max(1, int(w * scale))
            next_h = max(1, int(h * scale))
            img = cv2.resize(img, (next_w, next_h), interpolation=cv2.INTER_AREA)
            h, w = next_h, next_w
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_quality)])
    if not ok:
        return None
    return {
        "image": base64.b64encode(buf.tobytes()).decode("ascii"),
        "width": w,
        "height": h,
        "fps": 10.0,
        "camera_id": str(camera_id),
    }


def _airsim_fetch_image(
    rpc_client,
    camera_id: str,
    vehicle_name: str = "",
    external: bool = False,
    jpeg_quality: int = 92,
    max_width: Optional[int] = None,
    max_height: Optional[int] = None,
):
    responses = rpc_client.sim_get_images([{
        "camera_name": camera_id,
        "image_type": 0,
        "pixels_as_float": False,
        "compress": False,
    }], vehicle_name=vehicle_name, external=external)
    if not responses:
        return None
    return _airsim_image_to_jpeg_payload(
        responses[0],
        camera_id,
        jpeg_quality=jpeg_quality,
        max_width=max_width,
        max_height=max_height,
    )


def _fetch_airsim_scene_camera(
    rpc_client,
    jpeg_quality: int = 85,
    max_width: Optional[int] = None,
    max_height: Optional[int] = None,
):
    global _RESOLVED_AIRSIM_SCENE_CAMERA

    for camera_id in _scene_camera_candidates():
        try:
            result = _airsim_fetch_image(
                rpc_client,
                camera_id,
                vehicle_name="",
                external=True,
                jpeg_quality=jpeg_quality,
                max_width=max_width,
                max_height=max_height,
            )
        except Exception:
            continue
        if result:
            if _RESOLVED_AIRSIM_SCENE_CAMERA != camera_id:
                _RESOLVED_AIRSIM_SCENE_CAMERA = camera_id
                logger.info(f"AirSim scene camera resolved: {camera_id}")
            result.update({
                "view": "scene",
                "source": "airsim_external",
                "external": True,
            })
            return result
    return None


def _clamped_int(value, default: int, min_value: int, max_value: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(min_value, min(max_value, parsed))


def _jpeg_bytes_from_payload(payload: Optional[dict]) -> Optional[bytes]:
    if not payload or not payload.get("image"):
        return None
    try:
        return base64.b64decode(payload["image"])
    except Exception:
        return None


def _cache_airsim_camera(direction: str, payload: dict) -> None:
    if not direction or not payload:
        return
    with _LATEST_AIRSIM_FRAME_LOCK:
        cached = dict(payload)
        cached["cached_at"] = time.time()
        _LATEST_AIRSIM_FRAMES[str(direction).lower()] = cached


def _get_cached_airsim_camera(direction: str, max_age: float = 3.0) -> Optional[dict]:
    with _LATEST_AIRSIM_FRAME_LOCK:
        payload = _LATEST_AIRSIM_FRAMES.get(str(direction or "front").lower())
        if not payload:
            return None
        if time.time() - float(payload.get("cached_at", 0.0)) > max_age:
            return None
        return dict(payload)


def _cache_airsim_scene(payload: dict) -> None:
    global _LATEST_AIRSIM_SCENE
    if not payload:
        return
    with _LATEST_AIRSIM_FRAME_LOCK:
        cached = dict(payload)
        cached["cached_at"] = time.time()
        _LATEST_AIRSIM_SCENE = cached


def _get_cached_airsim_scene(max_age: float = 8.0) -> Optional[dict]:
    with _LATEST_AIRSIM_FRAME_LOCK:
        if not _LATEST_AIRSIM_SCENE:
            return None
        if time.time() - float(_LATEST_AIRSIM_SCENE.get("cached_at", 0.0)) > max_age:
            return None
        return dict(_LATEST_AIRSIM_SCENE)

def _start_airsim_camera_stream():
    """Push AirSim camera frames using the same WebSocket payload as Gazebo."""
    global _AIRSIM_CAMERA_STREAM_STARTED
    if _AIRSIM_CAMERA_STREAM_STARTED:
        return
    if AIRSIM_CAMERA_RELAY_ENABLED:
        logger.info(
            "AirSim browser camera feed uses local relay at %s; "
            "legacy cross-host raw-frame polling is disabled",
            AIRSIM_CAMERA_RELAY_URL,
        )
        return

    _AIRSIM_CAMERA_STREAM_STARTED = True
    stream_interval = max(0.05, float(os.getenv("AIRSIM_CAMERA_STREAM_INTERVAL", "0.25")))
    scene_interval = max(0.5, float(os.getenv("AIRSIM_SCENE_STREAM_INTERVAL", "3.0")))
    camera_quality = _clamped_int(os.getenv("AIRSIM_SOCKET_JPEG_QUALITY"), 75, 35, 95)
    camera_max_width = _clamped_int(os.getenv("AIRSIM_SOCKET_MAX_WIDTH"), 960, 160, 2560)
    camera_max_height = _clamped_int(os.getenv("AIRSIM_SOCKET_MAX_HEIGHT"), 540, 120, 1440)
    scene_quality = _clamped_int(os.getenv("AIRSIM_SOCKET_SCENE_JPEG_QUALITY"), 75, 35, 95)
    scene_max_width = _clamped_int(os.getenv("AIRSIM_SOCKET_SCENE_MAX_WIDTH"), 1280, 160, 3840)
    scene_max_height = _clamped_int(os.getenv("AIRSIM_SOCKET_SCENE_MAX_HEIGHT"), 720, 120, 2160)

    def _airsim_stream_loop():
        from adapters.adapter_manager import get_adapter

        logger.info("AirSim camera stream thread started with camera-id probing")
        fail_count = 0
        frame_counter = 0
        last_scene_emit = 0.0
        _cached_frames = {}
        _cam_rpc = None

        def _fetch_one_camera(rpc_client, cam_id, vehicle):
            try:
                return _airsim_fetch_image(
                    rpc_client,
                    cam_id,
                    vehicle_name=vehicle,
                    jpeg_quality=camera_quality,
                    max_width=camera_max_width,
                    max_height=camera_max_height,
                )
            except Exception:
                pass
            return None

        def _fetch_direction_camera(rpc_client, direction, vehicle):
            for cam_id in _camera_candidates(direction):
                result = _fetch_one_camera(rpc_client, cam_id, vehicle)
                if result:
                    if _RESOLVED_AIRSIM_CAMERAS.get(direction) != cam_id:
                        _RESOLVED_AIRSIM_CAMERAS[direction] = cam_id
                        logger.info(f"AirSim camera resolved: {direction} -> {cam_id}")
                    return result
            return None

        while state.initialized:
            try:
                adapter = get_adapter()
                if not adapter or not getattr(adapter, '_connected', False):
                    time.sleep(1)
                    continue

                if _cam_rpc is None:
                    try:
                        from adapters.airsim_rpc import AirSimDirectClient
                        ip = getattr(adapter, '_airsim_host', os.getenv('AIRSIM_HOST', '127.0.0.1'))
                        port = int(getattr(adapter, '_airsim_port', os.getenv('AIRSIM_PORT', '41451')))
                        _cam_rpc = AirSimDirectClient(ip, port, timeout=5)
                        if not _cam_rpc.connect():
                            raise ConnectionError(f"Cannot connect to AirSim camera RPC at {ip}:{port}")
                        logger.info(f"AirSim camera RPC connected: {ip}:{port}")
                    except Exception as ce:
                        logger.warning(f"AirSim camera RPC failed, using main client: {ce}")
                        _cam_rpc = getattr(adapter, '_client', None)

                rpc_client = _cam_rpc or getattr(adapter, '_client', None)
                if not rpc_client:
                    time.sleep(1)
                    continue

                frame_counter += 1
                cameras_payload = {}
                vehicle = getattr(adapter, '_vehicle_name', '')

                active_dirs = ["front"]
                other_dirs = [d for d in AIRSIM_CAMERA_CANDIDATES.keys() if d != "front"]
                if other_dirs and frame_counter % 5 == 0:
                    active_dirs.append(other_dirs[(frame_counter // 5) % len(other_dirs)])

                for direction in active_dirs:
                    result = _fetch_direction_camera(rpc_client, direction, vehicle)
                    if result:
                        cameras_payload[direction] = result
                        _cached_frames[direction] = result
                        _cache_airsim_camera(direction, result)

                for direction in AIRSIM_CAMERA_CANDIDATES.keys():
                    if direction not in cameras_payload and direction in _cached_frames:
                        cameras_payload[direction] = _cached_frames[direction]

                if cameras_payload:
                    emit("sensor_cameras", cameras_payload)
                    if "front" in cameras_payload:
                        emit("sensor_camera", cameras_payload["front"])
                    fail_count = 0
                else:
                    fail_count += 1
                    if fail_count == 1:
                        logger.warning("AirSim camera returned no data while probing camera ids")

                now_ts = time.time()
                if now_ts - last_scene_emit >= scene_interval:
                    scene_payload = _fetch_airsim_scene_camera(
                        rpc_client,
                        jpeg_quality=scene_quality,
                        max_width=scene_max_width,
                        max_height=scene_max_height,
                    )
                    if scene_payload:
                        _cache_airsim_scene(scene_payload)
                        emit("sensor_scene", scene_payload)
                        last_scene_emit = now_ts

            except Exception as e:
                logger.debug(f"AirSim camera stream error: {e}")

            _lidar_counter = getattr(_airsim_stream_loop, "_lc", 0) + 1
            _airsim_stream_loop._lc = _lidar_counter
            if _lidar_counter % 15 != 0:
                time.sleep(stream_interval)
                continue
            try:
                import math
                depth_cameras = {
                    _camera_name_for("front"): 0,
                    _camera_name_for("right"): 90,
                    _camera_name_for("left"): -90,
                    _camera_name_for("rear"): 180,
                }
                max_range = 100.0
                num_bins = 360
                ranges = [max_range] * num_bins

                for cam_id, yaw_deg in depth_cameras.items():
                    try:
                        depth_resp = rpc_client.sim_get_images([{
                            "camera_name": cam_id,
                            "image_type": 2,
                            "pixels_as_float": True,
                            "compress": False,
                        }], vehicle_name=vehicle)
                        if not depth_resp:
                            continue
                        dr = depth_resp[0]
                        dh = int(dr.get("height", 0) or 0)
                        dw = int(dr.get("width", 0) or 0)
                        depth_data = dr.get("image_data_float") or dr.get("image_data_uint8") or []
                        if not depth_data or dh == 0 or dw == 0:
                            continue
                        if isinstance(depth_data, list):
                            depth_arr = depth_data
                        else:
                            import struct
                            depth_arr = list(struct.unpack(f'{len(depth_data)//4}f', depth_data))
                        mid_row = dh // 2
                        row_start = mid_row * dw
                        row_end = row_start + dw
                        if row_end <= len(depth_arr):
                            row_depths = depth_arr[row_start:row_end]
                            fov = 90.0
                            for col_idx, depth in enumerate(row_depths):
                                if depth <= 0 or depth >= max_range:
                                    continue
                                col_frac = (col_idx - dw / 2) / (dw / 2)
                                angle_offset = col_frac * (fov / 2)
                                angle_deg = (yaw_deg + angle_offset) % 360
                                bin_idx = int(angle_deg) % num_bins
                                h_dist = depth * math.cos(math.radians(angle_offset))
                                if h_dist < ranges[bin_idx]:
                                    ranges[bin_idx] = round(h_dist, 2)
                    except Exception:
                        pass

                clean_ranges = [r if r < max_range else max_range for r in ranges]
                emit("sensor_lidar", {
                    "is_3d": False,
                    "ranges": clean_ranges,
                    "angle_min": -math.pi,
                    "angle_max": math.pi,
                    "angle_increment": 2 * math.pi / num_bins,
                    "range_min": 0.1,
                    "range_max": max_range,
                    "count": num_bins,
                    "fps": 5.0,
                })
            except Exception as lidar_e:
                if fail_count < 2:
                    logger.warning(f"AirSim depth-image LiDAR failed: {lidar_e}")

            time.sleep(stream_interval)

    t = threading.Thread(target=_airsim_stream_loop, daemon=True, name="airsim-camera-stream")
    t.start()
    state.push_log("info", "AirSim camera stream started; use Sensor/visible-light to view frames")
def _start_sensor_bridge():
    """启动 Gazebo 传感器桥接，开始推送相机和雷达数据到前端。"""
    def _init_bridge():
        try:
            from sim.gz_sensor_bridge import GzSensorBridge
            from skills.perception_skills import set_sensor_bridge

            # 从 start.py 传入的环境变量读取 world 名
            world = os.environ.get("PX4_GZ_WORLD", "urban_rescue")
            model = os.environ.get("PX4_SIM_MODEL", "x500_lidar_2d_cam") + "_0"
            bridge = GzSensorBridge(model_name=model, world_name=world)

            if bridge.start():
                state.sensor_bridge = bridge
                set_sensor_bridge(bridge)
                state.push_log("success", f"📷 传感器桥接启动 (world={world}, model={model})")
                logger.info("开始启动传感器数据推送线程...")
                # 启动数据推送线程
                try:
                    _start_sensor_stream()
                    logger.info("传感器数据推送线程启动成功")
                except Exception as e:
                    logger.error(f"传感器数据推送线程启动失败: {e}", exc_info=True)

                # 生成 BODY.md (身体认知文档)
                _generate_body_md()

                # 启动感知守护线程
                _start_perception_daemon()
            else:
                state.push_log("warn", "传感器桥接启动失败（Gazebo 可能未运行）")

        except ImportError as e:
            state.push_log("warn", f"传感器桥接不可用: {e}")
            logger.error(f"传感器桥接导入失败: {e}", exc_info=True)
        except Exception as e:
            state.push_log("warn", f"传感器桥接异常: {e}")
            logger.error(f"传感器桥接异常: {e}", exc_info=True)

    def _generate_body_md():
        """生成 BODY.md 身体认知文档。"""
        try:
            from robot_profile.body_generator import generate_body_md
            from adapters.adapter_manager import get_adapter
            adapter = get_adapter()
            skill_reg = None
            for rid, reg in state.robot_registries.items():
                skill_reg = reg
                break
            generate_body_md(
                adapter=adapter,
                sensor_bridge=state.sensor_bridge,
                skill_registry=skill_reg,
            )
            state.push_log("info", "BODY.md 身体认知文档已生成")
        except Exception as e:
            logger.warning("BODY.md 生成失败: %s", e)

    def _start_perception_daemon():
        """启动感知守护线程。"""
        try:
            from perception.daemon import init_daemon
            from adapters.adapter_manager import get_adapter
            adapter = get_adapter()
            daemon = init_daemon(
                sensor_bridge=state.sensor_bridge,
                adapter=adapter,
                update_interval=3.0,
            )
            state.push_log("info", "感知守护线程已启动 (3s 间隔)")
        except Exception as e:
            logger.warning("感知守护线程启动失败: %s", e)
            state.push_log("warn", f"感知守护线程启动失败: {e}")

    def _spawn_camera_dynamic(world: str):
        """动态 spawn OakD-Lite 相机到 Gazebo 世界"""
        try:
            import subprocess

            logger.info(f"开始动态 spawn 相机到 world={world}")

            # 用 SDF 文件 spawn（避免引号转义问题）
            sdf_file = os.path.join(_BACKEND_DIR, "config", "camera_spawn.sdf")
            with open(sdf_file, "r") as f:
                sdf_content = f.read()

            cmd = [
                "gz", "service",
                "-s", f"/world/{world}/create",
                "--reqtype", "gz.msgs.EntityFactory",
                "--reptype", "gz.msgs.Boolean",
                "--timeout", "5000",
                "--req", f'sdf: "{sdf_content}"'
            ]
            logger.info(f"执行 gz service spawn 相机")
            result = subprocess.run(cmd, capture_output=True, timeout=15)
            logger.info(f"spawn 结果: rc={result.returncode}, stdout={result.stdout.decode()}, stderr={result.stderr.decode()}")
            if result.returncode == 0 and b"true" in result.stdout:
                state.push_log("success", "📷 OakD-Lite 相机已动态 spawn 到世界")
            else:
                state.push_log("warn", f"相机 spawn 失败: rc={result.returncode} {result.stderr.decode()}")

        except Exception as e:
            logger.error(f"相机 spawn 异常: {e}", exc_info=True)
            state.push_log("warn", f"相机 spawn 异常: {e}")

    # 延迟 15 秒等 Gazebo + PX4 完全启动
    def _delayed_init():
        time.sleep(15)
        _init_bridge()

    t = threading.Thread(target=_delayed_init, daemon=True, name="sensor-bridge-init")
    t.start()


def _start_sensor_stream():
    """后台线程：周期性推送 4 相机 + 激光雷达数据到前端 WebSocket。"""
    import base64
    import cv2
    import math

    DIRECTIONS = ["front", "rear", "left", "right", "down"]

    def _stream_loop():
        while state.initialized and state.sensor_bridge and state.sensor_bridge.is_running:
            try:
                bridge = state.sensor_bridge

                # ── 4 相机帧 ──
                cameras_payload = {}
                for d in DIRECTIONS:
                    img = bridge.get_camera_image(d)
                    if img is not None:
                        _, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
                        b64 = base64.b64encode(buf.tobytes()).decode("ascii")
                        info = bridge.get_camera_info(d)
                        cameras_payload[d] = {
                            "image": b64,
                            "width": info["width"],
                            "height": info["height"],
                            "fps": round(info["fps"], 1),
                        }
                if cameras_payload:
                    emit("sensor_cameras", cameras_payload)

                # 兼容旧前端：也发 sensor_camera (front)
                if "front" in cameras_payload:
                    emit("sensor_camera", cameras_payload["front"])

                # ── 激光雷达 ──
                scan = bridge.get_lidar_scan()
                if scan is not None:
                    ranges = scan["ranges"]
                    rmax = scan["range_max"]
                    rmin = scan["range_min"]
                    v_count = scan.get("vertical_count", 1)
                    h_count = scan.get("count", len(ranges))
                    is_3d = scan.get("is_3d", False)

                    if is_3d and v_count > 1:
                        # 3D 点云: ranges 按 [h0v0, h0v1, ..., h0vN, h1v0, ...] 排列
                        # 每个水平角度有 v_count 个垂直采样
                        # 降采样水平方向到最多 180 线
                        h_step = max(1, h_count // 180)
                        v_angle_min = scan.get("vertical_angle_min", 0)
                        v_angle_max = scan.get("vertical_angle_max", 0)

                        # 提取每层的水平扫描
                        layers = []
                        for vi in range(v_count):
                            layer_ranges = []
                            for hi in range(0, h_count, h_step):
                                idx = hi * v_count + vi
                                if idx < len(ranges):
                                    r = ranges[idx]
                                    layer_ranges.append(
                                        round(r, 2) if (math.isfinite(r) and r >= rmin) else rmax
                                    )
                            layers.append(layer_ranges)

                        emit("sensor_lidar", {
                            "is_3d": True,
                            "layers": layers,
                            "h_count": len(layers[0]) if layers else 0,
                            "v_count": v_count,
                            "angle_min": scan["angle_min"],
                            "angle_max": scan["angle_max"],
                            "angle_increment": scan["angle_increment"] * h_step,
                            "v_angle_min": v_angle_min,
                            "v_angle_max": v_angle_max,
                            "range_min": rmin,
                            "range_max": rmax,
                            "count": len(layers[0]) if layers else 0,
                            "total_points": scan.get("total_points", len(ranges)),
                            "fps": round(bridge.get_lidar_info()["fps"], 1),
                        })
                    else:
                        # 2D 兼容模式
                        step = max(1, len(ranges) // 270)
                        actual_increment = scan["angle_increment"] * step
                        clean_ranges = [
                            round(r, 2) if (math.isfinite(r) and r >= rmin) else rmax
                            for r in ranges[::step]
                        ]
                        emit("sensor_lidar", {
                            "is_3d": False,
                            "ranges": clean_ranges,
                            "angle_min": scan["angle_min"],
                            "angle_max": scan["angle_max"],
                            "angle_increment": actual_increment,
                            "range_min": rmin,
                            "range_max": rmax,
                            "count": len(clean_ranges),
                            "fps": round(bridge.get_lidar_info()["fps"], 1),
                        })

            except Exception as e:
                logger.debug(f"传感器推送异常: {e}")

            time.sleep(0.1)  # 10 FPS

    t = threading.Thread(target=_stream_loop, daemon=True, name="sensor-stream")
    t.start()
    state.push_log("info", "传感器数据推送线程已启动（10Hz 4相机/雷达）")
