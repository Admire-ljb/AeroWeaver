r"""scripts/demos/external_strike_agent.py — 外部「重型战斗机突击智能体」（独立 MCP 客户端）。

本脚本以完全独立的外部进程运行，不读 AeroWeaver 后端内存、不读本地 CSV，
仅凭 MCP 端点地址与专属 Token，经由标准 MCP 协议（/mcp/）完成 5 阶段自主决策演示：

  阶段 1 · 安全门禁验真：故意用无权 Token 调 sim_get_status，验证返回 UNAUTHORIZED；
  阶段 2 · 实时态势监测：换合法 Token 轮询仿真时钟与全队/红方态势，威胁未解除时理性克制待机；
  阶段 3 · 自主清场决策：满足「红方雷达全灭」或「反辐射机群全消耗」时，自主调 commander_issue_order("CLEARANCE")；
  阶段 4 · 战果跟踪与回执核验：跟踪残余目标清剿，并在具备录制包时调 A04 query_request_receipt / query_entity_state 核验回执与溯源；
  阶段 5 · 输出结构化战后简报（带来源与单位）。

双屏联调演示用法：
  左屏：启动 :5002 综合显控，输入「启动 DEAD 任务，摧毁全部红方防空节点。」并确认执行（不要手动点清场）；
  右屏：另开 PowerShell 窗口运行：
        . .\.env.local.ps1
        & $env:AEROWEAVER_PYTHON .\scripts\demos\external_strike_agent.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# 允许直接从仓库根目录运行：导入现有 MCP 客户端薄封装
_REPO_ROOT = Path(__file__).resolve().parents[2]
_EXP_DIR = _REPO_ROOT / "scripts" / "experiments"
if str(_EXP_DIR) not in sys.path:
    sys.path.insert(0, str(_EXP_DIR))

from batch_runner_mcp import (  # noqa: E402
    DEFAULT_URL,
    call_tool,
    default_a04_token,
    list_tool_names,
    normalize_url,
    open_session,
)

AR_UAV_IDS = ("UAV_2", "UAV_3", "UAV_4", "UAV_5", "UAV_6")
STRIKER_IDS = ("UAV_7", "UAV_8")
COMMAND_POST_ID = "R_C01"


def _ts() -> str:
    return time.strftime("%H:%M:%S")


def _log(stage: str, message: str) -> None:
    print(f"[{_ts()}][Strike-Agent][{stage}] {message}", flush=True)


def _analyze_situation(world: dict[str, Any]) -> dict[str, Any]:
    """从 commander_get_situation 返回的 world 快照提取关键作战统计。"""
    robots = world.get("robots") or {}
    targets = world.get("targets") or []

    ar_alive = [
        rid for rid in AR_UAV_IDS
        if rid in robots and robots[rid].get("alive", True) is not False
    ]
    strikers_alive = [
        rid for rid in STRIKER_IDS
        if rid in robots and robots[rid].get("alive", True) is not False
    ]

    red_radars = [t for t in targets if str(t.get("target_id") or "") != COMMAND_POST_ID]
    alive_radars = [t for t in red_radars if t.get("status") != "destroyed"]
    alive_red = [t for t in targets if t.get("status") != "destroyed"]
    destroyed_red = [t for t in targets if t.get("status") == "destroyed"]

    return {
        "ar_total": sum(1 for rid in AR_UAV_IDS if rid in robots) or len(AR_UAV_IDS),
        "ar_alive": ar_alive,
        "strikers_alive": strikers_alive,
        "radars_total": len(red_radars),
        "alive_radars": [str(t.get("target_id") or "") for t in alive_radars],
        "alive_red": [str(t.get("target_id") or "") for t in alive_red],
        "destroyed_red": [str(t.get("target_id") or "") for t in destroyed_red],
        "total_red": len(targets),
        "radars_cleared": len(red_radars) > 0 and len(alive_radars) == 0,
        "ar_exhausted": len(ar_alive) == 0 and any(rid in robots for rid in AR_UAV_IDS),
    }


def _discover_latest_run_and_receipt(raw_root: str) -> tuple[str, str]:
    """可选辅助：在给定 raw_root 下查找最新一局的 run_id 与首条航路控制回执 command_id。"""
    if not raw_root:
        return "", ""
    root = Path(raw_root)
    if not root.is_absolute():
        root = (_REPO_ROOT / root).resolve()
    if not root.is_dir():
        return "", ""
    manifests = sorted(root.rglob("manifest.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for mf in manifests:
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            continue
        run_id = str(meta.get("run_id") or "").strip()
        if not run_id:
            continue
        events_file = mf.parent / "events.jsonl"
        first_cid = ""
        if events_file.is_file():
            try:
                with events_file.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        if '"aei.afsim.control_result.v1"' not in line:
                            continue
                        row = json.loads(line)
                        if row.get("schema") != "aei.afsim.control_result.v1":
                            continue
                        payload = row.get("payload") if isinstance(row.get("payload"), dict) else row
                        cid = str(payload.get("command_id") or "").strip()
                        if cid:
                            first_cid = cid
                            break
            except Exception:
                pass
        return run_id, first_cid
    return "", ""


async def _run_a04_audit_demo(
    session: Any,
    *,
    run_id: str,
    request_id: str,
    token: str,
) -> None:
    """阶段 4/5：通过 A04 只读 MCP 工具查实体状态、未知实体拦截、以及指令回执溯源。"""
    if not run_id:
        _log("A04溯源", "未指定或未发现离线/录制 run_id，跳过 A04 历史包回执抽检（可用 --run-id 指定）。")
        return

    _log("A04溯源", f"开始通过 MCP 对 run_id={run_id} 执行同源状态与回执核验…")

    # 1) 查未知实体：验证返回 UNKNOWN_ENTITY
    unk = await call_tool(
        session,
        "query_entity_state",
        {"run_id": run_id, "entity_id": "UAV_99", "version": "latest", "token": token},
    )
    _log("A04四态", f"查不存在实体 UAV_99 → code={unk.get('code')}（预期 UNKNOWN_ENTITY）")

    # 2) 查 UAV_7 最新状态（带单位与 source_ref）
    st = await call_tool(
        session,
        "query_entity_state",
        {"run_id": run_id, "entity_id": "UAV_7", "version": "latest", "token": token},
    )
    if st.get("ok"):
        data = st.get("data") or {}
        src = st.get("source_ref") or {}
        _log(
            "A04状态",
            f"UAV_7 最新快照：T={st.get('sim_time_s')}s | 高度={data.get('alt_m')}m | "
            f"航速={data.get('speed_mps')}m/s | 来源={src.get('file')}#{src.get('record_seq')}",
        )
    else:
        _log("A04状态", f"查 UAV_7 返回 code={st.get('code')} message={st.get('message')}")

    # 3) 查指令回执（默认过滤 LEASE_RENEWED 心跳）
    if request_id:
        rec = await call_tool(
            session,
            "query_request_receipt",
            {
                "run_id": run_id,
                "request_id": request_id,
                "include_heartbeat": False,
                "token": token,
            },
        )
        if rec.get("ok"):
            src = rec.get("source_ref") or {}
            _log(
                "A04回执",
                f"request_id={request_id[:8]}… → status={rec.get('status')} | "
                f"生效 T={rec.get('effective_sim_time_s')}s | "
                f"来源={src.get('file')}#{src.get('record_seq')}",
            )
        else:
            _log("A04回执", f"查回执返回 code={rec.get('code')} message={rec.get('message')}")


async def run_agent(args: argparse.Namespace) -> int:
    url = normalize_url(args.url)
    token = (args.token or default_a04_token()).strip()
    if not token:
        _log("错误", "未提供合法 A04 Token！请传 --token <tok> 或先加载 .env.local.ps1（AEROWEAVER_A04_TOKEN）。")
        return 2

    _log("启动", f"外部重型战斗机突击智能体正在连接唯一共享 MCP Server：{url}")

    async with open_session(url, timeout=20.0) as session:
        tools = await list_tool_names(session)
        _log("连接成功", f"已发现 {len(tools)} 个 MCP 工具：{', '.join(tools)}")

        # ── 阶段 1：安全门禁验真（故意传无效 Token）──────────────────────────
        _log("阶段1·门禁", "故意使用无效 Token 调用 sim_get_status，验证 A04 鉴权拦截…")
        deny = await call_tool(session, "sim_get_status", {"token": "tok_invalid_demo"})
        _log(
            "阶段1·门禁",
            f"无权调用结果：ok={deny.get('ok')} code={deny.get('code')} message={deny.get('message')}",
        )
        if deny.get("code") != "UNAUTHORIZED":
            _log("警告", "服务端未返回 UNAUTHORIZED，请确认后端已配置 AEROWEAVER_A04_TOKENS 白名单。")

        # ── 阶段 2 & 3：轮询实时态势 → 克制待机 → 自主触发清场 ───────────────
        _log("阶段2·监测", "切换合法 Token，开始实时监测反辐射集群与红方防空网态势（等待任务启动）…")
        clearance_sent = False
        clearance_reason = ""
        last_digest = ""

        while True:
            status = await call_tool(session, "sim_get_status", {"token": token})
            if not status.get("ok"):
                _log("异常", f"sim_get_status 返回异常：{status}")
                await asyncio.sleep(args.poll_interval)
                continue

            sim_t = status.get("sim_time_s")
            sim_t_text = f"{float(sim_t):.1f}s" if sim_t is not None else "--"

            if status.get("ended"):
                _log("结束", f"仿真已结束（T={sim_t_text}）。")
                break

            if not status.get("mission_active"):
                digest = f"idle:{status.get('mission_phase')}"
                if digest != last_digest:
                    _log("待命", f"T={sim_t_text} | 当前暂无活跃 DEAD 任务（phase={status.get('mission_phase') or 'idle'}），请在 :5002 下发任务并点「确认执行」…")
                    last_digest = digest
                await asyncio.sleep(args.poll_interval)
                continue

            sit_resp = await call_tool(session, "commander_get_situation", {})
            world = sit_resp.get("world") or {}
            stats = _analyze_situation(world)

            digest = (
                f"ar={len(stats['ar_alive'])}/{stats['ar_total']}|"
                f"radars={len(stats['alive_radars'])}/{stats['radars_total']}|"
                f"red={len(stats['alive_red'])}/{stats['total_red']}|"
                f"clr={clearance_sent}"
            )
            if digest != last_digest:
                _log(
                    "态势",
                    f"T={sim_t_text} | 反辐射存活 {len(stats['ar_alive'])}/{stats['ar_total']} | "
                    f"红方雷达存活 {len(stats['alive_radars'])}/{stats['radars_total']} "
                    f"({','.join(stats['alive_radars']) or '全灭'}) | "
                    f"红方总剩余 {len(stats['alive_red'])}/{stats['total_red']} "
                    f"({','.join(stats['alive_red']) or '全灭'})",
                )
                last_digest = digest

            # 红方已全灭：结束监测进入战后复盘
            if stats["total_red"] > 0 and not stats["alive_red"]:
                _log("战果", f"T={sim_t_text} | 红方 {stats['total_red']}/{stats['total_red']} 节点已全部摧毁！")
                break

            # 阶段 3：自主判定清场窗口成熟
            if not clearance_sent:
                if not stats["strikers_alive"]:
                    _log("警告", f"T={sim_t_text} | 重型战斗机已无存活，无法执行清场。")
                    break

                if stats["radars_cleared"] or stats["ar_exhausted"]:
                    if stats["radars_cleared"]:
                        clearance_reason = (
                            f"红方防空雷达已全部摧毁（存活 0/{stats['radars_total']}），"
                            f"仅剩目标：{','.join(stats['alive_red'])}，突击防空威胁解除"
                        )
                    else:
                        clearance_reason = (
                            f"反辐射集群（{stats['ar_total']}/{stats['ar_total']}）已全部消耗，"
                            f"残余红方目标：{','.join(stats['alive_red'])}，需重型机接力清场"
                        )

                    _log("阶段3·高光决策", f"T={sim_t_text} | 清场窗口已成熟！判定依据：{clearance_reason}")

                    approved = True
                    if args.confirm:
                        ans = input("👉 [严格 ROE 确认] 是否批准重型机立即下发 CLEARANCE 清场？[y/N]: ").strip().lower()
                        approved = ans in ("y", "yes")

                    if approved:
                        res = await call_tool(session, "commander_issue_order", {"order": "CLEARANCE"})
                        _log(
                            "阶段3·执行清场",
                            f"已通过 MCP 下发 commander_issue_order('CLEARANCE') → 受理={res.get('ok')}（左侧 :5002 重型机即刻出击！）",
                        )
                        clearance_sent = True
                    else:
                        _log("阶段3·暂缓", "指挥官选择暂缓清场，10 秒后继续监测…")
                        await asyncio.sleep(10.0)
                        continue
                else:
                    # 明确体现理性克制
                    if args.verbose:
                        _log("克制待机", f"T={sim_t_text} | 防空雷达仍有存活且反辐射集群仍在作战，重型机保持防区外待机。")

            await asyncio.sleep(args.poll_interval)

        # ── 阶段 4 & 5：A04 同源状态与回执核验 ──────────────────────────────
        run_id = args.run_id.strip()
        req_id = args.request_id.strip()
        if not run_id:
            run_id, auto_req = _discover_latest_run_and_receipt(
                os.getenv("AEROWEAVER_A04_RAW_ROOT", "results/batch_runs")
            )
            if not req_id:
                req_id = auto_req
        await _run_a04_audit_demo(session, run_id=run_id, request_id=req_id, token=token)

        _log(
            "战后简报",
            f"外部重型机智能体闭环结束 | 自主触发清场={'是' if clearance_sent else '否'}"
            + (f" | 决策依据：{clearance_reason}" if clearance_reason else ""),
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="外部重型战斗机突击智能体（独立 MCP 客户端，实时查态势 + 自主清场 + A04 回执核验）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--url", default=DEFAULT_URL, help="AeroWeaver 共享 MCP Server 端点")
    parser.add_argument("--token", default="", help="A04 Token（默认读取 AEROWEAVER_A04_TOKEN）")
    parser.add_argument("--poll-interval", type=float, default=2.0, help="态势轮询间隔（秒）")
    parser.add_argument("--confirm", action="store_true", help="严格 ROE 模式：触发清场前等待终端人工确认")
    parser.add_argument("--run-id", default="", help="可选：战后 A04 溯源核验指定的 run_id")
    parser.add_argument("--request-id", default="", help="可选：战后 A04 回执核验指定的 request_id")
    parser.add_argument("--verbose", action="store_true", help="每次轮询打印克制待机日志")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return asyncio.run(run_agent(args))
    except KeyboardInterrupt:
        _log("退出", "用户手动中断。")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
