"""请求内只读结果复用。工具名称精确匹配注册表，参数按各工具的实际语义归一。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codeinsight.agent.tool import ToolResult
from codeinsight.agent.tools_code import MAX_READ_LINES
from codeinsight.cognitive.indexing.source_store import SourceError
from codeinsight.cognitive.workspace import list_paths, read_current

_INDEX = {"search_code", "find_symbol", "get_callers", "get_callees", "get_module_overview"}


def _key(name: str, args: dict[str, Any]) -> str:
    return json.dumps([name, args], sort_keys=True, ensure_ascii=False)


def _search_stamp(root: str, folder: str) -> str | None:
    """把未命中文件也纳入校验，目录增删或文件改变时重新搜索。"""
    try:
        paths, partial = list_paths(root, path=folder)
        if partial:
            return None
        digest = hashlib.sha256()
        for path in paths:
            info = (Path(root) / path).stat()
            digest.update(
                repr((path, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)).encode()
            )
        return digest.hexdigest()
    except (OSError, SourceError, ValueError):
        return None


@dataclass
class RequestCache:
    """每个 run 独享。索引版本由运行时在查找前和返回后校验。"""

    root: str
    results: dict[str, ToolResult] = field(default_factory=dict)

    def lookup(self, name: str, arguments: dict[str, Any]) -> tuple[str | None, ToolResult | None]:
        """返回可写入的键及命中结果。版本不明确的请求交给原工具。"""
        args = dict(arguments)
        if name == "search_files":
            if not self.root:
                return None, None
            stamp = _search_stamp(self.root, str(args.get("path") or ""))
            if not stamp:
                return None, None
            args["query"] = " ".join(str(args.get("query") or "").casefold().split()[:12])
            key = _key(name, args) + stamp
        elif name == "read_file":
            if (
                not args.keys() <= {"path", "start_line", "end_line", "source_kind"}
                or args.get("source_kind", "workspace") != "workspace"
            ):
                return None, None
            path = str(args.get("path") or "").strip()
            try:
                start = max(1, int(args.get("start_line") or 1))
                end = min(
                    start + MAX_READ_LINES - 1,
                    int(args.get("end_line") or start + MAX_READ_LINES - 1),
                )
            except (TypeError, ValueError, OverflowError):
                return None, None
            if end < start:
                return None, None
            key = _key(name, dict(path=path, start_line=start, end_line=end))
            result = self.results.get(key)
            # 完整覆盖时复用真实的较大窗口，保留原范围、行号和来源编号。
            if result is None:
                for candidate in self.results.values():
                    d = candidate.data
                    if (
                        not candidate.truncated
                        and d.get("path") == path
                        and d.get("start_line", start + 1) <= start <= end <= d.get("end_line", 0)
                    ):
                        result = candidate
                        break
            if result and self.root:
                citations = result.data.get("citations") or []
                sha = citations[0].get("content_sha256") if citations else None
                try:
                    if not sha or hashlib.sha256(read_current(self.root, path)).hexdigest() != sha:
                        return None, None
                except (SourceError, OSError, ValueError):
                    return None, None
            return key, result
        elif name in _INDEX:
            if name == "search_code":
                args["query"] = str(args.get("query") or "").strip()
                args["top_k"] = args.get("top_k") or 8
            if name in {"get_callers", "get_callees"}:
                args["symbol"] = str(args.get("symbol") or "").strip()
            key = _key(name, args)
        else:
            return None, None
        return key, self.results.get(key)

    def save(self, key: str | None, result: ToolResult) -> None:
        """失败、跳过不可读文件及超量结果不写入缓存。"""
        if key and not result.error and not result.data.get("skipped") and len(self.results) < 48:
            self.results[key] = result
