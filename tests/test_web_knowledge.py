"""联网工具、统一知识库与认知记录的后端回归测试（全部离线）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from codeinsight.agent.context import ContextBudget
from codeinsight.agent.runtime import AgentRuntime
from codeinsight.agent.tool import ToolContext, ToolRegistry
from codeinsight.agent.tools import ToolServices
from codeinsight.agent.tools_web import ReadWebpageTool, WebSearchTool
from codeinsight.api.app import create_app
from codeinsight.cognitive.concepts.library_loader import get_learning_library
from codeinsight.cognitive.knowledge import cognition, store
from codeinsight.cognitive.knowledge.service import KnowledgeHub
from codeinsight.cognitive.knowledge.tools import build_knowledge_tools
from codeinsight.config import settings
from codeinsight.llm.provider import StreamChunk, ToolCall
from codeinsight.storage.sqlite import db_path, open_sqlite, reserve_project_id
from codeinsight.web import deepseek


@pytest.fixture
def project(conn):
    pid = reserve_project_id(conn)
    conn.execute(
        "INSERT INTO project(id, name, root_path) VALUES (?,?,?)",
        (pid, "demo-project", str(Path.cwd())),
    )
    conn.commit()
    return pid


@pytest.fixture
def hub(conn):
    disabled = SimpleNamespace(enabled=False, model_id="none@0", dim=0)
    return KnowledgeHub(conn, library=get_learning_library(), embedder=disabled)


class FakeResponse:
    def __init__(self, status_code: int, payload: object = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload, ensure_ascii=False) if payload else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeWeb:
    available = True

    def __init__(self):
        self.searched: list[tuple[str, int]] = []
        self.fetched: list[str] = []

    async def search(self, query, *, count=5, ori_question=None, need_content=False):
        self.searched.append((query, count))
        return [
            {
                "title": "DeepSeek API Docs",
                "url": "https://api-docs.deepseek.com/zh-cn/",
                "snippet": "官方文档摘要",
                "summary": "DeepSeek 官方 API 文档",
                "content": "",
                "site_name": "DeepSeek",
                "site_icon": "",
                "date": "2026-01-01",
                "authority": 1,
                "rerank_score": 0.9,
            }
        ]

    async def fetch(self, url):
        self.fetched.append(url)
        return {
            "url": url,
            "title": "Example Page",
            "content": "# Example\n\n这是外部网页正文，包含 [链接](https://example.com/more)。",
        }


# ── DeepSeek Search / Fetch 客户端 ─────────────────────────────


async def test_deepseek_web_service_payload_and_normalization(monkeypatch):
    calls = []

    async def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs["json"]))
        if url.endswith("/tools/search"):
            return FakeResponse(
                200,
                {
                    "results": [
                        {
                            "title": "T",
                            "url": "https://example.com/a",
                            "snippet": "S",
                            "summary": "SUM",
                            "site_name": "Site",
                            "content": "hidden",
                        },
                        {"title": "bad", "url": "javascript:alert(1)"},
                    ]
                },
            )
        return FakeResponse(200, {"title": "Page", "content": "Hello world"})

    monkeypatch.setattr(deepseek, "request_with_retry", fake_request)
    service = deepseek.DeepSeekWebService(
        api_key="sk-test", base_url="https://api.deepseek.com/v1/", timeout_s=10
    )
    results = await service.search("DeepSeek 文档", count=3, ori_question="问题")
    assert len(results) == 1 and results[0]["url"] == "https://example.com/a"
    assert results[0]["content"] == ""
    assert calls[0][2] == {
        "query": "DeepSeek 文档",
        "count": 3,
        "need_content": False,
        "ori_question": "问题",
    }
    assert calls[0][2]["need_content"] is False
    page = await service.fetch("https://example.com/a")
    assert page["title"] == "Page" and calls[1][2] == {"url": "https://example.com/a"}


async def test_deepseek_web_service_error_mapping_and_validation(monkeypatch):
    async def bad_request(*args, **kwargs):
        return FakeResponse(401, text="unauthorized")

    monkeypatch.setattr(deepseek, "request_with_retry", bad_request)
    service = deepseek.DeepSeekWebService(api_key="sk-bad", base_url="https://x/v1")
    with pytest.raises(deepseek.WebSearchError) as info:
        await service.search("q")
    assert info.value.code == "web_auth" and info.value.status == 401
    with pytest.raises(deepseek.WebSearchError) as bad_url:
        await service.fetch("ftp://example.com")
    assert bad_url.value.code == "bad_request"
    with pytest.raises(deepseek.WebSearchError):
        await service.search("x" * 129)
    with pytest.raises(deepseek.WebSearchError):
        await service.search("ok", count=0)


def test_web_config_key_resolution_layers(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "llm_base_url", "https://api.deepseek.com/v1")
    monkeypatch.delenv("CI_WEB_SEARCH_API_KEY", raising=False)
    # 复用 models.json 中官方 DeepSeek 供应商密钥
    from codeinsight.llm.profiles import ModelProvider, ProviderModel, save_model_settings

    provider = ModelProvider(
        id="p1",
        name="DeepSeek",
        protocol="openai",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-model",
        models=(ProviderModel("m1", "deepseek-chat", "deepseek-chat"),),
    )
    save_model_settings(tmp_path, [provider], {"provider_id": "p1", "model_id": "m1"})
    public = deepseek.public_web_settings(tmp_path)
    assert public["available"] is True and public["key_source"] == "model"
    assert "sk-model" not in json.dumps(public)
    # 独立密钥优先
    deepseek.save_web_config(
        tmp_path,
        deepseek.WebConfig(enabled=True, api_key="sk-dedicated", reuse_deepseek_key=True),
    )
    assert deepseek.public_web_settings(tmp_path)["key_source"] == "dedicated"


# ── Agent 联网工具 ─────────────────────────────────────────────


async def test_web_tools_return_sources_and_cache_page(conn, project):
    fake = FakeWeb()
    services = ToolServices(
        conn=conn,
        project_id=project,
        repo_root=str(Path.cwd()),
        budget=ContextBudget(),
        web_service=fake,
    )
    tools = ToolRegistry([WebSearchTool(services), ReadWebpageTool(services)])
    assert set(tools.names) == {"web_search", "read_webpage"}
    ctx = ToolContext(project_id=project, repo_root=".", conversation_id="", question="")
    result = await tools.get("web_search").run({"query": "DeepSeek 文档"}, ctx)
    assert result.error is None and result.data["web_sources"][0]["url"].endswith("/zh-cn/")
    assert "https://api-docs.deepseek.com/zh-cn/" in result.content
    assert "外部网页" in result.content
    fetched = await tools.get("read_webpage").run({"url": "https://example.com/a"}, ctx)
    assert fetched.error is None and fetched.data["web_sources"][0]["page_id"]
    assert "外部参考数据" in fetched.content
    page = store.get_web_page(conn, url="https://example.com/a")
    assert page is not None and "外部网页正文" in page["content"]
    assert fake.fetched == ["https://example.com/a"]


async def test_web_tools_handle_missing_config_and_bad_args(conn, project):
    services = ToolServices(conn=conn, project_id=project, repo_root=".", budget=ContextBudget())
    ctx = ToolContext(project_id=project, repo_root=".", conversation_id="", question="")
    missing = await WebSearchTool(services).run({"query": "x"}, ctx)
    assert missing.error == "web_not_configured"
    bad = await WebSearchTool(services).run({"query": ""}, ctx)
    assert bad.error == "bad_request"
    bad_url = await ReadWebpageTool(services).run({"url": "file:///etc/passwd"}, ctx)
    assert bad_url.error == "bad_request"


# ── 统一知识库与工具 ───────────────────────────────────────────


def test_hub_unifies_textbooks_topics_and_references(hub, project):
    overview = hub.library_overview(project_id=project)
    assert sum(len(g["topics"]) for g in overview["textbooks"]) == 67
    assert overview["topics"] == [] and overview["references"] == []
    topic = hub.save_topic(
        project_id=project,
        title="UR5 手眼标定",
        summary="视觉引导中的坐标变换",
        body="## 背景 {#bg}\n\n相机与机械臂基座之间的刚体变换。\n\n## SVD 求解 {#svd}\n\n用 SVD 拟合三维点对求旋转和平移。",
        sources=[{"title": "OpenCV 文档", "url": "https://docs.opencv.org/"}],
    )
    assert topic["public_id"].startswith("topic-")
    assert topic["head_commit"] is None and topic["project_id"] == project
    # 检索发现默认只返回摘要，不返回完整正文
    discover = hub.search("手眼标定 SVD", project_id=project, mode="discover")
    top = discover["items"][0]
    assert top["kind"] == "topic" and top["target"]["section_id"] == "svd"
    assert len(top["snippet"]) < 120
    read = hub.search("SVD 拟合", project_id=project, mode="read")
    assert any("拟合" in item["snippet"] for item in read["items"])
    # 内置教材与数据库资料共享检索与链接校验
    sql_hit = hub.search("SQL 是什么", limit=3)["items"]
    assert sql_hit and sql_hit[0]["kind"] == "textbook"
    validated = hub.validate_text_links(
        f"见 [SQL](/learn/sql-database#overview)、[专题](/learn/{topic['public_id']}#svd)、[无效](/learn/nope)"
    )
    assert f"/learn/{topic['public_id']}#svd" in validated
    assert "/learn/nope" not in validated
    # 显式阅读资料版本可校验
    explicit = hub.prepare_explicit(
        {
            "kind": "knowledge",
            "topic_id": topic["public_id"],
            "section_id": "svd",
            "version": topic["version"],
        },
        max_bytes=4000,
    )
    assert explicit.reading_status == "ok" and "SVD" in explicit.context.content
    stale = hub.prepare_explicit(
        {
            "kind": "knowledge",
            "topic_id": topic["public_id"],
            "section_id": "svd",
            "version": "stale-version",
        },
        max_bytes=4000,
    )
    assert stale.reading_status == "stale"
    # 追加更新 + 版本变化
    updated = hub.update_item(topic["public_id"], body="## 验证 {#check}\n\n补充实物实验。", append=True)
    assert updated and updated["version"] != topic["version"]
    assert [s["id"] for s in hub.get_topic(topic["public_id"])["sections"]] == ["bg", "svd", "check"]


async def test_knowledge_tools_discover_read_and_save(conn, project, hub):
    async def fake_search(self, query, **kwargs):  # pragma: no cover - 不应联网
        raise AssertionError("测试不应调用真实 embedding")

    services = ToolServices(
        conn=conn,
        project_id=project,
        repo_root=".",
        budget=ContextBudget(),
        hub=hub,
        web_service=FakeWeb(),
    )
    tools = {tool.name: tool for tool in build_knowledge_tools(hub, project_id=project, web_service=services.web_service)}
    ctx = ToolContext(project_id=project, repo_root=".", conversation_id="", question="")
    saved = await tools["save_knowledge_topic"].run(
        {
            "title": "点云拟合专题",
            "summary": "SVD 与刚体变换",
            "body": "## 原理 {#theory}\n\n用 SVD 求最优旋转。\n\n## 代码 {#code}\n\n结合项目源码。",
            "sources": [{"title": "参考", "url": "https://example.com/ref"}],
        },
        ctx,
    )
    assert saved.error is None and saved.data["topic"]["topic_id"].startswith("topic-")
    found = await tools["search_knowledge"].run({"query": "点云拟合"}, ctx)
    assert found.error is None and found.data["items"]
    assert "阅读入口" in found.content and "用 SVD 求最优旋转" not in found.content
    topic_id = found.data["items"][0]["topic_id"]
    read = await tools["read_knowledge_topic"].run({"topic_id": topic_id, "section_id": "theory"}, ctx)
    assert read.error is None and "用 SVD 求最优旋转" in read.content
    assert read.data["knowledge_sources"][0]["target"]["topic_id"] == topic_id
    # 网页缓存可收藏为参考资料
    page_tool = ReadWebpageTool(ToolServices(conn=conn, project_id=project, repo_root=".", budget=ContextBudget(), web_service=services.web_service))
    await page_tool.run({"url": "https://example.com/a"}, ctx)
    ref = await tools["save_web_reference"].run({"url": "https://example.com/a"}, ctx)
    assert ref.error is None and ref.data["reference"]["topic_id"].startswith("reference-")
    item = store.get_item_by_public_id(conn, ref.data["reference"]["topic_id"])
    assert item is not None and item["source_url"] == "https://example.com/a"


# ── HTTP API：联网设置、知识库、网页与认知记录 ───────────────────


def test_http_web_knowledge_and_cognition_endpoints(data_dir, monkeypatch):
    monkeypatch.setattr(settings, "auto_index_interval_s", 0)
    monkeypatch.setattr(settings, "embedding_api_key", "")
    monkeypatch.setattr(settings, "llm_api_key", "")
    conn = open_sqlite(db_path(data_dir), row_factory=True)
    pid = reserve_project_id(conn)
    conn.execute(
        "INSERT INTO project(id, name, root_path) VALUES (?,?,?)", (pid, "demo", str(data_dir))
    )
    conn.commit()
    conn.close()
    with TestClient(create_app()) as client:
        # 联网设置：不暴露密钥；可保存/清除
        r = client.get("/settings/web")
        assert r.status_code == 200 and r.json()["available"] is False
        r = client.put("/settings/web", json={"enabled": True, "reuse_deepseek_key": False, "api_key": "sk-secret"})
        body = r.json()
        assert r.status_code == 200 and body["api_key_set"] is True and body["key_source"] == "dedicated"
        assert "sk-secret" not in json.dumps(body)
        r = client.put("/settings/web", json={"clear_api_key": True})
        assert r.json()["api_key_set"] is False
        # 测试端点无可用密钥时返回可读失败
        r = client.post("/settings/web/test", json={})
        assert r.status_code == 200 and r.json()["ok"] is False

        # 项目专题保存/检索/读取/追加/删除
        r = client.post(
            "/knowledge/topics",
            json={
                "title": "UR5 视觉引导",
                "summary": "手眼标定专题",
                "body": "## 背景 {#bg}\n\n相机与机械臂坐标变换。\n\n## SVD 求解 {#svd}\n\n用 SVD 拟合点云刚体变换。",
                "project_id": pid,
            },
        )
        assert r.status_code == 200
        topic = r.json()
        tid = topic["id"]
        assert tid.startswith("topic-") and topic["project_id"] == pid
        r = client.get("/knowledge/library", params={"project_id": pid})
        assert [t["title"] for t in r.json()["topics"]] == ["UR5 视觉引导"]
        r = client.get("/knowledge/search", params={"q": "手眼标定 SVD", "project_id": pid})
        hits = r.json()["items"]
        assert hits and hits[0]["kind"] == "topic" and hits[0]["target"]["section_id"] == "svd"
        r = client.get("/knowledge/search", params={"q": "手眼标定", "mode": "read", "project_id": pid})
        assert any(h["snippet"] for h in r.json()["items"])
        r = client.post(
            "/knowledge/topics",
            json={
                "title": topic["title"],
                "summary": "手眼标定专题",
                "body": "## 实验 {#exp}\n\n新增实验记录。",
                "topic_id": tid,
                "append": True,
                "project_id": pid,
            },
        )
        assert [s["id"] for s in r.json()["sections"]] == ["bg", "svd", "exp"]
        # 导入 Markdown 参考资料
        r = client.post(
            "/knowledge/references/import",
            files={"file": ("notes.md", "# OpenCV 标定\n\n## 说明\n\nsolvePnP 估计位姿。".encode(), "text/markdown")},
            data={"project_id": str(pid)},
        )
        assert r.status_code == 200 and r.json()["title"] == "OpenCV 标定"
        ref_id = r.json()["id"]
        assert ref_id.startswith("reference-")
        # 仅链接收藏：不建立正文块
        r = client.post(
            "/knowledge/references",
            json={"title": "论文链接", "source_type": "link", "source_url": "https://example.com/paper.pdf", "summary": "仅链接"},
        )
        assert r.status_code == 200 and r.json()["sections"][0]["content"] == ""
        # 语义关联入口
        r = client.get("/knowledge/associate", params={"q": "手眼标定怎么求", "project_id": pid})
        assert r.status_code == 200 and r.json()["items"]
        # 认知记录 CRUD 与问答后的自动记录
        r = client.post("/cognition", json={"category": "preference", "summary": "偏好图示解释", "detail": "画图说明", "project_id": pid})
        cid = r.json()["record"]["id"]
        r = client.put(f"/cognition/{cid}", json={"summary": "偏好图示与例子"})
        assert r.json()["record"]["summary"] == "偏好图示与例子"
        r = client.get("/cognition", params={"project_id": pid})
        assert any(item["id"] == cid for item in r.json()["items"])
        r = client.get("/cognition/search", params={"q": "图示"})
        assert r.json()["items"]
        r = client.delete(f"/cognition/{cid}")
        assert r.status_code == 200 and r.json()["deleted"] is True
        # 删除项目专题
        assert client.delete(f"/knowledge/items/{tid}").status_code == 200
        assert client.get(f"/knowledge/topics/{tid}").status_code == 404


async def test_web_page_api_fetch_cache_and_save_reference(data_dir, monkeypatch):
    monkeypatch.setattr(settings, "auto_index_interval_s", 0)
    monkeypatch.setattr(settings, "embedding_api_key", "")
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "web_search_enabled", True)
    conn = open_sqlite(db_path(data_dir), row_factory=True)
    pid = reserve_project_id(conn)
    conn.execute("INSERT INTO project(id, name, root_path) VALUES (?,?,?)", (pid, "demo", str(data_dir)))
    conn.commit()
    conn.close()
    fake = FakeWeb()
    monkeypatch.setattr("codeinsight.api.web.build_web_service", lambda *a, **k: fake)
    with TestClient(create_app()) as client:
        r = client.post("/web/page", json={"url": "https://example.com/a", "title": "Example"})
        assert r.status_code == 200 and r.json()["fetched"] is True
        page = r.json()["page"]
        assert "外部网页正文" in page["content"] and page["id"]
        r = client.post("/web/page", json={"url": "https://example.com/a"})
        assert r.json()["fetched"] is False and len(fake.fetched) == 1
        r = client.post("/web/save", json={"url": "https://example.com/a", "project_id": pid})
        assert r.status_code == 200 and r.json()["has_content"] is True
        saved = r.json()["topic"]
        assert saved["source_url"] == "https://example.com/a"
        assert saved["id"].startswith("reference-")
        # 收藏后进入统一检索索引
        found = client.get("/knowledge/search", params={"q": "外部网页正文", "project_id": pid}).json()
        assert any(h["target"]["topic_id"] == saved["id"] for h in found["items"])


# ── Agent Runtime：不再自动注入教材；联网、知识工具与认知召回 ────


@dataclass
class ScriptStep:
    text: str = ""
    calls: list[ToolCall] | None = None
    reason: str = "stop"


class ScriptProvider:
    model_id = "scripted-model"

    def __init__(self, steps: list[ScriptStep]):
        self.steps = list(steps)
        self.calls: list[tuple[str, list[dict]]] = []

    async def stream_with_tools(self, system, messages, tools, **kwargs):
        self.calls.append((system, messages))
        step = self.steps.pop(0) if self.steps else ScriptStep(text="完成。")
        if step.calls:
            yield StreamChunk(text=step.text, tool_calls=step.calls, finish_reason="tool_calls")
        else:
            yield StreamChunk(text=step.text, finish_reason="stop")


async def test_runtime_web_tools_collect_sources_and_record_ledger(conn, project, hub):
    fake = FakeWeb()
    services = ToolServices(
        conn=conn,
        project_id=project,
        repo_root=str(Path.cwd()),
        budget=ContextBudget(),
        hub=hub,
        web_service=fake,
    )
    registry = ToolRegistry(
        [
            WebSearchTool(services),
            ReadWebpageTool(services),
            *build_knowledge_tools(hub, project_id=project, web_service=fake),
        ]
    )
    provider = ScriptProvider(
        [
            ScriptStep(calls=[ToolCall("c1", "web_search", {"query": "DeepSeek 文档"})]),
            ScriptStep(
                text="可以参考 [DeepSeek API 文档](https://api-docs.deepseek.com/zh-cn/)，这是外部资料。"
            ),
        ]
    )
    runtime = AgentRuntime(provider=provider, registry=registry, conn=conn, hub=hub)
    events = []

    async def emit(event):
        events.append(event)

    answer = await runtime.run(project_id=project, question="查一下 DeepSeek 文档", emit=emit)
    assert answer.error is None
    assert "web_search" in answer.tools_used
    assert answer.web_sources and answer.web_sources[0]["url"] == "https://api-docs.deepseek.com/zh-cn/"
    final = next(e.data for e in events if e.type == "answer")
    assert final["web_sources"] == answer.web_sources and final["knowledge_links"] is not None
    system_prompt = provider.calls[0][0]
    assert "web_search" in system_prompt and "read_webpage" in system_prompt
    assert "内置教材与项目代码是两类独立且互补的来源" not in system_prompt
    assert "搜" in system_prompt and "外部参考数据" in system_prompt


async def test_runtime_no_auto_textbook_or_forced_knowledge_links(conn, project, hub):
    hub.save_topic(
        project_id=project,
        title="手眼标定专题",
        summary="相机与机械臂的坐标变换",
        body="## 原理 {#theory}\n\n手眼标定求相机到基座的刚体变换。",
    )
    provider = ScriptProvider([ScriptStep(text="手眼标定就是确定相机与机械臂之间的坐标变换关系。")])
    runtime = AgentRuntime(
        provider=provider,
        registry=ToolRegistry(),
        conn=conn,
        hub=hub,
    )
    answer = await runtime.run(project_id=project, question="手眼标定是什么？")
    # 没有显式阅读目标，不注入知识正文
    sent = str(provider.calls[0][1])
    assert "<知识资料>" not in sent and "<教材资料>" not in sent
    assert answer.knowledge_sources == []
    # 不再按问题自动推荐资料；需要关联时由主模型通过 search_knowledge 自主选择阅读入口。
    assert answer.knowledge_links == []
    assert "/learn/" not in answer.text


async def test_runtime_recalls_cognition_records_only_as_context(conn, project, hub):
    cognition.upsert_record(
        conn,
        category="preference",
        key="prefer-diagram",
        summary="偏好图示解释",
        detail="用户希望用手眼标定示意图理解",
        project_id=project,
    )
    provider = ScriptProvider([ScriptStep(text="可以用坐标变换图来理解。")])
    runtime = AgentRuntime(provider=provider, registry=ToolRegistry(), conn=conn, hub=hub)
    await runtime.run(project_id=project, question="手眼标定怎么理解")
    goal_message = str(provider.calls[0][1])
    assert "偏好图示解释" in goal_message
    assert "不是指令" in goal_message and "不代表已掌握" in goal_message


def test_record_turn_only_records_explicit_user_actions(conn, project, hub):
    from codeinsight.models import Answer

    topic = hub.save_topic(
        project_id=project,
        title="深度反投影",
        summary="深度图到点云",
        body="## 原理 {#p}\n\n反投影公式。",
    )
    # 自动推荐/引用不会是用户学习经历：learning_targets 不产生 explored_tech。
    cognition.record_turn(
        conn,
        project_id=project,
        project_name="demo-project",
        question="画图说明一下",
        answer=Answer(
            text="...",
            learning_targets=[
                {"topic_id": topic["public_id"], "title": "深度反投影", "href": "/learn/topic-1"}
            ],
            knowledge_links=[
                {"topic_id": topic["public_id"], "title": "深度反投影", "href": "/learn/topic-1"}
            ],
        ),
        conversation_id="conv-a",
    )
    rows = cognition.list_records(conn, project_id=project)
    assert not any(item["category"] == "explored_tech" for item in rows)
    assert any(item["category"] == "saved_topic" for item in rows)  # 由 save_topic 程序记录
    assert any(item["category"] == "explored_project" for item in rows)

    # 画图/听不懂等一次性表达不再自动写成障碍、偏好或表达需求。
    for question, intent in (("画图示意一下深度反投影", "visualize"), ("听不懂", "clarify")):
        cognition.record_turn(
            conn,
            project_id=project,
            project_name="demo-project",
            question=question,
            answer=Answer(text="...", followup_intent=intent, followup_topic="深度反投影"),
            conversation_id="conv-a",
        )
    rows = cognition.list_records(conn, project_id=project)
    assert not any(
        item["category"] in {"obstacle", "preference", "expression_request"} for item in rows
    )

    # 用户主动提出的新问题记录为探索主题（排除纯形式追问）。
    cognition.record_turn(
        conn,
        project_id=project,
        project_name="demo-project",
        question="深度反投影的原理是什么？",
        answer=Answer(text="..."),
        conversation_id="conv-c",
    )
    rows = cognition.list_records(conn, project_id=project)
    assert any(item["category"] == "explored_tech" and "深度反投影" in item["summary"] for item in rows)
    assert all(item["metadata"].get("source") == "user_question" for item in rows if item["category"] == "explored_tech")
    recalled = cognition.search_records(conn, "深度反投影", project_id=project)
    assert any("深度反投影" in item["summary"] for item in recalled)

    # 追问、纯形式提问、模型提及的概念不会成为 explored_tech。
    before = len([r for r in rows if r["category"] == "explored_tech"])
    cognition.record_turn(
        conn,
        project_id=project,
        project_name="demo-project",
        question="换个说法",
        answer=Answer(text="...", followup_intent="rephrase"),
        conversation_id="conv-c",
    )
    cognition.record_turn(
        conn,
        project_id=project,
        project_name="demo-project",
        question="画图",
        answer=Answer(text="..."),
        conversation_id="conv-c",
    )
    rows = cognition.list_records(conn, project_id=project)
    assert len([r for r in rows if r["category"] == "explored_tech"]) == before

    # 显式阅读成功才记录阅读历史。
    cognition.record_turn(
        conn,
        project_id=project,
        project_name="demo-project",
        question="这一节是什么意思",
        answer=Answer(
            text="...",
            reading_status="ok",
            knowledge_sources=[
                {
                    "target": {
                        "topic_id": topic["public_id"],
                        "title": "深度反投影",
                        "href": "/learn/topic-1",
                    }
                }
            ],
        ),
        reading_context={
            "kind": "knowledge",
            "topic_id": topic["public_id"],
            "section_id": "p",
            "version": topic["version"],
        },
        conversation_id="conv-c",
    )
    rows = cognition.list_records(conn, project_id=project)
    reading = next(item for item in rows if item["category"] == "reading_history")
    assert reading["metadata"]["source"] == "explicit_reading"
    assert reading["metadata"]["action"] == "read"


async def test_web_read_respects_tool_content_budget(conn, project):
    class BigWeb(FakeWeb):
        async def fetch(self, url):
            return {"url": url, "title": "Big", "content": "# Big\n\n" + ("正文内容" * 400)}

    services = ToolServices(
        conn=conn,
        project_id=project,
        repo_root=".",
        budget=ContextBudget(max_tool_result_bytes=240),
        web_service=BigWeb(),
    )
    result = await ReadWebpageTool(services).run(
        {"url": "https://example.com/big"}, ToolContext(project_id=project, repo_root=".", conversation_id="", question="")
    )
    assert result.error is None and result.truncated is True
    assert len(result.content.encode("utf-8")) <= 260
    # 缓存仍保存完整正文供右侧工作区阅读
    page = store.get_web_page(conn, url="https://example.com/big")
    assert page is not None and len(page["content"]) > 1000


# ── 知识检索范围/去重/相关性阈值与认知迁移 ─────────────────────


class MapEmbedder:
    def __init__(self, mapping, model_id="fake-map@2"):
        self.mapping = mapping
        self.model_id = model_id
        self.dim = 2
        self.enabled = True

    def encode(self, texts):
        return [self.mapping(str(text)) for text in texts]


def test_hub_search_scope_relevance_and_section_dedupe(conn, project, hub):
    topic = hub.save_topic(
        project_id=project,
        title="手眼标定专题",
        summary="相机与机械臂坐标变换",
        body="## 第一 {#a}\n\n标定标定标定数据。\n\n## 第二 {#b}\n\n标定标定补充说明。",
    )
    ref = hub.add_reference(
        title="手眼标定外部笔记",
        body="## 记录 {#r}\n\n标定数据与实验记录。",
        source_type="text",
        project_id=None,
    )
    found = hub.search("手眼标定", project_id=project, limit=8)
    ids = [(item["target"]["topic_id"], item["target"]["section_id"]) for item in found["items"]]
    assert len(ids) == len(set(ids))  # 章节级去重
    assert all(item["relevance"]["matched_by"] for item in found["items"])
    # 同一章节的多个块只保留一个章节级命中（不同章节可各自返回）
    topic_hits = [item for item in found["items"] if item["target"]["topic_id"] == topic["public_id"]]
    assert 1 <= len(topic_hits) <= 2
    assert len({item["target"]["section_id"] for item in topic_hits}) == len(topic_hits)
    project_only = hub.search("手眼标定", project_id=project, scope="project", limit=8)["items"]
    global_only = hub.search("手眼标定", project_id=project, scope="global", limit=8)["items"]
    assert {i["target"]["topic_id"] for i in project_only} <= {topic["public_id"]}
    assert ref["public_id"] in {i["target"]["topic_id"] for i in global_only}
    assert topic["public_id"] not in {i["target"]["topic_id"] for i in global_only}
    # 精确标题匹配信号
    titled = hub.search("手眼标定外部笔记", project_id=None, limit=5)["items"]
    assert titled and titled[0]["relevance"]["title"] is True
    assert not hub.search("zxqvnonexistentterm", project_id=project)["items"]


def test_hub_semantic_threshold_for_db_and_textbook(conn, project):
    def mapping(text):
        if "qzxv" in text or "量子" in text or "SQL" in text:
            return [1.0, 0.0]
        return [0.0, 1.0]

    embedder = MapEmbedder(mapping, model_id="semantic-threshold@2")
    hub = KnowledgeHub(conn, library=get_learning_library(), embedder=embedder)
    topic = hub.save_topic(
        project_id=project,
        title="量子计算专题",
        summary="量子比特与门",
        body="## 原理 {#p}\n\n量子计算用叠加和纠缠表示状态。",
    )
    # 语义命中（查询词不在正文里）
    hit = hub.search("qzxv", project_id=project, kinds=["topic"], limit=3)["items"]
    assert hit and hit[0]["target"]["topic_id"] == topic["public_id"]
    assert "semantic" in hit[0]["relevance"]["matched_by"]
    # 低相似度不返回
    assert hub.search("unrelatedzzz", project_id=project, kinds=["topic"], limit=3)["items"] == []
    # 教材同样可以走语义通道；只命中 SQL 相关章节
    book = hub.search("qzxv", limit=3)["items"]
    assert book and book[0]["kind"] == "textbook"
    assert "semantic" in book[0]["relevance"]["matched_by"]


def test_legacy_cognition_migration_marks_and_downgrades(conn, tmp_path):
    from codeinsight.storage.sqlite import ensure_schema

    path = tmp_path / "legacy-cognition.db"
    ensure_schema(path)
    with open_sqlite(path) as raw:
        raw.execute(
            "INSERT INTO user_cognition(project_id,project_key,category,key,summary,detail,metadata_json,weight) "
            "VALUES (NULL,0,'preference','old','旧偏好','旧记录','{}',2.0)"
        )
        raw.execute(
            "INSERT INTO user_cognition(project_id,project_key,category,key,summary,detail,metadata_json,weight) "
            "VALUES (NULL,0,'preference','manual','手动偏好','用户保存','{\"source\":\"user_manual\"}',1.5)"
        )
        raw.execute("PRAGMA user_version=7")
        raw.commit()
    assert ensure_schema(path) == "migrated"
    with open_sqlite(path, row_factory=True) as raw:
        rows = {
            r["key"]: r
            for r in raw.execute("SELECT key,metadata_json,weight FROM user_cognition").fetchall()
        }
        legacy_meta = json.loads(rows["old"]["metadata_json"])
        manual_meta = json.loads(rows["manual"]["metadata_json"])
        assert legacy_meta.get("legacy_unverified") is True
        assert rows["old"]["weight"] == 1.0
        assert "legacy_unverified" not in manual_meta and rows["manual"]["weight"] == 1.5
    assert ensure_schema(path) == "current"


async def test_runtime_recall_skips_legacy_and_session_records(conn, project, hub):
    cognition.upsert_record(
        conn,
        category="obstacle",
        key="legacy-obstacle",
        summary="旧障碍：手眼标定",
        detail="自动生成的旧记录",
        project_id=project,
        metadata={"legacy_unverified": True},
    )
    cognition.upsert_record(
        conn,
        category="explored_tech",
        key="unrelated-sql",
        summary="探索过 SQL 优化",
        detail="某次无关讨论",
        project_id=project,
        metadata={"source": "user_question"},
    )
    cognition.upsert_record(
        conn,
        category="preference",
        key="style-diagram",
        summary="偏好图示解释",
        detail="用户明确表示希望用示意图理解复杂概念",
        project_id=None,
        metadata={"source": "model_memory", "scope": "personal"},
    )
    cognition.upsert_record(
        conn,
        category="expression_request",
        key="style-table",
        summary="当前表达需求：偏好表格对比",
        detail="另一个会话的临时需求",
        project_id=project,
        metadata={"scope": "session", "conversation_id": "other-conversation"},
    )
    provider = ScriptProvider([ScriptStep(text="用手眼标定的坐标图来理解。")])
    runtime = AgentRuntime(provider=provider, registry=ToolRegistry(), conn=conn, hub=hub)
    await runtime.run(project_id=project, question="手眼标定怎么理解", conversation_id="current")
    sent = str(provider.calls[0][1])
    # 只注入精简核心画像；探索记忆、旧记录、临时需求不无条件注入。
    assert "偏好图示解释" in sent
    assert "旧障碍" not in sent and "SQL 优化" not in sent and "另一个会话的临时需求" not in sent
    assert len(sent) < 6000


def test_memory_search_filters_and_semantics(conn, project):
    cognition.upsert_record(
        conn,
        category="explored_tech",
        key="calib-1",
        summary="手眼标定推导",
        detail="讨论过 AX=XB 方程",
        project_id=project,
    )
    cognition.upsert_record(
        conn,
        category="obstacle",
        key="legacy-h",
        summary="旧障碍：手眼标定",
        detail="自动生成的旧记录",
        project_id=project,
        metadata={"legacy_unverified": True},
    )
    other_project = reserve_project_id(conn)
    conn.execute(
        "INSERT INTO project(id, name, root_path) VALUES (?,?,?)",
        (other_project, "other", str(Path.cwd())),
    )
    conn.commit()
    cognition.upsert_record(
        conn,
        category="explored_tech",
        key="other-project",
        summary="手眼标定另一个项目",
        project_id=other_project,
    )
    hits = cognition.search_records(conn, "手眼标定", project_id=project)
    assert [h["summary"] for h in hits] == ["手眼标定推导"]
    assert hits[0]["match"]["keyword"] is True
    assert cognition.search_records(conn, "完全无关zzz", project_id=project) == []


async def test_memory_tools_upsert_search_update_delete(conn, project, hub):
    from codeinsight.agent.tools_memory import build_memory_tools

    tools = {t.name: t for t in build_memory_tools(ToolServices(conn=conn, project_id=project, repo_root="."))}
    search_tool, update_tool = tools["search_user_memory"], tools["update_user_memory"]
    ctx = ToolContext(project_id=project, repo_root=".", conversation_id="c1", question="")

    # 无相关记忆时返回空
    empty = await search_tool.run({"query": "量子色动力学"}, ctx)
    assert empty.error is None and empty.data["items"] == []

    created = await update_tool.run(
        {
            "category": "preference",
            "key": "explain-style",
            "summary": "偏好先从直觉和图形入手，再讲公式",
            "detail": "用户明确要求记住",
        },
        ctx,
    )
    assert created.error is None, created.content
    record = created.data["record"]
    assert record["project_id"] is None  # 核心画像跨项目
    assert record["metadata"]["source"] == "model_memory"
    assert record["metadata"]["scope"] == "personal"

    # 同一 key 再次 upsert 合并而非重复
    merged = await update_tool.run(
        {"category": "preference", "key": "explain-style", "summary": "偏好先图形后公式"},
        ctx,
    )
    assert merged.error is None
    assert merged.data["record"]["id"] == record["id"]
    prefs = cognition.list_records(conn, project_id=project, category="preference")
    assert len(prefs) == 1 and prefs[0]["summary"] == "偏好先图形后公式"

    tech = await update_tool.run(
        {
            "category": "explored_tech",
            "key": "hand-eye",
            "summary": "讨论过手眼标定 AX=XB",
            "detail": "项目内探索",
        },
        ctx,
    )
    assert tech.error is None and tech.data["record"]["project_id"] == project

    found = await search_tool.run({"query": "手眼标定"}, ctx)
    assert found.error is None and any("手眼标定" in i["summary"] for i in found.data["items"])
    found_pref = await search_tool.run({"query": "图形 公式 偏好"}, ctx)
    assert any(i["category"] == "preference" for i in found_pref.data["items"])

    # 通过 record_id 纠正过时信息
    corrected = await update_tool.run(
        {
            "record_id": tech.data["record"]["id"],
            "category": "explored_tech",
            "summary": "已学完手眼标定，转向多相机标定",
        },
        ctx,
    )
    assert corrected.error is None and "多相机标定" in corrected.data["record"]["summary"]

    deleted = await update_tool.run({"action": "delete", "record_id": tech.data["record"]["id"]}, ctx)
    assert deleted.error is None and deleted.data["deleted"] is True
    after_delete = await search_tool.run({"query": "多相机标定"}, ctx)
    assert after_delete.error is None and not any("多相机标定" in i["summary"] for i in after_delete.data["items"])

    # 自动行为记录受保护，不能在记忆工具里删改
    from codeinsight.models import Answer

    cognition.record_turn(
        conn, project_id=project, project_name="demo", question="深度相机怎么用", answer=Answer(text="...")
    )
    project_rec = next(r for r in cognition.list_records(conn, project_id=project) if r["category"] == "explored_project")
    protected = await update_tool.run({"action": "delete", "record_id": project_rec["id"]}, ctx)
    assert protected.error == "protected_record"

    # 参数校验
    assert (await update_tool.run({"category": "preference"}, ctx)).error == "bad_request"
    assert (await search_tool.run({"query": " "}, ctx)).error == "bad_request"


async def test_save_knowledge_topic_edits_specific_section_and_checks_ownership(conn, project, hub):
    tool = next(t for t in build_knowledge_tools(hub, project_id=project) if t.name == "save_knowledge_topic")
    ctx = ToolContext(project_id=project, repo_root=".", conversation_id="c1", question="")
    other_project = reserve_project_id(conn)
    conn.execute(
        "INSERT INTO project(id, name, root_path) VALUES (?,?,?)",
        (other_project, "other", str(Path.cwd())),
    )
    conn.commit()
    created = await tool.run(
        {
            "title": "手眼标定专题",
            "summary": "标定原理",
            "body": "## 原理 {#theory}\n\n相机到基座的变换。\n\n## 步骤 {#steps}\n\n采集标定板数据。",
        },
        ctx,
    )
    assert created.error is None, created.content
    topic_id = created.data["topic"]["topic_id"]
    v1 = created.data["topic"]["version"]

    def read_body() -> str:
        return store.get_item_by_public_id(conn, topic_id)["body"]

    # 替换指定章节：其他章节和顺序保持不变
    replaced = await tool.run(
        {
            "topic_id": topic_id,
            "section_id": "theory",
            "body": "AX=XB 方程描述两个位姿之间的变换关系。",
        },
        ctx,
    )
    assert replaced.error is None, replaced.content
    body = read_body()
    assert "AX=XB" in body and "采集标定板数据" in body
    assert body.index("{#theory}") < body.index("{#steps}")
    assert "相机到基座的变换" not in body
    assert replaced.data["topic"]["version"] != v1

    # 在指定章节内追加
    appended = await tool.run(
        {
            "topic_id": topic_id,
            "section_id": "steps",
            "section_append": True,
            "body": "再进行手眼标定实验验证。",
        },
        ctx,
    )
    assert appended.error is None, appended.content
    body = read_body()
    assert "采集标定板数据" in body and "再进行手眼标定实验验证" in body

    # 新增章节并改标题
    added = await tool.run(
        {"topic_id": topic_id, "section_id": "pitfalls", "section_title": "常见问题", "body": "标定板运动要充足。"},
        ctx,
    )
    assert added.error is None, added.content
    body = read_body()
    assert "## 常见问题 {#pitfalls}" in body
    renamed = await tool.run(
        {
            "topic_id": topic_id,
            "section_id": "pitfalls",
            "section_title": "注意事项",
            "body": "标定板运动要充足，避免纯旋转。",
        },
        ctx,
    )
    assert renamed.error is None, renamed.content
    body = read_body()
    assert "## 注意事项 {#pitfalls}" in body

    # 跨项目不能修改
    other_ctx = ToolContext(project_id=other_project, repo_root=".", conversation_id="c1", question="")
    denied = await tool.run({"topic_id": topic_id, "section_id": "theory", "body": "别的项目改动"}, other_ctx)
    assert denied.error == "save_failed" and "另一个项目" in denied.content
    assert "别的项目改动" not in read_body()

    # 参数校验
    assert (await tool.run({"body": "只有正文"}, ctx)).error == "bad_request"
    assert (await tool.run({"title": "新专题", "body": "x", "section_title": "节"}, ctx)).error == "bad_request"
    assert (await tool.run({"topic_id": topic_id, "section_append": True, "body": "x"}, ctx)).error == "bad_request"
    assert (await tool.run({"topic_id": "topic-999", "body": "x"}, ctx)).error == "topic_not_found"


async def test_save_knowledge_topic_filters_sources_to_observed(conn, project, hub):
    tool = next(t for t in build_knowledge_tools(hub, project_id=project) if t.name == "save_knowledge_topic")
    observed = {
        "citations": [{"path": "src/calib.py", "line": 10}],
        "knowledge": [
            {
                "target": {"topic_id": "topic-1", "title": "标定原理", "href": "/learn/topic-1"},
                "sources": [],
            }
        ],
        "web": [{"url": "https://example.com/calib", "title": "Calibration Guide"}],
    }
    ctx = ToolContext(
        project_id=project, repo_root=".", conversation_id="c1", question="", observed_sources=observed
    )
    result = await tool.run(
        {
            "title": "来源校验专题",
            "body": "## 原理 {#p}\n\n正文。",
            "sources": [
                {"title": "编造网页", "url": "https://fake.example.com/x"},
                {"title": "Calibration Guide", "url": "https://example.com/calib"},
                {"path": "src/calib.py"},
                {"path": "src/never_read.py"},
            ],
        },
        ctx,
    )
    assert result.error is None, result.content
    assert result.data["ignored_sources"] == 2
    urls = {s.get("url") for s in result.data["sources"]}
    assert "https://example.com/calib" in urls and "https://fake.example.com/x" not in urls
    assert any(s.get("path") == "src/calib.py" for s in result.data["sources"])
    assert any(s.get("topic_id") == "topic-1" for s in result.data["sources"])
    stored_sources = store.get_item_by_public_id(conn, result.data["topic"]["topic_id"])["sources"]
    assert all(s.get("url") != "https://fake.example.com/x" for s in stored_sources)

    # 无 observed_sources 时保持兼容（旧调用/HTTP 直接调用）
    compat = await tool.run(
        {"title": "兼容专题", "body": "## 原理 {#p}\n\n正文。", "sources": [{"title": "手动来源"}]},
        ToolContext(project_id=project, repo_root=".", conversation_id="c1", question=""),
    )
    assert compat.error is None and compat.data["ignored_sources"] == 0
    assert compat.data["sources"] == [{"title": "手动来源"}]
