"""验证提示装配、追问上下文、续讲隔离与预算；不以假模型输出证明回答风格。"""

from __future__ import annotations

import json

import pytest

from codeinsight.agent.context import ContextBudget, message_bytes
from codeinsight.agent.followup import prepare_followup
from codeinsight.agent.prompts import COGNITION_SYSTEM_PROMPT, REPLY_SYSTEM_PROMPT, SYSTEM_PROMPT
from codeinsight.agent.runtime import AgentRuntime
from codeinsight.agent.session import ConversationStore
from codeinsight.agent.tool import ToolRegistry, ToolResult
from codeinsight.cognitive.concepts.explain import explain
from codeinsight.cognitive.concepts.ontology import Concept, DetectionRules
from codeinsight.llm.provider import StreamChunk, ToolCall
from codeinsight.models import ConceptDepth
from codeinsight.storage.conversations import ConversationRepository, PersistentConversationStore
from codeinsight.storage.sqlite import db_path, open_sqlite


class PromptProbe:
    model_id = "offline-teaching-probe"

    def __init__(self, text="先沿着这个值看一步。"):
        self.text = text
        self.calls = []

    async def stream_with_tools(self, system, messages, tools, **kwargs):
        self.calls.append((system, messages, kwargs))
        yield StreamChunk(text=self.text, finish_reason="stop")

    async def complete(self, system, messages, **kwargs):
        self.calls.append((system, messages, kwargs))
        return json.dumps({"summary": self.text, "inferences": []}, ensure_ascii=False)


def test_cognition_and_reply_prompts_are_separate():
    assert SYSTEM_PROMPT == COGNITION_SYSTEM_PROMPT
    assert "你是 CodeInsight 的项目认知 Agent" in COGNITION_SYSTEM_PROMPT
    assert "你是 CodeInsight，一个熟悉软件项目" in REPLY_SYSTEM_PROMPT
    assert COGNITION_SYSTEM_PROMPT != REPLY_SYSTEM_PROMPT
    assert "propose_execution" in COGNITION_SYSTEM_PROMPT
    assert "save_knowledge_topic" in COGNITION_SYSTEM_PROMPT
    assert "web_search" in COGNITION_SYSTEM_PROMPT
    assert "标记为 `svg` 的围栏块" in REPLY_SYSTEM_PROMPT
    assert "标记为 `svg` 的围栏块" not in COGNITION_SYSTEM_PROMPT
    assert "开发任务是怎么完成的" not in COGNITION_SYSTEM_PROMPT
    assert "SQL 用来向数据库表达你要哪些数据" not in COGNITION_SYSTEM_PROMPT


@pytest.mark.parametrize("limit", [600, 24_000])
async def test_runtime_uses_system_prompt_and_original_question_without_extra_calls(limit):
    provider = PromptProbe()
    store = ConversationStore()
    runtime = AgentRuntime(
        provider=provider,
        registry=ToolRegistry(),
        store=store,
        budget=ContextBudget(max_turn_bytes=limit, max_message_bytes=limit),
    )
    await runtime.run(project_id=1, question="SQL 是什么？", conversation_id="c")
    assert len(provider.calls) == 1
    system, messages, parameters = provider.calls[0]
    assert system == SYSTEM_PROMPT
    assert messages[0]["content"].splitlines()[0] == "SQL 是什么？"
    assert sum(message_bytes(m) for m in messages) <= limit
    assert parameters == {"max_tokens": 100000, "temperature": 0.0}
    assert store.history("1:c")[0] == {"role": "user", "content": "SQL 是什么？"}
    assert "SQL 用来向数据库表达你要哪些数据" not in messages[0]["content"]


async def test_style_rules_do_not_inject_story_or_ground_invented_location():
    provider = PromptProbe("本项目在 [ghost.py:999] 验证 JWT。")
    answer = await AgentRuntime(provider=provider, registry=ToolRegistry()).run(
        project_id=1, question="JWT 是什么？"
    )
    assert "携带声明和签名" not in str(provider.calls[0][1])
    assert not answer.facts and not answer.citations
    assert answer.dropped_citations and "ghost.py:999" not in answer.text
    assert "验证 JWT" in answer.text and not answer.abstained


async def test_optional_context_yields_to_current_tool_result_in_turn_budget():
    class Inspect:
        name = "inspect_fixture"
        description = "离线资料"
        parameters = {"type": "object", "properties": {}}
        mutating = False

        async def run(self, arguments, ctx):
            return ToolResult("x" * 900)

    class WithTool(PromptProbe):
        async def stream_with_tools(self, system, messages, tools, **kwargs):
            self.calls.append((system, messages, kwargs))
            if len(self.calls) == 1:
                yield StreamChunk(tool_calls=[ToolCall("t", "inspect_fixture", {})])
            else:
                yield StreamChunk(text="先读当前资料。", finish_reason="stop")

    provider = WithTool()
    await AgentRuntime(
        provider=provider,
        registry=ToolRegistry([Inspect()]),
        budget=ContextBudget(max_turn_bytes=1200, max_message_bytes=1200),
    ).run(project_id=1, question="SQL 是什么？")
    assert len(provider.calls) == 2
    messages = provider.calls[-1][1]
    assert any(m["role"] == "tool" and m["content"] == "x" * 900 for m in messages)
    assert sum(message_bytes(m) for m in messages) <= 1200


def _save(repo, pid, cid, rid, question, text):
    repo.reserve(pid, cid, rid, question, None)
    repo.event(pid, cid, rid, "answer", {"text": text})
    repo.event(pid, cid, rid, "done", {})


@pytest.fixture
def feedback_history(conn, data_dir):
    conn.execute("INSERT INTO project(id,name,root_path) VALUES(1,'one','missing')")
    conn.execute("INSERT INTO project(id,name,root_path) VALUES(2,'two','missing')")
    conn.commit()
    repo = ConversationRepository(conn)
    _save(repo, 1, "c", "base", "函数参数是什么？", "greet 的 name 留一个位置，传入小林。")
    _save(repo, 1, "c", "again", "听不懂", "同一次 greet 调用里，name 的值是小林。")
    _save(repo, 1, "other", "unrelated", "JWT 是什么？", "绝不能串入另一会话的签名例子。")
    _save(repo, 2, "c", "other-project", "对象引用", "绝不能串入另一项目的列表例子。")
    return db_path(data_dir)


def test_followup_provides_topic_context_without_explanation_instructions(feedback_history):
    with open_sqlite(feedback_history, row_factory=True) as conn:
        result = prepare_followup(conn, 1, "c", "还是听不懂", [])
        assert result["kind"] == "rephrase" and result["request_id"] == "again"
        assert "上一轮问题" in result["note"]
        assert "函数参数是什么？" in result["note"]
        assert "小林" not in result["note"] and "绝不能串入" not in result["note"]
        assert "请" not in result["note"] and "需要" not in result["note"]
        assert "teaching_context" not in result
        assert prepare_followup(conn, 1, "c", "入口在哪里？", []) is None
        fresh = prepare_followup(conn, 1, "fresh", "听不懂", [])
        assert fresh["kind"] == "clarification" and "上一轮问题" not in fresh["note"]
    with open_sqlite(feedback_history, row_factory=True) as conn:
        restored = prepare_followup(conn, 1, "c", "还是听不懂", [])
        assert restored == result


async def test_production_runtime_passes_minimal_followup_context(feedback_history):
    with open_sqlite(feedback_history, row_factory=True) as conn:
        provider = PromptProbe()
        answer = await AgentRuntime(
            provider=provider,
            registry=ToolRegistry(),
            conn=conn,
            store=PersistentConversationStore(conn),
        ).run(project_id=1, conversation_id="c", question="还是听不懂")
        assert len(provider.calls) == 1 and answer.response_kind == "rephrase"
        sent_users = chr(10).join(str(m.get("content")) for m in provider.calls[0][1] if m["role"] == "user")
        assert "上一轮问题" in sent_users and "函数参数是什么？" in sent_users
        assert "绝不能串入" not in str(provider.calls[0][1])
        assert "请重新" not in sent_users and "需要" not in sent_users
        state = ConversationRepository(conn).get(1, "c")["exploration_state"]
        assert "mastered" not in state and "teaching_context" not in state


@pytest.mark.parametrize("question", ["换个例子", "能不能画个图", "用表说明", "再详细一点"])
def test_explicit_representation_requests_keep_the_same_conversation(feedback_history, question):
    with open_sqlite(feedback_history, row_factory=True) as conn:
        result = prepare_followup(conn, 1, "c", question, [])
        assert result["kind"] == "rephrase" and result["request_id"] == "again"
        assert "上一轮问题" in result["note"]


async def test_deep_uses_same_contract_and_preserves_source_budget_and_json_contract():
    concept = Concept("jwt", "JWT", "auth", "声明与签名", "验证", "代价", "替代", DetectionRules())
    provider = PromptProbe("签名用于核对声明有没有被改动。")
    for content in ("已读取的教材", "字" * 7800):
        result = await explain(
            concept,
            depth=ConceptDepth.DEEP,
            provider=provider,
            knowledge_content=content,
        )
        assert result.llm_used and not result.error and not result.facts
        system, messages, parameters = provider.calls[-1]
        payload = json.loads(messages[0]["content"])
        assert "待分析的数据" in system
        assert payload["knowledge"] == content
        assert len(messages[0]["content"].encode("utf-8")) <= 24_000
        assert parameters == {"max_tokens": 100000, "temperature": 0.0}
    assert "teaching_guidance" not in payload
