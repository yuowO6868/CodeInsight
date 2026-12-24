"""按索引中的调用点和同版本源码分类。只读分析，不加载目标依赖。"""

import ast
import builtins
import symtable
import sys
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class Classification:
    category: str
    target: str
    reason: str


class CallClassifier:
    """每个文件构造一次。外部路径表示静态导入来源，不保证运行时属性存在。"""

    def __init__(self, source: str, local_roots: set[str], ambiguous: set[str]):
        self.local_roots = local_roots
        self.ambiguous = ambiguous
        self.imports = defaultdict(set)
        self.scopes = {}
        self.patched = set()
        tree = ast.parse(source)
        table = symtable.symtable(source, "<source>", "exec")
        self.module = table

        def visit(t, prefix):
            self.scopes.setdefault(prefix, []).append(t)
            for child in t.get_children():
                visit(child, (prefix + "." + child.get_name()).strip("."))

        visit(table, "")
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                for a in stmt.names:
                    head = a.name.split(".")[0]
                    self.imports[a.asname or head].add(a.name if a.asname else head)
            elif isinstance(stmt, ast.ImportFrom) and not stmt.level and stmt.module:
                for a in stmt.names:
                    self.imports[a.asname or a.name].add(stmt.module + "." + a.name)
        aliases = {"builtins"}
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                aliases.update(a.asname or a.name for a in n.names if a.name == "builtins")
        for n in ast.walk(tree):
            if (
                isinstance(n, ast.Attribute)
                and isinstance(n.ctx, ast.Store)
                and isinstance(n.value, ast.Name)
                and n.value.id in aliases
            ):
                self.patched.add(n.attr)

    def classify(
        self,
        scope: str,
        name: str,
        bound: str | None,
        candidate: str | None = None,
        confidence: float = 1,
    ) -> Classification:
        if bound:
            return Classification("Internal", bound, "已有仓库内目标 ID")
        root, dot, suffix = name.partition(".")
        if candidate in self.ambiguous:
            return Classification("Ambiguous", candidate, "限定名对应多个定义")
        tables = self.scopes.get(scope, [])
        if len(tables) > 1:
            return Classification("Ambiguous", "", "存在多个同名作用域")
        if not tables or not root.isidentifier() or root in self.patched:
            return Classification("Unknown", "", "动态改写或作用域无法确认")
        current = tables[0]
        if scope and root in current.get_identifiers() and not current.lookup(root).is_global():
            return Classification("Unknown", "", "局部变量、参数或闭包，未确定目标")
        symbol = self.module.lookup(root) if root in self.module.get_identifiers() else None
        paths = self.imports.get(root, set())
        if len(paths) > 1:
            return Classification("Ambiguous", "", "同一名称有多个导入来源")
        if symbol and symbol.is_assigned():
            return Classification("Unknown", "", "模块内定义或重新赋值")
        if paths and confidence == 1:
            path = next(iter(paths)) + dot + suffix
            top = path.split(".")[0]
            if top in self.local_roots:
                return Classification("Unknown", path, "本地包路径未解析到符号")
            if path in self.ambiguous:
                return Classification("Ambiguous", path, "多个候选定义")
            kind = "Stdlib" if top in sys.stdlib_module_names else "External"
            return Classification(kind, path, "显式绝对导入，按本地包及标准库清单排除")
        if (
            not dot
            and not (symbol and symbol.is_imported())
            and callable(vars(builtins).get(root))
            and (
                confidence == 1
                or root in {"getattr", "setattr", "hasattr", "delattr", "isinstance", "super"}
            )
        ):
            return Classification("Builtin", "builtins." + root, "裸调用，无已知同名绑定")
        return Classification("Unknown", "", "缺少可靠的静态绑定证据")
