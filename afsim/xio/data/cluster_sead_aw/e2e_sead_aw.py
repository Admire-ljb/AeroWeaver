# -*- coding: utf-8 -*-
"""End-to-end test of the AeroWeaver x AFSIM SEAD command loop (headless stack).

Acts as the operator: sends the natural-language SEAD order to COMMANDER over the
same Socket.IO event the web UI uses, grants clearance when the trucks ask for it,
and prints the transcript until the commander publishes the final report.
"""
import sys
import time

import requests
import socketio

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 5011
TOTAL_LIMIT_S = float(sys.argv[2]) if len(sys.argv) > 2 else 780.0
CLEARANCE_DELAY_S = float(sys.argv[3]) if len(sys.argv) > 3 else 60.0
BASE = f"http://127.0.0.1:{PORT}"
ORDER = ("启动 SEAD（压制敌方防空）作战计划。目标是彻底瘫痪敌方防空网络。侦察机前出建立全域态势感知。"
         "自杀式无人机群负责诱饵与消耗，炸弹卡车在防区外待机，等待我下达清场指令。所有单位保持数据链畅通")

# Same provider/module the operator's own notes configure for AeroWeaver.
for method, path, body in (
    ("put", "/api/llm/active", {"provider": "ollama_local"}),
    ("put", "/api/llm/module/planner", {"provider": "ollama_local", "model": "qwen3-vl:4b"}),
):
    try:
        getattr(requests, method)(BASE + path, json=body, timeout=10)
    except Exception as exc:
        print("[e2e] llm config call failed:", exc)

sio = socketio.Client(logger=False, engineio_logger=False)
t0 = time.time()
state = {"clearance_sent": False, "done": False}
transcript = []


def stamp():
    return f"T+{time.time() - t0:6.1f}s"


@sio.on("ai_chat_reply")
def on_reply(data):
    reply = str(data.get("reply") or "")
    print(f"{stamp()} [COMMANDER:{data.get('intent')}] {reply}")
    transcript.append(("commander", data.get("intent"), reply))
    if data.get("intent") == "REPORT":
        state["done"] = True


@sio.on("uav_agent_message")
def on_agent(data):
    text = str(data.get("content") or "")
    sender = str(data.get("sender") or data.get("from") or "")
    kind = str(data.get("kind") or "")
    print(f"{stamp()} [{kind}:{sender}] {text}")
    transcript.append((kind, sender, text))
    if (not state["clearance_sent"] and "清场" in text and "等待指挥官" in text):
        # The trucks are on station and asking; the operator answers after a holding period.
        state["clearance_sent"] = True
        sio.start_background_task(_grant_clearance, sio)

def _grant_clearance(sio):
    time.sleep(CLEARANCE_DELAY_S)
    print(f"{stamp()} [OPERATOR] 清场")
    sio.emit("ai_chat", {"message": "清场", "display_message": "清场", "mode": "auto",
                         "robot_id": "COMMANDER", "task_area": None})


@sio.on("log")
def on_log(entry):
    level = str(entry.get("level") or "")
    msg = str(entry.get("msg") or "")
    if level in ("error", "warning", "warn") or entry.get("intent") in ("mission_start", "sead_commander"):
        print(f"{stamp()} [log:{level}] {msg}")


sio.connect(BASE, transports=["websocket"], wait_timeout=20)
print(f"{stamp()} [OPERATOR] {ORDER}")
sio.emit("ai_chat", {"message": ORDER, "display_message": ORDER, "mode": "mission",
                     "robot_id": "COMMANDER", "task_area": None})

last_status = 0.0
while time.time() - t0 < TOTAL_LIMIT_S and not state["done"]:
    time.sleep(1.0)
    if time.time() - t0 - last_status >= 60.0:
        last_status = time.time() - t0
        try:
            world = requests.get(BASE + "/api/world", timeout=5).json()
            status = requests.get(BASE + "/api/status", timeout=5).json()
            targets = world.get("targets") or []
            alive = [t["target_id"] for t in targets if t.get("status") != "destroyed"]
            print(f"{stamp()} [status] mission={status.get('mission_status')} "
                  f"red_alive={alive if targets else 'n/a'}")
        except Exception as exc:
            print(f"{stamp()} [status] unavailable: {exc}")

try:
    sio.disconnect()
except Exception:
    pass
print(f"{stamp()} [e2e] finished={'yes' if state['done'] else 'NO (time limit)'} "
      f"clearance_sent={state['clearance_sent']} transcript_lines={len(transcript)}")
