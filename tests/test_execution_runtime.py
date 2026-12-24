"""会话模型工具触发执行计划与执行端点的集成测试。

离线：Provider/Driver 全假，真实部分只有迷你仓的 git 与索引。
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from codeinsight.agent.runtime import AgentRuntime, RuntimeConfig
from codeinsight.agent.tool import ToolRegistry
from codeinsight.agent.tools import ToolServices, build_tools
from codeinsight.config import settings
from codeinsight.llm.provider import StreamChunk, ToolCall
from codeinsight.storage.sqlite import db_path, ensure_schema, open_sqlite


class FakeProvider:
    """按轮回放流式片段：可由测试脚本化工具调用与最终正文。"""

    model_id = "fake-model@1"

    def __init__(self, turns: list[list[StreamChunk]] | None = None) -> None:
        self.turns = list(turns or [])
        self.calls: list[list[dict]] = []
        self.tools_seen: list[list[str]] = []

    async def complete(self, system, messages, **_kw) -> str:  # pragma: no cover
        raise AssertionError("新流程不应再调用计划器分类/规划")

    async def stream_with_tools(self, system, messages, tools, **_kw):
        self.calls.append(list(messages))
        self.tools_seen.append([tool["name"] for tool in tools])
        turn = (
            self.turns.pop(0)
            if self.turns
            else [StreamChunk(text="普通回答。", finish_reason="stop")]
        )
        for chunk in turn:
            yield chunk

    def complete_with_tools(self, *a, **kw):  # pragma: no cover 主循环不走到
        raise AssertionError("测试不期待非流式接口")


class FakeSearchTool:
    name = "search_code"
    description = "搜代码"
    parameters: dict = {}
    mutating = False

    async def run(self, arguments, ctx):
        from codeinsight.agent.tool import ToolResult

        return ToolResult(
            text="命中",
            data={
                "items": [{"path": "app.py", "lineno": 1, "qualname": "app.main"}],
                "citations": [],
            },
        )


@pytest.fixture
def mini(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    from codeinsight.cognitive.indexing import index_project

    data = tmp_path / "data"
    monkeypatch.setattr(settings, "data_dir", data)
    monkeypatch.setattr(settings, "executor", "claude-code")
    monkeypatch.setattr("codeinsight.execution.selection.shutil.which", lambda command: command)
    ensure_schema(db_path(data))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    for args in (
        ("init", "-q"),
        ("config", "user.email", "t@t"),
        ("config", "user.name", "t"),
        ("add", "-A"),
        ("commit", "-qm", "init"),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    index_project(db_path(data), root=repo, name="mini")
    conn = open_sqlite(db_path(data), row_factory=True)
    try:
        pid = int(conn.execute("SELECT id FROM project WHERE name = 'mini'").fetchone()["id"])
    finally:
        conn.close()
    return {"repo": repo, "pid": pid}


async def _collect(events: list, runtime, **kw):
    async def emit(ev):
        events.append(ev)

    return await runtime.run(emit=emit, **kw)


def _registry(mini: dict, *, execution_available: bool = True) -> ToolRegistry:
    """真实装配路径：执行器可用时才注册 propose_execution。"""
    services = ToolServices(
        conn=None,
        project_id=mini["pid"],
        repo_root=str(mini["repo"]),
        execution_available=execution_available,
    )
    return build_tools(services)


def _tool_turn(*calls: ToolCall) -> list[StreamChunk]:
    return [StreamChunk(tool_calls=list(calls), finish_reason="tool_calls")]


def _execution_count(mini: dict) -> int:
    conn = open_sqlite(db_path(settings.data_dir), row_factory=True)
    try:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM execution_task WHERE project_id=?", (mini["pid"],)
            ).fetchone()[0]
        )
    finally:
        conn.close()


def test_tool_propose_execution_creates_planned_task(mini: dict) -> None:
    provider = FakeProvider(
        [
            _tool_turn(
                ToolCall(
                    id="c1",
                    name="propose_execution",
                    arguments={
                        "intent": "给 app 加限流",
                        "files": ["app.py"],
                        "approach": "在 app 主入口加限流检查",
                        "risks": ["可能影响测试调用"],
                    },
                )
            ),
            [
                StreamChunk(text="执行计划已准备好，等你批准后开始。"),
                StreamChunk(finish_reason="stop"),
            ],
        ]
    )
    runtime = AgentRuntime(
        provider=provider,
        registry=_registry(mini),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=4),
    )
    events: list = []
    answer = asyncio.run(
        _collect(
            events,
            runtime,
            project_id=mini["pid"],
            conversation_id="conv-1",
            question="帮我给 app 加限流",
        )
    )

    assert "propose_execution" in provider.tools_seen[0]
    assert answer.execution is not None
    assert answer.execution["status"] == "planned"
    assert answer.execution["plan"] == {
        "intent": "给 app 加限流",
        "files": ["app.py"],
        "approach": "在 app 主入口加限流检查",
        "risks": ["可能影响测试调用"],
    }
    assert "执行计划" in answer.text
    assert "propose_execution" in answer.tools_used
    payload = next(e.data for e in events if e.type == "answer")
    assert payload["execution"]["task_id"] == answer.execution["task_id"]

    # 批准前只落 planned 任务，不执行任何驱动。
    from codeinsight.execution import orchestrator

    row = orchestrator.get_execution(mini["pid"], answer.execution["task_id"])
    assert row["status"] == "planned"
    assert row["conversation_id"] == "conv-1"
    assert row["question"] == "帮我给 app 加限流"
    # 第二轮模型看到工具结果，被明确告知等用户批准，而不是已执行。
    tool_messages = [m for m in provider.calls[1] if m.get("role") == "tool"]
    assert tool_messages and "等待用户批准" in tool_messages[-1]["content"]


def test_duplicate_propose_execution_only_creates_one_task(mini: dict) -> None:
    call = ToolCall(
        id="c1",
        name="propose_execution",
        arguments={"intent": "加限流", "files": ["app.py"], "approach": "改 app", "risks": []},
    )
    duplicate = ToolCall(id="c2", name="propose_execution", arguments={**call.arguments})
    provider = FakeProvider(
        [
            _tool_turn(call, duplicate),
            [StreamChunk(text="计划已生成，请批准。"), StreamChunk(finish_reason="stop")],
        ]
    )
    runtime = AgentRuntime(
        provider=provider,
        registry=_registry(mini),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=4),
    )
    events: list = []
    answer = asyncio.run(
        _collect(events, runtime, project_id=mini["pid"], question="帮我给 app 加限流")
    )

    assert answer.execution is not None
    assert _execution_count(mini) == 1
    assert answer.tools_used.count("propose_execution") == 1
    tool_messages = [m for m in provider.calls[1] if m.get("role") == "tool"]
    assert any("已经生成过" in m["content"] for m in tool_messages)


def test_invalid_execution_plan_falls_back_to_normal_answer(mini: dict) -> None:
    provider = FakeProvider(
        [
            _tool_turn(ToolCall(id="c1", name="propose_execution", arguments={})),
            [StreamChunk(text="具体要改哪里还需要再确认。"), StreamChunk(finish_reason="stop")],
        ]
    )
    runtime = AgentRuntime(
        provider=provider,
        registry=_registry(mini),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=4),
    )
    events: list = []
    answer = asyncio.run(_collect(events, runtime, project_id=mini["pid"], question="帮我改一下"))

    assert answer.execution is None
    assert answer.text == "具体要改哪里还需要再确认。"
    assert _execution_count(mini) == 0


def test_execution_unavailable_hides_tool_and_blocks_task(mini: dict) -> None:
    provider = FakeProvider(
        [
            _tool_turn(
                ToolCall(
                    id="c1",
                    name="propose_execution",
                    arguments={"intent": "加限流", "files": [], "approach": "", "risks": []},
                )
            ),
            [StreamChunk(text="普通回答。"), StreamChunk(finish_reason="stop")],
        ]
    )
    runtime = AgentRuntime(
        provider=provider,
        registry=_registry(mini, execution_available=False),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=3),
    )
    events: list = []
    answer = asyncio.run(
        _collect(events, runtime, project_id=mini["pid"], question="帮我给 app 加限流")
    )

    assert "propose_execution" not in provider.tools_seen[0]
    # 即使模型臆造调用，未知工具也不会建任务。
    assert answer.execution is None
    assert _execution_count(mini) == 0
    payload = next(e.data for e in events if e.type == "answer")
    assert payload["execution"] is None


def test_normal_question_untouched(mini: dict) -> None:
    provider = FakeProvider(
        [[StreamChunk(text="对话流程分几段。"), StreamChunk(finish_reason="stop")]]
    )
    runtime = AgentRuntime(
        provider=provider,
        registry=_registry(mini),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=1),
    )
    events: list = []
    answer = asyncio.run(
        _collect(events, runtime, project_id=mini["pid"], question="对话流程是怎么走的？")
    )

    assert answer.execution is None
    payload = next(e.data for e in events if e.type == "answer")
    assert payload["execution"] is None
    assert _execution_count(mini) == 0


def test_executor_off_disables_tool_and_meta(mini: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "executor", "off")
    from codeinsight.execution.selection import executor_available

    assert executor_available(mini["repo"]) is False
    provider = FakeProvider([[StreamChunk(text="普通回答。"), StreamChunk(finish_reason="stop")]])
    runtime = AgentRuntime(
        provider=provider,
        registry=ToolRegistry([FakeSearchTool()]),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=1),
    )
    events: list = []
    asyncio.run(_collect(events, runtime, project_id=mini["pid"], question="帮我修 app"))
    assert events[0].data["execution_enabled"] is False
    assert all(e.type != "answer" or e.data["execution"] is None for e in events)


def test_zcode_availability_requires_script(mini: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from codeinsight.execution.selection import executor_available

    monkeypatch.setattr(settings, "executor", "zcode")
    monkeypatch.setattr(settings, "executor_command", "")
    monkeypatch.setattr(settings, "executor_extra_args", "")
    monkeypatch.setattr("codeinsight.execution.selection.shutil.which", lambda command: "node")
    assert executor_available(mini["repo"]) is False  # 只有 node，没有 zcode 脚本

    monkeypatch.setattr(settings, "executor_extra_args", "missing/zcode.cjs")
    assert executor_available(mini["repo"]) is False

    script = mini["repo"] / "zcode.cjs"
    script.write_text("// zcode stub\n", encoding="utf-8")
    monkeypatch.setattr(settings, "executor_extra_args", str(script))
    assert executor_available(mini["repo"]) is True


# ─── 端点 ─────────────────────────────────────────────────────


def test_execution_endpoints_contract(mini: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from codeinsight.api.app import create_app
    from codeinsight.execution import orchestrator
    from fake_driver import FakeDriver

    monkeypatch.setattr(orchestrator, "driver_from_settings", lambda: FakeDriver(ok=True))
    client = TestClient(create_app())
    pid = mini["pid"]

    row = orchestrator.create_execution(
        pid, "改 app", {"intent": "x", "files": [], "approach": "", "risks": []}, None
    )
    tid = row["id"]

    # GET 形状（契约 §16.2）
    body = client.get(f"/projects/{pid}/executions/{tid}").json()
    assert body["status"] == "planned" and body["task_id"] == tid
    assert set(body) >= {"task_id", "status", "plan", "progress", "diff_summary", "change_card"}

    # planned 直接 merge → 409 契约错误形状
    res = client.post(f"/projects/{pid}/executions/{tid}/merge")
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "bad_request"

    # approve → 后台执行到 review（FakeDriver 秒级完成）
    assert client.post(f"/projects/{pid}/executions/{tid}/approve").json()["status"] == "executing"
    import time

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        body = client.get(f"/projects/{pid}/executions/{tid}").json()
        if body["status"] == "review":
            break
        time.sleep(0.1)
    assert body["status"] == "review"
    assert body["diff_summary"]["files_changed"] == 1

    # 未知任务 → 404
    res = client.get(f"/projects/{pid}/executions/exec-nope")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "bad_request"


def test_prompt_and_tool_encourage_propose_execution_for_feature_requests() -> None:
    """开发识别不能只认“修 bug”：加功能/加字段类措辞也要走 propose_execution。

    真机样本：用户说“为 TaskBoard 增加任务优先级功能”，模型只给了只读方案，
    没有调用 propose_execution。提示词与工具描述都要写明这是提交修改请求的方式，
    并且不能以“只能阅读”为由只给方案。
    """
    from codeinsight.agent.prompts import SYSTEM_PROMPT
    from codeinsight.agent.tools_execution import ProposeExecutionTool

    assert "propose_execution" in SYSTEM_PROMPT
    assert "加功能/增加功能" in SYSTEM_PROMPT
    assert "不要因为“当前只能阅读”" in SYSTEM_PROMPT

    description = ProposeExecutionTool.description
    assert "增加功能" in description
    assert "这是把修改请求交给执行流程的正确方式" in description


def test_dev_mode_hint_reaches_model_and_normal_question_has_none(mini: dict) -> None:
    """用户手动开启开发模式时附带执行指令；普通问答不附加关键词提醒。"""
    provider = FakeProvider([[StreamChunk(text="我先查看。", finish_reason="stop")]])
    runtime = AgentRuntime(
        provider=provider,
        registry=_registry(mini),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=1),
    )
    asyncio.run(
        _collect(
            [],
            runtime,
            project_id=mini["pid"],
            question="为这个项目增加任务优先级功能",
            dev_mode=True,
        )
    )
    first_user = next(m["content"] for m in provider.calls[0] if m["role"] == "user")
    assert "propose_execution" in first_user

    normal = FakeProvider([[StreamChunk(text="这是流程说明。", finish_reason="stop")]])
    runtime2 = AgentRuntime(
        provider=normal,
        registry=_registry(mini),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=1),
    )
    asyncio.run(
        _collect(
            [],
            runtime2,
            project_id=mini["pid"],
            question="对话流程是怎么走的？",
        )
    )
    normal_user = next(m["content"] for m in normal.calls[0] if m["role"] == "user")
    assert "propose_execution" not in normal_user


# ─── 输入区开发模式（dev_mode）────────────────────────────────


class _ReadTool:
    name = "read_file"
    description = "读文件"
    parameters: dict = {}
    mutating = False

    async def run(self, arguments, ctx):
        from codeinsight.agent.tool import ToolResult

        return ToolResult(
            content="print('v1')",
            data={
                "citations": [
                    {
                        "path": "app.py",
                        "lineno": 1,
                        "end_lineno": 1,
                        "qualname": "app.main",
                        "snippet": "print('v1')",
                        "source_kind": "workspace",
                    }
                ],
            },
        )


def test_dev_mode_creates_planned_task_without_tool_call(mini: dict) -> None:
    """dev_mode=True：模型未调用 propose_execution 也强制出计划卡，并带上已读证据文件。"""
    provider = FakeProvider(
        [
            _tool_turn(ToolCall(id="c1", name="read_file", arguments={"path": "app.py"})),
            [StreamChunk(text="已查看代码，准备给出方案。", finish_reason="stop")],
        ]
    )
    runtime = AgentRuntime(
        provider=provider,
        registry=ToolRegistry([_ReadTool()]),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=3),
    )
    events: list = []
    answer = asyncio.run(
        _collect(
            events,
            runtime,
            project_id=mini["pid"],
            question="这个项目的入口想改一下，先出个方案",
            dev_mode=True,
        )
    )
    assert answer.execution is not None
    assert answer.execution["status"] == "planned"
    assert "app.py" in answer.execution["plan"]["files"]
    assert _execution_count(mini) == 1
    # 首轮用户消息里注入了开发模式的强制指令。
    first_user = next(m["content"] for m in provider.calls[0] if m["role"] == "user")
    assert "开发模式已开启" in first_user
    payload = next(e.data for e in events if e.type == "answer")
    assert payload["execution"]["status"] == "planned"


def test_dev_mode_falls_back_when_executor_unavailable(
    mini: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """dev_mode=True 但执行器关闭：不建任务、不报错，回答不声称已执行。"""
    monkeypatch.setattr(settings, "executor", "off")
    provider = FakeProvider(
        [[StreamChunk(text="当前项目未启用执行器，无法创建执行任务。", finish_reason="stop")]]
    )
    runtime = AgentRuntime(
        provider=provider,
        registry=ToolRegistry([FakeSearchTool()]),
        repo_root=str(mini["repo"]),
        config=RuntimeConfig(max_model_turns=1),
    )
    events: list = []
    answer = asyncio.run(
        _collect(
            events,
            runtime,
            project_id=mini["pid"],
            question="帮我加一个功能",
            dev_mode=True,
        )
    )
    assert answer.execution is None
    assert _execution_count(mini) == 0
    first_user = next(m["content"] for m in provider.calls[0] if m["role"] == "user")
    assert "无法创建执行任务" in first_user


def test_query_endpoint_passes_dev_mode(mini: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP /query 接受 dev_mode 并落到运行时的强制计划路径。"""
    from codeinsight.api import query as query_module
    from codeinsight.api.app import create_app

    class Provider:
        model_id = "dev-mode-test"

        async def stream_with_tools(self, system, messages, tools, **kwargs):
            yield StreamChunk(text="已收到。", finish_reason="stop")

    monkeypatch.setattr(query_module, "_PROVIDER_FACTORY", lambda: Provider())
    with TestClient(create_app()) as client:
        res = client.post(
            "/query",
            json={
                "project_id": mini["pid"],
                "question": "请为 app 增加一个入口函数",
                "dev_mode": True,
            },
        )
    assert res.status_code == 200
    body = res.json()
    assert body["execution"] is not None
    assert body["execution"]["status"] == "planned"
    assert _execution_count(mini) == 1
