"""后台轻量索引自动刷新：commit 前进了才增量更新，没变化不产生任务。"""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from codeinsight.api.auto_index import refresh_stale_projects, reset_auto_index_state
from codeinsight.api.relocation import recover_relocations
from codeinsight.cognitive.indexing.indexer import index_project
from codeinsight.storage.sqlite import db_path, open_sqlite


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return out.stdout.strip()


def _core(value: int) -> str:
    return (
        '"""核心逻辑。"""\n\n\n'
        "def helper() -> int:\n"
        '    """帮忙。"""\n'
        f"    return {value}\n"
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "demo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "core.py").write_text(_core(1), encoding="utf-8")
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "test")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "v1")
    return root


def _state(db: Path, name: str = "demo") -> tuple[int, str, int]:
    conn = open_sqlite(db, row_factory=True)
    try:
        row = conn.execute(
            "SELECT p.id, rs.head_commit, rs.index_epoch FROM project p "
            "JOIN repo_state rs ON rs.project_id = p.id WHERE p.name = ?",
            (name,),
        ).fetchone()
        return int(row[0]), str(row[1]), int(row[2])
    finally:
        conn.close()


def test_commit_advance_triggers_incremental_refresh(data_dir: Path, repo: Path) -> None:
    reset_auto_index_state()
    db = db_path(data_dir)
    index_project(db, root=repo, name="demo")
    project_id, first_head, first_epoch = _state(db, "demo")

    # 没有新提交：不产生新任务。
    assert asyncio.run(refresh_stale_projects()) == []
    conn = open_sqlite(db, row_factory=True)
    assert conn.execute("SELECT COUNT(*) FROM index_run WHERE project_id = ?", (project_id,)).fetchone()[0] == 1
    conn.close()

    (repo / "pkg" / "core.py").write_text(_core(2), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "v2")
    second_head = _git(repo, "rev-parse", "HEAD")

    assert asyncio.run(refresh_stale_projects()) == [project_id]
    project_id2, head, epoch = _state(db, "demo")
    assert project_id2 == project_id and head == second_head and epoch == first_epoch + 1

    conn = open_sqlite(db, row_factory=True)
    run = conn.execute(
        "SELECT base_commit, head_commit, mode, ok, files_total, symbols_added, stats_json "
        "FROM index_run WHERE project_id = ? ORDER BY id DESC LIMIT 1",
        (project_id,),
    ).fetchone()
    assert run["base_commit"] == first_head
    assert run["head_commit"] == second_head
    assert run["mode"] == "incremental" and run["ok"] == 1
    assert run["files_total"] == 2 and run["symbols_added"] > 0
    assert json.loads(run["stats_json"])["operation"] == "auto"
    conn.close()

    # 更新完成后再次扫描是 no-op。
    assert asyncio.run(refresh_stale_projects()) == []


def test_running_index_is_skipped(data_dir: Path, repo: Path) -> None:
    reset_auto_index_state()
    db = db_path(data_dir)
    index_project(db, root=repo, name="demo")
    project_id, _, _ = _state(db, "demo")
    conn = open_sqlite(db, row_factory=True)
    cur = conn.execute(
        "INSERT INTO index_run(project_id, head_commit, mode, started_at, ok, stats_json) "
        "VALUES (?, '', 'full', datetime('now'), 0, ?)",
        (project_id, json.dumps({"operation": "import"})),
    )
    unfinished = int(cur.lastrowid)
    conn.commit()
    conn.close()

    (repo / "pkg" / "core.py").write_text(_core(3), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "v3")

    assert asyncio.run(refresh_stale_projects()) == []
    conn = open_sqlite(db, row_factory=True)
    row = conn.execute(
        "SELECT finished_at FROM index_run WHERE id = ?", (unfinished,)
    ).fetchone()
    assert row["finished_at"] is None
    conn.close()


def test_restart_marks_interrupted_auto_run_failed(data_dir: Path, repo: Path) -> None:
    reset_auto_index_state()
    db = db_path(data_dir)
    index_project(db, root=repo, name="demo")
    project_id, _, _ = _state(db, "demo")
    conn = open_sqlite(db, row_factory=True)
    cur = conn.execute(
        "INSERT INTO index_run(project_id, head_commit, mode, started_at, ok, stats_json) "
        "VALUES (?, '', 'incremental', datetime('now'), 0, ?)",
        (project_id, json.dumps({"operation": "auto"})),
    )
    run_id = int(cur.lastrowid)
    conn.commit()

    recover_relocations(conn)
    row = conn.execute(
        "SELECT finished_at, ok, stats_json FROM index_run WHERE id = ?", (run_id,)
    ).fetchone()
    assert row["finished_at"] is not None and row["ok"] == 0
    assert "重启" in json.loads(row["stats_json"])["error"]
    conn.close()


def test_execution_in_progress_skips_auto_refresh(data_dir: Path, repo: Path) -> None:
    """有未收束的执行任务时自动索引让路，避免与执行收尾并发发布（请求 0033）。"""
    reset_auto_index_state()
    db = db_path(data_dir)
    index_project(db, root=repo, name="demo")
    project_id, first_head, _ = _state(db, "demo")
    (repo / "pkg" / "core.py").write_text(_core(5), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "v5")
    conn = open_sqlite(db, row_factory=True)
    conn.execute(
        "INSERT INTO execution_task(id, project_id, question, plan_json, status, driver, result_json) "
        "VALUES('exec-busy', ?, '改', '{}', 'review', 'claude-code', '{}')",
        (project_id,),
    )
    conn.commit()
    assert asyncio.run(refresh_stale_projects()) == []
    conn.execute("DELETE FROM execution_task WHERE id='exec-busy'")
    conn.commit()
    conn.close()
    assert asyncio.run(refresh_stale_projects()) == [project_id]
    _, head, _ = _state(db, "demo")
    assert head != first_head


def test_base_commit_ignores_concurrent_failed_run(data_dir: Path, repo: Path) -> None:
    """构建前的基准取自 repo_state，不被并发插入的失败 index_run 干扰（请求 0033）。"""
    db = db_path(data_dir)
    index_project(db, root=repo, name="demo")
    project_id, first_head, _ = _state(db, "demo")
    (repo / "pkg" / "core.py").write_text(_core(9), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "v9")
    conn = open_sqlite(db, row_factory=True)
    conn.execute(
        "INSERT INTO index_run(project_id, head_commit, mode, started_at, finished_at, ok, stats_json) "
        "VALUES (?, '', 'incremental', datetime('now'), datetime('now'), 0, '{}')",
        (project_id,),
    )
    conn.commit()
    conn.close()
    index_project(db, root=repo, name="demo", incremental=True)
    conn = open_sqlite(db, row_factory=True)
    run = conn.execute(
        "SELECT base_commit FROM index_run WHERE project_id=? ORDER BY id DESC LIMIT 1",
        (project_id,),
    ).fetchone()
    conn.close()
    assert run["base_commit"] == first_head
