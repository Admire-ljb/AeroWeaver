"""AeroWeaver 指挥侧 MCP 客户端（Streamable HTTP）——batch_runner 等实验脚本共用的薄封装。

设计原则：
  * 只消费 ``/mcp`` 上已注册的工具，不碰通道层/步骤层，不绕过人在回路确认门；
  * 每次调用都带超时，逐个工具的异常不吞掉（由调用方决定是重试还是记失败）；
  * 返回值统一成 dict：FastMCP 的 structuredContent 优先，否则解析 text 内容里的 JSON。

独立运行（脚本自己跑）：``python scripts/experiments/batch_runner_mcp.py --url http://127.0.0.1:5001/mcp/``
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable

DEFAULT_URL = "http://127.0.0.1:5001/mcp/"


def _load_repo_dotenv() -> None:
    """读取仓库根目录 .env；不覆盖已存在的进程环境变量。"""
    env_file = Path(__file__).resolve().parents[2] / ".env"
    if not env_file.is_file():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_file)
        return
    except ImportError:
        pass
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if key and key not in os.environ:
            os.environ[key] = value


_load_repo_dotenv()

#: 指挥侧工具组（第一批 commander_* 八个 + 第三批 sim_get_status）。
COMMANDER_TOOLS = (
    "commander_get_situation",
    "commander_get_mission_state",
    "commander_get_agent_context",
    "commander_get_events",
    "commander_issue_mission",
    "commander_confirm_mission",
    "commander_issue_order",
    "commander_recall_robot",
)
SIM_TOOLS = ("sim_get_status",)
A04_TOOLS = ("query_entity_state", "query_request_receipt", "sim_get_status")
A04_TOKEN_ENV = "AEROWEAVER_A04_TOKEN"
EXPECTED_TOOLS = COMMANDER_TOOLS + SIM_TOOLS


def default_a04_token() -> str:
    """批处理 Token：优先 AEROWEAVER_A04_TOKEN，否则取服务端白名单第一个。"""
    token = os.getenv(A04_TOKEN_ENV, "").strip()
    if token:
        return token
    for item in os.getenv("AEROWEAVER_A04_TOKENS", "").split(","):
        item = item.strip()
        if item:
            return item
    return ""


class McpToolError(RuntimeError):
    """工具调用返回 isError（协议层失败）或内容不可解析。"""


def normalize_url(url: str | None) -> str:
    """``.../mcp`` 与 ``.../mcp/`` 都归一成带尾斜杠的 streamable 端点。"""
    value = str(url or DEFAULT_URL).strip()
    if not value.startswith(("http://", "https://")):
        raise ValueError(f"MCP URL 必须以 http:// 或 https:// 开头：{value!r}")
    return value.rstrip("/") + "/"


def _content_text(result: Any) -> str:
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(str(text))
    return "\n".join(parts)


def tool_payload(result: Any) -> dict:
    """把 CallToolResult 归一成 dict（structuredContent → JSON text → raw）。"""
    if getattr(result, "isError", False):
        raise McpToolError(_content_text(result) or "MCP 工具返回 isError")
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict) and structured:
        return structured
    text = _content_text(result)
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return {"raw": text}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


@asynccontextmanager
async def open_session(url: str | None = None, *, timeout: float = 20.0) -> AsyncIterator[Any]:
    """打开一个已初始化的 MCP ClientSession（``async with`` 用法）。"""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client(normalize_url(url), timeout=timeout) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


async def call_tool(session: Any, name: str, arguments: dict | None = None,
                    *, timeout: float = 30.0) -> dict:
    """调用一个工具并返回 dict；超时/协议错误都抛异常，由调用方记账。

    A04 查询工具要求 Token。老脚本没有把 Token 写进每个调用参数，这里
    优先用 AEROWEAVER_A04_TOKEN，否则取 AEROWEAVER_A04_TOKENS 白名单的第一个；
    显式传了 token 时以调用方为准。
    """
    args = dict(arguments or {})
    if name in A04_TOOLS and "token" not in args:
        token = default_a04_token()
        if token:
            args["token"] = token
    result = await asyncio.wait_for(
        session.call_tool(name, args), timeout=max(0.5, float(timeout)),
    )
    return tool_payload(result)


async def list_tool_names(session: Any, *, timeout: float = 15.0) -> list[str]:
    listing = await asyncio.wait_for(session.list_tools(), timeout=max(0.5, float(timeout)))
    return [str(tool.name) for tool in getattr(listing, "tools", None) or []]


#: 会话工厂类型：``async with factory(url) as session``，测试可替换成内存会话。
SessionFactory = Callable[..., Any]


async def _demo(url: str, rounds: int, interval: float) -> None:
    """命令行自检：列出工具清单并采样若干次 sim_get_status。"""
    async with open_session(url) as session:
        names = await list_tool_names(session)
        print(f"[batch_runner_mcp] {normalize_url(url)} 已连接，工具 {len(names)} 个：{', '.join(names)}")
        missing = [name for name in EXPECTED_TOOLS if name not in names]
        if missing:
            print(f"[batch_runner_mcp] 缺少工具：{', '.join(missing)}")
        for index in range(max(1, rounds)):
            status = await call_tool(session, "sim_get_status")
            print(f"[batch_runner_mcp] #{index + 1} sim_get_status → "
                  f"sim_time_s={status.get('sim_time_s')} rate={status.get('sim_rate')} "
                  f"ended={status.get('ended')} phase={status.get('mission_phase')!r}")
            if index + 1 < rounds:
                await asyncio.sleep(max(0.2, interval))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="AeroWeaver MCP 客户端自检")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"MCP 端点（默认 {DEFAULT_URL}）")
    parser.add_argument("--samples", type=int, default=3, help="sim_get_status 采样次数")
    parser.add_argument("--interval", type=float, default=2.0, help="采样间隔秒")
    args = parser.parse_args()
    asyncio.run(_demo(args.url, args.samples, args.interval))
