# -*- coding: utf-8 -*-
"""Smoke-test a separately started headless DEAD stack through its public API.

This client uses the same Socket.IO command channel as the web console. It does
not invent target observations, impact events or damage results. A final REPORT
alone is not treated as proof of mission success; inspect the backend, scenario
logs and optional AFSIM recording when evaluating a full run.

Start run_sead_aw.ps1 -Headless -NoBrowser first. Then run:
    python afsim/xio/data/cluster_sead_aw/e2e_sead_aw.py 5011 900 60

Arguments: console port, observation limit in seconds, clearance delay seconds.
The optional isolated UDP/XIO ports are set before starting the whole stack, not
on this client. Never run it against an operator's active console.
"""
import argparse
import json
import time

import requests
import socketio

ORDER = (
    "启动 DEAD（摧毁敌方防空）作战计划。目标是彻底瘫痪敌方防空网络。"
    "侦察机前出至防区外高空盘旋，以真实几何航迹发现并标记敌方地面防空节点。"
    "两波反辐射无人机（AR-UAV）进入各自待命空域；ISR 标记已分配雷达目标后才实施反辐射撞击。"
    "第一波未摧毁目标由第二波接续；无有效目标者保持待命，不得改打指挥所。"
    "重型战斗机在防区外高空待机，未收到我的清场指令前禁止攻击残余 SAM 发射车和指挥所。"
    "所有单位保持数据链畅通，感知、发射和毁伤结果必须如实上报。"
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int, nargs="?", default=5011)
    parser.add_argument("limit_s", type=float, nargs="?", default=900.0)
    parser.add_argument("clearance_delay_s", type=float, nargs="?", default=60.0)
    parser.add_argument("--provider", default="ollama_local")
    parser.add_argument("--model", default="qwen3-vl:4b")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"
    state = {"clearance_sent": False, "final_report": None}
    started = time.monotonic()
    errors = []
    sio = socketio.Client(logger=False, engineio_logger=False)

    def stamp():
        return f"T+{time.monotonic() - started:6.1f}s"

    @sio.on("ai_chat_reply")
    def on_reply(data):
        reply = str(data.get("reply") or "")
        print(f"{stamp()} [COMMANDER:{data.get('intent')}] {reply}", flush=True)
        if data.get("intent") == "REPORT":
            state["final_report"] = reply

    @sio.on("uav_agent_message")
    def on_agent(data):
        text = str(data.get("content") or "")
        if not state["clearance_sent"] and "清场" in text and "等待指挥官" in text:
            state["clearance_sent"] = True
            sio.start_background_task(grant_clearance)

    @sio.on("log")
    def on_log(entry):
        level = str(entry.get("level") or "")
        text = str(entry.get("msg") or "")
        if level in ("error", "warning", "warn"):
            errors.append({"level": level, "text": text})
            print(f"{stamp()} [log:{level}] {text}", flush=True)

    def grant_clearance():
        time.sleep(args.clearance_delay_s)
        print(f"{stamp()} [OPERATOR] 清场", flush=True)
        sio.emit("ai_chat", {"message": "清场", "display_message": "清场", "mode": "auto",
                             "robot_id": "COMMANDER", "task_area": None})

    for path, body in (
        ("/api/llm/active", {"provider": args.provider}),
        ("/api/llm/module/planner", {"provider": args.provider, "model": args.model}),
    ):
        response = requests.put(base + path, json=body, timeout=10)
        response.raise_for_status()
    sio.connect(base, transports=["websocket"], wait_timeout=20)
    print(f"{stamp()} [OPERATOR] {ORDER}", flush=True)
    sio.emit("ai_chat", {"message": ORDER, "display_message": ORDER, "mode": "mission",
                         "robot_id": "COMMANDER", "task_area": None})
    while time.monotonic() - started < args.limit_s and state["final_report"] is None:
        sio.sleep(1.0)
    try:
        world = requests.get(base + "/api/world", timeout=5).json()
        targets = world.get("targets") or []
        alive = [target.get("target_id") for target in targets if target.get("status") != "destroyed"]
    except (OSError, ValueError, requests.RequestException) as exc:
        targets, alive = [], [f"status unavailable: {exc}"]
    result = {
        "final_report_received": state["final_report"] is not None,
        "clearance_sent": state["clearance_sent"],
        "alive_targets": alive,
        "target_records": targets,
        "errors": errors,
        "final_report": state["final_report"],
        "note": "This is an API smoke record, not independent AFSIM truth verification.",
    }
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    sio.disconnect()
    return 0 if state["final_report"] is not None and targets and not alive else 1


if __name__ == "__main__":
    raise SystemExit(main())
