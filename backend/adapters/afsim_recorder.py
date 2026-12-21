"""Passive, asynchronous disk recording for the AFSIM bridge data stream.

The receive-side callback only enqueues the decoded datagram.  A dedicated
writer flattens kinematics to CSV and preserves the other bridge messages as
JSONL, so slow disk I/O never blocks simulation control or state ingestion.
"""

from __future__ import annotations

import atexit
import csv
import json
import logging
import math
import os
import queue
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

KINEMATICS_SCHEMA = "aei.afsim.kinematics.v1"
WEAPON_SCHEMA = "aei.afsim.weapon_event.v1"
MANIFEST_SCHEMA = "aeroweaver.afsim_recording.manifest.v1"
# 控制回执有两种到达方式：独立报文、kinematics 帧内嵌；判重时按业务主键合并。
CONTROL_RESULT_SCHEMA = "aei.afsim.control_result.v1"
EMBEDDED_CONTROL_RESULT_SCHEMA = "embedded_control_result"

TELEMETRY_FIELDS = [
    "record_seq", "run_id", "received_wall_utc", "received_unix_ms",
    "sim_time_s", "frame_seq", "sim_rate",
    "platform_index", "flight_id", "platform_name", "side",
    "lat_rad", "lon_rad", "lat_deg", "lon_deg", "alt_m",
    "heading_rad", "heading_deg", "pitch_rad", "pitch_deg",
    "roll_rad", "roll_deg",
    "velocity_north_mps", "velocity_east_mps", "velocity_down_mps",
    "speed_mps",
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _degrees(value):
    number = _number(value)
    return None if number is None else math.degrees(number)


def _enabled_from_env() -> bool:
    return os.getenv("AEROWEAVER_AFSIM_RECORD", "0").strip().lower() not in {
        "0", "false", "off", "no", "",
    }


class AfsimRecorder:
    """Record one directory per adapter connection; all public methods are fail-safe."""

    def __init__(self, root_dir: str | os.PathLike, *, enabled: bool | None = None,
                 source: dict | None = None, queue_size: int = 8192) -> None:
        self.root_dir = Path(root_dir)
        self.enabled = _enabled_from_env() if enabled is None else bool(enabled)
        self.source = dict(source or {})
        self.queue_size = max(16, int(queue_size))
        self._lock = threading.Lock()
        self._queue = None
        self._thread = None
        self._stop = None
        self._accepting = False
        self._run_dir = None
        self._run_id = ""
        self._mission_id = ""
        self._seen_control_results: set = set()
        self._dropped_messages = 0
        self._drop_warning_logged = False
        atexit.register(self.close)

    @property
    def run_dir(self) -> str:
        with self._lock:
            return str(self._run_dir) if self._run_dir is not None else ""

    @property
    def active(self) -> bool:
        with self._lock:
            return self._accepting

    def set_mission(self, mission_id: str) -> None:
        """Tag this recording with the AeroWeaver mission id (manifest only).

        The writer thread republishes the manifest about once a second, so the tag
        lands shortly after the call without a second writer racing on the .tmp file.
        """
        with self._lock:
            self._mission_id = str(mission_id or "")

    def start(self) -> bool:
        if not self.enabled:
            return False
        with self._lock:
            if self._accepting or (self._thread is not None and self._thread.is_alive()):
                return self._accepting
            try:
                self.root_dir.mkdir(parents=True, exist_ok=True)
                self._run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ") \
                    + "_" + uuid.uuid4().hex[:8]
                self._run_dir = self.root_dir / self._run_id
                self._run_dir.mkdir(exist_ok=False)
                telemetry = (self._run_dir / "telemetry.csv").open(
                    "x", encoding="utf-8-sig", newline="",
                )
                try:
                    events = (self._run_dir / "events.jsonl").open("x", encoding="utf-8")
                except Exception:
                    telemetry.close()
                    raise
            except Exception as exc:
                logger.warning("AFSIM recording could not start: %s", exc)
                self._run_dir = None
                return False

            self._queue = queue.Queue(maxsize=self.queue_size)
            self._seen_control_results = set()
            self._stop = threading.Event()
            self._dropped_messages = 0
            self._drop_warning_logged = False
            self._accepting = True
            self._thread = threading.Thread(
                target=self._writer_main,
                args=(self._run_dir, self._run_id, telemetry, events, self._queue, self._stop),
                daemon=True,
                name="afsim-recorder",
            )

        # The manifest exists from the first moment, even if the console is later killed.
        self._write_initial_manifest()
        self._thread.start()
        logger.info("AFSIM recording started: %s", self._run_dir)
        return True

    def enqueue(self, message: dict) -> None:
        """AeiBridgeClient callback: never wait for disk and never raise into the receiver."""
        try:
            with self._lock:
                if not self._accepting or self._queue is None:
                    return
                target_queue = self._queue
            now = time.time()
            item = (dict(message), _utc_now(), int(now * 1000))
            target_queue.put_nowait(item)
        except queue.Full:
            with self._lock:
                self._dropped_messages += 1
                warn = not self._drop_warning_logged
                self._drop_warning_logged = True
            if warn:
                logger.warning("AFSIM recording queue is full; further data will be dropped")
        except Exception as exc:
            logger.warning("AFSIM recording callback ignored an error: %s", exc)

    def close(self, timeout: float = 8.0) -> None:
        with self._lock:
            if not self._accepting and (self._thread is None or not self._thread.is_alive()):
                return
            self._accepting = False
            stop = self._stop
            thread = self._thread
        if stop is not None:
            stop.set()
        if thread is not None:
            thread.join(timeout=max(0.1, float(timeout)))
            if thread.is_alive():
                logger.warning("AFSIM recording writer did not stop within %.1fs", timeout)

    def _initial_stats(self) -> dict:
        return {
            "messages_received": 0,
            "telemetry_frames": 0,
            "telemetry_rows": 0,
            "event_records": 0,
            "embedded_control_results": 0,
            "embedded_control_results_seen": 0,
            "dedup_dropped_rows": 0,
            "unique_control_results": 0,
            "dropped_messages": 0,
            "write_errors": 0,
            "finalization_errors": 0,
            "schemas": {},
            "platforms": {},
            "weapon_event_types": {},
            "first_sim_time_s": None,
            "last_sim_time_s": None,
            "last_received_wall_utc": None,
        }

    def _manifest(self, stats: dict, *, status: str, started_at: str,
                  closed_at: str | None = None, files_closed: bool = False) -> dict:
        return {
            "schema": MANIFEST_SCHEMA,
            "run_id": self._run_id,
            "mission_id": self._mission_id,
            "status": status,
            "started_wall_utc": started_at,
            "closed_wall_utc": closed_at,
            "source": self.source,
            "files": {
                "telemetry_csv": "telemetry.csv",
                "events_jsonl": "events.jsonl",
                "telemetry_csv_encoding": "utf-8-sig",
                "files_closed": files_closed,
            },
            **stats,
            "dropped_messages": self._dropped_messages,
        }

    def _write_initial_manifest(self) -> None:
        started_at = _utc_now()
        self._started_at = started_at
        try:
            self._write_manifest_file(self._run_dir, self._manifest(
                self._initial_stats(), status="recording", started_at=started_at,
            ))
        except Exception as exc:
            logger.warning("AFSIM recording manifest could not be written: %s", exc)

    @staticmethod
    def _write_manifest_file(run_dir: Path, manifest: dict) -> None:
        temporary = run_dir / "manifest.json.tmp"
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False, allow_nan=False, indent=2)
            handle.write("\n")
            handle.flush()
        os.replace(temporary, run_dir / "manifest.json")

    def _writer_main(self, run_dir: Path, run_id: str, telemetry, events,
                     work_queue: queue.Queue, stop: threading.Event) -> None:
        stats = self._initial_stats()
        schemas = Counter()
        platforms = Counter()
        weapon_types = Counter()
        stats["schemas"] = schemas
        stats["platforms"] = platforms
        stats["weapon_event_types"] = weapon_types
        writer = csv.DictWriter(telemetry, fieldnames=TELEMETRY_FIELDS)
        files_closed = False
        last_flush = time.monotonic()
        last_manifest = last_flush
        write_warning_logged = False
        try:
            writer.writeheader()
            telemetry.flush()
            while not stop.is_set() or not work_queue.empty():
                try:
                    message, received_utc, received_ms = work_queue.get(timeout=0.25)
                except queue.Empty:
                    pass
                else:
                    try:
                        self._write_message(
                            message, received_utc, received_ms, run_id,
                            writer, events, stats, schemas, platforms, weapon_types,
                        )
                    except Exception as exc:
                        stats["write_errors"] += 1
                        if not write_warning_logged:
                            logger.warning("AFSIM recording write failed: %s", exc)
                            write_warning_logged = True
                    finally:
                        work_queue.task_done()

                now = time.monotonic()
                if now - last_flush >= 1.0:
                    telemetry.flush()
                    events.flush()
                    last_flush = now
                if now - last_manifest >= 1.0:
                    stats["dropped_messages"] = self._dropped_messages
                    try:
                        self._write_manifest_file(run_dir, self._manifest(
                            self._plain_stats(stats), status="recording", started_at=self._started_at,
                        ))
                    except Exception as exc:
                        stats["write_errors"] += 1
                        if not write_warning_logged:
                            logger.warning("AFSIM recording manifest write failed: %s", exc)
                            write_warning_logged = True
                    last_manifest = now
        except Exception as exc:
            stats["write_errors"] += 1
            logger.warning("AFSIM recording writer stopped after an error: %s", exc)
        finally:
            for handle in (telemetry, events):
                try:
                    handle.flush()
                    handle.close()
                except Exception:
                    stats["finalization_errors"] += 1
            files_closed = telemetry.closed and events.closed
            stats["dropped_messages"] = self._dropped_messages
            try:
                self._write_manifest_file(run_dir, self._manifest(
                    self._plain_stats(stats),
                    status="closed" if stop.is_set() else "writer_error",
                    started_at=self._started_at,
                    closed_at=_utc_now(),
                    files_closed=files_closed,
                ))
            except Exception as exc:
                logger.warning("AFSIM recording final manifest failed: %s", exc)
            logger.info(
                "AFSIM recording closed: %s (%d telemetry rows, %d events, %d dropped)",
                run_dir, stats["telemetry_rows"], stats["event_records"], stats["dropped_messages"],
            )

    @staticmethod
    def _plain_stats(stats: dict) -> dict:
        plain = dict(stats)
        for key in ("schemas", "platforms", "weapon_event_types"):
            plain[key] = dict(sorted(stats[key].items()))
        return plain

    @staticmethod
    def _control_result_key(payload: dict):
        """业务主键：(command_id, seq, status) 相同就是同一条控制回执。"""
        command_id = str(payload.get("command_id") or "")
        seq = payload.get("seq")
        status = str(payload.get("status") or "")
        if not command_id or seq is None or not status:
            return None
        return command_id, str(seq), status

    def _write_message(self, message: dict, received_utc: str, received_ms: int, run_id: str,
                       writer: csv.DictWriter, events, stats: dict,
                       schemas: Counter, platforms: Counter, weapon_types: Counter) -> None:
        stats["messages_received"] += 1
        record_seq = stats["messages_received"]
        schema = str(message.get("schema") or "unknown")
        schemas[schema] += 1
        stats["last_received_wall_utc"] = received_utc
        sim_time = _number(message.get("sim_time_s"))
        if sim_time is not None:
            if stats["first_sim_time_s"] is None:
                stats["first_sim_time_s"] = sim_time
            stats["last_sim_time_s"] = sim_time

        if schema == KINEMATICS_SCHEMA:
            stats["telemetry_frames"] += 1
            for entity in message.get("entities") or []:
                if not isinstance(entity, dict):
                    continue
                velocity = entity.get("velocity_ned_mps") or []
                velocity = list(velocity[:3]) if isinstance(velocity, (list, tuple)) else []
                velocity += [None] * (3 - len(velocity))
                speeds = [_number(value) for value in velocity]
                speed = math.sqrt(sum(value * value for value in speeds)) \
                    if all(value is not None for value in speeds) else None
                name = str(entity.get("name") or "")
                platforms[name] += 1
                writer.writerow({
                    "record_seq": record_seq,
                    "run_id": run_id,
                    "received_wall_utc": received_utc,
                    "received_unix_ms": received_ms,
                    "sim_time_s": sim_time,
                    "frame_seq": message.get("seq"),
                    "sim_rate": _number(message.get("sim_rate")),
                    "platform_index": entity.get("platform_index"),
                    "flight_id": entity.get("flight_id"),
                    "platform_name": name,
                    "side": entity.get("side"),
                    "lat_rad": _number(entity.get("lat_rad")),
                    "lon_rad": _number(entity.get("lon_rad")),
                    "lat_deg": _degrees(entity.get("lat_rad")),
                    "lon_deg": _degrees(entity.get("lon_rad")),
                    "alt_m": _number(entity.get("alt_m")),
                    "heading_rad": _number(entity.get("heading_rad")),
                    "heading_deg": _degrees(entity.get("heading_rad")),
                    "pitch_rad": _number(entity.get("pitch_rad")),
                    "pitch_deg": _degrees(entity.get("pitch_rad")),
                    "roll_rad": _number(entity.get("roll_rad")),
                    "roll_deg": _degrees(entity.get("roll_rad")),
                    "velocity_north_mps": speeds[0],
                    "velocity_east_mps": speeds[1],
                    "velocity_down_mps": speeds[2],
                    "speed_mps": speed,
                })
                stats["telemetry_rows"] += 1
            # Control results can be embedded in a kinematics frame instead of
            # arriving as standalone datagrams; preserve those as events too.
            for result in message.get("control_results") or []:
                if isinstance(result, dict):
                    stats["embedded_control_results_seen"] += 1
                    if self._write_event(
                        events, result, received_utc, received_ms, run_id,
                        record_seq, sim_time, stats, weapon_types,
                        source_schema=EMBEDDED_CONTROL_RESULT_SCHEMA,
                    ):
                        stats["embedded_control_results"] += 1
            return

        self._write_event(
            events, message, received_utc, received_ms, run_id,
            record_seq, sim_time, stats, weapon_types, source_schema=schema,
        )

    def _write_event(self, events, payload: dict, received_utc: str, received_ms: int,
                     run_id: str, record_seq: int, sim_time, stats: dict,
                     weapon_types: Counter, *, source_schema: str) -> bool:
        control_result = source_schema in (
            CONTROL_RESULT_SCHEMA,
            EMBEDDED_CONTROL_RESULT_SCHEMA,
        )
        if control_result:
            key = self._control_result_key(payload)
            if key is not None:
                if key in self._seen_control_results:
                    stats["dedup_dropped_rows"] += 1
                    return False
                self._seen_control_results.add(key)

        envelope = {
            "record_seq": record_seq,
            "event_seq": stats["event_records"] + 1,
            "run_id": run_id,
            "received_wall_utc": received_utc,
            "received_unix_ms": received_ms,
            "sim_time_s": sim_time,
            "schema": source_schema,
            "payload": payload,
        }
        events.write(json.dumps(envelope, ensure_ascii=False, allow_nan=False) + "\n")
        stats["event_records"] += 1
        if control_result:
            stats["unique_control_results"] += 1
        if str(payload.get("schema") or "") == WEAPON_SCHEMA:
            weapon_types[str(payload.get("event_type") or "unknown")] += 1
        return True
