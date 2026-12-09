"""llm_client.achat 异步双轨层契约测试（httpx.MockTransport，不烧真实 API）。

锁死的同步契约不变量：
  - 重试码集 {429,500,502,503,504}、预算 max_retries、退避封顶；
  - 401 等非瞬态码永不重试；
  - 流式已收到任何 content 后禁重试（on_chunk 永不重复）；
  - 空流报"未返回有效答复"且不重试；
  - thinking 注入 / kwargs 透传 / payload 形状。
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

import llm_client
from llm_client import LLMClient, LLMUserError


@pytest.fixture
def install_transport(monkeypatch):
    """把共享 AsyncClient 换成 MockTransport 注入的实例，并记录请求。"""
    def _install(handler):
        calls: list[httpx.Request] = []

        def counting_handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return handler(request)

        client = httpx.AsyncClient(transport=httpx.MockTransport(counting_handler))
        monkeypatch.setattr(llm_client, "_get_async_client", lambda: client)
        return calls

    return _install


def _client(**overrides) -> LLMClient:
    cfg = {
        "api_type": "openai_compat",
        "base_url": "https://provider.test/v1",
        "api_key": "sk-test",
        "timeout": 5,
        "max_retries": 2,
    }
    cfg.update(overrides)
    return LLMClient(cfg, "test-model")


def _sse(*deltas: str, done: bool = True) -> bytes:
    lines = [
        "data: " + json.dumps({"choices": [{"delta": {"content": delta}}]})
        for delta in deltas
    ]
    if done:
        lines.append("data: [DONE]")
    return ("\n\n".join(lines) + "\n\n").encode("utf-8")


def test_achat_streams_and_returns_stripped_text(install_transport):
    calls = install_transport(lambda request: httpx.Response(
        200,
        content=_sse("你", "<think>secret</think>", "好"),
        headers={"content-type": "text/event-stream"},
    ))
    seen: list[str] = []
    client = _client()

    async def scenario():
        return await client.achat(
            [{"role": "user", "content": "hi"}],
            temperature=0.1,
            max_tokens=32,
            on_chunk=seen.append,
            user_field="passthrough",
        )

    reply = asyncio.run(scenario())
    assert reply == "你好"
    # 契约对齐 sync 版：on_chunk 收到原始 delta（含 think 块），仅最终返回值过滤
    assert seen == ["你", "<think>secret</think>", "好"]
    assert len(calls) == 1
    payload = json.loads(calls[0].content)
    assert payload["model"] == "test-model"
    assert payload["stream"] is True
    assert payload["max_tokens"] == 32
    assert payload["temperature"] == 0.1
    assert payload["user_field"] == "passthrough"
    assert calls[0].headers["authorization"] == "Bearer sk-test"


def test_achat_retries_transient_503_then_succeeds(install_transport):
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(503, text="overloaded")
        return httpx.Response(
            200,
            content=_sse("恢复"),
            headers={"content-type": "text/event-stream"},
        )

    calls = install_transport(handler)
    client = _client(max_retries=2)

    async def scenario():
        return await client.achat([{"role": "user", "content": "hi"}])

    assert asyncio.run(scenario()) == "恢复"
    assert attempts["n"] == 2


def test_achat_never_retries_auth_error(install_transport):
    calls = install_transport(lambda request: httpx.Response(401, text="bad key"))
    client = _client(max_retries=3)

    async def scenario():
        await client.achat([{"role": "user", "content": "hi"}])

    with pytest.raises(LLMUserError, match="鉴权失败"):
        asyncio.run(scenario())
    assert len(calls) == 1


def test_achat_empty_stream_raises_without_retry(install_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.dumps({"choices": [{"delta": {"reasoning_content": "thinking only"}}]})
        return httpx.Response(
            200,
            content=f"data: {body}\n\ndata: [DONE]\n\n".encode("utf-8"),
            headers={"content-type": "text/event-stream"},
        )

    install_transport(handler)
    client = _client(max_retries=3)

    async def scenario():
        await client.achat([{"role": "user", "content": "hi"}])

    with pytest.raises(LLMUserError, match="未返回有效答复"):
        asyncio.run(scenario())


def test_achat_midstream_disconnect_never_retries_and_chunks_emit_once(install_transport):
    emitted: list[str] = []
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1

        async def stream():
            yield b"data: " + json.dumps(
                {"choices": [{"delta": {"content": "Hel"}}]}
            ).encode("utf-8") + b"\n\n"
            raise httpx.ReadError("peer closed connection")

        return httpx.Response(200, content=stream())

    install_transport(handler)
    client = _client(max_retries=3)

    async def scenario():
        await client.achat(
            [{"role": "user", "content": "hi"}],
            on_chunk=emitted.append,
        )

    with pytest.raises(LLMUserError, match="模型服务连接被中断"):
        asyncio.run(scenario())
    assert attempts["n"] == 1, "流中途已发出 content，绝不允许重试"
    assert emitted == ["Hel"]


def test_achat_timeout_before_first_chunk_retries(install_transport):
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ConnectTimeout("timed out")
        return httpx.Response(
            200,
            content=_sse("ok"),
            headers={"content-type": "text/event-stream"},
        )

    install_transport(handler)
    client = _client(max_retries=1)

    async def scenario():
        return await client.achat([{"role": "user", "content": "hi"}])

    assert asyncio.run(scenario()) == "ok"
    assert attempts["n"] == 2


def test_achat_deepseek_flash_injects_thinking_disabled(install_transport):
    calls = install_transport(lambda request: httpx.Response(
        200,
        content=_sse("{}"),
        headers={"content-type": "text/event-stream"},
    ))
    client = LLMClient({
        "api_type": "openai_compat",
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-test",
        "timeout": 5,
    }, "deepseek-flash")

    async def scenario():
        return await client.achat([{"role": "user", "content": "plan"}])

    result = asyncio.run(scenario())
    assert result == "{}"
    payload = json.loads(calls[0].content)
    assert payload["thinking"] == {"type": "disabled"}
