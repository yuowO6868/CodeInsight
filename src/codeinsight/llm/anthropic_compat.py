"""Anthropic 兼容的 Messages API 供应商（Claude 官方 / 兼容代理都走这里）。

与 OpenAI 协议的三处主要差异在这个文件里被显式抹平：

1. **工具描述**是 `{name, description, input_schema}`，不是 function 包一层；
2. **工具调用**是 assistant 的 `tool_use` 内容块，工具结果必须是 **user** 角色的
   `tool_result` 内容块——而运行时内部统一用 OpenAI 的 assistant.tool_calls +
   role=tool。发送前在这里双向转换，Agent 层无感知；
3. **流式事件**不是 chat.completion.chunk，而是 content_block_start/delta、
   message_delta 等命名事件；工具入参以 `input_json_delta` 分片到达。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

from codeinsight.llm.openai_compat import (
    LLMNotConfigured,
    UpstreamPayloadError,
    _http_error,
    _parse_arguments,
    _parse_max_tokens_limit,
)
from codeinsight.llm.provider import DEFAULT_MAX_TOKENS, StreamChunk, ToolCall, ToolCallResponse
from codeinsight.llm.transport import UpstreamError, request_with_retry, stream_with_retry

_DEFAULT_MAX_TOKENS = DEFAULT_MAX_TOKENS
_ANTHROPIC_VERSION = "2023-06-01"

_FINISH_REASONS = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "pause_turn": "stop",
    "refusal": "stop",
}


def _messages_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/messages"):
        return base
    if base.endswith("/v1"):
        return f"{base}/messages"
    return f"{base}/v1/messages"


def _tool_schema(tool: Mapping[str, Any]) -> dict[str, Any]:
    """内部工具描述 → Anthropic tool schema。"""
    return {
        "name": tool["name"],
        "description": tool.get("description") or "",
        "input_schema": dict(tool.get("parameters") or {"type": "object", "properties": {}}),
    }


def _tool_choice(choice: str | Mapping[str, Any] | None) -> dict[str, Any] | None:
    if choice is None or choice == "auto":
        return {"type": "auto"}
    if choice == "none":
        return None
    if choice == "required":
        return {"type": "any"}
    if isinstance(choice, Mapping):
        kind = choice.get("type")
        if kind == "function":
            name = (choice.get("function") or {}).get("name") or choice.get("name")
            if name:
                return {"type": "tool", "name": str(name)}
        if kind in {"auto", "any", "tool"}:
            return dict(choice)
        if kind == "none":
            return None
    return {"type": "auto"}


def _parse_tool_input(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        return _parse_arguments(raw)
    return {}


def _as_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if isinstance(content, list):
        blocks: list[dict[str, Any]] = []
        for item in content:
            if isinstance(item, Mapping):
                blocks.append(dict(item))
            elif item is not None:
                blocks.append({"type": "text", "text": str(item)})
        return blocks
    if content is None:
        return []
    return [{"type": "text", "text": str(content)}]


def _append_message(out: list[dict[str, Any]], role: str, blocks: list[dict[str, Any]]) -> None:
    """合并相邻同角色消息。Anthropic 要求 user/assistant 严格交替。"""
    if not blocks:
        return
    if out and out[-1]["role"] == role:
        previous = out[-1]["content"]
        if isinstance(previous, str):
            previous = [{"type": "text", "text": previous}] if previous else []
        out[-1]["content"] = [*previous, *blocks]
        return
    out.append({"role": role, "content": blocks})


def anthropic_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """运行时内部消息（OpenAI 形状）→ Anthropic messages。"""
    out: list[dict[str, Any]] = []
    for message in messages:
        role = str(message.get("role") or "user")
        if role == "system":
            # system 通过顶层 system 参数传递；这里防御性忽略。
            continue
        if role == "tool":
            call_id = str(message.get("tool_call_id") or "")
            raw = message.get("content")
            text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
            _append_message(
                out,
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": text or "(empty)",
                    }
                ],
            )
            continue
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            text = message.get("content")
            if isinstance(text, str) and text:
                blocks.append({"type": "text", "text": text})
            for index, call in enumerate(message.get("tool_calls") or []):
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function") or {}
                name = str(function.get("name") or call.get("name") or "")
                if not name:
                    continue
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(call.get("id") or f"call-{index}"),
                        "name": name,
                        "input": _parse_tool_input(function.get("arguments")),
                    }
                )
            _append_message(out, "assistant", blocks)
            continue
        _append_message(out, "user", _as_blocks(message.get("content")))
    return out


class AnthropicCompatProvider:
    """一个 Anthropic Messages API 兼容端点。"""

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
        self.url = _messages_url(self.base_url)
        self._max_tokens_limit: int | None = None

    @property
    def model_id(self) -> str:
        return self.model

    @property
    def enabled(self) -> bool:
        return bool(self.api_key) or self.allow_empty_key

    async def complete(
        self,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int = 0,
        temperature: float = 0.0,
    ) -> str:
        data = await self._post(
            self._payload(system, messages, max_tokens=max_tokens, temperature=temperature)
        )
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
        data = await self._post(
            self._payload(
                system,
                messages,
                max_tokens=max_tokens,
                temperature=temperature,
                tools=tools,
                tool_choice=tool_choice,
            )
        )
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
        payload = self._payload(
            system,
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            tools=tools,
            tool_choice=tool_choice,
            stream=True,
        )
        self._require_key()
        pending: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        limit_retry_used = False

        while True:
            async with stream_with_retry(
                "POST",
                self.url,
                headers=self._headers(),
                json=payload,
                timeout=self.timeout_s,
            ) as response:
                if response.status_code >= 400:
                    text = (await response.aread()).decode("utf-8", "replace")
                    limit = _parse_max_tokens_limit(
                        response.status_code, text, int(payload.get("max_tokens") or 0)
                    )
                    if limit and not limit_retry_used:
                        limit_retry_used = True
                        self._max_tokens_limit = limit
                        payload = {**payload, "max_tokens": limit}
                        continue
                    raise _http_error(response.status_code, text)
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:") :].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    kind = event.get("type")
                    if kind == "error":
                        detail = event.get("error") or {}
                        raise UpstreamError(
                            f"上游流式错误：{detail.get('type') or ''} {detail.get('message') or ''}".strip()
                        )
                    if kind == "content_block_start":
                        index = int(event.get("index", 0))
                        block = event.get("content_block") or {}
                        block_type = block.get("type")
                        if block_type == "tool_use":
                            pending[index] = {
                                "id": str(block.get("id") or f"call-{index}"),
                                "name": str(block.get("name") or ""),
                                "arguments": "",
                                "initial": _parse_tool_input(block.get("input")),
                            }
                        elif block_type == "text":
                            text = block.get("text")
                            if isinstance(text, str) and text:
                                yield StreamChunk(text=text)
                        continue
                    if kind == "content_block_delta":
                        index = int(event.get("index", 0))
                        delta = event.get("delta") or {}
                        delta_type = delta.get("type")
                        if delta_type == "text_delta":
                            text = delta.get("text")
                            if isinstance(text, str) and text:
                                yield StreamChunk(text=text)
                        elif delta_type == "input_json_delta":
                            slot = pending.setdefault(
                                index,
                                {"id": f"call-{index}", "name": "", "arguments": "", "initial": {}},
                            )
                            partial = delta.get("partial_json")
                            if isinstance(partial, str):
                                slot["arguments"] += partial
                        continue
                    if kind == "message_delta":
                        delta = event.get("delta") or {}
                        stop_reason = delta.get("stop_reason") or event.get("stop_reason")
                        if stop_reason:
                            finish_reason = _FINISH_REASONS.get(str(stop_reason), str(stop_reason))
                break

        calls = _finalize_tool_calls(pending)
        if finish_reason is None and calls:
            finish_reason = "tool_calls"
        yield StreamChunk(tool_calls=calls, finish_reason=finish_reason)

    # ── 内部 ──────────────────────────────────────────────────

    def _require_key(self) -> None:
        if not self.api_key and not self.allow_empty_key:
            raise LLMNotConfigured(
                "没有配置模型 API Key——点右上角「模型设置」配置，或设置 CI_LLM_API_KEY"
            )

    def _headers(self) -> dict[str, str]:
        headers = {
            "anthropic-version": _ANTHROPIC_VERSION,
            "Content-Type": "application/json",
            **self.extra_headers,
        }
        if self.api_key:
            headers["x-api-key"] = self.api_key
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
        budget = max_tokens if max_tokens > 0 else _DEFAULT_MAX_TOKENS
        if self._max_tokens_limit is not None:
            budget = min(budget, self._max_tokens_limit)
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": budget,
            "messages": anthropic_messages(messages),
            # Anthropic 只接受 [0, 1] 的温度。
            "temperature": max(0.0, min(1.0, float(temperature))),
        }
        if system:
            payload["system"] = system
        if tools:
            choice = _tool_choice(tool_choice)
            if choice is not None:
                payload["tools"] = [_tool_schema(tool) for tool in tools]
                payload["tool_choice"] = choice
        if stream:
            payload["stream"] = True
        return payload

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._require_key()
        response = await request_with_retry(
            "POST",
            self.url,
            headers=self._headers(),
            json=payload,
            timeout=self.timeout_s,
        )
        if response.status_code == 400:
            limit = _parse_max_tokens_limit(
                response.status_code, response.text, int(payload.get("max_tokens") or 0)
            )
            if limit:
                self._max_tokens_limit = limit
                payload = {**payload, "max_tokens": limit}
                response = await request_with_retry(
                    "POST",
                    self.url,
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
        content = data.get("content")
        if not isinstance(content, list):
            raise UpstreamPayloadError("上游响应缺少 content 内容块")
        return "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, Mapping) and block.get("type") == "text"
        )

    @staticmethod
    def _tool_response(data: Mapping[str, Any]) -> ToolCallResponse:
        content = data.get("content")
        if not isinstance(content, list):
            raise UpstreamPayloadError("上游响应缺少 content 内容块")
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in content:
            if not isinstance(block, Mapping):
                continue
            block_type = block.get("type")
            if block_type == "text":
                texts.append(str(block.get("text") or ""))
            elif block_type == "tool_use":
                calls.append(
                    ToolCall(
                        id=str(block.get("id") or f"call-{len(calls)}"),
                        name=str(block.get("name") or ""),
                        arguments=_parse_tool_input(block.get("input")),
                    )
                )
        return ToolCallResponse(content="".join(texts), tool_calls=calls)


def _finalize_tool_calls(pending: dict[int, dict[str, Any]]) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for index, slot in sorted(pending.items()):
        if not slot["name"]:
            continue
        raw = slot.get("arguments") or ""
        arguments = _parse_arguments(raw) if raw.strip() else dict(slot.get("initial") or {})
        calls.append(
            ToolCall(
                id=slot["id"] or f"call-{index}",
                name=slot["name"],
                arguments=arguments,
            )
        )
    return calls


__all__ = [
    "AnthropicCompatProvider",
    "LLMNotConfigured",
    "StreamChunk",
    "UpstreamPayloadError",
    "anthropic_messages",
]
