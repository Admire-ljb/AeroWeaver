"""实验一：DEAD 任务全自动跑批（默认 20 轮），只负责采集原料。

链路（与界面操作同构，全部走 /mcp 已注册工具）：
    commander_issue_mission(固定指令)
      → 轮询 commander_get_mission_state 直到 pending_plan 就绪
      → commander_confirm_mission(approved=true)
      → 周期性 commander_get_situation / commander_get_mission_state / 按 kind 取事件
      → 事件流出现“请求清场”（kind=request）时自动 commander_issue_order("CLEARANCE")
      → 全毁或超时 → commander_issue_order("RTB")
      → 落盘 raw/ + 批次级 rounds.csv / summary.json，进入下一轮

职责边界（2026-12-14 起）：本脚本**只采集，不算指标**——
指标由 scripts/experiments/metrics_extractor.py 读 raw/ 另算（六列中文 metrics.csv）。
事件按 kind 分别取（engagement/plan/replan/order/bda/sensor/request），去重后原样落盘。

每轮目录（每轮 6 个文件：raw/ 5 个 + metrics.csv）：
    results/batch_runs/<批次>/round_XX/
      raw/telemetry.csv            AFSIM 录制：全平台轨迹
      raw/events.jsonl             AFSIM 录制：武器/雷达/控制事件
      raw/manifest.json            AFSIM 录制：计数与收尾状态
      raw/llm_io.txt               本轮 LLM 调用完整输入输出（按时间窗切片）
      raw/mission_state.jsonl      meta 首行 + 逐拍快照（含 events_new）
      metrics.csv                  metrics_extractor.py 产出
批次级：``rounds.csv``（一行一轮，运行状态）、``summary.json``。

LLM IO 取证：后端进程需设置环境变量 ``AEROWEAVER_LOG_LLM_IO=1``（写
``logs/llm_io_YYYY-MM-DD.txt``，每次调用记录完整时间戳/输入/输出），
batch_runner 按本轮时间窗切进 ``raw/llm_io.txt``。

可重复性：每轮输入一字不差（固定指令文本），清场/返航由枚举策略决定，消除
“每次打字不一样”的评估干扰。夜里挂机 20 轮，早上看 results/batch_runs/<批次>/。

用法：
    python scripts/experiments/batch_runner.py --rounds 20 --condition script-baseline
    python scripts/experiments/batch_runner.py --rounds 20 --sim-restart-cmd \
        "powershell -ExecutionPolicy Bypass -File run_sead_aw.ps1 -SimOnly"
    python scripts/experiments/metrics_extractor.py results/batch_runs/<批次>/round_01
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from batch_runner_mcp import (  # noqa: E402  (脚本同目录直跑)
    A04_TOOLS,
    DEFAULT_URL,
    call_tool,
    default_a04_token,
    normalize_url,
    open_session,
)
from alignment import find_recording, shared_recordings  # noqa: E402

#: 固定任务指令（与 run_sead_aw.ps1 操作提示里的 DEAD 命令一致，逐次一字不差）。
DEFAULT_MISSION_TEXT = (
    "启动 DEAD（摧毁敌方防空）作战计划。目标是彻底瘫痪敌方防空网络。\n"
    "侦察机前出至防区外高空盘旋，以真实几何航迹发现并标记敌方地面防空节点。\n"
    "两波反辐射无人机（AR-UAV）进入待命空域；ISR 标记已分配雷达目标后才实施反辐射撞击。\n"
    "第一波未摧毁目标由第二波接续；无有效目标者保持待命，不得改打指挥所。\n"
    "炸弹卡车在防区外高空待机，未收到我的清场指令前禁止攻击残余 SAM 发射车和指挥所。\n"
    "所有单位保持数据链畅通，感知、发射和毁伤结果必须如实上报。"
)

#: 一轮跑批的默认轮数（2026-12-10 由 10 轮改为 20 轮）。
DEFAULT_ROUNDS = 20

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_ROOT = REPO_ROOT / "results" / "batch_runs"
DEFAULT_RECORD_ROOT = REPO_ROOT / "results" / "afsim_runs"
#: 一条命令全自动（任务书）：起链 / 停链默认命令。
DEFAULT_STACK_START_CMD = (
    "powershell -ExecutionPolicy Bypass -File scripts/experiments/sim_ctl.ps1 "
    "-Action start -ClockRate 4.0 -SimMinutes 30 -Record")
DEFAULT_STACK_STOP_CMD = (
    "powershell -ExecutionPolicy Bypass -File scripts/experiments/sim_ctl.ps1 -Action stop -WithBackend")

CLEARANCE_REQUEST_MARK = "请求清场"

#: 交战相位 → 归一阶段（与实验二 behavior_metrics.PHASE_STAGE 同词表）。
PHASE_STAGE = {"paired": "claim", "claimed": "claim", "impacting": "impact", "striking": "strike"}

#: 事件按 kind 分别取（DESIGN §2 的全集；不拉全量 200 条）。
EVENT_KINDS = ("engagement", "plan", "replan", "order", "bda", "sensor", "request")

#: 每轮目录只保留原料（raw/）；指标由 metrics_extractor.py 另算（2026-12-14 起本脚本不再算指标）。
ROUND_FILES = ("raw",)

#: rounds.csv 列：一行一轮，只记运行状态（指标不在这里）。
ROUND_CSV_FIELDS = (
    "round", "ok", "mission_id", "condition", "reason", "error",
    "mission_wall_s", "sim_start_s", "sim_end_s", "sim_rate",
    "destroyed", "total", "destroyed_nodes", "alive_nodes", "stuck",
    "clearance_source", "rtb_issued", "round_dir", "recording_status", "recording_dir",
    "started_wall_utc", "finished_wall_utc",
)

#: 事件里的机器号兜底正则（后端已给 robot 时不用）。
ROBOT_RE = re.compile(r"\bUAV[_-]?\d{1,2}\b")


# ── 小工具 ──────────────────────────────────────────────────────────────────
def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _iso_wall(value: Any) -> str:
    """epoch 秒 → ISO-8601 UTC（缺值返回空串，绝不猜）。"""
    number = _num(value)
    if number is None or number <= 0:
        return ""
    return datetime.fromtimestamp(number, timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def _iso_epoch(value: Any) -> float | None:
    """ISO-8601 → epoch 秒（解析失败返回 None）。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _llm_io_enabled() -> bool:
    """与 backend/llm_client._io_trace 使用同一取证开关。"""
    raw = os.getenv("AEROWEAVER_LOG_LLM_IO", "").strip().lower()
    return raw in ("1", "true", "on")


def _split_llm_io_blocks(text: str) -> list[str]:
    """把 logs/llm_io_YYYY-MM-DD.txt 拆成每次 LLM 调用一个文本块。"""
    return [chunk for chunk in re.split(r"(?m)^(?=╔══ )", text)
            if chunk.startswith("╔══ ")]


def _llm_io_block_epoch(block: str) -> float | None:
    """读取最新 _io_trace 块头里的 ISO-8601 时间戳（解析失败返回 None）。

    只识别当前格式：
    - ``╔══ <ISO> ══ <kind> ═════...``
    """
    head = block.splitlines()[0] if block else ""
    if not head.startswith("╔══ "):
        return None
    meta = head[len("╔══ "):].strip()
    match = re.match(
        r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\s+══\s+",
        meta,
    )
    return _iso_epoch(match.group(1)) if match else None


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(value: Any, digits: int = 1) -> Any:
    """CSV 用：None → 空串。"""
    number = _num(value)
    return "" if number is None else round(number, digits)


def _round_or_none(value: Any, digits: int = 1) -> float | None:
    """JSON 用：None 保持 None（不写空串，免得下游当字符串算）。"""
    number = _num(value)
    return None if number is None else round(number, digits)


def _diff(later: Any, earlier: Any, digits: int = 1) -> float | None:
    """双钟差；任一缺失就返回 None（缺值不能当 0）。"""
    a, b = _num(later), _num(earlier)
    if a is None or b is None:
        return None
    return round(a - b, digits)


def _anchor(wall: Any, sim_time: Any = None) -> dict:
    """双钟锚点：wall(epoch，毫秒) + wall_utc + sim_time_s。三者必须来自同一时刻。"""
    number = _num(wall)
    if number is None:
        return {}
    stamp = round(number, 3)
    return {"wall": stamp, "wall_utc": _iso_wall(stamp),
            "sim_time_s": _round_or_none(sim_time)}


def _log(message: str) -> None:
    print(f"[batch {datetime.now().strftime('%H:%M:%S')}] {message}", flush=True)


def _open_retry(path: Path, mode: str, *, encoding: str = "utf-8",
                newline: str | None = None):
    """Windows 上文件刚创建时可能被杀毒/索引短暂占用，open 会抛 PermissionError。

    这里做有限退避重试（约 2 秒总预算），避免整轮因为一次瞬时锁而失败。
    """
    delay = 0.05
    last: PermissionError | None = None
    for _ in range(10):
        try:
            return path.open(mode, encoding=encoding, newline=newline)
        except PermissionError as exc:                      # noqa: PERF203
            last = exc
            time.sleep(delay)
            delay = min(0.5, delay * 1.7)
    raise last                                                        # type: ignore[misc]


def _ensure_csv(path: Path, fields: tuple[str, ...]) -> None:
    """先写表头：即使本轮 0 行采样，文件也必须存在（验收按 7 个文件核对）。"""
    if path.exists() and path.stat().st_size > 0:
        return
    with _open_retry(path, "w", encoding="utf-8-sig", newline="") as handle:
        csv.DictWriter(handle, fieldnames=list(fields)).writeheader()


def _append_csv_row(path: Path, row: dict, fields: tuple[str, ...]) -> None:
    """追加一行；只有第一次（文件为空）用 utf-8-sig 写 BOM，否则会中途插 BOM。"""
    fresh = not path.exists() or path.stat().st_size == 0
    with _open_retry(path, "a", encoding="utf-8-sig" if fresh else "utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields), extrasaction="ignore")
        if fresh:
            writer.writeheader()
        writer.writerow(row)


def _event_kind(event: dict) -> str:
    return str(event.get("kind") or "").strip().lower()


def _event_action(event: dict) -> str:
    return str(event.get("action") or "").strip().lower()


def _event_wall(event: dict | None) -> float | None:
    if not isinstance(event, dict):
        return None
    return _num(event.get("wall"))


def _event_sim(event: dict | None) -> float | None:
    if not isinstance(event, dict):
        return None
    for key in ("sim_time_s", "sim_time", "sim"):
        number = _num(event.get(key))
        if number is not None:
            return number
    return None


def _event_robot(event: dict | None, known_robots: tuple[str, ...] | list[str] = ()) -> str:
    if not isinstance(event, dict):
        return ""
    robot = str(event.get("robot") or "").strip()
    if robot:
        return robot.upper().replace("-", "_")
    upper = str(event.get("text") or "").upper()
    for known in known_robots:
        if known and known.upper() in upper:
            return known.upper().replace("-", "_")
    found = ROBOT_RE.search(upper)
    return found.group(0).replace("-", "_") if found else ""


# ── 事件采集：按 kind 分别取 + 去重 ─────────────────────────────────────────
class EventCollector:
    """事件优先的唯一入口：按 kind 逐个取尾部事件，去重后保序（写盘时按墙钟排序）。

    为什么按 kind：``commander_get_events`` 的窗口是 600 条、``limit`` 上限 200，
    2s 轮询下一次全量拉取会把真正的 engagement/bda 挤出窗口；按 kind 过滤是
    服务端先过滤再取尾，任何一类稀疏事件都不会被别类刷掉。
    """

    def __init__(self, kinds: tuple[str, ...] = EVENT_KINDS, limit: int = 120):
        self.kinds = tuple(kinds)
        self.limit = max(1, min(int(limit), 200))
        self.events: list[dict] = []
        self.kind_ok: set[str] = set()
        self.kind_errors: dict[str, int] = {}
        self._seen: set[tuple] = set()
        self._next_seq = 0

    @staticmethod
    def _key(event: dict) -> tuple:
        return (
            _event_kind(event), _event_action(event),
            str(event.get("node") or ""), str(event.get("robot") or ""),
            str(event.get("reason") or ""),
            str(event.get("wall") or ""), str(event.get("sim_time_s") or ""),
            str(event.get("text") or ""),
        )

    def add(self, events: Any) -> int:
        added = 0
        for event in events or []:
            if not isinstance(event, dict):
                continue
            key = self._key(event)
            if key in self._seen:
                continue
            self._seen.add(key)
            self._next_seq += 1
            stored = dict(event)
            stored["seq"] = self._next_seq        # 单调递增，去重/增量的唯一依据
            self.events.append(stored)
            added += 1
        return added

    async def poll(self, session: Any, safe: Any) -> int:
        """每个 kind 一次调用（7 次/拍）；单类失败只记账，不打断轮次。"""
        added = 0
        for kind in self.kinds:
            payload = await safe(session, "commander_get_events",
                                 {"kind": kind, "limit": self.limit})
            if not isinstance(payload, dict) or not payload or payload.get("ok") is False:
                self.kind_errors[kind] = self.kind_errors.get(kind, 0) + 1
                continue
            self.kind_ok.add(kind)
            added += self.add(payload.get("events") or [])
        return added

    def by_kind(self, kind: str) -> list[dict]:
        wanted = str(kind or "").lower()
        return [event for event in self.events if _event_kind(event) == wanted]

    def sorted_events(self) -> list[dict]:
        """按墙钟（再按仿真钟）排序：落盘顺序即真时间线，内容原样不动。"""
        def sort_key(event: dict) -> tuple:
            return (_event_wall(event) or 0.0, _event_sim(event) or 0.0)
        return sorted(self.events, key=sort_key)


# ── 选项与轮次记录 ──────────────────────────────────────────────────────────
@dataclass
class BatchOptions:
    url: str = DEFAULT_URL
    a04_token: str = ""                       # 默认取 AEROWEAVER_A04_TOKEN；否则白名单第一个
    mission_text: str = DEFAULT_MISSION_TEXT
    rounds: int = DEFAULT_ROUNDS
    start_round: int = 1                       # 续跑：从第几轮开始（1=从头）
    resume_dir: Path | None = None             # 续跑：复用已有批次目录（保留已完成的轮次）
    condition: str = "script-baseline"        # 条件标签（写进 round.json / rounds.csv）
    poll_s: float = 2.0
    plan_timeout_s: float = 300.0
    mission_timeout_s: float = 5400.0
    clearance_policy: str = "on-request"      # on-request | immediate | off
    clearance_grace_s: float = 420.0          # on-request 下等待请求的兜底下限
    clearance_delay_s: float = 0.0            # 请求后延迟多久下达（模拟人审阅）
    rtb_on_finish: bool = True
    output_dir: Path = field(default_factory=lambda: DEFAULT_OUTPUT_ROOT)
    record_root: Path = field(default_factory=lambda: DEFAULT_RECORD_ROOT)
    event_limit: int = 120                    # 每个 kind 每次取多少条
    sim_restart_cmd: str = ""
    restart_scope: str = "sim"                # sim=只重启仿真(保后端) | full=整栈重启+batch重连
    sim_ready_timeout_s: float = 900.0
    wait_for_manual_restart: bool = False
    allow_sim_reuse: bool = False
    continue_on_error: bool = True
    max_consecutive_errors: int = 3
    # 一条命令全自动（任务书要求）：起全链 → 遥测稳定门槛 → 跑 → 优雅停链
    stack_start_cmd: str = ""
    stack_stop_cmd: str = ""
    telemetry_robots: int = 0                 # 连续两拍达到该存活数才算就绪；0=不检查
    telemetry_timeout_s: float = 180.0


@dataclass
class RoundRecord:
    """一轮的运行事实：只保留落盘与运行判定需要的字段（指标由 metrics_extractor 另算）。"""

    round: int
    ok: bool = False
    mission_id: str = ""
    reason: str = ""
    error: str = ""
    condition: str = ""
    mission_text: str = ""
    sim_rate: float | None = None

    # 双钟锚点：{"wall": epoch, "wall_utc": iso, "sim_time_s": float|None}
    issued: dict = field(default_factory=dict)
    pending_ready: dict = field(default_factory=dict)
    confirmed: dict = field(default_factory=dict)
    backend_anchors: dict = field(default_factory=dict)
    rtb_issued: bool = False
    clearance_source: str = ""

    # 预案
    pending_plan: dict = field(default_factory=dict)

    # 战场结果 / 运行
    destroyed: int = 0
    total: int = 0
    destroyed_nodes: list[str] = field(default_factory=list)
    alive_nodes: list[str] = field(default_factory=list)
    stuck: list[dict] = field(default_factory=list)
    sim_start_s: float | None = None
    sim_end_s: float | None = None
    mission_wall_s: float | None = None
    started_wall_utc: str = ""
    finished_wall_utc: str = ""

    # 采集
    events: EventCollector | None = None
    event_cursor: int = 0          # 已写进快照 events_new 的事件游标
    snapshots: list[dict] = field(default_factory=list)
    timeline: list[dict] = field(default_factory=list)
    round_dir: Path | None = None

    # 录制对齐
    recording_dir: str = ""
    recording_status: str = ""
    recording_shared: bool = False

    def mark(self, event: str, **detail: Any) -> None:
        self.timeline.append({"wall_utc": _now_utc(),
                              "mono_s": round(time.monotonic(), 3),
                              "event": event, **detail})

    def csv_row(self) -> dict:
        return {
            "round": self.round,
            "ok": int(self.ok),
            "mission_id": self.mission_id,
            "condition": self.condition,
            "reason": self.reason,
            "error": self.error,
            "mission_wall_s": _fmt(self.mission_wall_s, 1),
            "sim_start_s": _fmt(self.sim_start_s, 1),
            "sim_end_s": _fmt(self.sim_end_s, 1),
            "sim_rate": _fmt(self.sim_rate, 2),
            "destroyed": self.destroyed,
            "total": self.total,
            "destroyed_nodes": ";".join(self.destroyed_nodes),
            "alive_nodes": ";".join(self.alive_nodes),
            "stuck": ";".join(f"{item['target']}:{item['stage']}" for item in self.stuck),
            "clearance_source": self.clearance_source,
            "rtb_issued": int(self.rtb_issued),
            "round_dir": self.round_dir.name if self.round_dir else "",
            "recording_status": self.recording_status,
            "recording_dir": self.recording_dir,
            "started_wall_utc": self.started_wall_utc,
            "finished_wall_utc": self.finished_wall_utc,
        }


class BatchRunner:
    """串行 20 轮：一轮失败不拖垮整批（连续业务失败超过阈值才中止）。"""

    def __init__(self, options: BatchOptions, *, session_factory=open_session):
        self.options = options
        self.session_factory = session_factory
        if options.resume_dir is not None:
            self.out_dir = Path(options.resume_dir)
            self.batch_id = self.out_dir.name
        else:
            self.batch_id = f"batch_{_stamp()}_{secrets.token_hex(3)}"
            self.out_dir = Path(options.output_dir) / self.batch_id
        self.rounds: list[RoundRecord] = []
        self._previous_rows = self._read_previous_rounds()
        self._consecutive_errors = 0
        self._tool_failures: dict[str, int] = {}

    def _read_previous_rounds(self) -> list[dict]:
        """续跑时读取已有 rounds.csv，用于汇总里合并历史轮次。"""
        path = self.out_dir / "rounds.csv"
        if not path.exists():
            return []
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                return [row for row in csv.DictReader(handle) if row.get("round")]
        except Exception:
            return []

    # ── 一条命令的起栈/停链（任务书：清理代理环境 → 拉起全链 → … → 优雅停链） ──
    @staticmethod
    def _run_command(command: str, label: str) -> bool:
        if not command:
            return True
        _log(f"{label}：{command}")
        try:
            completed = subprocess.run(shlex.split(command, posix=False),
                                       cwd=str(REPO_ROOT), check=False)
        except Exception as exc:                              # noqa: BLE001
            _log(f"{label}无法执行：{type(exc).__name__}: {exc}")
            return False
        if completed.returncode != 0:
            _log(f"{label}退出码 {completed.returncode}")
            return False
        return True

    # ── 对外入口 ────────────────────────────────────────────────────────────
    async def run(self) -> dict:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        _log(f"批次 {self.batch_id}：{self.options.rounds} 轮，输出 {self.out_dir}")
        _log(f"MCP {normalize_url(self.options.url)}；清场策略 {self.options.clearance_policy}；"
             f"条件标签 {self.options.condition or '-'}；重启范围 {self.options.restart_scope}")
        self._write_summary(self._summary(status="running"))
        aborted_reason = ""
        start_index = max(1, int(self.options.start_round))
        if start_index > 1 or self._previous_rows:
            _log(f"续跑：从第 {start_index} 轮开始（已有 {len(self._previous_rows)} 轮记录）")
        full = self.options.restart_scope == "full"
        # 一条命令全自动（任务书）：清旧栈 → 拉起全链；子进程继承 LLM IO 取证开关。
        if self.options.stack_start_cmd:
            os.environ.setdefault("AEROWEAVER_LOG_LLM_IO", "1")
            if self.options.stack_stop_cmd:
                self._run_command(self.options.stack_stop_cmd, "清理旧栈")
            if not self._run_command(self.options.stack_start_cmd, "拉起全链"):
                aborted_reason = "stack-start-failed"
                _log("全链拉起失败，本批中止")
        try:
            try:
                for index in range(start_index, self.options.rounds + 1):
                    if aborted_reason:
                        break
                    # full：先整栈重启（后端也重启），之后每轮重新建 MCP 会话。
                    if index > start_index and full:
                        if not await self._restart_stack(index):
                            aborted_reason = "sim-not-ready"
                            _log(f"第 {index} 轮起中止：整栈重启失败")
                            break
                    async with self.session_factory(self.options.url) as session:
                        if index == start_index:
                            names = await self._session_tools(session)
                            _log(f"工具就绪：{len(names)} 个")
                            if self.options.telemetry_robots > 0:
                                if not await self._wait_telemetry_ready(session):
                                    aborted_reason = "telemetry-not-ready"
                                    _log(f"遥测稳定门槛未通过：{self.options.telemetry_robots} "
                                         f"架存活未达连续两拍")
                                    break
                        if index > start_index:
                            ready = (await self._wait_sim_ready(
                                session, previous_time=None,
                                timeout=self.options.sim_ready_timeout_s) if full
                                else await self._prepare_next_round(session, index))
                            if not ready:
                                aborted_reason = "sim-not-ready"
                                _log(f"第 {index} 轮起中止：仿真未就绪")
                                break
                        record = await self._run_round(session, index)
                    # 业务失败（plan-timeout / wall-timeout / 异常）同样计入连续失败：
                    # 只数异常的话，夜里 19 连 plan-timeout 会一直空转到早上。
                    self._consecutive_errors = 0 if record.ok else self._consecutive_errors + 1
                    self.rounds.append(record)
                    _log(self._describe(record))
                    if self._consecutive_errors >= self.options.max_consecutive_errors:
                        aborted_reason = "consecutive-failures"
                        _log(f"连续 {self._consecutive_errors} 轮失败，中止整批（熔断）")
                        break
                    if not self.options.continue_on_error and not record.ok:
                        aborted_reason = "fail-fast"
                        _log("遇错即停（--fail-fast）")
                        break
            except Exception as exc:                          # noqa: BLE001  连接/协议层
                aborted_reason = "session-failed"
                _log(f"批次异常中止：{type(exc).__name__}: {exc}")
        finally:
            summary = self._summary(status="aborted" if aborted_reason else "finished")
            summary["aborted_reason"] = aborted_reason
            self._write_summary(summary)
            if self.options.stack_start_cmd and self.options.stack_stop_cmd:
                self._run_command(self.options.stack_stop_cmd, "优雅停链")
            self._consolidate_recordings()
            _log(f"批次结束：{summary['ok_rounds']}/{summary['rounds']} 轮成功，"
                 f"结果见 {self.out_dir}")
        return summary

    def _consolidate_recordings(self) -> None:
        """整批结束后，把只被一轮使用的录制原件并入该轮 raw/。

        后端仍在运行时录制器还持有文件句柄：复制可以做（读句柄允许），删除往往失败，
        此时保留源目录，停掉后端后再跑 scripts/experiments/consolidate_runs.py 即可。
        多轮共享同一录制目录时不动（共享样本不能拆）。
        """
        groups: dict[str, list[RoundRecord]] = {}
        for record in self.rounds:
            directory = str(record.recording_dir or "")
            if directory:
                groups.setdefault(directory, []).append(record)
        for directory, records in groups.items():
            if len(records) != 1 or records[0].round_dir is None:
                continue
            raw_dir = records[0].round_dir / "raw"
            if not raw_dir.is_dir():
                continue
            try:
                for name in ("telemetry.csv", "events.jsonl", "manifest.json"):
                    source = Path(directory) / name
                    if source.is_file():
                        shutil.copy2(source, raw_dir / name)
                try:
                    Path(directory).rmdir()
                except OSError:
                    _log(f"录制源目录被占用，保留：{directory}（停止后端后运行 "
                         f"scripts/experiments/consolidate_runs.py 合并）")
            except OSError as exc:
                _log(f"录制原件归并未完成（{directory}）：{exc}")

    async def _wait_telemetry_ready(self, session: Any) -> bool:
        """任务书：遥测稳定门槛——连续两拍达到 N 架存活，才允许下发任务。"""
        deadline = time.monotonic() + max(1.0, self.options.telemetry_timeout_s)
        stable = 0
        need = max(1, int(self.options.telemetry_robots))
        while time.monotonic() < deadline:
            situation = await self._safe(session, "commander_get_situation")
            robots = (situation.get("world") or {}).get("robots") or {}
            alive = sum(1 for item in robots.values()
                        if not (isinstance(item, dict) and item.get("alive") is False))
            if alive >= need:
                stable += 1
                if stable >= 2:
                    return True
            else:
                stable = 0
            await asyncio.sleep(max(0.05, self.options.poll_s))
        return False

    # ── 单轮 ────────────────────────────────────────────────────────────────
    def _new_record(self, index: int) -> RoundRecord:
        round_dir = self.out_dir / f"round_{index:02d}"
        round_dir.mkdir(parents=True, exist_ok=True)
        record = RoundRecord(
            round=index, condition=self.options.condition,
            mission_text=self.options.mission_text, round_dir=round_dir,
            events=EventCollector(limit=self.options.event_limit),
            started_wall_utc=_now_utc(),
        )
        return record

    async def _run_round(self, session: Any, index: int) -> RoundRecord:
        record = self._new_record(index)
        try:
            await self._round_body(session, record)
        except Exception as exc:                              # noqa: BLE001  单轮兜底
            record.reason = record.reason or "exception"
            record.error = f"{type(exc).__name__}: {exc}"
            record.ok = False
            record.finished_wall_utc = record.finished_wall_utc or _now_utc()
            _log(f"第 {index} 轮异常：{type(exc).__name__}: {exc}")
        try:
            await self._collect_final(session, record)
        except Exception as exc:                              # noqa: BLE001
            record.error = record.error or f"collect-failed: {type(exc).__name__}: {exc}"
            _log(f"第 {index} 轮收尾采集失败：{type(exc).__name__}: {exc}")
        try:
            self._persist_round(record)
        except Exception as exc:                              # noqa: BLE001
            record.ok = False
            record.reason = record.reason or "persist-failed"
            record.error = record.error or f"persist-failed: {type(exc).__name__}: {exc}"
            _log(f"第 {index} 轮落盘失败：{type(exc).__name__}: {exc}")
        return record

    async def _round_body(self, session: Any, record: RoundRecord) -> None:
        options = self.options

        # 轮首清槽：后端 pending 是模块级单槽，上一轮 plan-timeout 未 confirm 的方案
        # 会残留并让本轮“秒拿到方案”（等于确认了上轮的排产产物）。
        try:
            cleared = await call_tool(session, "commander_confirm_mission", {"approved": False})
            record.mark("clear_pending_slot", ok=bool(cleared.get("ok")))
        except Exception as exc:                              # noqa: BLE001
            record.mark("clear_pending_slot", ok=False, error=str(exc))

        # 下达锚点（wall + 下达时刻的 sim）。
        status = await self._safe(session, "sim_get_status")
        record.issued = _anchor(time.time(), status.get("sim_time_s"))
        issued = await call_tool(session, "commander_issue_mission",
                                 {"message": options.mission_text}, timeout=60.0)
        if not issued.get("ok"):
            raise RuntimeError(f"commander_issue_mission 拒绝：{issued.get('error')}")
        record.mark("issue_mission", accepted=bool(issued.get("accepted")))

        pending = await self._wait_pending(session)
        if pending is None:
            record.reason = "plan-timeout"
            record.error = f"{options.plan_timeout_s:.0f}s 内未生成待确认方案"
            record.mission_wall_s = None
            record.finished_wall_utc = _now_utc()
            record.mark("plan_timeout", limit_s=options.plan_timeout_s)
            return

        ready_status = await self._safe(session, "sim_get_status")
        record.pending_ready = _anchor(time.time(), ready_status.get("sim_time_s"))
        record.pending_plan = dict((pending or {}).get("pending_plan") or {})
        record.mark("pending_ready")

        confirmed = await call_tool(session, "commander_confirm_mission", {"approved": True})
        if not confirmed.get("ok"):
            raise RuntimeError(f"commander_confirm_mission 拒绝：{confirmed.get('error')}")
        start_status = await self._safe(session, "sim_get_status")
        record.confirmed = _anchor(time.time(), start_status.get("sim_time_s"))
        record.mark("confirm_mission")
        mission_started = time.monotonic()

        await self._drive_mission(session, record, mission_started)

        if options.rtb_on_finish and record.reason in {
            "mission-complete", "all-destroyed", "mission-timeout", "wall-timeout", "sim-ended",
        }:
            record.rtb_issued = await self._issue_rtb(session, record)
        record.mission_wall_s = time.monotonic() - mission_started
        record.ok = record.reason in {"mission-complete", "all-destroyed"}
        record.finished_wall_utc = _now_utc()

    async def _wait_pending(self, session: Any) -> dict | None:
        """轮询到待确认方案就绪（参谋 LLM 分解耗时由此量测）。"""
        deadline = time.monotonic() + max(1.0, self.options.plan_timeout_s)
        while time.monotonic() < deadline:
            state = await self._safe(session, "commander_get_mission_state")
            if state.get("ok") and state.get("pending_plan"):
                return state
            await asyncio.sleep(max(0.02, self.options.poll_s))
        return None

    async def _drive_mission(self, session: Any, record: RoundRecord,
                             mission_started: float) -> None:
        """盯进展：清场策略 + 结束判定（全毁 / 任务相位 / 仿真结束 / 墙钟超时）。"""
        options = self.options
        deadline = mission_started + max(10.0, options.mission_timeout_s)
        clearance_issued = False
        request_seen_mono: float | None = None

        while True:
            snapshot = await self._poll_once(session, record)
            sim = snapshot["sim"]

            request = self._clearance_request(record.events.by_kind("request")
                                              if record.events else [])
            if request is not None and request_seen_mono is None:
                request_seen_mono = time.monotonic()
                record.mark("clearance_request", sim_time_s=_event_sim(request),
                            robot=_event_robot(request),
                            text=str(request.get("text") or "")[:120])

            if not clearance_issued and options.clearance_policy != "off":
                clearance_issued = await self._maybe_clearance(
                    session, record, snapshot, request_seen_mono, mission_started, clearance_issued,
                )

            reason = self._terminal_reason(snapshot)
            if reason:
                record.reason = reason
                sim_now = _num(sim.get("sim_time_s"))
                if reason in {"mission-complete", "all-destroyed", "sim-ended"}:
                    record.sim_end_s = _round_or_none(sim_now)
                # 早晨复盘的核心字段：没打掉的目标各自卡在哪个交战阶段（直接读工具返回）。
                record.stuck = self._stuck_stages(snapshot, record.alive_nodes)
                record.mark("terminal", reason=reason, stuck=record.stuck)
                return
            if time.monotonic() > deadline:
                record.reason = "wall-timeout"
                # 夜间最常见的失败模式就是“卡住不结束”，这一拍也必须留下卡点阶段。
                record.stuck = self._stuck_stages(snapshot, record.alive_nodes)
                record.mark("wall_timeout", limit_s=options.mission_timeout_s,
                            stuck=record.stuck)
                return
            await asyncio.sleep(max(0.02, options.poll_s))

    async def _maybe_clearance(self, session: Any, record: RoundRecord, snapshot: dict,
                               request_seen_mono: float | None, mission_started: float,
                               already: bool) -> bool:
        options = self.options
        policy = options.clearance_policy
        elapsed = time.monotonic() - mission_started
        source = ""
        if policy == "immediate":
            source = "immediate"
        elif policy == "on-request" and request_seen_mono is not None:
            if time.monotonic() - request_seen_mono >= options.clearance_delay_s:
                source = "request"
        elif policy == "on-request" and elapsed >= options.clearance_grace_s:
            # 兜底：请求事件可能被事件流水窗口挤掉，超时后仍按固定策略放行。
            source = "grace"
        if not source:
            return already
        order = await call_tool(session, "commander_issue_order", {"order": "CLEARANCE"})
        if order.get("ok"):
            record.clearance_source = source
            record.mark("issue_clearance", source=source,
                        sim_time_s=snapshot["sim"].get("sim_time_s"))
            _log(f"第 {record.round} 轮：清场已下达（{source}）")
            return True
        _log(f"第 {record.round} 轮：清场被拒绝 {order.get('error')}")
        return already

    async def _issue_rtb(self, session: Any, record: RoundRecord) -> bool:
        try:
            order = await call_tool(session, "commander_issue_order", {"order": "RTB"})
        except Exception as exc:                              # noqa: BLE001
            _log(f"第 {record.round} 轮：RTB 调用失败 {type(exc).__name__}: {exc}")
            return False
        ok = bool(order.get("ok"))
        record.mark("issue_rtb", ok=ok)
        # 返航需要几拍才落到各机航路；再采两帧态势即收尾，不延长仿真。
        for _ in range(2):
            await asyncio.sleep(max(0.02, self.options.poll_s))
            try:
                await self._poll_once(session, record)
            except Exception:                                 # noqa: BLE001
                break
        return ok

    # ── 采集与判定 ──────────────────────────────────────────────────────────
    async def _poll_once(self, session: Any, record: RoundRecord) -> dict:
        """一拍：任务摘要 + 仿真状态 + 态势 + 按 kind 取事件，并追加一条快照。

        先读 mission_state 再读 sim：这一拍的 sim 必须是这一拍态势对应的时刻
        （顺序反过来会让快照/summary 差一拍，8x 下就是 8 仿真秒的错位）。"""
        mission = await self._safe(session, "commander_get_mission_state")
        sim = await self._safe(session, "sim_get_status")
        situation = await self._safe(session, "commander_get_situation")
        if record.events is not None:
            await record.events.poll(session, self._safe)
        snapshot = {"sim": sim, "mission": mission, "situation": situation}
        self._apply_snapshot(record, snapshot)
        self._record_snapshot(record, snapshot)
        return snapshot

    async def _safe(self, session: Any, name: str, args: dict | None = None) -> dict:
        call_args = dict(args or {})
        if name in A04_TOOLS and "token" not in call_args and self.options.a04_token:
            call_args["token"] = self.options.a04_token
        try:
            return await call_tool(session, name, call_args)
        except Exception as exc:                              # noqa: BLE001
            hits = self._tool_failures.get(name, 0) + 1
            self._tool_failures[name] = hits
            if hits <= 2:        # 只报前两次，避免 900 拍轮询把日志刷爆
                _log(f"工具 {name} 调用失败（本拍按空值处理）：{type(exc).__name__}: {exc}")
            return {}

    def _apply_snapshot(self, record: RoundRecord, snapshot: dict) -> None:
        sim = snapshot.get("sim") or {}
        mission = snapshot.get("mission") or {}
        summary = mission.get("summary") or {}

        if record.sim_start_s is None and _num(sim.get("sim_time_s")) is not None:
            record.sim_start_s = _round_or_none(sim.get("sim_time_s"))
        if record.sim_rate is None and _num(sim.get("sim_rate")) is not None:
            record.sim_rate = _num(sim.get("sim_rate"))
        if not record.mission_id:
            record.mission_id = str(summary.get("mission_id") or sim.get("mission_id") or "")

        if summary:
            record.destroyed_nodes = [str(node) for node in summary.get("nodes_destroyed") or []]
            record.alive_nodes = [str(node) for node in summary.get("nodes_alive") or []]
            record.destroyed = len(record.destroyed_nodes)
            record.total = int(summary.get("nodes_total") or 0)
            # 后端自报的指挥侧锚点（mission_issued_wall / pending_ready_wall /
            # mission_started_wall）：分解/确认时延的权威口径，缺就留空不编造。
            for key in ("mission_issued_wall", "pending_ready_wall", "mission_started_wall"):
                value = _num(summary.get(key))
                if value is not None:
                    record.backend_anchors[key] = round(value, 3)

    def _record_snapshot(self, record: RoundRecord, snapshot: dict) -> None:
        """逐拍快照原样写入 raw/mission_state.jsonl（指标不读快照时间，只作人工翻阅）。"""
        sim = snapshot.get("sim") or {}
        summary = (snapshot.get("mission") or {}).get("summary") or {}
        sim_time = _num(sim.get("sim_time_s"))
        wall = round(time.time(), 3)
        all_events = record.events.events if record.events else []
        new_events = [dict(event) for event in all_events[record.event_cursor:]]
        record.event_cursor = len(all_events)

        record.snapshots.append({
            "wall": wall,
            "wall_utc": _iso_wall(wall),
            "mono_s": round(time.monotonic(), 3),
            "sim_time_s": sim_time,
            "sim_rate": _num(sim.get("sim_rate")),
            "phase": str(summary.get("phase") or sim.get("mission_phase") or ""),
            "radar_clear": int(bool(summary.get("radar_clear"))),
            "alive_nodes": [str(node) for node in (summary.get("nodes_alive") or [])],
            "destroyed_nodes": [str(node) for node in (summary.get("nodes_destroyed") or [])],
            "pending_plan_ready": int(bool((snapshot.get("mission") or {}).get("pending_plan"))),
            "events_total": len(all_events),
            "events_new": new_events,
            "summary": {
                "plan_source": dict(summary.get("plan_source") or {}),
                "initial_plan_source": dict(summary.get("initial_plan_source") or {}),
                "replan_llm_results": {
                    str(robot): list(outcomes)
                    for robot, outcomes in (summary.get("replan_llm_results") or {}).items()
                },
                "commander_source": str(summary.get("commander_source") or ""),
                "commander_render_source": str(summary.get("commander_render_source") or ""),
                "preplan": dict(summary.get("preplan") or {}),
                "preplan_fallback": dict(summary.get("preplan_fallback") or {}),
                "node_destroyed_by": dict(summary.get("node_destroyed_by") or {}),
                "marked_nodes": {str(key): dict(value)
                                 for key, value in (summary.get("marked_nodes") or {}).items()},
            },
        })

    @staticmethod
    def _clearance_request(events: list[dict]) -> dict | None:
        for event in reversed(events or []):
            if _event_kind(event) == "request" and (
                _event_action(event) in {"clearance_request", "clearance"}
                or CLEARANCE_REQUEST_MARK in str(event.get("text") or "")
            ):
                return event
        return None

    @staticmethod
    def _stuck_stages(snapshot: dict, alive_nodes: list[str]) -> list[dict]:
        """未摧毁目标在终止时刻的最后一个交战阶段（归一成 claim/impact/strike 词表）。

        这就是“哪轮哪个目标没打掉、卡在哪个阶段”的答案：claim=认领后没推进，
        impact=撞击在飞，strike=已发射待 BDA，none=无人认领。词表与实验二
        milestones.csv 的 stage 列一致，两张表可直接联查。"""
        if not alive_nodes:
            return []
        world = (snapshot.get("situation") or {}).get("world") or {}
        seen: dict[str, dict] = {}
        for item in world.get("engagements") or []:
            if not isinstance(item, dict):
                continue
            node = str(item.get("target") or "")
            if node in alive_nodes:
                raw = str(item.get("phase") or "")
                seen[node] = {"target": node, "stage": PHASE_STAGE.get(raw, raw or "none"),
                              "robot": str(item.get("robot") or "")}
        return [seen.get(node, {"target": node, "stage": "none", "robot": ""})
                for node in alive_nodes]

    @staticmethod
    def _terminal_reason(snapshot: dict) -> str:
        summary = (snapshot.get("mission") or {}).get("summary") or {}
        phase = str(summary.get("phase") or "")
        if phase == "complete":
            return "mission-complete"
        if phase == "timeout":
            return "mission-timeout"
        if phase == "cancelled":
            return "mission-cancelled"
        if summary.get("nodes_alive") == [] and summary.get("nodes_total"):
            return "all-destroyed"
        sim = snapshot.get("sim") or {}
        active = bool(sim.get("mission_active"))
        if sim.get("ended") and not active:
            return "sim-ended"
        return ""

    async def _session_tools(self, session: Any) -> list[str]:
        from batch_runner_mcp import list_tool_names
        return await list_tool_names(session)

    # ── 收尾：补一遍事件 + 录制目录对齐 ─────────────────────────────────────
    async def _collect_final(self, session: Any, record: RoundRecord) -> None:
        # 收尾再取一次事件：终局 bda/order 往往就在最后一拍之后才落地。
        if record.events is not None:
            try:
                await record.events.poll(session, self._safe)
            except Exception:                                 # noqa: BLE001
                pass
        # 指标计算已迁到 metrics_extractor.py（2026-12-14）；这里只做录制目录对齐。
        # 录制目录对齐（alignment.py）：状态如实记 ok / not-found / disabled / no-mission-id。
        found = find_recording(self.options.record_root, record.mission_id)
        record.recording_dir = found["dir"]
        record.recording_status = found["status"]

    async def _restart_stack(self, next_index: int) -> bool:
        """full 模式：整栈重启（后端+AFSIM+桥），随后由调用方重新建 MCP 会话。"""
        command = self.options.sim_restart_cmd
        if not command:
            _log("full 重启范围需要 --sim-restart-cmd（整栈启动命令）")
            return False
        _log(f"第 {next_index} 轮前整栈重启：{command}")
        try:
            completed = subprocess.run(shlex.split(command, posix=False), shell=False, check=False)
        except Exception as exc:                              # noqa: BLE001
            _log(f"整栈重启命令无法执行：{type(exc).__name__}: {exc}")
            return False
        if completed.returncode != 0:
            _log(f"整栈重启退出码 {completed.returncode}，中止本批")
            return False
        return await self._wait_backend_http(self.options.sim_ready_timeout_s)

    async def _wait_backend_http(self, timeout: float) -> bool:
        """整栈重启后先等后端 /api/status 就绪（MCP 会话才能在之后建立）。"""
        base = normalize_url(self.options.url).rstrip("/")
        if base.endswith("/mcp"):
            base = base[: -len("/mcp")]
        url = base + "/api/status"
        import urllib.request

        deadline = time.monotonic() + max(10.0, timeout)
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=2.0) as response:
                    payload = json.loads(response.read().decode("utf-8", "replace"))
                if payload.get("initialized"):
                    _log(f"后端就绪：{url}")
                    return True
            except Exception:                                 # noqa: BLE001
                pass
            await asyncio.sleep(2.0)
        _log("等后端 /api/status 超时")
        return False

    async def _prepare_next_round(self, session: Any, next_index: int) -> bool:
        """下一轮开始前确保仿真回到可跑状态（AFSIM 目标状态不会自愈）。"""
        options = self.options
        status = await self._safe(session, "sim_get_status")
        ended = bool(status.get("ended"))
        alive = bool(status.get("alive"))
        sim_time = status.get("sim_time_s")
        if options.sim_restart_cmd:
            _log(f"第 {next_index} 轮前重启仿真：{options.sim_restart_cmd}")
            try:
                # 阻塞等待重启完成是刻意的：下一轮必须看到新的仿真时刻才开跑。
                completed = subprocess.run(shlex.split(options.sim_restart_cmd, posix=False),
                                           shell=False, check=False)
            except Exception as exc:                          # noqa: BLE001
                _log(f"重启命令无法执行：{type(exc).__name__}: {exc}")
                return False
            if completed.returncode != 0:
                # 非 0 退出意味着仿真没拉起来（端口占用/文件缺失/脚本报错）：
                # 直接中止，不让团队空等 sim_ready_timeout（默认 900s）。
                _log(f"重启命令退出码 {completed.returncode}，中止本批（见上一条命令输出）")
                return False
            return await self._wait_sim_ready(session, previous_time=sim_time,
                                              timeout=options.sim_ready_timeout_s)
        if alive and not ended and options.allow_sim_reuse:
            _log(f"第 {next_index} 轮复用当前仿真（--allow-sim-reuse）")
            return True
        if alive and not ended:
            _log("仿真仍在运行且未到 end_time：复用同一场景会让各轮不可比。"
                 "请加 --sim-restart-cmd 自动重启，或 --allow-sim-reuse 明确复用。")
            return False
        if options.wait_for_manual_restart:
            _log("等待手动重启 AFSIM（--wait-for-manual-restart）……")
            return await self._wait_sim_ready(session, previous_time=sim_time,
                                              timeout=options.sim_ready_timeout_s)
        _log("仿真已结束：请重启 AFSIM（或提供 --sim-restart-cmd / --wait-for-manual-restart）")
        return False

    async def _wait_sim_ready(self, session: Any, *, previous_time: Any, timeout: float) -> bool:
        deadline = time.monotonic() + max(10.0, timeout)
        while time.monotonic() < deadline:
            status = await self._safe(session, "sim_get_status")
            current = status.get("sim_time_s")
            reset = (previous_time is None or current is None
                     or float(current) <= float(previous_time) + 1.0)
            if status.get("alive") and not status.get("ended") and reset:
                _log(f"仿真就绪：T={current}s rate={status.get('sim_rate')}")
                return True
            await asyncio.sleep(max(0.5, self.options.poll_s))
        return False

    # ── 落盘：一轮一个文件夹（6 个文件：raw/ 5 个 + metrics.csv） ────────────
    def _persist_round(self, record: RoundRecord) -> None:
        """落 raw/ 原料，并顺手算出 metrics.csv。"""
        round_dir = record.round_dir or (self.out_dir / f"round_{record.round:02d}")
        round_dir.mkdir(parents=True, exist_ok=True)
        self._persist_raw(record, round_dir)
        self._write_metrics(round_dir)
        _ensure_csv(self.out_dir / "rounds.csv", ROUND_CSV_FIELDS)
        _append_csv_row(self.out_dir / "rounds.csv", record.csv_row(), ROUND_CSV_FIELDS)

    @staticmethod
    def _write_metrics(round_dir: Path) -> None:
        """读本轮 raw/ 算 metrics.csv（六列中文）。失败不影响原料落盘。"""
        try:
            import metrics_extractor
            meta, snapshots, events = metrics_extractor.load_round(round_dir)
            rows = metrics_extractor.build_rows(meta, snapshots, events)
            metrics_extractor.write_csv(rows, round_dir / "metrics.csv")
        except Exception as exc:                              # noqa: BLE001
            _log(f"metrics.csv 生成失败：{type(exc).__name__}: {exc}")

    # ── raw/ 原料（每轮 5 个文件，指标脚本的唯一输入） ───────────────────────
    def _persist_raw(self, record: RoundRecord, round_dir: Path) -> None:
        """本轮 raw/ 原料（任务书要求的 5 个文件；黑板事件折进快照的 events_new）：

        raw/mission_state.jsonl      第 1 行 meta（三个锚点），其后逐拍快照（含 events_new）
        raw/telemetry.csv / events.jsonl / manifest.json   AFSIM 录制器原件（仅取证）
        raw/llm_io.txt               本轮 LLM 调用完整输入输出（按时间窗切片）
        """
        raw_dir = round_dir / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)

        # 收尾阶段还有事件没进任何快照（例如最后一拍之后才到的销毁）→ 挂到最后一个快照。
        all_events = record.events.events if record.events else []
        remaining = [dict(event) for event in all_events[record.event_cursor:]]
        if remaining:
            if record.snapshots:
                record.snapshots[-1].setdefault("events_new", []).extend(remaining)
            else:
                record.snapshots.append({"wall": round(time.time(), 3),
                                         "events_new": remaining})
            record.event_cursor = len(all_events)

        with _open_retry(raw_dir / "mission_state.jsonl", "w", encoding="utf-8") as handle:
            handle.write(json.dumps(self._mission_meta(record), ensure_ascii=False) + "\n")
            for snapshot in record.snapshots:
                handle.write(json.dumps(snapshot, ensure_ascii=False) + "\n")

        self._copy_recording(record, raw_dir)
        self._copy_llm_io(record, raw_dir)

    def _copy_llm_io(self, record: RoundRecord, raw_dir: Path) -> None:
        """把本轮时间窗内的 LLM 调用取证（AEROWEAVER_LOG_LLM_IO）切进 raw/llm_io.txt。

        后端按 ``AEROWEAVER_LOG_LLM_IO=1`` 写 ``logs/llm_io_YYYY-MM-DD.txt``：每次调用
        一个 ``╔══ ... ═══`` 文本块，块内含完整时间戳/输入/输出。这里按本轮
        时间窗筛选后原样拼接；开关未开或文件不存在时写空文件，不中断本轮。
        """
        blocks: list[str] = []
        if not _llm_io_enabled():
            _log("llm_io 未开启（后端/环境需设置 AEROWEAVER_LOG_LLM_IO=1）")
        else:
            sources = sorted((REPO_ROOT / "logs").glob("llm_io_*.txt"))
            if not sources:
                _log("llm_io 源文件不存在：logs/llm_io_YYYY-MM-DD.txt"
                     "（后端请以 AEROWEAVER_LOG_LLM_IO=1 启动）")
            start = _iso_epoch(record.started_wall_utc)
            end = _iso_epoch(record.finished_wall_utc)
            for source in sources:
                try:
                    text = source.read_text(encoding="utf-8")
                except OSError as exc:
                    _log(f"llm_io 读取失败：{exc}")
                    continue
                for block in _split_llm_io_blocks(text):
                    ts = _llm_io_block_epoch(block)
                    if ts is None:
                        continue
                    if start is not None and ts < start:
                        continue
                    if end is not None and ts > end:
                        continue
                    blocks.append(block.rstrip("\n"))
        try:
            payload = "\n\n".join(blocks)
            if payload:
                payload += "\n"
            (raw_dir / "llm_io.txt").write_text(payload, encoding="utf-8")
        except OSError:
            pass

    def _mission_meta(self, record: RoundRecord) -> dict:
        """mission_state.jsonl 第 1 行：三个墙钟锚点 + 录制目录 + 倍速。"""
        backend = record.backend_anchors or {}
        sources = {}

        def pick(backend_key: str, anchor: dict) -> float | None:
            value = _num(backend.get(backend_key))
            if value is not None:
                sources[backend_key] = "backend"
                return value
            fallback = _num((anchor or {}).get("wall"))
            sources[backend_key] = "script" if fallback is not None else ""
            return fallback

        issued = pick("mission_issued_wall", record.issued)
        ready = pick("pending_ready_wall", record.pending_ready)
        started = pick("mission_started_wall", record.confirmed)
        return {
            "type": "meta",
            "mission_id": record.mission_id,
            "mission_issued_wall": issued,
            "pending_ready_wall": ready,
            "mission_started_wall": started,
            "anchors_source": sources,
            "recording_dir": record.recording_dir,
            "sim_rate": _round_or_none(record.sim_rate, 2),
            "poll_s": self.options.poll_s,
            "pending_plan": record.pending_plan,
        }

    @staticmethod
    def _copy_recording(record: RoundRecord, raw_dir: Path) -> None:
        """复制 AFSIM 录制器三个原件（仅取证/复核，指标不读它们）。

        不写额外的 source 记录文件：源目录已写在批次级 rounds.csv 的 recording_dir 列。
        """
        source = Path(record.recording_dir) if record.recording_dir else None
        if source is None or not source.is_dir():
            return
        for name in ("telemetry.csv", "events.jsonl", "manifest.json"):
            src = source / name
            if not src.is_file():
                continue
            try:
                shutil.copy2(src, raw_dir / name)
            except OSError as exc:                              # noqa: BLE001
                _log(f"录制文件复制失败（{src}）：{exc}")

    def _summary(self, *, status: str) -> dict:
        rounds = self.rounds
        ok = [item for item in rounds if item.ok]
        prev_rows = self._previous_rows
        prev_ok = sum(1 for row in prev_rows if str(row.get("ok")) == "1")
        total_rounds = len(prev_rows) + len(rounds)
        total_ok = prev_ok + len(ok)
        durations = [item.mission_wall_s for item in ok if item.mission_wall_s is not None]
        sims = [item.sim_end_s for item in ok if item.sim_end_s is not None]
        shared = shared_recordings([item.recording_dir for item in rounds])
        for item in rounds:
            item.recording_shared = bool(shared.get(item.recording_dir or ""))
        return {
            "status": status,
            "batch_id": self.batch_id,
            "batch_dir": str(self.out_dir),
            "url": normalize_url(self.options.url),
            "condition": self.options.condition,
            "rounds_requested": self.options.rounds,
            "rounds": total_rounds,
            "ok_rounds": total_ok,
            "failed_rounds": total_rounds - total_ok,
            "success_rate": (round(total_ok / total_rounds, 3) if total_rounds else None),
            "previous_rounds": len(prev_rows),
            "previous_ok_rounds": prev_ok,
            "resumed": bool(prev_rows or self.options.start_round > 1),
            "mission_text": self.options.mission_text,
            "clearance_policy": self.options.clearance_policy,
            "clearance_sources": {
                source: sum(1 for item in rounds if item.clearance_source == source)
                for source in ("request", "immediate", "grace")
            },
            "avg_mission_wall_s": round(sum(durations) / len(durations), 1) if durations else None,
            "avg_sim_end_s": round(sum(sims) / len(sims), 1) if sims else None,
            "avg_destroyed": round(sum(item.destroyed for item in ok) / len(ok), 2) if ok else None,
            "totals": {
                "events": sum(len(item.events.events) if item.events else 0 for item in rounds),
            },
            "mission_ids": [item.mission_id for item in rounds if item.mission_id],
            "round_dirs": [item.round_dir.name if item.round_dir else "" for item in rounds],
            # 早上一眼看完：哪一轮、哪个目标没打掉、卡在哪个阶段。
            "failed_targets": [
                {"round": item.round, "target": stuck["target"], "stage": stuck["stage"],
                 "robot": stuck.get("robot", "")}
                for item in rounds for stuck in item.stuck
            ],
            # 同一录制目录被多轮命中 = 这几轮混录在一份数据里，不能当独立样本。
            "shared_recordings": {directory: hits for directory, hits in shared.items()},
        }

    def _write_summary(self, summary: dict) -> None:
        (self.out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @staticmethod
    def _describe(record: RoundRecord) -> str:
        state = "成功" if record.ok else "失败"
        detail = record.reason or record.error
        clearance = record.clearance_source or "-"
        return (f"第 {record.round} 轮{state}：{detail}；毁伤 {record.destroyed}/{record.total}；"
                f"清场={clearance}；RTB={'是' if record.rtb_issued else '否'}；"
                f"事件 {len(record.events.events) if record.events else 0} 条；"
                f"耗时 {_fmt(record.mission_wall_s, 1)}s")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="实验一：DEAD 任务全自动跑批（默认 20 轮，每轮一个文件夹，全部经 /mcp 工具）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--a04-token", default=default_a04_token(),
                        dest="a04_token",
                        help="可选：覆盖批处理 A04 Token（默认取 AEROWEAVER_A04_TOKEN，否则白名单第一个）")
    parser.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS)
    parser.add_argument("--start-round", type=int, default=1, dest="start_round",
                        help="续跑：从第几轮开始（默认 1=从头）")
    parser.add_argument("--resume-dir", default="", dest="resume_dir",
                        help="续跑：复用已有批次目录（保留已完成轮次与 rounds.csv）")
    parser.add_argument("--condition", default="script-baseline",
                        help="条件标签（写进 round.json/rounds.csv）")
    parser.add_argument("--poll", type=float, default=2.0, dest="poll_s")
    parser.add_argument("--plan-timeout", type=float, default=300.0, dest="plan_timeout_s")
    parser.add_argument("--mission-timeout", type=float, default=5400.0, dest="mission_timeout_s")
    parser.add_argument("--clearance-policy", choices=("on-request", "immediate", "off"),
                        default="on-request")
    parser.add_argument("--clearance-grace", type=float, default=420.0, dest="clearance_grace_s")
    parser.add_argument("--clearance-delay", type=float, default=0.0, dest="clearance_delay_s")
    parser.add_argument("--no-rtb", action="store_false", dest="rtb_on_finish")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_ROOT), dest="output_dir")
    parser.add_argument("--record-root", default=str(DEFAULT_RECORD_ROOT), dest="record_root")
    parser.add_argument("--event-limit", type=int, default=120, dest="event_limit",
                        help="每个 kind 每次取多少条事件（服务端上限 200）")
    parser.add_argument("--sim-restart-cmd", default="", dest="sim_restart_cmd")
    parser.add_argument("--restart-scope", choices=("sim", "full"), default="sim",
                        dest="restart_scope",
                        help="sim=只重启仿真并保留后端；full=整栈重启且每轮重建 MCP 会话")
    parser.add_argument("--sim-ready-timeout", type=float, default=900.0, dest="sim_ready_timeout_s")
    parser.add_argument("--wait-for-manual-restart", action="store_true")
    parser.add_argument("--allow-sim-reuse", action="store_true")
    parser.add_argument("--fail-fast", action="store_false", dest="continue_on_error")
    parser.add_argument("--max-consecutive-failures", type=int, default=3,
                        dest="max_consecutive_errors",
                        help="连续失败多少轮后熔断中止（含 plan/wall-timeout，默认 3）")
    parser.add_argument("--mission-text-file", default="",
                        help="从文件读取固定任务指令（默认内置 DEAD 固定文本）")
    parser.add_argument(
        "--stack-start-cmd", default=DEFAULT_STACK_START_CMD, dest="stack_start_cmd",
        help="一条命令拉起全链（默认 sim_ctl start + LLM IO 开关）；传空串则不动外部栈")
    parser.add_argument(
        "--stack-stop-cmd", default=DEFAULT_STACK_STOP_CMD, dest="stack_stop_cmd",
        help="结束时优雅停链（默认 sim_ctl stop -WithBackend）")
    parser.add_argument("--no-stack-control", action="store_true",
                        help="不自动启停全链（外部已起好时用）")
    parser.add_argument("--telemetry-robots", type=int, default=8, dest="telemetry_robots",
                        help="遥测稳定门槛：连续两拍达到多少架存活（0=不检查）")
    parser.add_argument("--telemetry-timeout", type=float, default=180.0,
                        dest="telemetry_timeout_s")
    return parser


def options_from_args(args: argparse.Namespace) -> BatchOptions:
    mission_text = DEFAULT_MISSION_TEXT
    if args.mission_text_file:
        mission_text = Path(args.mission_text_file).read_text(encoding="utf-8").strip()
    return BatchOptions(
        url=args.url,
        a04_token=str(getattr(args, "a04_token", "") or "").strip(),
        mission_text=mission_text, rounds=max(1, int(args.rounds)),
        start_round=max(1, int(getattr(args, "start_round", 1) or 1)),
        resume_dir=(Path(args.resume_dir) if getattr(args, "resume_dir", "") else None),
        condition=str(getattr(args, "condition", "") or ""),
        poll_s=max(0.05, float(args.poll_s)),
        plan_timeout_s=float(args.plan_timeout_s),
        mission_timeout_s=float(args.mission_timeout_s),
        clearance_policy=args.clearance_policy,
        clearance_grace_s=float(args.clearance_grace_s),
        clearance_delay_s=float(args.clearance_delay_s),
        rtb_on_finish=bool(args.rtb_on_finish),
        output_dir=Path(args.output_dir), record_root=Path(args.record_root),
        event_limit=max(1, int(getattr(args, "event_limit", 120))),
        sim_restart_cmd=args.sim_restart_cmd,
        restart_scope=str(getattr(args, "restart_scope", "sim") or "sim"),
        sim_ready_timeout_s=float(args.sim_ready_timeout_s),
        wait_for_manual_restart=bool(args.wait_for_manual_restart),
        allow_sim_reuse=bool(args.allow_sim_reuse),
        continue_on_error=bool(args.continue_on_error),
        max_consecutive_errors=max(1, int(args.max_consecutive_errors)),
        stack_start_cmd=("" if getattr(args, "no_stack_control", False)
                         else str(getattr(args, "stack_start_cmd", "") or "")),
        stack_stop_cmd=("" if getattr(args, "no_stack_control", False)
                        else str(getattr(args, "stack_stop_cmd", "") or "")),
        telemetry_robots=max(0, int(getattr(args, "telemetry_robots", 0) or 0))
        if not getattr(args, "no_stack_control", False) else 0,
        telemetry_timeout_s=float(getattr(args, "telemetry_timeout_s", 180.0)),
    )


def exit_code(summary: dict) -> int:
    """夜间自动化的退出码语义：0=请求轮数全部成功；1=部分成功；2=全失败。"""
    requested = int(summary.get("rounds_requested") or 0)
    ok = int(summary.get("ok_rounds") or 0)
    if ok and ok >= requested:
        return 0
    return 1 if ok else 2


async def _main_async(options: BatchOptions) -> int:
    runner = BatchRunner(options)
    summary = await runner.run()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return exit_code(summary)


def main(argv: list[str] | None = None) -> int:
    # 日志按 UTF-8 输出：CSV 是 utf-8-sig，重定向日志若跟控制台 GBK 混着来，复盘必乱码。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        # 控制台/重定向流不支持 reconfigure 时按默认编码输出，不因日志编码中断批次。
        pass
    args = build_parser().parse_args(argv)
    options = options_from_args(args)
    try:
        return asyncio.run(_main_async(options))
    except KeyboardInterrupt:
        _log("收到中断，已落盘的结果保留在输出目录")
        return 130
    except ValueError as exc:
        _log(f"URL 参数非法：{exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
