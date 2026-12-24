"""第二阶段请求级取证回归，使用脚本化模型，不访问外部服务。"""

import hashlib
import json

from codeinsight.agent.context import ContextBudget, message_bytes
from codeinsight.agent.recovery import ToolRecovery
from codeinsight.agent.request_cache import RequestCache
from codeinsight.agent.runtime import AgentRuntime, RuntimeConfig
from codeinsight.agent.tool import ToolRegistry, ToolResult
from codeinsight.llm.provider import StreamChunk, ToolCall


class Reader:
    name = "read_file"
    description = "测试文件"
    parameters = {}
    mutating = False

    def __init__(self):
        self.calls = []

    async def run(self, arguments, ctx):
        self.calls.append(arguments)
        path = arguments["path"]
        first = arguments.get("start_line", 1)
        last = arguments.get("end_line", 100)
        data = dict(
            path=path,
            start_line=first,
            end_line=last,
            citations=[
                dict(
                    path=path,
                    lineno=first,
                    end_lineno=last,
                    source_kind="workspace",
                    snippet="def compute():",
                )
            ],
        )
        return ToolResult(f"{first:6}  def compute():\n" + "x" * 1200, data)


class Script:
    model_id = "offline"

    def __init__(self, batches):
        self.batches = batches
        self.history = []

    async def stream_with_tools(self, system, messages, tools, **kwargs):
        i = len(self.history)
        self.history.append((messages, tools))
        if not tools or i >= len(self.batches):
            yield StreamChunk(text="当前仅确认已读部分，未核实其余依赖。", finish_reason="stop")
        else:
            yield StreamChunk(
                tool_calls=[
                    ToolCall(f"t{i}-{j}", "read_file", a) for j, a in enumerate(self.batches[i])
                ],
                finish_reason="tool_calls",
            )


def runtime(reader, provider, **kwargs):
    return AgentRuntime(provider=provider, registry=ToolRegistry([reader]), **kwargs)


async def test_reuse_and_isolation():
    reader = Reader()
    batch = [
        {"path": "a.py"},
        {"start_line": 1, "path": "a.py", "end_line": 200},
        {"path": "a.py", "start_line": 23, "end_line": 61},
    ]
    for _ in range(2):
        provider = Script([batch] * 8)
        answer = await runtime(reader, provider).run(project_id=1, question="解释函数")
        assert not answer.incomplete and not answer.error
        assert len(provider.history) == 5 and not provider.history[-1][1]
        assert len([m for m in provider.history[1][0] if m["role"] == "tool"]) == 3
        assert "复用" in str(provider.history[1])
    assert len(reader.calls) == 2


async def test_compression_and_cross_file_budget():
    reader = Reader()
    provider = Script([[{"path": f"unit{i}.py"}] for i in range(12)])
    budget = ContextBudget(max_turn_bytes=4100, max_message_bytes=1800)
    answer = await runtime(
        reader, provider, budget=budget, config=RuntimeConfig(max_lookup_calls=9)
    ).run(project_id=1, question="分析不同文件的计算过程")
    assert len(reader.calls) == 9 and len(provider.history) == 10
    messages, tools = provider.history[-1]
    assert not tools and "未核实" in answer.text and not answer.incomplete
    assert "unit0.py:1-100" in str(messages) and "def compute" in str(messages)
    assert "unit8.py" in str(messages) and "分析不同文件" in str(messages)
    assert sum(map(message_bytes, messages)) <= 4100
    assert not any(m.get("tool_call_id") == "t0-0" for m in messages)


async def test_small_shifts_do_not_reset_progress():
    reader = Reader()
    provider = Script(
        [[{"path": "calc.py", "start_line": i, "end_line": i + 99}] for i in range(1, 10)]
    )
    answer = await runtime(reader, provider).run(project_id=1, question="计算原理")
    assert len(reader.calls) == 4 and not answer.incomplete
    assert reader.calls[-1]["end_line"] == 103


async def test_model_can_finish_as_soon_as_ready():
    reader = Reader()
    provider = Script([[{"path": "ok.py"}]])
    answer = await runtime(reader, provider).run(project_id=1, question="解释计算")
    assert answer.text and len(provider.history) == 2 and len(reader.calls) == 1


async def test_explicit_model_limit_reserves_final_turn():
    reader = Reader()
    provider = Script([[{"path": "a.py"}]] * 6)
    answer = await runtime(reader, provider, config=RuntimeConfig(max_model_turns=2)).run(
        project_id=1, question="解释方法"
    )
    assert not provider.history[-1][1] and len(provider.history) == 2
    assert answer.text and not answer.incomplete


async def test_failed_read_retries_and_no_evidence():
    class Failure(Reader):
        async def run(self, arguments, ctx):
            self.calls.append(arguments)
            return ToolResult("暂时不可用", error="read_failed")

    reader = Failure()
    provider = Script([[{"path": "missing.py"}]] * 6)
    answer = await runtime(reader, provider).run(project_id=1, question="分析这个函数")
    assert len(reader.calls) == 3 and not answer.citations and "未核实" in answer.text
    assert "本轮工具调用已结束" in str(provider.history[-1])


async def test_mutating_tool_never_reused():
    reader = Reader()
    reader.mutating = True
    await runtime(reader, Script([[{"path": "abc.py"}] * 2])).run(project_id=1, question="测试")
    assert len(reader.calls) == 2


def test_workspace_validation(tmp_path):
    path = tmp_path / "entry.py"
    path.write_bytes(b"abc")
    cache = RequestCache(str(tmp_path))
    key, _ = cache.lookup("read_file", {"path": "entry.py"})
    result = ToolResult(
        "abc", dict(citations=[dict(content_sha256=hashlib.sha256(b"abc").hexdigest())])
    )
    cache.save(key, result)
    assert cache.lookup("read_file", {"path": "entry.py"})[1] is result
    search, _ = cache.lookup("search_files", {"query": " ABC   main "})
    cache.save(search, result)
    assert cache.lookup("search_files", {"query": "abc main"})[1] is result
    path.write_bytes(b"changed")
    assert not cache.lookup("read_file", {"path": "entry.py"})[1]
    assert not cache.lookup("search_files", {"query": "abc main"})[1]
    assert not cache.lookup("read_file", {"path": "entry.py", "target": {}})[1]


async def test_indexed_request_keeps_events(conn):
    conn.execute("INSERT INTO project(id,name,root_path) VALUES(1,'fixture','missing')")
    conn.execute(
        "INSERT INTO repo_state(project_id,head_commit,index_epoch,parser_version) VALUES(1,'',1,'fixture')"
    )
    conn.commit()
    reader = Reader()
    answer = await runtime(reader, Script([[{"path": "file.py"}] * 2]), conn=conn).run(
        project_id=1, question="解释"
    )
    rows = conn.execute(
        "SELECT payload_json FROM agent_event WHERE task_id=? AND type='tool.finished' ORDER BY id",
        (answer.task_id,),
    )
    assert [json.loads(row[0])["cache_hit"] for row in rows] == [False, True]
    assert len(reader.calls) == 1


def test_definition_and_use_survive_compression_and_search_plateau():
    state = ToolRecovery(question="哪里调用了计算函数？")
    for path, source in [
        ("formula.py", "def calculate(x):"),
        ("report.py", "value = calculate(row)"),
    ]:
        state.observe(
            "read_file",
            {},
            ToolResult(
                "     1  " + source,
                dict(citations=[dict(path=path, lineno=1, end_lineno=1, source_kind="workspace")]),
            ),
        )
    state.calls = 10
    state.end_turn(1, search_only=True)
    assert not state.stop_reason(5, 32, 40)
    state.end_turn(1, search_only=True)
    assert state.stop_reason(6, 32, 40) == "search_plateau"
    guide = state.guide(1200, "search_plateau")
    assert "def calculate" in guide and "value = calculate(row)" in guide
    assert "formula.py:1" in guide and "report.py:1" in guide


def test_index_search_defaults_and_failed_results():
    cache = RequestCache("")
    key, _ = cache.lookup("search_code", {"query": " identifier "})
    args = {"top_k": 8, "query": "identifier"}
    cache.save(key, ToolResult("失败", error="search_failed"))
    assert not cache.lookup("search_code", args)[1]
    hit = ToolResult("成功")
    cache.save(key, hit)
    assert cache.lookup("search_code", args)[1] is hit
    assert not cache.lookup("search_code", {**args, "top_k": 3})[1]


async def test_budget_closes_tools_before_continuation():
    class Short(Script):
        async def stream_with_tools(self, system, messages, tools, **kwargs):
            if tools:
                async for chunk in super().stream_with_tools(system, messages, tools, **kwargs):
                    yield chunk
            else:
                self.history.append((messages, tools))
                if len(self.history) == 2:
                    yield StreamChunk(text="初步结论", finish_reason="length")
                else:
                    yield StreamChunk(text="，仍需核对数据。", finish_reason="stop")

    provider = Short([[{"path": "a.py"}, {"path": "b.py"}]])
    reader = Reader()
    answer = await runtime(reader, provider, config=RuntimeConfig(max_lookup_calls=1)).run(
        project_id=1, question="解释"
    )
    assert len(reader.calls) == 1 and len(provider.history) == 3
    assert "初步结论，仍需核对数据。" in answer.text and not answer.incomplete
    assert "工具调用预算已达上限" in str(provider.history[1][0])
