"""离线复核页。先看固定版本源码，再展开预标和三种预测。"""

from html import escape

STYLE = """body{margin:auto;max-width:960px;padding:36px 5%;font:16px/1.65 system-ui;color:#172b40;background:#f4f7fa}
article{background:white;border:1px solid #dce4ec;border-radius:14px;margin:16px 0;padding:20px}
code,pre{font:14px/1.65 Consolas,monospace;overflow:auto;background:#eaf0f5;display:block;padding:10px}
summary,a{cursor:pointer;color:#09675d} small{color:#45617a} b{color:#155d58}
span{display:block;scroll-margin-top:38vh}span:target{background:#ffe694}
details{margin:10px 0} table{width:100%;text-align:left;overflow-wrap:anywhere}td{padding:5px;border-bottom:1px solid #ddd}
h2{margin:8px 0} a{margin-right:12px}"""


def review(out, rows, sources):
    header = f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>{STYLE}</style>'
    page = [
        header,
        "<title>调用关系复核</title><small>ACT 742c753　/　CodeInsight 4e3907b</small><h1>逐条复核调用目标</h1>",
        "<p>先点文件查看固定版本源码，在 blind.csv 副本记录判断，再展开预标。预标由 AI 按源码整理，尚未人工确认。内部边按直接定义位置判定，类构造指向类。无法唯一确定的动态调用不计分。</p>",
    ]
    files = {}
    for idx, row in enumerate(rows, 1):
        repo, path, n, name, line, kind, target, reason, *rest = row
        key = (repo, path)
        if key not in files:
            files[key] = f"source-{len(files) + 1}.html"
            body = "".join(
                f'<span id="L{i}">{i:4}  {escape(text)}</span>'
                for i, text in enumerate(sources[key], 1)
            )
            (out / files[key]).write_text(
                header + f"<title>{escape(path)}</title><b>{escape(path)}</b><pre>{body}</pre>",
                encoding="utf8",
            )
        page.append(
            f'<article id="case{idx}"><small>{idx:02d} / {len(rows)}　{repo}</small><h2>{escape(name)}</h2><a target="_blank" href="{files[key]}#L{n}">{escape(path)} · 第 {n} 行</a><code>{escape(line)}</code>'
        )
        page.append(
            f"<details><summary>查看预标与依据</summary><p><b>{kind}</b>　{escape(target or '动态不确定')}</p>{escape(reason)}</details>"
        )
        page.append("<details><summary>查看三种内部边预测</summary><table>")
        for label, pred in zip(("简单 AST", "原版", "P0"), rest[:3], strict=True):
            expected = target if kind == "Internal" else ""
            verdict = (
                "不计分"
                if kind == "Unknown"
                else ("TP" if pred else "正确拒绝")
                if pred == expected
                else ("FP + FN" if pred and expected else "FP" if pred else "FN")
            )
            page.append(
                f"<tr><td>{label}</td><td>{escape(pred or '无内部边')}</td><td>{verdict}</td></tr>"
            )
        page.append(f"</table>分类器输出　{rest[3]}　{escape(rest[4])}</details></article>")
    (out / "review.html").write_text("\n".join(page), encoding="utf8")
