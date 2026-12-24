"""用户认知记录 API：查看、修改、删除与语义召回；不把阅读当成掌握。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from codeinsight.api.errors import ApiFailure, bad_request
from codeinsight.api.kb import open_knowledge_conn
from codeinsight.cognitive.embedding.siliconflow import SiliconFlowEmbedder
from codeinsight.cognitive.knowledge import cognition

router = APIRouter(tags=["cognition"])


class CognitionIn(BaseModel):
    category: str = "custom"
    summary: str = Field(min_length=1, max_length=400)
    detail: str = Field(default="", max_length=2000)
    key: str | None = Field(default=None, max_length=160)
    project_id: int | None = None
    weight: float = 1.0
    metadata: dict[str, Any] | None = None


class CognitionUpdateIn(BaseModel):
    category: str | None = None
    summary: str | None = Field(default=None, max_length=400)
    detail: str | None = Field(default=None, max_length=2000)
    weight: float | None = None
    metadata: dict[str, Any] | None = None


def _check_project(conn, project_id: int | None) -> None:
    if project_id is None:
        return
    if conn.execute("SELECT 1 FROM project WHERE id = ?", (project_id,)).fetchone() is None:
        raise ApiFailure(status_code=404, code="not_found", title="项目不存在")


@router.get("/cognition")
def list_cognition(
    project_id: int | None = None,
    category: str | None = None,
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    conn = open_knowledge_conn()
    try:
        items = cognition.list_records(
            conn, project_id=project_id, category=category, limit=limit
        )
        return {
            "items": items,
            "total": len(items),
            "categories": [
                {"id": key, "label": cognition.CATEGORY_LABELS[key]} for key in cognition.CATEGORIES
            ],
            "preference_summary": cognition.preference_summary(
                [item for item in items if item.get("category") in {"preference", "obstacle"}][:4]
            ),
        }
    finally:
        conn.close()


@router.get("/cognition/search")
def search_cognition(
    q: str = "",
    project_id: int | None = None,
    limit: int = Query(default=6, ge=1, le=20),
) -> dict[str, Any]:
    conn = open_knowledge_conn()
    try:
        embedder = SiliconFlowEmbedder()
        items = cognition.search_records(
            conn, q, project_id=project_id, embedder=embedder, limit=limit
        )
        return {"items": items, "total": len(items)}
    finally:
        conn.close()


@router.post("/cognition")
def add_cognition(body: CognitionIn) -> dict[str, Any]:
    conn = open_knowledge_conn()
    try:
        _check_project(conn, body.project_id)
        metadata = {"source": "user_manual", **(body.metadata or {})}
        try:
            record = cognition.upsert_record(
                conn,
                category=body.category,
                summary=body.summary,
                detail=body.detail,
                key=body.key,
                project_id=body.project_id,
                metadata=metadata,
                weight=body.weight,
                embedder=SiliconFlowEmbedder(),
            )
        except ValueError as exc:
            raise bad_request(str(exc)) from None
        return {"record": record}
    finally:
        conn.close()


@router.put("/cognition/{record_id}")
def update_cognition(record_id: int, body: CognitionUpdateIn) -> dict[str, Any]:
    conn = open_knowledge_conn()
    try:
        row = conn.execute("SELECT * FROM user_cognition WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            raise ApiFailure(status_code=404, code="not_found", title="认知记录不存在")
        existing = cognition._public(row)
        category = body.category if body.category is not None else existing["category"]
        if category not in cognition.CATEGORIES:
            raise bad_request("category 不在允许的分类中。")
        summary = (body.summary if body.summary is not None else existing["summary"]).strip()
        if not summary:
            raise bad_request("摘要不能为空。")
        detail = body.detail if body.detail is not None else existing["detail"]
        weight = body.weight if body.weight is not None else float(existing.get("weight") or 1.0)
        metadata = {
            **existing.get("metadata", {}),
            **(body.metadata or {}),
            "source": "user_manual",
            "legacy_unverified": False,
        }
        record = cognition.upsert_record(
            conn,
            category=category,
            summary=summary,
            detail=detail,
            key=existing.get("key"),
            project_id=existing.get("project_id"),
            evidence=existing.get("evidence"),
            metadata=metadata,
            weight=weight,
            record_id=record_id,
            embedder=SiliconFlowEmbedder(),
        )
        return {"record": record}
    finally:
        conn.close()


@router.delete("/cognition/{record_id}")
def delete_cognition(record_id: int) -> dict[str, Any]:
    conn = open_knowledge_conn()
    try:
        if not cognition.delete_record(conn, record_id):
            raise ApiFailure(status_code=404, code="not_found", title="认知记录不存在")
        return {"deleted": True, "id": record_id}
    finally:
        conn.close()
