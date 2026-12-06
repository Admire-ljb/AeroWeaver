"""传感器路由（server.py L2992-3526 平移）。

含 MJPEG 相机/场景流、AirSim 相机中继代理、LiDAR 与底部测距。
flask 的 Response/stream_with_context 对应替换为 fastapi 的
Response/StreamingResponse（同步生成器由 Starlette 丢线程池迭代）。
"""

from __future__ import annotations

import base64
import logging
import os
import time
from typing import Optional

import requests
from fastapi import APIRouter, Query
from pydantic import BaseModel
from fastapi.responses import Response, StreamingResponse

logger = logging.getLogger(__name__)

from app.state import state
from app.services.sensor_streams import (
    AIRSIM_CAMERA_CANDIDATES,
    AIRSIM_CAMERA_RELAY_ENABLED,
    AIRSIM_CAMERA_RELAY_URL,
    AIRSIM_RELAY_CHANNELS,
    _airsim_fetch_image,
    _camera_candidates,
    _clamped_int,
    _fetch_airsim_scene_camera,
    _get_cached_airsim_camera,
    _get_cached_airsim_scene,
    _jpeg_bytes_from_payload,
    _RESOLVED_AIRSIM_CAMERAS,
)
from app.routers.common import jsonify

router = APIRouter()


class PixelStreamingViewRequest(BaseModel):
    robot_id: str = ""
    view: str = "front"


def _mjpeg_response(frame_getter, fps: int, name: str):
    delay = 1.0 / max(1, fps)

    def generate():
        while True:
            started = time.time()
            frame = None
            try:
                frame = frame_getter()
            except GeneratorExit:
                return
            except Exception as exc:
                logger.debug("%s MJPEG frame failed: %s", name, exc)

            if frame:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Cache-Control: no-cache\r\n"
                    b"Content-Length: " + str(len(frame)).encode("ascii") + b"\r\n\r\n" +
                    frame + b"\r\n"
                )

            elapsed = time.time() - started
            if elapsed < delay:
                time.sleep(delay - elapsed)

    return StreamingResponse(
        generate(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/sensor/status")
def api_sensor_status():
    """返回传感器桥接状态。"""
    if state.sensor_bridge:
        return jsonify(state.sensor_bridge.get_status())
    return jsonify({"running": False, "error": "传感器桥接未启动"})


def _relay_channel_or_404(channel: str):
    normalized = str(channel or "").strip().lower()
    return normalized if normalized in AIRSIM_RELAY_CHANNELS else None


def _relay_snapshot_response(channel: str):
    try:
        upstream = requests.get(
            f"{AIRSIM_CAMERA_RELAY_URL}/snapshot/{channel}.jpg",
            timeout=(3.0, 8.0),
        )
    except requests.RequestException as exc:
        logger.warning("AirSim camera relay snapshot failed: %s", exc)
        return Response(content="AirSim camera relay unavailable", status_code=502)
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("Content-Type", "image/jpeg"),
        headers={"Cache-Control": "no-store"},
    )


def _relay_stream_response(channel: str):
    try:
        upstream = requests.get(
            f"{AIRSIM_CAMERA_RELAY_URL}/stream/{channel}",
            stream=True,
            timeout=(3.0, None),
        )
        upstream.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("AirSim camera relay stream failed: %s", exc)
        return Response(content="AirSim camera relay unavailable", status_code=502)

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return StreamingResponse(
        generate(),
        media_type=upstream.headers.get(
            "Content-Type",
            "multipart/x-mixed-replace; boundary=frame",
        ),
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/sensor/relay/status")
def api_sensor_relay_status():
    if not AIRSIM_CAMERA_RELAY_ENABLED:
        return jsonify(ok=False, enabled=False, status_code=503)
    try:
        upstream = requests.get(
            f"{AIRSIM_CAMERA_RELAY_URL}/health",
            timeout=(2.0, 3.0),
        )
        payload = upstream.json()
        payload["enabled"] = True
        payload["relay_url"] = AIRSIM_CAMERA_RELAY_URL
        return jsonify(payload, upstream.status_code)
    except (requests.RequestException, ValueError) as exc:
        return jsonify(ok=False, enabled=True, error=str(exc), status_code=502)


@router.get("/api/sensor/relay/snapshot/{channel}")
def api_sensor_relay_snapshot(channel: str):
    normalized = _relay_channel_or_404(channel)
    if not normalized:
        return jsonify(error="unknown camera channel", status_code=404)
    return _relay_snapshot_response(normalized)


@router.get("/api/sensor/relay/stream/{channel}")
def api_sensor_relay_stream(channel: str):
    normalized = _relay_channel_or_404(channel)
    if not normalized:
        return jsonify(error="unknown camera channel", status_code=404)
    return _relay_stream_response(normalized)


@router.get("/api/sensor/camera")
def api_sensor_camera(
    view: Optional[str] = Query(default=None),
    direction: Optional[str] = Query(default=None),
    camera: Optional[str] = Query(default=None),
    camera_name: Optional[str] = Query(default=None),
    robot_id: Optional[str] = Query(default=None),
):
    """Return a JPEG snapshot for the requested camera direction."""
    import cv2

    view = (view or direction or "front").lower()
    explicit_camera = camera or camera_name

    from adapters.adapter_manager import get_adapter
    adapter = get_adapter()
    vehicle_for_robot = getattr(adapter, "vehicle_for_robot", None) if adapter else None
    vehicle = vehicle_for_robot(robot_id) if callable(vehicle_for_robot) else getattr(adapter, "_vehicle_name", "")
    relay_vehicle = vehicle_for_robot("UAV_1") if callable(vehicle_for_robot) else "Drone_1"
    use_relay = (
        AIRSIM_CAMERA_RELAY_ENABLED
        and view in AIRSIM_RELAY_CHANNELS
        and (not robot_id or vehicle == relay_vehicle)
    )

    if use_relay:
        return _relay_snapshot_response(view)

    if state.sensor_bridge:
        img = state.sensor_bridge.get_camera_image()
        if img is not None:
            _, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
            return Response(content=buf.tobytes(), media_type="image/jpeg")

    cached = _get_cached_airsim_camera(view) if not robot_id or vehicle == relay_vehicle else None
    cached_frame = _jpeg_bytes_from_payload(cached)
    if cached_frame:
        return Response(content=cached_frame, media_type="image/jpeg")

    client = getattr(adapter, "_client", None) if adapter else None
    if client:
        if view == "scene":
            try:
                payload = _fetch_airsim_scene_camera(
                    client,
                    jpeg_quality=92,
                    max_width=1920,
                    max_height=1080,
                )
            except Exception as exc:
                logger.debug("scene camera snapshot failed: %s", exc)
                payload = None
            frame = _jpeg_bytes_from_payload(payload)
            if frame:
                return Response(content=frame, media_type="image/jpeg")
        candidates = [explicit_camera] if explicit_camera else _camera_candidates(view)
        for camera_id in candidates:
            if not camera_id:
                continue
            try:
                payload = _airsim_fetch_image(
                    client,
                    camera_id,
                    vehicle_name=vehicle,
                    jpeg_quality=92,
                    max_width=1920,
                    max_height=1080,
                )
            except Exception as exc:
                logger.debug("camera snapshot candidate %s failed: %s", camera_id, exc)
                continue
            frame = _jpeg_bytes_from_payload(payload)
            if frame:
                _RESOLVED_AIRSIM_CAMERAS[view] = str(camera_id)
                return Response(content=frame, media_type="image/jpeg")

    if adapter and hasattr(adapter, 'get_image_base64'):
        candidates = [explicit_camera] if explicit_camera else _camera_candidates(view)
        for camera_id in candidates:
            if not camera_id:
                continue
            b64 = adapter.get_image_base64(camera_id)
            if b64:
                _RESOLVED_AIRSIM_CAMERAS[view] = str(camera_id)
                return Response(content=base64.b64decode(b64), media_type="image/jpeg")
    return Response(content="No camera available", status_code=503)


@router.get("/api/sensor/camera/stream")
def api_sensor_camera_stream(
    view: Optional[str] = Query(default=None),
    direction: Optional[str] = Query(default=None),
    camera: Optional[str] = Query(default=None),
    camera_name: Optional[str] = Query(default=None),
    robot_id: Optional[str] = Query(default=None),
    fps: Optional[str] = Query(default=None),
    quality: Optional[str] = Query(default=None),
    max_width: Optional[str] = Query(default=None),
    max_height: Optional[str] = Query(default=None),
):
    """Stream the requested camera as MJPEG. Browsers decode this with less React churn."""
    view = (view or direction or "front").lower()
    explicit_camera = camera or camera_name

    fps = _clamped_int(fps, int(os.getenv("AIRSIM_MJPEG_FPS", "8")), 1, 20)
    quality = _clamped_int(quality, int(os.getenv("AIRSIM_MJPEG_QUALITY", "75")), 35, 95)
    max_width = _clamped_int(max_width, int(os.getenv("AIRSIM_MJPEG_MAX_WIDTH", "960")), 160, 2560)
    max_height = _clamped_int(max_height, int(os.getenv("AIRSIM_MJPEG_MAX_HEIGHT", "540")), 120, 1440)

    from adapters.adapter_manager import get_adapter
    adapter = get_adapter()
    vehicle_for_robot = getattr(adapter, "vehicle_for_robot", None) if adapter else None
    vehicle = vehicle_for_robot(robot_id) if callable(vehicle_for_robot) else getattr(adapter, "_vehicle_name", "")
    relay_vehicle = vehicle_for_robot("UAV_1") if callable(vehicle_for_robot) else "Drone_1"
    use_relay = (
        AIRSIM_CAMERA_RELAY_ENABLED
        and view in AIRSIM_RELAY_CHANNELS
        and (not robot_id or vehicle == relay_vehicle)
    )
    if use_relay:
        return _relay_stream_response(view)

    rpc_client = None

    def _get_rpc_client():
        nonlocal rpc_client, adapter, vehicle
        if rpc_client:
            return rpc_client
        adapter = get_adapter()
        vehicle_for_robot = getattr(adapter, "vehicle_for_robot", None) if adapter else None
        vehicle = vehicle_for_robot(robot_id) if callable(vehicle_for_robot) else getattr(adapter, "_vehicle_name", "")
        if adapter:
            try:
                from adapters.airsim_rpc import AirSimDirectClient
                ip = getattr(adapter, '_airsim_host', os.getenv('AIRSIM_HOST', '127.0.0.1'))
                port = int(getattr(adapter, '_airsim_port', os.getenv('AIRSIM_PORT', '41451')))
                client = AirSimDirectClient(ip, port, timeout=5)
                if client.connect():
                    rpc_client = client
                    return rpc_client
            except Exception as exc:
                logger.debug("camera MJPEG direct RPC unavailable: %s", exc)
            rpc_client = getattr(adapter, '_client', None)
        return rpc_client

    def _frame_getter():
        cached = _get_cached_airsim_camera(view) if not robot_id or vehicle == relay_vehicle else None
        cached_frame = _jpeg_bytes_from_payload(cached)
        if cached_frame:
            return cached_frame

        if state.sensor_bridge:
            try:
                import cv2
                img = state.sensor_bridge.get_camera_image(view)
                if img is not None:
                    h, w = img.shape[:2]
                    scale = min(float(max_width) / float(w), float(max_height) / float(h), 1.0)
                    if scale < 1.0:
                        img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
                    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
                    if ok:
                        return buf.tobytes()
            except Exception as exc:
                logger.debug("sensor bridge MJPEG frame failed: %s", exc)

        client = _get_rpc_client()
        if not client:
            return None
        if view == "scene":
            try:
                payload = _fetch_airsim_scene_camera(
                    client,
                    jpeg_quality=quality,
                    max_width=max_width,
                    max_height=max_height,
                )
            except Exception as exc:
                logger.debug("scene camera MJPEG failed: %s", exc)
                payload = None
            frame = _jpeg_bytes_from_payload(payload)
            if frame:
                return frame
        candidates = [explicit_camera] if explicit_camera else _camera_candidates(view)
        for camera_id in candidates:
            if not camera_id:
                continue
            try:
                payload = _airsim_fetch_image(
                    client,
                    camera_id,
                    vehicle_name=vehicle,
                    jpeg_quality=quality,
                    max_width=max_width,
                    max_height=max_height,
                )
            except Exception as exc:
                logger.debug("camera MJPEG candidate %s failed: %s", camera_id, exc)
                continue
            frame = _jpeg_bytes_from_payload(payload)
            if frame:
                _RESOLVED_AIRSIM_CAMERAS[view] = str(camera_id)
                return frame
        return None

    return _mjpeg_response(_frame_getter, fps=fps, name=f"camera:{view}")


@router.post("/api/pixel-streaming/view")
def api_pixel_streaming_view(payload: PixelStreamingViewRequest = PixelStreamingViewRequest()):
    """Bind Unreal's streamed viewport to one UAV-mounted AirSim camera."""
    data = payload.model_dump()
    robot_id = str(data.get("robot_id") or state.current_robot or "UAV_1")
    view = str(data.get("view") or "front").lower()
    if view not in AIRSIM_CAMERA_CANDIDATES:
        return jsonify({"ok": False, "error": f"unknown camera view: {view}"}, 400)

    from adapters.adapter_manager import get_adapter
    adapter = get_adapter()
    client = getattr(adapter, "_client", None) if adapter else None
    vehicle_for_robot = getattr(adapter, "vehicle_for_robot", None) if adapter else None
    if not client or not callable(vehicle_for_robot):
        return jsonify({"ok": False, "error": "AirSim adapter unavailable"}, 503)

    vehicle = vehicle_for_robot(robot_id)
    origin = getattr(adapter, "_vehicle_spawn_poses", {}).get(vehicle, (0.0, 0.0, 0.0))
    last_error = None
    for camera_id in _camera_candidates(view):
        if not camera_id:
            continue
        try:
            info = client.sim_get_camera_info(camera_id, vehicle, False)
            local_pose = (info or {}).get("pose") or {}
            local_position = local_pose.get("position") or {}
            orientation = local_pose.get("orientation") or {}
            if not local_position or not orientation:
                continue
            global_pose = {
                "position": {
                    "x_val": float(origin[0]) + float(local_position.get("x_val", 0.0)),
                    "y_val": float(origin[1]) + float(local_position.get("y_val", 0.0)),
                    "z_val": float(origin[2]) + float(local_position.get("z_val", 0.0)),
                },
                "orientation": {
                    "w_val": float(orientation.get("w_val", 1.0)),
                    "x_val": float(orientation.get("x_val", 0.0)),
                    "y_val": float(orientation.get("y_val", 0.0)),
                    "z_val": float(orientation.get("z_val", 0.0)),
                },
            }
            if not client.sim_set_object_pose("ExternalCamera", global_pose, True):
                raise RuntimeError("AirSim rejected ExternalCamera pose")
            logger.info(
                "Pixel Streaming viewport: %s -> %s/%s at (%.2f, %.2f, %.2f)",
                robot_id,
                vehicle,
                view,
                global_pose["position"]["x_val"],
                global_pose["position"]["y_val"],
                global_pose["position"]["z_val"],
            )
            return jsonify({
                "ok": True,
                "robot_id": robot_id,
                "vehicle": vehicle,
                "view": view,
                "camera": camera_id,
                "pose": global_pose,
            })
        except Exception as exc:
            last_error = exc
    return jsonify({"ok": False, "error": str(last_error or "camera pose unavailable")}, 502)


@router.get("/api/sensor/scene")
def api_sensor_scene(
    quality: Optional[str] = Query(default=None),
    max_width: Optional[str] = Query(default=None),
    max_height: Optional[str] = Query(default=None),
):
    """Return a JPEG snapshot from an AirSim external/global scene camera."""
    if AIRSIM_CAMERA_RELAY_ENABLED:
        return _relay_snapshot_response("scene")

    from adapters.adapter_manager import get_adapter
    quality = _clamped_int(quality, int(os.getenv("AIRSIM_SCENE_JPEG_QUALITY", "80")), 35, 95)
    max_width = _clamped_int(max_width, int(os.getenv("AIRSIM_SCENE_MAX_WIDTH", "1280")), 160, 3840)
    max_height = _clamped_int(max_height, int(os.getenv("AIRSIM_SCENE_MAX_HEIGHT", "720")), 120, 2160)

    cached = _get_cached_airsim_scene()
    cached_frame = _jpeg_bytes_from_payload(cached)
    if cached_frame:
        return Response(content=cached_frame, media_type="image/jpeg")

    adapter = get_adapter()
    rpc_client = getattr(adapter, '_client', None) if adapter else None
    if not rpc_client:
        return Response(content="No AirSim client available", status_code=503)

    scene_payload = _fetch_airsim_scene_camera(
        rpc_client,
        jpeg_quality=quality,
        max_width=max_width,
        max_height=max_height,
    )
    if not scene_payload:
        return Response(content="No AirSim global scene camera available", status_code=503)
    return Response(content=base64.b64decode(scene_payload["image"]), media_type="image/jpeg")


@router.get("/api/sensor/scene/stream")
def api_sensor_scene_stream(
    fps: Optional[str] = Query(default=None),
    quality: Optional[str] = Query(default=None),
    max_width: Optional[str] = Query(default=None),
    max_height: Optional[str] = Query(default=None),
):
    """Stream the AirSim global/external camera as MJPEG."""
    if AIRSIM_CAMERA_RELAY_ENABLED:
        return _relay_stream_response("scene")

    fps = _clamped_int(fps, int(os.getenv("AIRSIM_SCENE_MJPEG_FPS", "2")), 1, 12)
    quality = _clamped_int(quality, int(os.getenv("AIRSIM_SCENE_MJPEG_QUALITY", "75")), 35, 95)
    max_width = _clamped_int(max_width, int(os.getenv("AIRSIM_SCENE_MJPEG_MAX_WIDTH", "1280")), 160, 3840)
    max_height = _clamped_int(max_height, int(os.getenv("AIRSIM_SCENE_MJPEG_MAX_HEIGHT", "720")), 120, 2160)

    from adapters.adapter_manager import get_adapter
    adapter = get_adapter()
    rpc_client = None

    def _get_rpc_client():
        nonlocal rpc_client, adapter
        if rpc_client:
            return rpc_client
        adapter = get_adapter()
        if adapter:
            try:
                from adapters.airsim_rpc import AirSimDirectClient
                ip = getattr(adapter, '_airsim_host', os.getenv('AIRSIM_HOST', '127.0.0.1'))
                port = int(getattr(adapter, '_airsim_port', os.getenv('AIRSIM_PORT', '41451')))
                client = AirSimDirectClient(ip, port, timeout=5)
                if client.connect():
                    rpc_client = client
                    return rpc_client
            except Exception as exc:
                logger.debug("scene MJPEG direct RPC unavailable: %s", exc)
            rpc_client = getattr(adapter, '_client', None)
        return rpc_client

    def _frame_getter():
        cached = _get_cached_airsim_scene()
        cached_frame = _jpeg_bytes_from_payload(cached)
        if cached_frame:
            return cached_frame

        client = _get_rpc_client()
        if not client:
            return None
        try:
            payload = _fetch_airsim_scene_camera(
                client,
                jpeg_quality=quality,
                max_width=max_width,
                max_height=max_height,
            )
            return _jpeg_bytes_from_payload(payload)
        except Exception as exc:
            logger.debug("scene MJPEG frame failed: %s", exc)
            return None

    return _mjpeg_response(_frame_getter, fps=fps, name="scene")


@router.get("/api/sensor/lidar")
def api_sensor_lidar(robot_id: Optional[str] = Query(default=None)):
    """Return a selected UAV's LiDAR scan or the active simulator bridge scan."""
    import math
    import struct

    from adapters.adapter_manager import get_adapter
    adapter = get_adapter()
    client = getattr(adapter, "_client", None) if adapter else None
    vehicle_for_robot = getattr(adapter, "vehicle_for_robot", None) if adapter else None
    if client and callable(vehicle_for_robot):
        vehicle = vehicle_for_robot(robot_id)
        try:
            data = client.get_lidar_data("LidarSensor1", vehicle) or {}
            points = data.get("point_cloud") or []
            if isinstance(points, (bytes, bytearray)):
                points = struct.unpack(f"{len(points) // 4}f", points)
            max_range = 100.0
            ranges = [max_range] * 360
            for index in range(0, len(points) - 2, 3):
                x, y, z = map(float, points[index:index + 3])
                distance = math.sqrt(x * x + y * y)
                if distance <= 0.1 or distance > max_range:
                    continue
                angle = math.atan2(y, x)
                bin_index = int(((angle + math.pi) / (2 * math.pi)) * 360) % 360
                ranges[bin_index] = min(ranges[bin_index], round(distance, 2))
            return jsonify({
                "is_3d": True,
                "robot_id": robot_id or state.current_robot,
                "vehicle": vehicle,
                "ranges": ranges,
                "angle_min": -math.pi,
                "angle_max": math.pi,
                "angle_increment": 2 * math.pi / 360,
                "range_min": 0.1,
                "range_max": max_range,
                "count": len(points) // 3,
            })
        except Exception as exc:
            logger.debug("AirSim LiDAR read failed for %s: %s", vehicle, exc)

    if state.sensor_bridge:
        scan = state.sensor_bridge.get_lidar_scan()
        if scan is not None:
            rmax = scan["range_max"]
            scan["ranges"] = [
                r if (math.isfinite(r) and r >= scan["range_min"]) else rmax
                for r in scan["ranges"]
            ]
            return jsonify(scan)
    return jsonify({"error": "暂无雷达数据"}, 503)


@router.get("/api/sensor/distance")
def api_sensor_distance(robot_id: Optional[str] = Query(default=None)):
    """Return the selected UAV's real bottom distance reading."""
    robot_id = robot_id or state.current_robot or "UAV_1"
    from adapters.adapter_manager import get_adapter
    adapter = get_adapter()
    vehicle_for_robot = getattr(adapter, "vehicle_for_robot", None) if adapter else None
    read_clearance = getattr(adapter, "get_ground_clearance", None) if adapter else None
    if not callable(vehicle_for_robot) or not callable(read_clearance):
        return jsonify({"ok": False, "error": "AirSim distance sensor unavailable"}, 503)
    vehicle = vehicle_for_robot(robot_id)
    distance = read_clearance(vehicle)
    if distance is None:
        return jsonify({
            "ok": False,
            "robot_id": robot_id,
            "vehicle": vehicle,
            "sensor": "BottomDistance",
            "error": "No valid bottom distance reading",
        }, 503)
    return jsonify({
        "ok": True,
        "robot_id": robot_id,
        "vehicle": vehicle,
        "sensor": "BottomDistance",
        "distance_m": round(distance, 3),
        "hover_target_m": 4.0,
    })
