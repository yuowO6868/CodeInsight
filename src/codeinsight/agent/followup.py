"""多轮追问识别：作为界面与上下文辅助，只提供上轮讨论对象和阅读目标。"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

_VISUAL = re.compile(
    r"画(?:个|一个|一张|出来|一下)?(?:示意|流程|架构|对比|关系|原理)?图|示意图|流程图|"
    r"架构图|对比图|关系图|用图(?:解释|说明|讲)|图示|画表|用表(?:解释|说明|讲)?|表格|并排",
    re.I,
)
_EXAMPLE = re.compile(r"举个例子|举例|举个例|举一?个?例子|例子|用例子", re.I)
_DETAIL = re.compile(
    r"详细(?:一点|些|讲|说说|展开)?|展开(?:讲|说)|继续深入|再深入|深入(?:一点|讲|一下)?|"
    r"具体(?:一点|些)|多讲(?:一点|些)|进一步(?:说明|讲|解释)|再说(?:说|讲)",
    re.I,
)
_CLARIFY = re.compile(
    r"听不懂|看不懂|没听懂|没看懂|没懂|不明白|不太懂|不理解|换.{0,4}说法|"
    r"说[得的]?(?:简单|通俗)|简单(?:一)?点|讲[得的]?(?:简单|通俗)|解释[得的]?(?:简单|通俗)|"
    r"explain (?:again|more simply)|simplify|i (?:don't|do not) understand",
    re.I,
)


def classify_followup_intents(question: str) -> list[str]:
    """返回识别到的追问意图，供 response_kind 与界面提示使用。"""
    text = question.strip()
    intents: list[str] = []
    for name, pattern in (
        ("clarify", _CLARIFY),
        ("visualize", _VISUAL),
        ("example", _EXAMPLE),
        ("detail", _DETAIL),
    ):
        if pattern.search(text) and name not in intents:
            intents.append(name)
    return intents


def prepare_followup(
    conn: sqlite3.Connection | None,
    project_id: int,
    cid: str,
    question: str,
    prior: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """只识别明确的短追问；提供上轮讨论对象与阅读目标，不附加解释指令。"""
    if len(question) > 200:
        return None
    intents = classify_followup_intents(question)
    if not intents:
        return None
    previous = None
    recent: list[dict[str, Any]] = []
    if conn is not None and cid:
        rows = conn.execute(
            "SELECT request_id,question,answer_json FROM conversation_turn "
            "WHERE project_id=? AND conversation_id=? AND status IN ('completed','abstained') "
            "ORDER BY created_at DESC,rowid DESC LIMIT 6",
            (project_id, cid),
        ).fetchall()
        for row in rows:
            answer = json.loads(row[2])
            # 旧逻辑已覆盖的占位卡没有可重讲正文；回到它前面的真实解释，不补造丢失原文。
            if (
                answer.get("abstained")
                and "raw_text" not in answer
                and answer.get("text") == "在本项目的索引里没有找到与这个问题相关的代码位置。"
            ):
                continue
            if answer.get("incomplete"):
                continue
            recent.append({"request_id": row[0], "question": row[1], "answer": answer})
        previous = recent[0] if recent else None
    elif len(prior) >= 2:
        for index in range(len(prior) - 2, -1, -2):
            if prior[index].get("role") == "user" and prior[index + 1].get("role") == "assistant":
                recent.append(
                    {
                        "request_id": None,
                        "question": prior[index].get("content", ""),
                        "answer": {"text": prior[index + 1].get("content", "")},
                    }
                )
        previous = recent[0] if recent else None
    if previous is None:
        return {
            "kind": "clarification",
            "intent": "clarify" if "clarify" in intents else intents[0],
            "intents": intents,
            "request_id": None,
            "code": [],
            "knowledge": None,
            "note": "尚未找到可对应的上一轮讨论。",
        }
    answer = previous["answer"]
    locations = answer.get("citations") or answer.get("evidence") or []
    topic_question = ""
    for turn in recent:
        text = str(turn["question"])
        if not classify_followup_intents(text):
            topic_question = text[:400]
            break
    result: dict[str, Any] = {
        "kind": "rephrase",
        "intent": intents[0],
        "intents": intents,
        "request_id": previous["request_id"],
        "code": [],
        "knowledge": None,
        "project_based": bool(locations),
        "topic": topic_question or str(previous["question"])[:400],
        "note": "上一轮问题（背景数据）："
        + str(previous["question"])[:400]
        + (f"\n讨论主题（背景数据）：{topic_question}" if topic_question else ""),
    }
    # 已保存的知识目标只是阅读目标：只有上一轮确实读取过资料时才随显式阅读目标复用。
    if not answer.get("incomplete"):
        source = next(iter(answer.get("knowledge_sources") or []), None)
        if source and isinstance(source.get("target"), dict):
            result["knowledge"] = {"kind": "knowledge", **source["target"]}
    return result
