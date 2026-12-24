"""固定输入，比较三种调用边策略。只在临时数据库中替换调用边。"""

import ast
import csv
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from contextlib import closing, redirect_stdout
from pathlib import Path

from call_review import review
from compare_p0 import ACT, BASE, CI, ROOT, cases

OUT = ROOT.parent / "CodeInsight-B" / "call-eval"
VERSIONS = ("Naive", "Basic", "P0")


def archive(root, ref, *paths):
    data = subprocess.check_output(["git", "archive", "--format=zip", ref, *paths], cwd=root)
    return zipfile.ZipFile(io.BytesIO(data))


def worker(folder, version):
    src = folder / "src" if version == "Basic" else ROOT / "src"
    sys.path.insert(0, str(src))
    import codeinsight
    from codeinsight.cognitive.indexing.indexer import index_project
    from codeinsight.cognitive.retrieval.retriever import Retriever

    assert Path(codeinsight.__file__).is_relative_to(src)
    for repo, root, ref in [("ACT", ROOT.parent / "ACT", ACT), ("CodeInsight", ROOT, BASE)]:
        db = folder / f"{repo}-{version}.db"
        index_project(db, root=root, name=repo, ref=ref, embed=False)
        with closing(sqlite3.connect(db)) as conn:
            conn.row_factory = sqlite3.Row
            if version == "Naive":
                naive(conn)
            ret = Retriever(conn)
            ranks = []
            for caller, target in cases[repo]:
                query = target.split(".")[-1]
                rank = next(
                    (
                        i
                        for i, r in enumerate(ret.retrieve(query, k=5, project_id=1), 1)
                        if r.qualname == caller
                    ),
                    0,
                )
                ranks.append([repo, caller, query, rank])
            (folder / f"{repo}-{version}.json").write_text(json.dumps(ranks))


def naive(conn):
    """仅使用同类 self/cls 和全项目唯一短名，不读取原调用目标。"""
    names = defaultdict(list)
    full = defaultdict(list)
    for i, q, n in conn.execute(
        "select id,qualname,name from symbol where kind in ('function','method','class')"
    ):
        names[n].append((i, q))
        full[q].append((i, q))
    changes = []
    for i, name, parent in conn.execute("""select e.id,e.dst_name,p.qualname from edge e
        join symbol s on s.id=e.src_symbol_id left join symbol p on p.id=s.parent_symbol_id and p.kind='class'
        where e.kind='call'"""):
        parts = name.split(".")
        if parent and len(parts) == 2 and parts[0] in {"self", "cls"}:
            candidates = full[parent + "." + parts[1]]
        else:
            candidates = names[parts[-1]]
        changes.append((*(candidates[0] if len(candidates) == 1 else (None, None)), i))
    conn.executemany("update edge set dst_symbol_id=?,dst_qualname=? where id=?", changes)
    conn.commit()


def rows(folder, repo, v):
    with closing(sqlite3.connect(folder / f"{repo}-{v}.db")) as c:
        entries = c.execute(
            """select f.path,e.lineno,e.dst_name,e.src_qualname,d.qualname,
        e.dst_qualname,e.confidence,m.qualname from edge e join symbol s on s.id=e.src_symbol_id
        join file f on f.id=s.file_id join module m on m.id=s.module_id
        left join symbol d on d.id=e.dst_symbol_id where e.kind='call'
        and e.src_qualname like ? order by f.path,e.lineno,e.dst_name""",
            ("%" if repo == "ACT" else CI + "%",),
        ).fetchall()
        data = {tuple(r[:4]): r[4:] for r in entries}
        assert len(data) == len(entries)
        modules = {r[0] for r in c.execute("select qualname from module")}
        dup = {
            r[0]
            for r in c.execute("select qualname from symbol group by qualname having count(*)>1")
        }
        return data, modules, dup


def save(name, header, body):
    with (OUT / name).open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(body)


def report(folder):
    sys.path.insert(0, str(ROOT / "src"))
    from codeinsight.cognitive.indexing.call_categories import CallClassifier

    OUT.mkdir(exist_ok=True, parents=True)
    with Path(__file__).with_name("call_gold.tsv").open(encoding="utf8") as f:
        gold = list(csv.DictReader(f, delimiter="\t"))
    sources = {}
    inventory = []
    results = []
    ranks = []
    for repo, root, ref in [("ACT", ROOT.parent / "ACT", ACT), ("CodeInsight", ROOT, BASE)]:
        tables = []
        for v in VERSIONS:
            data, modules, dup = rows(folder, repo, v)
            tables.append(data)
            ranks.extend([v, *r] for r in json.loads((folder / f"{repo}-{v}.json").read_text()))
        assert all(t.keys() == data.keys() for t in tables)
        roots = {m.removeprefix("src.").split(".")[0] for m in modules} | {"src"}
        classes = {}
        code = {}
        lookup = {}
        with archive(root, ref, "*.py") as z:
            for key, (bound, candidate, confidence, module) in data.items():
                path, line, name, caller = key
                if path not in classes:
                    source = z.read(path).decode("utf-8-sig")
                    classes[path] = CallClassifier(source, roots, dup)
                    code[path] = source.splitlines()
                scope = caller.removeprefix(module).lstrip(".")
                cat = classes[path].classify(scope, name, bound, candidate, confidence)
                preds = [t[key][0] or "" for t in tables]
                inventory.append(
                    [repo, path, line, name, caller, *preds, cat.category, cat.target, cat.reason]
                )
                lookup.setdefault((path, line, name), []).append((preds, cat))
        for g in gold:
            if g["repo"] != repo:
                continue
            path = ("src/codeinsight/" if repo != "ACT" else "") + g["path"]
            n = int(g["line"])
            target = g["target"]
            if repo != "ACT" and g["category"] == "Internal":
                target = CI + target
            name = g["name"]
            matches = lookup.get((path, n, name), [])
            assert len(matches) == 1, (path, n, name, matches)
            preds, cat = matches[0]
            assert any(
                isinstance(c, ast.Call) and c.lineno == n and ast.unparse(c.func) == name
                for c in ast.walk(ast.parse("\n".join(code[path])))
            )
            sources[repo, path] = code[path]
            results.append(
                [
                    repo,
                    path,
                    n,
                    name,
                    code[path][n - 1].strip(),
                    g["category"],
                    target,
                    g["reason"],
                    *preds,
                    cat.category,
                    cat.target,
                ]
            )
    review(OUT, results, sources)
    save(
        "inventory.csv",
        ["项目", "路径", "行", "调用", "调用者", *VERSIONS, "分类", "候选", "依据"],
        inventory,
    )
    save(
        "review.csv",
        [
            "项目",
            "路径",
            "行",
            "调用",
            "源码",
            "预标类别",
            "预标目标",
            "理由",
            *VERSIONS,
            "分类",
            "候选",
            "核对意见",
        ],
        [r + [""] for r in results],
    )
    save("rank.csv", ["版本", "项目", "指定调用方", "查询", "排名(0为未进前五)"], ranks)
    save(
        "blind.csv",
        ["项目", "路径", "行", "调用", "源码", "我的类别", "我的目标", "证据行", "备注"],
        [r[:5] + [""] * 4 for r in results],
    )
    print("Python", sys.version)
    for repo in ["ACT", "CodeInsight", "合计"]:
        subset = [r for r in results if r[0] in (repo,) or repo == "合计"]
        valid = [r for r in subset if r[5] != "Unknown"]
        items = [r for r in inventory if repo == "合计" or r[0] == repo]
        print(
            repo,
            len(items),
            Counter(r[8] for r in items),
            len(valid),
            sum(r[5:7] == r[11:13] for r in valid),
        )
        for i, v in enumerate(VERSIONS, 8):
            tp = fp = fn = 0
            for r in valid:
                y = r[6] if r[5] == "Internal" else ""
                pred = r[i]
                tp += bool(y and pred == y)
                fp += bool(pred and pred != y)
                fn += bool(y and pred != y)
            rs = [
                k
                for version, label, _, _, k in ranks
                if version == v and (repo == "合计" or label == repo)
            ]
            print(
                v,
                "bound",
                sum(bool(r[i - 3]) for r in items),
                "tp fp fn",
                tp,
                fp,
                fn,
                "P R F1",
                round(tp / (tp + fp), 4) if tp + fp else "未定义",
                round(tp / (tp + fn), 4),
                round(2 * tp / (2 * tp + fp + fn), 4),
                "hit1 hit5 mrr",
                rs.count(1),
                sum(bool(k) for k in rs),
                round(sum(1 / k for k in rs if k) / len(rs), 4),
            )
    for r in results:
        if r[5:7] != r[11:13]:
            print("check", r[1:4], r[5:7], r[11:13])


if __name__ == "__main__":
    if len(sys.argv) == 3:
        worker(Path(sys.argv[1]), sys.argv[2])
    else:
        with tempfile.TemporaryDirectory() as tmp:
            with archive(ROOT, BASE, "src") as z:
                z.extractall(tmp)
            for v in VERSIONS:
                subprocess.run([sys.executable, "-X", "utf8", __file__, tmp, v], check=True)
            log = io.StringIO()
            with redirect_stdout(log):
                report(Path(tmp))
            (OUT / "results.txt").write_text(log.getvalue(), encoding="utf8")
            print(log.getvalue())
