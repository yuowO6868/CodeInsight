"""从仓库根目录运行，对固定提交建临时索引，不使用工作台数据库。"""

import io
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

BASE = "4e3907b2e74244cbc51a540f6b1d3a07db522387"
ACT = "742c753c0d4a5d87076c8f69e5628c79a8cc5488"
ROOT = Path(__file__).resolve().parents[1]
CI = "src.codeinsight."
cases = {
    "ACT": [
        (
            "detr.models.transformer.Transformer.__init__",
            "detr.models.transformer.Transformer._reset_parameters",
        ),
        ("utils.EpisodicDataset.__init__", "utils.EpisodicDataset.__getitem__"),
        (
            "detr.models.position_encoding.PositionEmbeddingLearned.__init__",
            "detr.models.position_encoding.PositionEmbeddingLearned.reset_parameters",
        ),
        ("policy.ACTPolicy.__call__", "policy.kl_divergence"),
        ("imitate_episodes.train_bc", "imitate_episodes.forward_pass"),
        ("detr.models.build_ACT_model", "detr.models.detr_vae.build"),
    ],
    "CodeInsight": [
        (CI + "cognitive.indexing.indexer.run_index", CI + "cognitive." + t)
        for t in [
            "indexing.edges.write_edges",
            "indexing.edges.build_bindings",
            "indexing.symbols.write_symbols",
            "parsing.python_parser.PythonParser",
            "indexing.edges.EdgeResolver",
        ]
    ]
    + [
        (CI + "agent." + s, CI + "agent." + t)
        for s, t in [
            ("ledger.EventLedger.start", "ledger.EventLedger.record"),
            ("runtime.AgentRuntime.run", "runtime.AgentRuntime._run_scoped"),
            ("answer.Grounding.add", "answer.Grounding.identity"),
        ]
    ],
}


def run(folder, version):
    src = folder / "src" if version == "base" else ROOT / "src"
    sys.path.insert(0, str(src))
    import codeinsight
    from codeinsight.cognitive.indexing.indexer import index_project
    from codeinsight.cognitive.retrieval.retriever import Retriever

    assert Path(codeinsight.__file__).is_relative_to(src)
    for label, path, ref in [("ACT", ROOT.parent / "ACT", ACT), ("CodeInsight", ROOT, BASE)]:
        db = folder / f"{label}-{version}.db"
        index_project(db, root=path, name=label, ref=ref, embed=False)
        with closing(sqlite3.connect(db)) as conn:
            conn.row_factory = sqlite3.Row
            sql = conn.execute
            prefix = "%" if label == "ACT" else CI + "%"
            print(version, label)
            for kind in ("call", "imports"):
                print(
                    kind,
                    tuple(
                        sql(
                            """select count(*), count(dst_symbol_id) from edge
                where kind=? and src_qualname like ?""",
                            (kind, prefix),
                        ).fetchone()
                    ),
                )
            print(
                "self",
                tuple(
                    sql(
                        """select count(*),sum(e.dst_symbol_id=d.id) from edge e
            join symbol s on s.id=e.src_symbol_id join symbol d on d.parent_symbol_id=s.parent_symbol_id
            and d.name=substr(e.dst_name,6) and d.kind='method' where e.kind='call' and s.kind='method'
            and e.dst_name glob 'self.*' and s.qualname like ?""",
                        (prefix,),
                    ).fetchone()
                ),
            )
            if version == "p0":
                conn.execute("attach database ? as old", (str(folder / f"{label}-base.db"),))
                for row in sql(
                    """
                    select d.kind, a.dst_name, d.qualname, count(*)
                    from old.edge a join old.symbol d on d.id=a.dst_symbol_id
                    where a.kind='call' and a.src_qualname like ?
                    and not exists (select 1 from main.edge b where b.kind=a.kind
                    and b.src_qualname=a.src_qualname and b.lineno=a.lineno
                    and b.dst_name=a.dst_name and b.dst_symbol_id is not null
                    and b.dst_qualname=a.dst_qualname)
                    group by d.kind,a.dst_name,d.qualname""",
                    (prefix,),
                ):
                    print("removed", label, *row)
            ret = Retriever(conn)
            hits = top1 = top5 = 0
            for caller, target in cases[label]:
                for q in (caller, target):
                    assert (
                        sql("select count(*) from symbol where qualname=?", (q,)).fetchone()[0] == 1
                    ), q
                hit = sql(
                    """select count(*) from edge e join symbol d on e.dst_symbol_id=d.id
                where e.kind='call' and e.src_qualname=? and d.qualname=?""",
                    (caller, target),
                ).fetchone()[0]
                query = target.split(".")[-1]
                ranks = [
                    i
                    for i, r in enumerate(ret.retrieve(query, k=5, project_id=1), 1)
                    if r.qualname == caller
                ]
                print(caller, query, int(bool(hit)), min(ranks, default="-"))
                hits += bool(hit)
                top1 += 1 in ranks
                top5 += bool(ranks)
            print("pairs, linked, top1, top5", len(cases[label]), hits, top1, top5)
            for row in sql(
                """select src_qualname,dst_name,dst_qualname,lineno from edge
            where confidence=0.8 and dst_symbol_id is not null and kind='call' and src_qualname like ?""",
                (prefix,),
            ):
                print("inferred", *row)


if __name__ == "__main__":
    if len(sys.argv) == 3:
        run(Path(sys.argv[1]), sys.argv[2])
    else:
        with tempfile.TemporaryDirectory() as temp:
            data = subprocess.check_output(
                ["git", "archive", "--format=zip", BASE, "src"], cwd=ROOT
            )
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                archive.extractall(temp)
            for version in ("base", "p0"):
                subprocess.run([sys.executable, "-X", "utf8", __file__, temp, version], check=True)
