"""离线验证长度恢复、工具隔离和会话持久化。"""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from codeinsight.agent.context import ContextBudget, message_bytes
from codeinsight.agent.runtime import AgentRuntime, RuntimeConfig
from codeinsight.agent.service import open_agent
from codeinsight.agent.tool import ToolRegistry, ToolResult
from codeinsight.api import query
from codeinsight.api.app import create_app
from codeinsight.config import Settings
from codeinsight.llm import openai_compat
from codeinsight.llm.provider import StreamChunk, ToolCall
from codeinsight.storage.conversations import ConversationRepository, PersistentConversationStore
from codeinsight.storage.sqlite import db_path


class Script:
    model_id = "offline"

    def __init__(self, *turns):
        self.turns = iter(turns)
        self.requests = []

    async def stream_with_tools(self, system, messages, tools, **options):
        self.requests.append((messages, tools, options))
        for chunk in next(self.turns):
            if isinstance(chunk, BaseException):
                raise chunk
            yield chunk


class Read:
    name = "read_file"
    description = "离线源码"
    parameters = {"type": "object", "properties": {}}
    mutating = False
    count = 0

    async def run(self, arguments, ctx):
        self.count += 1
        return ToolResult(
            "value = 1", data={"citations": [{"path": "app.py", "lineno": 1, "end_lineno": 2}]}
        )


def length(text):
    return StreamChunk(text=text, finish_reason="length")


def call(reason="tool_calls"):
    return StreamChunk(
        tool_calls=[ToolCall("id", "read_file", {"path": "app.py"})], finish_reason=reason
    )


async def run(provider, *, conn=None, tool=None, **kwargs):
    events = []
    if conn is not None:
        conn.execute("INSERT INTO project(id,name,root_path) VALUES(1,'demo','fixture')")
        conn.commit()
        repo = ConversationRepository(conn)
        repo.reserve(1, "c", "r", "入口", None)

    async def emit(event):
        events.append(event)
        if conn is not None:
            repo.event(1, "c", "r", event.type, event.data)

    runtime = AgentRuntime(
        provider=provider, registry=ToolRegistry([tool or Read()]), conn=conn, **kwargs
    )
    answer = await runtime.run(project_id=1, conversation_id="c", question="入口", emit=emit)
    assert events[-1].type == "done"
    assert sum(e.type == "done" for e in events) == 1
    assert sum(e.type == "answer" for e in events) == int(not answer.error)
    assert "".join(e.data["text"] for e in events if e.type == "delta") == answer.raw_text
    if conn is not None and not answer.error:
        saved = repo.turn(1, "c", "r")["answer"]
        assert saved["text"] == answer.text and saved["incomplete"] == answer.incomplete
        assert bool(PersistentConversationStore(conn).history("1:c")) == (not answer.incomplete)
    return answer


async def test_length_then_stop(conn):
    p = Script([length("小结：程序从")], [StreamChunk(text="main 启动。", finish_reason="stop")])
    a = await run(p, conn=conn)
    assert a.raw_text == "小结：程序从main 启动。" and not a.incomplete
    assert len(p.requests) == 2
    messages, tools, options = p.requests[1]
    assert not tools and options["tool_choice"] == "none"
    assert messages[-2] == {"role": "assistant", "content": "小结：程序从"}
    rows = conn.execute(
        "SELECT payload_json FROM agent_event WHERE type='model.finish' ORDER BY id"
    )
    assert [json.loads(row[0])["finish_reason"] for row in rows] == ["length", "stop"]


async def test_tool_once_overlap_and_citation():
    tool = Read()
    p = Script(
        [call()],
        [length("第一步，定位入口 [app.")],
        [StreamChunk(text="入口 "), StreamChunk(text="[app.py:1]。", finish_reason="stop")],
    )
    a = await run(p, tool=tool)
    assert a.raw_text == "第一步，定位入口 [app.py:1]。"
    assert tool.count == 1 and a.citations and not a.incomplete


async def test_exhausted(conn):
    p = Script([length("甲")], [length("乙")], [length("丙")])
    a = await run(p, conn=conn)
    assert len(p.requests) == 3 and a.incomplete and "甲乙丙" in a.text and "回答不完整" in a.text


@pytest.mark.parametrize(
    "chunk",
    [
        call("length"),
        call("content_filter"),
        StreamChunk(text="部分", finish_reason="error"),
        StreamChunk(finish_reason="tool_calls"),
    ],
)
async def test_no_unsafe_tool_or_retry(chunk):
    p = Script([chunk])
    tool = Read()
    a = await run(p, tool=tool)
    assert a.incomplete and not a.error and tool.count == 0 and len(p.requests) == 1


async def test_continuation_rejects_tool():
    tool = Read()
    a = await run(Script([length("已输出")], [call()]), tool=tool)
    assert a.incomplete and tool.count == 0 and "已输出" in a.text


async def test_cancel(conn):
    p = Script([length("已输出")], [StreamChunk(text="新增"), asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await run(p, conn=conn)
    assert len(p.requests) == 2
    assert conn.execute("SELECT status FROM agent_task").fetchone()[0] == "interrupted"
    assert "已输出新增" in str(ConversationRepository(conn).turn(1, "c", "r")["answer"])


async def test_timeout():
    p = Script([length("已输出")], [TimeoutError()])
    a = await run(p)
    assert a.error["code"] == "timeout" and a.raw_text == "已输出" and len(p.requests) == 2


async def test_budget_and_turn_cap():
    p = Script(
        [length("开头" + "甲" * 500 + "末尾")], [StreamChunk(text="补充", finish_reason="stop")]
    )
    a = await run(p, budget=ContextBudget(max_turn_bytes=350, max_message_bytes=180))
    messages = p.requests[1][0]
    assert sum(map(message_bytes, messages)) <= 350 and messages[-2]["content"].endswith("末尾")
    assert a.raw_text.startswith("开头") and a.raw_text.endswith("补充")
    p = Script([length("部分")])
    assert (await run(p, config=RuntimeConfig(max_model_turns=1))).incomplete
    assert len(p.requests) == 1


def test_env(tmp_path, monkeypatch, conn, data_dir):
    monkeypatch.delenv("CI_LLM_MAX_TOKENS", raising=False)
    env = tmp_path / "custom.env"
    env.write_text("CI_LLM_MAX_TOKENS=321")
    conn.execute("INSERT INTO project(id,name,root_path) VALUES(1,'demo','fixture')")
    conn.commit()
    session = open_agent(db_path(data_dir), 1, settings=Settings(_env_file=env))
    try:
        assert session.runtime.config.max_tokens == 321
    finally:
        session.close()
    with pytest.raises(ValidationError):
        Settings(llm_max_tokens=0, _env_file=None)


@pytest.mark.parametrize("reason", ["length", None])
async def test_wire(monkeypatch, reason):
    requests = []

    @asynccontextmanager
    async def fake(*args, **kwargs):
        requests.append(kwargs["json"])
        first = len(requests) == 1
        choice = {
            "delta": {"content": "正文" if first else "结束"},
            "finish_reason": reason if first else "stop",
        }
        yield httpx.Response(
            200, text="data: " + json.dumps({"choices": [choice]}) + "\n\ndata: [DONE]\n"
        )

    monkeypatch.setattr(openai_compat, "stream_with_retry", fake)
    provider = openai_compat.OpenAICompatProvider(
        base_url="https://example.invalid", model="offline", api_key="dummy"
    )
    a = await run(provider, config=RuntimeConfig(max_tokens=321))
    assert all(req["max_tokens"] == 321 for req in requests)
    if reason:
        assert len(requests) == 2 and "tools" not in requests[-1] and a.raw_text == "正文结束"
    else:
        assert len(requests) == 1 and a.incomplete and "正文" in a.raw_text


def test_http_sse_and_replay(monkeypatch, conn):
    conn.execute("INSERT INTO project(id,name,root_path) VALUES(1,'demo','fixture')")
    conn.commit()
    provider = Script(
        [length("小结：程序从")],
        [length("入口启动")],
        [StreamChunk(text="，进入主流程。", finish_reason="stop")],
    )
    monkeypatch.setattr(query, "_PROVIDER_FACTORY", lambda: provider)
    client = TestClient(create_app())
    body = {
        "project_id": 1,
        "conversation_id": "c",
        "request_id": "r",
        "question": "程序怎样启动？",
    }
    response = client.post("/query/stream", json=body)
    assert response.status_code == 200
    events = [
        (line.splitlines()[0][7:], json.loads(line.splitlines()[1][6:]))
        for line in response.text.split("\n\n")
        if line.startswith("event: ")
    ]
    names = [name for name, _ in events]
    assert names[0] == "meta" and names[-2:] == ["answer", "done"]
    assert names.count("answer") == names.count("done") == 1
    text = "".join(data["text"] for name, data in events if name == "delta")
    assert text == events[-2][1]["raw_text"] == "小结：程序从入口启动，进入主流程。"
    assert not events[-2][1]["incomplete"]
    replay = client.post("/query", json=body)
    assert replay.status_code == 200 and replay.json()["text"] == events[-2][1]["text"]
    assert len(provider.requests) == 3
    assert conn.execute("SELECT count(*) FROM conversation_turn").fetchone()[0] == 1


async def test_long_markdown_preserves_code_and_repeated_tail(conn):
    prefix = "## 启动流程\n\n" + "调用过程。" * 879
    partial = prefix.ljust(4423 - len("    return cli.")) + "    return cli."
    p = Script(
        [length(partial)],
        [StreamChunk(text="return "), StreamChunk(text="cli.main()", finish_reason="stop")],
    )
    a = await run(p, conn=conn)
    assert len(partial) == 4423
    assert a.raw_text == partial + "main()" and not a.incomplete


async def test_no_progress_does_not_silently_complete():
    p = Script(
        [length("回答暂时停在这里")], [StreamChunk(text="回答暂时停在这里", finish_reason="stop")]
    )
    a = await run(p)
    assert a.incomplete and a.raw_text.count("回答暂时停在这里") == 1


async def test_insufficient_room_does_not_resend():
    p = Script([length("保留正文")])
    a = await run(p, budget=ContextBudget(max_turn_bytes=90, max_message_bytes=60))
    assert a.incomplete and a.raw_text.startswith("保留正文") and len(p.requests) == 1
