"""统一知识库服务：内置教材 + 项目专题 + 参考资料，共用目录、检索、阅读与引用。"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any

import numpy as np

from codeinsight.cognitive.concepts.library import LearningLibrary
from codeinsight.cognitive.embedding.siliconflow import SiliconFlowEmbedder
from codeinsight.cognitive.knowledge import store
from codeinsight.cognitive.knowledge.store import plain_snippet

GROUP_TOPICS = "项目专题"
GROUP_REFERENCES = "参考资料"


def _item_version(item: Mapping[str, Any]) -> str:
    raw = f"{item.get('id')}\n{item.get('title')}\n{item.get('summary')}\n{item.get('body')}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def _db_sources(item: Mapping[str, Any]) -> list[dict[str, Any]]:
    sources = list(item.get("sources") or [])
    if item.get("source_url"):
        sources.insert(
            0,
            {
                "id": f"source-{item.get('id')}",
                "title": item.get("title") or item.get("source_url"),
                "author": item.get("metadata", {}).get("site_name", "")
                or ("联网资料" if item.get("source_type") == "web" else "参考资料"),
                "url": item.get("source_url"),
                "version": "",
                "license": item.get("metadata", {}).get("license", ""),
                "license_url": "",
                "retrieved_at": item.get("created_at", ""),
                "sha256": "",
                "modifications": "",
            },
        )
    normalized = []
    seen = set()
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            continue
        url = str(source.get("url") or "")
        title = str(source.get("title") or url or f"来源 {index + 1}")
        ident = str(source.get("id") or f"source-{item.get('id')}-{index}")
        if ident in seen:
            continue
        seen.add(ident)
        normalized.append(
            {
                "id": ident,
                "title": title,
                "author": str(source.get("author") or source.get("site_name") or ""),
                "url": url,
                "version": str(source.get("version") or ""),
                "license": str(source.get("license") or ""),
                "license_url": str(source.get("license_url") or ""),
                "retrieved_at": str(source.get("retrieved_at") or item.get("created_at", "")),
                "sha256": str(source.get("sha256") or ""),
                "modifications": str(source.get("modifications") or ""),
            }
        )
    return normalized


def _target_for_item(item: Mapping[str, Any], section_id: str | None = None) -> dict[str, Any]:
    return {
        "topic_id": item["public_id"],
        "section_id": section_id,
        "section_title": next(
            (s["title"] for s in item.get("sections", []) if s["section_id"] == section_id), None
        ),
        "title": item["title"],
        "version": _item_version(item),
        "href": f"/learn/{item['public_id']}" + (f"#{section_id}" if section_id else ""),
    }


_TEXTBOOK_DENSE_CACHE: dict[tuple[Any, ...], tuple[list[Any], Any]] = {}


def _split_for_search(query: str) -> list[str]:
    from codeinsight.cognitive.retrieval.tokenizer import split_identifiers

    return split_identifiers(query)


def _search_term(query: str) -> str:
    import re

    return re.sub(
        r"(?:是什么|是啥|什么意思|怎么理解|有哪些资料|相关(?:的)?资料|what is)[?？。\s]*$",
        "",
        query.strip(),
        flags=re.IGNORECASE,
    ).strip()


def _textbook_dense_index(library: Any, embedder: Any) -> tuple[list[Any], Any] | None:
    """按需为内置教材建立进程内向量矩阵，不新增存储表；失败时回退关键词。"""
    if embedder is None or not getattr(embedder, "enabled", False):
        return None
    key = (
        str(getattr(library, "directory", "")),
        str(getattr(library, "version", "")),
        str(getattr(embedder, "model_id", "")),
        int(getattr(embedder, "dim", 0) or 0),
    )
    cached = _TEXTBOOK_DENSE_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        records: list[Any] = []
        texts: list[str] = []
        for topic in library.topics.values():
            for section in topic.sections:
                if section.id in {"sources", "related", "self-check"}:
                    continue
                records.append(
                    (topic.id, section.id, topic.title, section.title, topic, section)
                )
                texts.append(
                    f"{topic.title}\n{section.title}\n{plain_snippet(section.content, 1200)}"
                )
        if not records:
            return None
        vectors = embedder.encode(texts)
        if not vectors or len(vectors) != len(records):
            return None
        matrix = np.asarray(vectors, dtype=np.float32)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1
        matrix = matrix / norms
        if len(_TEXTBOOK_DENSE_CACHE) >= 4:
            _TEXTBOOK_DENSE_CACHE.clear()
        _TEXTBOOK_DENSE_CACHE[key] = (records, matrix)
        return records, matrix
    except Exception:  # noqa: BLE001 —— 向量通道失败只降级到关键词
        return None


_SECTION_ID_RE = __import__("re").compile(r"^[A-Za-z0-9_-]{1,64}$")


def _section_edited_body(
    item: Mapping[str, Any],
    *,
    section_id: str | None,
    section_title: str | None,
    content: str,
    append: bool,
) -> str:
    """按稳定章节 ID 替换/追加/新增一节，保留其他章节与顺序。"""
    sections = [dict(s) for s in (item.get("sections") or [])]
    if not sections and item.get("body"):
        sections = store.parse_sections(str(item["body"]), default_title=str(item.get("title") or "正文"))
    target_id = (section_id or "").strip()
    title = (section_title or "").strip()
    text = content.strip()
    if target_id:
        if not _SECTION_ID_RE.fullmatch(target_id):
            raise ValueError("section_id 只能包含字母、数字、下划线和连字符。")
        match = next((s for s in sections if s.get("section_id") == target_id), None)
        if match is not None:
            if not title:
                title = str(match.get("title") or target_id)
            body = str(match.get("content") or "")
            if append and body.strip() and text:
                text = body.rstrip() + "\n\n" + text
            match["title"] = title
            match["content"] = text
        else:
            if not title:
                raise ValueError("目标章节不存在；新增章节需要提供 section_title。")
            sections.append(
                {"section_id": target_id, "title": title, "content": text, "ordinal": len(sections)}
            )
    elif title:
        # 只给标题时新增一节，自动分配不冲突的稳定 ID。
        used = {str(s.get("section_id")) for s in sections}
        ordinal = len(sections) + 1
        candidate = f"sec-{ordinal}"
        while candidate in used:
            ordinal += 1
            candidate = f"sec-{ordinal}"
        sections.append(
            {"section_id": candidate, "title": title, "content": text, "ordinal": len(sections)}
        )
    else:
        raise ValueError("修改章节需要提供 section_id 或 section_title。")
    blocks = []
    for section in sections:
        sec_id = str(section.get("section_id") or "overview")
        sec_title = str(section.get("title") or sec_id)
        sec_content = str(section.get("content") or "").strip()
        blocks.append(f"## {sec_title} {{#{sec_id}}}\n\n{sec_content}".rstrip())
    return "\n\n".join(blocks).strip() + "\n"


def _check_topic_ownership(
    item: Mapping[str, Any], project_id: int | None
) -> int | None:
    """更新已有专题时校验项目归属，避免跨项目误修改。"""
    if item.get("kind") != "topic":
        raise ValueError("只有项目专题支持章节修改。")
    owner = item.get("project_id")
    if owner is not None and project_id is not None and int(owner) != int(project_id):
        raise ValueError("这个项目专题属于另一个项目，不能跨项目修改。")
    return int(owner) if owner is not None else project_id


class KnowledgeHub:
    """项目驱动知识探索的统一入口；项目代码证据与知识库内容保持分离。"""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        library: LearningLibrary | None = None,
        embedder: Any = None,
    ) -> None:
        self.conn = conn
        self.library = library
        self.embedder = embedder if embedder is not None else SiliconFlowEmbedder()

    # ── 目录与阅读 ─────────────────────────────────────────────

    def tree(self) -> dict[str, Any]:
        groups: list[dict[str, Any]] = []
        if self.library is not None:
            for group in self.library.tree():
                groups.append(
                    {
                        **group,
                        "kind": "textbook",
                        "topics": [{**topic, "kind": "textbook"} for topic in group["topics"]],
                    }
                )
        for kind, title in (("topic", GROUP_TOPICS), ("reference", GROUP_REFERENCES)):
            items = store.list_items(self.conn, kind=kind, limit=200)
            if items:
                groups.append(
                    {
                        "title": title,
                        "kind": kind,
                        "topics": [
                            {
                                "id": item["public_id"],
                                "title": item["title"],
                                "summary": item["summary"] or plain_snippet(item["body"]),
                                "version": _item_version(item),
                                "href": item["href"],
                                "kind": kind,
                                "source_type": item["source_type"],
                                "source_url": item["source_url"],
                                "project_id": item["project_id"],
                            }
                            for item in items
                        ],
                    }
                )
        version = self.library.version if self.library is not None else ""
        return {"groups": groups, "version": version}

    def library_overview(self, *, project_id: int | None = None, kind: str | None = None, q: str = "") -> dict[str, Any]:
        """知识库页面数据：三类内容分开返回，但共用同一份存储与引用结构。"""
        textbooks: list[dict[str, Any]] = []
        if self.library is not None and kind in (None, "", "textbook"):
            textbooks = self.library.tree()
        def items_for(item_kind: str) -> list[dict[str, Any]]:
            rows = store.list_items(
                self.conn, kind=item_kind, project_id=project_id, q=q, limit=200
            )
            return [
                {
                    "id": item["public_id"],
                    "title": item["title"],
                    "summary": item["summary"] or plain_snippet(item["body"]),
                    "kind": item_kind,
                    "version": _item_version(item),
                    "href": item["href"],
                    "source_type": item["source_type"],
                    "source_url": item["source_url"],
                    "project_id": item["project_id"],
                    "head_commit": item["head_commit"],
                    "index_epoch": item["index_epoch"],
                    "metadata": item["metadata"],
                    "section_count": item["section_count"],
                    "updated_at": item["updated_at"],
                    "created_at": item["created_at"],
                }
                for item in rows
            ]

        return {
            "version": self.library.version if self.library is not None else "",
            "textbooks": textbooks,
            "topics": items_for("topic") if kind in (None, "", "topic") else [],
            "references": items_for("reference") if kind in (None, "", "reference") else [],
        }

    def get_topic(self, topic_id: str) -> dict[str, Any] | None:
        if self.library is not None and self.library.get(topic_id) is not None:
            from codeinsight.cognitive.concepts.integration import LearningBridge
            from codeinsight.cognitive.concepts.service import KnowledgeService

            result = LearningBridge(KnowledgeService(self.library)).topic(topic_id)
            if result.error:
                return None
            return {**result.data, "kind": "textbook"}
        item = store.get_item_by_public_id(self.conn, topic_id)
        if item is None:
            return None
        version = _item_version(item)
        sources = _db_sources(item)
        return {
            "id": item["public_id"],
            "title": item["title"],
            "summary": item["summary"],
            "group": GROUP_TOPICS if item["kind"] == "topic" else GROUP_REFERENCES,
            "version": version,
            "body": item["body"],
            "sections": [
                {"id": s["section_id"], "title": s["title"], "content": s["content"]}
                for s in item["sections"]
            ],
            "concept_ids": [],
            "sources": sources,
            "prerequisite_targets": [],
            "related_targets": self._related_targets(item, limit=4),
            "learning_targets": self.extract_learning_targets(str(item.get("body") or "")),
            "dialect": None,
            "assets": [],
            "href": item["href"],
            "kind": item["kind"],
            "source_type": item["source_type"],
            "source_url": item["source_url"],
            "project_id": item["project_id"],
            "head_commit": item["head_commit"],
            "index_epoch": item["index_epoch"],
            "metadata": item["metadata"],
        }

    def _related_targets(self, item: Mapping[str, Any], limit: int = 4) -> list[dict[str, Any]]:
        """从同项目/同类最近更新内容里挑少量延伸阅读，不自动跨来源冒充依据。"""
        rows = store.list_items(
            self.conn,
            kind=item["kind"],
            project_id=item.get("project_id"),
            limit=limit + 4,
        )
        targets = []
        for row in rows:
            if row["public_id"] == item["public_id"]:
                continue
            targets.append(
                {
                    "topic_id": row["public_id"],
                    "section_id": None,
                    "section_title": None,
                    "title": row["title"],
                    "version": _item_version(row),
                    "href": row["href"],
                }
            )
            if len(targets) >= limit:
                break
        return targets

    # ── 检索 ───────────────────────────────────────────────────

    def search(
        self,
        query: str,
        *,
        limit: int = 8,
        kinds: Sequence[str] | None = None,
        project_id: int | None = None,
        mode: str = "discover",
        scope: str = "all",
    ) -> dict[str, Any]:
        """教材 + 项目专题 + 参考资料统一混合检索。

        统一支持标题/术语精确匹配、BM25、可选向量语义、范围控制和章节去重；
        `relevance` 保留各通道信号供主模型判断，不把 RRF 分数当作语义置信度。
        mode=discover 只返回标题、摘要、章节与阅读入口；mode=read 返回匹配章节正文。
        """
        if not query.strip():
            return {"items": [], "total": 0, "version": self.library.version if self.library else ""}
        scope = scope if scope in {"all", "project", "global"} else "all"
        q_norm = store._norm_text(query)
        q_tokens = [
            t.lower()
            for t in dict.fromkeys(_split_for_search(query))
            if len(t.strip()) >= 2
        ][:16]

        candidates: dict[tuple[str, str | None], dict[str, Any]] = {}

        def add(
            *,
            target: dict[str, Any],
            summary: str,
            snippet: str,
            content: str,
            kind: str,
            sources: list[dict[str, Any]],
            source_type: str,
            source_url: str,
            project_id_value: int | None,
            signals: dict[str, Any],
            rank_score: float,
        ) -> None:
            key = (str(target.get("topic_id")), target.get("section_id"))
            existing = candidates.get(key)
            if existing is None:
                candidates[key] = {
                    "target": target,
                    "summary": summary,
                    "snippet": snippet,
                    "content": content,
                    "kind": kind,
                    "sources": sources,
                    "source_type": source_type,
                    "source_url": source_url,
                    "project_id": project_id_value,
                    "signals": signals,
                    "rank_score": rank_score,
                }
                return
            existing["rank_score"] = max(existing["rank_score"], rank_score)
            existing["signals"]["title"] = bool(
                existing["signals"].get("title") or signals.get("title")
            )
            existing["signals"]["keyword"] = bool(
                existing["signals"].get("keyword") or signals.get("keyword")
            )
            if signals.get("semantic") is not None:
                prev = existing["signals"].get("semantic")
                existing["signals"]["semantic"] = round(
                    max(float(prev or 0.0), float(signals["semantic"])), 4
                )
            if signals.get("dense_rank") and not existing["signals"].get("dense_rank"):
                existing["signals"]["dense_rank"] = signals["dense_rank"]
            if not existing["content"] and content:
                existing["content"] = content
            if len(summary) > len(existing["summary"]):
                existing["summary"] = summary
            if len(sources) > len(existing["sources"]):
                existing["sources"] = sources
            if not existing["snippet"] and snippet:
                existing["snippet"] = snippet

        # ── 内置教材：关键词/标题 + 可选向量（缓存于进程内，不另建存储） ──
        if self.library is not None and (not kinds or "textbook" in kinds) and scope in {
            "all",
            "global",
        }:
            keyword_hits = self.library.search(query, limit=max(limit * 2, 8))
            keyword_seen: set[tuple[str, str | None]] = set()
            for rank, hit in enumerate(keyword_hits, 1):
                target = {**asdict(hit.target), "href": hit.target.href}
                key = (str(target.get("topic_id")), target.get("section_id"))
                keyword_seen.add(key)
                snippet = hit.summary or plain_snippet(hit.snippet)
                add(
                    target=target,
                    summary=snippet,
                    snippet=hit.snippet if mode == "read" else snippet,
                    content=hit.snippet,
                    kind="textbook",
                    sources=[asdict(source) for source in hit.sources],
                    source_type="textbook",
                    source_url="",
                    project_id_value=None,
                    signals={"title": False, "keyword": True, "semantic": None},
                    rank_score=1.0 / (60 + rank),
                )
            # 术语/标题精确匹配：即使关键词通道没命中，也能返回对应第一节。
            exact_target = self.library.resolve_term(query.strip())
            if exact_target is None:
                exact_target = self.library.resolve_term(
                    _search_term(query)
                )
            title_matches: list[Any] = []
            if exact_target is not None:
                topic = self.library.get(exact_target.topic_id)
                if topic is not None and topic.sections:
                    title_matches.append((topic, topic.sections[0]))
            if q_norm:
                for topic in self.library.topics.values():
                    if not topic.sections:
                        continue
                    title_norm = store._norm_text(topic.title)
                    title_hit = q_norm == title_norm or q_norm in title_norm
                    if not title_hit and q_tokens:
                        title_hit = any(token in title_norm for token in q_tokens)
                    if title_hit and all(t.id != topic.id for t, _ in title_matches):
                        title_matches.append((topic, topic.sections[0]))
            for topic, section in title_matches[: max(limit, 4)]:
                target_obj = self.library.target(topic.id, section.id)
                if target_obj is None:
                    continue
                target = {**asdict(target_obj), "href": target_obj.href}
                content = self.library.visuals.describe(section.content)
                snippet = plain_snippet(section.content)
                title_norm = store._norm_text(topic.title)
                is_exact = bool(q_norm and (q_norm in title_norm or title_norm in q_norm))
                add(
                    target=target,
                    summary=snippet,
                    snippet=content if mode == "read" else snippet,
                    content=content,
                    kind="textbook",
                    sources=[asdict(self.library.sources[x]) for x in topic.source_ids],
                    source_type="textbook",
                    source_url="",
                    project_id_value=None,
                    signals={"title": True, "keyword": False, "semantic": None},
                    rank_score=0.055 if is_exact else 0.025,
                )
            dense_index = _textbook_dense_index(self.library, self.embedder)
            if dense_index is not None:
                records, matrix = dense_index
                try:
                    query_vec = self.embedder.encode([query])
                    if query_vec:
                        q = np.asarray(query_vec[0], dtype=np.float32)
                        qn = np.linalg.norm(q)
                        if qn > 0:
                            q = q / qn
                        if matrix.shape[1] == q.shape[0]:
                            scores = matrix @ q
                            order = np.argsort(-scores)[: max(limit * 2, 8)]
                            dense_rank = 0
                            for index in order:
                                score = float(scores[int(index)])
                                if score < store._SEMANTIC_MIN:
                                    continue
                                dense_rank += 1
                                topic_id, section_id, title, section_title, topic_obj, section_obj = records[
                                    int(index)
                                ]
                                target_obj = self.library.target(topic_id, section_id)
                                if target_obj is None:
                                    continue
                                target = {**asdict(target_obj), "href": target_obj.href}
                                content = self.library.visuals.describe(section_obj.content)
                                snippet = plain_snippet(section_obj.content)
                                add(
                                    target=target,
                                    summary=snippet,
                                    snippet=content if mode == "read" else snippet,
                                    content=content,
                                    kind="textbook",
                                    sources=[asdict(self.library.sources[x]) for x in topic_obj.source_ids],
                                    source_type="textbook",
                                    source_url="",
                                    project_id_value=None,
                                    signals={
                                        "title": False,
                                        "keyword": False,
                                        "semantic": round(score, 4),
                                        "dense_rank": dense_rank,
                                    },
                                    rank_score=1.0 / (60 + dense_rank),
                                )
                except Exception:  # noqa: BLE001 —— 向量不可用时保持关键词/标题结果
                    pass

        # ── 数据库资产：项目专题 + 参考资料（复用 store 的 FTS+向量索引） ──
        db_kinds = [
            kind for kind in (kinds or ["topic", "reference"]) if kind in {"topic", "reference"}
        ]
        if db_kinds and not (scope == "project" and project_id is None):
            db_hits = store.search_db(
                self.conn,
                query,
                limit=max(limit, 4),
                embedder=self.embedder,
                kinds=db_kinds,
                project_id=project_id,
                mode=mode,
                scope=scope,
            )
            for hit in db_hits:
                item = store.get_item(self.conn, hit["item_id"])
                if item is None:
                    continue
                target = _target_for_item(item, hit["section_id"])
                relevance = hit.get("relevance") or {}
                signals = {
                    "title": bool(relevance.get("title")),
                    "keyword": bool(relevance.get("keyword")),
                    "semantic": relevance.get("semantic"),
                }
                bonus = (0.03 if signals["title"] else 0.0) + (
                    0.01 if project_id is not None and hit.get("project_id") == project_id else 0.0
                )
                summary = item["summary"] or hit["snippet"]
                add(
                    target=target,
                    summary=summary,
                    snippet=hit["content"] if mode == "read" and hit.get("content") else hit["snippet"],
                    content=hit.get("content") or hit.get("snippet") or "",
                    kind=item["kind"],
                    sources=_db_sources(item),
                    source_type=item["source_type"],
                    source_url=item["source_url"],
                    project_id_value=item["project_id"],
                    signals=signals,
                    rank_score=float(hit.get("score") or 0.0) + bonus,
                )

        ordered = sorted(candidates.values(), key=lambda item: -item["rank_score"])[:limit]
        items: list[dict[str, Any]] = []
        for candidate in ordered:
            signals = candidate["signals"]
            semantic = signals.get("semantic")
            semantic_value = round(float(semantic), 4) if semantic is not None else None
            matched_by = [
                label
                for label, on in (
                    ("title", bool(signals.get("title"))),
                    ("keyword", bool(signals.get("keyword"))),
                    ("semantic", semantic_value is not None),
                )
                if on
            ]
            relevance = {
                "matched_by": matched_by,
                "title": bool(signals.get("title")),
                "keyword": bool(signals.get("keyword")),
                "semantic": semantic_value,
                "project_match": bool(
                    project_id is not None and candidate.get("project_id") == project_id
                ),
            }
            items.append(
                {
                    "target": candidate["target"],
                    "snippet": candidate["snippet"],
                    "summary": candidate["summary"],
                    "score": round(candidate["rank_score"], 6),
                    "sources": candidate["sources"],
                    "kind": candidate["kind"],
                    "source_type": candidate["source_type"],
                    "source_url": candidate["source_url"],
                    "project_id": candidate["project_id"],
                    "relevance": relevance,
                    "matched_by": matched_by,
                }
            )
        return {
            "items": items,
            "total": len(items),
            "version": self.library.version if self.library is not None else "",
        }

    def read_item(
        self,
        topic_id: str,
        *,
        section_id: str | None = None,
        version: str | None = None,
        max_bytes: int = 12_000,
    ) -> dict[str, Any]:
        """按需读取一节或整篇；只返回真正放进预算的正文与来源。"""
        if self.library is not None and self.library.get(topic_id) is not None:
            target = self.library.target(topic_id, section_id)
            if target is None:
                return {"status": "not_found", "content": "", "knowledge_sources": []}
            if version and version != target.version:
                return {"status": "stale", "content": "", "knowledge_sources": [], "version": target.version}
            context = self.library.reading_context(target, max_bytes=max_bytes)
            sources = []
            for hit in context.references:
                sources.append(
                    {
                        "target": {**asdict(hit.target), "href": hit.target.href},
                        "snippet": hit.snippet,
                        "summary": plain_snippet(hit.snippet),
                        "score": hit.score,
                        "sources": [asdict(source) for source in hit.sources],
                        "kind": "textbook",
                    }
                )
            topic = self.library.get(topic_id)
            sections = [
                {
                    "id": s.id,
                    "title": s.title,
                    "href": self.library.target(topic_id, s.id).href,
                }
                for s in topic.sections
            ]
            return {
                "status": "ok" if context.references else "outside_budget",
                "content": context.content,
                "knowledge_sources": sources,
                "truncated": context.truncated,
                "topic_id": topic.id,
                "title": topic.title,
                "version": topic.version,
                "sections": sections,
                "kind": "textbook",
            }
        item = store.get_item_by_public_id(self.conn, topic_id)
        if item is None:
            return {"status": "not_found", "content": "", "knowledge_sources": []}
        current_version = _item_version(item)
        if version and version != current_version:
            return {
                "status": "stale",
                "content": "",
                "knowledge_sources": [],
                "version": current_version,
            }
        chosen = [
            s
            for s in item["sections"]
            if not section_id or s["section_id"] == section_id
        ]
        if not chosen:
            return {"status": "not_found", "content": "", "knowledge_sources": []}
        label = "项目专题" if item["kind"] == "topic" else "参考资料"
        parts: list[str] = []
        sources: list[dict[str, Any]] = []
        size = 0
        truncated = False
        for section in chosen:
            target = _target_for_item(item, section["section_id"])
            body = section["content"]
            block = (
                f"[{label}；非项目代码证据] {target['href']} version={current_version}\n{body}\n"
            )
            n_bytes = len(block.encode("utf-8"))
            if size + n_bytes > max(0, max_bytes):
                truncated = True
                continue
            parts.append(block)
            size += n_bytes
            sources.append(
                {
                    "target": target,
                    "snippet": body,
                    "summary": plain_snippet(body),
                    "score": 1.0,
                    "sources": _db_sources(item),
                    "kind": item["kind"],
                    "source_type": item["source_type"],
                    "source_url": item["source_url"],
                }
            )
        return {
            "status": "ok" if sources else "outside_budget",
            "content": "".join(parts),
            "knowledge_sources": sources,
            "truncated": truncated,
            "topic_id": item["public_id"],
            "title": item["title"],
            "version": current_version,
            "sections": [
                {
                    "id": s["section_id"],
                    "title": s["title"],
                    "href": _target_for_item(item, s["section_id"])["href"],
                }
                for s in item["sections"]
            ],
            "kind": item["kind"],
        }

    # ── 写入与更新 ─────────────────────────────────────────────

    def save_topic(
        self,
        *,
        project_id: int | None,
        title: str,
        summary: str,
        body: str,
        item_id: int | None = None,
        append: bool = False,
        section_id: str | None = None,
        section_title: str | None = None,
        section_append: bool = False,
        sources: Sequence[dict[str, Any]] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        effective_project = project_id
        if item_id is not None:
            existing = store.get_item(self.conn, int(item_id))
            if existing is None:
                raise ValueError("知识条目不存在")
            effective_project = _check_topic_ownership(existing, project_id)
            if section_id or section_title:
                body = _section_edited_body(
                    existing,
                    section_id=section_id,
                    section_title=section_title,
                    content=body,
                    append=section_append,
                )
                append = False
        elif section_id or section_title:
            if section_append:
                raise ValueError("section_append 需要配合已有的 topic_id 和 section_id 使用。")
            body = _section_edited_body(
                {"sections": []}, section_id=section_id, section_title=section_title, content=body, append=False
            )
        item = store.upsert_item(
            self.conn,
            kind="topic",
            title=title,
            summary=summary,
            body=body,
            source_type="project",
            project_id=effective_project,
            metadata=dict(metadata or {}),
            sources=list(sources or []),
            item_id=item_id,
            append=append,
            embedder=self.embedder,
        )
        version = _item_version(item)
        try:
            from codeinsight.cognitive.knowledge import cognition

            cognition.upsert_record(
                self.conn,
                category="saved_topic",
                key=str(item["public_id"]),
                summary=str(item["title"]),
                detail=str(item["summary"] or ""),
                project_id=project_id,
                metadata={"source": "saved_topic", "href": item["href"], "version": version},
                embedder=self.embedder,
            )
        except Exception:  # noqa: BLE001 —— 认知记录失败不影响专题保存
            pass
        return {**item, "version": version}

    def add_reference(
        self,
        *,
        title: str,
        body: str,
        source_type: str = "text",
        source_url: str = "",
        summary: str = "",
        project_id: int | None = None,
        metadata: Mapping[str, Any] | None = None,
        sources: Sequence[dict[str, Any]] | None = None,
        item_id: int | None = None,
    ) -> dict[str, Any]:
        if not summary.strip():
            summary = plain_snippet(body, 220)
        item = store.upsert_item(
            self.conn,
            kind="reference",
            title=title,
            summary=summary,
            body=body,
            source_type=source_type,
            source_url=source_url,
            project_id=project_id,
            metadata=dict(metadata or {}),
            sources=list(sources or []),
            item_id=item_id,
            embedder=self.embedder,
        )
        version = _item_version(item)
        try:
            from codeinsight.cognitive.knowledge import cognition

            cognition.upsert_record(
                self.conn,
                category="reading_history",
                key=str(item["public_id"]),
                summary=f"收藏资料：{item['title']}",
                detail=str(item.get("summary") or "")[:240],
                project_id=project_id,
                metadata={
                    "source": "saved_reference",
                    "action": "saved",
                    "topic_id": item["public_id"],
                    "href": item["href"],
                },
                weight=0.8,
                embedder=self.embedder,
            )
        except Exception:  # noqa: BLE001 —— 认知记录失败不影响资料保存
            pass
        return {**item, "version": version}

    def update_item(
        self,
        public_id: str,
        *,
        title: str | None = None,
        summary: str | None = None,
        body: str | None = None,
        append: bool = False,
        project_id: int | None = None,
        section_id: str | None = None,
        section_title: str | None = None,
        section_append: bool = False,
    ) -> dict[str, Any] | None:
        item = store.get_item_by_public_id(self.conn, public_id)
        if item is None:
            return None
        effective_project = item["project_id"]
        new_body = body if body is not None else item["body"]
        if section_id or section_title or section_append:
            if body is None:
                raise ValueError("修改章节需要提供正文内容。")
            effective_project = _check_topic_ownership(item, project_id)
            new_body = _section_edited_body(
                item,
                section_id=section_id,
                section_title=section_title,
                content=body or "",
                append=section_append,
            )
            append = False
        elif project_id is not None and item.get("kind") == "topic":
            effective_project = _check_topic_ownership(item, project_id)
        updated = store.upsert_item(
            self.conn,
            kind=item["kind"],
            title=title if title is not None else item["title"],
            summary=summary if summary is not None else item["summary"],
            body=new_body,
            source_type=item["source_type"],
            source_url=item["source_url"],
            project_id=effective_project,
            metadata=item["metadata"],
            sources=item["sources"],
            item_id=item["id"],
            append=append,
            embedder=self.embedder,
        )
        return {**updated, "version": _item_version(updated)}

    def delete_item(self, public_id: str) -> bool:
        parsed = store.parse_public_id(public_id)
        if parsed is None:
            return False
        item = store.get_item_by_public_id(self.conn, public_id)
        if item is None:
            return False
        return store.delete_item(self.conn, int(item["id"]))

    # ── 链接校验与显式阅读 ─────────────────────────────────────

    def resolve_href(self, href: str) -> dict[str, Any] | None:
        """校验站内 `/learn/...` 链接；内置教材与数据库知识条目共用。"""
        from urllib.parse import unquote, urlsplit

        try:
            parts = urlsplit(href)
        except ValueError:
            return None
        if parts.scheme or parts.netloc or parts.query or not parts.path.startswith("/learn/"):
            return None
        topic_id = unquote(parts.path[len("/learn/") :])
        section_id = unquote(parts.fragment) or None
        if self.library is not None:
            target = self.library.target(topic_id, section_id)
            if target is not None:
                return {**asdict(target), "href": target.href}
        item = store.get_item_by_public_id(self.conn, topic_id)
        if item is None:
            return None
        if section_id and not any(s["section_id"] == section_id for s in item["sections"]):
            return None
        return _target_for_item(item, section_id)

    def validate_text_links(self, text: str) -> str:
        """把指向不存在资料的 `/learn/...` 站内链接还原为文字。"""
        import re

        from codeinsight.cognitive.concepts.links import _PROTECTED

        pattern = re.compile(r"\[([^\]\n]+)\]\((/learn/[^)\n]+)\)")

        def clean(chunk: str) -> str:
            return pattern.sub(
                lambda m: m[0] if self.resolve_href(m[2]) is not None else m[1], chunk
            )

        parts: list[str] = []
        cursor = 0
        for match in _PROTECTED.finditer(text):
            parts.append(clean(text[cursor : match.start()]))
            protected = match[0]
            parts.append(protected if protected.startswith("`") or protected.startswith("    ") else clean(protected))
            cursor = match.end()
        parts.append(clean(text[cursor:]))
        return "".join(parts)

    def extract_learning_targets(self, text: str) -> list[dict[str, Any]]:
        """从最终正文抽出经过校验的知识库阅读入口，供消息下方展示。"""
        import re

        from codeinsight.cognitive.concepts.links import _PROTECTED

        seen: set[tuple[str, str | None]] = set()
        targets: list[dict[str, Any]] = []

        def scan(chunk: str) -> None:
            for _label, href in re.findall(r"\[([^\]\n]+)\]\((/learn/[^)\n]+)\)", chunk):
                resolved = self.resolve_href(href)
                if resolved is None:
                    continue
                key = (str(resolved["topic_id"]), resolved.get("section_id"))
                if key in seen:
                    continue
                seen.add(key)
                targets.append(
                    {
                        "topic_id": resolved["topic_id"],
                        "section_id": resolved.get("section_id"),
                        "section_title": resolved.get("section_title"),
                        "title": resolved.get("title"),
                        "version": resolved.get("version"),
                        "href": resolved.get("href") or href,
                    }
                )

        cursor = 0
        for match in _PROTECTED.finditer(text):
            scan(text[cursor : match.start()])
            if not match[0].startswith("`") and not match[0].startswith("    "):
                scan(match[0])
            cursor = match.end()
        scan(text[cursor:])
        return targets[:6]

    def prepare_explicit(
        self, reading_context: Mapping[str, Any], *, max_bytes: int = 12_000
    ) -> Any:
        """读取用户当前正在阅读的章节或选区（教材/项目专题/参考资料统一）。

        普通问答不经过这里；只有显式阅读目标或续讲目标才会注入原文。
        """
        from codeinsight.agent.selection import SelectionError, utf16_slice
        from codeinsight.cognitive.concepts.integration import PreparedKnowledge
        from codeinsight.cognitive.concepts.learning_models import (
            KnowledgeContext,
            KnowledgeHit,
            KnowledgeSource,
            LearningTarget,
        )

        def source_obj(raw: Mapping[str, Any]) -> Any:
            return KnowledgeSource(
                id=str(raw.get("id") or ""),
                title=str(raw.get("title") or ""),
                author=str(raw.get("author") or ""),
                url=str(raw.get("url") or ""),
                version=str(raw.get("version") or ""),
                license=str(raw.get("license") or ""),
                license_url=str(raw.get("license_url") or ""),
                retrieved_at=str(raw.get("retrieved_at") or ""),
                sha256=str(raw.get("sha256") or ""),
                modifications=str(raw.get("modifications") or ""),
            )

        def fail(status: str, message: str) -> Any:
            return PreparedKnowledge(KnowledgeContext("", ()), (), status, message)

        if reading_context.get("kind", "knowledge") != "knowledge":
            return fail("requires_code_reader", "代码阅读目标须由 Agent 的代码读取通道处理。")
        topic_id = reading_context.get("topic_id")
        section_id = reading_context.get("section_id")
        version = reading_context.get("version")
        if (
            not isinstance(topic_id, str)
            or not isinstance(version, str)
            or not version
            or (section_id is not None and (not isinstance(section_id, str) or not section_id))
        ):
            return fail("invalid", "阅读目标需要有效 topic_id、version 和可选 section_id。")

        builtin = self.library.get(topic_id) if self.library is not None else None
        if builtin is not None:
            if version != builtin.version:
                return fail("stale", "教材版本已更新，请重新打开章节后继续提问。")
            base_target = self.library.target(topic_id, section_id)
            if base_target is None:
                return fail("not_found", "当前阅读主题或章节已不存在，请重新选择。")
            target = LearningTarget(
                base_target.topic_id,
                base_target.title,
                base_target.version,
                section_id,
                base_target.section_title,
            )
            source_cards = [
                source_obj(asdict(self.library.sources[s])) for s in builtin.source_ids
            ]
            sections = [
                {"section_id": s.id, "title": s.title, "content": s.content} for s in builtin.sections
            ]
            label = "教材"
        else:
            item = store.get_item_by_public_id(self.conn, topic_id)
            if item is None:
                return fail("not_found", "当前阅读资料或章节已不存在，请重新选择。")
            current_version = _item_version(item)
            if version != current_version:
                return fail("stale", "资料版本已更新，请重新打开章节后继续提问。")
            if section_id and not any(s["section_id"] == section_id for s in item["sections"]):
                return fail("not_found", "当前阅读章节已不存在，请重新选择。")
            raw_target = _target_for_item(item, section_id)
            target = LearningTarget(
                raw_target["topic_id"],
                raw_target["title"],
                raw_target["version"],
                section_id,
                raw_target["section_title"],
            )
            sections = item["sections"]
            source_cards = [source_obj(raw) for raw in _db_sources(item)]
            label = "项目专题" if item["kind"] == "topic" else "参考资料"

        selection = reading_context.get("selection")
        if selection is not None:
            try:
                ranges = selection.get("ranges") if isinstance(selection, dict) else None
                if not isinstance(ranges, list) or not ranges:
                    raise SelectionError("知识资料选区需要章节原文范围。")
                indices: list[int] = []
                parts: list[str] = []
                references: list[Any] = []
                for item_range in ranges:
                    sec_id = item_range.get("section_id")
                    index = next(
                        (i for i, s in enumerate(sections) if s["section_id"] == sec_id), None
                    )
                    if index is None:
                        raise SelectionError("选区章节已不存在。", "not_found")
                    indices.append(index)
                    text = utf16_slice(
                        sections[index]["content"],
                        item_range.get("start_offset"),
                        item_range.get("end_offset"),
                    )
                    part_target = (
                        self.library.target(topic_id, sec_id)
                        if builtin is not None and self.library is not None
                        else None
                    )
                    hit_target = part_target or LearningTarget(
                        target.topic_id,
                        target.title,
                        target.version,
                        sec_id,
                        next(s["title"] for s in sections if s["section_id"] == sec_id),
                    )
                    parts.append(
                        f"[{label}选区；非项目代码证据] {hit_target.href} version={target.version}\n{text}\n"
                    )
                    references.append(
                        KnowledgeHit(hit_target, text, 1.0, tuple(source_cards))
                    )
                if indices != list(range(indices[0], indices[0] + len(indices))):
                    raise SelectionError("只支持连续且顺序一致的选区。")
                content = "".join(parts)
                if len(content.encode("utf-8")) > max_bytes:
                    raise SelectionError("选区超出上下文预算，请缩小范围。", "outside_budget")
                return PreparedKnowledge(
                    KnowledgeContext(content, tuple(references)), (), "ok", None
                )
            except (SelectionError, TypeError, AttributeError, StopIteration) as exc:
                status = getattr(exc, "status", None)
                return fail(str(status or "invalid"), str(exc) or "选区无效，请重新选择。")

        result = self.read_item(topic_id, section_id=section_id, version=version, max_bytes=max_bytes)
        content = str(result.get("content") or "")
        raw_sources = list(result.get("knowledge_sources") or [])
        hits = []
        for raw in raw_sources:
            t = raw["target"]
            hit_target = LearningTarget(
                t["topic_id"], t["title"], t["version"], t.get("section_id"), t.get("section_title")
            )
            cards = tuple(source_obj(s) for s in (raw.get("sources") or [])) or tuple(source_cards)
            hits.append(KnowledgeHit(hit_target, str(raw.get("snippet") or ""), 1.0, cards))
        status = str(result.get("status") or "not_found")
        error = None
        if status == "outside_budget":
            error = "当前阅读章节超出上下文预算；请缩小范围后再问。"
        elif status != "ok":
            error = "当前阅读资料不可读取，请重新选择。"
        truncated = bool(result.get("truncated"))
        return PreparedKnowledge(KnowledgeContext(content, tuple(hits), truncated), (), status, error)

    # ── 语义知识关联 ───────────────────────────────────────────

    def associate(
        self, question: str, *, project_id: int | None = None, limit: int = 4
    ) -> list[dict[str, Any]]:
        """基于当前问题的知识库语义关联；没有匹配教材也能正常回答。"""
        result = self.search(question, limit=limit, project_id=project_id, mode="discover")
        links = []
        seen = set()
        for hit in result["items"]:
            target = hit["target"]
            key = (target.get("topic_id"), target.get("section_id"))
            if key in seen:
                continue
            seen.add(key)
            links.append(
                {
                    "topic_id": target.get("topic_id"),
                    "section_id": target.get("section_id"),
                    "section_title": target.get("section_title"),
                    "title": target.get("title"),
                    "version": target.get("version"),
                    "href": target.get("href"),
                    "kind": hit.get("kind", "textbook"),
                    "summary": hit.get("summary", ""),
                    "source_type": hit.get("source_type", ""),
                }
            )
            if len(links) >= limit:
                break
        return links
