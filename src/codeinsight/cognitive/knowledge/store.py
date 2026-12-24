"""统一知识库存储：项目专题、参考资料、分块/向量检索与网页缓存。

内置教材仍由 `LearningLibrary` 从文件资产只读加载；本模块只负责用户可生成、
可导入、可收藏的数据库资产。两者在服务层合并为同一套目录、检索和阅读入口。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np

from codeinsight.cognitive.retrieval.tokenizer import split_identifiers

_HEADING = re.compile(r"^##\s+(.+?)(?:\s*\{#([a-zA-Z0-9_-]+)\})?\s*$")
_FENCE = "```"


def content_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plain_snippet(text: str, limit: int = 180) -> str:
    """给发现结果用的纯文本摘要，不把 Markdown 标记原样塞给用户。"""
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*\d+[.)]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\s*\{#[A-Za-z0-9_-]+\}", "", text)
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def parse_sections(body: str, *, default_title: str = "正文") -> list[dict[str, Any]]:
    """按二级标题拆章节；兼容 `## 标题 {#anchor}`，否则生成稳定顺序 ID。

    代码围栏里的 `##` 不会被当作章节标题。没有二级标题时整篇作为一节。
    """
    lines = body.splitlines()
    sections: list[dict[str, Any]] = []
    current_title = default_title
    current_id: str | None = None
    buffer: list[str] = []
    in_fence = False
    used: set[str] = set()

    def flush() -> None:
        nonlocal buffer, current_id
        content = "\n".join(buffer).strip()
        if current_id is None and not content and not sections:
            buffer = []
            return
        if current_id is None:
            return
        sections.append(
            {"section_id": current_id, "title": current_title, "content": content, "ordinal": len(sections)}
        )
        buffer = []

    for line in lines:
        if line.strip().startswith(_FENCE):
            in_fence = not in_fence
            buffer.append(line)
            continue
        match = None if in_fence else _HEADING.match(line)
        if match:
            # 文章开头可能有一段导语；首节未建立前保留在 overview 中。
            if current_id is None and any(part.strip() for part in buffer):
                current_title = "概览"
                current_id = "overview"
                used.add(current_id)
                flush()
            else:
                flush()
            title = match[1].strip()
            candidate = match[2] or f"sec-{len(sections) + 1}"
            if candidate in used:
                candidate = f"sec-{len(sections) + 1}"
            used.add(candidate)
            current_title = title
            current_id = candidate
            continue
        buffer.append(line)
    if current_id is not None or any(part.strip() for part in buffer):
        if current_id is None:
            current_id = "overview"
            if current_title == "正文":
                current_title = default_title
        flush()
    if not sections:
        sections.append(
            {"section_id": "overview", "title": default_title, "content": body.strip(), "ordinal": 0}
        )
    # 去掉空导语节（仅空白）
    compact = [s for s in sections if s["content"].strip() or len(sections) == 1]
    for ordinal, section in enumerate(compact):
        section["ordinal"] = ordinal
    return compact


def _chunks(section: dict[str, Any], max_chars: int = 1200) -> list[str]:
    """长章节按段落切块；块和章节来源保持一致，不跨章节拼接。"""
    content = section["content"].strip()
    if len(content) <= max_chars:
        return [content] if content else []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    chunks: list[str] = []
    buffer = ""
    for paragraph in paragraphs:
        candidate = f"{buffer}\n\n{paragraph}".strip() if buffer else paragraph
        if buffer and len(candidate) > max_chars:
            chunks.append(buffer)
            buffer = paragraph
        else:
            buffer = candidate
        while len(buffer) > max_chars:
            chunks.append(buffer[:max_chars])
            buffer = buffer[max_chars:]
    if buffer:
        chunks.append(buffer)
    return chunks


def _token_text(text: str) -> str:
    return " ".join(split_identifiers(text))


def _register_embedding_model(conn: sqlite3.Connection, embedder: Any) -> None:
    model_id = getattr(embedder, "model_id", "")
    if not model_id:
        return
    conn.execute(
        "INSERT OR IGNORE INTO embedding_model(model_id, provider, dim, space) VALUES (?,?,?, 'cosine')",
        (model_id, "knowledge", int(getattr(embedder, "dim", 0))),
    )


def reindex_item(
    conn: sqlite3.Connection, item_id: int, *, embedder: Any = None, persist: bool = True
) -> int:
    """按最新正文重建章节、检索块与可选向量；返回块数。"""
    row = conn.execute(
        "SELECT title, summary, body, content_sha256 FROM knowledge_item WHERE id = ?", (item_id,)
    ).fetchone()
    if row is None:
        return 0
    title, summary, body = str(row[0]), str(row[1] or ""), str(row[2] or "")
    digest = content_digest(body)
    conn.execute(
        "UPDATE knowledge_item SET content_sha256 = ?, updated_at = datetime('now') WHERE id = ?",
        (digest, item_id),
    )
    conn.execute("DELETE FROM knowledge_section WHERE item_id = ?", (item_id,))
    conn.execute("DELETE FROM knowledge_chunk WHERE item_id = ?", (item_id,))
    sections = parse_sections(body, default_title=title)
    for section in sections:
        conn.execute(
            "INSERT INTO knowledge_section(item_id, section_id, ordinal, title, content) VALUES (?,?,?,?,?)",
            (item_id, section["section_id"], section["ordinal"], section["title"], section["content"]),
        )
        for ordinal, chunk in enumerate(_chunks(section)):
            token_text = _token_text(
                f"{title} {summary} {section['title']} {chunk}"
            )
            conn.execute(
                "INSERT INTO knowledge_chunk(item_id, section_id, ordinal, title, content, token_text, content_sha256) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    item_id,
                    section["section_id"],
                    ordinal,
                    section["title"],
                    chunk,
                    token_text,
                    content_digest(chunk),
                ),
            )
    chunk_rows = conn.execute(
        "SELECT id, title, content, content_sha256 FROM knowledge_chunk WHERE item_id = ? ORDER BY id",
        (item_id,),
    ).fetchall()
    if embedder is not None and getattr(embedder, "enabled", False) and chunk_rows:
        try:
            texts = [f"{title}\n{row[1]}\n{row[2]}" for row in chunk_rows]
            vectors = embedder.encode(texts)
            if vectors and len(vectors) == len(chunk_rows):
                _register_embedding_model(conn, embedder)
                model_id = embedder.model_id
                matrix = np.asarray(vectors, dtype=np.float32)
                norms = np.linalg.norm(matrix, axis=1, keepdims=True)
                norms[norms == 0] = 1
                matrix = matrix / norms
                for row, vec in zip(chunk_rows, matrix, strict=True):
                    conn.execute(
                        "INSERT INTO knowledge_embedding(chunk_id, model_id, vec, text_sha256) VALUES (?,?,?,?) "
                        "ON CONFLICT(chunk_id, model_id) DO UPDATE SET vec=excluded.vec, text_sha256=excluded.text_sha256",
                        (int(row[0]), model_id, vec.astype("<f4").tobytes(), str(row[3])),
                    )
        except Exception:  # noqa: BLE001 —— 向量失败只降级到 FTS，不影响资料保存
            pass
    if persist:
        conn.commit()
    return len(chunk_rows)


def public_id(kind: str, item_id: int) -> str:
    return f"{kind}-{item_id}"


def parse_public_id(value: str) -> tuple[str, int] | None:
    match = re.fullmatch(r"(topic|reference)-(\d+)", str(value or "").strip())
    if not match:
        return None
    return match.group(1), int(match.group(2))


def get_item(conn: sqlite3.Connection, item_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM knowledge_item WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["metadata"] = _loads(item.pop("metadata_json", "{}"), {})
    item["sources"] = _loads(item.pop("sources_json", "[]"), [])
    sections = conn.execute(
        "SELECT section_id, ordinal, title, content FROM knowledge_section WHERE item_id = ? ORDER BY ordinal, id",
        (item_id,),
    ).fetchall()
    item["sections"] = [dict(section) for section in sections]
    if not item["sections"] and item.get("body"):
        item["sections"] = parse_sections(str(item["body"]), default_title=str(item["title"]))
    item["public_id"] = public_id(str(item["kind"]), int(item["id"]))
    item["href"] = f"/learn/{item['public_id']}"
    return item


def get_item_by_public_id(conn: sqlite3.Connection, value: str) -> dict[str, Any] | None:
    parsed = parse_public_id(value)
    if parsed is None:
        return None
    kind, item_id = parsed
    item = get_item(conn, item_id)
    if item is None or item["kind"] != kind:
        return None
    return item


def _loads(raw: Any, fallback: Any) -> Any:
    try:
        value = json.loads(raw or "null")
        return fallback if value is None else value
    except (TypeError, ValueError):
        return fallback


def list_items(
    conn: sqlite3.Connection,
    *,
    kind: str | None = None,
    project_id: int | None = None,
    q: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    where = ["1=1"]
    params: list[Any] = []
    if kind:
        where.append("kind = ?")
        params.append(kind)
    if project_id is not None:
        where.append("(project_id IS NULL OR project_id = ?)")
        params.append(project_id)
    if q.strip():
        like = f"%{q.strip()}%"
        where.append("(title LIKE ? OR summary LIKE ? OR body LIKE ?)")
        params.extend([like, like, like])
    params.append(limit)
    rows = conn.execute(
        f"SELECT * FROM knowledge_item WHERE {' AND '.join(where)} ORDER BY updated_at DESC, id DESC LIMIT ?",
        params,
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["metadata"] = _loads(item.pop("metadata_json", "{}"), {})
        item["sources"] = _loads(item.pop("sources_json", "[]"), [])
        item["public_id"] = public_id(str(item["kind"]), int(item["id"]))
        item["href"] = f"/learn/{item['public_id']}"
        count = conn.execute(
            "SELECT COUNT(*) FROM knowledge_section WHERE item_id = ?", (item["id"],)
        ).fetchone()[0]
        item["section_count"] = int(count)
        result.append(item)
    return result


def upsert_item(
    conn: sqlite3.Connection,
    *,
    kind: str,
    title: str,
    summary: str = "",
    body: str = "",
    source_type: str = "",
    source_url: str = "",
    project_id: int | None = None,
    metadata: dict[str, Any] | None = None,
    sources: Sequence[dict[str, Any]] | None = None,
    item_id: int | None = None,
    append: bool = False,
    embedder: Any = None,
) -> dict[str, Any]:
    title = title.strip()
    if not title:
        raise ValueError("标题不能为空")
    if kind not in {"topic", "reference"}:
        raise ValueError("kind 只能是 topic 或 reference")
    meta = dict(metadata or {})
    source_list = list(sources or [])
    project_key = int(project_id) if project_id is not None else None
    head_commit: str | None = None
    index_epoch: int | None = None
    if project_key is not None:
        state = conn.execute(
            "SELECT head_commit, index_epoch FROM repo_state WHERE project_id = ?", (project_key,)
        ).fetchone()
        if state is not None:
            head_commit = state[0]
            index_epoch = state[1]
    if item_id is not None:
        existing = get_item(conn, int(item_id))
        if existing is None:
            raise ValueError("知识条目不存在")
        new_body = str(existing["body"]) + ("\n\n" + body.strip() if append and body.strip() else "") if append else body
        new_summary = summary.strip() if summary.strip() else str(existing["summary"])
        conn.execute(
            "UPDATE knowledge_item SET title=?, summary=?, body=?, source_type=?, source_url=?, "
            "project_id=?, head_commit=?, index_epoch=?, metadata_json=?, sources_json=?, updated_at=datetime('now') "
            "WHERE id = ?",
            (
                title or existing["title"],
                new_summary,
                new_body,
                source_type or existing.get("source_type", ""),
                source_url or existing.get("source_url", ""),
                project_key if project_key is not None else existing.get("project_id"),
                head_commit if project_key is not None else existing.get("head_commit"),
                index_epoch if project_key is not None else existing.get("index_epoch"),
                json.dumps({**existing.get("metadata", {}), **meta}, ensure_ascii=False),
                json.dumps(source_list or existing.get("sources", []), ensure_ascii=False),
                item_id,
            ),
        )
        saved_id = int(item_id)
    else:
        cursor = conn.execute(
            "INSERT INTO knowledge_item(kind,title,summary,body,source_type,source_url,project_id,head_commit,index_epoch,"
            "metadata_json,sources_json,content_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                kind,
                title,
                summary.strip(),
                body,
                source_type,
                source_url,
                project_key,
                head_commit,
                index_epoch,
                json.dumps(meta, ensure_ascii=False),
                json.dumps(source_list, ensure_ascii=False),
                content_digest(body),
            ),
        )
        saved_id = int(cursor.lastrowid)
    reindex_item(conn, saved_id, embedder=embedder, persist=False)
    conn.commit()
    item = get_item(conn, saved_id)
    assert item is not None
    return item


def delete_item(conn: sqlite3.Connection, item_id: int) -> bool:
    cursor = conn.execute("DELETE FROM knowledge_item WHERE id = ?", (item_id,))
    conn.commit()
    return cursor.rowcount > 0


def _fts_query(tokens: Iterable[str]) -> str:
    unique: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        token = token.strip().lower().replace('"', "")
        if len(token) < 2 or token in seen:
            continue
        seen.add(token)
        unique.append(token)
        if len(unique) >= 16:
            break
    return " OR ".join(f'"{token}"' for token in unique)


_SEMANTIC_MIN = 0.42
_VALID_SCOPES = {"all", "project", "global"}


def _norm_text(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", value or "").casefold()


def _scope_filter(
    *, kinds: Sequence[str] | None, project_id: int | None, scope: str
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if kinds:
        clauses.append("i.kind IN (" + ",".join("?" for _ in kinds) + ")")
        params.extend(kinds)
    scope = scope if scope in _VALID_SCOPES else "all"
    if scope == "project":
        if project_id is None:
            clauses.append("1=0")
        else:
            clauses.append("i.project_id = ?")
            params.append(project_id)
    elif scope == "global":
        clauses.append("i.project_id IS NULL")
    elif project_id is not None:
        clauses.append("(i.project_id IS NULL OR i.project_id = ?)")
        params.append(project_id)
    return ((" AND " + " AND ".join(clauses)) if clauses else ""), params


def search_db(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int = 8,
    embedder: Any = None,
    kinds: Sequence[str] | None = None,
    project_id: int | None = None,
    mode: str = "discover",
    scope: str = "all",
) -> list[dict[str, Any]]:
    """统一知识库 FTS + 精确术语/标题 + 可选向量混合检索；返回章节级去重命中。"""
    if not query.strip():
        return []
    tokens = split_identifiers(query.strip())
    q_norm = _norm_text(query)
    q_tokens = [t for t in dict.fromkeys(t.lower() for t in tokens) if len(t) >= 2][:16]
    fts = _fts_query(tokens)
    kind_filter, kind_params = _scope_filter(kinds=kinds, project_id=project_id, scope=scope)

    select_cols = (
        "c.id AS chunk_id, c.item_id, c.section_id, c.title AS section_title, c.content, "
        "i.kind, i.title, i.summary, i.source_type, i.source_url, i.project_id, i.metadata_json, "
        "i.sources_json, i.body"
    )
    entries: dict[int, dict[str, Any]] = {}

    def consider(row: sqlite3.Row, *, keyword: bool) -> None:
        chunk_id = int(row["chunk_id"])
        item = entries.get(chunk_id)
        if item is None:
            item = {
                "row": row,
                "keyword": False,
                "title": False,
                "semantic": None,
                "bm25_rank": None,
                "dense_rank": None,
            }
            entries[chunk_id] = item
        if keyword:
            item["keyword"] = True
        title_norm = _norm_text(str(row["title"]))
        section_norm = _norm_text(str(row["section_title"] or ""))
        if q_norm and (
            q_norm == title_norm
            or q_norm in title_norm
            or q_norm == section_norm
            or q_norm in section_norm
        ):
            item["title"] = True
        if q_tokens and any(t in title_norm or t in section_norm for t in q_tokens):
            item["title"] = True

    bm25_rows: list[sqlite3.Row] = []
    if fts:
        try:
            bm25_rows = conn.execute(
                f"SELECT {select_cols}, bm25(knowledge_fts) AS bm25_rank "
                "FROM knowledge_fts JOIN knowledge_chunk c ON c.id = knowledge_fts.rowid "
                "JOIN knowledge_item i ON i.id = c.item_id "
                f"WHERE knowledge_fts MATCH ?{kind_filter} ORDER BY bm25(knowledge_fts) LIMIT ?",
                (fts, *kind_params, max(limit * 4, 24)),
            ).fetchall()
        except sqlite3.Error:
            bm25_rows = []
    if not bm25_rows:
        like = f"%{query.strip()}%"
        bm25_rows = conn.execute(
            f"SELECT {select_cols}, 0.0 AS bm25_rank "
            "FROM knowledge_chunk c JOIN knowledge_item i ON i.id = c.item_id "
            f"WHERE (c.content LIKE ? OR i.title LIKE ? OR i.summary LIKE ?){kind_filter} LIMIT ?",
            (like, like, like, *kind_params, max(limit * 4, 24)),
        ).fetchall()
    for row in bm25_rows:
        consider(row, keyword=True)

    # 精确术语/标题匹配单独补入，避免标题精确命中被分词或向量结果淹没。
    if q_norm:
        like = f"%{query.strip()}%"
        try:
            title_rows = conn.execute(
                f"SELECT {select_cols} FROM knowledge_chunk c JOIN knowledge_item i ON i.id = c.item_id "
                f"WHERE (i.title LIKE ? OR i.summary LIKE ? OR i.title = ?){kind_filter} LIMIT ?",
                (like, like, query.strip(), *kind_params, max(limit, 8)),
            ).fetchall()
        except sqlite3.Error:
            title_rows = []
        for row in title_rows:
            consider(row, keyword=False)
        # 同一 item 只在最高分章节保留标题信号，避免标题命中铺满多个章节。
        title_items = {int(row["item_id"]) for row in title_rows}
        for item in entries.values():
            if int(item["row"]["item_id"]) in title_items and item["title"]:
                item["title"] = True

    dense_scores: dict[int, float] = {}
    dense_rows: dict[int, sqlite3.Row] = {}
    if embedder is not None and getattr(embedder, "enabled", False):
        try:
            query_vec = embedder.encode([query])
            if query_vec:
                q = np.asarray(query_vec[0], dtype=np.float32)
                q_norm_val = np.linalg.norm(q)
                if q_norm_val > 0:
                    q = q / q_norm_val
                vector_rows = conn.execute(
                    f"SELECT {select_cols}, e.vec "
                    "FROM knowledge_embedding e JOIN knowledge_chunk c ON c.id = e.chunk_id "
                    "JOIN knowledge_item i ON i.id = c.item_id "
                    f"WHERE e.model_id = ?{kind_filter}",
                    (embedder.model_id, *kind_params),
                ).fetchall()
                for row in vector_rows:
                    vec = np.frombuffer(row["vec"], dtype="<f4")
                    if vec.shape != q.shape:
                        continue
                    score = float(vec @ q)
                    cid = int(row["chunk_id"])
                    if score > dense_scores.get(cid, -1.0):
                        dense_scores[cid] = score
                        dense_rows[cid] = row
                dense_order = sorted(dense_scores, key=lambda cid: -dense_scores[cid])
                for rank, cid in enumerate(dense_order[: max(limit * 4, 24)], 1):
                    score = dense_scores[cid]
                    if cid not in entries and score < _SEMANTIC_MIN:
                        continue
                    row = dense_rows[cid]
                    item = entries.get(cid)
                    if item is None:
                        item = {
                            "row": row,
                            "keyword": False,
                            "title": False,
                            "semantic": None,
                            "bm25_rank": None,
                            "dense_rank": None,
                        }
                        entries[cid] = item
                    item["semantic"] = max(score, item["semantic"] or -1.0)
                    if score >= _SEMANTIC_MIN:
                        item["dense_rank"] = rank
        except Exception:  # noqa: BLE001 —— 向量不可用时保持关键词/标题结果
            pass

    # 语义信号补充到关键词命中（保留原始余弦值供模型判断，不当作置信度）。
    for item in entries.values():
        row = item["row"]
        cid = int(row["chunk_id"])
        if cid in dense_scores:
            item["semantic"] = max(dense_scores[cid], item["semantic"] or -1.0)

    # BM25 行原始排序编号
    bm25_pos = {int(row["chunk_id"]): pos for pos, row in enumerate(bm25_rows, 1)}
    for cid, item in entries.items():
        item["bm25_rank"] = bm25_pos.get(cid)
    ranked = []
    for cid, item in entries.items():
        if not (item["keyword"] or item["title"] or item["semantic"] is not None):
            continue
        if item["semantic"] is not None and item["semantic"] < _SEMANTIC_MIN and not (
            item["keyword"] or item["title"]
        ):
            continue
        score = 0.0
        if item["bm25_rank"] is not None:
            score += 1.0 / (60 + int(item["bm25_rank"]))
        if item["dense_rank"] is not None:
            score += 1.0 / (60 + int(item["dense_rank"]))
        if item["title"]:
            score += 0.03
        if project_id is not None and item["row"]["project_id"] == project_id:
            score += 0.01
        ranked.append((score, cid))
    ranked.sort(key=lambda pair: (-pair[0], pair[1]))

    results: list[dict[str, Any]] = []
    seen_sections: dict[tuple[int, str], dict[str, Any]] = {}
    for score, cid in ranked:
        item = entries[cid]
        row = item["row"]
        section_key = (int(row["item_id"]), str(row["section_id"]))
        if section_key in seen_sections:
            existing = seen_sections[section_key]
            # 章节去重：合并另一块命中的信号，保留最高分块内容。
            existing["relevance"]["keyword"] |= bool(item["keyword"])
            existing["relevance"]["title"] |= bool(item["title"])
            if item["semantic"] is not None:
                prev = existing["relevance"]["semantic"]
                existing["relevance"]["semantic"] = round(
                    max(float(prev or 0.0), float(item["semantic"])), 4
                )
            matched = existing["relevance"]["matched_by"]
            for label, on in (
                ("title", item["title"]),
                ("keyword", item["keyword"]),
                ("semantic", item["semantic"] is not None),
            ):
                if on and label not in matched:
                    matched.append(label)
            continue
        if len(results) >= limit:
            break
        semantic_value = round(float(item["semantic"]), 4) if item["semantic"] is not None else None
        matched_by = [
            label
            for label, on in (
                ("title", bool(item["title"])),
                ("keyword", bool(item["keyword"])),
                ("semantic", semantic_value is not None),
            )
            if on
        ]
        item_public = public_id(str(row["kind"]), int(row["item_id"]))
        metadata = _loads(row["metadata_json"], {})
        relevance = {
            "matched_by": matched_by,
            "title": bool(item["title"]),
            "keyword": bool(item["keyword"]),
            "semantic": semantic_value,
            "project_match": bool(project_id is not None and row["project_id"] == project_id),
        }
        record = {
            "chunk_id": cid,
            "item_id": int(row["item_id"]),
            "kind": str(row["kind"]),
            "source_type": str(row["source_type"] or ""),
            "source_url": str(row["source_url"] or ""),
            "project_id": row["project_id"],
            "public_id": item_public,
            "topic_id": item_public,
            "title": str(row["title"]),
            "summary": str(row["summary"] or ""),
            "section_id": str(row["section_id"]),
            "section_title": str(row["section_title"] or ""),
            "href": f"/learn/{item_public}#{row['section_id']}",
            "snippet": plain_snippet(str(row["content"])),
            "content": str(row["content"]) if mode == "read" else "",
            "metadata": metadata,
            "score": round(score, 6),
            "relevance": relevance,
            "matched_by": matched_by,
        }
        seen_sections[section_key] = record
        results.append(record)
    return results


# ── 网页缓存 ───────────────────────────────────────────────────


def save_web_page(
    conn: sqlite3.Connection,
    *,
    url: str,
    title: str = "",
    content: str = "",
    summary: str = "",
    site_name: str = "",
    published_at: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    conn.execute(
        "INSERT INTO web_page(url,title,content,summary,site_name,published_at,metadata_json,fetched_at) "
        "VALUES (?,?,?,?,?,?,?,datetime('now')) "
        "ON CONFLICT(url) DO UPDATE SET title=excluded.title, content=excluded.content, summary=excluded.summary, "
        "site_name=excluded.site_name, published_at=excluded.published_at, metadata_json=excluded.metadata_json, "
        "fetched_at=datetime('now')",
        (
            url,
            title,
            content,
            summary,
            site_name,
            published_at,
            json.dumps(metadata or {}, ensure_ascii=False),
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM web_page WHERE url = ?", (url,)).fetchone()
    assert row is not None
    item = dict(row)
    item["metadata"] = _loads(item.pop("metadata_json", "{}"), {})
    return item


def get_web_page(
    conn: sqlite3.Connection, *, url: str | None = None, page_id: int | None = None
) -> dict[str, Any] | None:
    if page_id is not None:
        row = conn.execute("SELECT * FROM web_page WHERE id = ?", (int(page_id),)).fetchone()
    elif url:
        row = conn.execute("SELECT * FROM web_page WHERE url = ?", (url,)).fetchone()
    else:
        return None
    if row is None:
        return None
    item = dict(row)
    item["metadata"] = _loads(item.pop("metadata_json", "{}"), {})
    return item
