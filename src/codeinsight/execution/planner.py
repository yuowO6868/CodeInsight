"""执行计划归一（请求 0018）。

执行计划由会话模型在理解代码后通过 `propose_execution` 工具提出，
运行时只负责把它规范成固定形状并创建 `planned` 任务；真正执行前仍需
用户批准（ADR 0035 双重审批）。模型输出不完整时给最小可用值，不在这里
把一句普通问答误判成开发任务。
"""

from __future__ import annotations

import re
from typing import Any

# 开发需求信号：明确的修改/新增措辞（中英）。只用于在回合里附加一条提醒，
# 不决定是否执行——是否调用 propose_execution 仍由模型按工具规则判断。
_DEV_SIGNAL = re.compile(
    r"(帮我|请|给我|麻烦|需要你).{0,12}(改|修|加|删|实现|新增|添加|重构|优化|补|迁移|升级|支持)"
    r"|(修复|修正|修复一下|实现|重构|优化|抽离|补上|加上|删掉|去掉|迁移|升级|新增|增加|添加)"
    r".{0,12}(功能|字段|接口|参数|能力|测试|页面|按钮|列表|列|优先级|状态|模块)"
    r"|(\bfix\b|\badd\b|\bimplement\b|\brefactor\b|\bchange\b|\bupdate\b"
    r"|\bcreate\b|\bremove\b|\bdelete\b|\bmigrate\b)",
    re.IGNORECASE,
)

# 明确的问答信号：即使带“改/加”字样也是想理解，不附加开发提醒。
_ASK_SIGNAL = re.compile(
    r"(在哪|在哪里|是什么|是什么意思|为什么|怎么(实现|工作|走|处理)的|区别|原理|解释|讲讲|介绍"
    r"|what|why|how does|where is)",
    re.IGNORECASE,
)

_DEV_HINT = (
    "服务端识别：这条请求可能在要求实际修改代码。若确有改动意图，请先按需阅读相关代码，"
    "再用 propose_execution 提交执行计划，不要只在正文给出改动方案；若只是想了解实现或讨论方案，"
    "按普通问答作答即可。"
)


def dev_task_hint(question: str) -> str:
    """开发需求提醒：命中修改措辞且不像纯问答时返回提示文本，否则返回空串。

    这只是对话里的辅助提醒（类似阅读目标检查），不创建任务、不改变工具目录；
    误判的代价仅是多一句提示，用户仍可拒绝计划或转为普通问答。
    """
    text = question or ""
    if _ASK_SIGNAL.search(text) and not re.search(r"(帮我|请|给我)改", text):
        return ""
    return _DEV_HINT if _DEV_SIGNAL.search(text) else ""


def normalize_plan(obj: Any, question: str = "") -> dict[str, Any]:
    """模型输出的计划 → 规范形状；缺字段给可用的最小值，丢弃未知字段。"""
    if not isinstance(obj, dict):
        obj = {}
    raw_files = obj.get("files")
    raw_risks = obj.get("risks")
    files = (
        list(
            dict.fromkeys(
                item.strip() for item in raw_files if isinstance(item, str) and item.strip()
            )
        )[:12]
        if isinstance(raw_files, list)
        else []
    )
    risks = (
        [item.strip() for item in raw_risks if isinstance(item, str) and item.strip()][:6]
        if isinstance(raw_risks, list)
        else []
    )
    approach = obj.get("approach")
    intent = obj.get("intent")
    return {
        "intent": str(intent or question or "").strip()[:300],
        "files": files,
        "approach": (str(approach).strip() if approach else "")[:1200],
        "risks": risks,
    }
