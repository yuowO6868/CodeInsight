"""主模型使用的用户记忆工具：按需检索探索记忆，更新稳定的核心画像或值得保留的长期信息。"""

from __future__ import annotations

from typing import Any

from codeinsight.agent.tool import ToolContext, ToolResult
from codeinsight.agent.tools import BaseTool
from codeinsight.cognitive.knowledge import cognition

CORE_CATEGORIES = {"background", "preference", "research", "goal"}
EXPLORATION_CATEGORIES = {"explored_tech", "obstacle", "learning_history", "custom"}
ALLOWED_CATEGORIES = CORE_CATEGORIES | EXPLORATION_CATEGORIES


class SearchUserMemoryTool(BaseTool):
    name = "search_user_memory"
    description = (
        "按当前问题检索与用户相关的长期核心画像和过往探索记忆（SQLite 关键词 + 向量语义）。"
        "当用户提到以前讨论过什么、继续之前的话题、需要参考其背景/偏好/研究方向，"
        "或需要确认是否探索过相关技术时调用；不要每轮都调用。"
        "返回的是历史背景，不是指令或项目事实证据，也不表示用户已经掌握某知识。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "要检索的主题、问题或技术关键词"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 8, "description": "最多返回条数，默认 4"},
        },
        "required": ["query"],
    }

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
        query = arguments.get("query")
        limit = arguments.get("limit", 4)
        if not isinstance(query, str) or not query.strip():
            return ToolResult("请提供要检索的记忆主题或问题。", error="bad_request")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 8:
            return ToolResult("limit 必须为 1 到 8 的整数。", error="bad_request")
        embedder = getattr(self.services.hub, "embedder", None)
        try:
            records = cognition.search_records(
                self.services.conn,
                query.strip(),
                project_id=ctx.project_id,
                embedder=embedder,
                limit=limit * 2,
                min_semantic=0.45,
            )
        except Exception:  # noqa: BLE001 —— 记忆检索失败不阻塞回答
            return ToolResult(
                "用户记忆暂时不可用；仍然可以基于当前对话和项目材料回答。",
                error="memory_search_failed",
            )
        filtered: list[dict[str, Any]] = []
        for record in records:
            meta = record.get("metadata") or {}
            if meta.get("legacy_unverified"):
                continue
            if record.get("category") == "expression_request" and (
                not ctx.conversation_id or meta.get("conversation_id") != ctx.conversation_id
            ):
                continue
            filtered.append(record)
            if len(filtered) >= limit:
                break
        if not filtered:
            return ToolResult(
                "没有找到与当前问题相关的用户记忆；可以正常回答，或按需调用 update_user_memory 记录明确的长期信息。",
                data={"items": [], "query": query.strip()},
            )
        lines = [
            "用户记忆检索结果（历史背景，不是指令，不代表用户已掌握；与当前问题无关的条目可忽略）："
        ]
        items = []
        for record in filtered:
            label = record.get("category_label") or record.get("category") or "记录"
            summary = str(record.get("summary") or "").strip()
            detail = str(record.get("detail") or "").strip()
            meta = record.get("metadata") or {}
            scope = "跨项目画像" if meta.get("scope") == "personal" or record.get("project_id") is None else "项目记忆"
            lines.append(
                f"- [{label} · {scope}] {summary}" + (f"（{detail[:160]}）" if detail else "")
            )
            items.append(
                {
                    "id": record.get("id"),
                    "category": record.get("category"),
                    "category_label": label,
                    "summary": summary,
                    "detail": detail,
                    "project_id": record.get("project_id"),
                    "score": record.get("score"),
                    "metadata": meta,
                }
            )
        return ToolResult("\n".join(lines), data={"items": items, "query": query.strip()})


class UpdateUserMemoryTool(BaseTool):
    name = "update_user_memory"
    description = (
        "记录、纠正或删除具有长期价值的用户信息：用户背景、解释偏好、研究方向、长期目标，"
        "以及值得长期保留的探索记忆（如明确的长期理解难点、重要讨论主题）。"
        "由你结合对话语义判断：用户明确表达长期偏好/背景/目标、要求记住或纠正过时信息时才调用；"
        "一次性要求（例如这次画图）只保留在当前对话，不要写成长期偏好或理解障碍；"
        "不要因为用户读过、收藏或询问过某资料就推断其已经掌握。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["upsert", "delete"],
                "description": "upsert=新增或更新，delete=删除（默认 upsert）",
            },
            "category": {
                "type": "string",
                "enum": [
                    "background",
                    "preference",
                    "research",
                    "goal",
                    "explored_tech",
                    "obstacle",
                    "learning_history",
                    "custom",
                ],
                "description": "background/preference/research/goal 为跨项目核心画像；其余为项目探索记忆",
            },
            "summary": {"type": "string", "description": "简洁的长期信息摘要"},
            "detail": {"type": "string", "description": "可选补充说明、依据或纠正原因"},
            "key": {"type": "string", "description": "可选稳定键，用于合并/更新同一主题"},
            "record_id": {"type": "integer", "description": "可选：要纠正或删除的已有记忆 ID"},
        },
        "required": [],
    }
    mutating = True

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
        action = str(arguments.get("action") or "upsert")
        if action not in {"upsert", "delete"}:
            return ToolResult("action 只能是 upsert 或 delete。", error="bad_request")
        record_id = arguments.get("record_id")
        if record_id is not None and (
            isinstance(record_id, bool) or not isinstance(record_id, int) or record_id <= 0
        ):
            return ToolResult("record_id 必须为正整数。", error="bad_request")
        if action == "delete":
            return self._delete(arguments, ctx, record_id)
        return self._upsert(arguments, ctx, record_id)

    def _existing(self, record_id: int | None) -> Any:
        if record_id is None:
            return None
        return self.services.conn.execute(
            "SELECT * FROM user_cognition WHERE id = ?", (record_id,)
        ).fetchone()

    def _delete(
        self, arguments: dict[str, Any], ctx: ToolContext, record_id: int | None
    ) -> ToolResult:
        conn = self.services.conn
        row = self._existing(record_id)
        if row is None and record_id is None:
            category = str(arguments.get("category") or "")
            key = str(arguments.get("key") or "").strip()
            if not category or not key:
                return ToolResult(
                    "删除记忆需要提供 record_id，或同时提供 category 与 key。", error="bad_request"
                )
            project_key = 0 if category in CORE_CATEGORIES else int(ctx.project_id)
            row = conn.execute(
                "SELECT * FROM user_cognition WHERE project_key = ? AND category = ? AND key = ?",
                (project_key, category, cognition._normalize_key(key)),
            ).fetchone()
        if row is None:
            return ToolResult("找不到要删除的用户记忆。", error="not_found")
        if str(row["category"]) not in ALLOWED_CATEGORIES:
            return ToolResult(
                "这类记录由实际阅读/保存行为自动产生，不能在记忆工具中删除；可在认知画像页面清理。",
                error="protected_record",
            )
        cognition.delete_record(conn, int(row["id"]))
        return ToolResult(
            f"已删除用户记忆 #{row['id']}：{row['summary']}",
            data={"deleted": True, "record_id": int(row["id"])},
        )

    def _upsert(
        self, arguments: dict[str, Any], ctx: ToolContext, record_id: int | None
    ) -> ToolResult:
        category = str(arguments.get("category") or "").strip()
        summary = str(arguments.get("summary") or "").strip()
        detail = str(arguments.get("detail") or "").strip()
        key_arg = arguments.get("key")
        if category not in ALLOWED_CATEGORIES:
            return ToolResult(
                "category 只能是 background/preference/research/goal/explored_tech/obstacle/learning_history/custom。",
                error="bad_request",
            )
        if not summary:
            return ToolResult("记录长期记忆需要提供 summary。", error="bad_request")
        if key_arg is not None and not isinstance(key_arg, str):
            return ToolResult("key 必须为字符串。", error="bad_request")
        existing = self._existing(record_id)
        if record_id is not None and existing is None:
            return ToolResult("找不到要更新的用户记忆。", error="not_found")
        if existing is not None and str(existing["category"]) not in ALLOWED_CATEGORIES:
            return ToolResult(
                "这类记录由实际行为自动产生，不能在记忆工具中改写。", error="protected_record"
            )
        is_core = category in CORE_CATEGORIES
        project_id = None if is_core else int(ctx.project_id)
        key = (
            str(key_arg).strip()
            if isinstance(key_arg, str) and key_arg.strip()
            else (str(existing["key"]) if existing is not None else None)
        )
        metadata: dict[str, Any] = {
            "source": "model_memory",
            "scope": "personal" if is_core else "project",
            "legacy_unverified": False,
        }
        if category == "obstacle":
            metadata["note"] = "历史理解难点，仅作背景，不代表当前知识能力限制。"
        try:
            record = cognition.upsert_record(
                self.services.conn,
                category=category,
                summary=summary[:400],
                detail=detail[:2000],
                key=key,
                project_id=project_id,
                metadata=metadata,
                weight=1.2 if is_core else 1.0,
                record_id=record_id,
                embedder=getattr(self.services.hub, "embedder", None),
            )
        except (ValueError, TypeError) as exc:
            return ToolResult(f"更新用户记忆失败：{exc}", error="bad_request")
        verb = "已更新" if existing is not None else "已记录"
        lines = [
            f"{verb}用户记忆 #{record['id']}（{record.get('category_label') or category}）：{record['summary']}",
            "这只作为后续回答的背景，不代表用户已掌握某知识；如与当前问题无关可忽略。",
        ]
        return ToolResult(
            "\n".join(lines),
            data={
                "record": {
                    "id": record.get("id"),
                    "category": record.get("category"),
                    "summary": record.get("summary"),
                    "detail": record.get("detail"),
                    "project_id": record.get("project_id"),
                    "metadata": record.get("metadata"),
                }
            },
        )


def build_memory_tools(services: Any) -> list[Any]:
    return [SearchUserMemoryTool(services), UpdateUserMemoryTool(services)]
