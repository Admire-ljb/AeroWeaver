"""A04 只读查询内核。

对外提供三个只读查询：
  * query_entity_state    — 查某个实体/分组在某个版本的位姿和速度；
  * query_request_receipt — 查一条指令的回执终态与状态轨迹；
  * sim_get_status        — 查在线或历史仿真的运行状态。

本模块不依赖 FastMCP/HTTP 框架，MCP 工具、后续 REST 路由和 A09 直接复用它。
所有公开函数都返回四态字典：
    OK / EMPTY_RESULT / UNKNOWN_ENTITY / UNAUTHORIZED
并且不向调用方抛未捕获异常。
"""

from __future__ import annotations

import csv
import hmac
import json
import logging
import math
import os
import re
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ── 四态返回码 ────────────────────────────────────────────────────────────────
OK = "OK"
EMPTY_RESULT = "EMPTY_RESULT"
UNKNOWN_ENTITY = "UNKNOWN_ENTITY"
UNAUTHORIZED = "UNAUTHORIZED"

# ── 固定约定 ──────────────────────────────────────────────────────────────────
UNITS = {"alt": "m", "speed": "m/s", "angle": "deg"}
ENTITY_FIELDS = (
    "entity_id",
    "group_id",
    "lat_deg",
    "lon_deg",
    "alt_m",
    "speed_mps",
)
SIM_STATUS_FIELDS = (
    "sim_time_s",
    "sim_rate",
    "ended",
    "alive",
    "mission_id",
    "mission_phase",
    "mission_active",
)
TERMINAL_MISSION_PHASES = {"", "idle", "complete", "timeout", "cancelled"}
CONTROL_RESULT_SCHEMA = "aei.afsim.control_result.v1"
EMBEDDED_CONTROL_RESULT_SCHEMA = "embedded_control_result"
FLIGHT_ACK_SCHEMA = "aei.afsim.flight_command_ack.v1"
WEAPON_EVENT_SCHEMAS = {"aei.afsim.weapon_event.v1", "aei.afsim.weapon_event"}
SCRIPT_ACK_SCHEMA = "aei.afsim.script_ack.v1"
RECEIPT_STATUSES = {"RECEIVED", "APPLIED", "LEASE_RENEWED", "LEASE_EXPIRED", "FAILED"}
FINAL_RECEIPT_CANDIDATES = {"APPLIED", "LEASE_EXPIRED", "FAILED"}

# AeroWeaver DEAD 任务在任务书中约定的 raw 版本锚点。raw 自带 versions
# 映射时优先使用 raw 里的映射；没有映射时才使用这些默认锚点。
RAW_VERSION_ANCHORS = {"v1": 58.8, "v2": 450.0}

# 运行路径使用环境变量，禁止在代码里写个人绝对路径。
ENV_FIXTURE = "AEROWEAVER_A04_FIXTURE"
ENV_RAW_ROOT = "AEROWEAVER_A04_RAW_ROOT"
ENV_TOKENS = "AEROWEAVER_A04_TOKENS"


class QueryNotFound(Exception):
    """目标 run / 版本 / 实体 / 分组 / 请求不存在。"""


class QueryUnauthorized(Exception):
    """调用方没有有效 Token。"""


class A04ConfigError(Exception):
    """固定数据源配置错误。"""


@dataclass
class SourceResult:
    """数据源的统一返回包装。"""

    payload: dict[str, Any] = field(default_factory=dict)
    empty: bool = False


@dataclass
class RawRun:
    """一个 raw 目录的轻量引用。"""

    run_id: str
    raw_dir: Path
    manifest_path: Path
    manifest: dict[str, Any]
    telemetry_path: Path
    events_path: Path
    mission_state_path: Path


# ── 通用解析工具 ──────────────────────────────────────────────────────────────
def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _parse_time_value(value: Any) -> float | None:
    """把 58.8、58.8s、t=58.8 统一解析为仿真秒；不是时间表达式则返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    if text.lower().startswith("t="):
        text = text[2:]
    if text.lower().endswith("s"):
        text = text[:-1]
    return _as_float(text)


def _json_number(value: Any) -> Any:
    """把 CSV 中解析出来的数字字符串转成数字，转不了就原样保留。"""
    number = _as_float(value)
    if number is not None and number.is_integer():
        return int(number)
    return number if number is not None else value


def _load_json(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"JSON 顶层不是对象: {path}")
    return data


def _load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("忽略无法解析的 JSONL 行: %s:%s", path, line_no)
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def _read_telemetry(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError(f"telemetry CSV 缺少表头: {path}")
        rows = []
        for row in reader:
            if not row or not any(str(value or "").strip() for value in row.values()):
                continue
            rows.append(row)
        return rows


def _control_result_key(payload: dict[str, Any]) -> tuple[str, str, str] | None:
    command_id = str(payload.get("command_id") or "")
    seq = payload.get("seq")
    status = str(payload.get("status") or "")
    if not command_id or seq is None or not status:
        return None
    return command_id, str(seq), status


def _normalise_receipt_status(schema: str, status: str) -> str | None:
    """把底层回执状态归一成 A04 的状态。"""
    schema = str(schema or "")
    status = str(status or "")
    if schema == FLIGHT_ACK_SCHEMA:
        if status in {"REJECTED", "TIMEOUT", "NO_ACK", "FAILED"}:
            return "FAILED"
        # ACCEPTED 只是桥接层转交，不是仿真侧终态。
        return None
    if schema in {CONTROL_RESULT_SCHEMA, EMBEDDED_CONTROL_RESULT_SCHEMA, ""}:
        return status if status in RECEIPT_STATUSES else None
    return None


def _select_final_receipt(
    events: Iterable[dict[str, Any]],
    include_heartbeat: bool,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """给出最终状态事件与（按需过滤心跳的）history。"""
    ordered = sorted(
        events,
        key=lambda item: (
            int(item.get("order", 0)),
            int(item.get("record_seq") or 0),
        ),
    )
    terminal = [item for item in ordered if item.get("status") in FINAL_RECEIPT_CANDIDATES]
    if terminal:
        final = terminal[-1]
    else:
        received = [item for item in ordered if item.get("status") == "RECEIVED"]
        final = received[-1] if received else None

    history = [
        item
        for item in ordered
        if include_heartbeat or item.get("status") != "LEASE_RENEWED"
    ]
    return final, history


def _event_record(
    event: dict[str, Any],
    *,
    request_id: str,
    default_file: str,
    order: int,
) -> dict[str, Any] | None:
    """把 raw/夹具的原始 event 归一成回执记录。"""
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else event
    schema = str(event.get("schema") or payload.get("schema") or "")
    command_id = str(payload.get("command_id") or event.get("command_id") or "")
    if command_id and command_id != request_id:
        return None
    status = _normalise_receipt_status(schema, str(payload.get("status") or ""))
    if status is None:
        return None
    record_seq = _as_int(event.get("record_seq", payload.get("record_seq")))
    source_ref = event.get("source_ref")
    if not isinstance(source_ref, dict):
        source_ref = {"file": default_file, "record_seq": record_seq}
    return {
        "command_id": command_id or request_id,
        "seq": payload.get("seq", event.get("seq")),
        "status": status,
        "sim_time_s": _as_float(payload.get("sim_time_s", event.get("sim_time_s"))),
        "reason": str(payload.get("reason") or event.get("reason") or ""),
        "record_seq": record_seq,
        "schema": schema,
        "source_ref": source_ref,
        "order": order,
    }


def _receipt_payload(
    events: Iterable[dict[str, Any]],
    *,
    request_id: str,
    default_file: str,
    include_heartbeat: bool,
) -> dict[str, Any] | None:
    normalised: list[dict[str, Any]] = []
    for index, event in enumerate(events):
        record = _event_record(
            event,
            request_id=request_id,
            default_file=default_file,
            order=index,
        )
        if record is not None:
            normalised.append(record)
    if not normalised:
        return None

    # 同一 (command_id, seq, status) 只保留一条；独立控制回执优先于 embedded。
    priority = {
        CONTROL_RESULT_SCHEMA: 0,
        EMBEDDED_CONTROL_RESULT_SCHEMA: 1,
        FLIGHT_ACK_SCHEMA: 2,
        "": 3,
    }
    by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for record in normalised:
        key = (
            str(record.get("command_id") or request_id),
            str(record.get("seq")),
            str(record.get("status")),
        )
        previous = by_key.get(key)
        if previous is None:
            by_key[key] = record
            continue
        old_rank = priority.get(str(previous.get("schema") or ""), 9)
        new_rank = priority.get(str(record.get("schema") or ""), 9)
        if new_rank < old_rank or (
            new_rank == old_rank and record.get("order", 0) < previous.get("order", 0)
        ):
            by_key[key] = record
    deduped = sorted(
        by_key.values(),
        key=lambda item: (int(item.get("order", 0)), int(item.get("record_seq") or 0)),
    )

    final, history = _select_final_receipt(deduped, include_heartbeat)
    if final is None:
        return None
    return {
        "request_id": request_id,
        "status": final["status"],
        "effective_sim_time_s": final.get("sim_time_s"),
        "reason": final.get("reason") or "",
        "history": [
            {
                "seq": item.get("seq"),
                "status": item.get("status"),
                "sim_time_s": item.get("sim_time_s"),
            }
            for item in history
        ],
        "source_ref": final.get("source_ref"),
    }


def _split_env_tokens() -> set[str]:
    raw = os.getenv(ENV_TOKENS, "")
    return {part.strip() for part in raw.split(",") if part.strip()}


def _canonical_entity(entity_id: Any) -> tuple[str, str] | None:
    """把外部实体 ID 归一为 (规范 entity_id, telemetry platform_name)。"""
    from sead import doctrine

    text = str(entity_id or "").strip()
    if not text:
        return None
    if text in doctrine.ROSTER:
        return text, str(doctrine.ROSTER[text]["platform"])
    if text in doctrine.PLATFORM_TO_ROBOT:
        return doctrine.PLATFORM_TO_ROBOT[text], text
    if text in doctrine.NODES:
        return text, text

    upper = text.upper().replace("-", "_")
    if upper in doctrine.ROSTER:
        return upper, str(doctrine.ROSTER[upper]["platform"])
    if upper in doctrine.PLATFORM_TO_ROBOT:
        return doctrine.PLATFORM_TO_ROBOT[upper], upper
    if upper in doctrine.NODES:
        return upper, upper
    return None


def _primary_group(entity_id: str) -> str:
    from sead import doctrine

    spec = doctrine.ROSTER.get(entity_id)
    if spec:
        return {
            "arm": "AR_GROUP",
            "isr": "ISR_GROUP",
            "striker": "STRIKER",
        }.get(str(spec.get("kind") or ""), "")
    return "RED_IADS" if entity_id in doctrine.NODES else ""


def _raw_groups() -> dict[str, list[str]]:
    from sead import doctrine

    groups: dict[str, list[str]] = {
        "AR_GROUP": [],
        "ISR_GROUP": [],
        "STRIKER": [],
        "RED_IADS": list(doctrine.NODES),
        "DESTROYED_RED": [],
        "DESTROYED_BLUE": [],
    }
    for robot, spec in doctrine.ROSTER.items():
        group = {
            "arm": "AR_GROUP",
            "isr": "ISR_GROUP",
            "striker": "STRIKER",
        }.get(str(spec.get("kind") or ""))
        if group:
            groups[group].append(robot)
    return groups


# ── 数据源 ────────────────────────────────────────────────────────────────────
class QuerySource(ABC):
    """数据源统一接口。"""

    @abstractmethod
    def entity_state(
        self,
        run_id: str,
        entity_id: str | None,
        group_id: str | None,
        version: str,
    ) -> SourceResult:
        raise NotImplementedError

    @abstractmethod
    def request_receipt(
        self,
        run_id: str,
        request_id: str,
        include_heartbeat: bool,
    ) -> SourceResult:
        raise NotImplementedError

    @abstractmethod
    def sim_status(self, run_id: str | None) -> SourceResult:
        raise NotImplementedError


class FixtureSource(QuerySource):
    """离线夹具数据源。"""

    def __init__(self, fixture_path: str | Path) -> None:
        self.fixture_path = Path(fixture_path)
        data = _load_json(self.fixture_path)
        runs = data.get("runs")
        if not isinstance(runs, dict) or not runs:
            raise A04ConfigError("fixture 缺少 runs 对象")
        tokens = data.get("tokens") or {}
        valid = tokens.get("valid") if isinstance(tokens, dict) else None
        self.valid_tokens = {str(item) for item in (valid or []) if str(item)}

        for run_id, run in runs.items():
            if not isinstance(run, dict):
                raise A04ConfigError(f"fixture run {run_id!r} 不是对象")
            for key in ("versions", "states", "requests", "sim_status"):
                if key not in run:
                    raise A04ConfigError(f"fixture run {run_id!r} 缺少 {key}")
        self._runs = runs
        self._default_run_id = next(iter(runs))

    def _run(self, run_id: str | None) -> dict[str, Any]:
        if run_id is None:
            if self._default_run_id is None:
                raise QueryNotFound("fixture 没有可用 run")
            return self._runs[self._default_run_id]
        run = self._runs.get(str(run_id))
        if not isinstance(run, dict):
            raise QueryNotFound(f"未找到 run {run_id}")
        return run

    def _version(self, run: dict[str, Any], version: str) -> tuple[str, dict[str, Any]]:
        versions = run.get("versions") or {}
        key = str(version or "").strip()
        low = key.lower()
        if low == "latest":
            committed = []
            for name, meta in versions.items():
                if isinstance(meta, dict) and meta.get("committed", True):
                    numeric = _as_float(meta.get("sim_time_s"))
                    committed.append((numeric if numeric is not None else float("-inf"), name, meta))
            if not committed:
                raise QueryNotFound("fixture 没有已提交版本")
            _, name, meta = max(committed, key=lambda item: (item[0], item[1]))
            return name, meta
        numeric_time = _parse_time_value(key)
        if low.startswith("t=") or (key not in versions and numeric_time is not None):
            target = numeric_time
            if target is None:
                raise QueryNotFound(f"非法版本键 {version}")
            if not versions:
                raise QueryNotFound("fixture 没有版本")

            def _timed(item: tuple[str, Any]) -> tuple[float, float, str]:
                meta = item[1] if isinstance(item[1], dict) else {}
                numeric = _as_float(meta.get("sim_time_s"))
                safe = numeric if numeric is not None else float("inf")
                return abs(safe - target), safe, item[0]

            return min(versions.items(), key=_timed)
        meta = versions.get(key)
        matched_key = key
        if not isinstance(meta, dict):
            matched_key = next((name for name in versions if str(name).lower() == low), "")
            meta = versions.get(matched_key)
        if not isinstance(meta, dict):
            raise QueryNotFound(f"未找到版本 {version}")
        return matched_key, meta

    def _state_for(self, run: dict[str, Any], version_key: str, entity_id: str) -> dict[str, Any] | None:
        states = (run.get("states") or {}).get(version_key)
        if not isinstance(states, dict):
            return None
        state = states.get(entity_id)
        return state if isinstance(state, dict) else None

    def _known_entity(self, run: dict[str, Any], entity_id: str) -> bool:
        if entity_id in (run.get("entities") or {}):
            return True
        for states in (run.get("states") or {}).values():
            if isinstance(states, dict) and entity_id in states:
                return True
        return False

    @staticmethod
    def _destroyed_entities(run: dict[str, Any], sim_time: float | None) -> set[str]:
        destroyed: set[str] = set()
        destroyed_all = run.get("destroyed") or {}
        if not isinstance(destroyed_all, dict):
            return destroyed
        for group in ("DESTROYED_RED", "DESTROYED_BLUE"):
            members = destroyed_all.get(group) or {}
            if not isinstance(members, dict):
                continue
            for entity_id, meta in members.items():
                meta = meta if isinstance(meta, dict) else {}
                destroyed_at = _as_float(meta.get("sim_time_s"))
                if destroyed_at is None or sim_time is None or destroyed_at <= sim_time + 1e-9:
                    destroyed.add(str(entity_id))
        return destroyed

    def entity_state(
        self,
        run_id: str,
        entity_id: str | None,
        group_id: str | None,
        version: str,
    ) -> SourceResult:
        run = self._run(run_id)
        version_key, version_meta = self._version(run, version)
        states = (run.get("states") or {}).get(version_key) or {}
        if not isinstance(states, dict):
            states = {}
        sim_time = _as_float(version_meta.get("sim_time_s"))
        version_label = str(version or "").strip()
        version_source_ref = version_meta.get("source_ref") if isinstance(version_meta, dict) else None
        destroyed_entities = self._destroyed_entities(run, sim_time)

        def project(entity: str, state: dict[str, Any], requested_group: str | None) -> dict[str, Any]:
            meta = (run.get("entities") or {}).get(entity) or {}
            group = requested_group or state.get("group_id") or meta.get("group_id") or ""
            return {
                "entity_id": entity,
                "group_id": str(group),
                "lat_deg": _as_float(state.get("lat_deg")),
                "lon_deg": _as_float(state.get("lon_deg")),
                "alt_m": _as_float(state.get("alt_m")),
                "speed_mps": _as_float(state.get("speed_mps")),
            }

        if entity_id:
            entity = str(entity_id).strip()
            entity_key = entity if entity in states else (entity.upper() if entity.upper() in states else None)
            if entity_key is None:
                if not self._known_entity(run, entity):
                    raise QueryNotFound(f"未找到实体 {entity_id}")
                return SourceResult(
                    payload={"version": version_label, "sim_time_s": sim_time, "message": f"实体 {entity_id} 在版本 {version_label} 下暂无记录"},
                    empty=True,
                )
            if entity in destroyed_entities or entity_key in destroyed_entities:
                return SourceResult(
                    payload={"version": version_label, "sim_time_s": sim_time, "message": f"实体 {entity_id} 在版本 {version_label} 下暂无存活记录"},
                    empty=True,
                )
            state = states.get(entity_key)
            if state is None:
                return SourceResult(
                    payload={"version": version_label, "sim_time_s": sim_time, "message": f"实体 {entity_id} 在版本 {version_label} 下暂无记录"},
                    empty=True,
                )
            data = project(entity_key, state, None)
            return SourceResult(
                payload={
                    "version": version_label,
                    "sim_time_s": sim_time,
                    "units": dict(UNITS),
                    "data": data,
                    "source_ref": state.get("source_ref") or version_source_ref or {"file": str(self.fixture_path), "record_seq": None},
                }
            )

        group = str(group_id or "").strip()
        groups = run.get("groups") or {}
        if not isinstance(groups, dict):
            raise QueryNotFound(f"未找到分组 {group_id}")
        group_key = group if group in groups else next(
            (name for name in groups if str(name).upper() == group.upper()),
            "",
        )
        members = groups.get(group_key)
        if members is None:
            raise QueryNotFound(f"未找到分组 {group_id}")
        if group_key not in {"DESTROYED_RED", "DESTROYED_BLUE"}:
            members = [member for member in members if str(member) not in destroyed_entities]
        destroyed_meta: dict[str, Any] = {}
        if group_key in {"DESTROYED_RED", "DESTROYED_BLUE"}:
            destroyed_all = run.get("destroyed") or {}
            if isinstance(destroyed_all, dict):
                value = destroyed_all.get(group_key) or {}
                if isinstance(value, dict):
                    destroyed_meta = value
        data = []
        for member in members:
            state = states.get(str(member))
            if isinstance(state, dict):
                item = project(str(member), state, group_key)
                meta = destroyed_meta.get(str(member))
                if isinstance(meta, dict):
                    if "sim_time_s" in meta:
                        item["destroyed_sim_time_s"] = _as_float(meta.get("sim_time_s"))
                    if "source_ref" in meta:
                        item["destroyed_source_ref"] = meta.get("source_ref")
                data.append(item)
        if not data:
            return SourceResult(
                payload={"version": version_label, "sim_time_s": sim_time, "message": f"分组 {group_id} 在版本 {version_label} 下暂无记录"},
                empty=True,
            )
        data.sort(key=lambda item: item["entity_id"])
        first_ref = None
        for member in members:
            state = states.get(str(member))
            if isinstance(state, dict) and state.get("source_ref"):
                first_ref = state["source_ref"]
                break
        return SourceResult(
            payload={
                "version": version_label,
                "sim_time_s": sim_time,
                "units": dict(UNITS),
                "data": data,
                "source_ref": version_source_ref or first_ref or {"file": str(self.fixture_path), "record_seq": None},
            }
        )

    def request_receipt(
        self,
        run_id: str,
        request_id: str,
        include_heartbeat: bool,
    ) -> SourceResult:
        run = self._run(run_id)
        requests = run.get("requests") or {}
        if not isinstance(requests, dict):
            raise QueryNotFound(f"未找到请求 {request_id}")
        request = requests.get(str(request_id))
        if request is None:
            raise QueryNotFound(f"未找到请求 {request_id}")
        events = request.get("events") if isinstance(request, dict) else request
        if not isinstance(events, list):
            raise QueryNotFound(f"请求 {request_id} 缺少 events")
        payload = _receipt_payload(
            events,
            request_id=str(request_id),
            default_file=str(self.fixture_path),
            include_heartbeat=include_heartbeat,
        )
        if payload is None:
            raise QueryNotFound(f"未找到请求 {request_id}")
        return SourceResult(payload=payload)

    def sim_status(self, run_id: str | None) -> SourceResult:
        run = self._run(run_id)
        status = run.get("sim_status")
        if not isinstance(status, dict):
            raise QueryNotFound(f"run {run_id} 缺少 sim_status")
        payload = {key: status.get(key) for key in SIM_STATUS_FIELDS}
        if payload.get("mission_active") is None:
            mission_id = payload.get("mission_id")
            phase = payload.get("mission_phase")
            payload["mission_active"] = bool(mission_id) and str(phase or "") not in TERMINAL_MISSION_PHASES
        return SourceResult(payload=payload)


class RawSource(QuerySource):
    """真实 round_XX/raw 或最终录制目录数据源。"""

    def __init__(self, raw_root: str | Path) -> None:
        self.raw_root = Path(raw_root)
        self._lock = threading.RLock()
        self._runs_cache: dict[str, RawRun] = {}
        self._run_signatures: dict[str, tuple[Any, ...]] = {}
        self._frames_cache: dict[str, tuple[tuple[Any, ...], list[dict[str, Any]]]] = {}
        self._events_cache: dict[str, tuple[tuple[Any, ...], list[dict[str, Any]]]] = {}
        self._version_cache: dict[str, dict[str, Any]] = {}

    def _find_manifest_candidate(self, run_id: str) -> Path | None:
        if not self.raw_root.exists():
            raise QueryNotFound(f"raw 根目录不存在: {self.raw_root}")
        direct = self.raw_root / "manifest.json"
        if direct.is_file():
            manifest = _load_json(direct)
            if str(manifest.get("run_id") or "") == str(run_id):
                return direct
            return None
        candidates: list[Path] = []
        try:
            manifests = self.raw_root.rglob("manifest.json")
        except OSError as exc:
            raise QueryNotFound(f"无法扫描 raw 目录: {exc}") from exc
        for path in manifests:
            try:
                manifest = _load_json(path)
            except (OSError, ValueError):
                continue
            if str(manifest.get("run_id") or "") == str(run_id):
                candidates.append(path)
        if not candidates:
            return None
        # 同时存在 final 与 raw 副本时优先 raw 目录。
        raw_candidates = [path for path in candidates if path.parent.name == "raw"]
        if raw_candidates:
            return min(raw_candidates)
        return min(candidates)

    def _build_run(self, run_id: str, manifest_path: Path, manifest: dict[str, Any]) -> RawRun:
        files = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
        raw_dir = manifest_path.parent
        telemetry_path = raw_dir / str(files.get("telemetry_csv") or "telemetry.csv")
        events_path = raw_dir / str(files.get("events_jsonl") or "events.jsonl")
        return RawRun(
            run_id=run_id,
            raw_dir=raw_dir,
            manifest_path=manifest_path,
            manifest=manifest,
            telemetry_path=telemetry_path,
            events_path=events_path,
            mission_state_path=raw_dir / "mission_state.jsonl",
        )

    def _run(self, run_id: str) -> RawRun:
        run_id = str(run_id or "").strip()
        if not run_id:
            raise QueryNotFound("run_id 不能为空")
        with self._lock:
            cached = self._runs_cache.get(run_id)
            cached_signature = self._run_signatures.get(run_id)
        if cached is not None:
            signature = self._file_signature(cached.manifest_path)
            if signature == cached_signature:
                return cached
            # 实时录制会每秒左右重写 manifest；manifest 变了就刷新本轮信息。
            manifest = _load_json(cached.manifest_path)
            run = self._build_run(run_id, cached.manifest_path, manifest)
            with self._lock:
                self._runs_cache[run_id] = run
                self._run_signatures[run_id] = signature
            return run
        manifest_path = self._find_manifest_candidate(run_id)
        if manifest_path is None:
            raise QueryNotFound(f"未找到 run {run_id}")
        signature = self._file_signature(manifest_path)
        manifest = _load_json(manifest_path)
        run = self._build_run(run_id, manifest_path, manifest)
        with self._lock:
            self._runs_cache[run_id] = run
            self._run_signatures[run_id] = signature
        return run

    @staticmethod
    def _file_signature(path: Path) -> tuple[Any, ...]:
        try:
            stat = path.stat()
            return (str(path), stat.st_mtime_ns, stat.st_size)
        except OSError:
            return (str(path), None, None)

    def _frames(self, run: RawRun) -> list[dict[str, Any]]:
        manifest_cap = _as_int(run.manifest.get("telemetry_frames"))
        signature = (*self._file_signature(run.telemetry_path), manifest_cap)
        with self._lock:
            cached = self._frames_cache.get(run.run_id)
            if cached is not None and cached[0] == signature:
                return cached[1]
        rows = _read_telemetry(run.telemetry_path)
        grouped: dict[tuple[int, float], dict[str, Any]] = {}
        for row in rows:
            frame_seq = _as_int(row.get("frame_seq"))
            sim_time = _as_float(row.get("sim_time_s"))
            if frame_seq is None or sim_time is None:
                continue
            platform = str(row.get("platform_name") or "")
            if not platform:
                continue
            key = (frame_seq, sim_time)
            frame = grouped.get(key)
            if frame is None:
                frame = {
                    "frame_seq": frame_seq,
                    "sim_time_s": sim_time,
                    "record_seq": _as_int(row.get("record_seq")),
                    "sim_rate": _as_float(row.get("sim_rate")),
                    "entities": {},
                }
                grouped[key] = frame
            frame["entities"][platform] = row
        frames = sorted(grouped.values(), key=lambda item: (item["sim_time_s"], item["frame_seq"]))
        expected = _as_int(run.manifest.get("telemetry_frames"))
        if expected is not None and expected > 0:
            frames = [frame for frame in frames if frame["frame_seq"] < expected]
        with self._lock:
            self._frames_cache[run.run_id] = (signature, frames)
        return frames

    def _events(self, run: RawRun) -> list[dict[str, Any]]:
        signature = self._file_signature(run.events_path)
        with self._lock:
            cached = self._events_cache.get(run.run_id)
            if cached is not None and cached[0] == signature:
                return cached[1]
        events = _load_jsonl(run.events_path)
        with self._lock:
            self._events_cache[run.run_id] = (signature, events)
        return events

    def _version_map(self, run: RawRun) -> dict[str, Any]:
        with self._lock:
            cached = self._version_cache.get(run.run_id)
        if cached is not None:
            return cached
        mapping: dict[str, Any] = {}
        manifest_versions = run.manifest.get("versions")
        if isinstance(manifest_versions, dict):
            mapping.update(manifest_versions)
        with self._lock:
            self._version_cache[run.run_id] = mapping
        return mapping

    def _resolve_version(self, run: RawRun, version: str) -> tuple[str, dict[str, Any]]:
        frames = self._frames(run)
        if not frames:
            raise QueryNotFound("raw 中没有可用帧")
        label = str(version or "").strip()
        if not label:
            raise QueryNotFound("version 不能为空")

        if label.lower() == "latest":
            frame = max(frames, key=lambda item: (item["sim_time_s"], item["frame_seq"]))
            return label, frame

        if label.lower().startswith("t="):
            target = _parse_time_value(label)
            if target is None:
                raise QueryNotFound(f"非法版本键 {version}")
            frame = min(
                frames,
                key=lambda item: (abs(item["sim_time_s"] - target), item["sim_time_s"], item["frame_seq"]),
            )
            return label, frame

        target: float | None = None
        frame_by_seq: int | None = None
        version_map = self._version_map(run)
        if label in version_map:
            entry = version_map[label]
            if isinstance(entry, dict):
                target = _as_float(entry.get("sim_time_s"))
                frame_seq = _as_int(entry.get("frame_seq"))
                if frame_seq is not None:
                    frame_by_seq = frame_seq
            else:
                target = _as_float(entry)
        elif label.lower() in {key.lower() for key in version_map}:
            key = next(key for key in version_map if key.lower() == label.lower())
            entry = version_map[key]
            if isinstance(entry, dict):
                target = _as_float(entry.get("sim_time_s"))
                frame_by_seq = _as_int(entry.get("frame_seq"))
            else:
                target = _as_float(entry)
        else:
            for name, anchor in RAW_VERSION_ANCHORS.items():
                if label.lower() == name.lower():
                    target = anchor
                    break
        if target is None and frame_by_seq is None:
            numeric_time = _parse_time_value(label)
            if numeric_time is not None:
                target = numeric_time

        if frame_by_seq is not None:
            for frame in frames:
                if frame["frame_seq"] == frame_by_seq:
                    return label, frame

        if target is not None:
            frame = min(
                frames,
                key=lambda item: (abs(item["sim_time_s"] - target), item["sim_time_s"], item["frame_seq"]),
            )
            return label, frame

        match = re.fullmatch(r"[vV](\d+)", label)
        if match:
            index = int(match.group(1))
            if 1 <= index <= len(frames):
                return label, frames[index - 1]
        raise QueryNotFound(f"未找到版本 {version}")

    @staticmethod
    def _project(row: dict[str, Any], entity_id: str, group_id: str) -> dict[str, Any]:
        return {
            "entity_id": entity_id,
            "group_id": group_id,
            "lat_deg": _as_float(row.get("lat_deg")),
            "lon_deg": _as_float(row.get("lon_deg")),
            "alt_m": _as_float(row.get("alt_m")),
            "speed_mps": _as_float(row.get("speed_mps")),
        }

    @staticmethod
    def _destroyed_nodes(
        events: Iterable[dict[str, Any]],
        until_sim_time: float | None,
        candidate_ids: set[str],
        frames: list[dict[str, Any]] | None = None,
        until_record_seq: int | None = None,
    ) -> dict[str, dict[str, Any]]:
        """收集 KILLED / AwImpact 毁伤事件；每个节点取最早一条。

        - weapon_event KILLED: target_platform_name 是被毁伤节点；
        - script_ack AwImpact: argument 是被撞击的红方节点，
          platform_name 是执行撞击的蓝方无人机。当前按 status=OK 直接记入毁伤；
          注意 script_ack 只表示脚本调度，abort 分支也可能被误判。
        """
        destroyed: dict[str, dict[str, Any]] = {}
        for event in events:
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else event
            schema = str(event.get("schema") or payload.get("schema") or "")
            if schema and schema not in WEAPON_EVENT_SCHEMAS and schema != SCRIPT_ACK_SCHEMA:
                continue
            sim_time = _as_float(payload.get("sim_time_s", event.get("sim_time_s")))
            if sim_time is None:
                continue
            record_seq = _as_int(event.get("record_seq", payload.get("record_seq")))
            is_awimpact = str(payload.get("method") or event.get("method") or "") == "AwImpact"
            if is_awimpact and until_record_seq is not None and record_seq is not None:
                if record_seq > until_record_seq:
                    continue
            elif until_sim_time is not None and sim_time > until_sim_time + 1e-9:
                continue

            event_nodes: list[str] = []
            if schema in WEAPON_EVENT_SCHEMAS or not schema:
                if (
                    str(payload.get("event_type") or "") == "KILLED"
                    or str(payload.get("result") or "") == "KILLED"
                ):
                    event_nodes.append(
                        str(
                            payload.get("target_platform_name")
                            or event.get("target_platform_name")
                            or ""
                        ).strip()
                    )
            if schema == SCRIPT_ACK_SCHEMA or not schema:
                if str(payload.get("method") or event.get("method") or "") == "AwImpact":
                    status = str(payload.get("status") or "").upper()
                    if not status or status == "OK":
                        actor = str(
                            payload.get("platform_name")
                            or event.get("platform_name")
                            or ""
                        ).strip()
                        target = str(payload.get("argument") or "").strip()
                        event_nodes.extend([actor, target])
            if not event_nodes:
                continue

            for raw_entity in event_nodes:
                if not raw_entity:
                    continue
                canonical = _canonical_entity(raw_entity)
                if canonical is None:
                    continue
                node, _platform = canonical
                if node not in candidate_ids:
                    continue
                existing = destroyed.get(node)
                if existing is not None and (
                    existing["sim_time_s"], existing["record_seq"] or 0
                ) <= (sim_time, record_seq or 0):
                    continue
                destroyed[node] = {
                    "sim_time_s": sim_time,
                    "record_seq": record_seq,
                    "source_ref": {"file": "raw/events.jsonl", "record_seq": record_seq},
                }
        return destroyed

    def _destroyed_group_state(
        self,
        run: RawRun,
        frame: dict[str, Any],
        label: str,
        source_ref: dict[str, Any],
        group_key: str,
        candidate_ids: set[str],
    ) -> SourceResult:
        """DESTROYED_*：KILLED / AwImpact 事件给成员，遥测帧给最后已知位置。"""
        frames = self._frames(run)
        kills = self._destroyed_nodes(
            self._events(run),
            _as_float(frame.get("sim_time_s")),
            candidate_ids,
            frames,
            _as_int(frame.get("record_seq")),
        )
        if not kills:
            return SourceResult(
                payload={
                    "version": label,
                    "sim_time_s": frame["sim_time_s"],
                    "message": f"分组 {group_key} 在版本 {label} 下暂无记录",
                },
                empty=True,
            )
        target_key = (frame["sim_time_s"], frame["frame_seq"])
        data: list[dict[str, Any]] = []
        for node, kill in sorted(kills.items()):
            canonical = _canonical_entity(node)
            if canonical is None:
                continue
            platform = canonical[1]
            row = None
            for past in reversed(frames):
                if (past["sim_time_s"], past["frame_seq"]) > target_key:
                    continue
                row = past["entities"].get(platform)
                if row is not None:
                    break
            if row is not None:
                item = self._project(row, node, group_key)
            else:
                item = {
                    "entity_id": node,
                    "group_id": group_key,
                    "lat_deg": None,
                    "lon_deg": None,
                    "alt_m": None,
                    "speed_mps": None,
                }
            item["destroyed_sim_time_s"] = kill["sim_time_s"]
            item["destroyed_source_ref"] = kill["source_ref"]
            data.append(item)
        data.sort(key=lambda item: item["entity_id"])
        return SourceResult(
            payload={
                "version": label,
                "sim_time_s": frame["sim_time_s"],
                "units": dict(UNITS),
                "data": data,
                "source_ref": source_ref,
            }
        )

    def entity_state(
        self,
        run_id: str,
        entity_id: str | None,
        group_id: str | None,
        version: str,
    ) -> SourceResult:
        run = self._run(run_id)
        label, frame = self._resolve_version(run, version)
        entities = frame["entities"]
        source_ref = {"file": "raw/telemetry.csv", "record_seq": frame.get("record_seq")}
        if entity_id:
            canonical = _canonical_entity(entity_id)
            if canonical is None:
                raise QueryNotFound(f"未找到实体 {entity_id}")
            canonical_id, platform = canonical
            destroyed = self._destroyed_nodes(
                self._events(run),
                _as_float(frame.get("sim_time_s")),
                {canonical_id},
                self._frames(run),
                _as_int(frame.get("record_seq")),
            )
            if canonical_id in destroyed:
                return SourceResult(
                    payload={"version": label, "sim_time_s": frame["sim_time_s"], "message": f"实体 {entity_id} 在版本 {label} 下暂无存活记录"},
                    empty=True,
                )
            row = entities.get(platform)
            if row is None:
                return SourceResult(
                    payload={"version": label, "sim_time_s": frame["sim_time_s"], "message": f"实体 {entity_id} 在版本 {label} 下暂无记录"},
                    empty=True,
                )
            return SourceResult(
                payload={
                    "version": label,
                    "sim_time_s": frame["sim_time_s"],
                    "units": dict(UNITS),
                    "data": self._project(row, canonical_id, _primary_group(canonical_id)),
                    "source_ref": source_ref,
                }
            )

        group = str(group_id or "").strip()
        groups = _raw_groups()
        if not group:
            raise QueryNotFound("group_id 不能为空")
        group_key = group if group in groups else group.upper()
        members = groups.get(group_key)
        if members is None:
            raise QueryNotFound(f"未找到分组 {group_id}")
        if group_key in {"DESTROYED_RED", "DESTROYED_BLUE"}:
            from sead import doctrine

            candidate_ids = (
                set(doctrine.NODES)
                if group_key == "DESTROYED_RED"
                else set(doctrine.ROSTER)
            )
            return self._destroyed_group_state(
                run, frame, label, source_ref, group_key, candidate_ids
            )
        destroyed = self._destroyed_nodes(
            self._events(run),
            _as_float(frame.get("sim_time_s")),
            set(members),
            self._frames(run),
            _as_int(frame.get("record_seq")),
        )
        data = []
        for member in members:
            canonical = _canonical_entity(member)
            if canonical is None:
                continue
            canonical_id, platform = canonical
            if canonical_id in destroyed:
                continue
            row = entities.get(platform)
            if row is not None:
                data.append(self._project(row, canonical_id, group_key))
        if not data:
            return SourceResult(
                payload={"version": label, "sim_time_s": frame["sim_time_s"], "message": f"分组 {group_id} 在版本 {label} 下暂无记录"},
                empty=True,
            )
        data.sort(key=lambda item: item["entity_id"])
        return SourceResult(
            payload={
                "version": label,
                "sim_time_s": frame["sim_time_s"],
                "units": dict(UNITS),
                "data": data,
                "source_ref": source_ref,
            }
        )

    def request_receipt(
        self,
        run_id: str,
        request_id: str,
        include_heartbeat: bool,
    ) -> SourceResult:
        run = self._run(run_id)
        events = self._events(run)
        request_id = str(request_id or "").strip()
        matching = []
        for event in events:
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else event
            command_id = str(payload.get("command_id") or event.get("command_id") or "")
            if command_id == request_id:
                matching.append(event)
        if not matching:
            raise QueryNotFound(f"未找到请求 {request_id}")
        payload = _receipt_payload(
            matching,
            request_id=request_id,
            default_file="raw/events.jsonl",
            include_heartbeat=include_heartbeat,
        )
        if payload is None:
            raise QueryNotFound(f"未找到请求 {request_id}")
        return SourceResult(payload=payload)

    @staticmethod
    def _mission_state_summary(path: Path) -> tuple[dict[str, Any], dict[str, Any] | None]:
        if not path.is_file():
            return {}, None
        meta: dict[str, Any] = {}
        last: dict[str, Any] | None = None
        try:
            records = _load_jsonl(path)
        except OSError:
            return {}, None
        for record in records:
            if record.get("type") == "meta":
                meta = record
            elif len(record) > 0:
                last = record
        return meta, last

    def sim_status(self, run_id: str | None) -> SourceResult:
        if run_id is None:
            raise QueryNotFound("raw 模式查询离线仿真状态需要 run_id")
        run = self._run(run_id)
        manifest = run.manifest
        try:
            frames = self._frames(run)
        except (OSError, ValueError):
            frames = []
        last_frame = frames[-1] if frames else None
        meta, last_snapshot = self._mission_state_summary(run.mission_state_path)

        sim_time = _as_float(manifest.get("last_sim_time_s"))
        if sim_time is None and last_frame is not None:
            sim_time = last_frame.get("sim_time_s")
        sim_rate = last_frame.get("sim_rate") if last_frame is not None else None
        if sim_rate is None:
            sim_rate = _as_float(meta.get("sim_rate"))
        files = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
        ended = bool(files.get("files_closed")) or str(manifest.get("status") or "") == "closed"
        mission_id = manifest.get("mission_id")
        mission_phase = last_snapshot.get("phase") if isinstance(last_snapshot, dict) else None
        mission_active = bool(mission_id) and str(mission_phase or "") not in TERMINAL_MISSION_PHASES
        payload = {
            "sim_time_s": sim_time,
            "sim_rate": sim_rate,
            "ended": ended,
            "alive": False,
            "mission_id": mission_id,
            "mission_phase": mission_phase,
            "mission_active": mission_active,
        }
        return SourceResult(payload=payload)


class LiveStatusSource:
    """当前在线仿真的只读状态源，仅用于 sim_get_status。"""

    @staticmethod
    def _adapter():
        try:
            from adapters.adapter_manager import get_primary_adapter

            return get_primary_adapter()
        except Exception:
            return None

    def available(self) -> bool:
        return self._adapter() is not None

    def current_run_id(self) -> str:
        """当前 AFSIM 录制 run_id；未开启录制时为空。"""
        adapter = self._adapter()
        recorder = getattr(adapter, "_recorder", None) if adapter is not None else None
        run_dir = getattr(recorder, "run_dir", "") if recorder is not None else ""
        if not run_dir:
            return ""
        try:
            return Path(str(run_dir)).name
        except (TypeError, ValueError):
            return ""

    @staticmethod
    def _snapshot() -> dict[str, Any]:
        try:
            from app.state import state

            return state.get_world_snapshot() or {}
        except Exception:
            return {}

    def sim_status(self, run_id: str | None = None) -> SourceResult:
        snapshot = self._snapshot()
        sim = snapshot.get("sim") or {}
        adapter = self._adapter()
        alive = False
        if adapter is not None:
            try:
                alive = bool(adapter.sim_alive())
            except Exception:
                alive = False
        mission = getattr(adapter, "mission", None) if adapter is not None else None
        mission_id = str(getattr(mission, "mission_id", "") or "")
        mission_phase = str(getattr(mission, "phase", "") or "")
        payload = {
            "sim_time_s": sim.get("sim_time_s"),
            "sim_rate": sim.get("sim_rate"),
            "ended": bool(sim.get("ended")),
            "alive": alive,
            "mission_id": mission_id,
            "mission_phase": mission_phase,
            "mission_active": bool(mission_id) and mission_phase not in TERMINAL_MISSION_PHASES,
        }
        return SourceResult(payload=payload)


# ── 查询服务 ──────────────────────────────────────────────────────────────────
class A04QueryService:
    """只读查询服务；负责鉴权、选源和四态封装。"""

    def __init__(
        self,
        fixture_path: str | Path | None = None,
        raw_root: str | Path | None = None,
        valid_tokens: Iterable[str] | None = None,
        audit_sink: Any = None,
    ) -> None:
        self._source: QuerySource | None = None
        self._live_status_source = LiveStatusSource()
        self._audit_sink = audit_sink
        self._config_error = ""
        self._lock = threading.RLock()

        if fixture_path and raw_root:
            self._config_error = f"{ENV_FIXTURE} 和 {ENV_RAW_ROOT} 只能配置一个"
        elif fixture_path:
            try:
                source = FixtureSource(fixture_path)
                self._source = source
                if valid_tokens is None:
                    valid_tokens = source.valid_tokens
            except Exception as exc:
                self._config_error = f"fixture 配置错误: {exc}"
        elif raw_root:
            try:
                self._source = RawSource(raw_root)
            except Exception as exc:
                self._config_error = f"raw 配置错误: {exc}"
        if valid_tokens is not None:
            self._valid_tokens = {str(item).strip() for item in valid_tokens if str(item).strip()}
        elif self._source is not None and isinstance(self._source, RawSource):
            self._valid_tokens = _split_env_tokens()
        elif self._source is None:
            self._valid_tokens = _split_env_tokens()
        else:
            self._valid_tokens = set()

    def _deny(self, tool: str, reason: str) -> None:
        message = f"[MCP][DENY] tool={tool} reason={reason}"
        logger.warning(message)
        if self._audit_sink is not None:
            try:
                self._audit_sink(message)
            except Exception:
                pass

    def _authorize(self, tool: str, token: str) -> None:
        provided = "" if token is None else str(token).strip()
        if not provided:
            self._deny(tool, "missing_token")
            raise QueryUnauthorized("Token 缺失")
        matched = False
        for expected in self._valid_tokens:
            if hmac.compare_digest(provided, expected):
                matched = True
                break
        if not matched:
            self._deny(tool, "invalid_token")
            raise QueryUnauthorized("Token 无效")

    def _pick_query_source(self) -> QuerySource | None:
        if self._config_error:
            return None
        return self._source

    def _pick_status_source(
        self, run_id: str | None
    ) -> QuerySource | LiveStatusSource | None:
        if self._live_status_source.available():
            if run_id is None:
                return self._live_status_source
            current = self._live_status_source.current_run_id()
            if current and run_id == current:
                return self._live_status_source
        if self._config_error:
            return None
        return self._source

    @staticmethod
    def _unknown(message: str, data: Any = None) -> dict[str, Any]:
        return {"ok": False, "code": UNKNOWN_ENTITY, "data": data, "message": message}

    @staticmethod
    def _unauthorized(message: str = "Token 无效或无权") -> dict[str, Any]:
        return {"ok": False, "code": UNAUTHORIZED, "data": None, "message": message}

    def query_entity_state(
        self,
        run_id: str,
        entity_id: str | None = None,
        group_id: str | None = None,
        version: str = "latest",
        token: str = "",
    ) -> dict[str, Any]:
        try:
            self._authorize("query_entity_state", token)
            entity = str(entity_id).strip() if entity_id is not None else ""
            group = str(group_id).strip() if group_id is not None else ""
            if bool(entity) == bool(group):
                return self._unknown("entity_id 和 group_id 必须二选一")
            source = self._pick_query_source()
            if source is None:
                return self._unknown(self._config_error or "没有可用的查询数据源")
            result = source.entity_state(str(run_id).strip(), entity or None, group or None, str(version))
            if result.empty:
                payload = result.payload or {}
                response = {
                    "ok": True,
                    "code": EMPTY_RESULT,
                    "run_id": str(run_id).strip(),
                    "version": payload.get("version", str(version)),
                    "data": [],
                    "message": payload.get("message") or "当前版本下暂无记录",
                }
                return response
            response = {"ok": True, "code": OK, "run_id": str(run_id).strip()}
            for key in ("version", "sim_time_s", "units", "data", "source_ref"):
                if key in result.payload:
                    response[key] = result.payload[key]
            return response
        except QueryUnauthorized as exc:
            return self._unauthorized(str(exc))
        except QueryNotFound as exc:
            return self._unknown(str(exc))
        except Exception:
            logger.exception("query_entity_state failed")
            return self._unknown("查询失败")

    def query_request_receipt(
        self,
        run_id: str,
        request_id: str,
        include_heartbeat: bool = False,
        token: str = "",
    ) -> dict[str, Any]:
        try:
            self._authorize("query_request_receipt", token)
            rid = str(request_id or "").strip()
            if not rid:
                return self._unknown("request_id 不能为空")
            source = self._pick_query_source()
            if source is None:
                return self._unknown(self._config_error or "没有可用的查询数据源")
            result = source.request_receipt(str(run_id).strip(), rid, bool(include_heartbeat))
            response = {"ok": True, "code": OK, "run_id": str(run_id).strip()}
            for key in (
                "request_id",
                "status",
                "effective_sim_time_s",
                "reason",
                "history",
                "source_ref",
            ):
                if key in result.payload:
                    response[key] = result.payload[key]
            return response
        except QueryUnauthorized as exc:
            return self._unauthorized(str(exc))
        except QueryNotFound as exc:
            return self._unknown(str(exc))
        except Exception:
            logger.exception("query_request_receipt failed")
            return self._unknown("查询失败")

    def sim_get_status(
        self,
        run_id: str | None = None,
        token: str = "",
    ) -> dict[str, Any]:
        try:
            self._authorize("sim_get_status", token)
            rid = str(run_id).strip() if run_id is not None else ""
            status_run_id = rid or None
            source = self._pick_status_source(status_run_id)
            if source is None:
                return self._unknown(self._config_error or "没有可用的仿真状态来源")
            result = source.sim_status(status_run_id)
            response = {"ok": True, "code": OK}
            for key in SIM_STATUS_FIELDS:
                response[key] = result.payload.get(key)
            return response
        except QueryUnauthorized as exc:
            return self._unauthorized(str(exc))
        except QueryNotFound as exc:
            return self._unknown(str(exc))
        except Exception:
            logger.exception("sim_get_status failed")
            return self._unknown("查询失败")


# ── 进程级服务与公开函数 ──────────────────────────────────────────────────────
_SERVICE: A04QueryService | None = None
_SERVICE_LOCK = threading.Lock()
_SERVICE_CONFIG: tuple[str | None, str | None, str | None] | None = None


def _service_config() -> tuple[str | None, str | None, str | None]:
    fixture = os.getenv(ENV_FIXTURE) or None
    raw = os.getenv(ENV_RAW_ROOT) or None
    tokens = os.getenv(ENV_TOKENS) or None
    return fixture, raw, tokens


def get_query_service() -> A04QueryService:
    """取得进程共享的查询服务；配置变化时重建。"""
    global _SERVICE, _SERVICE_CONFIG
    config = _service_config()
    if _SERVICE is not None and _SERVICE_CONFIG == config:
        return _SERVICE
    with _SERVICE_LOCK:
        config = _service_config()
        if _SERVICE is None or _SERVICE_CONFIG != config:
            fixture, raw, _tokens = config
            _SERVICE = A04QueryService(fixture_path=fixture, raw_root=raw)
            _SERVICE_CONFIG = config
        return _SERVICE


def _fallback_error() -> dict[str, Any]:
    return {"ok": False, "code": UNKNOWN_ENTITY, "data": None, "message": "查询失败"}


def query_entity_state(
    run_id: str,
    entity_id: str | None = None,
    group_id: str | None = None,
    version: str = "latest",
    token: str = "",
) -> dict[str, Any]:
    try:
        return get_query_service().query_entity_state(run_id, entity_id, group_id, version, token)
    except Exception:
        logger.exception("query_entity_state wrapper failed")
        return _fallback_error()


def query_request_receipt(
    run_id: str,
    request_id: str,
    include_heartbeat: bool = False,
    token: str = "",
) -> dict[str, Any]:
    try:
        return get_query_service().query_request_receipt(run_id, request_id, include_heartbeat, token)
    except Exception:
        logger.exception("query_request_receipt wrapper failed")
        return _fallback_error()


def sim_get_status(
    run_id: str | None = None,
    token: str = "",
) -> dict[str, Any]:
    try:
        return get_query_service().sim_get_status(run_id, token)
    except Exception:
        logger.exception("sim_get_status wrapper failed")
        return _fallback_error()
