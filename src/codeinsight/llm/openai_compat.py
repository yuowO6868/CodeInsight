"""OpenAI 兼容的模型供应商（DeepSeek / SiliconFlow / 本地 vLLM 都走这里）。

源文档 §3.2「可配置 LLM API」。协议只认 `/chat/completions` 这一套：
换 provider 只需要换 `CI_LLM_BASE_URL` 与 `CI_LLM_MODEL`，不改 Agent 代码。

三件事在这个文件里被**显式**处理：

1. **流式与工具调用的组合**。`stream_with_tools` 边吐字边拼工具调用——
   工具调用的参数是分片到达的（`{"index":0,"function":{"arguments":"{\\"q"}`），
   只有按 `index` 累加才能还原。
2. **重试**走 `transport`，但是流一旦开始就不重试（否则用户看到重复前缀）。
3. **错误归一**：上游错误统一成 `UpstreamError`，Agent 层据此发 SSE `error`
   事件并保证 `done` 仍然发出。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

from codeinsight.llm.provider import DEFAULT_MAX_TOKENS, StreamChunk, ToolCall, ToolCallResponse
from codeinsight.llm.transport import request_with_retry, stream_with_retry

logger = logging.getLogger(__name__)


class LLMNotConfigured(RuntimeError):
    """没有 API key。调用方应当直接告诉用户去哪配，而不是抛网络错误。"""


def _tool_schema(tool: Mapping[str, Any]) -> dict[str, Any]:
    """内部工具描述 → OpenAI function schema。"""
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool["description"],
            "parameters": dict(tool["parameters"]),
        },
    }


class OpenAICompatProvider:
    """一个 OpenAI 兼容的 `/chat/completions` 端点。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 120.0,
        extra_headers: Mapping[str, str] | None = None,
        allow_empty_key: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self.extra_headers = dict(extra_headers or {})
        self.allow_empty_key = allow_empty_key
        # 部分思考模型（如 DeepSeek thinking）要求把上一轮 assistant 消息里的
        # reasoning_content 原样回传；遇到这个 400 时自动补齐占位后重试一次。
        self._reasoning_fallback = False
        # 上游若明确拒绝过大的 max_tokens，记住它允许的真实上限，避免每次重复报错。
        self._max_tokens_limit: int | None = None

    # ── 元信息 ────────────────────────────────────────────────

    @property
    def model_id(self) -> str:
        """完整模型标识。评测报告要记录它——不同版本的数字不能混着比。"""
        return self.model

    @property
    def enabled(self) -> bool:
        return bool(self.api_key) or self.allow_empty_key

    # ── 公共接口 ──────────────────────────────────────────────

    async def complete(
        self,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int = 0,
        temperature: float = 0.0,
    ) -> str:
        payload = self._payload(system, messages, temperature=temperature, max_tokens=max_tokens)
        data = await self._post(payload)
        return self._content(data)

    async def complete_with_tools(
        self,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int = 0,
        temperature: float = 0.0,
        tool_choice: str | Mapping[str, Any] = "auto",
    ) -> ToolCallResponse:
        payload = self._payload(
            system,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            tool_choice=tool_choice,
        )
        data = await self._post(payload)
        return self._tool_response(data)

    async def stream_with_tools(
        self,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int = 0,
        temperature: float = 0.0,
        tool_choice: str | Mapping[str, Any] = "auto",
    ) -> AsyncIterator[StreamChunk]:
        """流式补全。

        正文增量**立即**交出；工具调用在流末尾一次性给出。
        正文与工具调用可能同时出现（模型先解释一句再调工具），
        两样都保留——调用方自己决定正文算不算答案。
        """
        payload = self._payload(
            system,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            tool_choice=tool_choice,
            stream=True,
        )
        self._require_key()
        pending: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        reasoning_retry_used = False
        limit_retry_used = False
        budget_retry_used = False
        attempts = 0

        while attempts < 4:
            attempts += 1
            pending = {}
            finish_reason = None
            reasoning_parts: list[str] = []
            emitted_text = False
            retry_reasoning = False
            retry_limit = False

            async with stream_with_retry(
                "POST",
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=payload,
                timeout=self.timeout_s,
            ) as response:
                if response.status_code >= 400:
                    text = (await response.aread()).decode("utf-8", "replace")
                    if not reasoning_retry_used and _needs_reasoning_fallback(
                        response.status_code, text
                    ):
                        reasoning_retry_used = True
                        self._reasoning_fallback = True
                        payload = _with_reasoning_placeholders(payload)
                        retry_reasoning = True
                    else:
                        limit = _parse_max_tokens_limit(
                            response.status_code,
                            text,
                            int(payload.get("max_tokens") or 0),
                        )
                        if limit and not limit_retry_used:
                            limit_retry_used = True
                            self._max_tokens_limit = limit
                            payload = {**payload, "max_tokens": limit}
                            logger.warning("上游限制 max_tokens 上限，调整为 %s 后重试", limit)
                            retry_limit = True
                        else:
                            raise _http_error(response.status_code, text)
                else:
                    async for line in response.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[len("data:") :].strip()
                        if data == "[DONE]":
                            break
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        choice = (event.get("choices") or [{}])[0]
                        delta = choice.get("delta") or {}
                        reasoning = delta.get("reasoning_content")
                        if reasoning is None:
                            reasoning = delta.get("reasoning")
                        if isinstance(reasoning, str) and reasoning:
                            # 思考内容不直接展示；先缓存，确认这一轮没有因长度被截断后再交给运行时回传。
                            reasoning_parts.append(reasoning)
                        text = delta.get("content")
                        if isinstance(text, str) and text:
                            emitted_text = True
                            yield StreamChunk(text=text)
                        for piece in delta.get("tool_calls") or []:
                            _accumulate_tool_call(pending, piece)
                        if choice.get("finish_reason"):
                            finish_reason = str(choice["finish_reason"])

            if retry_reasoning or retry_limit:
                continue

            # 思考模型把 max_tokens 全用在了 reasoning_content 上会得到
            # finish_reason=length 且没有任何正文/工具调用；此时用户还什么都没看到，
            # 自动抬高一次输出预算重试，避免“模型没有返回可显示的最终答案”。
            if (
                finish_reason == "length"
                and not emitted_text
                and not pending
                and not budget_retry_used
            ):
                current_budget = int(payload.get("max_tokens") or 0)
                target_budget = DEFAULT_MAX_TOKENS
                if self._max_tokens_limit is not None:
                    target_budget = min(target_budget, self._max_tokens_limit)
                if target_budget > current_budget:
                    budget_retry_used = True
                    payload = {**payload, "max_tokens": target_budget}
                    logger.info(
                        "模型只输出了思考内容（finish_reason=length），将 max_tokens 提升到 %s 后重试",
                        target_budget,
                    )
                    continue

            if reasoning_parts:
                yield StreamChunk(reasoning_content="".join(reasoning_parts))
            break

        # 流结束不等于模型完成，缺少结束标记时不能执行可能不完整的工具请求。
        yield StreamChunk(
            tool_calls=_finalize_tool_calls(pending),
            finish_reason=finish_reason or "missing_finish_reason",
        )

    # ── 内部 ──────────────────────────────────────────────────

    def _require_key(self) -> None:
        if not self.api_key and not self.allow_empty_key:
            raise LLMNotConfigured(
                "没有配置模型 API Key——点右上角「模型设置」配置，或设置 CI_LLM_API_KEY"
            )

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            **self.extra_headers,
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _payload(
        self,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        *,
        temperature: float,
        max_tokens: int,
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: str | Mapping[str, Any] = "auto",
        stream: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "temperature": temperature,
        }
        if max_tokens > 0:
            budget = max_tokens
            if self._max_tokens_limit is not None:
                budget = min(budget, self._max_tokens_limit)
            payload["max_tokens"] = budget
        if tools:
            payload["tools"] = [_tool_schema(tool) for tool in tools]
            payload["tool_choice"] = tool_choice
        if stream:
            payload["stream"] = True
        if self._reasoning_fallback:
            # 首次识别到上游要求回传 reasoning_content 后，后续每次请求都主动补齐，
            # 因为运行时的合成 tool 消息（如关联材料预读）本身没有思考内容。
            payload = _with_reasoning_placeholders(payload)
        return payload

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._require_key()
        response = await request_with_retry(
            "POST",
            f"{self.base_url}/chat/completions",
            headers=self._headers(),
            json=payload,
            timeout=self.timeout_s,
        )
        retried_reasoning = False
        retried_limit = False
        for _ in range(2):
            if response.status_code != 400:
                break
            if not retried_reasoning and _needs_reasoning_fallback(
                response.status_code, response.text
            ):
                retried_reasoning = True
                self._reasoning_fallback = True
                payload = _with_reasoning_placeholders(payload)
            else:
                limit = _parse_max_tokens_limit(
                    response.status_code,
                    response.text,
                    int(payload.get("max_tokens") or 0),
                )
                if limit and not retried_limit:
                    retried_limit = True
                    self._max_tokens_limit = limit
                    payload = {**payload, "max_tokens": limit}
                    logger.warning("上游限制 max_tokens 上限，调整为 %s 后重试", limit)
                else:
                    break
            response = await request_with_retry(
                "POST",
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=payload,
                timeout=self.timeout_s,
            )
        if response.status_code >= 400:
            raise _http_error(response.status_code, response.text)
        try:
            return response.json()
        except ValueError as exc:
            raise UpstreamPayloadError(f"上游返回的不是 JSON：{exc}") from exc

    @staticmethod
    def _content(data: Mapping[str, Any]) -> str:
        try:
            return str(data["choices"][0]["message"].get("content") or "")
        except (KeyError, IndexError, TypeError) as exc:
            raise UpstreamPayloadError(f"上游响应缺少 choices[0].message：{exc}") from exc

    @staticmethod
    def _tool_response(data: Mapping[str, Any]) -> ToolCallResponse:
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise UpstreamPayloadError(f"上游响应缺少 choices[0].message：{exc}") from exc
        calls = [
            ToolCall(
                id=str(item.get("id") or f"call-{index}"),
                name=str((item.get("function") or {}).get("name") or ""),
                arguments=_parse_arguments((item.get("function") or {}).get("arguments")),
            )
            for index, item in enumerate(message.get("tool_calls") or [])
        ]
        return ToolCallResponse(content=str(message.get("content") or ""), tool_calls=calls)


class UpstreamPayloadError(RuntimeError):
    """上游 200 了，但响应体不是我们要的形状。"""


def _http_error(status: int, text: str) -> Exception:
    from codeinsight.llm.transport import UpstreamError

    return UpstreamError(f"上游返回 {status}：{text[:300]}", status=status)


def _needs_reasoning_fallback(status: int, text: str) -> bool:
    """思考模型要求回传 reasoning_content 时的 400 特征。"""
    lower = text.lower()
    return (
        status == 400
        and "reasoning_content" in lower
        and ("passed back" in lower or "thinking mode" in lower)
    )


def _with_reasoning_placeholders(payload: Mapping[str, Any]) -> dict[str, Any]:
    """给带 tool_calls 的 assistant 消息补齐 reasoning_content（缺省为空串）。"""
    messages = list(payload.get("messages") or [])
    changed = False
    patched: list[Any] = []
    for message in messages:
        if (
            isinstance(message, Mapping)
            and message.get("role") == "assistant"
            and message.get("tool_calls")
            and not isinstance(message.get("reasoning_content"), str)
        ):
            patched.append({**message, "reasoning_content": ""})
            changed = True
        else:
            patched.append(message)
    if not changed:
        return dict(payload)
    return {**payload, "messages": patched}


def _parse_max_tokens_limit(status: int, text: str, requested: int) -> int | None:
    """从上游 400 错误里解析 max_tokens 的真实模型上限（仅当明确小于请求值）。"""
    if status != 400:
        return None
    lower = text.lower()
    if "max_tokens" not in lower and "max_completion_tokens" not in lower:
        return None
    patterns = (
        r"max_tokens\s*:\s*\d+\s*>\s*(\d+)",
        r"at most\s+(\d+)",
        r"(?:<=|≤)\s*(\d+)",
        r"cannot exceed\s+(\d+)",
        r"maximum[^0-9]{0,60}(\d+)",
    )
    for pattern in patterns:
        match = re.search(pattern, lower)
        if not match:
            continue
        value = int(match.group(1))
        if value >= 128 and (requested <= 0 or value < requested):
            return value
    return None


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """工具参数是 JSON 字符串；空串按空对象处理。"""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _accumulate_tool_call(pending: dict[int, dict[str, Any]], piece: Mapping[str, Any]) -> None:
    index = int(piece.get("index", 0))
    slot = pending.setdefault(index, {"id": "", "name": "", "arguments": ""})
    if piece.get("id"):
        slot["id"] = str(piece["id"])
    function = piece.get("function") or {}
    if function.get("name"):
        slot["name"] = str(function["name"])
    if function.get("arguments"):
        slot["arguments"] += str(function["arguments"])


def _finalize_tool_calls(pending: dict[int, dict[str, Any]]) -> list[ToolCall]:
    return [
        ToolCall(
            id=slot["id"] or f"call-{index}",
            name=slot["name"],
            arguments=_parse_arguments(slot["arguments"]),
        )
        for index, slot in sorted(pending.items())
        if slot["name"]
    ]


__all__ = [
    "LLMNotConfigured",
    "OpenAICompatProvider",
    "StreamChunk",
    "UpstreamPayloadError",
]
