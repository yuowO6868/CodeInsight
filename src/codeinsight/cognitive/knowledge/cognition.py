"""轻量用户认知记录：可查看、修改、删除；不把阅读等同于掌握。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Sequence
from typing import Any

import numpy as np

CATEGORIES = (
    "background",
    "preference",
    "research",
    "goal",
    "explored_project",
    "explored_tech",
    "obstacle",
    "interest",
    "saved_topic",
    "learning_history",
    "reading_history",
    "expression_request",
    "custom",
)
CATEGORY_LABELS = {
    "background": "用户背景",
    "preference": "解释偏好",
    "research": "研究方向",
    "goal": "长期目标",
    "explored_project": "探索过的项目",
    "explored_tech": "探索过的技术",
    "obstacle": "历史理解难点",
    "interest": "关注方向",
    "saved_topic": "保存的知识专题",
    "learning_history": "学习历史",
    "reading_history": "阅读与收藏记录",
    "expression_request": "当前表达需求",
    "custom": "个人记录",
}
CORE_PROFILE_CATEGORIES = ("background", "preference", "research", "goal", "interest")
EXPLORATION_CATEGORIES = (
    "explored_project",
    "explored_tech",
    "obstacle",
    "saved_topic",
    "learning_history",
    "reading_history",
    "expression_request",
    "custom",
)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _normalize_key(value: str) -> str:
    return " ".join(value.strip().lower().split())[:120] or _hash(value)


def _loads(raw: Any, fallback: Any) -> Any:
    try:
        value = json.loads(raw or "null")
        return fallback if value is None else value
    except (TypeError, ValueError):
        return fallback


def _public(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    item["evidence"] = _loads(item.pop("evidence_json", "[]"), [])
    item["metadata"] = _loads(item.pop("metadata_json", "{}"), {})
    item["category_label"] = CATEGORY_LABELS.get(str(item.get("category")), str(item.get("category")))
    return item


def _embedding(conn: sqlite3.Connection, cognition_id: int, text: str, embedder: Any) -> None:
    if embedder is None or not getattr(embedder, "enabled", False):
        return
    try:
        vectors = embedder.encode([text])
        if not vectors:
            return
        vec = np.asarray(vectors[0], dtype=np.float32)
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec = vec / norm
        conn.execute(
            "INSERT INTO user_cognition_embedding(cognition_id, model_id, vec, text_sha256) VALUES (?,?,?,?) "
            "ON CONFLICT(cognition_id) DO UPDATE SET model_id=excluded.model_id, vec=excluded.vec, text_sha256=excluded.text_sha256",
            (cognition_id, embedder.model_id, vec.astype("<f4").tobytes(), _hash(text)),
        )
    except Exception:  # noqa: BLE001 —— 画像向量失败不影响记录保存
        pass


def upsert_record(
    conn: sqlite3.Connection,
    *,
    category: str,
    summary: str,
    detail: str = "",
    key: str | None = None,
    project_id: int | None = None,
    evidence: Sequence[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
    weight: float = 1.0,
    record_id: int | None = None,
    embedder: Any = None,
) -> dict[str, Any]:
    summary = summary.strip()
    if not summary:
        raise ValueError("认知记录摘要不能为空")
    if category not in CATEGORIES:
        raise ValueError(f"category 只能是：{', '.join(CATEGORIES)}")
    norm_key = _normalize_key(key or summary)
    project_key = int(project_id) if project_id is not None else 0
    if record_id is not None:
        existing = conn.execute("SELECT * FROM user_cognition WHERE id = ?", (record_id,)).fetchone()
        if existing is None:
            raise ValueError("认知记录不存在")
        merged_evidence = list(_loads(existing["evidence_json"], []))
        for item in evidence or []:
            if item not in merged_evidence:
                merged_evidence.append(item)
        merged_meta = {**_loads(existing["metadata_json"], {}), **(metadata or {})}
        conn.execute(
            "UPDATE user_cognition SET category=?, key=?, summary=?, detail=?, project_id=?, project_key=?, "
            "evidence_json=?, metadata_json=?, weight=?, updated_at=datetime('now') WHERE id = ?",
            (
                category,
                norm_key,
                summary,
                detail,
                project_id,
                project_key,
                json.dumps(merged_evidence, ensure_ascii=False),
                json.dumps(merged_meta, ensure_ascii=False),
                float(weight),
                record_id,
            ),
        )
        saved_id = int(record_id)
    else:
        existing = conn.execute(
            "SELECT * FROM user_cognition WHERE project_key = ? AND category = ? AND key = ?",
            (project_key, category, norm_key),
        ).fetchone()
        if existing is not None:
            merged_evidence = list(_loads(existing["evidence_json"], []))
            for item in evidence or []:
                if item not in merged_evidence:
                    merged_evidence.append(item)
            merged_meta = {**_loads(existing["metadata_json"], {}), **(metadata or {})}
            conn.execute(
                "UPDATE user_cognition SET summary=?, detail=CASE WHEN ?<>'' THEN ? ELSE detail END, "
                "evidence_json=?, metadata_json=?, weight=weight+?, updated_at=datetime('now') WHERE id = ?",
                (
                    summary,
                    detail,
                    detail,
                    json.dumps(merged_evidence, ensure_ascii=False),
                    json.dumps(merged_meta, ensure_ascii=False),
                    max(0.0, float(weight) - 1.0),
                    int(existing["id"]),
                ),
            )
            saved_id = int(existing["id"])
        else:
            cursor = conn.execute(
                "INSERT INTO user_cognition(project_id, project_key, category, key, summary, detail, "
                "evidence_json, metadata_json, weight) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    project_id,
                    project_key,
                    category,
                    norm_key,
                    summary,
                    detail,
                    json.dumps(list(evidence or []), ensure_ascii=False),
                    json.dumps(metadata or {}, ensure_ascii=False),
                    float(weight),
                ),
            )
            saved_id = int(cursor.lastrowid)
    _embedding(conn, saved_id, f"{CATEGORY_LABELS.get(category, category)}\n{summary}\n{detail}", embedder)
    conn.commit()
    row = conn.execute("SELECT * FROM user_cognition WHERE id = ?", (saved_id,)).fetchone()
    assert row is not None
    return _public(row)


def list_records(
    conn: sqlite3.Connection, *, project_id: int | None = None, category: str | None = None, limit: int = 200
) -> list[dict[str, Any]]:
    where = ["(project_id IS NULL OR ? IS NULL OR project_id = ?)"]
    params: list[Any] = [project_id, project_id]
    if category:
        where.append("category = ?")
        params.append(category)
    params.append(limit)
    rows = conn.execute(
        f"SELECT * FROM user_cognition WHERE {' AND '.join(where)} ORDER BY updated_at DESC, id DESC LIMIT ?",
        params,
    ).fetchall()
    return [_public(row) for row in rows]


def delete_record(conn: sqlite3.Connection, record_id: int) -> bool:
    cursor = conn.execute("DELETE FROM user_cognition WHERE id = ?", (record_id,))
    conn.commit()
    return cursor.rowcount > 0


def search_records(
    conn: sqlite3.Connection,
    query: str,
    *,
    project_id: int | None = None,
    embedder: Any = None,
    limit: int = 4,
    min_semantic: float = 0.0,
) -> list[dict[str, Any]]:
    """语义 + 关键词召回；低相似度不召回，没有匹配时返回空结果。"""
    rows = conn.execute(
        "SELECT * FROM user_cognition WHERE (project_id IS NULL OR ? IS NULL OR project_id = ?) "
        "ORDER BY updated_at DESC LIMIT 200",
        (project_id, project_id),
    ).fetchall()
    # 迁移标记的旧低质量自动记录不参与召回；用户手动修正后标记会清除。
    rows = [row for row in rows if not (json.loads(row["metadata_json"] or "{}") or {}).get("legacy_unverified")]
    if not rows:
        return []
    records = {int(row["id"]): row for row in rows}
    scores: dict[int, float] = {}
    lexical_hits: set[int] = set()
    if query.strip():
        from codeinsight.cognitive.retrieval.tokenizer import split_identifiers

        phrase = " ".join(query.strip().lower().split())
        words = [w.lower() for w in split_identifiers(query.strip()) if len(w.strip()) >= 2]
        words = list(dict.fromkeys(words))[:24]
        for row in rows:
            haystack = f"{row['summary']} {row['detail']} {row['category']} {row['key']}".lower()
            cid = int(row["id"])
            if len(phrase) >= 2 and phrase in haystack:
                scores[cid] = scores.get(cid, 0.0) + 0.75
                lexical_hits.add(cid)
            for word in words:
                if word and word in haystack:
                    scores[cid] = scores.get(cid, 0.0) + 0.4
                    lexical_hits.add(cid)
    semantic: dict[int, float] = {}
    if query.strip() and embedder is not None and getattr(embedder, "enabled", False):
        try:
            vectors = embedder.encode([query])
            if vectors:
                q = np.asarray(vectors[0], dtype=np.float32)
                qn = np.linalg.norm(q)
                if qn > 0:
                    q = q / qn
                for row in conn.execute(
                    "SELECT cognition_id, vec FROM user_cognition_embedding WHERE model_id = ?",
                    (embedder.model_id,),
                ).fetchall():
                    cid = int(row["cognition_id"])
                    if cid not in records:
                        continue
                    vec = np.frombuffer(row["vec"], dtype="<f4")
                    if vec.shape == q.shape:
                        score = float(vec @ q)
                        semantic[cid] = score
                        if score >= min_semantic:
                            scores[cid] = scores.get(cid, 0.0) + score * 2.0
        except Exception:  # noqa: BLE001 —— 降级到词面召回
            pass
    if not query.strip():
        ordered = [int(row["id"]) for row in rows[:limit]]
    else:
        if not scores:
            return []
        ordered = sorted(scores, key=lambda cid: -scores[cid])[:limit]
    result = []
    for cid in ordered:
        item = _public(records[cid])
        item["score"] = round(scores.get(cid, 0.0), 4)
        item["match"] = {
            "keyword": cid in lexical_hits,
            "semantic": round(semantic.get(cid, 0.0), 4),
        }
        result.append(item)
    return result


def _embed_rows(conn: sqlite3.Connection, record_ids: Sequence[int], embedder: Any) -> None:
    """一次批量编码多条认知记录；失败静默，不影响记录保存。"""
    ids = list(dict.fromkeys(int(i) for i in record_ids))
    if not ids or embedder is None or not getattr(embedder, "enabled", False):
        return
    try:
        marks = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT * FROM user_cognition WHERE id IN ({marks}) ORDER BY id", ids
        ).fetchall()
        texts = [
            "\n".join(
                (
                    str(CATEGORY_LABELS.get(str(row["category"]), str(row["category"]))),
                    str(row["summary"]),
                    str(row["detail"] or ""),
                )
            )
            for row in rows
        ]
        vectors = embedder.encode(texts)
        if not vectors or len(vectors) != len(rows):
            return
        for row, raw in zip(rows, vectors, strict=True):
            vec = np.asarray(raw, dtype=np.float32)
            norm = np.linalg.norm(vec)
            if norm > 0:
                vec = vec / norm
            conn.execute(
                "INSERT INTO user_cognition_embedding(cognition_id, model_id, vec, text_sha256) VALUES (?,?,?,?) "
                "ON CONFLICT(cognition_id) DO UPDATE SET model_id=excluded.model_id, vec=excluded.vec, text_sha256=excluded.text_sha256",
                (
                    int(row["id"]),
                    embedder.model_id,
                    vec.astype("<f4").tobytes(),
                    _hash(str(row["summary"]) + str(row["detail"])),
                ),
            )
    except Exception:  # noqa: BLE001 —— 向量失败只降级到关键词召回
        return


_PURE_STYLE = re.compile(
    r"^(?:请|帮我|麻烦|再|还是|能不能|可以|换)?\s*(?:画图|画个图|示意图|流程图|用表|用表格|表格|"
    r"举个例子|举例|简单一点|简单点|详细一点|详细点|继续深入|展开讲|听不懂|看不懂|没听懂|没看懂|"
    r"换种说法|换一种说法|用图说明|用表说明|画图示意)",
    re.I,
)


def core_profile_records(
    conn: sqlite3.Connection, *, project_id: int | None = None, limit: int = 8
) -> list[dict[str, Any]]:
    """稳定核心画像：背景、解释偏好、研究方向、长期目标；不包含探索记忆。"""
    marks = ",".join("?" for _ in CORE_PROFILE_CATEGORIES)
    rows = conn.execute(
        f"SELECT * FROM user_cognition WHERE category IN ({marks}) "
        "AND (project_id IS NULL OR ? IS NULL OR project_id = ?) "
        "ORDER BY weight DESC, updated_at DESC LIMIT ?",
        (*CORE_PROFILE_CATEGORIES, project_id, project_id, limit),
    ).fetchall()
    result = []
    for row in rows:
        item = _public(row)
        meta = item.get("metadata") or {}
        if meta.get("legacy_unverified"):
            continue
        result.append(item)
    return result[:limit]


def record_turn(
    conn: sqlite3.Connection,
    *,
    project_id: int,
    project_name: str,
    question: str,
    answer: Any,
    embedder: Any = None,
    conversation_id: str = "",
    reading_context: dict[str, Any] | None = None,
) -> None:
    """程序只自动记录明确的用户行为；核心画像与障碍由主模型通过记忆工具维护。"""
    saved_ids: list[int] = []
    try:

        def remember(**kwargs: Any) -> None:
            saved_ids.append(int(upsert_record(conn, **kwargs)["id"]))

        text = str(question or "").strip()
        response_kind = str(getattr(answer, "response_kind", "answer"))
        intent = str(getattr(answer, "followup_intent", "") or "")

        remember(
            category="explored_project",
            key=f"project-{project_id}",
            summary=f"探索过项目「{project_name}」",
            detail=text[:240],
            project_id=project_id,
            metadata={"source": "user_question", "project_name": project_name},
            weight=1.0,
        )
        # 算法自动记录实际探索主题（仅来自用户新提问，不记录追问、自动推荐或模型提到的概念）。
        if (
            text
            and not intent
            and response_kind == "answer"
            and len(text) >= 4
            and not _PURE_STYLE.match(text)
        ):
            remember(
                category="explored_tech",
                key=f"theme-{_hash(' '.join(text.lower().split()))}",
                summary=text[:140],
                detail="用户在提问中主动关注的主题。",
                project_id=project_id,
                metadata={"source": "user_question", "conversation_id": conversation_id},
                weight=0.8,
            )
        # 用户实际打开/停留在阅读目标（显式阅读上下文且读取成功）才记录阅读历史。
        if (
            isinstance(reading_context, dict)
            and reading_context.get("kind") == "knowledge"
            and getattr(answer, "reading_status", "") == "ok"
        ):
            target = None
            for source in getattr(answer, "knowledge_sources", []) or []:
                candidate = source.get("target") if isinstance(source, dict) else None
                if isinstance(candidate, dict) and candidate.get("topic_id"):
                    target = candidate
                    break
            topic_id = str((target or {}).get("topic_id") or reading_context.get("topic_id") or "")
            title = str(
                (target or {}).get("title")
                or reading_context.get("title")
                or topic_id
                or "知识资料"
            )
            if topic_id:
                remember(
                    category="reading_history",
                    key=topic_id,
                    summary=f"阅读过：{title}",
                    detail=str(reading_context.get("section_title") or ""),
                    project_id=project_id,
                    metadata={
                        "source": "explicit_reading",
                        "action": "read",
                        "topic_id": topic_id,
                        "href": (target or {}).get("href", f"/learn/{topic_id}"),
                        "conversation_id": conversation_id,
                    },
                    weight=0.8,
                )
        if saved_ids and embedder is not None:
            _embed_rows(conn, saved_ids, embedder)
            conn.commit()
    except (sqlite3.Error, ValueError, TypeError):
        return


def preference_summary(records: Sequence[dict[str, Any]]) -> str:
    """把偏好/障碍压缩成给模型的一句背景提示，避免把原始记录变成指令。"""
    lines = []
    for record in records:
        label = record.get("category_label") or record.get("category")
        lines.append(f"- {label}：{record.get('summary', '')} {record.get('detail', '')}".strip())
    return "\n".join(lines)
