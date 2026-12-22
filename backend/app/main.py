"""AeroWeaver 后端 FastAPI 入口（替代 backend/server.py 的 Flask + Werkzeug）。

  - REST   : FastAPI，全部 ``def`` 路由 → Starlette 自动线程池执行，
             同步 LLM 调用不会阻塞事件循环（与旧版逐请求线程等价）
  - WS     : python-socketio AsyncServer(asgi)，socket.io 协议/事件名不变
  - 启动   : python -m uvicorn app.main:asgi_app --app-dir backend
             --host 127.0.0.1 --port 5001（AEROWEAVER_HOST/PORT 语义保留）

模块导入顺序对齐旧版 ``__main__``（server.py L6530-6580）：
先加载 config（.env 解析）→ 统一日志 → 组装 ASGI 应用。
"""

from __future__ import annotations

import asyncio
import logging
import os

# 先加载配置（确保 .env 被解析），与旧版 server.py L6532 等价
import config as _cfg  # noqa: F401

# v2.0: 统一日志（旧版 L6535-6536）
from core.logger import setup_logging

setup_logging(log_dir="logs", level="INFO")

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import socketio

from app.compat import emit as emit_compat
from app.sio import sio

logger = logging.getLogger(__name__)

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

fast_app = FastAPI(
    title="AeroWeaver API",
    description="AeroWeaver 控制台后端（FastAPI 迁移版）",
    docs_url="/docs",
    openapi_url="/openapi.json",
)

# 旧版 flask-cors：/api/* 与 /socket.io/* origins="*"
fast_app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── REST 路由（server.py 56 路由按域拆分）───────────────────────────────────
from app.routers.a03_console import router as a03_console_router
from app.routers.adapters import router as adapters_router
from app.routers.devices import router as devices_router
from app.routers.llm_config import router as llm_config_router
from app.routers.logs import router as logs_router
from app.routers.map_api import router as map_api_router
from app.routers.memory_api import router as memory_router
from app.routers.ops import router as ops_router
from app.routers.sim_api import router as sim_api_router
from app.routers.soft_skills import router as soft_skills_router
from app.routers.sensors import router as sensors_router
from app.routers.system import router as system_router
from app.routers.world import router as world_router

for _router in (
    a03_console_router,
    devices_router,
    system_router,
    adapters_router,
    world_router,
    soft_skills_router,
    llm_config_router,
    ops_router,
    logs_router,
    sensors_router,
    memory_router,
    sim_api_router,
    map_api_router,
):
    fast_app.include_router(_router)

# ── 外部模块路由（trajectory / mock 任务 / 在线复合技能）────────────────────
from memory.trajectory_api import router as trajectory_router
from sim.mock_task_api import mock_router
from skills.online_skill_bootstrap import router as composite_router

for _router in (trajectory_router, mock_router, composite_router):
    fast_app.include_router(_router)

# ── 指挥侧 MCP Server（四类工具组，见 app/mcp_server.py；AEROWEAVER_MCP=0 可关）──
if os.getenv("AEROWEAVER_MCP", "1").strip().lower() not in ("0", "false", "off"):
    from app.mcp_server import create_mcp_app
    fast_app.mount("/mcp", create_mcp_app(), name="mcp")

# 巡检报告静态目录（_generate_patrol_report 落盘 + 前端 report_url=/reports/...；
# vite 已代理 /reports → 5001，此挂载修复历史断链）
_reports_dir = os.path.join(_BACKEND_DIR, "ui", "dist", "reports")
os.makedirs(_reports_dir, exist_ok=True)
fast_app.mount(
    "/reports",
    StaticFiles(directory=_reports_dir),
    name="reports",
)

# trajectory / mock 任务的回调注入（对齐旧版 server.py L6469, L6520-6526）
from app.state import state
from app.routers.memory_api import _get_swarm_experience_memory
from app.services.catalog import _get_skill_catalog, _get_system_status
from memory.trajectory_api import configure_trajectory_api

configure_trajectory_api(_get_swarm_experience_memory)

from app.services.fleet import _synchronize_mock_fleet
from app.services.mode import _set_operation_mode
from app.services.task_runner import _emit_commander_progress, _send_agent_network_message
from sim.mock_task_api import register_mock_tasks

register_mock_tasks(
    state,
    resize_fleet=_synchronize_mock_fleet,
    set_mode=_set_operation_mode,
    emit_progress=_emit_commander_progress,
    send_message=_send_agent_network_message,
    system_status=_get_system_status,
    skill_catalog=_get_skill_catalog,
)

# 在线复合技能补丁显式安装（旧版靠 skills/__init__ import 时 sys.modules 反查 server）
import app as _app_pkg

_app_pkg.WEB_READY = True
from skills.online_skill_bootstrap import install as _install_online_skills

_install_online_skills()


async def _on_startup():
    """绑定主事件循环并启动后台线程（对齐旧版 server.py L6539-6544）。"""
    from app.compat import loop as loop_compat

    main_loop = asyncio.get_running_loop()
    emit_compat.bind_loop(main_loop)
    loop_compat.bind_loop(main_loop)

    from app.compat.tasks import spawn_thread
    from app.services import broadcaster, init_service

    # 启动世界状态定时推送（asyncio 常驻任务，二期自线程迁移）
    broadcaster.start()
    # 自动初始化（旧版 L6543-6544）
    spawn_thread("auto-init", init_service._do_init)

    server_port = os.getenv("AEROWEAVER_PORT", "5001")
    logger.info(f"AeroWeaver API 后端启动中: http://127.0.0.1:{server_port}")
    logger.info(f"AeroWeaver API 就绪: http://127.0.0.1:{server_port} (FastAPI + uvicorn)")
    # MCP 会话管理器：外层 socketio.ASGIApp 带 on_startup/on_shutdown 时不会向挂载的
    # 子应用转发 lifespan（engineio asgi.py），FastMCP streamable 子应用自带的 lifespan
    # 因此不会运行——由外层回调手动起停（app/mcp_server.py）。
    if _mcp_enabled():
        from app.mcp_server import start_session_manager
        await start_session_manager()


def _mcp_enabled() -> bool:
    return os.getenv("AEROWEAVER_MCP", "1").strip().lower() not in ("0", "false", "off")


async def _on_shutdown():
    from app.services import broadcaster, telemetry

    broadcaster.stop()
    telemetry.stop_telemetry_sync()
    if _mcp_enabled():
        from app.mcp_server import stop_session_manager
        await stop_session_manager()
    from llm_client import close_async_client

    await close_async_client()
    emit_compat.shutdown()


def create_asgi_app() -> "socketio.ASGIApp":
    """组合 Socket.IO ASGIApp 与 FastAPI：/socket.io* 走 sio，其余进 fast_app。"""
    return socketio.ASGIApp(
        sio,
        other_asgi_app=fast_app,
        socketio_path="socket.io",
        on_startup=_on_startup,
        on_shutdown=_on_shutdown,
    )


asgi_app = create_asgi_app()
