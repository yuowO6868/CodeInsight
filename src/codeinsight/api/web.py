"""联网网页打开与收藏 API：复用 DeepSeek Fetch 与 web_page 缓存。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from codeinsight.api.errors import ApiFailure, bad_request
from codeinsight.api.kb import hub_for, open_knowledge_conn
from codeinsight.cognitive.knowledge import store
from codeinsight.cognitive.knowledge.store import plain_snippet
from codeinsight.config import settings
from codeinsight.web.deepseek import (
    WebSearchError,
    build_web_service,
    load_web_config,
)

router = APIRouter(tags=["web"])


class WebPageIn(BaseModel):
    url: str = Field(min_length=1, max_length=8192)
    title: str = ""
    snippet: str = ""


class WebSaveIn(BaseModel):
    url: str | None = None
    page_id: int | None = None
    title: str | None = None
    project_id: int | None = None
    summary: str | None = None


def _valid_url(url: str) -> str:
    url = url.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise bad_request("网页地址需以 http:// 或 https:// 开头。")
    return url


def _service_or_error() -> tuple[Any, str | None, str | None]:
    """返回 (service, error_text, error_code)。"""
    config = load_web_config(settings.data_dir, settings)
    if not config.enabled:
        return None, "联网服务已在设置中关闭；可以打开原链接查看，或到设置中开启联网服务。", "web_disabled"
    service = build_web_service(settings.data_dir, settings)
    if not service.available:
        return (
            None,
            "联网服务未配置：请在设置中填写 DeepSeek 搜索 API Key，或复用已配置的 DeepSeek 密钥。",
            "web_not_configured",
        )
    return service, None, None


@router.post("/web/page")
async def open_web_page(body: WebPageIn) -> dict[str, Any]:
    """在右侧工作区打开网页：优先缓存，未缓存时用联网服务抓取正文。"""
    url = _valid_url(body.url)
    conn = open_knowledge_conn()
    try:
        page = store.get_web_page(conn, url=url)
        if page is not None and str(page.get("content") or "").strip():
            return {"page": page, "fetched": False, "error": None, "code": None}
        service, error, code = _service_or_error()
        if service is None:
            fallback = {
                "id": page.get("id") if page else None,
                "url": url,
                "title": body.title or url,
                "content": "",
                "summary": body.snippet or "",
                "site_name": "",
                "published_at": None,
                "metadata": {},
                "fetched_at": page.get("fetched_at") if page else None,
            }
            return {"page": fallback, "fetched": False, "error": error, "code": code}
        try:
            fetched = await service.fetch(url)
        except WebSearchError as exc:
            fallback = {
                "id": page.get("id") if page else None,
                "url": url,
                "title": body.title or url,
                "content": "",
                "summary": body.snippet or "",
                "site_name": "",
                "published_at": None,
                "metadata": {},
                "fetched_at": page.get("fetched_at") if page else None,
            }
            return {"page": fallback, "fetched": False, "error": str(exc), "code": exc.code}
        except Exception:  # noqa: BLE001 —— 页面打开失败返回可读降级
            fallback = {
                "id": None,
                "url": url,
                "title": body.title or url,
                "content": "",
                "summary": body.snippet or "",
                "site_name": "",
                "published_at": None,
                "metadata": {},
                "fetched_at": None,
            }
            return {
                "page": fallback,
                "fetched": False,
                "error": "网页正文抓取失败，可点击原始链接在浏览器中打开。",
                "code": "web_failed",
            }
        title = str(fetched.get("title") or body.title or url)[:300]
        content = str(fetched.get("content") or "")
        page = store.save_web_page(
            conn,
            url=url,
            title=title,
            content=content,
            summary=body.snippet or plain_snippet(content, 240),
            site_name="",
            metadata={"source": "fetch"},
        )
        return {"page": page, "fetched": True, "error": None, "code": None}
    finally:
        conn.close()


@router.get("/web/page")
def get_web_page(page_id: int | None = None, url: str | None = None) -> dict[str, Any]:
    if page_id is None and not url:
        raise bad_request("需要 page_id 或 url。")
    conn = open_knowledge_conn()
    try:
        page = store.get_web_page(conn, url=url, page_id=page_id)
        if page is None:
            raise ApiFailure(
                status_code=404,
                code="not_found",
                title="网页缓存不存在",
                hint="可重新打开该网页链接以抓取正文。",
            )
        return {"page": page}
    finally:
        conn.close()


@router.post("/web/save")
async def save_web_reference(body: WebSaveIn) -> dict[str, Any]:
    """把网页收藏为知识库参考资料；实际获取到正文才建立正文检索索引。"""
    url = _valid_url(body.url) if body.url else None
    if url is None and body.page_id is None:
        raise bad_request("需要网页 url 或缓存 page_id。")
    conn = open_knowledge_conn()
    try:
        if body.project_id is not None:
            row = conn.execute("SELECT 1 FROM project WHERE id = ?", (body.project_id,)).fetchone()
            if row is None:
                raise ApiFailure(status_code=404, code="not_found", title="项目不存在")
        page = store.get_web_page(conn, url=url, page_id=body.page_id)
        fetch_error: str | None = None
        fetched_now = False
        if (page is None or not str(page.get("content") or "").strip()) and url:
            service, error, _code = _service_or_error()
            if service is not None:
                try:
                    fetched = await service.fetch(url)
                    page = store.save_web_page(
                        conn,
                        url=url,
                        title=str(fetched.get("title") or (page or {}).get("title") or url)[:300],
                        content=str(fetched.get("content") or ""),
                        summary=plain_snippet(str(fetched.get("content") or ""), 240),
                        site_name=str((page or {}).get("site_name") or ""),
                        metadata={"source": "fetch"},
                    )
                    fetched_now = True
                except WebSearchError as exc:
                    fetch_error = str(exc)
                except Exception:  # noqa: BLE001
                    fetch_error = "网页正文抓取失败。"
            else:
                fetch_error = error
        if page is None and url is None:
            raise ApiFailure(
                status_code=404,
                code="not_found",
                title="网页缓存不存在",
                hint="请先打开该网页，再收藏到知识库。",
            )
        target_url = url or str((page or {}).get("url") or "")
        title = (
            (body.title or "").strip()
            or str((page or {}).get("title") or "").strip()
            or target_url
        )[:240]
        content = str((page or {}).get("content") or "").strip()
        summary = (
            (body.summary or "").strip()
            or str((page or {}).get("summary") or "").strip()
            or plain_snippet(content, 240)
        )
        metadata = {
            "site_name": (page or {}).get("site_name", ""),
            "fetched_at": (page or {}).get("fetched_at"),
            "has_content": bool(content),
        }
        if fetch_error and not content:
            metadata["fetch_error"] = fetch_error
        hub = hub_for(conn)
        saved = hub.add_reference(
            title=title,
            body=content,
            source_type="web",
            source_url=target_url,
            summary=summary,
            project_id=body.project_id,
            metadata=metadata,
            sources=[
                {
                    "title": title,
                    "url": target_url,
                    "retrieved_at": (page or {}).get("fetched_at") or "",
                }
            ],
        )
        topic = hub.get_topic(saved["public_id"])
        return {
            "topic": topic,
            "has_content": bool(content),
            "fetched": fetched_now,
            "error": fetch_error if not content else None,
        }
    finally:
        conn.close()
