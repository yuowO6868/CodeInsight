"""DeepSeek 官方 Search / Fetch 客户端与本地配置（独立于主模型 Provider）。"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from codeinsight.config import Settings
from codeinsight.config import settings as default_settings
from codeinsight.llm.transport import (
    UpstreamCircuitOpen,
    UpstreamError,
    request_with_retry,
)

FILE_NAME = "web.json"
DEFAULT_BASE_URL = "https://api.deepseek.com/v1"


class WebSearchError(RuntimeError):
    """联网搜索/抓取失败；code 供工具和 API 给出可解释的提示。"""

    def __init__(self, message: str, *, code: str = "web_failed", status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class WebConfig:
    enabled: bool = True
    api_key: str = ""
    reuse_deepseek_key: bool = True
    base_url: str = DEFAULT_BASE_URL
    timeout_s: float = 60.0

    def public(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "reuse_deepseek_key": self.reuse_deepseek_key,
            "base_url": self.base_url,
            "timeout_s": self.timeout_s,
            "api_key_set": bool(self.api_key),
            "key_source": snapshot.get("source", "missing"),
            "available": bool(snapshot.get("key")),
        }


def config_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / FILE_NAME


def _clean_timeout(value: Any, fallback: float | None = None) -> float:
    try:
        number = float(value) if value not in (None, "") else float(fallback or 60.0)
    except (TypeError, ValueError):
        number = float(fallback or 60.0)
    if number <= 0:
        number = float(fallback or 60.0)
    return max(1.0, min(300.0, number))


def _clean_base_url(value: Any, fallback: str = DEFAULT_BASE_URL) -> str:
    url = str(value or "").strip().rstrip("/") or fallback
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("base_url 必须以 http:// 或 https:// 开头")
    return url


def load_web_config(data_dir: str | Path, conf: Settings | None = None) -> WebConfig:
    settings = conf or default_settings
    path = config_path(data_dir)
    raw: dict[str, Any] = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            raw = data
    except (OSError, ValueError):
        raw = {}
    return WebConfig(
        enabled=bool(raw.get("enabled", settings.web_search_enabled)),
        api_key=str(raw.get("api_key") or settings.web_search_api_key or "").strip(),
        reuse_deepseek_key=bool(raw.get("reuse_deepseek_key", True)),
        base_url=_clean_base_url(
            raw.get("base_url") or settings.web_search_base_url or DEFAULT_BASE_URL
        ),
        timeout_s=_clean_timeout(raw.get("timeout_s"), settings.web_search_timeout_s),
    )


def save_web_config(data_dir: str | Path, config: WebConfig) -> None:
    path = config_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(config)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False, prefix=".web-", suffix=".json"
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        temp = Path(handle.name)
    os.replace(temp, path)


def _deepseek_model_key(data_dir: str | Path) -> str:
    """从本地 models.json 或环境变量找可复用的官方 DeepSeek 密钥。"""
    try:
        from codeinsight.llm.profiles import load_model_settings

        stored = load_model_settings(data_dir)
        active = stored.get("active") or {}
        providers = list(stored.get("providers") or [])
        active_provider = next(
            (p for p in providers if p.id == active.get("provider_id")), None
        )
        ordered = ([active_provider] if active_provider is not None else []) + [
            p for p in providers if p is not active_provider
        ]
        for provider in ordered:
            host = urlsplit(str(provider.base_url or "")).hostname or ""
            if provider.api_key and (host == "api.deepseek.com" or host.endswith(".deepseek.com")):
                return str(provider.api_key)
    except Exception:  # noqa: BLE001 —— models.json 不可读时继续尝试环境变量
        pass
    host = (urlsplit(default_settings.llm_base_url).hostname or "").lower()
    if default_settings.llm_api_key and (
        host == "api.deepseek.com" or host.endswith(".deepseek.com")
    ):
        return default_settings.llm_api_key
    return ""


def resolve_web_key(data_dir: str | Path, config: WebConfig) -> tuple[str, str]:
    """返回 (api_key, source)；source: dedicated|model|env|missing。"""
    if config.api_key:
        return config.api_key, "dedicated"
    if config.reuse_deepseek_key:
        key = _deepseek_model_key(data_dir)
        if key:
            return key, "model"
    env_key = str(os.environ.get("CI_WEB_SEARCH_API_KEY") or "").strip()
    if env_key:
        return env_key, "env"
    return "", "missing"


def public_web_settings(data_dir: str | Path, conf: Settings | None = None) -> dict[str, Any]:
    config = load_web_config(data_dir, conf)
    key, source = resolve_web_key(data_dir, config)
    return config.public({"key": key, "source": source})


def _validate_url(value: Any) -> str:
    url = str(value or "").strip()
    if not url or len(url) > 8192:
        raise WebSearchError("网页 URL 长度必须在 1 到 8192 个字符之间。", code="bad_request")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise WebSearchError("只支持带主机名的 http/https 网页地址。", code="bad_request")
    if parsed.username or parsed.password:
        raise WebSearchError("网页地址不能包含用户名或密码。", code="bad_request")
    return url


def _error_from_response(response: Any) -> WebSearchError:
    return _error_for_status(int(response.status_code), (response.text or "")[:300])


def _error_for_status(status: int, detail: str = "") -> WebSearchError:
    mapping = {
        400: ("请求参数不合法，请调整搜索词或网页地址。", "bad_request"),
        401: ("联网服务 API Key 无效，请在模型设置中检查 DeepSeek 搜索密钥。", "web_auth"),
        402: ("联网服务账户余额不足，请充值或更换可用的 DeepSeek API Key。", "web_balance"),
        403: ("目标网页被联网服务的安全策略拒绝读取。", "web_policy"),
        404: ("联网服务无法读取这个网页的可用正文。", "web_not_found"),
        408: ("联网服务读取超时，请稍后重试。", "web_timeout"),
        413: ("请求内容过大。", "web_too_large"),
        429: ("联网服务请求过于频繁，请稍后重试。", "web_rate_limit"),
        500: ("联网服务暂时不可用，请稍后重试。", "web_upstream"),
        504: ("联网服务下游超时，请稍后重试。", "web_timeout"),
    }
    message, code = mapping.get(status, (f"联网服务返回 {status}：{detail}", "web_failed"))
    return WebSearchError(message, code=code, status=status)


class DeepSeekWebService:
    """用 DeepSeek 官方 Search / Fetch API 执行联网；不接触主模型 Provider。"""

    def __init__(self, *, api_key: str, base_url: str, timeout_s: float = 60.0) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout_s = _clean_timeout(timeout_s)

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.api_key:
            raise WebSearchError(
                "联网服务未配置：请在设置中填写 DeepSeek 搜索 API Key，或复用已配置的 DeepSeek 密钥。",
                code="web_not_configured",
            )
        try:
            response = await request_with_retry(
                "POST",
                f"{self.base_url}{path}",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self.timeout_s,
            )
        except UpstreamError as exc:
            if exc.status is not None:
                raise _error_for_status(exc.status, str(exc)[:300]) from exc
            raise WebSearchError(
                "无法连接联网服务或请求超时，请检查网络后重试。", code="web_connect"
            ) from exc
        except UpstreamCircuitOpen as exc:
            raise WebSearchError(
                "联网服务暂时不可用（连续失败后冷却中），请稍后再试。", code="web_upstream"
            ) from exc
        except httpx.TimeoutException as exc:
            raise WebSearchError("联网服务请求超时，请稍后重试。", code="web_timeout") from exc
        except httpx.HTTPError as exc:
            raise WebSearchError(
                "无法连接联网服务，请检查网络或代理设置后重试。", code="web_connect"
            ) from exc
        if response.status_code >= 400:
            raise _error_from_response(response)
        try:
            data = response.json()
        except ValueError as exc:
            raise WebSearchError("联网服务返回了无法解析的响应。", code="web_bad_response") from exc
        if not isinstance(data, dict):
            raise WebSearchError("联网服务返回格式无法识别。", code="web_bad_response")
        return data

    async def search(
        self,
        query: str,
        *,
        count: int = 5,
        ori_question: str | None = None,
        need_content: bool = False,
    ) -> list[dict[str, Any]]:
        query = str(query or "").strip()
        if not query or len(query) > 128:
            raise WebSearchError("搜索词长度必须在 1 到 128 个字符之间。", code="bad_request")
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 50:
            raise WebSearchError("count 必须是 1 到 50 的整数。", code="bad_request")
        payload: dict[str, Any] = {"query": query, "count": count, "need_content": bool(need_content)}
        if ori_question:
            payload["ori_question"] = str(ori_question).strip()[:128]
        data = await self._post("/tools/search", payload)
        raw_results = data.get("results")
        if not isinstance(raw_results, list):
            raise WebSearchError("联网搜索响应缺少 results 数组。", code="web_bad_response")
        results: list[dict[str, Any]] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not _valid_http_url(url):
                continue
            results.append(
                {
                    "title": str(item.get("title") or url)[:300],
                    "url": url,
                    "snippet": str(item.get("snippet") or "")[:2000],
                    "summary": str(item.get("summary") or "")[:4000],
                    "content": str(item.get("content") or "")[:200_000] if need_content else "",
                    "site_name": str(item.get("site_name") or ""),
                    "site_icon": str(item.get("site_icon") or ""),
                    "date": str(item.get("date") or "") or None,
                    "authority": item.get("authority") if isinstance(item.get("authority"), int) else None,
                    "rerank_score": item.get("rerank_score")
                    if isinstance(item.get("rerank_score"), (int, float))
                    else None,
                }
            )
        return results

    async def fetch(self, url: str) -> dict[str, Any]:
        clean = _validate_url(url)
        data = await self._post("/tools/fetch", {"url": clean})
        title = str(data.get("title") or "")
        content = data.get("content")
        if not isinstance(content, str) or not content.strip():
            raise WebSearchError("联网服务没有返回可读正文。", code="web_empty")
        return {"url": clean, "title": title[:300], "content": content[:500_000]}


def _valid_http_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


def build_web_service(data_dir: str | Path, conf: Settings | None = None) -> DeepSeekWebService:
    settings = conf or default_settings
    config = load_web_config(data_dir, settings)
    key, _ = resolve_web_key(data_dir, config)
    return DeepSeekWebService(api_key=key, base_url=config.base_url, timeout_s=config.timeout_s)
