"""Agent 使用的统一知识库工具：发现资料、按需读正文、保存专题与网页收藏。

默认只返回标题、摘要、章节与阅读入口；正文必须由模型再次调用读取工具，
这样普通问答不会被预置教材内容占据上下文（与项目代码 citations 分通道）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from codeinsight.agent.tool import ToolContext, ToolResult
from codeinsight.cognitive.knowledge import store
from codeinsight.cognitive.knowledge.service import KnowledgeHub

_KIND_LABELS = {"textbook": "教材", "topic": "项目专题", "reference": "参考资料"}


class SearchKnowledgeTool:
    name = "search_knowledge"
    description = (
        "在统一知识库（基础教材、项目专题、参考资料）中检索相关资料，"
        "返回标题、摘要、章节、阅读入口、topic_id 与相关性线索，不返回完整正文。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "知识主题、术语或问题，如 手眼标定 或 SQL 是什么"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10},
            "scope": {
                "type": "string",
                "enum": ["all", "project", "global"],
                "description": "可选范围：all=全局+当前项目（默认），project=仅当前项目资料，global=仅全局资料",
            },
        },
        "required": ["query"],
    }
    mutating = False

    def __init__(self, hub: KnowledgeHub, *, max_bytes: int = 12_000) -> None:
        self.hub = hub
        self.max_bytes = max(0, max_bytes)

    async def run(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        query = arguments.get("query")
        limit = arguments.get("limit", 5)
        scope = arguments.get("scope", "all")
        if not isinstance(query, str) or not query.strip():
            return ToolResult("请提供需要查询的知识主题或问题。", error="bad_request")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
            return ToolResult("limit 必须为 1 到 10 的整数。", error="bad_request")
        if scope not in {"all", "project", "global"}:
            return ToolResult("scope 只能是 all、project 或 global。", error="bad_request")
        try:
            result = self.hub.search(
                query.strip(),
                limit=limit,
                project_id=ctx.project_id,
                mode="discover",
                scope=str(scope),
            )
        except Exception:  # noqa: BLE001 —— 检索失败可解释降级
            return ToolResult(
                "知识库检索暂时不可用；仍可直接用通用知识回答或说明这次没有查到资料。",
                error="knowledge_search_failed",
            )
        items = result.get("items") or []
        if not items:
            return ToolResult(
                "知识库里没有匹配的资料；可以直接用通用知识解释，或联网检索后继续。",
                data={"items": [], "total": 0, "version": result.get("version", "")},
            )
        lines = ["知识库候选（发现阶段；需要正文时再调用 read_knowledge_topic）："]
        public_items = []
        for hit in items:
            target = hit.get("target") or {}
            label = _KIND_LABELS.get(str(hit.get("kind") or "textbook"), "资料")
            relevance = hit.get("relevance") or {}
            signals = []
            if relevance.get("title"):
                signals.append("标题")
            if relevance.get("keyword"):
                signals.append("关键词")
            if relevance.get("semantic") is not None:
                signals.append(f"语义 {relevance.get('semantic')}")
            matched = "、".join(signals or relevance.get("matched_by") or [])
            lines.append(
                f"- [{label}] {target.get('title') or ''}"
                + (f" — 章节：{target.get('section_title')}" if target.get("section_title") else "")
                + f"\n  阅读入口：{target.get('href') or ''}；topic_id={target.get('topic_id')}"
                + (f"；section_id={target.get('section_id')}" if target.get("section_id") else "")
                + f"；version={target.get('version') or ''}"
                + (f"；相关性：{matched}" if matched else "")
                + f"\n  摘要：{hit.get('summary') or hit.get('snippet') or ''}"
            )
            public_items.append(
                {
                    "topic_id": target.get("topic_id"),
                    "title": target.get("title"),
                    "section_id": target.get("section_id"),
                    "section_title": target.get("section_title"),
                    "version": target.get("version"),
                    "href": target.get("href"),
                    "kind": hit.get("kind"),
                    "source_type": hit.get("source_type"),
                    "source_url": hit.get("source_url"),
                    "summary": hit.get("summary") or hit.get("snippet") or "",
                    "relevance": relevance,
                }
            )
        content = "\n".join(lines)
        if len(content.encode("utf-8")) > self.max_bytes > 0:
            content = content.encode("utf-8")[: self.max_bytes].decode("utf-8", "ignore")
        return ToolResult(
            content,
            data={
                "items": public_items,
                "total": result.get("total", len(items)),
                "version": result.get("version", ""),
            },
        )


class ReadKnowledgeTopicTool:
    name = "read_knowledge_topic"
    description = (
        "按 topic_id / section_id 读取知识库（教材、项目专题或参考资料）的章节正文；"
        "不指定 section_id 时读取第一节。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "topic_id": {"type": "string", "description": "如 sql、topic-3、reference-2"},
            "section_id": {"type": "string", "description": "稳定章节 ID；缺省取第一节"},
            "version": {"type": "string", "description": "可选；提供时拒绝过期版本"},
        },
        "required": ["topic_id"],
    }
    mutating = False

    def __init__(self, hub: KnowledgeHub, *, max_bytes: int = 12_000) -> None:
        self.hub = hub
        self.max_bytes = max(0, max_bytes)

    async def run(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        topic_id = arguments.get("topic_id")
        section_id = arguments.get("section_id")
        version = arguments.get("version")
        if not isinstance(topic_id, str) or not topic_id.strip():
            return ToolResult("topic_id 必须为有效字符串。", error="bad_request")
        if section_id is not None and (not isinstance(section_id, str) or not section_id):
            return ToolResult("section_id 必须为有效字符串。", error="bad_request")
        if version is not None and not isinstance(version, str):
            return ToolResult("version 必须为有效字符串。", error="bad_request")
        topic_id = topic_id.strip()
        if section_id is None:
            meta = self.hub.read_item(topic_id, version=version, max_bytes=1)
            if meta.get("status") in {"not_found", "stale"}:
                message = (
                    "资料版本已更新，请重新检索后阅读。"
                    if meta.get("status") == "stale"
                    else "知识主题或章节不存在，请从知识库重新选择。"
                )
                return ToolResult(message, error=str(meta.get("status")))
            sections = meta.get("sections") or []
            if not sections:
                return ToolResult("知识主题没有可读章节，请从知识库重新选择。", error="not_found")
            section_id = sections[0]["id"]
        result = self.hub.read_item(
            topic_id, section_id=section_id, version=version, max_bytes=self.max_bytes
        )
        status = str(result.get("status") or "not_found")
        data = {
            "topic_id": result.get("topic_id", topic_id),
            "title": result.get("title", ""),
            "version": result.get("version", ""),
            "sections": result.get("sections", []),
            "kind": result.get("kind", ""),
            "knowledge_sources": result.get("knowledge_sources", []),
            "truncated": bool(result.get("truncated")),
        }
        if status == "stale":
            return ToolResult(
                "资料版本已更新，请重新检索或从知识库重新打开后再读取。", data=data, error="stale"
            )
        if status == "not_found":
            return ToolResult("知识主题或章节不存在，请从知识库重新选择。", data=data, error="not_found")
        if status != "ok":
            return ToolResult(
                "当前上下文预算无法容纳该章节正文，请缩小章节范围后重试。",
                data=data,
                truncated=True,
                error="knowledge_budget_exceeded",
            )
        return ToolResult(
            str(result.get("content") or ""),
            data=data,
            truncated=bool(result.get("truncated")),
        )


def _source_key(source: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(source.get("url") or "").strip().rstrip("/").lower(),
        str(source.get("path") or "").strip(),
        str(source.get("title") or "").strip().lower(),
    )


def _prepare_topic_sources(
    raw_sources: Any, observed: Mapping[str, Any] | None
) -> tuple[list[dict[str, Any]], int, int]:
    """校验模型列出的来源对应本回合实际查阅记录，并补入实际查阅过的来源。"""
    keys = (
        "title",
        "url",
        "author",
        "license",
        "version",
        "path",
        "kind",
        "topic_id",
        "retrieved_at",
    )
    raw_list: list[dict[str, Any]] = []
    if isinstance(raw_sources, list):
        for raw in raw_sources[:20]:
            if not isinstance(raw, Mapping):
                continue
            source = {
                key: str(raw.get(key) or "").strip()
                for key in keys
                if raw.get(key) not in (None, "")
            }
            if source.get("title") or source.get("url") or source.get("path"):
                raw_list.append(source)
    if observed is None:
        return raw_list, 0, 0
    web_sources = [w for w in observed.get("web") or [] if isinstance(w, Mapping)]
    knowledge_sources = [k for k in observed.get("knowledge") or [] if isinstance(k, Mapping)]
    citations = [c for c in observed.get("citations") or [] if isinstance(c, Mapping)]
    observed_urls: set[str] = {
        str(w.get("url") or "").strip().rstrip("/").lower() for w in web_sources if w.get("url")
    }
    observed_titles: set[str] = {
        str(w.get("title") or "").strip().lower() for w in web_sources if w.get("title")
    }
    knowledge_cards: list[dict[str, Any]] = []
    for item in knowledge_sources:
        target = item.get("target") if isinstance(item.get("target"), Mapping) else {}
        title = str(target.get("title") or "").strip()
        href = str(target.get("href") or "").strip()
        topic_id = str(target.get("topic_id") or "").strip()
        external_url = ""
        for source in item.get("sources") or []:
            if isinstance(source, Mapping) and source.get("url"):
                external_url = str(source.get("url") or "").strip()
                observed_urls.add(external_url.rstrip("/").lower())
                break
        if title:
            observed_titles.add(title.lower())
        if href:
            observed_urls.add(href.rstrip("/").lower())
        if title or href or topic_id:
            knowledge_cards.append(
                {
                    "title": f"知识资料：{title or topic_id or href}",
                    "url": external_url,
                    "kind": "knowledge",
                    "topic_id": topic_id,
                    "path": "",
                    "retrieved_at": "",
                }
            )
    observed_paths = {
        str(c.get("path") or "").strip() for c in citations if str(c.get("path") or "").strip()
    }
    accepted: list[dict[str, Any]] = []
    dropped = 0
    seen_keys: set[tuple[str, str, str]] = set()
    for source in raw_list:
        url = str(source.get("url") or "").strip()
        path = str(source.get("path") or "").strip()
        title = str(source.get("title") or "").strip()
        ok = False
        if url:
            ok = url.rstrip("/").lower() in observed_urls
        elif path:
            ok = path in observed_paths
        elif title:
            ok = title.lower() in observed_titles
        if not ok:
            dropped += 1
            continue
        key = _source_key(source)
        if key not in seen_keys:
            seen_keys.add(key)
            accepted.append(source)
    auto_added = 0

    def add_auto(source: dict[str, Any]) -> None:
        nonlocal auto_added
        key = _source_key(source)
        if key in seen_keys:
            return
        seen_keys.add(key)
        accepted.append(source)
        auto_added += 1

    for web in web_sources:
        url = str(web.get("url") or "").strip()
        if not url:
            continue
        add_auto(
            {
                "title": str(web.get("title") or url).strip()[:240],
                "url": url,
                "kind": "web",
            }
        )
    for card in knowledge_cards:
        if card.get("title"):
            add_auto(card)
    for path in sorted(observed_paths)[:6]:
        add_auto({"title": f"项目源码：{path}", "path": path, "kind": "code"})
    return accepted[:20], dropped, auto_added


class SaveKnowledgeTopicTool:
    name = "save_knowledge_topic"
    description = (
        "保存用户要求创建、整理或更新的项目知识专题，正文使用 Markdown，可用二级标题分节。"
        "更新已有专题传 topic_id：追加整篇内容用 append=true；"
        "修改指定章节用 section_id（可带 section_title 改标题），section_append=true 在该章节内追加，"
        "否则替换该章节；只传 section_title 可新增一节。"
        "sources 填写来源列表；返回 /learn/topic-N 阅读入口。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "专题标题（更新已有专题可省略）"},
            "summary": {"type": "string", "description": "一句话摘要（更新已有专题可省略）"},
            "body": {"type": "string", "description": "Markdown 正文；编辑指定章节时为该章节正文"},
            "topic_id": {"type": "string", "description": "可选：要更新的已有项目专题，如 topic-3"},
            "append": {"type": "boolean", "description": "是否追加到已有正文末尾，默认 false"},
            "section_id": {
                "type": "string",
                "description": "可选：要修改/追加的已有章节稳定 ID，如 sec-2 或 svd；配合 topic_id 使用",
            },
            "section_title": {
                "type": "string",
                "description": "可选：章节标题；编辑已有章节时可改标题，或与 section_id 一起新增章节",
            },
            "section_append": {
                "type": "boolean",
                "description": "是否在指定章节原文末尾追加（默认 false，替换该章节内容）",
            },
            "sources": {
                "type": "array",
                "description": "本回合实际参考的来源列表（网页/文档/项目路径等）",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "url": {"type": "string"},
                        "path": {"type": "string"},
                        "kind": {"type": "string"},
                    },
                },
            },
        },
        "required": ["body"],
    }
    mutating = True

    def __init__(self, hub: KnowledgeHub, *, max_bytes: int = 12_000) -> None:
        self.hub = hub
        self.max_bytes = max(0, max_bytes)

    async def run(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        raw_title = arguments.get("title")
        raw_summary = arguments.get("summary", "")
        body = arguments.get("body")
        if raw_title is not None and not isinstance(raw_title, str):
            return ToolResult("专题标题 title 必须为字符串。", error="bad_request")
        if not isinstance(body, str) or not body.strip():
            return ToolResult("专题正文 body 不能为空。", error="bad_request")
        if raw_summary is None:
            raw_summary = ""
        if not isinstance(raw_summary, str):
            return ToolResult("summary 必须为字符串。", error="bad_request")
        item_id: int | None = None
        existing = None
        topic_ref = arguments.get("topic_id")
        if topic_ref not in (None, ""):
            if not isinstance(topic_ref, str):
                return ToolResult("topic_id 必须为字符串，如 topic-3。", error="bad_request")
            existing = store.get_item_by_public_id(self.hub.conn, topic_ref.strip())
            if existing is None or existing["kind"] != "topic":
                return ToolResult(
                    "找不到这个项目专题；新建专题请不要传 topic_id。", error="topic_not_found"
                )
            item_id = int(existing["id"])
        title = (raw_title or "").strip()
        if not title:
            if existing is None:
                return ToolResult("新建专题需要提供标题 title。", error="bad_request")
            title = str(existing["title"])
        summary = raw_summary.strip() or (str(existing.get("summary") or "") if existing else "")
        append = bool(arguments.get("append", False))
        section_id = arguments.get("section_id")
        section_title = arguments.get("section_title")
        section_append = bool(arguments.get("section_append", False))
        if section_id is not None and not isinstance(section_id, str):
            return ToolResult("section_id 必须为字符串。", error="bad_request")
        if section_title is not None and not isinstance(section_title, str):
            return ToolResult("section_title 必须为字符串。", error="bad_request")
        if (section_id or section_title or section_append) and existing is None:
            return ToolResult(
                "修改或新增章节需要配合已有的 topic_id 使用。", error="bad_request"
            )
        if section_append and not section_id:
            return ToolResult("section_append 需要配合 section_id 使用。", error="bad_request")
        sources, dropped, auto_added = _prepare_topic_sources(
            arguments.get("sources"), getattr(ctx, "observed_sources", None)
        )
        try:
            saved = self.hub.save_topic(
                project_id=ctx.project_id,
                title=title[:240],
                summary=summary[:1000],
                body=body,
                item_id=item_id,
                append=append,
                section_id=section_id.strip() if isinstance(section_id, str) and section_id.strip() else None,
                section_title=section_title.strip()
                if isinstance(section_title, str) and section_title.strip()
                else None,
                section_append=section_append,
                sources=sources,
                metadata={"generated_by": "agent"},
            )
        except (ValueError, TypeError) as exc:
            return ToolResult(f"保存专题失败：{exc}", error="save_failed")
        sections = [
            {"id": s["section_id"], "title": s["title"], "href": f"/learn/{saved['public_id']}#{s['section_id']}"}
            for s in saved.get("sections", [])
        ]
        lines = [
            f"已保存项目专题《{saved['title']}》。",
            f"阅读入口：/learn/{saved['public_id']}",
            f"topic_id：{saved['public_id']}；version：{saved.get('version', '')}",
            "章节：" + ("、".join(f"{s['title']}({s['id']})" for s in sections) or "正文"),
        ]
        if dropped:
            lines.append(f"已忽略 {dropped} 条未在本回合实际查阅过的来源。")
        if auto_added:
            lines.append(f"已补充 {auto_added} 条本回合实际查阅过的来源。")
        lines.append(
            "请把 /learn/" + saved["public_id"] + " 链接告诉用户，便于在右侧阅读继续学习。"
        )
        return ToolResult(
            "\n".join(lines),
            data={
                "topic": {
                    "topic_id": saved["public_id"],
                    "title": saved["title"],
                    "summary": saved.get("summary", ""),
                    "version": saved.get("version", ""),
                    "href": f"/learn/{saved['public_id']}",
                    "sections": sections,
                },
                "sources": sources,
                "ignored_sources": dropped,
                "learning_entries": [
                    {
                        "topic_id": saved["public_id"],
                        "title": saved["title"],
                        "version": saved.get("version", ""),
                        "section_id": None,
                        "section_title": None,
                        "href": f"/learn/{saved['public_id']}",
                    }
                ],
            },
        )


class SaveWebReferenceTool:
    name = "save_web_reference"
    description = (
        "把一个已读取缓存的网页或已配置联网服务的网页收藏为知识库「参考资料」，"
        "保留标题、URL、正文与来源信息并建立检索索引。只收藏实际获取到正文的网页。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "http/https 网页地址"},
            "title": {"type": "string", "description": "可选：收藏标题"},
        },
        "required": ["url"],
    }
    mutating = True

    def __init__(
        self, hub: KnowledgeHub, *, max_bytes: int = 12_000, web_service: Any = None
    ) -> None:
        self.hub = hub
        self.max_bytes = max(0, max_bytes)
        self.web_service = web_service

    async def run(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        url = arguments.get("url")
        if not isinstance(url, str) or not url.strip():
            return ToolResult("请提供网页 URL。", error="bad_request")
        url = url.strip()
        page = None
        try:
            page = store.get_web_page(self.hub.conn, url=url)
        except Exception:  # noqa: BLE001
            page = None
        if page is None or not str(page.get("content") or "").strip():
            service = self.web_service
            if service is None or not getattr(service, "available", False):
                return ToolResult(
                    "这个网页还没有获取过正文，且联网服务未配置；请先配置联网服务并读取网页。",
                    error="web_not_configured",
                )
            try:
                fetched = await service.fetch(url)
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    f"读取网页正文失败：{getattr(exc, 'code', 'web_failed')}",
                    error=str(getattr(exc, "code", "web_failed")),
                )
            from codeinsight.cognitive.knowledge.store import plain_snippet, save_web_page

            page = save_web_page(
                self.hub.conn,
                url=fetched["url"],
                title=str(fetched.get("title") or fetched["url"]),
                content=str(fetched.get("content") or ""),
                summary=plain_snippet(str(fetched.get("content") or ""), 240),
                metadata={"source": "fetch"},
            )
        title = str(arguments.get("title") or page.get("title") or url).strip()[:240]
        content = str(page.get("content") or "").strip()
        if not content:
            return ToolResult("这个网页没有可保存的正文。", error="web_empty")
        record = self.hub.add_reference(
            title=title,
            body=content,
            source_type="web",
            source_url=url,
            summary=str(page.get("summary") or "")[:1000],
            project_id=ctx.project_id,
            metadata={"site_name": page.get("site_name", ""), "fetched_at": page.get("fetched_at")},
            sources=[{"title": title, "url": url, "retrieved_at": page.get("fetched_at") or ""}],
        )
        return ToolResult(
            f"已把网页《{title}》收藏为参考资料 {record['public_id']}，阅读入口：/learn/{record['public_id']}。",
            data={
                "reference": {
                    "topic_id": record["public_id"],
                    "title": title,
                    "version": record.get("version", ""),
                    "href": f"/learn/{record['public_id']}",
                    "source_url": url,
                }
            },
        )


def build_knowledge_tools(
    hub: KnowledgeHub,
    *,
    project_id: int,
    max_bytes: int = 12_000,
    web_service: Any = None,
) -> list[Any]:
    return [
        SearchKnowledgeTool(hub, max_bytes=max_bytes),
        ReadKnowledgeTopicTool(hub, max_bytes=max_bytes),
        SaveKnowledgeTopicTool(hub, max_bytes=max_bytes),
        SaveWebReferenceTool(hub, max_bytes=max_bytes, web_service=web_service),
    ]
