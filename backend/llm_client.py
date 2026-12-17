"""
llm_client.py  —— 统一 LLM 调用层

所有模块通过 get_client() 取一个 LLMClient 实例，
调用 chat(messages) 即可，无需关心厂商、URL、Key 等细节。

用法：
    from llm_client import get_client

    client = get_client()                        # 用全局 ACTIVE_PROVIDER
    client = get_client(module="planner")        # 用 MODULE_CONFIG["planner"]
    client = get_client(provider="deepseek",     # 直接指定厂商+模型
                        model="deepseek-chat")

    reply = client.chat([
        {"role": "system", "content": "..."},
        {"role": "user",   "content": "..."},
    ])

支持的 api_type：
    "openai_compat"  → 任何兼容 OpenAI /v1/chat/completions 的服务
                       （Ollama / DeepSeek / Moonshot / vLLM / LM Studio …）
"""

from __future__ import annotations

import asyncio
import json
import math
import logging
import re
import threading
import time
import urllib.request
import urllib.error
from typing import Any


logger = logging.getLogger(__name__)
_TRANSIENT_HTTP_CODES = {429, 500, 502, 503, 504}

_IO_TRACE_LOCK = threading.Lock()

def _io_trace(kind: str, messages: list, reply: Any, *,
              module: str = "", model: str = "") -> None:
    """LLM 原始输入输出全量落盘（取证开关 AEROWEAVER_LOG_LLM_IO=1 时启用）。

    每次 LLM 调用把完整输入 messages 与完整输出 reply 追加写入
    logs/llm_io_YYYY-MM-DD.txt（解析/整形前的事实记录，供上下文工程核对）。
    记录头带完整时间戳（含时区与毫秒）、module、model、kind。
    默认关闭；写失败静默忽略，绝不影响调用主链路。"""
    import datetime as _dt
    import os as _os
    if _os.getenv("AEROWEAVER_LOG_LLM_IO", "0").strip().lower() not in ("1", "true", "on"):
        return
    try:
        now = _dt.datetime.now().astimezone()
        day = now.date().isoformat()
        path = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                             "logs", f"llm_io_{day}.txt")
        lines = [
            f"╔══ {now.isoformat(timespec='milliseconds')} | module={module} "
            f"| model={model} | kind={kind} ═══"
        ]
        for i, msg in enumerate(messages or []):
            role = str(msg.get("role", "?"))
            content = str(msg.get("content", ""))
            lines.append(f"─── 输入 messages[{i}] [{role}] ───")
            lines.append(content)
        lines.append("─── 输出 ───")
        lines.append(str(reply if reply is not None else "").strip())
        lines.append("")
        with _IO_TRACE_LOCK:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
    except Exception:
        pass


def _strip_thinking(text: str) -> str:
    """
    过滤推理模型（如 qwen3、deepseek-r1）输出的 <think>...</think> 推理链，
    只保留最终回复内容。
    """
    # 去掉 <think>...</think> 块（包括跨行）
    text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE)
    return text.strip()

def _safe_logprob(value: Any) -> float:
    """Return a finite log-probability without exposing provider payloads."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return -20.0
    return parsed if math.isfinite(parsed) else -20.0

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import config as _cfg


class LLMUserError(RuntimeError):
    """Safe, user-facing LLM error.

    message is suitable for UI display; detail keeps technical diagnostics for
    logs without leaking raw provider responses or full URLs to users.
    """

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.detail = detail


def _friendly_http_error(code: int, body: str, model: str) -> str:
    body_l = (body or "").lower()
    if code in (401, 403):
        return "模型服务鉴权失败：请检查 API Key 是否正确，或该 Key 是否有权限访问当前模型。"
    if code == 402:
        return "模型服务账户余额不足：请在模型服务商控制台充值后重试。"
    if code == 404 or "model_not_found" in body_l or "model" in body_l and "not found" in body_l:
        return f"模型不可用：请检查模型名 `{model}` 是否存在，或当前渠道是否支持这个模型。"
    if code == 429:
        return "模型服务请求过于频繁：系统已自动重试，请稍后再试。"
    if code in (500, 502, 503, 504):
        return "模型服务暂时不可用：系统已自动重试，请稍后再试。"
    return f"模型服务返回错误 HTTP {code}：请检查渠道配置。"


def _friendly_connection_error(reason: Any) -> str:
    reason_l = str(reason or "").lower()
    if any(marker in reason_l for marker in (
        "temporary failure in name resolution",
        "name or service not known",
        "getaddrinfo failed",
    )):
        return "模型服务域名解析暂时失败：系统已自动重试，请稍后再试。"
    if "timed out" in reason_l or "timeout" in reason_l:
        return "模型服务响应超时：系统已自动重试，请稍后再试。"
    if "reset" in reason_l or "closed" in reason_l:
        return "模型服务连接被中断：系统已自动重试，请稍后再试。"
    return "暂时无法连接模型服务：系统已自动重试，请稍后再试。"


# ── LLMClient ────────────────────────────────────────────────────────────────

class LLMClient:
    """
    统一 LLM 客户端。
    屏蔽厂商差异，对外只暴露 chat() 方法。
    """

    def __init__(self, provider_cfg: dict, model: str, module: str | None = None):
        """
        Args:
            provider_cfg: PROVIDERS[name] 字典
            model:        具体使用的模型 ID
            module:       调用模块名（只用于 llm_io 取证日志）
        """
        self._api_type = provider_cfg["api_type"]
        self._module = str(module or "")
        self._base_url = provider_cfg["base_url"].rstrip("/")
        self._api_key  = provider_cfg["api_key"]
        self._model    = model
        self._timeout  = provider_cfg.get("timeout", 60)
        self._thinking = provider_cfg.get("thinking")
        # OpenAI 兼容接口的 reasoning 开关（Ollama: none 关闭思考）。
        self._reasoning_effort = provider_cfg.get("reasoning_effort")
        if (
            self._thinking is None
            and self._base_url.startswith("https://api.deepseek.com")
            and (
                self._model.startswith("deepseek-v4-")
                or self._model == "deepseek-flash"
            )
        ):
            self._thinking = {"type": "disabled"}
        try:
            self._max_retries = max(0, int(provider_cfg.get("max_retries", 2)))
        except (TypeError, ValueError):
            self._max_retries = 2

    def _adapt_openai_params(
        self,
        temperature: float,
        max_tokens: int | None,
    ) -> tuple[float, int | None]:
        """Adapt temperature / max_tokens for models with strict upstream rules."""
        model_lower = (self._model or "").lower()
        if model_lower.startswith("kimi"):
            # Some Kimi endpoints (e.g. kimi-3.1p / k2.5) reject temperature != 1
            # and consume max_tokens on reasoning_content before emitting content.
            temperature = 1
            if max_tokens is not None and max_tokens < 1024:
                max_tokens = 1024
        return temperature, max_tokens

    def _wait_before_retry(self, operation: str, attempt: int, reason: Any) -> None:
        delay = min(0.5 * (2 ** attempt), 2.0)
        logger.warning(
            "%s transient failure for model %s; retry %d/%d in %.1fs: %s",
            operation,
            self._model,
            attempt + 1,
            self._max_retries,
            delay,
            reason,
        )
        time.sleep(delay)

    # ── 公开接口 ──────────────────────────────────────────────────────────────

    @property
    def model(self) -> str:
        return self._model

    @property
    def provider_url(self) -> str:
        return self._base_url

    def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
        on_chunk: Any = None,
        **kwargs: Any,
    ) -> str:
        """
        发送多轮对话请求，返回 assistant 回复文本。

        Args:
            messages:    消息列表，格式 [{"role": "system"|"user"|"assistant", "content": str}]
            temperature: 温度参数，默认 0.7
            max_tokens:  最大输出 token 数，None 表示不限制
            on_chunk:    流式回调 on_chunk(text_fragment: str)，每收到一个 token 就调用
            **kwargs:    其他透传给 API 的参数

        Returns:
            str: assistant 回复内容

        Raises:
            RuntimeError: 网络错误或响应解析失败
        """
        if self._api_type == "openai_compat":
            reply = self._chat_openai_compat(messages, temperature, max_tokens, on_chunk=on_chunk, **kwargs)
            _io_trace(f"chat·{self._model}", messages, reply,
                      module=self._module, model=self._model)
            return reply
        else:
            raise NotImplementedError(f"api_type '{self._api_type}' 暂不支持")

    # ── async 双轨层（二期）：并发热点在事件循环上走真异步 HTTP ────────────────

    async def achat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
        on_chunk: Any = None,
        **kwargs: Any,
    ) -> str:
        """chat() 的协程版本（httpx.AsyncClient 真异步流式）。

        契约与 chat() 逐条对齐：返回纯 str（过 _strip_thinking）；重试码集、
        退避算法一致；流式中已收到任何 content 即禁重试（on_chunk 永不重复）；
        一切失败收敛为 LLMUserError（复用同一套中文文案）。
        on_chunk 仍是同步回调（app.compat.emit 非阻塞线程安全，可在事件循环内直接调）。
        """
        if self._api_type == "openai_compat":
            reply = await self._achat_openai_compat(messages, temperature, max_tokens, on_chunk=on_chunk, **kwargs)
            _io_trace(f"achat·{self._model}", messages, reply,
                      module=self._module, model=self._model)
            return reply
        raise NotImplementedError(f"api_type '{self._api_type}' 暂不支持 async chat")

    async def _await_before_retry(self, operation: str, attempt: int, reason: Any) -> None:
        delay = min(0.5 * (2 ** attempt), 2.0)
        logger.warning(
            "%s transient failure for model %s; retry %d/%d in %.1fs: %s",
            operation,
            self._model,
            attempt + 1,
            self._max_retries,
            delay,
            reason,
        )
        await asyncio.sleep(delay)

    async def _achat_openai_compat(
        self,
        messages: list[dict],
        temperature: float,
        max_tokens: int | None,
        on_chunk=None,
        **kwargs,
    ) -> str:
        import httpx

        temperature, max_tokens = self._adapt_openai_params(temperature, max_tokens)
        url = f"{self._base_url}/chat/completions"
        payload: dict = {
            "model":       self._model,
            "messages":    messages,
            "stream":      True,
            "temperature": temperature,
            **kwargs,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if self._thinking is not None:
            payload["thinking"] = self._thinking
        if self._reasoning_effort is not None:
            payload["reasoning_effort"] = self._reasoning_effort

        headers = {
            "Content-Type":  "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }

        for attempt in range(self._max_retries + 1):
            chunks: list[str] = []
            try:
                client = _get_async_client()
                async with client.stream(
                    "POST", url, json=payload, headers=headers,
                    timeout=httpx.Timeout(self._timeout),
                ) as resp:
                    # 对齐 urllib：HTTPError 在读 body 前抛出 → 此处必然 0 chunk，重试安全
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", errors="replace")
                        code = resp.status_code
                        if code in _TRANSIENT_HTTP_CODES and attempt < self._max_retries:
                            await self._await_before_retry("achat", attempt, f"HTTP {code}")
                            continue
                        raise LLMUserError(
                            _friendly_http_error(code, body, self._model),
                            detail=f"HTTP {code} from {url}: {body[:400]}",
                        )
                    async for raw_line in resp.aiter_lines():
                        line = raw_line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        payload_str = line[5:].strip()
                        if payload_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(payload_str)
                            delta = chunk["choices"][0].get("delta", {})
                            content = delta.get("content")
                            if content:
                                chunks.append(content)
                                if on_chunk:
                                    on_chunk(content)
                        except (json.JSONDecodeError, KeyError, IndexError):
                            continue

                reply = _strip_thinking("".join(chunks).strip())
                if not reply:
                    raise LLMUserError(
                        "模型服务未返回有效答复：请检查模型模式与输出配置。",
                        detail=f"Empty streamed content from {url}; model={self._model}",
                    )
                return reply
            except httpx.TimeoutException as e:
                # 对齐 sync：流中途（chunks 非空）禁重试
                if attempt < self._max_retries and not chunks:
                    await self._await_before_retry("achat", attempt, e)
                    continue
                raise LLMUserError(
                    _friendly_connection_error(e),
                    detail=f"Timeout from {url} after {attempt + 1} attempt(s): {e}",
                ) from e
            except httpx.HTTPError as e:
                # TransportError 族（连接失败/流中途断开）；HTTPStatusError 不会出现（未用 raise_for_status）
                if attempt < self._max_retries and not chunks:
                    await self._await_before_retry("achat", attempt, e)
                    continue
                raise LLMUserError(
                    _friendly_connection_error(e),
                    detail=f"Network error from {url} after {attempt + 1} attempt(s): {e}",
                ) from e

    def rank_candidates(
        self,
        messages: list[dict[str, str]],
        candidate_ids: list[str],
        temperature: float = 0.0,
        max_tokens: int = 4,
    ) -> dict[str, Any]:
        """Rank safe candidate IDs and return provider log-probabilities.

        This is separate from chat because the normal agent loop streams text.
        It never returns executable code.
        """
        ids = [str(item).strip() for item in candidate_ids if str(item).strip()]
        if not ids:
            return {"selected_id": None, "logprobs": {}, "source": "empty"}
        if self._api_type != "openai_compat":
            raise NotImplementedError(f"api_type '{self._api_type}' 暂不支持 candidate ranking")
        ranked = self._rank_candidates_openai_compat(
            messages, ids, temperature=temperature, max_tokens=max_tokens
        )
        _io_trace(f"rank_candidates·{self._model}·候选{len(ids)}", messages,
                  str(ranked.get("selected_id")),
                  module=self._module, model=self._model)
        return ranked

    def _rank_candidates_openai_compat(
        self,
        messages: list[dict[str, str]],
        candidate_ids: list[str],
        *,
        temperature: float,
        max_tokens: int,
    ) -> dict[str, Any]:
        instruction = (
            "Select exactly one candidate ID from this allow-list and output only that ID. "
            f"Allow-list: {', '.join(candidate_ids)}"
        )
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [*messages, {"role": "user", "content": instruction}],
            "stream": False,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "logprobs": True,
            "top_logprobs": min(20, len(candidate_ids)),
        }
        if self._thinking is not None:
            payload["thinking"] = self._thinking
        if self._reasoning_effort is not None:
            payload["reasoning_effort"] = self._reasoning_effort
        request = urllib.request.Request(
            f"{self._base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                body = response.read().decode("utf-8")
            parsed = json.loads(body)
            choice = parsed["choices"][0]
            content = str((choice.get("message") or {}).get("content") or "").strip()
            selected = next(
                (item for item in candidate_ids if re.search(
                    rf"(?<![A-Za-z0-9_]){re.escape(item)}(?![A-Za-z0-9_])",
                    content,
                    flags=re.IGNORECASE,
                )),
                candidate_ids[0],
            )
            values: dict[str, float] = {}
            token_rows = ((choice.get("logprobs") or {}).get("content") or [])
            for row in token_rows:
                candidates = list(row.get("top_logprobs") or [])
                candidates.append(row)
                for token_row in candidates:
                    token = str(token_row.get("token") or "").strip()
                    if token in candidate_ids and token not in values:
                        values[token] = _safe_logprob(token_row.get("logprob"))
            uniform = -math.log(max(len(candidate_ids), 1))
            values = {item: values.get(item, uniform) for item in candidate_ids}
            return {
                "selected_id": selected,
                "logprobs": values,
                "content": content,
                "source": "provider_logprobs",
            }
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise LLMUserError(
                _friendly_http_error(exc.code, body, self._model),
                detail=f"candidate ranking HTTP {exc.code}: {body[:300]}",
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, KeyError, IndexError) as exc:
            raise LLMUserError(
                "模型候选排序暂不可用：将回退到经验先验。",
                detail=f"candidate ranking failed: {exc}",
            ) from exc

    # ── 内部实现 ──────────────────────────────────────────────────────────────

    def _chat_openai_compat(
        self,
        messages: list[dict],
        temperature: float,
        max_tokens: int | None,
        on_chunk=None,
        **kwargs,
    ) -> str:
        """
        调用 OpenAI 兼容接口 POST /v1/chat/completions。

        使用流式模式（stream=True）逐块读取，避免推理模型长时间等待导致连接断开。
        最终拼接所有 delta.content 返回完整文本（过滤掉 <think> 推理链）。
        """
        temperature, max_tokens = self._adapt_openai_params(temperature, max_tokens)
        url = f"{self._base_url}/chat/completions"

        payload: dict = {
            "model":       self._model,
            "messages":    messages,
            "stream":      True,   # 流式，避免推理模型超时断连
            "temperature": temperature,
            **kwargs,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if self._thinking is not None:
            payload["thinking"] = self._thinking
        if self._reasoning_effort is not None:
            payload["reasoning_effort"] = self._reasoning_effort

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type":  "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
            method="POST",
        )

        for attempt in range(self._max_retries + 1):
            chunks: list[str] = []
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8").strip()
                        if not line or not line.startswith("data:"):
                            continue
                        payload_str = line[5:].strip()
                        if payload_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(payload_str)
                            delta = chunk["choices"][0].get("delta", {})
                            content = delta.get("content")
                            if content:
                                chunks.append(content)
                                if on_chunk:
                                    on_chunk(content)
                        except (json.JSONDecodeError, KeyError, IndexError):
                            continue

                reply = _strip_thinking("".join(chunks).strip())
                if not reply:
                    raise LLMUserError(
                        "模型服务未返回有效答复：请检查模型模式与输出配置。",
                        detail=f"Empty streamed content from {url}; model={self._model}",
                    )
                return reply
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                if e.code in _TRANSIENT_HTTP_CODES and attempt < self._max_retries:
                    self._wait_before_retry("chat", attempt, f"HTTP {e.code}")
                    continue
                raise LLMUserError(
                    _friendly_http_error(e.code, body, self._model),
                    detail=f"HTTP {e.code} from {url}: {body[:400]}",
                ) from e
            except urllib.error.URLError as e:
                if attempt < self._max_retries and not chunks:
                    self._wait_before_retry("chat", attempt, e.reason)
                    continue
                raise LLMUserError(
                    _friendly_connection_error(e.reason),
                    detail=f"URLError from {url} after {attempt + 1} attempt(s): {e.reason}",
                ) from e
            except (TimeoutError, ConnectionError, OSError) as e:
                if attempt < self._max_retries and not chunks:
                    self._wait_before_retry("chat", attempt, e)
                    continue
                raise LLMUserError(
                    _friendly_connection_error(e),
                    detail=f"Network error from {url} after {attempt + 1} attempt(s): {e}",
                ) from e

    def chat_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
        tool_choice: str = "auto",
        temperature: float = 0.3,
    ) -> dict:
        """
        发送工具调用请求（非流式），返回 LLM 的完整响应结构。

        与 chat() 的区别：
            - 非流式模式（stream=False）：必须等待 LLM 完成后才能读取 tool_calls
            - 返回完整 message 对象而非纯文本，以便调用方解析 tool_calls

        注意（Ollama qwen3.5:9b）：
            推理模型在非流式模式下可能超时断连。
            若遇到此问题，建议换用支持 function calling 的非推理模型
            （如 qwen2.5:7b 或云端 deepseek-chat）。

        Args:
            messages    : 消息列表
            tools       : OpenAI Function Calling 格式的工具定义列表
            tool_choice : "auto" / "none" / 指定工具名，默认 "auto"
            temperature : 温度参数，工具调用场景建议低温，默认 0.3

        Returns:
            dict: {
                "finish_reason": str,   # "stop" | "tool_calls" | "length" | ...
                "message": {
                    "role":       "assistant",
                    "content":    str | None,
                    "tool_calls": list[dict] | None   # 有工具调用时存在
                }
            }

        Raises:
            RuntimeError: 网络错误或响应解析失败
        """
        if self._api_type == "openai_compat":
            result = self._chat_with_tools_openai_compat(
                messages, tools, tool_choice, temperature
            )
            _io_trace(f"chat_with_tools·{self._model}", messages,
                      json.dumps(result.get("message") or {}, ensure_ascii=False),
                      module=self._module, model=self._model)
            return result
        else:
            raise NotImplementedError(f"api_type '{self._api_type}' 暂不支持 chat_with_tools")

    def _chat_with_tools_openai_compat(
        self,
        messages: list[dict],
        tools: list[dict],
        tool_choice: str,
        temperature: float,
    ) -> dict:
        """
        非流式调用 OpenAI 兼容接口，解析 tool_calls。

        注意：此方法使用 stream=False，推理模型可能因耗时过长导致连接断开。
        建议工具调用场景使用响应快的非推理模型（如 qwen2.5:7b）。
        """
        temperature, _ = self._adapt_openai_params(temperature, None)
        url = f"{self._base_url}/chat/completions"

        payload: dict = {
            "model":       self._model,
            "messages":    messages,
            "tools":       tools,
            "tool_choice": tool_choice,
            "stream":      False,
            "temperature": temperature,
        }
        if self._thinking is not None:
            payload["thinking"] = self._thinking
        if self._reasoning_effort is not None:
            payload["reasoning_effort"] = self._reasoning_effort

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type":  "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
            method="POST",
        )

        for attempt in range(self._max_retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    body = resp.read().decode("utf-8")

                response_json = json.loads(body)
                choice = response_json["choices"][0]
                finish_reason = choice.get("finish_reason", "stop")
                message = choice.get("message", {})

                content = message.get("content") or ""
                if content:
                    message = dict(message)
                    message["content"] = _strip_thinking(content)

                return {
                    "finish_reason": finish_reason,
                    "message": message,
                }
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                if e.code in _TRANSIENT_HTTP_CODES and attempt < self._max_retries:
                    self._wait_before_retry("chat_with_tools", attempt, f"HTTP {e.code}")
                    continue
                raise LLMUserError(
                    _friendly_http_error(e.code, body, self._model),
                    detail=f"chat_with_tools HTTP {e.code} from {url}: {body[:400]}",
                ) from e
            except urllib.error.URLError as e:
                if attempt < self._max_retries:
                    self._wait_before_retry("chat_with_tools", attempt, e.reason)
                    continue
                raise LLMUserError(
                    _friendly_connection_error(e.reason),
                    detail=f"chat_with_tools URLError from {url} after {attempt + 1} attempt(s): {e.reason}",
                ) from e
            except (TimeoutError, ConnectionError, OSError) as e:
                if attempt < self._max_retries:
                    self._wait_before_retry("chat_with_tools", attempt, e)
                    continue
                raise LLMUserError(
                    _friendly_connection_error(e),
                    detail=f"chat_with_tools network error from {url} after {attempt + 1} attempt(s): {e}",
                ) from e
            except (json.JSONDecodeError, KeyError, IndexError) as e:
                raise LLMUserError(
                    "模型服务响应格式异常：请确认该地址兼容 OpenAI Chat Completions 接口。",
                    detail=f"chat_with_tools parse failed: {e}",
                ) from e

    def __repr__(self) -> str:
        return f"<LLMClient provider={self._base_url} model={self._model}>"


# ── async 共享连接池（二期）─────────────────────────────────────────────────
_async_client = None
_async_client_lock = threading.Lock()


def _get_async_client():
    """模块级共享 httpx.AsyncClient（连接池）。

    LLMClient 实例无连接状态，async 路径的连接复用收敛到这里。
    测试可 monkeypatch 本工厂注入 httpx.MockTransport。
    """
    global _async_client
    if _async_client is None or _async_client.is_closed:
        with _async_client_lock:
            if _async_client is None or _async_client.is_closed:
                import httpx

                _async_client = httpx.AsyncClient(timeout=httpx.Timeout(60.0))
    return _async_client


async def close_async_client() -> None:
    """应用停机时释放共享连接池（main._on_shutdown 调用）。"""
    global _async_client
    with _async_client_lock:
        if _async_client is not None and not _async_client.is_closed:
            await _async_client.aclose()
        _async_client = None


# ── 工厂函数 ──────────────────────────────────────────────────────────────────

_UAV_MODULE_PREFIX = "uav_"


def uav_module_name(robot_id: str) -> str:
    """把 UAV_3 / UAV-3 / uav_3 统一映射到 MODULE_CONFIG 键 uav_3。"""
    raw = str(robot_id or "").strip().lower().replace("-", "_")
    if not raw:
        raise ValueError("[LLMClient] robot_id 不能为空")
    if not raw.startswith(_UAV_MODULE_PREFIX):
        raw = _UAV_MODULE_PREFIX + raw
    return raw


def get_uav_client(robot_id: str) -> LLMClient:
    """取某架无人机子智能体的客户端。

    uav_N 的 provider/model 都为空时跟随 planner（保持历史行为）；
    任一字段有值时按自身模块路由，缺省字段回退全局 provider。
    """
    return get_client(module=uav_module_name(robot_id))


def resolve_module_route(module: str | None) -> tuple[str, str]:
    """只读解析模块当前生效的 provider/model（配置接口展示用）。"""
    resolved_provider = _resolve_module_field(module, "provider") or _cfg.ACTIVE_PROVIDER
    provider_cfg = _cfg.PROVIDERS.get(resolved_provider, {})
    resolved_model = (
        _resolve_module_field(module, "model")
        or provider_cfg.get("default_model", "")
    )
    return resolved_provider, resolved_model


def get_client(
    module:   str | None = None,
    provider: str | None = None,
    model:    str | None = None,
) -> LLMClient:
    """
    获取 LLMClient 实例。优先级（高 → 低）：

        1. 直接传入的 provider / model 参数
        2. MODULE_CONFIG[module] 中指定的配置
        3. ACTIVE_PROVIDER + provider.default_model

    Args:
        module:   模块名称，例如 "planner" / "doc_generator"
                  用于查询 MODULE_CONFIG，None 表示跳过
        provider: 厂商名称，覆盖 module 配置，例如 "deepseek"
        model:    模型 ID，覆盖 provider.default_model

    Returns:
        LLMClient 实例

    Examples:
        get_client()                             # 全局默认
        get_client(module="planner")             # 用 planner 的模块配置
        get_client(provider="openai")            # 强制用 openai 厂商
        get_client(provider="deepseek",
                   model="deepseek-coder")       # 指定厂商 + 模型
    """
    # Step 1：确定 provider 名称
    resolved_provider = (
        provider
        or _resolve_module_field(module, "provider")
        or _cfg.ACTIVE_PROVIDER
    )

    if resolved_provider not in _cfg.PROVIDERS:
        raise ValueError(
            f"[LLMClient] 未知厂商 '{resolved_provider}'，"
            f"可选值：{list(_cfg.PROVIDERS.keys())}"
        )
    provider_cfg = _cfg.PROVIDERS[resolved_provider]

    # Step 2：确定模型
    resolved_model = (
        model
        or _resolve_module_field(module, "model")
        or provider_cfg["default_model"]
    )

    return LLMClient(provider_cfg, resolved_model, module=module)


def _effective_module(module: str | None) -> str | None:
    """空的 uav_N 模块槽跟随 planner，保持接入前的行为。"""
    if module and module.startswith(_UAV_MODULE_PREFIX):
        module_cfg = _cfg.MODULE_CONFIG.get(module) or {}
        if module_cfg.get("provider") is None and module_cfg.get("model") is None:
            return "planner"
    return module


def _resolve_module_field(module: str | None, field: str) -> str | None:
    """从 MODULE_CONFIG 读取指定模块的某字段值（None 表示未配置）。"""
    if module is None:
        return None
    effective = _effective_module(module)
    if effective is None:
        return None
    return _cfg.MODULE_CONFIG.get(effective, {}).get(field)
