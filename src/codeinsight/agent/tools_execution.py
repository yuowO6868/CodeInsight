"""开发任务执行计划工具：模型提出计划，用户批准后才交给外部执行 agent。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from codeinsight.agent.tool import ToolContext, ToolResult
from codeinsight.agent.tools import BaseTool
from codeinsight.execution.planner import normalize_plan


class ProposeExecutionTool(BaseTool):
    name = "propose_execution"
    description = (
        "仅在用户明确要求实际修改代码（修 bug、实现或增加功能、加字段或接口、重构、删除或改写文件）时，"
        "提交一份待用户批准的执行计划；这是把修改请求交给执行流程的正确方式，不要因为只能阅读就只在正文给方案。"
        "先按需查看相关代码，再填写意图、涉及文件、做法和风险；"
        "不修改任何文件，也不会立即执行。理解、解释、分析、问答或意图不明确时不要调用。"
        "计划生成后会在界面中等待用户批准；不要重复调用，也不要在正文重抄计划字段。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "intent": {"type": "string", "description": "一句话说明要完成的代码修改"},
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "预计要修改的真实仓库相对路径；不确定就留空，不要编造",
            },
            "approach": {"type": "string", "description": "几句话说明实现思路"},
            "risks": {
                "type": "array",
                "items": {"type": "string"},
                "description": "需要用户留意的风险或取舍；没有就留空",
            },
        },
        "required": ["intent"],
    }

    async def run(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        """只整理并归一计划；真正的任务创建由运行时在审批闸门前完成。"""
        try:
            raw = dict(arguments) if isinstance(arguments, Mapping) else {}
            if not str(raw.get("intent") or "").strip():
                return self.result(
                    "执行计划缺少明确意图，未创建任务；请补全 intent 后重试，或直接用正文说明。",
                    error="invalid_plan",
                )
            plan = normalize_plan(raw, ctx.question)
        except (TypeError, ValueError) as exc:
            return self.result("执行计划格式无效，可改用正文说明修改思路。", error=str(exc))
        return self.result(
            "执行计划已整理，请简短说明计划要点并等待用户批准；不要声称已经修改代码。",
            data={"execution_plan": plan},
        )
