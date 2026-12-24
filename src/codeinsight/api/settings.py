"""模型设置端点：供应商 + 多模型型号的读取、保存、连通性测试与远程模型列表。

约定：
- 一个供应商（协议/地址/密钥）下可配置多个模型型号；当前生效项是
  `{provider_id, model_id}`；
- 响应里的配置**永远不含明文 API Key**，只有 `api_key_set`；
- 保存时省略 `api_key` 或传空串沿用已存 Key，传 `clear_api_key=true` 才清空；
- “测试连接/拉取模型列表”可以测未保存的表单，也可以按 `id` 复用已存 Key。
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

import httpx
from fastapi import APIRouter
from pydantic import BaseModel, Field

from codeinsight.api.errors import bad_request
from codeinsight.config import settings
from codeinsight.llm.openai_compat import LLMNotConfigured
from codeinsight.llm.profiles import (
    DEFAULT_TIMEOUT_S,
    ProfileValidationError,
    load_model_settings,
    normalize_providers,
    profile_from_fields,
    provider_from_profile,
    save_model_settings,
    settings_snapshot,
)
from codeinsight.llm.transport import (
    UpstreamCircuitOpen,
    UpstreamError,
    request_with_retry,
)
from codeinsight.web.deepseek import (
    DeepSeekWebService,
    WebConfig,
    WebSearchError,
    _clean_base_url,
    _clean_timeout,
    load_web_config,
    public_web_settings,
    resolve_web_key,
    save_web_config,
)

router = APIRouter(prefix="/settings", tags=["settings"])

_PROBE_TIMEOUT_CAP_S = 30.0
_DISCOVER_TIMEOUT_CAP_S = 20.0
_ANTHROPIC_VERSION = "2023-06-01"


class ProviderModelIn(BaseModel):
    id: str | None = None
    name: str = ""
    model: str = ""


class ProviderIn(BaseModel):
    id: str | None = None
    name: str = ""
    protocol: str = "openai"
    base_url: str = ""
    api_key: str | None = None
    clear_api_key: bool = False
    timeout_s: float | None = None
    models: list[ProviderModelIn] = Field(default_factory=list)


class ActiveModelIn(BaseModel):
    provider_id: str = ""
    model_id: str = ""


class ModelsSettingsIn(BaseModel):
    providers: list[ProviderIn] = Field(default_factory=list)
    active: ActiveModelIn | None = None
    reply: ActiveModelIn | None = None


class ModelTestIn(BaseModel):
    id: str | None = None
    protocol: str = "openai"
    base_url: str = ""
    model: str = ""
    api_key: str | None = None
    timeout_s: float | None = None


class ModelDiscoverIn(BaseModel):
    id: str | None = None
    protocol: str = "openai"
    base_url: str = ""
    api_key: str | None = None
    timeout_s: float | None = None


def _probe_error(exc: Exception) -> str:
    if isinstance(exc, LLMNotConfigured):
        return str(exc)
    if isinstance(exc, httpx.TimeoutException):
        return "连接超时：请检查 base_url 是否可达，或服务商响应是否过慢"
    if isinstance(exc, httpx.ConnectError):
        return "无法连接：请检查 base_url、网络或代理设置"
    if isinstance(exc, (UpstreamError, UpstreamCircuitOpen)):
        return str(exc)[:400]
    text = str(exc).strip() or type(exc).__name__
    return text[:400]


def _stored_provider_key(ident: str | None) -> str:
    if not ident:
        return ""
    stored = load_model_settings(settings.data_dir)["providers"]
    matched = next((item for item in stored if item.id == ident), None)
    return matched.api_key if matched is not None else ""


@router.get("/models")
def get_model_settings() -> dict:
    return settings_snapshot(settings.data_dir, settings)


@router.put("/models")
def put_model_settings(body: ModelsSettingsIn) -> dict:
    existing = load_model_settings(settings.data_dir)["providers"]
    try:
        providers = normalize_providers(
            [item.model_dump() for item in body.providers],
            existing=existing,
        )
    except ProfileValidationError as exc:
        raise bad_request(
            str(exc),
            hint="检查协议类型、base_url（需 http/https）、模型名，并确保每个供应商至少有一个模型",
        ) from None
    active: dict[str, str] | None = None
    if body.active is not None:
        provider_id = (body.active.provider_id or "").strip()
        model_id = (body.active.model_id or "").strip()
        provider = next((item for item in providers if item.id == provider_id), None)
        if provider is None or not any(item.id == model_id for item in provider.models):
            raise bad_request(
                f"active 指向不存在的供应商或模型：{provider_id}/{model_id}",
                hint="先保存供应商与模型，或清空当前使用项以回退环境变量",
            )
        active = {"provider_id": provider_id, "model_id": model_id}
    reply: dict[str, str] | None = None
    if body.reply is not None:
        provider_id = (body.reply.provider_id or "").strip()
        model_id = (body.reply.model_id or "").strip()
        provider = next((item for item in providers if item.id == provider_id), None)
        if provider is None or not any(item.id == model_id for item in provider.models):
            raise bad_request(
                f"reply 指向不存在的供应商或模型：{provider_id}/{model_id}",
                hint="主对话模型需选择已保存的模型，或留空跟随项目认知模型",
            )
        reply = {"provider_id": provider_id, "model_id": model_id}
    save_model_settings(settings.data_dir, providers, active, reply)
    return settings_snapshot(settings.data_dir, settings)


@router.post("/models/test")
async def test_model_settings(body: ModelTestIn) -> dict:
    api_key = (body.api_key or "").strip()
    ident = (body.id or "").strip() or None
    if not api_key and ident:
        api_key = _stored_provider_key(ident)
    try:
        profile = profile_from_fields(
            protocol=body.protocol,
            base_url=body.base_url,
            model=body.model,
            api_key=api_key,
            timeout_s=body.timeout_s or DEFAULT_TIMEOUT_S,
            ident=ident or "probe",
        )
    except ProfileValidationError as exc:
        raise bad_request(str(exc), hint="检查协议类型、base_url 与模型名") from None

    profile = replace(profile, timeout_s=min(profile.timeout_s, _PROBE_TIMEOUT_CAP_S))
    provider = provider_from_profile(profile)
    started = time.monotonic()
    try:
        reply = await provider.complete(
            "You are a connectivity probe. Reply with the single word OK.",
            [{"role": "user", "content": "Reply with the single word: OK"}],
            max_tokens=settings.llm_max_tokens,
            temperature=0.0,
        )
    except Exception as exc:  # noqa: BLE001 - 测试端点要把各类上游失败变成可读结果
        return {
            "ok": False,
            "error": _probe_error(exc),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
    return {
        "ok": True,
        "reply": (reply or "").strip()[:200],
        "model_id": provider.model_id,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def _models_url(protocol: str, base_url: str) -> str:
    base = base_url.rstrip("/")
    if protocol == "anthropic":
        if base.endswith("/messages"):
            base = base[: -len("/messages")]
        if base.endswith("/models"):
            return base
        if base.endswith("/v1"):
            return f"{base}/models?limit=1000"
        return f"{base}/v1/models?limit=1000"
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    if base.endswith("/models"):
        return base
    return f"{base}/models"


def _models_headers(protocol: str, api_key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if protocol == "anthropic":
        headers["anthropic-version"] = _ANTHROPIC_VERSION
        if api_key:
            headers["x-api-key"] = api_key
    elif api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _parse_remote_models(payload: Any) -> list[str]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("data")
        if not isinstance(items, list):
            items = payload.get("models")
        if not isinstance(items, list):
            raise UpstreamError("上游模型列表响应缺少 data 数组")
    else:
        raise UpstreamError("上游模型列表响应格式无法识别")
    models: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            ident = item.strip()
        elif isinstance(item, dict):
            ident = str(item.get("id") or item.get("name") or item.get("model") or "").strip()
        else:
            continue
        if ident and ident not in seen:
            seen.add(ident)
            models.append(ident)
    return models


@router.post("/models/discover")
async def discover_model_settings(body: ModelDiscoverIn) -> dict:
    """从供应商的模型列表接口拉取可用模型型号（不新增任何配置）。"""
    api_key = (body.api_key or "").strip()
    ident = (body.id or "").strip() or None
    if not api_key and ident:
        api_key = _stored_provider_key(ident)
    try:
        profile = profile_from_fields(
            protocol=body.protocol,
            base_url=body.base_url,
            model="__models_discovery__",
            api_key=api_key,
            timeout_s=min(body.timeout_s or 15.0, _DISCOVER_TIMEOUT_CAP_S),
            ident=ident or "discover",
        )
    except ProfileValidationError as exc:
        raise bad_request(str(exc), hint="检查协议类型与 base_url") from None

    url = _models_url(profile.protocol, profile.base_url)
    started = time.monotonic()
    try:
        response = await request_with_retry(
            "GET",
            url,
            headers=_models_headers(profile.protocol, profile.api_key),
            timeout=profile.timeout_s,
        )
        if response.status_code >= 400:
            raise UpstreamError(
                f"上游返回 {response.status_code}：{response.text[:300]}",
                status=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError(f"上游返回的不是 JSON：{exc}") from exc
        models = _parse_remote_models(payload)
    except Exception as exc:  # noqa: BLE001 - 发现失败要展示可读原因，不阻断表单
        return {
            "ok": False,
            "error": _probe_error(exc),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
    return {
        "ok": True,
        "models": models[:500],
        "count": len(models),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


# ── 联网服务（DeepSeek 官方 Search / Fetch API）───────────────────


class WebSettingsIn(BaseModel):
    enabled: bool | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    reuse_deepseek_key: bool | None = None
    base_url: str | None = None
    timeout_s: float | None = None


class WebTestIn(BaseModel):
    api_key: str | None = None
    reuse_deepseek_key: bool | None = None
    base_url: str | None = None
    timeout_s: float | None = None


def _saved_web_key() -> str:
    """只读取 web.json 自己保存的 Key，避免把环境变量密钥回落写进文件。"""
    import json

    from codeinsight.web.deepseek import config_path

    try:
        raw = json.loads(config_path(settings.data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(raw.get("api_key") or "").strip() if isinstance(raw, dict) else ""


@router.get("/web")
def get_web_settings() -> dict:
    return public_web_settings(settings.data_dir, settings)


@router.put("/web")
def put_web_settings(body: WebSettingsIn) -> dict:
    from pathlib import Path

    current = load_web_config(settings.data_dir, settings)
    try:
        base_url = _clean_base_url(
            body.base_url if body.base_url is not None else current.base_url,
            current.base_url,
        )
    except ValueError as exc:
        raise bad_request(str(exc), hint="检查联网服务 base_url（需 http/https）") from None
    if body.clear_api_key:
        api_key = ""
    elif body.api_key is not None and body.api_key.strip():
        api_key = body.api_key.strip()
    else:
        api_key = _saved_web_key()
    config = WebConfig(
        enabled=current.enabled if body.enabled is None else bool(body.enabled),
        api_key=api_key,
        reuse_deepseek_key=(
            current.reuse_deepseek_key
            if body.reuse_deepseek_key is None
            else bool(body.reuse_deepseek_key)
        ),
        base_url=base_url,
        timeout_s=_clean_timeout(
            body.timeout_s if body.timeout_s is not None else current.timeout_s,
            current.timeout_s,
        ),
    )
    save_web_config(Path(settings.data_dir), config)
    return public_web_settings(settings.data_dir, settings)


@router.post("/web/test")
async def test_web_settings(body: WebTestIn) -> dict:
    current = load_web_config(settings.data_dir, settings)
    try:
        base_url = _clean_base_url(
            body.base_url if body.base_url is not None else current.base_url, current.base_url
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "elapsed_ms": 0}
    api_key = ""
    if body.api_key is not None and body.api_key.strip():
        api_key = body.api_key.strip()
        source = "dedicated"
    else:
        reuse = (
            current.reuse_deepseek_key
            if body.reuse_deepseek_key is None
            else bool(body.reuse_deepseek_key)
        )
        probe_config = WebConfig(
            enabled=True,
            api_key=_saved_web_key(),
            reuse_deepseek_key=reuse,
            base_url=base_url,
            timeout_s=_clean_timeout(body.timeout_s, current.timeout_s),
        )
        api_key, source = resolve_web_key(settings.data_dir, probe_config)
    if not api_key:
        return {
            "ok": False,
            "code": "web_not_configured",
            "error": "未找到可用的 DeepSeek 搜索 API Key：请填写独立 Key 或复用已配置的 DeepSeek 密钥。",
            "elapsed_ms": 0,
        }
    service = DeepSeekWebService(
        api_key=api_key,
        base_url=base_url,
        timeout_s=_clean_timeout(body.timeout_s, current.timeout_s),
    )
    started = time.monotonic()
    try:
        results = await service.search("DeepSeek", count=1)
    except WebSearchError as exc:
        return {
            "ok": False,
            "code": exc.code,
            "error": str(exc),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001 —— 测试端点返回可读失败
        return {
            "ok": False,
            "code": "web_failed",
            "error": _probe_error(exc),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
    return {
        "ok": True,
        "source": source,
        "results": len(results),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }
