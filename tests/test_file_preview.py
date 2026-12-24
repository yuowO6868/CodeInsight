"""原始文件安全预览端点：只允许受限 PDF，拒绝越界与超大文件。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from codeinsight.api.app import create_app
from codeinsight.config import settings
from codeinsight.storage.sqlite import db_path, ensure_schema, open_sqlite


@pytest.fixture
def preview_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
    data = tmp_path / "data"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "doc.pdf").write_bytes(b"%PDF-1.4\npreview-body")
    (repo / "notes.txt").write_text("plain text", encoding="utf-8")
    (repo / ".git").mkdir()
    (repo / ".git" / "hidden.pdf").write_bytes(b"%PDF-1.4\nhidden")
    monkeypatch.setattr(settings, "data_dir", data)
    ensure_schema(db_path(data))
    conn = open_sqlite(db_path(data), row_factory=True)
    try:
        conn.execute(
            "INSERT INTO project(id,name,root_path) VALUES(1,'preview',?)", (str(repo),)
        )
        conn.commit()
    finally:
        conn.close()
    return TestClient(create_app()), repo


def test_pdf_preview_returns_inline_bytes(preview_client: tuple[TestClient, Path]) -> None:
    client, _repo = preview_client
    response = client.get("/projects/1/file-raw", params={"path": "doc.pdf"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.content.startswith(b"%PDF-1.4")


def test_preview_rejects_non_pdf_and_traversal(preview_client: tuple[TestClient, Path]) -> None:
    client, _repo = preview_client
    for path, status in (
        ("notes.txt", 400),
        ("../outside.pdf", 404),
        ("/etc/passwd", 404),
        (".git/hidden.pdf", 400),
        ("missing.pdf", 404),
    ):
        response = client.get("/projects/1/file-raw", params={"path": path})
        assert response.status_code == status, (path, response.text)
        assert response.json()["error"]["code"] in {"bad_request", "not_found"}


def test_preview_rejects_oversized_file(
    preview_client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _repo = preview_client
    monkeypatch.setattr("codeinsight.cognitive.workspace.MAX_PREVIEW_BYTES", 4)
    response = client.get("/projects/1/file-raw", params={"path": "doc.pdf"})
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "bad_request"

    missing = client.get("/projects/999/file-raw", params={"path": "doc.pdf"})
    assert missing.status_code == 404
