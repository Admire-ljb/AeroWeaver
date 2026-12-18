#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""metrics_extractor.py —— 读一轮实验的 raw/ 原料，产出 metrics.csv（长表）。

用法：
    python scripts/experiments/metrics_extractor.py experiments/<batch>/round_01

产出：<round_dir>/metrics.csv（UTF-8 带 BOM），六列中文表头：
    类别, 指标, 对象, 数值, 单位, 数据来源
原料：raw/mission_state.jsonl（meta + 逐拍快照，黑板事件在快照的 events_new 里）
口径：
    * 所有耗时用「墙钟」；缺失写「—」，绝不填 0；
    * 缺原料文件 → 直接报错退出（退出码 2），不产出半成品；
    * 每个数值都能按「数据来源」列回到 raw/ 里的具体行复核。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

DASH = "—"
HEADERS = ("类别", "指标", "对象", "数值", "单位", "数据来源")

# 平台/节点名单优先取后端口径；取不到时退回固定场景名单（DEAD 集群）。
try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    from sead import doctrine as _doctrine

    ROBOTS = tuple(_doctrine.ROBOT_IDS)
    NODES = tuple(_doctrine.NODE_PRIORITY)
    RADAR_NODES = tuple(_doctrine.RADAR_TARGET_PRIORITY)
except Exception:  # noqa: BLE001  脚本要能脱离后端独立运行
    ROBOTS = tuple(f"UAV_{i}" for i in range(1, 9))
    NODES = ("R_S01", "R_S02", "R_F01", "R_C01", "R_G01")
    RADAR_NODES = ("R_S01", "R_S02", "R_F01", "R_G01")

ACTION_CN = {
    "claim": "认领", "release": "释放", "reassign": "改派",
    "seed_applied": "预案认领", "seed_fallback": "预案回退",
    "impact": "撞击", "shot": "发射", "destroy": "摧毁",
}
KIND_CN = {"isr": "ISR", "arm": "AR", "striker": "战斗机"}


def _robot_kind(robot: str) -> str:
    try:
        return str((_doctrine.ROSTER.get(robot) or {}).get("kind") or "")
    except Exception:  # noqa: BLE001  (脚本脱离后端也要能跑)
        if robot == "UAV_1":
            return "isr"
        if robot in {f"UAV_{index}" for index in range(2, 7)}:
            return "arm"
        if robot in {"UAV_7", "UAV_8"}:
            return "striker"
        return ""


def _kind_label(robot: str) -> str:
    return KIND_CN.get(_robot_kind(robot), "")


def _claim_kind_prefix(robot: str) -> str:
    label = _kind_label(robot)
    if not label:
        return ""
    # 例：AR 认领 / UAV_4、战斗机认领 / UAV_8
    return "战斗机" if label == "战斗机" else f"{label} "


# ── 基础工具 ────────────────────────────────────────────────────────────────
def _num(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _text(value: Any, digits: int = 3) -> str:
    number = _num(value)
    if number is None:
        return DASH
    text = f"{number:.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


def _wall(event: dict | None) -> float | None:
    return _num((event or {}).get("wall"))


def _kind(event: dict) -> str:
    return str(event.get("kind") or "").strip().lower()


def _action(event: dict) -> str:
    return str(event.get("action") or "").strip().lower()


def _first(events: list[dict], *, action: str | None = None,
           kind: str | None = None, node: str | None = None,
           actions: set[str] | None = None) -> dict | None:
    for event in events:
        if action is not None and _action(event) != action:
            continue
        if actions is not None and _action(event) not in actions:
            continue
        if kind is not None and _kind(event) != kind:
            continue
        if node is not None and str(event.get("node") or "") != node:
            continue
        return event
    return None


def _event_at(events: list[dict], action: str) -> dict | None:
    """按事件自带 wall 取最早的一条（不是按发现顺序）。"""
    matched = [e for e in events if _action(e) == action and _wall(e) is not None]
    return min(matched, key=lambda e: _wall(e)) if matched else None


def _destroy_events(events: list[dict]) -> list[dict]:
    return [e for e in events
            if _action(e) == "destroy" and _wall(e) is not None]


def _src(name: str, line: int | None = None) -> str:
    return f"{name}#{line}" if line else name


# ── 行构造 ──────────────────────────────────────────────────────────────────
def _row(category: str, metric: str, obj: str, value: str, unit: str, source: str) -> dict:
    return {"类别": category, "指标": metric, "对象": obj,
            "数值": value, "单位": unit, "数据来源": source}


def _dur_row(category: str, metric: str, obj: str, later: Any, earlier: Any,
             source: str) -> dict:
    """时长行：缺值写「—」；时间倒序（如 grace 模式下清场早于雷达清空）也写「—」
    并在来源里注明，避免把负的“时长”当成正常数值。"""
    a, b = _num(later), _num(earlier)
    if a is None or b is None:
        return _row(category, metric, obj, DASH, "秒", source)
    if a < b:
        note = f"{source}（时间倒序）" if source and source != DASH else "（时间倒序）"
        return _row(category, metric, obj, DASH, "秒", note)
    return _row(category, metric, obj, _text(round(a - b, 3)), "秒", source)


# ── 原料读取 ────────────────────────────────────────────────────────────────
def load_round(round_dir: Path) -> tuple[dict, list[dict], list[dict]]:
    """返回 (meta, snapshots, events)。

    黑板事件折在每拍快照的 ``events_new`` 里（按 seq 去重）；事件的 ``_line``
    记的是它所在快照的行号，指标据此可回到 mission_state.jsonl 复核。
    缺文件/坏行抛 ValueError，由 main 转成退出码 2。
    """
    raw = round_dir / "raw"
    state_path = raw / "mission_state.jsonl"
    if not state_path.is_file():
        raise ValueError(f"缺少原料文件：{state_path}")

    meta: dict | None = None
    snapshots: list[dict] = []
    events: list[dict] = []
    seen_seq: set = set()
    with state_path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"mission_state.jsonl#{line_no} 非法 JSON：{exc}") from exc
            if item.get("type") == "meta":
                meta = {**item, "_line": line_no}
                continue
            item["_line"] = line_no
            for event in item.get("events_new") or []:
                if not isinstance(event, dict):
                    continue
                seq = event.get("seq")
                if seq is not None:
                    if seq in seen_seq:
                        continue
                    seen_seq.add(seq)
                stored = dict(event)
                stored["_line"] = line_no
                events.append(stored)
            snapshots.append(item)
    if meta is None:
        raise ValueError("mission_state.jsonl 缺少 meta 首行（任务锚点）")
    return meta, snapshots, events


def last_summary(snapshots: list[dict]) -> tuple[int | None, dict]:
    """末个带 summary 关键字段的快照（状态类指标的来源）。"""
    for snap in reversed(snapshots):
        summary = snap.get("summary") or {}
        if any(key in summary and summary.get(key) for key in (
                "plan_source", "initial_plan_source", "commander_source",
                "commander_render_source", "replan_llm_results", "preplan",
                "preplan_fallback", "node_destroyed_by", "marked_nodes")):
            return snap.get("_line"), summary
    return None, {}


def _pick_label(plan_source: dict, robot: str) -> str:
    """首次选择来源：只有 llm 算大模型，其余（含 LLM 校验失败）算确定性回退。"""
    raw = str((plan_source or {}).get(robot) or "").strip().lower()
    if not raw:
        return DASH
    return "大模型" if raw == "llm" else "确定性回退"


def _final_plan_label(value: Any) -> str:
    """最终计划来源：把动态认领/清剿与“LLM 校验失败回退”区分开。"""
    raw = str(value or "").strip().lower()
    if not raw:
        return DASH
    return {
        "llm": "大模型",
        "llm_invalid_fallback": "LLM失败回退",
        "fallback": "确定性回退",
        "dynamic_claim": "动态认领",
        "mopup": "清剿认领",
    }.get(raw, "确定性回退")


def _commander_label(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return DASH
    return "大模型" if raw.startswith("llm") else "确定性回退"


def _event_clock(event: dict | None) -> str:
    wall = _wall(event)
    if wall is None:
        return DASH
    return datetime.fromtimestamp(wall).strftime("%H:%M:%S")


def _render_label(value: Any) -> str:
    """参谋第二段（命令渲染）LLM 是否成功。"""
    raw = str(value or "").strip().lower()
    if not raw:
        return DASH
    return {
        "llm": "大模型成功",
        "deterministic_fallback": "LLM失败回退",
        "not_attempted": "未尝试（分解未用LLM）",
    }.get(raw, DASH)


def _replan_llm_label(results: dict | None, robot: str) -> str:
    """一次或多次重规划的 LLM 结果（仅新快照有 replan_llm_results 字段）。"""
    if results is None:
        return DASH
    outcomes = [str(item) for item in (results.get(robot) or [])]
    ok = sum(1 for item in outcomes if item == "llm_ok")
    failed = sum(1 for item in outcomes if item == "llm_failed")
    other = len(outcomes) - ok - failed
    if other:
        return f"成功 {ok} / 失败 {failed + other}"
    return f"成功 {ok} / 失败 {failed}"


# ── 指标实现 ────────────────────────────────────────────────────────────────
def build_rows(meta: dict, snapshots: list[dict], events: list[dict]) -> list[dict]:
    rows: list[dict] = []
    meta_src = _src("mission_state.jsonl", meta.get("_line"))
    issued = _num(meta.get("mission_issued_wall"))
    ready = _num(meta.get("pending_ready_wall"))
    started = _num(meta.get("mission_started_wall"))
    summary_line, summary = last_summary(snapshots)
    summary_src = _src("mission_state.jsonl", summary_line)

    # ── A 决策时延 ──────────────────────────────────────────────────────
    rows.append(_dur_row(
        "决策时延", "参谋分解耗时", DASH, ready, issued, meta_src))

    plan_source = summary.get("plan_source") or {}
    # 旧快照没有 initial_plan_source，退化为 plan_source（仅影响历史数据）。
    initial_plan_source = summary.get("initial_plan_source") or plan_source
    for robot in ROBOTS:
        rows.append(_row(
            "决策时延", "初始分解来源", robot,
            _pick_label(initial_plan_source, robot), DASH, summary_src))
    rows.append(_row(
        "决策时延", "初始分解来源", "全队",
        _commander_label(summary.get("commander_source")), DASH, summary_src))
    rows.append(_row(
        "决策时延", "参谋命令渲染", DASH,
        _render_label(summary.get("commander_render_source")), DASH, summary_src))
    for robot in ROBOTS:
        rows.append(_row(
            "机制生效", "最终计划来源", robot,
            _final_plan_label(plan_source.get(robot)), DASH, summary_src))

    replan_events = [e for e in events if _kind(e) == "replan"]
    replans = Counter(str(e.get("robot") or "未知") for e in replan_events)
    for robot in ROBOTS:
        rows.append(_row(
            "决策时延", "每机重规划次数", robot,
            str(int(replans.get(robot, 0))), "次", "mission_state.jsonl"))
    rows.append(_row(
        "决策时延", "每机重规划次数", "合计",
        str(int(sum(replans.values()))), "次", "mission_state.jsonl"))
    replan_llm_results = summary.get("replan_llm_results")
    for robot in ROBOTS:
        rows.append(_row(
            "决策时延", "重规划LLM结果", robot,
            _replan_llm_label(replan_llm_results, robot), DASH, summary_src))

    rows.append(_dur_row(
        "决策时延", "确认时延", DASH, started, ready, meta_src))

    # ── B 任务进程 ──────────────────────────────────────────────────────
    first_isr = _event_at(events, "isr_mark")
    rows.append(_dur_row(
        "任务进程", "首个 ISR 标记时刻", DASH, _wall(first_isr), issued,
        _src("mission_state.jsonl", (first_isr or {}).get("_line"))))

    destroys = _destroy_events(events)
    first_kill = min(destroys, key=lambda e: _wall(e)) if destroys else None
    radar_destroyed = [e for e in destroys
                       if str(e.get("node") or "") in set(RADAR_NODES)]
    radar_clear = max(radar_destroyed, key=lambda e: _wall(e)) if radar_destroyed else None
    clearance = _event_at(events, "clearance")
    rtb = _event_at(events, "rtb")

    # 清场与雷达清空没有固定先后（人工/脚本可在雷达全清前放行战斗机），
    # 全程分段按实际先后生成，避免把正常事件呈现成“时间倒序”。
    clearance_wall = _wall(clearance)
    radar_clear_wall = _wall(radar_clear)
    if (
        clearance_wall is not None and radar_clear_wall is not None
        and clearance_wall < radar_clear_wall
    ):
        clear_segment = (
            "全程：清场→雷达清空", radar_clear_wall, clearance_wall,
            _src("mission_state.jsonl", (radar_clear or {}).get("_line")),
        )
    else:
        clear_segment = (
            "全程：雷达清空→清场", clearance_wall, radar_clear_wall,
            _src("mission_state.jsonl", (clearance or {}).get("_line")),
        )

    segments = (
        ("全程：下发→分解就绪", ready, issued, meta_src),
        ("全程：分解就绪→确认", started, ready, meta_src),
        ("全程：确认→首杀", _wall(first_kill), started,
         _src("mission_state.jsonl", (first_kill or {}).get("_line"))),
        ("全程：首杀→雷达清空", _wall(radar_clear), _wall(first_kill),
         _src("mission_state.jsonl", (radar_clear or {}).get("_line"))),
        clear_segment,
        ("全程：清场→返航", _wall(rtb), _wall(clearance),
         _src("mission_state.jsonl", (rtb or {}).get("_line"))),
    )
    for label, later, earlier, source in segments:
        rows.append(_dur_row("任务进程", "各节点分段耗时", label, later, earlier, source))

    for node in NODES:
        # 动态认领优先；没有动态认领的节点（只被预案 seed 过）用 seed_applied 当起点。
        claim = (_first(events, node=node, actions={"claim", "reassign", "pair"})
                 or _first(events, node=node, action="seed_applied"))
        shot = _first(events, node=node, action="shot")
        impact = _first(events, node=node, action="impact")
        destroyed = _first(events, node=node, action="destroy")
        middle = shot or impact
        middle_name = "发射" if shot else ("撞击" if impact else DASH)
        rows.append(_dur_row(
            "任务进程", "各节点分段耗时", f"{node}：认领→{middle_name}",
            _wall(middle), _wall(claim),
            _src("mission_state.jsonl", (middle or {}).get("_line"))))
        rows.append(_dur_row(
            "任务进程", "各节点分段耗时", f"{node}：{middle_name}→摧毁",
            _wall(destroyed), _wall(middle),
            _src("mission_state.jsonl", (destroyed or {}).get("_line"))))
        rows.append(_dur_row(
            "任务进程", "各节点分段耗时", f"{node}：认领→摧毁",
            _wall(destroyed), _wall(claim),
            _src("mission_state.jsonl", (destroyed or {}).get("_line"))))

    destroyed_by = summary.get("node_destroyed_by") or {}
    for node in NODES:
        killer = str(destroyed_by.get(node) or "")
        rows.append(_row(
            "任务进程", "战果归属", node, killer or "未摧毁", DASH, summary_src))

    # ── C 机制生效 ──────────────────────────────────────────────────────
    pending_plan = meta.get("pending_plan") or {}
    target_plan = {str(k): str(v) for k, v in (pending_plan.get("target_plan") or {}).items() if v}
    summary_applied = {
        str(k): str(v) for k, v in (summary.get("preplan") or {}).items() if v
    }
    summary_fallback = {
        str(k): str(v) for k, v in (summary.get("preplan_fallback") or {}).items() if v
    }
    # 事件是历史记录：RTB 会清空黑板 seeded/seed_fallbacks，但 seed_applied/seed_fallback
    # 事件仍在。优先用事件统计；极旧快照没有这些事件时才退回 summary。
    applied_events = [
        event for event in events
        if _kind(event) == "plan" and _action(event) == "seed_applied"
    ]
    fallback_events = [
        event for event in events
        if _kind(event) == "plan" and _action(event) == "seed_fallback"
    ]
    if applied_events or fallback_events:
        use_events = True
        applied_robots = {
            str(event.get("robot") or "") for event in applied_events
            if event.get("robot")
        }
        fallback_robots = {
            str(event.get("robot") or "") for event in fallback_events
            if event.get("robot")
        }
        applied_count = len(applied_robots)
        fallback_count = len(fallback_robots)
        applied_source = (
            _src("mission_state.jsonl", applied_events[0].get("_line"))
            if applied_events else summary_src
        )
        fallback_source = (
            _src("mission_state.jsonl", fallback_events[0].get("_line"))
            if fallback_events else summary_src
        )
        computed_source = applied_source
    else:
        use_events = False
        applied_count = len(summary_applied)
        fallback_count = len(summary_fallback)
        applied_source = fallback_source = summary_src
        computed_source = summary_src

    planned = (
        len(target_plan) if target_plan
        else max(len(summary_applied) + len(summary_fallback), applied_count)
    )
    # 生效数是开局实际 seed 成功的数量；之后回退的机器人仍算“曾生效”。
    skipped = (
        max(0, planned - applied_count)
        if use_events
        else max(0, planned - applied_count - fallback_count)
    )
    rate = (applied_count / planned * 100.0) if planned else None
    c1_source = meta_src if target_plan else summary_src

    rows.append(_row(
        "机制生效", "预案认领生效与回退", "预案计划数", str(planned), "次", c1_source))
    rows.append(_row(
        "机制生效", "预案认领生效与回退", "预案生效数", str(applied_count), "次",
        applied_source))
    rows.append(_row(
        "机制生效", "预案认领生效与回退", "预案回退数", str(fallback_count), "次",
        fallback_source))
    rows.append(_row(
        "机制生效", "预案认领生效与回退", "预案跳过数", str(skipped), "次",
        computed_source))
    rows.append(_row(
        "机制生效", "预案认领生效与回退", "生效率",
        DASH if rate is None else f"{rate:.1f}%", "百分比", computed_source))

    for event in events:
        action = _action(event)
        if action not in ("claim", "release", "reassign", "seed_applied"):
            continue
        node = str(event.get("node") or DASH)
        clock = _event_clock(event)
        robot = str(event.get("robot") or "").strip()
        if action == "seed_applied":
            value = ACTION_CN[action] + (f" / {robot}" if robot else "")
            label = _kind_label(robot)
            if label:
                value += f"（{label}）"
        else:
            value = (
                _claim_kind_prefix(robot)
                + ACTION_CN.get(action, action)
                + (f" / {robot}" if robot else "")
            )
        rows.append(_row(
            "机制生效", "认领簿变动轨迹",
            f"{node} @{clock}" if clock != DASH else node,
            value, DASH,
            _src("mission_state.jsonl", event.get("_line"))))

    # ── D 人在回路 ──────────────────────────────────────────────────────
    # 就绪→请求：全体战斗机中“最早就绪”到“最早清场请求”的差值，不按机拆分。
    request = _event_at(events, "clearance_request")
    ready = _event_at(events, "clearance_ready")
    rows.append(_dur_row(
        "人在回路", "清场响应时延", "就绪→请求",
        _wall(request), _wall(ready),
        _src("mission_state.jsonl", (request or {}).get("_line"))))
    rows.append(_dur_row(
        "人在回路", "清场响应时延", "请求→下达",
        _wall(clearance), _wall(request),
        _src("mission_state.jsonl", (clearance or {}).get("_line"))))

    last_kill = max(destroys, key=lambda e: _wall(e)) if destroys else None
    rows.append(_dur_row(
        "人在回路", "返航时延", "任务终结→返航",
        _wall(rtb), _wall(last_kill),
        _src("mission_state.jsonl", (rtb or {}).get("_line"))))
    rows.append(_dur_row(
        "人在回路", "返航时延", "末次毁伤→返航",
        _wall(rtb), _wall(last_kill),
        _src("mission_state.jsonl", (last_kill or {}).get("_line"))))
    return rows


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(HEADERS), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 raw/ 原料生成 metrics.csv")
    parser.add_argument("round_dir", help="一轮实验目录（含 raw/ 子目录）")
    parser.add_argument("--out", default="", help="输出文件，默认 <round_dir>/metrics.csv")
    args = parser.parse_args(argv)

    round_dir = Path(args.round_dir)
    if not round_dir.is_dir():
        print(f"目录不存在：{round_dir}", file=sys.stderr)
        return 2
    try:
        meta, snapshots, events = load_round(round_dir)
        rows = build_rows(meta, snapshots, events)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    output = Path(args.out) if args.out else round_dir / "metrics.csv"
    write_csv(rows, output)
    print(f"写出 {len(rows)} 行 → {output}")
    missing = sum(1 for row in rows if row["数值"] == DASH)
    if missing:
        print(f"其中 {missing} 行缺值（已写“{DASH}”）", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
