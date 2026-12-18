"""单机 Agent 聊天回复与巡检报告（server.py L5422-5608 平移）。"""

import logging
import os
import threading

logger = logging.getLogger(__name__)

from app.state import state
from app.compat.emit import emit
from app.services.mode import _set_operation_mode
from app.services.task_runner import _execute_plan_from_chat, _emit_uav_agent_reply

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def uav_agent_reply(message, display_message, robot_id, interaction_mode, sid):
    """后台线程：单机 Agent 的 LLM 回复（旧版 on_ai_chat._reply）。"""
    from brain.chat_mode import unified_chat
    from llm_client import get_client

    logger.info("Agent reply started: robot=%s", robot_id)
    with state.agent_contexts.conversation_lock(robot_id):
        history = state.agent_contexts.history(robot_id)
        client = get_client(module="planner")

        perception_summary = ""
        try:
            from perception.daemon import get_daemon
            daemon = get_daemon()
            if daemon and daemon.is_running:
                perception_summary = daemon.get_summary()
        except ImportError:
            pass

        world_state = state.world_model.get_world_state()
        own_state = world_state.get("robots", {}).get(robot_id, {})
        position = own_state.get("position", [0, 0, 0])
        world_lines = [
            f"我的编号={robot_id}",
            f"我的位置={position}, 电量={own_state.get('battery', '?')}%, "
            f"状态={own_state.get('status', '?')}, 在空中={own_state.get('in_air', '?')}",
        ]
        peers = [rid for rid in world_state.get("robots", {}) if rid != robot_id]
        if peers:
            world_lines.append(f"其他已注册智能体={', '.join(sorted(peers))}")
        world_state_str = "\n".join(world_lines)

        skill_table = ""
        registry = state.robot_registries.get(robot_id)
        if registry:
            try:
                from skills.skill_loader import build_skill_summary
                skill_table = build_skill_summary(registry.get_skill_catalog())
            except Exception:
                pass

        camera_description = ""
        try:
            from perception.daemon import get_daemon
            daemon = get_daemon()
            if daemon and daemon.is_running:
                detailed = daemon.get_detailed_summary()
                camera_description = detailed.get("vlm", "")
        except Exception:
            pass

        result = unified_chat(
            user_input=message,
            chat_history=history,
            llm_client=client,
            skill_table=skill_table,
            perception_summary=perception_summary,
            world_state_str=world_state_str,
            camera_description=camera_description,
            conversation_only=interaction_mode == "chat",
            robot_id=robot_id,
        )

        state.agent_contexts.append_history(robot_id, "user", message)
        state.agent_contexts.append_history(robot_id, "assistant", result["text"])
        logger.info("Agent model reply ready: robot=%s type=%s", robot_id, result.get("type"))

    if result["type"] == "plan" and result["plan"] and interaction_mode != "chat":
        _set_operation_mode("ai", f"{robot_id} accepted an operator task")
        state.agent_contexts.update_task(robot_id, message, "executing")
        _emit_uav_agent_reply(
            robot_id,
            sid,
            result["text"],
            intent="TASK",
            message=display_message,
        )
        state.push_log("info", f"{robot_id} 开始执行独立 Agent 计划: {display_message}")
        threading.Thread(
            target=_execute_plan_from_chat,
            args=(message, result["plan"], sid, robot_id),
            daemon=True,
        ).start()
    else:
        state.agent_contexts.update_task(robot_id, "", "idle")
        _emit_uav_agent_reply(
            robot_id,
            sid,
            result["text"],
            intent="CHAT",
            message=display_message,
        )


def _generate_patrol_report(task, summary, final_result, success):
    """生成 HTML 巡检报告，保存到 static/reports/ 并通知前端。"""
    import datetime, os, html as html_mod
    from skills.cognitive_skills import Report

    reports = Report._reports.copy()
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    report_dir = os.path.join(_BACKEND_DIR, "ui", "dist", "reports")
    os.makedirs(report_dir, exist_ok=True)
    filename = f"patrol_report_{ts}.html"
    filepath = os.path.join(report_dir, filename)

    total_time = sum(h.get("cost_time", 0) for h in summary["history"])
    steps = summary["history"]
    iterations = summary["iterations"]

    # 构建 HTML
    h = []
    h.append("<!DOCTYPE html><html><head><meta charset='utf-8'>")
    h.append("<title>AeroWeaver 巡检报告</title>")
    h.append("<style>")
    h.append("body{font-family:'Segoe UI',sans-serif;max-width:900px;margin:40px auto;padding:20px;background:#0d1117;color:#c9d1d9}")
    h.append("h1{color:#58a6ff;border-bottom:2px solid #21262d;padding-bottom:12px}")
    h.append("h2{color:#79c0ff;margin-top:30px}")
    h.append(".meta{background:#161b22;padding:15px;border-radius:8px;margin:15px 0;border:1px solid #21262d}")
    h.append(".meta span{display:inline-block;margin-right:25px;color:#8b949e}")
    h.append(".meta b{color:#c9d1d9}")
    h.append(".report-card{background:#161b22;border:1px solid #21262d;border-radius:8px;padding:15px;margin:10px 0}")
    h.append(".report-card.warning{border-left:4px solid #d29922}")
    h.append(".report-card.danger{border-left:4px solid #f85149}")
    h.append(".report-card.info{border-left:4px solid #58a6ff}")
    h.append(".badge{display:inline-block;padding:2px 8px;border-radius:12px;font-size:12px;font-weight:600}")
    h.append(".badge.ok{background:#238636;color:#fff} .badge.fail{background:#da3633;color:#fff}")
    h.append(".badge.info{background:#1f6feb;color:#fff} .badge.warning{background:#9e6a03;color:#fff}")
    h.append("table{width:100%;border-collapse:collapse;margin:15px 0}")
    h.append("th,td{padding:8px 12px;text-align:left;border-bottom:1px solid #21262d}")
    h.append("th{color:#8b949e;font-weight:600}")
    h.append(".footer{text-align:center;color:#484f58;margin-top:40px;font-size:12px}")
    h.append("</style></head><body>")

    status = "✅ 任务完成" if success else "任务未完成"
    h.append(f"<h1>🚁 AeroWeaver 巡检报告</h1>")
    h.append(f"<div class='meta'>")
    h.append(f"<span>状态: <b>{status}</b></span>")
    h.append(f"<span>时间: <b>{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}</b></span>")
    h.append(f"<span>耗时: <b>{total_time:.1f}s</b></span>")
    h.append(f"<span>执行步骤: <b>{summary['successful']}/{summary['total_actions']}</b></span>")
    h.append(f"<span>AI 决策轮数: <b>{iterations}</b></span>")
    h.append(f"</div>")

    h.append(f"<h2>📋 任务目标</h2>")
    h.append(f"<div class='report-card info'>{html_mod.escape(task)}</div>")

    # AI 总结
    if final_result.get("summary"):
        h.append(f"<h2>🧠 AI 总结</h2>")
        h.append(f"<div class='report-card info'>{html_mod.escape(final_result['summary'])}</div>")

    # 巡检发现
    if reports:
        h.append(f"<h2>🔍 巡检发现 ({len(reports)} 条)</h2>")
        for r in reports:
            sev = r.get("severity", "info")
            icon = {"info": "📋", "warning": "⚠️", "danger": "🚨"}.get(sev, "📋")
            h.append(f"<div class='report-card {sev}'>")
            h.append(f"<span class='badge {sev}'>{sev.upper()}</span> ")
            h.append(f"<b>{icon} #{r.get('id','')} [{r.get('time','')}] {r.get('position','')}</b><br>")
            h.append(f"{html_mod.escape(r.get('content', ''))}")
            h.append(f"</div>")

    # 执行明细
    h.append(f"<h2>⚙️ 执行明细</h2>")
    h.append(f"<table><tr><th>#</th><th>技能</th><th>结果</th><th>耗时</th></tr>")
    for i, s in enumerate(steps, 1):
        badge = "<span class='badge ok'>OK</span>" if s["success"] else f"<span class='badge fail'>FAIL</span>"
        h.append(f"<tr><td>{i}</td><td>{s['skill']}</td><td>{badge}</td><td>{s.get('cost_time',0):.1f}s</td></tr>")
    h.append("</table>")

    h.append(f"<div class='footer'>Generated by AeroWeaver v2.0 — Autonomous UAV Framework</div>")
    h.append("</body></html>")

    with open(filepath, "w", encoding="utf-8") as f:
        f.write("\n".join(h))

    report_url = f"/reports/{filename}"
    logger.info(f"📊 巡检报告已生成: {report_url}")

    emit("ai_chat_reply", {
        "ok": True,
        "reply": f"📊 **巡检报告已生成！** [点击查看]({report_url})",
        "intent": "final_report",
        "report_url": report_url,
    })
