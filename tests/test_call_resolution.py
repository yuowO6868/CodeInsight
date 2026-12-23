"""用一个临时项目检查最终写入 SQLite 的调用目标。无需模型或密钥。"""

import sqlite3
from contextlib import closing

import pytest

from codeinsight.cognitive.indexing.indexer import index_project

FILES = {
    "src/store/db.py": "class DB:\n    def save(self): pass\ndef write(): pass\n",
    "client.py": """
from store.db import DB as Store, write as send
import store.db as database

def run():
    a = Store()
    b = a
    b.save()
    f = send
    f()
    database.write()
    database.missing()
    a()

class Service:
    def execute(self): self.db.save()
    def __init__(self): self.db = Store()

def uncertain(flag, other):
    a = Store()
    if flag:
        a = other
    a.save()

NORMALIZE = lambda x: x

def outer():
    def inner(): pass
    inner()
    NORMALIZE(1)

def private():
    import store.db as hidden

def unrelated():
    hidden.write()
    inner()
""",
    "auth.py": "def check(): pass\n",
    "pkg/__init__.py": "",
    "pkg/db.py": "def fetch(): pass\n",
    "normal.py": "from auth import check\ndef login(): check()\n",
    "alias.py": "from auth import check as verify\ndef login(): verify()\n",
    "module_alias.py": "import pkg.db as db\ndef load(): db.fetch()\n",
    "early.py": "class A:\n    def check(self): pass\n    def run(self): self.check()\n",
    "late.py": "class A:\n    def run(self): self.check()\n    def check(self): pass\n",
    "collision.py": (
        "class A:\n    def check(self): pass\ndef check(): pass\ndef run(): check()\n"
    ),
    "shadow.py": "from auth import check\ndef run(check): check()\n",
    "instance.py": "class A:\n    def check(self): pass\ndef run():\n    a = A()\n    a.check()\n",
}


@pytest.fixture(scope="module")
def calls(tmp_path_factory):
    work = tmp_path_factory.mktemp("calls")
    root = work / "demo"
    for path, source in FILES.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")
    db = work / "demo.db"
    index_project(db, root=root, name="demo")
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute("""
            SELECT e.src_qualname, e.dst_name, d.qualname
            FROM edge e LEFT JOIN symbol d ON d.id = e.dst_symbol_id
            WHERE e.kind = 'call'
        """).fetchall()


@pytest.mark.parametrize(
    "caller, name, expected",
    [
        ("client.outer", "inner", "client.outer.inner"),
        ("client.outer", "NORMALIZE", "client.NORMALIZE"),
        ("client.unrelated", "inner", None),
        ("client.run", "b.save", "src.store.db.DB.save"),
        ("client.run", "f", "src.store.db.write"),
        ("client.run", "database.write", "src.store.db.write"),
        ("client.run", "database.missing", None),
        ("client.run", "a", None),
        ("client.Service.execute", "self.db.save", "src.store.db.DB.save"),
        ("client.uncertain", "a.save", None),
        ("client.unrelated", "hidden.write", None),
        ("normal.login", "check", "auth.check"),
        ("alias.login", "verify", "auth.check"),
        ("module_alias.load", "db.fetch", "pkg.db.fetch"),
        ("early.A.run", "self.check", "early.A.check"),
        ("late.A.run", "self.check", "late.A.check"),
        ("collision.run", "check", "collision.check"),
        ("shadow.run", "check", None),
        ("instance.run", "a.check", "instance.A.check"),
    ],
)
def test_target(calls, caller, name, expected):
    """空列表表示未记录调用，[None] 表示保留了调用但未绑定目标。"""
    actual = [dst for src, raw, dst in calls if src == caller and raw == name]
    assert actual == [expected], (caller, name, actual, expected)
