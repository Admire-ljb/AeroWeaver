"""实时监控窗口：每 N 秒拉一次 MCP 状态，在终端画一张"全项目运行态"看板。

用法（单独开一个 PowerShell 窗口）：
    python scripts/experiments/live_monitor.py
    python scripts/experiments/live_monitor.py --interval 1 --url http://127.0.0.1:5001/mcp/
    python scripts/experiments/live_monitor.py --once                 # 只打印一帧

也可以直接跑 `watch.ps1`（新开窗口 + UTF-8 代码页）。
只读：仅调用 get_* 与 sim_get_status，不发任何指令。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from batch_runner_mcp import DEFAULT_URL, call_tool, normalize_url, open_session  # noqa: E402

CLEAR = "\033[2J\033[H"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
CYAN = "\033[36m"


def _call(name: str, value) -> str:
    try:
        return str(value)
    except Exception:
        return "-"


def _fmt_sim(value) -> str:
    return "-" if value is None else f"{float(value):.1f}s"


def _bar(done: int, total: int, width: int = 24) -> str:
    if not total:
        return "[" + "-" * width + "]"
    filled = max(0, min(width, round(width * done / total)))
    return "[" + "#" * filled + "." * (width - filled) + f"] {done}/{total}"


async def _fetch(session) -> dict:
    sim = await call_tool(session, "sim_get_status", timeout=10)
    mission = await call_tool(session, "commander_get_mission_state", timeout=10)
    situation = await call_tool(session, "commander_get_situation", timeout=10)
    events = await call_tool(session, "commander_get_events", {"limit": 12}, timeout=10)
    return {
        "sim": sim,
        "summary": (mission or {}).get("summary") or {},
        "world": (situation or {}).get("world") or {},
        "events": (events or {}).get("events") or [],
    }


def _newest_batch(repo_root: Path) -> dict:
    root = repo_root / "results" / "batch_runs"
    if not root.is_dir():
        return {}
    dirs = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
    if not dirs:
        return {}
    batch = dirs[0]
    info = {"name": batch.name}
    rounds_csv = batch / "rounds.csv"
    if rounds_csv.exists():
        try:
            lines = rounds_csv.read_text(encoding="utf-8-sig", errors="replace").strip().splitlines()
            info["rounds_done"] = max(0, len(lines) - 1)
            if len(lines) > 1:
                head = lines[0].split(",")
                row = lines[-1].split(",")
                record = dict(zip(head, row))
                info["last"] = {
                    "round": record.get("round", "?"),
                    "ok": record.get("ok", "?"),
                    "reason": record.get("reason", ""),
                    "destroyed": record.get("destroyed", "?"),
                    "total": record.get("total", "?"),
                }
        except Exception:
            pass
    return info


def _render(data: dict, batch: dict, url: str) -> str:
    sim = data["sim"]
    summary = data["summary"]
    world = data["world"]
    events = data["events"]

    lines: list[str] = []
    lines.append(f"{BOLD}AeroWeaver 实时看板{RESET}  {DIM}{datetime.now().strftime('%H:%M:%S')}  {normalize_url(url)}{RESET}")

    clock = _fmt_sim(sim.get("sim_time_s"))
    rate = sim.get("sim_rate")
    state = "运行中" if sim.get("alive") and not sim.get("ended") else ("时钟停" if sim.get("ended") else "无状态流")
    color = GREEN if state == "运行中" else YELLOW
    lines.append(f"仿真：T={clock:<9} 倍速={_call('rate', rate):<4} {color}{state}{RESET}"
                 f"   任务：{summary.get('phase') or sim.get('mission_phase') or '-'}  "
                 f"id={summary.get('mission_id') or sim.get('mission_id') or '-'}")

    destroyed = summary.get("nodes_destroyed") or []
    alive = summary.get("nodes_alive") or []
    total = summary.get("nodes_total") or (len(destroyed) + len(alive))
    radar = "清" if summary.get("radar_clear") else "未清"
    clearance = "已清场" if summary.get("clearance") else "未清场"
    lines.append(f"目标：{_bar(len(destroyed), total)}  雷达网:{radar}  交战规则:{clearance}")
    if alive:
        lines.append(f"{DIM}存活目标：{', '.join(alive)}{RESET}")
    if destroyed:
        by = summary.get("node_destroyed_by") or {}
        lines.append(f"{GREEN}已摧毁：{', '.join(f'{n}({by.get(n, '?')})' for n in destroyed)}{RESET}")

    robots = world.get("robots") or {}
    if robots:
        parts = []
        for rid in sorted(robots):
            item = robots[rid] or {}
            mark = "×" if item.get("alive") is False else "·"
            role = item.get("role") or ""
            status = item.get("status") or ""
            parts.append(f"{mark}{rid}({role}/{status})")
        lines.append("机队：" + "  ".join(parts))

    engagements = world.get("engagements") or []
    if engagements:
        lines.append("交战：" + "  ".join(
            f"{e.get('robot')}→{e.get('target')}[{e.get('phase')}]" for e in engagements[:8]))
    else:
        lines.append(f"{DIM}交战：暂无{RESET}")

    if batch:
        last = batch.get("last") or {}
        lines.append(f"{CYAN}批次：{batch.get('name')}  已完成 {batch.get('rounds_done', '?')} 轮"
                     f"  上轮={last.get('round', '?')} ok={last.get('ok', '?')} "
                     f"毁伤={last.get('destroyed', '?')}/{last.get('total', '?')} {last.get('reason', '')}{RESET}")
    else:
        lines.append(f"{DIM}批次：尚未开始{RESET}")

    lines.append(f"{DIM}最近事件：{RESET}")
    for event in events[-8:]:
        kind = event.get("kind") or "?"
        action = event.get("action") or ""
        sim_t = event.get("sim_time_s")
        wall = event.get("wall")
        wall_text = datetime.fromtimestamp(wall).strftime("%H:%M:%S") if isinstance(wall, (int, float)) else "-"
        text = str(event.get("text") or "").replace("\n", " ")[:56]
        lines.append(f"  {kind:<10}{action:<16} sim={_fmt_sim(sim_t):<8} wall={wall_text}  {text}")

    lines.append(f"{DIM}Ctrl+C 退出；--interval 调整刷新（当前只读，不发指令）{RESET}")
    return "\n".join(lines)


async def _run(url: str, interval: float, once: bool) -> int:
    repo_root = Path(__file__).resolve().parents[2]
    last_error = ""
    while True:
        try:
            async with open_session(url) as session:
                while True:
                    data = await _fetch(session)
                    frame = _render(data, _newest_batch(repo_root), url)
                    if once:
                        print(frame)
                        return 0
                    print(CLEAR + frame, flush=True)
                    await asyncio.sleep(max(0.5, interval))
        except KeyboardInterrupt:
            print("\n退出监控。")
            return 0
        except Exception as exc:                             # noqa: BLE001
            message = f"{type(exc).__name__}: {exc}"
            if once:
                print(f"监控连接失败：{message}")
                return 2
            if message != last_error:
                print(CLEAR + f"{RED}后端未连接：{message}{RESET}\n{DIM}3 秒后重试…{RESET}", flush=True)
                last_error = message
            await asyncio.sleep(3.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AeroWeaver 实时看板（只读）")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass
    try:
        return asyncio.run(_run(args.url, args.interval, args.once))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
