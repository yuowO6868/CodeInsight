"""双阶段会话：第一阶段认知材料不进入正文，第二阶段独立提示词与上下文生成回复。"""

from __future__ import annotations

from codeinsight.agent.context import ContextBudget
from codeinsight.agent.prompts import COGNITION_SYSTEM_PROMPT, REPLY_SYSTEM_PROMPT
from codeinsight.agent.runtime import AgentRuntime, RuntimeConfig
from codeinsight.agent.session import ConversationStore
from codeinsight.agent.tool import ToolRegistry, ToolResult
from codeinsight.llm.provider import StreamChunk, ToolCall


class TwoStageProvider:
    model_id = "main-cognition"

    def __init__(self):
        self.calls = []

    async def stream_with_tools(self, system, messages, tools, **kwargs):
        self.calls.append((system, messages, tools, kwargs))
        if len(self.calls) == 1:
            yield StreamChunk(
                tool_calls=[
                    ToolCall(
                        "read-1",
                        "read_file",
                        {"path": "a.py", "start_line": 1, "end_line": 2},
                    )
                ]
            )
            return
        yield StreamChunk(text="认知总结：a.py 定义 compute，返回输入值。", finish_reason="stop")


class ReplyProvider:
    model_id = "reply-model"

    def __init__(self):
        self.calls = []

    async def stream_with_tools(self, system, messages, tools, **kwargs):
        self.calls.append((system, messages, tools, kwargs))
        yield StreamChunk(text="compute 返回它的输入值。", finish_reason="stop")
        yield StreamChunk(text=" [a.py:1]", finish_reason="stop")


class Reader:
    name = "read_file"
    description = "read"
    parameters = {"type": "object", "properties": {}}
    mutating = False

    async def run(self, arguments, ctx):
        return ToolResult(
            "     1  def compute(value):\n     2      return value\n",
            {"citations": [{"path": "a.py", "lineno": 1, "end_lineno": 2, "qualname": "compute"}]},
        )



async def test_two_stage_keeps_cognition_internal_and_streams_only_reply():
    main = TwoStageProvider()
    reply = ReplyProvider()
    store = ConversationStore()
    runtime = AgentRuntime(
        provider=main,
        reply_provider=reply,
        registry=ToolRegistry([Reader()]),
        store=store,
        config=RuntimeConfig(max_tokens=1000, reply_temperature=0.6),
        budget=ContextBudget(),
    )
    events = []

    async def emit(event):
        events.append(event)

    answer = await runtime.run(
        project_id=1, question="compute 做什么？", conversation_id="c", emit=emit
    )

    # 第一阶段用认知提示词 + 工具；工具轮与认知总结不作为 delta 展示。
    assert main.calls[0][0] == COGNITION_SYSTEM_PROMPT
    assert main.calls[0][2] and main.calls[0][2][0]["name"] == "read_file"
    assert main.calls[1][2]  # 认知阶段最后一轮仍可使用工具
    assert not [e for e in events if e.type == "delta" and "认知总结" in e.data.get("text", "")]
    assert [e.data["text"] for e in events if e.type == "delta"] == ["compute 返回它的输入值。", " [a.py:1]"]

    # 第二阶段：独立系统提示词、无工具、无工具调用历史、包含认知材料和有效来源。
    assert len(reply.calls) == 1
    system, messages, tools, kwargs = reply.calls[0]
    assert system == REPLY_SYSTEM_PROMPT and REPLY_SYSTEM_PROMPT != COGNITION_SYSTEM_PROMPT
    assert tools == [] and kwargs["temperature"] == 0.6
    flat = str(messages)
    assert "认知总结：a.py 定义 compute" in flat
    assert "[a.py:1]" in flat
    assert "tool_calls" not in flat and '"role": "tool"' not in flat
    assert "认知总结" not in answer.text
    assert answer.text == "compute 返回它的输入值。 [a.py:1]"
    assert answer.cognition.strip() == "认知总结：a.py 定义 compute，返回输入值。"
    assert any("认知总结" in part for part in answer.commentary)
    assert answer.reply_model_id == "reply-model"
    assert answer.citations and answer.citations[0].path == "a.py"
    # 只有第二阶段正式回答进入对话历史。
    history = store.history("1:c")
    assert history[-1] == {"role": "assistant", "content": answer.text}
    assert "认知总结" not in str(history)
