"""统一知识库 API：基础教材 + 项目专题 + 参考资料共用目录、检索、阅读与引用。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from codeinsight.api.errors import ApiFailure, bad_request
from codeinsight.api.kb import hub_for, library_or_none, open_hub, open_knowledge_conn
from codeinsight.api.knowledge import _prepare_project
from codeinsight.api.projects import connect_db
from codeinsight.cognitive.concepts.learning_models import KnowledgeError
from codeinsight.cognitive.concepts.library_loader import get_learning_library
from codeinsight.cognitive.knowledge import store
from codeinsight.cognitive.knowledge.importer import ImportErrorText, extract_document
from codeinsight.cognitive.knowledge.service import KnowledgeHub
from codeinsight.cognitive.source_targets import attach_targets

router = APIRouter(tags=["learning"])


def _hub_for(conn) -> KnowledgeHub:
    return hub_for(conn)


def _require_project(conn, project_id: int | None) -> None:
    if project_id is None:
        return
    row = conn.execute("SELECT 1 FROM project WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise ApiFailure(
            status_code=404,
            code="not_found",
            title="项目不存在",
            hint="请选择当前工作区中的项目后再保存项目专题。",
        )


def _topic_or_404(hub: KnowledgeHub, topic_id: str) -> dict[str, Any]:
    topic = hub.get_topic(topic_id)
    if topic is None:
        raise ApiFailure(
            status_code=404,
            code="not_found",
            title="知识主题不存在",
            hint="请从知识库目录重新选择，或刷新当前资料。",
        )
    return topic


@router.get("/knowledge/assets/{asset_id}/{sha256}")
def knowledge_asset(asset_id: str, sha256: str) -> Response:
    """版本化图片不依赖项目索引；损坏或旧版本不影响正文读取。"""
    try:
        asset, content = get_learning_library().visuals.read(asset_id, sha256)
    except KnowledgeError as exc:
        raise ApiFailure(
            status_code=404,
            code="not_found",
            title="教学图暂不可用",
            hint="章节文字仍可阅读；可重试或打开当前版本。",
            detail=str(exc),
        ) from exc
    return Response(
        content,
        media_type=asset.media_type,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "ETag": f'"{asset.sha256}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
        },
    )


@router.get("/knowledge/tree")
def knowledge_tree() -> dict[str, Any]:
    """统一目录：内置基础教材 + 项目专题 + 参考资料。"""
    conn, hub = open_hub()
    try:
        return hub.tree()
    finally:
        conn.close()


@router.get("/knowledge/library")
def knowledge_library(
    project_id: int | None = None,
    kind: str | None = None,
    q: str = "",
) -> dict[str, Any]:
    """知识库入口数据：三类内容分开列出，供统一知识库浏览/搜索。"""
    conn, hub = open_hub()
    try:
        return hub.library_overview(project_id=project_id, kind=kind, q=q)
    finally:
        conn.close()


@router.get("/knowledge/topics/{topic_id}")
def knowledge_topic(topic_id: str) -> dict[str, Any]:
    conn, hub = open_hub()
    try:
        return _topic_or_404(hub, topic_id)
    finally:
        conn.close()


@router.get("/knowledge/search")
def knowledge_search(
    q: str = "",
    limit: int = Query(default=8, ge=1, le=50),
    mode: str = Query(default="discover", pattern="^(discover|read)$"),
    kinds: str | None = None,
    project_id: int | None = None,
    scope: str = Query(default="all", pattern="^(all|project|global)$"),
) -> dict[str, Any]:
    """统一知识库检索。

    `mode=discover` 只返回标题、摘要、章节与阅读入口；
    `mode=read` 返回匹配章节正文片段（供阅读/核对）。
    """
    kind_list = [part.strip() for part in (kinds or "").split(",") if part.strip()] or None
    conn, hub = open_hub()
    try:
        return hub.search(
            q,
            limit=limit,
            kinds=kind_list,
            project_id=project_id,
            mode=mode,
            scope=scope,
        )
    finally:
        conn.close()


@router.get("/knowledge/associate")
def knowledge_associate(
    q: str = "",
    project_id: int | None = None,
    limit: int = Query(default=4, ge=1, le=12),
) -> dict[str, Any]:
    """按当前问题语义关联知识库资料（阅读入口，不是回答证据）。"""
    if not q.strip():
        return {"items": []}
    conn, hub = open_hub()
    try:
        return {"items": hub.associate(q, project_id=project_id, limit=limit)}
    finally:
        conn.close()


class TopicSaveIn(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    summary: str = Field(default="", max_length=2000)
    body: str = Field(min_length=1)
    topic_id: str | None = None
    append: bool = False
    section_id: str | None = None
    section_title: str | None = None
    section_append: bool = False
    project_id: int | None = None
    sources: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] | None = None


class ItemUpdateIn(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    summary: str | None = Field(default=None, max_length=2000)
    body: str | None = None
    append: bool = False
    project_id: int | None = None
    section_id: str | None = None
    section_title: str | None = None
    section_append: bool = False


class ReferenceIn(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    body: str = ""
    summary: str = Field(default="", max_length=2000)
    source_type: str = Field(default="text", max_length=40)
    source_url: str = Field(default="", max_length=2048)
    project_id: int | None = None
    metadata: dict[str, Any] | None = None
    sources: list[dict[str, Any]] | None = None


@router.post("/knowledge/topics")
def save_topic(body: TopicSaveIn) -> dict[str, Any]:
    """创建或更新项目专题；由界面或主 Agent 的 save_knowledge_topic 工具调用。"""
    if not body.body.strip():
        raise bad_request("专题正文不能为空。")
    conn = open_knowledge_conn()
    try:
        hub = _hub_for(conn)
        _require_project(conn, body.project_id)
        item_id: int | None = None
        project_id = body.project_id
        if body.topic_id:
            existing = store.get_item_by_public_id(conn, body.topic_id)
            if existing is None or existing["kind"] != "topic":
                raise ApiFailure(
                    status_code=404,
                    code="not_found",
                    title="项目专题不存在",
                    hint="新建专题时不要传 topic_id。",
                )
            item_id = int(existing["id"])
            if project_id is None:
                project_id = existing.get("project_id")
        try:
            saved = hub.save_topic(
                project_id=project_id,
                title=body.title.strip(),
                summary=body.summary.strip(),
                body=body.body,
                item_id=item_id,
                append=body.append,
                section_id=body.section_id,
                section_title=body.section_title,
                section_append=body.section_append,
                sources=body.sources,
                metadata=body.metadata,
            )
        except (ValueError, TypeError) as exc:
            raise bad_request(str(exc)) from None
        return _topic_or_404(hub, saved["public_id"])
    finally:
        conn.close()


@router.put("/knowledge/items/{public_id}")
def update_item(public_id: str, body: ItemUpdateIn) -> dict[str, Any]:
    conn = open_knowledge_conn()
    try:
        hub = _hub_for(conn)
        if body.title is not None and not body.title.strip():
            raise bad_request("标题不能为空。")
        if body.body is not None and not body.append and not body.body.strip():
            raise bad_request("正文不能为空。")
        try:
            updated = hub.update_item(
                public_id,
                title=body.title.strip() if body.title is not None else None,
                summary=body.summary.strip() if body.summary is not None else None,
                body=body.body if body.body is not None else None,
                append=body.append,
                project_id=body.project_id,
                section_id=body.section_id,
                section_title=body.section_title,
                section_append=body.section_append,
            )
        except (ValueError, TypeError) as exc:
            raise bad_request(str(exc)) from None
        if updated is None:
            raise ApiFailure(
                status_code=404,
                code="not_found",
                title="知识条目不存在",
                hint="内置教材为只读资产；这里只能更新项目专题或参考资料。",
            )
        return _topic_or_404(hub, public_id)
    finally:
        conn.close()


@router.delete("/knowledge/items/{public_id}")
def delete_item(public_id: str) -> dict[str, Any]:
    conn = open_knowledge_conn()
    try:
        hub = _hub_for(conn)
        if not hub.delete_item(public_id):
            raise ApiFailure(
                status_code=404,
                code="not_found",
                title="知识条目不存在或为内置只读教材",
                hint="只能删除自己保存的项目专题或参考资料。",
            )
        return {"deleted": True, "topic_id": public_id}
    finally:
        conn.close()


@router.post("/knowledge/references")
def add_reference(body: ReferenceIn) -> dict[str, Any]:
    """保存参考资料：正文可空（仅收藏标题/链接/摘要）；只有实际正文建立检索索引。"""
    source_url = body.source_url.strip()
    if source_url and not (
        source_url.startswith("http://") or source_url.startswith("https://")
    ):
        raise bad_request("外部资料链接需以 http:// 或 https:// 开头。")
    conn = open_knowledge_conn()
    try:
        hub = _hub_for(conn)
        _require_project(conn, body.project_id)
        sources = list(body.sources or [])
        if source_url:
            sources.insert(
                0,
                {
                    "title": body.title.strip(),
                    "url": source_url,
                    "retrieved_at": "",
                },
            )
        saved = hub.add_reference(
            title=body.title.strip(),
            body=body.body,
            source_type=(body.source_type or "text").strip()[:40],
            source_url=source_url,
            summary=body.summary.strip(),
            project_id=body.project_id,
            metadata=body.metadata,
            sources=sources,
        )
        return _topic_or_404(hub, saved["public_id"])
    finally:
        conn.close()


@router.post("/knowledge/references/import")
async def import_reference(
    file: Annotated[UploadFile, File()],
    project_id: Annotated[int | None, Form()] = None,
    title: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    """导入本地 Markdown / 文本 / PDF 为参考资料，并建立正文检索索引。"""
    filename = file.filename or "资料"
    data = await file.read()
    try:
        extracted = extract_document(filename, data)
    except ImportErrorText as exc:
        raise bad_request(
            str(exc), hint="支持 Markdown、UTF-8/GB18030 文本和可提取文字的 PDF。"
        ) from None
    conn = open_knowledge_conn()
    try:
        hub = _hub_for(conn)
        _require_project(conn, project_id)
        saved = hub.add_reference(
            title=(title or "").strip() or extracted["title"],
            body=extracted["body"],
            source_type=extracted["source_type"],
            summary="",
            project_id=project_id,
            metadata=extracted.get("metadata"),
        )
        return _topic_or_404(hub, saved["public_id"])
    finally:
        conn.close()


@router.get("/projects/{project_id}/knowledge/topics/{topic_id}/instances")
def topic_instances(project_id: int, topic_id: str) -> dict[str, Any]:
    """只展示索引派生的概念实例；教学示例不能充当项目命中。"""
    library = library_or_none()
    if library is None:
        raise ApiFailure(
            status_code=503,
            code="internal_error",
            title="知识库暂不可用",
            hint="请检查知识资产安装。",
        )
    topic = library.get(topic_id)
    if topic is None and store.parse_public_id(topic_id) is not None:
        # 项目专题/参考资料不绑定固定概念本体，按语义关联与正文引用呈现。
        return {
            "items": [],
            "total": 0,
            "limit": 50,
            "status": "not_applicable",
            "head_commit": None,
            "index_epoch": None,
        }
    if topic is None:
        raise ApiFailure(status_code=404, code="not_found", title="知识主题不存在")
    conn = connect_db(project_id)
    try:
        _prepare_project(conn, project_id)
        state = conn.execute(
            "SELECT head_commit, index_epoch FROM repo_state WHERE project_id = ?", (project_id,)
        ).fetchone()
        items = []
        total = 0
        if topic.concept_ids:
            marks = ",".join("?" for _ in topic.concept_ids)
            rows = conn.execute(
                "SELECT id, concept_id, path, lineno, qualname, symbol_id, evidence, confidence "
                f"FROM concept_instance WHERE project_id = ? AND concept_id IN ({marks}) "
                "ORDER BY confidence DESC, path, lineno LIMIT 50",
                (project_id, *topic.concept_ids),
            ).fetchall()
            items = [{**dict(row), "snippet": ""} for row in rows]
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM concept_instance WHERE project_id = ? AND concept_id IN ({marks})",
                    (project_id, *topic.concept_ids),
                ).fetchone()[0]
            )
        return {
            "items": attach_targets(conn, project_id, items),
            "total": total,
            "limit": 50,
            "status": "ok" if state and state["index_epoch"] > 0 else "not_indexed",
            "head_commit": state["head_commit"] if state else None,
            "index_epoch": state["index_epoch"] if state else None,
        }
    finally:
        conn.close()


__all__ = ["router", "open_knowledge_conn"]
