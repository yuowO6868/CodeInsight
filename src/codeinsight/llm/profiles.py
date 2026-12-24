"""模型配置档案：本地持久化的“供应商 → 多个模型型号”配置与解析。

存储位置是 `<data_dir>/models.json`（与索引库同目录，仍是本机文件，不落库）。
一个供应商（protocol + base_url + api_key）下可以有多个模型型号；当前生效项
精确到 `{provider_id, model_id}`。

API Key 只写入本地文件，**读接口永远不回传明文**，只回 `api_key_set`；
更新时省略 key（None）或留空表示沿用原值，显式 `clear_api_key` 才清空。

兼容旧版 v1（扁平 profiles）：读取时把同协议、同地址、同 Key 的旧配置合并成
一个供应商下的多个模型；下一次保存自动写成 v2。

解析顺序：
1. 当前激活的供应商+模型；
2. 回退到环境变量（`CI_LLM_*`）的旧路径；
3. 都没有则返回 None（调用方决定是否降级）。
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from codeinsight.config import Settings
from codeinsight.llm.anthropic_compat import AnthropicCompatProvider
from codeinsight.llm.openai_compat import OpenAICompatProvider

FILE_NAME = "models.json"
VALID_PROTOCOLS = ("openai", "anthropic")
DEFAULT_TIMEOUT_S = 120.0


class ProfileValidationError(ValueError):
    """提交的模型配置不合法，路由层转成 bad_request。"""


@dataclass(frozen=True)
class ProviderModel:
    id: str
    name: str
    model: str
    active: bool = False

    def public(self, *, active: bool | None = None) -> dict[str, Any]:
        is_active = self.active if active is None else active
        return {"id": self.id, "name": self.name, "model": self.model, "active": is_active}


@dataclass(frozen=True)
class ModelProvider:
    id: str
    name: str
    protocol: str
    base_url: str
    api_key: str = ""
    timeout_s: float = DEFAULT_TIMEOUT_S
    models: tuple[ProviderModel, ...] = ()

    def public(self, active: Mapping[str, str] | None = None) -> dict[str, Any]:
        active_model_id = (
            active.get("model_id") if active and active.get("provider_id") == self.id else None
        )
        return {
            "id": self.id,
            "name": self.name,
            "protocol": self.protocol,
            "base_url": self.base_url,
            "api_key_set": bool(self.api_key),
            "timeout_s": self.timeout_s,
            "models": [item.public(active=item.id == active_model_id) for item in self.models],
        }


@dataclass(frozen=True)
class ModelProfile:
    """解析后的单个可调用模型档案（运行时只认这个）。"""

    id: str
    name: str
    protocol: str
    base_url: str
    model: str
    api_key: str = ""
    timeout_s: float = DEFAULT_TIMEOUT_S

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "protocol": self.protocol,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_set": bool(self.api_key),
            "timeout_s": self.timeout_s,
        }


def model_settings_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / FILE_NAME


def _clean_str(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _clean_timeout(value: Any, fallback: float = DEFAULT_TIMEOUT_S) -> float:
    try:
        number = float(value) if value not in (None, "") else fallback
    except (TypeError, ValueError):
        number = fallback
    if number <= 0:
        number = fallback
    return max(1.0, min(600.0, number))


def _clean_base_url(protocol: str, value: Any) -> str:
    url = _clean_str(value).rstrip("/")
    if not url:
        raise ProfileValidationError("base_url 不能为空（例如 https://api.deepseek.com/v1）")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ProfileValidationError("base_url 必须以 http:// 或 https:// 开头")
    return url


def _clean_protocol(value: Any) -> str:
    protocol = _clean_str(value).lower()
    if protocol not in VALID_PROTOCOLS:
        raise ProfileValidationError("protocol 只能是 openai 或 anthropic")
    return protocol


def _clean_model(value: Any) -> str:
    model = _clean_str(value)
    if not model:
        raise ProfileValidationError("model 不能为空（填写服务商提供的模型名）")
    return model


def _default_provider_name(base_url: str, models: Sequence[ProviderModel]) -> str:
    if models:
        return models[0].model
    host = urlparse(base_url).netloc
    return host or "未命名供应商"


def _model_from_saved(raw: Any) -> ProviderModel | None:
    if isinstance(raw, str):
        model = _clean_str(raw)
        return ProviderModel(id=uuid.uuid4().hex[:10], name=model, model=model) if model else None
    if not isinstance(raw, Mapping):
        return None
    model = _clean_str(raw.get("model"))
    if not model:
        return None
    ident = _clean_str(raw.get("id")) or uuid.uuid4().hex[:10]
    name = _clean_str(raw.get("name")) or model
    return ProviderModel(id=ident, name=name, model=model)


def _provider_from_saved(raw: Mapping[str, Any]) -> ModelProvider | None:
    try:
        protocol = _clean_protocol(raw.get("protocol"))
        base_url = _clean_base_url(protocol, raw.get("base_url"))
    except ProfileValidationError:
        return None
    models: list[ProviderModel] = []
    seen_ids: set[str] = set()
    seen_models: set[str] = set()
    for item in raw.get("models") or []:
        parsed = _model_from_saved(item)
        if parsed is None or parsed.id in seen_ids or parsed.model in seen_models:
            continue
        seen_ids.add(parsed.id)
        seen_models.add(parsed.model)
        models.append(parsed)
    if not models:
        return None
    ident = _clean_str(raw.get("id")) or uuid.uuid4().hex[:10]
    name = _clean_str(raw.get("name")) or _default_provider_name(base_url, models)
    return ModelProvider(
        id=ident,
        name=name,
        protocol=protocol,
        base_url=base_url,
        api_key=_clean_str(raw.get("api_key")),
        timeout_s=_clean_timeout(raw.get("timeout_s")),
        models=tuple(models),
    )


def _migrate_v1(payload: Mapping[str, Any]) -> dict[str, Any]:
    """旧版扁平 profiles → v2 供应商 + 多模型。"""
    providers: list[ModelProvider] = []
    by_key: dict[tuple[str, str, str], int] = {}
    active: dict[str, str] | None = None
    active_profile_id = _clean_str(payload.get("active_id")) or None
    for item in payload.get("profiles") or []:
        if not isinstance(item, Mapping):
            continue
        try:
            protocol = _clean_protocol(item.get("protocol"))
            base_url = _clean_base_url(protocol, item.get("base_url"))
            model_name = _clean_model(item.get("model"))
        except ProfileValidationError:
            continue
        api_key = _clean_str(item.get("api_key"))
        profile_id = _clean_str(item.get("id")) or uuid.uuid4().hex[:10]
        merge_key = (protocol, base_url, api_key)
        model = ProviderModel(
            id=f"{profile_id}-m", name=_clean_str(item.get("name")) or model_name, model=model_name
        )
        if merge_key in by_key:
            existing = providers[by_key[merge_key]]
            if all(old.model != model.model for old in existing.models):
                providers[by_key[merge_key]] = ModelProvider(
                    **{**existing.__dict__, "models": (*existing.models, model)}
                )
        else:
            provider = ModelProvider(
                id=profile_id,
                name=_clean_str(item.get("name")) or model_name,
                protocol=protocol,
                base_url=base_url,
                api_key=api_key,
                timeout_s=_clean_timeout(item.get("timeout_s")),
                models=(model,),
            )
            by_key[merge_key] = len(providers)
            providers.append(provider)
        if active_profile_id == profile_id:
            provider = next(p for p in providers if any(m.id == model.id for m in p.models))
            active = {"provider_id": provider.id, "model_id": model.id}
    return {"active": active, "providers": providers}


def load_model_settings(data_dir: str | Path) -> dict[str, Any]:
    """读本地模型配置；文件缺失或损坏时返回空配置，不阻断服务。"""
    path = model_settings_path(data_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"active": None, "reply": None, "providers": []}
    if not isinstance(payload, Mapping):
        return {"active": None, "reply": None, "providers": []}
    if "providers" not in payload:
        migrated = _migrate_v1(payload)
        migrated.setdefault("reply", None)
        return migrated

    providers: list[ModelProvider] = []
    seen_ids: set[str] = set()
    for item in payload.get("providers") or []:
        if not isinstance(item, Mapping):
            continue
        provider = _provider_from_saved(item)
        if provider is None or provider.id in seen_ids:
            continue
        seen_ids.add(provider.id)
        providers.append(provider)

    raw_active = payload.get("active")
    active: dict[str, str] | None = None
    if isinstance(raw_active, Mapping):
        provider_id = _clean_str(raw_active.get("provider_id"))
        model_id = _clean_str(raw_active.get("model_id"))
        provider = next((p for p in providers if p.id == provider_id), None)
        if provider is not None and any(m.id == model_id for m in provider.models):
            active = {"provider_id": provider_id, "model_id": model_id}
    reply: dict[str, str] | None = None
    raw_reply = payload.get("reply")
    if isinstance(raw_reply, Mapping):
        provider_id = _clean_str(raw_reply.get("provider_id"))
        model_id = _clean_str(raw_reply.get("model_id"))
        provider = next((p for p in providers if p.id == provider_id), None)
        if provider is not None and any(m.id == model_id for m in provider.models):
            reply = {"provider_id": provider_id, "model_id": model_id}
    return {"active": active, "reply": reply, "providers": providers}


def save_model_settings(
    data_dir: str | Path,
    providers: Sequence[ModelProvider],
    active: Mapping[str, str] | None,
    reply: Mapping[str, str] | None = None,
) -> None:
    path = model_settings_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 2,
        "active": (
            {"provider_id": active["provider_id"], "model_id": active["model_id"]}
            if active
            else None
        ),
        "reply": (
            {"provider_id": reply["provider_id"], "model_id": reply["model_id"]}
            if reply
            else None
        ),
        "providers": [
            {
                "id": provider.id,
                "name": provider.name,
                "protocol": provider.protocol,
                "base_url": provider.base_url,
                "api_key": provider.api_key,
                "timeout_s": provider.timeout_s,
                "models": [
                    {"id": item.id, "name": item.name, "model": item.model}
                    for item in provider.models
                ],
            }
            for provider in providers
        ],
    }
    # 先写同目录临时文件再原子替换，避免半截 JSON 让配置整份不可读。
    fd, temp_name = tempfile.mkstemp(prefix="models-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def normalize_providers(
    incoming: Sequence[Mapping[str, Any]], existing: Sequence[ModelProvider]
) -> list[ModelProvider]:
    """校验并补齐提交的供应商/模型；保留未重新输入的 API Key。"""
    existing_by_id = {provider.id: provider for provider in existing}
    normalized: list[ModelProvider] = []
    seen_provider_ids: set[str] = set()
    errors: list[str] = []
    for p_index, item in enumerate(incoming):
        label = f"第 {p_index + 1} 个供应商"
        try:
            ident = _clean_str(item.get("id"))
            previous = existing_by_id.get(ident) if ident else None
            if not ident:
                ident = uuid.uuid4().hex[:10]
            if ident in seen_provider_ids:
                raise ProfileValidationError(f"供应商 id 重复：{ident}")
            protocol = _clean_protocol(item.get("protocol"))
            base_url = _clean_base_url(protocol, item.get("base_url"))
            timeout_s = _clean_timeout(
                item.get("timeout_s"),
                previous.timeout_s if previous else DEFAULT_TIMEOUT_S,
            )
            if item.get("clear_api_key"):
                api_key = ""
            else:
                submitted = _clean_str(item.get("api_key"))
                api_key = submitted if submitted else (previous.api_key if previous else "")
            models: list[ProviderModel] = []
            seen_model_ids: set[str] = set()
            seen_models: set[str] = set()
            for m_index, raw_model in enumerate(item.get("models") or []):
                if not isinstance(raw_model, Mapping):
                    raise ProfileValidationError(f"第 {m_index + 1} 个模型格式不正确")
                model_name = _clean_model(raw_model.get("model"))
                model_id = _clean_str(raw_model.get("id")) or uuid.uuid4().hex[:10]
                if model_id in seen_model_ids:
                    raise ProfileValidationError(f"模型 id 重复：{model_id}")
                if model_name in seen_models:
                    raise ProfileValidationError(f"模型型号重复：{model_name}")
                seen_model_ids.add(model_id)
                seen_models.add(model_name)
                models.append(
                    ProviderModel(
                        id=model_id,
                        name=_clean_str(raw_model.get("name")) or model_name,
                        model=model_name,
                    )
                )
            if not models:
                raise ProfileValidationError("至少添加一个模型型号")
            name = _clean_str(item.get("name")) or _default_provider_name(base_url, models)
        except ProfileValidationError as exc:
            errors.append(f"{label}：{exc}")
            continue
        seen_provider_ids.add(ident)
        normalized.append(
            ModelProvider(
                id=ident,
                name=name,
                protocol=protocol,
                base_url=base_url,
                api_key=api_key,
                timeout_s=timeout_s,
                models=tuple(models),
            )
        )
    if errors:
        raise ProfileValidationError("；".join(errors))
    return normalized


def profile_from_fields(
    *,
    protocol: str,
    base_url: str,
    model: str,
    api_key: str = "",
    timeout_s: float = DEFAULT_TIMEOUT_S,
    name: str = "",
    ident: str = "probe",
) -> ModelProfile:
    """校验临时（未保存）配置，用于“测试连接 / 拉取模型列表”。"""
    protocol = _clean_protocol(protocol)
    return ModelProfile(
        id=ident or "probe",
        name=name or model or "probe",
        protocol=protocol,
        base_url=_clean_base_url(protocol, base_url),
        model=_clean_model(model),
        api_key=_clean_str(api_key),
        timeout_s=_clean_timeout(timeout_s),
    )


def active_model(
    providers: Sequence[ModelProvider], active: Mapping[str, str] | None
) -> tuple[ModelProvider, ProviderModel] | None:
    if not active:
        return None
    provider_id = active.get("provider_id")
    model_id = active.get("model_id")
    provider = next((item for item in providers if item.id == provider_id), None)
    if provider is None:
        return None
    model = next((item for item in provider.models if item.id == model_id), None)
    if model is None:
        return None
    return provider, model


def profile_from_model(provider: ModelProvider, model: ProviderModel) -> ModelProfile:
    return ModelProfile(
        id=f"{provider.id}:{model.id}",
        name=provider.name,
        protocol=provider.protocol,
        base_url=provider.base_url,
        model=model.model,
        api_key=provider.api_key,
        timeout_s=provider.timeout_s,
    )


def active_profile(data_dir: str | Path) -> ModelProfile | None:
    stored = load_model_settings(data_dir)
    picked = active_model(stored["providers"], stored["active"])
    if picked is None:
        return None
    return profile_from_model(*picked)


def reply_profile(data_dir: str | Path) -> ModelProfile | None:
    """可选的独立主对话模型；未配置时返回 None（跟随当前主模型）。"""
    stored = load_model_settings(data_dir)
    picked = active_model(stored["providers"], stored.get("reply"))
    if picked is None:
        return None
    return profile_from_model(*picked)


def provider_from_profile(profile: ModelProfile, *, default_timeout_s: float = DEFAULT_TIMEOUT_S):
    timeout_s = profile.timeout_s or default_timeout_s
    # 本地自托管端点（Ollama / vLLM / LM Studio）经常不校验 Key，
    # 所以空 Key 时放行请求，由上游自己决定是否 401。
    allow_empty_key = not bool(profile.api_key)
    if profile.protocol == "anthropic":
        return AnthropicCompatProvider(
            base_url=profile.base_url,
            api_key=profile.api_key,
            model=profile.model,
            timeout_s=timeout_s,
            allow_empty_key=allow_empty_key,
        )
    return OpenAICompatProvider(
        base_url=profile.base_url,
        api_key=profile.api_key,
        model=profile.model,
        timeout_s=timeout_s,
        allow_empty_key=allow_empty_key,
    )


def env_profile(conf: Settings) -> ModelProfile | None:
    if not conf.llm_api_key:
        return None
    kind = (conf.llm_provider or "").strip().lower()
    protocol = "anthropic" if kind in {"anthropic", "claude"} else "openai"
    return ModelProfile(
        id="env",
        name="环境变量默认",
        protocol=protocol,
        base_url=conf.llm_base_url,
        model=conf.llm_model,
        api_key=conf.llm_api_key,
        timeout_s=conf.llm_timeout_s,
    )


def resolve_provider(data_dir: str | Path, conf: Settings):
    """按“激活的供应商+模型 → 环境变量”的顺序选出 provider；没有可用配置时返回 None。"""
    stored = load_model_settings(data_dir)
    picked = active_model(stored["providers"], stored["active"])
    if picked is not None:
        profile = profile_from_model(*picked)
        return provider_from_profile(profile, default_timeout_s=conf.llm_timeout_s)
    fallback = env_profile(conf)
    if fallback is not None:
        return provider_from_profile(fallback, default_timeout_s=conf.llm_timeout_s)
    return None


def resolve_reply_provider(data_dir: str | Path, conf: Settings):
    """可选的独立回复模型 provider；未单独配置时返回 None，由调用方跟随主模型。"""
    profile = reply_profile(data_dir)
    if profile is None:
        return None
    return provider_from_profile(profile, default_timeout_s=conf.llm_timeout_s)


def settings_snapshot(data_dir: str | Path, conf: Settings) -> dict[str, Any]:
    """GET /settings/models 的响应体（不含任何明文 Key）。"""
    stored = load_model_settings(data_dir)
    active = stored["active"]
    picked = active_model(stored["providers"], active)
    fallback = env_profile(conf)
    reply_picked = active_model(stored["providers"], stored.get("reply"))
    return {
        "providers": [provider.public(active) for provider in stored["providers"]],
        "active": active,
        "reply": stored.get("reply"),
        "reply_source": "profile" if reply_picked is not None else "follow",
        "active_source": "profile" if picked is not None else ("env" if fallback else "none"),
        "env_fallback": {
            "available": bool(conf.llm_api_key),
            "protocol": "anthropic"
            if (conf.llm_provider or "").strip().lower() in {"anthropic", "claude"}
            else "openai",
            "base_url": conf.llm_base_url,
            "model": conf.llm_model,
        },
    }


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "FILE_NAME",
    "ModelProfile",
    "ModelProvider",
    "ProfileValidationError",
    "ProviderModel",
    "VALID_PROTOCOLS",
    "active_model",
    "active_profile",
    "env_profile",
    "load_model_settings",
    "model_settings_path",
    "normalize_providers",
    "profile_from_fields",
    "profile_from_model",
    "provider_from_profile",
    "resolve_provider",
    "save_model_settings",
    "settings_snapshot",
]
