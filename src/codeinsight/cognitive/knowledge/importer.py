"""本地参考资料导入：Markdown / 纯文本 / PDF 正文提取。"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

MAX_IMPORT_BYTES = 25 * 1024 * 1024
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".text", ".rst", ".log", ".csv", ".json"}


class ImportErrorText(ValueError):
    """导入失败原因可直接展示给用户。"""


def _clean_text(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    return text.strip()


def _pdf_text(data: bytes) -> str:
    # 优先用 PyMuPDF（本机已有）；不可用时回退系统 pdftotext。
    try:
        import fitz  # type: ignore[import-not-found]

        with fitz.open(stream=data, filetype="pdf") as document:
            pages = [page.get_text("text") or "" for page in document]
        text = _clean_text("\n\n".join(pages))
        if text:
            return text
    except Exception:  # noqa: BLE001 —— 尝试下一个提取器
        pass
    executable = shutil.which("pdftotext")
    if not executable:
        raise ImportErrorText("PDF 正文提取工具不可用，请安装 pdftotext 或改为导入 Markdown/文本。")
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as handle:
        handle.write(data)
        temp = Path(handle.name)
    try:
        completed = subprocess.run(
            [executable, "-layout", "-enc", "UTF-8", str(temp), "-"],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ImportErrorText(f"PDF 正文提取失败：{exc}") from exc
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "ignore")[:200]
        raise ImportErrorText(f"PDF 正文提取失败：{detail or '无法解析该 PDF'}")
    return _clean_text(completed.stdout.decode("utf-8", "replace"))


def _title_from_body(body: str, filename: str) -> str:
    for line in body.splitlines()[:20]:
        match = re.match(r"^\s*#\s+(.+?)\s*#*\s*$", line)
        if match and len(match.group(1).strip()) >= 2:
            return match.group(1).strip()[:200]
    stem = Path(filename or "未命名资料").stem.strip()
    return (stem or "未命名资料")[:200]


def extract_document(filename: str, data: bytes) -> dict[str, Any]:
    """从上传文件中提取正文和标题；不把二进制内容当正文索引。"""
    if not data:
        raise ImportErrorText("文件内容为空。")
    if len(data) > MAX_IMPORT_BYTES:
        raise ImportErrorText("文件超过 25 MB 上限，请拆分或压缩后导入。")
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".pdf" or data[:5] == b"%PDF-":
        body = _pdf_text(data)
        if not body:
            raise ImportErrorText("未能从这个 PDF 中提取到可读文字（可能是扫描件）。")
        return {
            "title": _title_from_body(body, filename),
            "body": body,
            "source_type": "pdf",
            "metadata": {"filename": Path(filename or "document.pdf").name, "bytes": len(data)},
        }
    if suffix and suffix not in TEXT_SUFFIXES:
        # 未知后缀仍尝试按文本解码，但拒绝明显二进制内容。
        if b"\x00" in data[:2048]:
            raise ImportErrorText("只支持 Markdown、纯文本和 PDF 文件。")
    try:
        body = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            body = data.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ImportErrorText("文本文件需要使用 UTF-8 或 GB18030 编码。") from exc
    body = _clean_text(body)
    if not body:
        raise ImportErrorText("文件里没有可导入的正文。")
    return {
        "title": _title_from_body(body, filename),
        "body": body,
        "source_type": "markdown" if suffix in {".md", ".markdown"} else "text",
        "metadata": {"filename": Path(filename or "document").name, "bytes": len(data)},
    }
