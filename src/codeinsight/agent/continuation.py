"""仅在明确的正文长度截断后构造临时上下文和处理流式接缝。"""

from typing import Any

from codeinsight.agent.context import ContextBudget, assemble, message_bytes

_PROMPT = "从上一条回答的末尾紧接着续写，完成原问题；沿用原有格式和语气，不重复已经写出的内容，不需要调用工具。"


def continuation_messages(
    prior: list[dict[str, Any]],
    current: list[dict[str, Any]],
    goal: dict[str, Any],
    partial: str,
    budget: ContextBudget,
) -> list[dict[str, Any]]:
    """优先保留原问题与正文尾部，不把临时指令写入会话。"""
    pinned, _ = assemble([], [], goal, budget)
    prompt = {"role": "user", "content": _PROMPT}
    room = budget.max_turn_bytes - message_bytes(pinned[0]) - message_bytes(prompt)
    size = min(room, budget.max_message_bytes)
    if size <= 0 or message_bytes(prompt) > budget.max_message_bytes:
        return []
    tail = partial.encode("utf-8")[-size:].decode("utf-8", errors="ignore")
    if not tail.strip():
        return []
    extra = [{"role": "assistant", "content": tail}, prompt]
    messages, _ = assemble(prior, [*current, *extra], goal, budget)
    return messages


class ContinuationPrefix:
    """只暂存可能与已有尾部重合的开头，确定边界后恢复直接转发。"""

    def __init__(self, previous: str) -> None:
        self.previous = previous
        self.pending = ""

    def feed(self, text: str) -> str:
        """允许重复段跨多个 SSE 分片，普通正文无需等待。"""
        if not self.previous or not text:
            return text
        self.pending += text
        if self.pending in self.previous and len(self.pending) < len(self.previous):
            return ""
        return self.finish()

    def finish(self) -> str:
        """只去除精确重合的片段，避免误删单个标点或缩进。"""
        old, new = self.previous, self.pending
        self.previous = self.pending = ""
        if not new or new == old:
            return ""
        for n in range(min(len(old), len(new)), 3, -1):
            if old.endswith(new[:n]) and new[:n].strip():
                return new[n:]
        return new
