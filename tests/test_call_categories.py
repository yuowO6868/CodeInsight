"""分类只读源码，不实际导入示例依赖。"""

import pytest

from codeinsight.cognitive.indexing.call_categories import CallClassifier


@pytest.mark.parametrize(
    "source,scope,name,kind,target",
    [
        ("import numpy as np", "", "np.array", "External", "numpy.array"),
        ("from httpx import Client as C", "", "C", "External", "httpx.Client"),
        ("import json", "", "json.loads", "Stdlib", "json.loads"),
        ("import os.path", "", "os.path.join", "Stdlib", "os.path.join"),
        ("def f(): return max([])", "f", "max", "Builtin", "builtins.max"),
        ("def f(max): return max([])", "f", "max", "Unknown", ""),
        ("import json\ndef f(json): return json.loads(x)", "f", "json.loads", "Unknown", ""),
        ("import app", "", "app.run", "Unknown", "app.run"),
        ("import lib as a\nimport lib2 as a", "", "a.foo", "Ambiguous", ""),
        ("import builtins as b\nb.print = log", "", "print", "Unknown", ""),
        ("def f(x): x.save()", "f", "x.save", "Unknown", ""),
        ("import lib\nlib=other", "", "lib.foo", "Unknown", ""),
        ("from .local import run", "", "run", "Unknown", ""),
    ],
)
def test_category(source, scope, name, kind, target):
    got = CallClassifier(source, {"app"}, set()).classify(scope, name, None)
    assert (got.category, got.target) == (kind, target)


def test_resolved_and_ambiguous():
    c = CallClassifier("", set(), {"a.f"})
    assert c.classify("", "f", "a.f").category == "Internal"
    assert c.classify("", "f", None, "a.f").category == "Ambiguous"
