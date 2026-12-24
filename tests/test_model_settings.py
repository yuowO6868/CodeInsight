"""模型配置框架：任意 OpenAI / Anthropic 协议档案、存储脱敏与协议转换。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from codeinsight.api.app import create_app
from codeinsight.config import Settings
from codeinsight.llm import transport
from codeinsight.llm.anthropic_compat import AnthropicCompatProvider, anthropic_messages
from codeinsight.llm.openai_compat import OpenAICompatProvider
from codeinsight.llm.profiles import (
    ProfileValidationError,
    active_profile,
    load_model_settings,
    model_settings_path,
    normalize_providers,
    profile_from_fields,
    provider_from_profile,
    resolve_provider,
    save_model_settings,
)
from codeinsight.llm.transport import UpstreamError


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def _mock_client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _sse(*events: dict[str, Any]) -> bytes:
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
    ).encode("utf-8")


def test_anthropic_messages_convert_tool_roundtrip() -> None:
    converted = anthropic_messages(
        [
            {"role": "system", "content": "ignored"},
            {"role": "user", "content": "入口在哪"},
            {
                "role": "assistant",
                "content": "我先搜一下",
                "tool_calls": [
                    {
                        "id": "toolu_1",
                        "type": "function",
                        "function": {"name": "search_code", "arguments": '{"query":"入口"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "toolu_1", "content": "src/a.py:1"},
            {"role": "tool", "tool_call_id": "toolu_2", "content": "src/b.py:2"},
            {"role": "user", "content": "继续"},
        ]
    )
    assert [item["role"] for item in converted] == ["user", "assistant", "user"]
    assert converted[0]["content"] == [{"type": "text", "text": "入口在哪"}]
    assistant_blocks = converted[1]["content"]
    assert assistant_blocks[0] == {"type": "text", "text": "我先搜一下"}
    assert assistant_blocks[1] == {
        "type": "tool_use",
        "id": "toolu_1",
        "name": "search_code",
        "input": {"query": "入口"},
    }
    # 两个工具结果 + 后续 user 文本合并成同一个 user 轮次，保证严格交替。
    user_blocks = converted[2]["content"]
    assert [block["type"] for block in user_blocks] == ["tool_result", "tool_result", "text"]
    assert user_blocks[0] == {
        "type": "tool_result",
        "tool_use_id": "toolu_1",
        "content": "src/a.py:1",
    }
    assert user_blocks[2] == {"type": "text", "text": "继续"}


def test_anthropic_complete_with_tools_request_and_response(monkeypatch) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            request=request,
            json={
                "content": [
                    {"type": "text", "text": "查一下"},
                    {
                        "type": "tool_use",
                        "id": "toolu_9",
                        "name": "search_code",
                        "input": {"query": "x"},
                    },
                ],
                "stop_reason": "tool_use",
            },
        )

    client = _mock_client(handler)
    monkeypatch.setattr(transport, "get_http_client", lambda: client)

    provider = AnthropicCompatProvider(
        base_url="https://proxy.example.com", api_key="sk-ant", model="claude-test"
    )

    async def run():
        try:
            return await provider.complete_with_tools(
                "系统提示",
                [{"role": "user", "content": "找一下"}],
                [
                    {
                        "name": "search_code",
                        "description": "搜代码",
                        "parameters": {"type": "object"},
                    }
                ],
            )
        finally:
            await client.aclose()

    result = asyncio.run(run())
    assert seen["url"] == "https://proxy.example.com/v1/messages"
    assert seen["headers"]["x-api-key"] == "sk-ant"
    assert seen["headers"]["anthropic-version"] == "2023-06-01"
    body = seen["body"]
    assert body["model"] == "claude-test"
    assert body["system"] == "系统提示"
    assert body["max_tokens"] > 0
    assert body["tools"] == [
        {"name": "search_code", "description": "搜代码", "input_schema": {"type": "object"}}
    ]
    assert body["tool_choice"] == {"type": "auto"}
    assert result.content == "查一下"
    assert len(result.tool_calls) == 1
    assert result.tool_calls[0].id == "toolu_9"
    assert result.tool_calls[0].name == "search_code"
    assert result.tool_calls[0].arguments == {"query": "x"}


def test_anthropic_stream_emits_text_and_accumulates_tool_input(monkeypatch) -> None:
    sse = _sse(
        {"type": "message_start", "message": {"id": "msg_1"}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "先看"},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "入口"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {
                "type": "tool_use",
                "id": "toolu_2",
                "name": "search_code",
                "input": {},
            },
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": '{"query":'},
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": '"入口"}'},
        },
        {"type": "content_block_stop", "index": 1},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
        {"type": "message_stop"},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.anthropic.com/v1/messages"
        return httpx.Response(
            200,
            request=request,
            headers={"content-type": "text/event-stream"},
            content=sse,
        )

    client = _mock_client(handler)
    monkeypatch.setattr(transport, "get_http_client", lambda: client)
    provider = AnthropicCompatProvider(
        base_url="https://api.anthropic.com/v1", api_key="sk-ant", model="claude-test"
    )

    async def run():
        try:
            chunks = []
            async for chunk in provider.stream_with_tools(
                "s", [{"role": "user", "content": "q"}], []
            ):
                chunks.append(chunk)
            return chunks
        finally:
            await client.aclose()

    chunks = asyncio.run(run())
    assert "".join(chunk.text for chunk in chunks) == "先看入口"
    final = chunks[-1]
    assert final.finish_reason == "tool_calls"
    assert [(call.id, call.name, call.arguments) for call in final.tool_calls] == [
        ("toolu_2", "search_code", {"query": "入口"})
    ]


def test_openai_provider_allows_empty_key_for_local_endpoints(monkeypatch) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            request=request,
            json={"choices": [{"message": {"content": "OK"}}]},
        )

    client = _mock_client(handler)
    monkeypatch.setattr(transport, "get_http_client", lambda: client)
    provider = OpenAICompatProvider(
        base_url="http://127.0.0.1:11434/v1",
        api_key="",
        model="qwen-local",
        allow_empty_key=True,
    )

    async def run():
        try:
            return await provider.complete("s", [{"role": "user", "content": "ping"}])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "OK"
    assert "authorization" not in seen["headers"]
    assert provider.enabled is True


def test_legacy_v1_merges_same_provider_into_multiple_models(data_dir: Path) -> None:
    payload = {
        "version": 1,
        "active_id": "p2",
        "profiles": [
            {
                "id": "p1",
                "name": "DeepSeek",
                "protocol": "openai",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-chat",
                "api_key": "sk-a",
                "timeout_s": 120,
            },
            {
                "id": "p2",
                "name": "DeepSeek",
                "protocol": "openai",
                "base_url": "https://api.deepseek.com/v1/",
                "model": "deepseek-reasoner",
                "api_key": "sk-a",
                "timeout_s": 120,
            },
            {
                "id": "p3",
                "name": "Claude",
                "protocol": "anthropic",
                "base_url": "https://api.anthropic.com",
                "model": "claude-sonnet-5",
                "api_key": "sk-ant",
                "timeout_s": 120,
            },
        ],
    }
    model_settings_path(data_dir).write_text(json.dumps(payload), encoding="utf-8")
    stored = load_model_settings(data_dir)
    assert len(stored["providers"]) == 2
    deepseek = next(item for item in stored["providers"] if item.protocol == "openai")
    assert [model.model for model in deepseek.models] == ["deepseek-chat", "deepseek-reasoner"]
    assert stored["active"] is not None
    assert stored["active"]["provider_id"] == deepseek.id
    active_model = next(
        model for model in deepseek.models if model.id == stored["active"]["model_id"]
    )
    assert active_model.model == "deepseek-reasoner"
    profile = active_profile(data_dir)
    assert profile is not None
    assert (profile.model, profile.api_key) == ("deepseek-reasoner", "sk-a")


def test_provider_store_multi_models_keeps_and_clears_keys(data_dir: Path) -> None:
    providers = normalize_providers(
        [
            {
                "id": "p1",
                "name": "DeepSeek",
                "protocol": "openai",
                "base_url": "https://api.deepseek.com/v1/",
                "api_key": "sk-secret",
                "models": [
                    {"id": "m1", "model": "deepseek-chat"},
                    {"id": "m2", "model": "deepseek-reasoner"},
                ],
            },
            {
                "id": "p2",
                "name": "Claude",
                "protocol": "anthropic",
                "base_url": "https://api.anthropic.com",
                "api_key": "sk-ant-secret",
                "models": [{"id": "m3", "model": "claude-sonnet-5"}],
            },
        ],
        existing=[],
    )
    save_model_settings(data_dir, providers, {"provider_id": "p1", "model_id": "m2"})
    saved = json.loads(model_settings_path(data_dir).read_text(encoding="utf-8"))
    assert saved["version"] == 2
    assert saved["active"] == {"provider_id": "p1", "model_id": "m2"}
    loaded = load_model_settings(data_dir)
    p1 = next(item for item in loaded["providers"] if item.id == "p1")
    assert [model.model for model in p1.models] == ["deepseek-chat", "deepseek-reasoner"]

    # 省略 api_key：沿用旧 Key；显式 clear_api_key：清空；可删除/新增模型型号。
    updated = normalize_providers(
        [
            {
                "id": "p1",
                "name": "DeepSeek 改名",
                "protocol": "openai",
                "base_url": "https://api.deepseek.com/v1",
                "models": [
                    {"id": "m1", "model": "deepseek-chat"},
                    {"id": "m4", "model": "deepseek-v4-pro"},
                ],
            },
            {
                "id": "p2",
                "name": "Claude",
                "protocol": "anthropic",
                "base_url": "https://api.anthropic.com",
                "clear_api_key": True,
                "models": [{"id": "m3", "model": "claude-sonnet-5"}],
            },
        ],
        existing=loaded["providers"],
    )
    assert updated[0].api_key == "sk-secret"
    assert updated[0].name == "DeepSeek 改名"
    assert [model.model for model in updated[0].models] == ["deepseek-chat", "deepseek-v4-pro"]
    assert updated[1].api_key == ""


def test_provider_validation_rejects_bad_shapes() -> None:
    def expect_error(payload: dict, match: str) -> None:
        with pytest.raises(ProfileValidationError, match=match):
            normalize_providers([payload], existing=[])

    expect_error(
        {"protocol": "grpc", "base_url": "https://x", "models": [{"model": "m"}]}, "protocol"
    )
    expect_error(
        {"protocol": "openai", "base_url": "api.example.com/v1", "models": [{"model": "m"}]},
        "base_url",
    )
    expect_error(
        {"protocol": "openai", "base_url": "https://x", "models": [{"model": "  "}]}, "model"
    )
    expect_error({"protocol": "openai", "base_url": "https://x", "models": []}, "至少添加一个")
    expect_error(
        {
            "protocol": "openai",
            "base_url": "https://x",
            "models": [{"id": "a", "model": "dup"}, {"id": "b", "model": "dup"}],
        },
        "重复",
    )
    expect_error(
        {
            "protocol": "openai",
            "base_url": "https://x",
            "models": [{"id": "a", "model": "m1"}, {"id": "a", "model": "m2"}],
        },
        "id 重复",
    )


def test_resolve_provider_prefers_active_provider_model_then_env(data_dir: Path) -> None:
    conf = Settings(llm_api_key="env-key", llm_base_url="https://env.example/v1", llm_model="env-m")
    env_provider = resolve_provider(data_dir, conf)
    assert isinstance(env_provider, OpenAICompatProvider)
    assert env_provider.api_key == "env-key"

    providers = normalize_providers(
        [
            {
                "id": "p-claude",
                "name": "My Claude",
                "protocol": "anthropic",
                "base_url": "https://api.anthropic.com",
                "api_key": "sk-ant",
                "models": [
                    {"id": "m-sonnet", "model": "claude-sonnet-5"},
                    {"id": "m-opus", "model": "claude-opus-4-8"},
                ],
            }
        ],
        existing=[],
    )
    save_model_settings(data_dir, providers, {"provider_id": "p-claude", "model_id": "m-opus"})
    active = resolve_provider(data_dir, conf)
    assert isinstance(active, AnthropicCompatProvider)
    assert active.model_id == "claude-opus-4-8"
    assert active.api_key == "sk-ant"

    # 选择环境变量默认（active=null）时回退 env；env 也没有则返回 None。
    save_model_settings(data_dir, providers, None)
    fallback = resolve_provider(data_dir, conf)
    assert isinstance(fallback, OpenAICompatProvider)
    assert fallback.model_id == "env-m"
    assert resolve_provider(data_dir, Settings(llm_api_key="")) is None


def test_settings_api_masks_keys_and_manages_provider_models(
    client: TestClient, data_dir: Path
) -> None:
    assert client.get("/settings/models").json()["providers"] == []

    res = client.put(
        "/settings/models",
        json={
            "providers": [
                {
                    "id": "p1",
                    "name": "DeepSeek",
                    "protocol": "openai",
                    "base_url": "http://127.0.0.1:8000/v1",
                    "api_key": "sk-super-secret",
                    "models": [
                        {"id": "m1", "model": "deepseek-chat"},
                        {"id": "m2", "model": "deepseek-reasoner"},
                    ],
                },
                {
                    "id": "p2",
                    "name": "Claude",
                    "protocol": "anthropic",
                    "base_url": "https://api.anthropic.com",
                    "api_key": "sk-ant-secret",
                    "models": [{"id": "m3", "model": "claude-sonnet-5"}],
                },
            ],
            "active": {"provider_id": "p1", "model_id": "m2"},
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["active"] == {"provider_id": "p1", "model_id": "m2"}
    assert body["active_source"] == "profile"
    assert [item["id"] for item in body["providers"]] == ["p1", "p2"]
    p1 = body["providers"][0]
    assert p1["api_key_set"] is True
    assert [model["model"] for model in p1["models"]] == ["deepseek-chat", "deepseek-reasoner"]
    assert [model["active"] for model in p1["models"]] == [False, True]
    assert "sk-super-secret" not in res.text
    assert "sk-ant-secret" not in res.text
    assert client.get("/settings/models").json()["providers"] == body["providers"]

    # 再保存但不再输入 key、保留一个模型、去掉另一个模型：已存 key 保留、响应不泄露。
    res2 = client.put(
        "/settings/models",
        json={
            "providers": [
                {
                    "id": "p1",
                    "name": "DeepSeek",
                    "protocol": "openai",
                    "base_url": "http://127.0.0.1:8000/v1",
                    "models": [{"id": "m1", "model": "deepseek-chat"}],
                }
            ],
            "active": {"provider_id": "p1", "model_id": "m1"},
        },
    )
    assert res2.status_code == 200
    stored = load_model_settings(data_dir)["providers"]
    assert [item.id for item in stored] == ["p1"]
    assert stored[0].api_key == "sk-super-secret"
    assert [model.model for model in stored[0].models] == ["deepseek-chat"]

    bad = client.put(
        "/settings/models",
        json={
            "providers": [
                {
                    "protocol": "openai",
                    "base_url": "not-a-url",
                    "models": [{"model": "m"}],
                }
            ]
        },
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "bad_request"

    bad_models = client.put(
        "/settings/models",
        json={"providers": [{"protocol": "openai", "base_url": "https://x", "models": []}]},
    )
    assert bad_models.status_code == 400

    bad_active = client.put(
        "/settings/models",
        json={
            "providers": [
                {
                    "id": "p1",
                    "name": "DeepSeek",
                    "protocol": "openai",
                    "base_url": "http://127.0.0.1:8000/v1",
                    "models": [{"id": "m1", "model": "deepseek-chat"}],
                }
            ],
            "active": {"provider_id": "p1", "model_id": "missing"},
        },
    )
    assert bad_active.status_code == 400


def test_settings_test_connection_uses_saved_provider_key_and_reports_failures(
    client: TestClient, data_dir: Path, monkeypatch
) -> None:
    client.put(
        "/settings/models",
        json={
            "providers": [
                {
                    "id": "p1",
                    "name": "DeepSeek",
                    "protocol": "openai",
                    "base_url": "http://127.0.0.1:8000/v1",
                    "api_key": "stored-key",
                    "models": [{"id": "m1", "model": "deepseek-chat"}],
                }
            ],
            "active": {"provider_id": "p1", "model_id": "m1"},
        },
    )
    seen: list[tuple[str, str]] = []

    class FakeProvider:
        model_id = "probe-model"

        def __init__(self, profile) -> None:
            self.api_key = profile.api_key
            seen.append((profile.model, profile.api_key))

        async def complete(self, system, messages, **kwargs):
            if self.api_key not in {"stored-key", "good"}:
                raise UpstreamError("上游返回 401：invalid api key", status=401)
            return "OK"

    monkeypatch.setattr(
        "codeinsight.api.settings.provider_from_profile", lambda profile: FakeProvider(profile)
    )

    ok = client.post(
        "/settings/models/test",
        json={
            "id": "p1",
            "protocol": "openai",
            "base_url": "http://127.0.0.1:8000/v1",
            "model": "deepseek-chat",
        },
    )
    assert ok.status_code == 200
    assert ok.json()["ok"] is True
    assert ok.json()["reply"] == "OK"
    assert seen[-1] == ("deepseek-chat", "stored-key")

    failed = client.post(
        "/settings/models/test",
        json={
            "protocol": "openai",
            "base_url": "https://api.example.com/v1",
            "model": "m",
            "api_key": "bad",
        },
    )
    assert failed.status_code == 200
    assert failed.json()["ok"] is False
    assert "401" in failed.json()["error"]


def test_settings_discover_models_for_openai_and_anthropic(
    client: TestClient, data_dir: Path, monkeypatch
) -> None:
    client.put(
        "/settings/models",
        json={
            "providers": [
                {
                    "id": "p1",
                    "name": "DeepSeek",
                    "protocol": "openai",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "stored-key",
                    "models": [{"id": "m1", "model": "deepseek-chat"}],
                }
            ],
            "active": {"provider_id": "p1", "model_id": "m1"},
        },
    )
    calls: list[dict[str, Any]] = []

    async def fake_request(method: str, url: str, **kwargs) -> httpx.Response:
        calls.append({"method": method, "url": url, "headers": kwargs.get("headers") or {}})
        request = httpx.Request(method, url)
        if "bad.example" in url:
            return httpx.Response(401, request=request, text="invalid api key")
        if "anthropic" in url:
            return httpx.Response(
                200,
                request=request,
                json={
                    "data": [
                        {"id": "claude-sonnet-5", "type": "model"},
                        {"id": "claude-opus-4-8"},
                    ]
                },
            )
        return httpx.Response(
            200,
            request=request,
            json={
                "data": [
                    {"id": "deepseek-flash"},
                    {"id": "deepseek-v4-pro"},
                    {"id": "deepseek-flash"},
                ]
            },
        )

    monkeypatch.setattr("codeinsight.api.settings.request_with_retry", fake_request)

    res = client.post(
        "/settings/models/discover",
        json={
            "id": "p1",
            "protocol": "openai",
            "base_url": "https://api.deepseek.com/v1",
        },
    )
    assert res.status_code == 200
    assert res.json()["ok"] is True
    assert res.json()["models"] == ["deepseek-flash", "deepseek-v4-pro"]
    assert res.json()["count"] == 2
    assert calls[-1]["url"] == "https://api.deepseek.com/v1/models"
    assert calls[-1]["headers"]["Authorization"] == "Bearer stored-key"

    anthropic_res = client.post(
        "/settings/models/discover",
        json={
            "protocol": "anthropic",
            "base_url": "https://api.anthropic.com",
            "api_key": "sk-ant",
        },
    )
    assert anthropic_res.status_code == 200
    assert anthropic_res.json()["models"] == ["claude-sonnet-5", "claude-opus-4-8"]
    assert calls[-1]["url"] == "https://api.anthropic.com/v1/models?limit=1000"
    assert calls[-1]["headers"]["x-api-key"] == "sk-ant"
    assert calls[-1]["headers"]["anthropic-version"] == "2023-06-01"

    failed = client.post(
        "/settings/models/discover",
        json={"protocol": "openai", "base_url": "https://bad.example/v1", "api_key": "k"},
    )
    assert failed.status_code == 200
    assert failed.json()["ok"] is False
    assert "401" in failed.json()["error"]

    invalid = client.post(
        "/settings/models/discover",
        json={"protocol": "openai", "base_url": "not-a-url"},
    )
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "bad_request"


def test_provider_from_saved_empty_key_allows_local_probe() -> None:
    profile = profile_from_fields(
        protocol="openai",
        base_url="http://127.0.0.1:11434/v1",
        model="qwen",
        api_key="",
    )
    provider = provider_from_profile(profile)
    assert provider.enabled is True
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.allow_empty_key is True


def test_error_payload_surfaces_upstream_status_and_guidance() -> None:
    from codeinsight.agent.runtime import _error_payload
    from codeinsight.llm.openai_compat import LLMNotConfigured
    from codeinsight.llm.transport import UpstreamCircuitOpen, UpstreamError

    balance = _error_payload(
        UpstreamError('上游返回 402：{"error":{"message":"Insufficient Balance"}}', status=402)
    )
    assert balance["title"] == "模型服务余额不足"
    assert "402" in balance["hint"] and "模型设置" in balance["hint"]

    auth = _error_payload(UpstreamError("上游返回 401：invalid api key", status=401))
    assert auth["title"] == "模型密钥无效或未授权"
    assert "模型设置" in auth["hint"]

    rate = _error_payload(UpstreamError("上游返回 429：rate limit", status=429))
    assert rate["title"] == "模型服务限流或额度受限"

    missing = _error_payload(UpstreamError("上游返回 404：model not found", status=404))
    assert missing["title"] == "模型型号不存在或不可用"

    generic = _error_payload(UpstreamError("上游返回 500：boom", status=500))
    assert generic["title"] == "模型服务返回错误"
    assert "500" in generic["hint"]

    circuit = _error_payload(UpstreamCircuitOpen("冷却中"))
    assert circuit["title"] == "模型服务暂时不可用"
    assert "模型设置" in circuit["hint"]

    not_configured = _error_payload(LLMNotConfigured("没有 key"))
    assert "模型设置" in not_configured["hint"]


def test_openai_stream_retries_with_reasoning_placeholder_for_thinking_mode(monkeypatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        bodies.append(payload)
        assistant = next(m for m in payload["messages"] if m["role"] == "assistant")
        if "reasoning_content" not in assistant:
            return httpx.Response(
                400,
                request=request,
                json={
                    "error": {
                        "message": "The `reasoning_content` in the thinking mode must be passed back to the API."
                    }
                },
            )
        sse = (
            b'data: {"choices":[{"delta":{"reasoning_content":"thinking"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            b"data: [DONE]\n\n"
        )
        return httpx.Response(
            200,
            request=request,
            headers={"content-type": "text/event-stream"},
            content=sse,
        )

    client = _mock_client(handler)
    monkeypatch.setattr(transport, "get_http_client", lambda: client)
    provider = OpenAICompatProvider(
        base_url="https://api.deepseek.com/v1", api_key="k", model="deepseek-flash"
    )
    messages = [
        {"role": "user", "content": "问题"},
        {
            "role": "assistant",
            "content": "读取当前代码目标。",
            "tool_calls": [
                {
                    "id": "reading-1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "reading-1", "content": "README"},
    ]

    async def run():
        return [chunk async for chunk in provider.stream_with_tools("s", messages, [])]

    chunks = asyncio.run(run())
    assert len(bodies) == 2
    first_assistant = next(m for m in bodies[0]["messages"] if m["role"] == "assistant")
    assert "reasoning_content" not in first_assistant
    second_assistant = next(m for m in bodies[1]["messages"] if m["role"] == "assistant")
    assert second_assistant["reasoning_content"] == ""
    assert "".join(chunk.text for chunk in chunks) == "OK"
    assert "".join(chunk.reasoning_content for chunk in chunks) == "thinking"

    # 同一 provider 后续调用（合成 tool 消息仍无 reasoning）应主动补齐，不再触发 400。
    async def run_again():
        return [chunk async for chunk in provider.stream_with_tools("s", messages, [])]

    again = asyncio.run(run_again())
    asyncio.run(client.aclose())
    assert len(bodies) == 3
    third_assistant = next(m for m in bodies[2]["messages"] if m["role"] == "assistant")
    assert third_assistant["reasoning_content"] == ""
    assert "".join(chunk.text for chunk in again) == "OK"


def test_assistant_message_keeps_reasoning_only_when_present() -> None:
    from codeinsight.agent.runtime import _assistant_message
    from codeinsight.llm.provider import ToolCall

    calls = [ToolCall(id="c1", name="read_file", arguments={"path": "a.py"})]
    with_reasoning = _assistant_message("先看", calls, "思考内容")
    assert with_reasoning["reasoning_content"] == "思考内容"
    without_reasoning = _assistant_message("先看", calls)
    assert "reasoning_content" not in without_reasoning


def test_openai_stream_retries_when_reasoning_consumes_output_budget(monkeypatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        bodies.append(payload)
        if len(bodies) == 1:
            sse = (
                b'data: {"choices":[{"delta":{"reasoning_content":"long thinking"}}]}\n\n'
                b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n'
                b"data: [DONE]\n\n"
            )
        else:
            sse = (
                b'data: {"choices":[{"delta":{"reasoning_content":"short"}}]}\n\n'
                b'data: {"choices":[{"delta":{"content":"final answer"}}]}\n\n'
                b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                b"data: [DONE]\n\n"
            )
        return httpx.Response(
            200,
            request=request,
            headers={"content-type": "text/event-stream"},
            content=sse,
        )

    client = _mock_client(handler)
    monkeypatch.setattr(transport, "get_http_client", lambda: client)
    provider = OpenAICompatProvider(
        base_url="https://api.deepseek.com/v1", api_key="k", model="deepseek-flash"
    )

    async def run():
        try:
            return [
                chunk
                async for chunk in provider.stream_with_tools(
                    "s", [{"role": "user", "content": "q"}], [], max_tokens=2000
                )
            ]
        finally:
            await client.aclose()

    chunks = asyncio.run(run())
    assert [body["max_tokens"] for body in bodies] == [2000, 100000]
    assert "".join(chunk.text for chunk in chunks) == "final answer"
    assert "".join(chunk.reasoning_content for chunk in chunks) == "short"
    assert chunks[-1].finish_reason == "stop"


def test_openai_stream_retries_with_upstream_max_tokens_limit(monkeypatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        bodies.append(payload)
        if payload.get("max_tokens", 0) > 16384:
            return httpx.Response(
                400,
                request=request,
                json={
                    "error": {
                        "message": "max_tokens is too large: 100000. This model supports at most 16384 completion tokens, so the maximum value for this parameter is 16384."
                    }
                },
            )
        sse = (
            b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            b"data: [DONE]\n\n"
        )
        return httpx.Response(
            200,
            request=request,
            headers={"content-type": "text/event-stream"},
            content=sse,
        )

    client = _mock_client(handler)
    monkeypatch.setattr(transport, "get_http_client", lambda: client)
    provider = OpenAICompatProvider(base_url="https://api.example.com/v1", api_key="k", model="m")

    async def run():
        try:
            return [
                chunk
                async for chunk in provider.stream_with_tools(
                    "s", [{"role": "user", "content": "q"}], [], max_tokens=100000
                )
            ]
        finally:
            await client.aclose()

    chunks = asyncio.run(run())
    assert [body["max_tokens"] for body in bodies] == [100000, 16384]
    assert provider._max_tokens_limit == 16384
    assert "".join(chunk.text for chunk in chunks) == "OK"


def test_anthropic_complete_retries_with_upstream_max_tokens_limit(monkeypatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        bodies.append(payload)
        if payload.get("max_tokens", 0) > 64000:
            return httpx.Response(
                400,
                request=request,
                json={
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "message": "max_tokens: 100000 > 64000, which is the maximum allowed number of output tokens for claude-sonnet-5",
                    },
                },
            )
        return httpx.Response(
            200, request=request, json={"content": [{"type": "text", "text": "OK"}]}
        )

    client = _mock_client(handler)
    monkeypatch.setattr(transport, "get_http_client", lambda: client)
    provider = AnthropicCompatProvider(
        base_url="https://api.anthropic.com", api_key="sk-ant", model="claude-sonnet-5"
    )

    async def run():
        try:
            return await provider.complete(
                "s", [{"role": "user", "content": "q"}], max_tokens=100000
            )
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "OK"
    assert [body["max_tokens"] for body in bodies] == [100000, 64000]


def test_default_output_budget_is_100000() -> None:
    from codeinsight.agent.runtime import RuntimeConfig
    from codeinsight.config import Settings
    from codeinsight.llm.provider import DEFAULT_MAX_TOKENS

    assert DEFAULT_MAX_TOKENS == 100000
    assert RuntimeConfig().max_tokens == 100000
    assert Settings().llm_max_tokens == 100000
