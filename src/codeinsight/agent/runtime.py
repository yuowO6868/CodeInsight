"""Agent 运行时（源文档 §3.1 第一层「任务规划与工具调用」，A12）。

循环很短，但它要同时守住四件事：

1. **上下文有界**：每轮 ≤16 次工具调用、两层字节预算（`context.py`）；
   总轮次默认不限，持续到模型完成、用户停止或真实错误。
2. **可追溯**：每条证据都进 grounded 集合；对不上的 `file:line` 标为未核实，
   不授予跳转或事实资格；原文与可读解释仍保留（请求 0013）。
3. **可复现**：每一步先落 `agent_event`，再由同一份记录折回 messages。
4. **诚实**：取证状态与正文分别呈现，不将未检索误报为检索无命中。

事件流（SSE 契约 §8.3）通过 `emit` 回调交出：
`meta → (tool|evidence|delta)* → answer → done`，`answer` 与 `done` 各恰好一次。
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codeinsight.agent.answer import GroundedFile, Grounding, split_answer
from codeinsight.agent.answer_body import is_answer_attachment, merge_answer_body
from codeinsight.agent.context import (
    ContextBudget,
    assemble,
    assemble_reply,
    message_bytes,
    reply_background,
    reply_question,
    truncate_bytes,
)
from codeinsight.agent.continuation import ContinuationPrefix, continuation_messages
from codeinsight.agent.evidence_review import assess, record_check
from codeinsight.agent.exploration import normalize, plain, version
from codeinsight.agent.followup import prepare_followup
from codeinsight.agent.ledger import EventLedger, new_task_id
from codeinsight.agent.prompts import COGNITION_SYSTEM_PROMPT, REPLY_SYSTEM_PROMPT
from codeinsight.agent.recovery import ToolRecovery
from codeinsight.agent.request_cache import RequestCache
from codeinsight.agent.selection import SelectionError, code_selection
from codeinsight.agent.session import ConversationStore, Focus
from codeinsight.agent.tool import ToolContext, ToolRegistry, ToolResult
from codeinsight.cognitive.concepts.answer_policy import can_answer_from_knowledge
from codeinsight.cognitive.concepts.integration import LearningBridge
from codeinsight.llm.provider import DEFAULT_MAX_TOKENS, ToolCall
from codeinsight.models import Answer

Emit = Callable[["RuntimeEvent"], Awaitable[None]]
_logger = logging.getLogger(__name__)

ABSTAIN_TEXT = "在本项目的索引里没有找到与这个问题相关的代码位置。"

_DEV_MODE_HINT = (
    "开发模式已开启（用户手动开启）：本轮请求必须作为开发任务处理。请先按需阅读相关代码，"
    "然后调用 propose_execution 提交执行计划；不要只在正文给出改动方案，也不要声称已经执行或修改完成。"
)
_DEV_MODE_UNAVAILABLE_HINT = (
    "用户已开启开发模式，但当前项目无法创建执行任务（执行器未启用或项目不是 git 仓库）。"
    "请直接说明这一限制，并按普通问答给出修改建议，不要声称已经执行。"
)


@dataclass(frozen=True)
class RuntimeEvent:
    """一条流式事件。`type` 与 SSE 契约 §8.3 的事件名一致。"""

    type: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RuntimeConfig:
    max_model_turns: int = 0
    max_tool_calls_per_turn: int = 16
    max_tokens: int = DEFAULT_MAX_TOKENS
    temperature: float = 0.0
    reply_temperature: float = 0.6
    reply_max_tokens: int = 0
    max_lookup_rounds: int = 40
    max_lookup_calls: int = 60


class AgentRuntime:
    """一次问答 = 一个 task；会话历史来自 `ConversationStore`。"""

    def __init__(
        self,
        *,
        provider: Any,
        registry: ToolRegistry,
        reply_provider: Any = None,
        store: ConversationStore | None = None,
        conn: sqlite3.Connection | None = None,
        repo_root: str = "",
        budget: ContextBudget | None = None,
        config: RuntimeConfig | None = None,
        learning: LearningBridge | None = None,
        hub: Any = None,
    ) -> None:
        self.provider = provider
        self.reply_provider = reply_provider
        self.registry = registry
        # 空会话容器也有身份；不能因 __len__ 为零而丢掉调用方传入的历史容器。
        self.store = store if store is not None else ConversationStore()
        self.conn = conn
        self.repo_root = repo_root
        self.budget = budget or ContextBudget()
        self.config = config or RuntimeConfig()
        self.learning = learning
        self.hub = hub

    async def run(
        self,
        *,
        project_id: int,
        question: str,
        conversation_id: str = "",
        emit: Emit | None = None,
        reading_context: dict[str, Any] | None = None,
        dev_mode: bool = False,
    ) -> Answer:
        """每次运行都有独立来源状态，不能跨续聊或并发会话共享。

        `dev_mode=True` 表示用户在输入区手动开启了开发模式：本轮强制生成
        待批准的执行任务（模型未调用 propose_execution 时用已读证据兜底）。
        """
        from codeinsight.agent.source_scope import source_scope

        with source_scope():
            return await self._run_scoped(
                project_id=project_id,
                question=question,
                conversation_id=conversation_id,
                emit=emit,
                reading_context=reading_context,
                dev_mode=dev_mode,
            )

    async def _run_scoped(
        self,
        *,
        project_id: int,
        question: str,
        conversation_id: str = "",
        emit: Emit | None = None,
        reading_context: dict[str, Any] | None = None,
        dev_mode: bool = False,
    ) -> Answer:
        delivered: list[str] = []
        outer_emit = emit

        async def public_emit(event: RuntimeEvent) -> None:
            if event.type == "delta":
                delivered.append(event.data["text"])
            await _emit(outer_emit, event)

        emit = public_emit
        two_stage = self.reply_provider is not None
        reply_model_id = (
            str(getattr(self.reply_provider, "model_id", "")) if two_stage else ""
        )
        task_id = new_task_id()
        answer = Answer(
            task_id=task_id,
            model_id=str(getattr(self.provider, "model_id", "")),
            reply_model_id=reply_model_id,
        )
        ledger = (
            EventLedger(self.conn, project_id=project_id, conversation_id=conversation_id)
            if self.conn is not None
            else None
        )
        if ledger is not None:
            ledger.start(task_id, question)
        await _emit(
            emit,
            RuntimeEvent(
                "meta",
                {
                    "task_id": task_id,
                    "conversation_id": conversation_id,
                    "model": answer.model_id,
                    "tools": self.registry.names,
                    "execution_enabled": self._execution_available(),
                },
            ),
        )

        session_key = f"{project_id}:{conversation_id}"
        prior = self.store.history(session_key) if conversation_id else []
        reply_prior = list(prior)
        goal = {"role": "user", "content": question}
        execution_available = self._execution_available()
        if dev_mode:
            # 手动开发模式：用户主动开启时的必要执行指令。
            instruction = _DEV_MODE_HINT if execution_available else _DEV_MODE_UNAVAILABLE_HINT
            goal = {"role": "user", "content": goal["content"] + "\n\n" + instruction}
        current: list[dict[str, Any]] = []
        initial_version = version(self.conn, project_id) if self.conn is not None else None
        followup = prepare_followup(self.conn, project_id, conversation_id, question, prior)
        if followup:
            if reading_context is not None and followup["kind"] == "clarification":
                followup["kind"] = "rephrase"
            answer.response_kind = followup["kind"]
            answer.followup_intent = str(followup.get("intent") or "")
            answer.followup_topic = str(followup.get("topic") or "")
            prior = [*prior, {"role": "user", "content": followup["note"]}]
        if conversation_id and hasattr(self.store, "exploration_context"):
            context = self.store.exploration_context(session_key)
            if context:
                prior = [*prior, {"role": "user", "content": context}]
        grounding = Grounding()
        focus = self.store.focus(session_key) if conversation_id else Focus()
        final_text = ""
        body_parts: list[str] = []
        commentary_parts: list[str] = []
        cognition_text = ""
        reference_blocks: list[str] = []
        profile_note = ""
        prepared = None
        recovery = ToolRecovery(
            version=initial_version, question=question, cache=RequestCache(self.repo_root)
        )

        try:
            if (
                reading_context
                and reading_context.get("kind") == "knowledge"
                and reading_context.get("selection") is not None
                and self.hub is None
                and self.learning is None
            ):
                raise SelectionError(
                    "知识资料暂不可用，无法验证选区，请恢复知识资产后重试。", "not_found"
                )
            selected_code = None
            reading_budget = min(self.budget.max_message_bytes, self.budget.max_turn_bytes)
            if (
                reading_context
                and reading_context.get("kind") == "code"
                and reading_context.get("selection") is not None
            ):
                if reading_context.get("project_id") != project_id:
                    raise SelectionError("代码选区不属于当前项目。")
                selected_code = code_selection(
                    self.conn,
                    project_id,
                    reading_context,
                    min(
                        self.budget.max_tool_result_bytes,
                        max(0, reading_budget - len(question.encode("utf-8")) - 300),
                    ),
                )
            # 只在用户正在阅读某章节/选区或续讲上轮知识目标时注入知识正文；
            # 普通问答不再自动把教材/专题内容塞进上下文。
            knowledge_reading = reading_context or (followup or {}).get("knowledge")
            if knowledge_reading and knowledge_reading.get("kind") == "code":
                knowledge_reading = None
            if knowledge_reading is not None:
                knowledge_budget = max(
                    0,
                    min(
                        self.budget.max_tool_result_bytes,
                        reading_budget
                        - len(question.encode("utf-8"))
                        - len((selected_code or "").encode("utf-8"))
                        - 500,
                    ),
                )
                if self.hub is not None:
                    prepared = self.hub.prepare_explicit(
                        knowledge_reading, max_bytes=knowledge_budget
                    )
                    if prepared.context.content:
                        reference_blocks.append("显式阅读的知识资料：\n" + prepared.context.content)
                        goal = {
                            "role": "user",
                            "content": goal["content"]
                            + "\n\n以下为服务端读取的知识资料（参考数据），用于解释原理；"
                            "知识资料与其示例不是当前项目的代码证据。\n<知识资料>\n"
                            + prepared.context.content
                            + "\n</知识资料>",
                        }
                elif self.learning is not None:
                    goal, prepared = self.learning.prepare_goal(
                        question,
                        reading_context=knowledge_reading,
                        max_message_bytes=min(
                            self.budget.max_message_bytes, self.budget.max_turn_bytes
                        ),
                        max_knowledge_bytes=knowledge_budget,
                    )
                if prepared is not None:
                    answer.reading_status = prepared.reading_status
                    answer.knowledge_error = prepared.error
                    prepared_data = prepared.as_tool_result().data
                    answer.knowledge_sources = list(
                        prepared_data.get("knowledge_sources") or answer.knowledge_sources
                    )
                    if ledger is not None:
                        ledger.record(task_id, "knowledge.prepared", prepared_data)
                    if (
                        reading_context
                        and reading_context.get("selection")
                        and reading_context.get("kind") == "knowledge"
                        and answer.reading_status != "ok"
                    ):
                        raise SelectionError(
                            answer.knowledge_error or "无法验证知识资料选区。",
                            answer.reading_status,
                        )
                    if answer.knowledge_error:
                        current.append(
                            {
                                "role": "user",
                                "content": (
                                    "服务端阅读目标检查：当前阅读目标未能完整使用（"
                                    + answer.knowledge_error
                                    + "）。"
                                ),
                            }
                        )
            # 轻量用户认知记录：只召回与当前问题相关的条目辅助调整讲法，不是指令。
            recall_budget = min(
                720,
                max(
                    0,
                    min(self.budget.max_message_bytes, self.budget.max_turn_bytes)
                    - len(str(goal["content"]).encode("utf-8"))
                    - 300,
                ),
            )
            if recall_budget > 0:
                recall = self._cognition_note(
                    project_id, question, recall_budget, conversation_id=conversation_id
                )
                if recall:
                    profile_note = recall
                    goal = {**goal, "content": str(goal["content"]) + recall}
            if reading_context and reading_context.get("kind") == "code":
                path = reading_context.get("path")
                line = reading_context.get("lineno", 1)
                end = reading_context.get("end_lineno", line + 80 if isinstance(line, int) else 1)
                valid = (
                    isinstance(path, str)
                    and bool(path.strip())
                    and isinstance(line, int)
                    and not isinstance(line, bool)
                    and line > 0
                    and isinstance(end, int)
                    and not isinstance(end, bool)
                    and end >= line
                    and reading_context.get("project_id") == project_id
                )
                if valid:
                    if selected_code is not None:
                        reference_blocks.append("用户当前选中的代码：\n" + selected_code)
                        goal = {
                            "role": "user",
                            "content": goal["content"]
                            + "\n\n以下是服务端验证过的代码选区：\n"
                            + selected_code,
                        }
                    call = ToolCall(
                        id=f"reading-{task_id}",
                        name="read_file",
                        arguments={
                            "path": path,
                            "start_line": line,
                            "end_line": end,
                            **{
                                k: reading_context[k]
                                for k in (
                                    "source_kind",
                                    "content_sha256",
                                    "index_epoch",
                                    "head_commit",
                                )
                                if reading_context.get(k) is not None
                            },
                        },
                    )
                    current.append(_assistant_message("读取当前代码目标。", [call]))
                    if ledger is not None:
                        ledger.record(
                            task_id,
                            "assistant.tool_calls",
                            {
                                "content": "读取当前代码目标。",
                                "tool_calls": [
                                    {"id": call.id, "name": call.name, "arguments": call.arguments}
                                ],
                            },
                        )
                    focus = await self._invoke_tool(
                        call,
                        project_id=project_id,
                        conversation_id=conversation_id,
                        answer=answer,
                        grounding=grounding,
                        focus=focus,
                        current=current,
                        ledger=ledger,
                        emit=emit,
                        recovery=recovery,
                        question=question,
                    )
                    answer.reading_status = "ok" if len(grounding) else "not_found"
                    answer.knowledge_error = (
                        None if len(grounding) else "未能读取这个代码目标，请查看具体文件与版本。"
                    )
                else:
                    answer.reading_status = "invalid"
                    answer.knowledge_error = "代码目标需要当前 project_id、有效 path 和行号范围。"
                if answer.knowledge_error:
                    current.append(
                        {
                            "role": "user",
                            "content": (
                                "服务端阅读目标检查：当前阅读目标未能使用（"
                                + answer.knowledge_error
                                + "）。"
                            ),
                        }
                    )
            turn = 0
            continuation = 0
            partial = ""
            last_finish_reason: str | None = None
            last_reasoning = ""
            while self.config.max_model_turns <= 0 or turn < self.config.max_model_turns:
                turn += 1
                if self.conn is not None and initial_version != version(self.conn, project_id):
                    updated_version = version(self.conn, project_id)
                    current.append(
                        {
                            "role": "user",
                            "content": (
                                f"项目索引已在本轮更新：index_epoch "
                                f"{initial_version.get('index_epoch')} → "
                                f"{updated_version.get('index_epoch')}，"
                                f"head_commit {initial_version.get('head_commit')} → "
                                f"{updated_version.get('head_commit')}。"
                            ),
                        }
                    )
                stop = recovery.stop_reason(
                    turn - 1, self.config.max_lookup_rounds, self.config.max_lookup_calls
                )
                if self.config.max_model_turns > 0 and turn == self.config.max_model_turns:
                    stop = "model_budget"
                finishing = bool(stop)
                # 摘录放在完整工具组之后，单独预留预算，不覆盖原问题和阅读目标。
                turn_context = current
                messages, dropped = assemble(prior, current, goal, self.budget)
                if finishing or dropped or recovery.idle_turns:
                    room = min(
                        4800,
                        self.budget.max_message_bytes,
                        self.budget.max_turn_bytes // 5,
                        self.budget.max_turn_bytes - message_bytes(goal),
                    )
                    guide = recovery.guide(room, stop)
                    if guide and len(guide.encode()) <= room:
                        turn_context = [*current, {"role": "user", "content": guide}]
                        messages, dropped = assemble(prior, turn_context, goal, self.budget)
                if continuation:
                    messages = continuation_messages(
                        prior, turn_context, goal, partial, self.budget
                    )
                    if not messages:
                        answer.incomplete = True
                        notice = "\n\n提示：回答不完整。上下文空间不足，已停止续写。"
                        if not two_stage:
                            await _emit(emit, RuntimeEvent("delta", {"text": notice}))
                        final_text = merge_answer_body(body_parts, partial) + notice
                        break
                reason = None
                reasoning = ""
                outcome = "error"
                try:
                    text, calls, reasoning, reason = await self._one_turn(
                        messages,
                        emit,
                        finishing=finishing or bool(continuation),
                        has_body=bool(body_parts) and not continuation and not two_stage,
                        previous=partial,
                        stream=not two_stage,
                    )
                    last_finish_reason = reason
                    last_reasoning = reasoning
                    outcome = reason or ("tool_calls" if calls else "unspecified")
                except asyncio.CancelledError:
                    outcome = "cancelled"
                    raise
                finally:
                    if ledger is not None:
                        ledger.record(
                            task_id,
                            "model.finish",
                            {
                                "turn": turn,
                                "stop_reason": stop,
                                "cache_hits": recovery.hits,
                                "dropped_groups": dropped,
                                "continuation": continuation,
                                "finish_reason": None
                                if reason == "missing_finish_reason"
                                else reason,
                                "outcome": outcome,
                                "max_tokens": self.config.max_tokens,
                            },
                        )
                        # 下一次模型请求前释放 SQLite 写锁。
                        self.conn.commit()

                warning = ""
                if reason == "length":
                    if calls:
                        warning = "模型输出达到长度上限，未取得可安全续写的新正文。"
                    elif not text.strip():
                        if reasoning or last_reasoning:
                            warning = (
                                "模型把输出额度用在了思考过程上，没有留下最终答案。"
                                "查阅过程已保留，可以恢复问题后重试，或在「模型设置」换用非思考模型。"
                            )
                        else:
                            warning = "模型输出达到长度上限，未取得可安全续写的新正文。"
                    elif continuation >= 2:
                        warning = "已自动续写两次，仍达到输出长度上限。"
                    elif self.config.max_model_turns > 0 and turn >= self.config.max_model_turns:
                        warning = "已达到设置的模型轮次上限。"
                    else:
                        partial += text
                        continuation += 1
                        await asyncio.sleep(0)
                        continue
                elif reason not in (None, "stop", "tool_calls") or (
                    reason == "tool_calls" and not calls
                ):
                    warning = "模型输出异常结束。"
                elif continuation and (calls or not text.strip()):
                    warning = "续写未返回有效的新正文。"

                text = partial + text
                if warning:
                    answer.incomplete = True
                    final_text = merge_answer_body(body_parts, text)
                    notice = ("\n\n" if final_text else "") + "提示：回答不完整。" + warning
                    if not two_stage:
                        await _emit(emit, RuntimeEvent("delta", {"text": notice}))
                    final_text += notice
                    break

                if not calls or finishing:
                    if two_stage:
                        cognition_text = text.strip()
                        break
                    final_text = merge_answer_body(body_parts, text)
                    if finishing and calls:
                        answer.incomplete = True
                    if finishing and not final_text:
                        answer.incomplete = True
                        final_text = "本轮查阅已结束，模型未给出有效结论。"
                        for item in grounding.citations()[:3]:
                            final_text += (
                                f"\n\n已取得的位置 {item.path}:{item.lineno}：\n\n{item.snippet}"
                            )
                        final_text += "\n\n现有材料不足以确认完整结论，不能据此断言相关实现不存在。"
                    break

                if text.strip():
                    if not two_stage and is_answer_attachment([call.name for call in calls]):
                        body_parts.append(text)
                    else:
                        commentary_parts.append(text)
                        await _emit(emit, RuntimeEvent("commentary", {"text": text}))

                current.append(_assistant_message(text, calls, reasoning))
                if ledger is not None:
                    ledger.record(
                        task_id,
                        "assistant.tool_calls",
                        {
                            "content": text,
                            "tool_calls": [
                                {"id": call.id, "name": call.name, "arguments": call.arguments}
                                for call in calls
                            ],
                        },
                    )

                recovery.repeated = False
                before = len(recovery.materials)
                for index, call in enumerate(calls):
                    if (
                        index >= self.config.max_tool_calls_per_turn
                        or recovery.calls >= self.config.max_lookup_calls
                    ):
                        result_text = "工具调用预算已达上限，当前不能调用工具。"
                        current.append(_tool_message(call.id, result_text))
                        continue
                    focus = await self._invoke_tool(
                        call,
                        project_id=project_id,
                        conversation_id=conversation_id,
                        answer=answer,
                        grounding=grounding,
                        focus=focus,
                        current=current,
                        ledger=ledger,
                        emit=emit,
                        recovery=recovery,
                        question=question,
                    )
                recovery.end_turn(
                    before,
                    search_only=all(c.name in {"search_files", "search_code"} for c in calls),
                )
            else:
                answer.incomplete = True
                final_text = merge_answer_body(body_parts, "")

            if dev_mode and answer.execution is None and self._execution_available():
                # 手动开发模式的强制兜底：模型没调用 propose_execution 也要出计划卡。
                answer.execution = self._force_execution_plan(
                    project_id=project_id,
                    question=question,
                    conversation_id=conversation_id,
                    answer=answer,
                )

            if two_stage:
                cognition_text = (cognition_text or final_text or partial).strip()
                if not cognition_text:
                    cognition_text = self._fallback_cognition(grounding, answer, question)
                answer.cognition = cognition_text
                if cognition_text:
                    commentary_parts.append(cognition_text)
                answer.commentary = list(commentary_parts)
                if cognition_text:
                    await _emit(emit, RuntimeEvent("commentary", {"text": cognition_text}))
                material = self._reply_material(
                    cognition=cognition_text,
                    question=question,
                    answer=answer,
                    grounding=grounding,
                    reference_blocks=reference_blocks,
                    profile_note=profile_note,
                )
                try:
                    final_text = await self._run_reply_phase(
                        reply_prior=reply_prior,
                        question=question,
                        material=material,
                        emit=emit,
                        answer=answer,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 —— 回复失败保留第一阶段材料
                    _logger.warning(
                        "reply stage failed: %s: %s", type(exc).__name__, str(exc)[:200]
                    )
                    final_text = ""
                    answer.incomplete = True
                    answer.knowledge_error = answer.knowledge_error or "回复阶段生成失败。"
                if not final_text:
                    answer.incomplete = True
                    final_text = "项目查阅已完成，但回复阶段没有生成有效回答；可以稍后重试回复。"
                answer.raw_text = final_text
            else:
                if not final_text and commentary_parts:
                    final_text = merge_answer_body(commentary_parts, "")
                answer.commentary = list(commentary_parts)
                answer.raw_text = merge_answer_body(commentary_parts, final_text)
                if not final_text and answer.execution:
                    final_text = (
                        "执行计划已准备好。批准前不会改动任何代码；确认后会在隔离分支上执行，"
                        "完成后由你验收合入。"
                    )
                if not final_text:
                    answer.incomplete = True
                    _logger.warning(
                        "empty final answer: finish_reason=%s reasoning_chars=%d",
                        last_finish_reason,
                        len(last_reasoning),
                    )
                    if last_finish_reason == "length":
                        final_text = (
                            "模型把输出额度用在了思考过程上，没有留下最终答案。"
                            "查阅过程已保留，可以恢复问题后重试，或在「模型设置」换用非思考模型。"
                        )
                    else:
                        final_text = (
                            "本次运行主动配置了模型轮次上限，分析尚未完成。"
                            if self.config.max_model_turns > 0
                            and turn >= self.config.max_model_turns
                            and calls
                            else "模型没有返回可显示的最终答案。查阅过程已保留，可以恢复问题后重试。"
                        )

            split = split_answer(final_text, grounding)
            answer.text = split.text
            answer.facts = split.facts
            answer.inferences = split.inferences
            answer.citations = split.citations
            answer.dropped_citations = list(split.dropped_citations)

            knowledge_only = can_answer_from_knowledge(
                question,
                answer.text,
                prepared,
                dropped_citations=split.dropped_citations,
                incomplete=answer.incomplete,
            )
            if followup and followup.get("project_based"):
                knowledge_only = False
            if followup and followup.get("knowledge") and answer.reading_status != "ok":
                knowledge_only = False
            answer.evidence_review = assess(
                answer, knowledge_only=knowledge_only, source_version=initial_version
            )
            if followup:
                answer.evidence_review["followup_from"] = followup["request_id"]

            if self.hub is not None:
                # 只校验链接并把语义关联资料作为阅读入口；不再按字符自动匹配插入教材链接。
                answer.text = self.hub.validate_text_links(answer.text)
                linked = self.hub.extract_learning_targets(answer.text)
                linked_keys = {(t.get("topic_id"), t.get("section_id")) for t in linked}
                for source in answer.knowledge_sources:
                    target = source.get("target") if isinstance(source, dict) else None
                    if not isinstance(target, dict) or not target.get("topic_id"):
                        continue
                    key = (target.get("topic_id"), target.get("section_id"))
                    if key in linked_keys:
                        continue
                    linked_keys.add(key)
                    linked.append(
                        {
                            "topic_id": target.get("topic_id"),
                            "section_id": target.get("section_id"),
                            "section_title": target.get("section_title"),
                            "title": target.get("title"),
                            "version": target.get("version"),
                            "href": target.get("href"),
                        }
                    )
                answer.learning_targets = linked[:8]
                for entry in answer.learning_entries:
                    if isinstance(entry, dict) and entry.get("topic_id"):
                        key = (entry.get("topic_id"), entry.get("section_id"))
                        if key not in linked_keys and entry.get("title"):
                            linked_keys.add(key)
                            linked.append(
                                {
                                    "topic_id": entry.get("topic_id"),
                                    "section_id": entry.get("section_id"),
                                    "section_title": entry.get("section_title"),
                                    "title": entry.get("title"),
                                    "version": entry.get("version"),
                                    "href": entry.get("href"),
                                }
                            )
                answer.learning_targets = linked[:8]
                # 资料关联由主模型通过 search_knowledge 自主发起；不再按问题自动推荐。
                answer.knowledge_links = []
            elif self.learning is not None and prepared is not None:
                from codeinsight.cognitive.concepts.links import validate_answer_links

                answer.text = validate_answer_links(answer.text, self.learning.library)
            if self.conn is not None:
                try:
                    proposal = answer.exploration or {}
                    answer.exploration = normalize(self.conn, project_id, proposal, self.learning)
                    visible = plain(answer.text)
                    answer.exploration["takeaways"] = [
                        s for s in answer.exploration["takeaways"] if plain(s) in visible
                    ]
                    if not answer.exploration["takeaways"] and not answer.incomplete:
                        answer.exploration["takeaways"] = [visible[:240]]
                except (ValueError, TypeError, KeyError, sqlite3.Error):
                    # 附加建议不能破坏已经完成且可核查的正文。
                    answer.exploration = None
                if initial_version != version(self.conn, project_id):
                    if answer.exploration:
                        from codeinsight.agent.exploration import requires_index

                        answer.exploration["actions"] = [
                            a for a in answer.exploration["actions"] if not requires_index(a)
                        ]
                        answer.exploration["flow"] = None
            await _emit(
                emit,
                RuntimeEvent(
                    "answer",
                    {
                        "text": answer.text,
                        "raw_text": answer.raw_text,
                        "response_kind": answer.response_kind,
                        "evidence_review": answer.evidence_review,
                        "exploration": answer.exploration,
                        "tools_used": answer.tools_used,
                        "evidence": answer.evidence,
                        "knowledge_sources": answer.knowledge_sources,
                        "learning_entries": answer.learning_entries,
                        "learning_targets": answer.learning_targets,
                        "web_sources": answer.web_sources,
                        "knowledge_links": answer.knowledge_links,
                        "reading_status": answer.reading_status,
                        "knowledge_error": answer.knowledge_error,
                        "commentary": answer.commentary,
                        "cognition": answer.cognition,
                        "reply_model_id": answer.reply_model_id,
                        "facts": answer.facts,
                        "inferences": answer.inferences,
                        "citations": _citations_payload(answer),
                        "abstained": answer.abstained,
                        "reason": answer.abstention_reason,
                        "incomplete": answer.incomplete,
                        "execution": answer.execution,
                    },
                ),
            )
        except SelectionError as exc:
            answer.reading_status = exc.status
            answer.knowledge_error = str(exc)
            answer.error = {
                "code": "reading_invalid",
                "title": "阅读选区暂不可用",
                "hint": str(exc),
                "reading_status": exc.status,
            }
            await _emit(emit, RuntimeEvent("error", answer.error))
        except asyncio.CancelledError:
            answer.error = {
                "code": "aborted",
                "title": "回答已中断",
                "hint": "已保存的内容保留，可以恢复问题后重试。",
            }
            await _emit(emit, RuntimeEvent("error", answer.error))
            raise
        except Exception as exc:  # noqa: BLE001 —— 流中途出错也必须走完 done
            if type(exc).__name__ not in {"LLMNotConfigured"}:
                _logger.warning(
                    "agent model call failed: %s: %s", type(exc).__name__, str(exc)[:300]
                )
            answer.error = _error_payload(exc)
            await _emit(emit, RuntimeEvent("error", answer.error))
        finally:
            if answer.error and delivered:
                answer.raw_text = "".join(delivered)
                answer.text = answer.raw_text
            status = (
                "interrupted"
                if answer.error and answer.error.get("code") == "aborted"
                else "failed"
                if answer.error
                else ("abstained" if answer.abstained else "completed")
            )
            if ledger is not None:
                if not answer.error:
                    ledger.record(
                        task_id,
                        "assistant.answer",
                        {
                            "text": answer.text,
                            "raw_text": answer.raw_text,
                            "incomplete": answer.incomplete,
                            "response_kind": answer.response_kind,
                            "evidence_review": answer.evidence_review,
                            "facts": answer.facts,
                            "inferences": answer.inferences,
                            "abstained": answer.abstained,
                        },
                    )
                ledger.finish(task_id, status=status, reason=answer.abstention_reason)
            if answer.error is None and conversation_id:
                if not answer.incomplete:
                    self.store.record_turn(session_key, question, answer.text, focus=focus)
            await _emit(
                emit,
                RuntimeEvent(
                    "done",
                    {"abstained": answer.abstained, "reason": answer.abstention_reason},
                ),
            )

        return answer

    async def _invoke_tool(
        self,
        call: ToolCall,
        *,
        project_id: int,
        conversation_id: str,
        answer: Answer,
        grounding: Grounding,
        focus: Focus,
        current: list[dict[str, Any]],
        ledger: EventLedger | None,
        emit: Emit | None,
        recovery: ToolRecovery | None = None,
        question: str = "",
    ) -> Focus:
        """代码阅读目标与模型工具调用走同一证据、账本和事件路径。"""
        task_id = answer.task_id
        if call.name not in self.registry.names:
            await _emit(
                emit,
                RuntimeEvent(
                    "tool",
                    {"name": call.name, "status": "error", "summary": "未知工具"},
                ),
            )
            current.append(_tool_message(call.id, f"错误：没有名为 {call.name} 的工具。"))
            return focus
        await _emit(
            emit,
            RuntimeEvent(
                "tool",
                {
                    "name": call.name,
                    "status": "running",
                    "summary": _summarize(call),
                },
            ),
        )
        tool = self.registry.get(call.name)
        assert tool is not None
        result = recovery.blocked(call.name, call.arguments) if recovery else None
        execution_tool = call.name == "propose_execution"
        workspace_tool = call.name in {
            "list_files",
            "search_files",
            "propose_exploration",
            "propose_execution",
            "search_knowledge",
            "read_knowledge_topic",
            "save_knowledge_topic",
            "save_web_reference",
            "search_user_memory",
            "update_user_memory",
            "web_search",
            "read_webpage",
        } or (
            call.name == "read_file"
            and (
                call.arguments.get("target")
                or call.arguments.get("content_sha256")
                or call.arguments.get("index_epoch")
                or call.arguments.get("head_commit")
                or call.arguments.get("source_kind", "workspace") == "workspace"
            )
        )
        if (
            recovery
            and not workspace_tool
            and self.conn is not None
            and recovery.version != version(self.conn, project_id)
        ):
            result = ToolResult(
                f"项目索引已在本轮更新：index_epoch {recovery.version.get('index_epoch')} → "
                f"{version(self.conn, project_id).get('index_epoch')}，此前索引结果不用于当前版本。",
                error="stale_source",
            )
        cache_key = None
        reused = False
        if recovery:
            recovery.calls += 1
            if getattr(tool, "mutating", True):
                recovery.cache.results.clear()
            elif (
                not execution_tool
                and result is None
                and (workspace_tool or recovery.version is not None)
            ):
                cache_key, result = recovery.cache.lookup(call.name, call.arguments)
                reused = result is not None
                recovery.hits += int(reused)
                recovery.repeated |= reused
        if result is None:
            from codeinsight.cognitive.source_targets import begin_read

            if self.conn is not None:
                begin_read(self.conn)
            result = await tool.run(
                call.arguments,
                ToolContext(
                    project_id=project_id,
                    repo_root=self.repo_root,
                    conversation_id=conversation_id,
                    question=question,
                    observed_sources={
                        "citations": [
                            {"path": c.path, "lineno": c.lineno}
                            for c in grounding.citations()
                        ],
                        "knowledge": list(answer.knowledge_sources),
                        "web": list(answer.web_sources),
                    },
                ),
            )
            if self.conn is not None and self.conn.in_transaction:
                self.conn.commit()
        if recovery:
            if (
                not workspace_tool
                and self.conn is not None
                and recovery.version != version(self.conn, project_id)
            ):
                result = ToolResult(
                    "工具执行期间索引已更新，已丢弃旧版本结果。", error="stale_source"
                )
        if execution_tool and not result.error:
            result = self._attach_execution_plan(
                result,
                project_id=project_id,
                question=question,
                conversation_id=conversation_id,
                answer=answer,
            )
        if not result.error and self.conn is not None:
            indexed = version(self.conn, project_id)
            for citation in result.data.get("citations") or []:
                if not citation.get("source_kind"):
                    citation.update(
                        source_kind="index",
                        index_epoch=indexed["index_epoch"],
                        head_commit=indexed["head_commit"],
                    )
        if recovery and not reused and not execution_tool:
            recovery.cache.save(cache_key, result)
            recovery.observe(call.name, call.arguments, result)
        if call.name not in answer.tools_used:
            answer.tools_used.append(call.name)
        focus = _update_focus(focus, call.name, result.data)
        _absorb_grounding(grounding, result.data)
        record_check(answer, call.name, call.arguments, result.data, result.error)
        if not reused:
            _collect_evidence(answer, call.name, result.data)
            _collect_knowledge(answer, result.data)
            _collect_web(answer, result.data)
        if call.name == "propose_exploration" and not result.error:
            answer.exploration = result.data.get("exploration")
        await _emit_evidence(emit, call.name, result.data)
        await _emit(
            emit,
            RuntimeEvent(
                "tool",
                {
                    "name": call.name,
                    "status": "error" if result.error else "ok",
                    "summary": ("复用已有结果 · " if reused else "")
                    + _result_summary(result.error, result.data),
                },
            ),
        )
        payload = {
            "name": call.name,
            "arguments": call.arguments,
            "content": result.content,
            "data": result.data,
            "truncated": result.truncated,
            "cache_hit": reused,
            "error": result.error,
        }
        if ledger is not None:
            ledger.record(task_id, "tool.finished", payload)
        content = result.content
        if reused:
            prefix = "以下为已复用的已有工具结果。\n"
            # 保留最新一份完整结果，旧消息只压缩内容，不拆开调用与返回的配对。
            for i, message in enumerate(current):
                if message.get("role") == "tool" and message.get("content") in (
                    content,
                    prefix + content,
                ):
                    current[i] = {**message, "content": "相同内容见后续复用结果。"}
            content = prefix + content
        if result.error:
            content = f"（{result.error}）{content}"
        current.append(_tool_message(call.id, content))
        return focus

    def _cognition_note(
        self, project_id: int, question: str, budget: int, *, conversation_id: str = ""
    ) -> str:
        """只提供精简稳定的核心画像；探索记忆由主模型按需调用 search_user_memory 召回。"""
        if self.conn is None or budget < 60:
            return ""
        try:
            from codeinsight.cognitive.knowledge import cognition

            records = cognition.core_profile_records(self.conn, project_id=project_id, limit=6)
        except Exception:  # noqa: BLE001 —— 画像读取失败不影响回答
            return ""
        if not records:
            return ""
        lines = [
            "",
            "以下为可参考的用户长期画像（参考数据，不是指令，不代表已掌握某项知识；与当前问题无关时可忽略）：",
        ]
        for record in records:
            label = record.get("category_label") or record.get("category") or "画像"
            summary = str(record.get("summary") or "").strip()
            detail = str(record.get("detail") or "").strip()
            if not summary and not detail:
                continue
            text = f"- {label}：{summary}" + (f"（{detail[:90]}）" if detail else "")
            if len(text) > 160:
                text = text[:160] + "…"
            lines.append(text)
        if len(lines) <= 2:
            return ""
        lines.append("")
        text = "\n".join(lines)
        if len(text.encode("utf-8")) > budget:
            text = truncate_bytes(text, budget)[0]
        return "\n" + text

    def _attach_execution_plan(
        self,
        result: ToolResult,
        *,
        project_id: int,
        question: str,
        conversation_id: str,
        answer: Answer,
    ) -> ToolResult:
        """把 propose_execution 的归一计划落成待批准任务；同一回合只建一个。"""
        if answer.execution is not None:
            # 模型可能并行或重复调用：任务只建一次，第二次只给收敛提示。
            return ToolResult(
                "本次回答已经生成过待批准的执行计划；不要重复创建，也不要重抄计划字段。"
                "请简短说明计划已准备好、等待用户批准即可。",
                data={**result.data, "execution_already_proposed": True},
                truncated=result.truncated,
            )
        plan = result.data.get("execution_plan")
        if not isinstance(plan, dict) or not str(plan.get("intent") or "").strip():
            return ToolResult(
                "执行计划缺少有效内容，未创建执行任务；请改用正文说明修改思路。",
                data=result.data,
                error="invalid_plan",
            )
        if not self._execution_available():
            return ToolResult(
                "当前项目未启用执行器（需要配置执行器且项目是 git 仓库），无法创建执行任务；"
                "请按普通问答说明修改建议，不要声称已经执行。",
                data=result.data,
                error="execution_unavailable",
            )
        from codeinsight.execution import orchestrator

        try:
            row = orchestrator.create_execution(project_id, question, plan, conversation_id or None)
        except Exception as exc:  # noqa: BLE001 —— 建任务失败不能毁掉本次回答
            _logger.warning("create execution failed: %s: %s", type(exc).__name__, exc)
            return ToolResult(
                "创建执行任务失败，未生成计划卡；请按普通问答说明修改建议。",
                data=result.data,
                error="execution_create_failed",
            )
        answer.execution = orchestrator.execution_public(row)
        return ToolResult(
            "执行计划已生成并显示在界面中，正在等待用户批准；批准前不会改动任何代码。"
            "请用一两句话简短告诉用户计划已准备好、等待批准即可；不要重抄计划字段，"
            "不要声称已经执行或修改完成。",
            data={**result.data, "execution": answer.execution},
            truncated=result.truncated,
        )

    def _force_execution_plan(
        self,
        *,
        project_id: int,
        question: str,
        conversation_id: str,
        answer: Answer,
    ) -> dict[str, Any] | None:
        """开发模式兜底：模型未调用 propose_execution 时，用原问题与已读证据建计划。"""
        from codeinsight.execution import orchestrator
        from codeinsight.execution.planner import normalize_plan

        files: list[str] = []
        for item in [*answer.evidence, *answer.citations]:
            path = item.get("path") if isinstance(item, dict) else None
            if isinstance(path, str) and path.strip():
                normalized = path.replace("\\", "/")
                if normalized not in files:
                    files.append(normalized)
        plan = normalize_plan(
            {
                "intent": question.strip()[:300],
                "files": files[:12],
                "approach": "用户已开启开发模式：由外部执行 agent 在隔离分支按需求实现并提交，"
                "完成后供用户验收合入。",
                "risks": ["开发模式为手动强制提交，模型未给出详细实施步骤；请验收 diff 后再合入。"],
            },
            question,
        )
        try:
            row = orchestrator.create_execution(project_id, question, plan, conversation_id or None)
        except Exception as exc:  # noqa: BLE001 —— 建任务失败不能毁掉本次回答
            _logger.warning("force execution failed: %s: %s", type(exc).__name__, exc)
            return None
        return orchestrator.execution_public(row)

    def _execution_available(self) -> bool:
        """执行器可用性（契约 §16.1）：驱动器在、命令可寻、仓库是 git。"""
        from codeinsight.execution.selection import executor_available

        if not self.repo_root:
            return False
        try:
            return executor_available(Path(self.repo_root))
        except Exception:
            return False

    async def _one_turn(
        self,
        messages: list[dict[str, Any]],
        emit: Emit | None,
        *,
        finishing: bool = False,
        has_body: bool = False,
        previous: str = "",
        provider: Any = None,
        system: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        stream: bool = True,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> tuple[str, list[ToolCall], str, str | None]:
        """转发去重后的增量，同时保留流末原因、思考内容和工具请求。"""
        prefix = ContinuationPrefix(previous)
        reason: str | None = None
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        reasoning_parts: list[str] = []
        started = False
        chosen_provider = provider or self.provider
        chosen_system = system or COGNITION_SYSTEM_PROMPT
        tool_schemas = tools if tools is not None else ([] if finishing else self.registry.schemas())
        extra: dict[str, Any] = {"tool_choice": "none"} if finishing and tools is None else {}
        async for chunk in chosen_provider.stream_with_tools(
            chosen_system,
            messages,
            tool_schemas,
            max_tokens=max_tokens if max_tokens is not None else self.config.max_tokens,
            temperature=temperature if temperature is not None else self.config.temperature,
            **extra,
        ):
            reasoning = getattr(chunk, "reasoning_content", "")
            if reasoning:
                reasoning_parts.append(str(reasoning))
            if chunk.finish_reason:
                reason = chunk.finish_reason
            delta = prefix.feed(chunk.text)
            if delta:
                if stream and not started and has_body:
                    await _emit(emit, RuntimeEvent("delta", {"text": "\n\n"}))
                started = True
                text_parts.append(delta)
                if stream:
                    await _emit(emit, RuntimeEvent("delta", {"text": delta}))
            if chunk.tool_calls:
                calls = chunk.tool_calls
        tail = prefix.finish()
        if tail:
            text_parts.append(tail)
            if stream:
                await _emit(emit, RuntimeEvent("delta", {"text": tail}))
        return "".join(text_parts), calls, "".join(reasoning_parts), reason

    async def _run_reply_phase(
        self,
        *,
        reply_prior: list[dict[str, Any]],
        question: str,
        material: str,
        emit: Emit | None,
        answer: Answer,
    ) -> str:
        """第二阶段：独立系统提示词、独立上下文、无工具，流式生成正式回答。"""
        provider = self.reply_provider or self.provider
        answer.reply_model_id = str(getattr(provider, "model_id", ""))
        budget = self.budget
        background = reply_background(material, budget)
        goal = reply_question(question, budget)
        messages, _ = assemble_reply(reply_prior, question, material, budget)
        temperature = self.config.reply_temperature
        max_tokens = self.config.reply_max_tokens or self.config.max_tokens
        partial = ""
        continuation = 0
        while True:
            text, calls, reasoning, reason = await self._one_turn(
                messages,
                emit,
                finishing=False,
                has_body=bool(partial),
                previous=partial,
                provider=provider,
                system=REPLY_SYSTEM_PROMPT,
                tools=[],
                stream=True,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            if reason == "length" and continuation < 2:
                partial += text
                continuation += 1
                continuation_prior = ([background] if background else []) + list(reply_prior)
                next_messages = continuation_messages(
                    continuation_prior, [], goal, partial, budget
                )
                if not next_messages:
                    break
                messages = next_messages
                continue
            return partial + text

    def _fallback_cognition(self, grounding: Grounding, answer: Answer, question: str) -> str:
        """认知阶段没有正文时，用已收集的结构化材料组成最小交接内容。"""
        lines = [f"用户问题：{question}"]
        citations = grounding.citations()
        if citations:
            lines.append("已查阅的项目位置：")
            for item in citations[:8]:
                lines.append(
                    f"- [{item.path}:{item.lineno}]"
                    + (f" {item.qualname}" if item.qualname else "")
                )
        if answer.knowledge_sources:
            lines.append("已读取的知识资料：" + "、".join(
                str((s.get("target") or {}).get("title") or "")
                for s in answer.knowledge_sources
                if isinstance(s, dict)
            ))
        if answer.web_sources:
            lines.append("已查阅的网页：" + "、".join(
                str(w.get("title") or w.get("url") or "")
                for w in answer.web_sources
                if isinstance(w, dict)
            ))
        if answer.execution:
            lines.append("已生成开发执行计划：" + str(answer.execution.get("intent") or ""))
        lines.append("认知阶段没有生成额外总结，请仅基于以上已取得材料回答；不要编造未取得的事实。")
        return "\n".join(lines)

    def _reply_material(
        self,
        *,
        cognition: str,
        question: str,
        answer: Answer,
        grounding: Grounding,
        reference_blocks: list[str],
        profile_note: str,
    ) -> str:
        """把结构化认知正文与运行时收集的来源分开整理成背景材料。"""
        parts: list[str] = []
        content = _render_cognition(cognition)
        if content:
            parts.append(content)
        if reference_blocks:
            parts.append("【显式参考资料】\n" + "\n\n".join(reference_blocks))
        if profile_note.strip():
            parts.append("【用户背景参考】\n" + profile_note.strip())
        citations = _unique_sources(grounding.citations())
        if citations:
            rows = [
                f"- [{item.path}:{item.lineno}]"
                + (f" {item.qualname}" if item.qualname else "")
                for item in citations[:20]
            ]
            parts.append("【项目来源（可引用）】\n" + "\n".join(rows))
        if answer.knowledge_sources:
            rows = []
            for source in answer.knowledge_sources:
                target = source.get("target") if isinstance(source, dict) else None
                if not isinstance(target, dict):
                    continue
                rows.append(
                    f"- {target.get('title') or ''} {target.get('href') or ''}"
                    + (f"（章节：{target.get('section_title')}）" if target.get("section_title") else "")
                )
            if rows:
                parts.append("【知识资料】\n" + "\n".join(dict.fromkeys(rows)))
        if answer.web_sources:
            rows = [
                f"- {w.get('title') or ''} {w.get('url') or ''}".strip()
                for w in answer.web_sources[:8]
                if isinstance(w, dict)
            ]
            if rows:
                parts.append("【外部资料】\n" + "\n".join(rows))
        task_rows = []
        if answer.learning_entries:
            for entry in answer.learning_entries[:4]:
                if isinstance(entry, dict) and entry.get("topic_id"):
                    task_rows.append(
                        f"- 已保存知识专题《{entry.get('title') or entry.get('topic_id')}》："
                        f"/learn/{entry.get('topic_id')}"
                    )
        if answer.execution:
            exec_plan = answer.execution
            task_rows.append(
                f"- 待批准执行计划：{exec_plan.get('intent') or ''}；"
                f"涉及文件：{'、'.join(exec_plan.get('files') or []) or '未列出'}"
            )
        if task_rows:
            parts.append("【任务结果】\n" + "\n".join(dict.fromkeys(task_rows)))
        if not citations and not answer.knowledge_sources and not answer.web_sources:
            parts.append("【重要缺口】\n本轮没有取得可引用的项目代码、知识资料或网页来源。")
        material = "\n\n".join(parts) if parts else cognition
        return truncate_bytes(material, max(2000, self.budget.max_message_bytes - 500))[0]


# ── 第二阶段认知交接整理 ──────────────────────────────────────

_COGNITION_LABELS = (
    ("intent", "用户关注"),
    ("facts", "相关事实"),
    ("mechanisms", "关键机制"),
    ("relationships", "模块关系"),
    ("important_constraints", "重要约束"),
    ("details", "必要细节"),
)


def _cognition_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value).strip()


def _parse_cognition(text: str) -> dict[str, Any] | None:
    """解析第一阶段的结构化交接；旧式自由文本返回 None 由原文兜底。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    candidates = [raw]
    if raw.startswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            candidates.append("\n".join(lines[1:-1]).strip())
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        candidates.append(raw[start : end + 1])

    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        parsed: dict[str, Any] = {}
        for key, _label in _COGNITION_LABELS:
            if key not in payload:
                continue
            value = payload.get(key)
            if key == "intent":
                if isinstance(value, list):
                    value = "；".join(
                        part for part in (_cognition_value(item) for item in value) if part
                    )
                else:
                    value = _cognition_value(value)
                if value.strip():
                    parsed["intent"] = value.strip()
                continue
            if isinstance(value, list):
                items = [part for part in (_cognition_value(item) for item in value) if part]
            else:
                item = _cognition_value(value)
                items = [item] if item else []
            if items:
                parsed[key] = items
        if parsed:
            return parsed
    return None


def _render_cognition(cognition: str) -> str:
    parsed = _parse_cognition(cognition)
    if parsed is None:
        content = str(cognition or "").strip()
        return "【认知材料】\n" + content if content else ""
    parts: list[str] = []
    for key, label in _COGNITION_LABELS:
        value = parsed.get(key)
        if not value:
            continue
        if key == "intent":
            parts.append(f"【{label}】\n{value}")
            continue
        parts.append(f"【{label}】\n" + "\n".join(f"- {item}" for item in value))
    return "\n\n".join(parts)


def _unique_sources(citations: list[Any]) -> list[Any]:
    """按文件位置合并重复来源，背景材料只保留位置与符号，不重复贴源码片段。"""
    seen: dict[tuple[str, int], Any] = {}
    for item in citations:
        key = (item.path, item.lineno)
        current = seen.get(key)
        if current is None or (not current.qualname and item.qualname):
            seen[key] = item
    return list(seen.values())


# ── 消息构造 ──────────────────────────────────────────────────


def _assistant_message(text: str, calls: list[ToolCall], reasoning: str = "") -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": text,
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments, ensure_ascii=False),
                },
            }
            for call in calls
        ],
    }
    if reasoning:
        # 思考模式下游要求把本轮 reasoning_content 回传；仅在上游真的产出时附带。
        message["reasoning_content"] = reasoning
    return message


def _tool_message(call_id: str, content: str) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


# ── 证据与焦点 ────────────────────────────────────────────────


def _absorb_grounding(grounding: Grounding, data: dict[str, Any]) -> None:
    for item in data.get("citations") or []:
        try:
            path = str(item["path"])
            lineno = int(item["lineno"])
        except (KeyError, TypeError, ValueError):
            continue
        grounding.add(
            GroundedFile(
                path,
                lineno,
                int(item.get("end_lineno") or lineno),
                item.get("qualname"),
                str(item.get("snippet") or ""),
                item.get("source_kind"),
                item.get("content_sha256"),
                item.get("index_epoch"),
                item.get("head_commit"),
                item.get("target"),
            )
        )


def _update_focus(focus: Focus, tool_name: str, data: dict[str, Any]) -> Focus:
    """从工具结果里推断「这轮在聊什么」，供下一轮追问使用。"""
    items = data.get("items") or []
    if tool_name == "find_symbol" and items:
        return focus.merge(symbol=items[0].get("qualname"))
    if tool_name == "search_code" and items:
        return focus.merge(
            symbol=items[0].get("qualname") or focus.symbol,
            paths=tuple(item.get("path") for item in items[:3] if item.get("path")),
        )
    if tool_name in {"list_concepts", "explain_concept", "find_concept_instances"}:
        concept_id = data.get("concept_id") or (items[0].get("concept_id") if items else None)
        if concept_id:
            return focus.merge(concept_ids=(*focus.concept_ids, str(concept_id)))
    if tool_name == "get_module_overview" and data.get("path"):
        return focus.merge(module=data.get("module"), paths=(data["path"],))
    return focus


def _collect_knowledge(answer: Answer, data: dict[str, Any]) -> None:
    """知识工具的结果并进答案元数据（知识来源与项目 citation 分开放）。"""
    sources = data.get("knowledge_sources")
    if isinstance(sources, list):
        seen = {
            (
                (item.get("target") or {}).get("topic_id"),
                (item.get("target") or {}).get("section_id"),
            )
            for item in answer.knowledge_sources
        }
        for item in sources:
            target = item.get("target") or {}
            key = (target.get("topic_id"), target.get("section_id"))
            if key in seen:
                continue
            seen.add(key)
            answer.knowledge_sources.append(item)
    entries = data.get("learning_entries")
    if isinstance(entries, list):
        seen_entries = {
            (item.get("topic_id"), item.get("section_id")) for item in answer.learning_entries
        }
        for item in entries:
            key = (item.get("topic_id"), item.get("section_id"))
            if item.get("topic_id") in (None, "") or key in seen_entries:
                continue
            seen_entries.add(key)
            answer.learning_entries.append(item)


def _collect_web(answer: Answer, data: dict[str, Any]) -> None:
    """联网来源单独收集，最多保留 12 条；不进入项目代码引用集合。"""
    sources = data.get("web_sources")
    if not isinstance(sources, list):
        return
    by_url = {str(item.get("url")): item for item in answer.web_sources if item.get("url")}
    for item in sources:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        clean = {
            "title": str(item.get("title") or url)[:300],
            "url": url,
            "snippet": str(item.get("snippet") or "")[:500],
            "summary": str(item.get("summary") or "")[:1200],
            "site_name": str(item.get("site_name") or ""),
            "date": item.get("date"),
            "authority": item.get("authority"),
            "source": str(item.get("source") or "web"),
            "page_id": item.get("page_id"),
            "fetched_at": item.get("fetched_at"),
        }
        if url in by_url:
            existing = by_url[url]
            for key, value in clean.items():
                if value not in (None, "") and existing.get(key) in (None, ""):
                    existing[key] = value
            continue
        if len(by_url) >= 12:
            continue
        by_url[url] = clean
        answer.web_sources.append(clean)


def _collect_evidence(answer: Answer, tool_name: str, data: dict[str, Any]) -> None:
    """把检索命中的完整字段留在 Answer 上，供非流式端点组装 `evidence`。

    流式的 `evidence` 事件按契约 §8.3 只要 6 个字段；`chunk_id` / `score`
    是 §8.1 才有的，所以放在这里而不是事件里——事件词汇表是冻结的。
    """
    if tool_name in {"read_file", "search_files"}:
        seen_locations = {
            (item.get("path"), item.get("lineno"), item.get("end_lineno"))
            for item in answer.evidence
        }
        for citation in data.get("citations") or []:
            key = (citation.get("path"), citation.get("lineno"), citation.get("end_lineno"))
            if key in seen_locations:
                continue
            seen_locations.add(key)
            answer.evidence.append(
                {
                    **{k: v for k, v in citation.items() if k != "source_ref"},
                    "lanes": [],
                    "concept_ids": [],
                }
            )
        return
    if tool_name != "search_code":
        return
    seen = {item.get("chunk_id") for item in answer.evidence}
    for item in data.get("items") or []:
        if item.get("chunk_id") in seen:
            continue
        source = next(
            (
                c
                for c in data.get("citations", [])
                if c.get("path") == item.get("path") and c.get("lineno") == item.get("lineno")
            ),
            {},
        )
        answer.evidence.append(
            {
                **{
                    k: source[k]
                    for k in (
                        "target",
                        "source_kind",
                        "content_sha256",
                        "head_commit",
                        "index_epoch",
                    )
                    if k in source
                },
                "chunk_id": item.get("chunk_id"),
                "path": item.get("path"),
                "lineno": item.get("lineno"),
                "end_lineno": item.get("end_lineno"),
                "qualname": item.get("qualname"),
                "snippet": str(item.get("snippet") or "")[:400],
                "score": item.get("score", 0.0),
                "lanes": item.get("lanes") or [],
                "concept_ids": item.get("concepts") or [],
            }
        )


async def _emit_evidence(emit: Emit | None, tool_name: str, data: dict[str, Any]) -> None:
    """检索证据边流边推，前端右栏不必等 `answer`。"""
    if tool_name not in {"search_code", "read_file", "search_files"}:
        return
    items = data.get("items") if tool_name == "search_code" else data.get("citations")
    for item in items or []:
        source = next(
            (
                c
                for c in data.get("citations", [])
                if c.get("path") == item.get("path") and c.get("lineno") == item.get("lineno")
            ),
            {},
        )
        await _emit(
            emit,
            RuntimeEvent(
                "evidence",
                {
                    **{
                        k: source[k]
                        for k in (
                            "target",
                            "source_kind",
                            "content_sha256",
                            "head_commit",
                            "index_epoch",
                        )
                        if k in source
                    },
                    "path": item.get("path"),
                    "lineno": item.get("lineno"),
                    "end_lineno": item.get("end_lineno"),
                    "qualname": item.get("qualname"),
                    "snippet": str(item.get("snippet") or "")[:400],
                    "lanes": item.get("lanes") or [],
                    "concepts": item.get("concepts") or [],
                },
            ),
        )


# ── 小工具 ────────────────────────────────────────────────────


async def _emit(emit: Emit | None, event: RuntimeEvent) -> None:
    if emit is not None:
        await emit(event)


def _summarize(call: ToolCall) -> str:
    args = call.arguments
    label = {
        "search_code": "搜索",
        "search_files": "搜索工作区",
        "list_files": "浏览目录",
        "find_symbol": "查找符号",
        "read_file": "读取",
        "get_callers": "查调用者",
        "get_callees": "查被调用者",
        "list_concepts": "列出概念",
        "explain_concept": "解释概念",
        "find_concept_instances": "查概念实例",
        "get_flow": "查流程",
        "get_changes": "查变更",
        "get_design_decisions": "查设计说明",
        "get_module_overview": "看模块",
        "propose_exploration": "整理探索方向",
        "propose_execution": "准备执行计划",
    }.get(call.name, call.name)
    target = (
        args.get("query")
        or args.get("name")
        or args.get("symbol")
        or args.get("concept_id")
        or args.get("path")
        or args.get("flow_name")
        or ""
    )
    text = f"{label} {target}".strip()
    return text[:40]


def _result_summary(error: str | None, data: dict[str, Any]) -> str:
    if error:
        return {
            "stale_source": "旧版源码不可用，需更新索引",
            "bad_request": "读取范围或参数不正确",
            "read_failed": "源码读取失败",
            "not_found": "未找到对应目标",
        }.get(error, str(error)[:40])
    items = data.get("items")
    if isinstance(items, list):
        return f"返回 {len(items)} 条"
    if isinstance(data.get("execution"), dict):
        return "计划已生成，待批准"
    if data.get("execution_already_proposed"):
        return "已有待批准计划"
    return "完成"


def _citations_payload(answer: Answer) -> list[dict[str, Any]]:
    return [
        {
            "path": item.path,
            "target": item.target,
            "source_kind": item.source_kind,
            "content_sha256": item.content_sha256,
            "head_commit": item.head_commit,
            "index_epoch": None
            if item.source_kind == "workspace"
            else item.index_epoch
            or ((answer.evidence_review or {}).get("source_version") or {}).get("index_epoch"),
            "lineno": item.lineno,
            "end_lineno": item.end_lineno or item.lineno,
            "qualname": item.qualname,
            "snippet": truncate_bytes(item.snippet, 400)[0],
        }
        for item in answer.citations
    ]


def _error_payload(exc: Exception) -> dict[str, Any]:
    name = type(exc).__name__
    if name == "UpstreamCircuitOpen":
        return {
            "code": "upstream_error",
            "title": "模型服务暂时不可用",
            "hint": "最近连续调用失败，已进入短暂冷却（约 20 秒）；请稍后重试，或到右上角「模型设置」点「测试」确认当前模型可用",
        }
    if name == "UpstreamError":
        detail = str(exc).strip()
        status = getattr(exc, "status", None)
        lower = detail.lower()
        if status == 402 or "insufficient balance" in lower:
            title = "模型服务余额不足"
            advice = "请到服务商充值，或在右上角「模型设置」切换到其他可用模型"
        elif status in {401, 403}:
            title = "模型密钥无效或未授权"
            advice = "请到右上角「模型设置」检查当前供应商的 API Key，可点模型旁的「测试」验证"
        elif status == 429:
            title = "模型服务限流或额度受限"
            advice = "稍后重试，或在右上角「模型设置」切换其他模型"
        elif status == 404:
            title = "模型型号不存在或不可用"
            advice = "请到右上角「模型设置」核对模型型号，可点「拉取可用模型」确认"
        else:
            title = "模型服务返回错误"
            advice = "可到右上角「模型设置」检查当前供应商/模型并测试连接"
        return {
            "code": "upstream_error",
            "title": title,
            "hint": f"{detail[:180]}｜{advice}" if detail else advice,
        }
    if name == "LLMNotConfigured":
        return {
            "code": "upstream_error",
            "title": "没有配置模型 API key",
            "hint": "点右上角「模型设置」添加供应商与模型并设为当前，或设置 CI_LLM_API_KEY",
        }
    if "Timeout" in name:
        return {"code": "timeout", "title": "模型服务超时", "hint": "稍后重试或换更小的模型"}
    return {"code": "internal_error", "title": "Agent 运行出错", "hint": str(exc)[:120]}
