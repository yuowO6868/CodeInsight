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
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codeinsight.agent.answer import GroundedFile, Grounding, split_answer
from codeinsight.agent.answer_body import merge_answer_body
from codeinsight.agent.context import ContextBudget, assemble, message_bytes, truncate_bytes
from codeinsight.agent.continuation import ContinuationPrefix, continuation_messages
from codeinsight.agent.evidence_review import assess, record_check
from codeinsight.agent.exploration import normalize, plain, version
from codeinsight.agent.followup import prepare_followup
from codeinsight.agent.ledger import EventLedger, new_task_id
from codeinsight.agent.prompts import SYSTEM_PROMPT
from codeinsight.agent.recovery import ToolRecovery
from codeinsight.agent.request_cache import RequestCache
from codeinsight.agent.selection import SelectionError, code_selection
from codeinsight.agent.session import ConversationStore, Focus
from codeinsight.agent.tool import ToolContext, ToolRegistry, ToolResult
from codeinsight.cognitive.concepts.answer_policy import LEARNING_PROMPT, can_answer_from_knowledge
from codeinsight.cognitive.concepts.integration import LearningBridge
from codeinsight.llm.provider import ToolCall
from codeinsight.llm.teaching import teaching_note
from codeinsight.models import Answer

Emit = Callable[["RuntimeEvent"], Awaitable[None]]

ABSTAIN_TEXT = "在本项目的索引里没有找到与这个问题相关的代码位置。"


@dataclass(frozen=True)
class RuntimeEvent:
    """一条流式事件。`type` 与 SSE 契约 §8.3 的事件名一致。"""

    type: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RuntimeConfig:
    max_model_turns: int = 0
    max_tool_calls_per_turn: int = 16
    max_tokens: int = 4096
    temperature: float = 0.0
    max_lookup_rounds: int = 32
    max_lookup_calls: int = 40


class AgentRuntime:
    """一次问答 = 一个 task；会话历史来自 `ConversationStore`。"""

    def __init__(
        self,
        *,
        provider: Any,
        registry: ToolRegistry,
        store: ConversationStore | None = None,
        conn: sqlite3.Connection | None = None,
        repo_root: str = "",
        budget: ContextBudget | None = None,
        config: RuntimeConfig | None = None,
        learning: LearningBridge | None = None,
    ) -> None:
        self.provider = provider
        self.registry = registry
        # 空会话容器也有身份；不能因 __len__ 为零而丢掉调用方传入的历史容器。
        self.store = store if store is not None else ConversationStore()
        self.conn = conn
        self.repo_root = repo_root
        self.budget = budget or ContextBudget()
        self.config = config or RuntimeConfig()
        self.learning = learning

    async def run(
        self,
        *,
        project_id: int,
        question: str,
        conversation_id: str = "",
        emit: Emit | None = None,
        reading_context: dict[str, Any] | None = None,
    ) -> Answer:
        """每次运行都有独立来源状态，不能跨续聊或并发会话共享。"""
        from codeinsight.agent.source_scope import source_scope

        with source_scope():
            return await self._run_scoped(
                project_id=project_id,
                question=question,
                conversation_id=conversation_id,
                emit=emit,
                reading_context=reading_context,
            )

    async def _run_scoped(
        self,
        *,
        project_id: int,
        question: str,
        conversation_id: str = "",
        emit: Emit | None = None,
        reading_context: dict[str, Any] | None = None,
    ) -> Answer:
        delivered: list[str] = []
        outer_emit = emit

        async def public_emit(event: RuntimeEvent) -> None:
            if event.type == "delta":
                delivered.append(event.data["text"])
            await _emit(outer_emit, event)

        emit = public_emit
        task_id = new_task_id()
        answer = Answer(task_id=task_id, model_id=str(getattr(self.provider, "model_id", "")))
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
        goal = {"role": "user", "content": question}
        current: list[dict[str, Any]] = []
        initial_version = version(self.conn, project_id) if self.conn is not None else None
        followup = prepare_followup(self.conn, project_id, conversation_id, question, prior)
        if followup:
            if reading_context is not None and followup["kind"] == "clarification":
                followup["kind"] = "rephrase"
                followup["note"] = (
                    "本次围绕明确的阅读目标重新解释；用服务端读取的正文或源码讲清楚，不猜测缺失内容。"
                )
            answer.response_kind = followup["kind"]
            prior = [*prior, {"role": "user", "content": followup["note"]}]
        if conversation_id and hasattr(self.store, "exploration_context"):
            context = self.store.exploration_context(session_key)
            if context:
                prior = [*prior, {"role": "user", "content": context}]
        grounding = Grounding()
        focus = self.store.focus(session_key) if conversation_id else Focus()
        final_text = ""
        body_parts: list[str] = []
        prepared = None
        recovery = ToolRecovery(
            version=initial_version, question=question, cache=RequestCache(self.repo_root)
        )

        try:
            execution_meta = await self._maybe_execution(project_id, question, conversation_id)
            if execution_meta is not None:
                # 开发任务：正文只做引子，计划/进度/结果全在 execution 元数据里
                # （契约 §16.2）。这里不进主循环——理解工作已由检索上下文完成。
                answer.execution = execution_meta
                answer.text = execution_meta.pop("intro_text", "")
                await _emit(
                    emit,
                    RuntimeEvent(
                        "answer",
                        {
                            "text": answer.text,
                            "tools_used": [],
                            "evidence": [],
                            "facts": [],
                            "inferences": [],
                            "citations": [],
                            "abstained": False,
                            "reason": "",
                            "incomplete": False,
                            "execution": answer.execution,
                        },
                    ),
                )
                return answer
            if (
                reading_context
                and reading_context.get("kind") == "knowledge"
                and reading_context.get("selection") is not None
                and self.learning is None
            ):
                raise SelectionError(
                    "教材暂不可用，无法验证选区，请恢复知识资产后重试。", "not_found"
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
            if self.learning is not None:
                knowledge_reading = reading_context or (followup or {}).get("knowledge")
                goal, prepared = self.learning.prepare_goal(
                    question,
                    reading_context=(
                        None
                        if knowledge_reading and knowledge_reading.get("kind") == "code"
                        else knowledge_reading
                    ),
                    max_message_bytes=min(
                        self.budget.max_message_bytes, self.budget.max_turn_bytes
                    ),
                    max_knowledge_bytes=max(
                        0,
                        min(
                            self.budget.max_tool_result_bytes,
                            reading_budget
                            - len(question.encode("utf-8"))
                            - len((selected_code or "").encode("utf-8"))
                            - 500,
                        ),
                    ),
                )
                answer.reading_status = prepared.reading_status
                answer.knowledge_error = prepared.error
                if ledger is not None:
                    ledger.record(task_id, "knowledge.prepared", prepared.as_tool_result().data)
                if (
                    reading_context
                    and reading_context.get("selection")
                    and reading_context.get("kind") == "knowledge"
                    and answer.reading_status != "ok"
                ):
                    raise SelectionError(
                        answer.knowledge_error or "无法验证教材选区。", answer.reading_status
                    )
            if followup and reading_context is None:
                for index, target in enumerate(followup["code"]):
                    call = ToolCall(
                        id=f"followup-{task_id}-{index}",
                        name="read_file",
                        arguments={
                            "path": target["path"],
                            "start_line": target["lineno"],
                            "end_line": target["end_lineno"],
                            **{
                                k: target[k]
                                for k in (
                                    "source_kind",
                                    "content_sha256",
                                    "index_epoch",
                                    "head_commit",
                                )
                                if target.get(k) is not None
                            },
                        },
                    )
                    current.append(_assistant_message("重新核对上轮解释的源码。", [call]))
                    if ledger:
                        ledger.record(
                            task_id,
                            "assistant.tool_calls",
                            {
                                "content": "重读上轮来源",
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
                    )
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
                        goal = {
                            "role": "user",
                            "content": goal["content"]
                            + "\n\n以下是服务端验证的代码选区：\n"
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
                        {"role": "user", "content": "服务端阅读目标检查：" + answer.knowledge_error}
                    )
            # 资料与选区先装配；表达参照只占剩余预算，不挤掉用户的问题或真实材料。
            note = teaching_note(
                question,
                feedback=(followup or {}).get("teaching_context"),
                max_bytes=min(
                    1800,
                    max(
                        0,
                        min(self.budget.max_message_bytes, self.budget.max_turn_bytes)
                        - len(str(goal["content"]).encode("utf-8")),
                    ),
                ),
            )
            turn = 0
            continuation = 0
            partial = ""
            while self.config.max_model_turns <= 0 or turn < self.config.max_model_turns:
                turn += 1
                if self.conn is not None and initial_version != version(self.conn, project_id):
                    current.append(
                        {
                            "role": "user",
                            "content": "项目索引在本轮中已更新，旧索引关系不再继续核对；仍可用list_files/search_files/read_file读取当前工作区。不要把新旧索引位置混用。",
                        }
                    )
                    # 索引更新仅使索引工具失效，工作区工具仍可继续取证。
                stop = recovery.stop_reason(
                    turn - 1, self.config.max_lookup_rounds, self.config.max_lookup_calls
                )
                if self.config.max_model_turns > 0 and turn == self.config.max_model_turns:
                    stop = "model_budget"
                finishing = bool(stop)
                # 摘录放在完整工具组之后，单独预留预算，不覆盖原问题和阅读目标。
                turn_context = current
                messages, dropped = assemble(prior, current, goal, self.budget)
                if finishing or dropped or recovery.idle_turns or turn >= 5:
                    room = min(
                        4800,
                        self.budget.max_message_bytes,
                        self.budget.max_turn_bytes // 5,
                        self.budget.max_turn_bytes - message_bytes(goal),
                    )
                    guide = (
                        recovery.guide(room, stop)
                        if finishing or dropped or recovery.idle_turns
                        else "核对原问题，证据已充分时直接回答，仍有缺口时只补缺失部分。"
                    )
                    if recovery.search_rounds and recovery.linked and not stop:
                        guide = truncate_bytes(
                            "已取得跨文件线索。若仍缺证据，直接读取具体实现，避免继续扩大搜索。\n"
                            + guide,
                            room,
                        )[0]
                    if guide and len(guide.encode()) <= room:
                        turn_context = [*current, {"role": "user", "content": guide}]
                        messages, dropped = assemble(prior, turn_context, goal, self.budget)
                if (
                    note
                    and sum(message_bytes(m) for m in messages) + len(note.encode("utf-8"))
                    <= self.budget.max_turn_bytes
                ):
                    # 原有资料和历史全部先选好；只在空余足够时附加，后续工具增多可自然省略。
                    messages, _dropped = assemble(
                        prior,
                        turn_context,
                        {**goal, "content": goal["content"] + note},
                        self.budget,
                    )
                if continuation:
                    messages = continuation_messages(
                        prior, turn_context, goal, partial, self.budget
                    )
                    if not messages:
                        answer.incomplete = True
                        notice = "\n\n提示：回答不完整。上下文空间不足，已停止续写。"
                        await _emit(emit, RuntimeEvent("delta", {"text": notice}))
                        final_text = merge_answer_body(body_parts, partial) + notice
                        break
                reason = None
                outcome = "error"
                try:
                    text, calls, reason = await self._one_turn(
                        messages,
                        emit,
                        finishing=finishing or bool(continuation),
                        has_body=bool(body_parts) and not continuation,
                        previous=partial,
                    )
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
                    if calls or not text.strip():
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
                    await _emit(emit, RuntimeEvent("delta", {"text": notice}))
                    final_text += notice
                    break

                if not calls or finishing:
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
                    body_parts.append(text)

                current.append(_assistant_message(text, calls))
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
                        result_text = "本轮工具调用次数已达上限，未执行。"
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
                    )
                recovery.end_turn(
                    before,
                    search_only=all(c.name in {"search_files", "search_code"} for c in calls),
                )
            else:
                answer.incomplete = True
                final_text = merge_answer_body(body_parts, "")

            answer.raw_text = final_text
            if not final_text:
                answer.incomplete = True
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

            if self.learning is not None and prepared is not None:
                projection = self.learning.finalize_answer(answer.text, prepared)
                answer.text = projection["text"]
                answer.knowledge_sources = projection["knowledge_sources"]
                answer.learning_entries = projection["learning_entries"]
                answer.learning_targets = projection["learning_targets"]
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
                        "reading_status": answer.reading_status,
                        "knowledge_error": answer.knowledge_error,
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
        workspace_tool = call.name in {
            "list_files",
            "search_files",
            "propose_exploration",
            "search_knowledge",
            "read_knowledge_topic",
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
                "项目索引已更新，本回合不再读取新版位置。请整理已有材料并说明版本变化。",
                error="stale_source",
            )
        cache_key = None
        reused = False
        if recovery:
            recovery.calls += 1
            if getattr(tool, "mutating", True):
                recovery.cache.results.clear()
            elif result is None and (workspace_tool or recovery.version is not None):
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
                    "工具执行期间索引已更新，结果未混入旧版本回答。", error="stale_source"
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
        if recovery and not reused:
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
            prefix = "已复用相同或覆盖该范围的结果，请依据现有证据回答或只查尚缺的部分。\n"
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

    def _execution_available(self) -> bool:
        """执行器可用性（契约 §16.1）：驱动器在、命令可寻、仓库是 git。"""
        from codeinsight.execution.selection import executor_available

        if not self.repo_root:
            return False
        try:
            return executor_available(Path(self.repo_root))
        except Exception:
            return False

    async def _maybe_execution(
        self, project_id: int, question: str, conversation_id: str
    ) -> dict[str, Any] | None:
        """识别开发任务并生成执行计划；不是开发任务或不可用返回 None。

        成本纪律：词法闸门不过就不付模型调用；识别失败降级为普通问答
        （宁可漏判不可误判——误判会把一句话变成待批准的执行任务）。
        """
        from codeinsight.execution import orchestrator, planner

        if not self._execution_available():
            return None
        if not planner.gate_is_dev_task(question):
            return None
        if not await planner.classify(question, self.provider):
            return None

        context_block = await self._execution_context(project_id, question, conversation_id)
        plan = await planner.build_plan(question, self.provider, context_block)
        row = orchestrator.create_execution(project_id, question, plan, conversation_id or None)
        meta = orchestrator.execution_public(row)
        files = "、".join(plan["files"]) if plan["files"] else "待执行时判断"
        nl = chr(10)  # 避免补丁转义歧义：显式换行
        meta["intro_text"] = nl.join(
            [
                "这看起来是一个开发任务，我按项目认知生成了执行计划，等你批准后"
                "会在隔离分支上驱动执行 agent 完成（改完再由你验收合入）。",
                "",
                f"**意图**：{plan['intent']}",
                "",
                f"**要动的文件**：{files}",
                "",
                "批准前不会动任何代码；也可以点「转为普通问答」只问不做。",
            ]
        )
        return meta

    async def _execution_context(self, project_id: int, question: str, conversation_id: str) -> str:
        """给计划器的检索上下文：复用 search_code 工具，证据口径与问答一致。"""
        if "search_code" not in self.registry.names:
            return ""
        try:
            result = await self.registry.get("search_code").run(
                {"query": question, "top_k": 8},
                ToolContext(
                    project_id=project_id,
                    repo_root=self.repo_root,
                    conversation_id=conversation_id,
                ),
            )
        except Exception:
            return ""
        lines: list[str] = []
        for item in (result.data or {}).get("items", [])[:8]:
            path = item.get("path")
            lineno = item.get("lineno")
            qualname = item.get("qualname")
            if path:
                where = f"{path}:{lineno}" if lineno else path
                lines.append(f"- {where} {qualname or ''}".rstrip())
        return chr(10).join(lines)

    async def _one_turn(
        self,
        messages: list[dict[str, Any]],
        emit: Emit | None,
        *,
        finishing: bool = False,
        has_body: bool = False,
        previous: str = "",
    ) -> tuple[str, list[ToolCall], str | None]:
        """转发去重后的增量，同时保留流末原因和工具请求。"""
        prefix = ContinuationPrefix(previous)
        reason = None
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        started = False
        async for chunk in self.provider.stream_with_tools(
            SYSTEM_PROMPT + (LEARNING_PROMPT if self.learning is not None else ""),
            messages,
            [] if finishing else self.registry.schemas(),
            max_tokens=self.config.max_tokens,
            temperature=self.config.temperature,
            **({"tool_choice": "none"} if finishing else {}),
        ):
            if chunk.finish_reason:
                reason = chunk.finish_reason
            delta = prefix.feed(chunk.text)
            if delta:
                if not started and has_body:
                    await _emit(emit, RuntimeEvent("delta", {"text": "\n\n"}))
                started = True
                text_parts.append(delta)
                await _emit(emit, RuntimeEvent("delta", {"text": delta}))
            if chunk.tool_calls:
                calls = chunk.tool_calls
        tail = prefix.finish()
        if tail:
            text_parts.append(tail)
            await _emit(emit, RuntimeEvent("delta", {"text": tail}))
        return "".join(text_parts), calls, reason


# ── 消息构造 ──────────────────────────────────────────────────


def _assistant_message(text: str, calls: list[ToolCall]) -> dict[str, Any]:
    return {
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
    """教材工具的结果并进答案元数据（教材来源与项目 citation 分开放）。"""
    sources = data.get("knowledge_sources")
    if isinstance(sources, list):
        seen = {(item.get("target") or {}).get("topic_id") for item in answer.knowledge_sources}
        for item in sources:
            topic_id = (item.get("target") or {}).get("topic_id")
            if topic_id in seen:
                continue
            seen.add(topic_id)
            answer.knowledge_sources.append(item)
    entries = data.get("learning_entries")
    if isinstance(entries, list):
        seen_entries = {item.get("topic_id") for item in answer.learning_entries}
        for item in entries:
            if item.get("topic_id") in seen_entries:
                continue
            seen_entries.add(item.get("topic_id"))
            answer.learning_entries.append(item)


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
    if name in {"UpstreamCircuitOpen", "UpstreamError"}:
        return {
            "code": "upstream_error",
            "title": "模型服务暂时不可用",
            "hint": "检查 CI_LLM_API_KEY 与 CI_LLM_BASE_URL，或稍后重试",
        }
    if name == "LLMNotConfigured":
        return {
            "code": "upstream_error",
            "title": "没有配置模型 API key",
            "hint": "在 .env 里设置 CI_LLM_API_KEY",
        }
    if "Timeout" in name:
        return {"code": "timeout", "title": "模型服务超时", "hint": "稍后重试或换更小的模型"}
    return {"code": "internal_error", "title": "Agent 运行出错", "hint": str(exc)[:120]}
