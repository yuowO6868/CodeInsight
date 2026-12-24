"""轻量的后台索引自动更新。

每轮只对每个项目跑一次 `git rev-parse` 比较已索引 commit 与分支当前位置；
只有确实前进了才在后台走增量索引（引擎在无法增量时会自动退回全量）。
正在建索引、正在回答或处于失败退避期的项目跳过，避免打断用户操作或反复失败。
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from codeinsight.api.indexing import _default_concepts_dir, ref_head
from codeinsight.cognitive.changes.incremental import IncrementalPlan, plan_incremental
from codeinsight.cognitive.indexing.indexer import PARSER_VERSION
from codeinsight.cognitive.indexing.staging import build_and_publish_index
from codeinsight.config import settings
from codeinsight.storage.sqlite import db_path, open_sqlite

log = logging.getLogger(__name__)

FAILURE_COOLDOWN_S = 120.0
MAX_COOLDOWN_S = 1800.0
_failures: dict[int, tuple[str, float, int]] = {}


def reset_auto_index_state() -> None:
    """清空进程内失败退避记录（启动与测试使用）。"""
    _failures.clear()


def _db() -> Path:
    return db_path(settings.data_dir)


def _candidates(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        with closing(open_sqlite(path, row_factory=True)) as conn:
            rows = conn.execute(
                "SELECT p.id, p.name, p.root_path, rs.head_commit, rs.head_branch "
                "FROM project p JOIN repo_state rs ON rs.project_id = p.id ORDER BY p.id"
            ).fetchall()
            candidates: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                if not item.get("root_path") or not item.get("head_commit"):
                    continue
                project_id = int(item["id"])
                if conn.execute(
                    "SELECT 1 FROM index_run WHERE project_id = ? AND finished_at IS NULL LIMIT 1",
                    (project_id,),
                ).fetchone():
                    continue
                if conn.execute(
                    "SELECT 1 FROM conversation_turn WHERE project_id = ? AND status = 'running' LIMIT 1",
                    (project_id,),
                ).fetchone():
                    continue
                # 有未收束的执行任务（待批准/执行中/待验收）时让路：
                # 执行收尾会自己走增量索引，两边并发会踩发布校验（请求 0033）。
                if conn.execute(
                    "SELECT 1 FROM execution_task WHERE project_id = ? "
                    "AND status IN ('planned', 'executing', 'review') LIMIT 1",
                    (project_id,),
                ).fetchone():
                    continue
                candidates.append(item)
            return candidates
    except sqlite3.Error:
        return []


def _plan_for(project_id: int, root: Path, ref: str | None) -> IncrementalPlan | None:
    try:
        with closing(open_sqlite(_db(), row_factory=True)) as conn:
            return plan_incremental(conn, project_id, root, ref)
    except Exception:  # noqa: BLE001 —— 无法规划增量时交给引擎按全量处理
        return None


def _reserve_run(project_id: int) -> int | None:
    """占用一次后台运行记录；状态推导据此显示 indexing，避免并发重入。"""
    path = _db()
    try:
        with closing(open_sqlite(path, row_factory=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            running = conn.execute(
                "SELECT 1 FROM index_run WHERE project_id = ? AND finished_at IS NULL LIMIT 1",
                (project_id,),
            ).fetchone()
            if running is not None:
                conn.rollback()
                return None
            started = datetime.now(UTC).isoformat(timespec="seconds")
            cur = conn.execute(
                "INSERT INTO index_run(project_id, head_commit, mode, started_at, ok, stats_json) "
                "VALUES (?, '', 'incremental', ?, 0, ?)",
                (project_id, started, json.dumps({"operation": "auto"})),
            )
            conn.commit()
            return int(cur.lastrowid)
    except sqlite3.Error:
        return None


def _mark_failed(conn: sqlite3.Connection, project_id: int, run_id: int, exc: Exception) -> None:
    payload = json.dumps(
        {
            "operation": "auto",
            "error": "自动更新索引未完成，已保留原索引。",
            "detail": str(exc)[:500],
        },
        ensure_ascii=False,
    )
    conn.execute(
        "UPDATE index_run SET finished_at = datetime('now'), ok = 0, stats_json = ? "
        "WHERE id = ? AND project_id = ?",
        (payload, run_id, project_id),
    )
    conn.commit()


def _advance_unchanged(project_id: int, plan: IncrementalPlan, run_id: int, old_head: str) -> bool:
    """两次 commit 之间只改了不参与索引的文件：只推进版本指针与运行记录。"""
    try:
        with closing(open_sqlite(_db(), row_factory=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT index_epoch FROM repo_state WHERE project_id = ?", (project_id,)
            ).fetchone()
            next_epoch = (int(row[0]) if row else 0) + 1
            conn.execute(
                "UPDATE repo_state SET head_commit = ?, head_branch = ?, indexed_at = datetime('now'), "
                "parser_version = ?, index_epoch = ? WHERE project_id = ?",
                (plan.new_commit, plan.branch, PARSER_VERSION, next_epoch, project_id),
            )
            conn.execute(
                "INSERT OR IGNORE INTO file_snapshot(project_id,commit_sha,path,content_sha256) "
                "SELECT project_id,?,path,content_sha256 FROM file WHERE project_id=?",
                (f"epoch:{next_epoch}", project_id),
            )
            files_total = int(
                conn.execute(
                    "SELECT COUNT(*) FROM file WHERE project_id = ?", (project_id,)
                ).fetchone()[0]
            )
            conn.execute(
                "UPDATE index_run SET base_commit = ?, head_commit = ?, mode = 'incremental', "
                "finished_at = datetime('now'), ok = 1, files_total = ?, symbols_added = 0, "
                "stats_json = ? WHERE id = ? AND project_id = ?",
                (
                    old_head or plan.old_commit,
                    plan.new_commit,
                    files_total,
                    json.dumps({"operation": "auto", "changed_symbols": 0}),
                    run_id,
                    project_id,
                ),
            )
            conn.commit()
            return True
    except Exception as exc:  # noqa: BLE001
        with closing(open_sqlite(_db(), row_factory=True)) as conn:
            _mark_failed(conn, project_id, run_id, exc)
        return False


def _refresh_project(
    project_id: int,
    root_path: str,
    ref: str | None,
    run_id: int,
    old_head: str,
) -> bool:
    with closing(open_sqlite(_db(), row_factory=True)) as conn:
        try:
            stats = build_and_publish_index(
                conn,
                project_id,
                root_path,
                ref,
                max_chunk_lines=settings.max_chunk_lines,
                concepts_dir=_default_concepts_dir(),
                incremental=True,
            )
            mode = "incremental" if stats.get("changed_symbols") is not None else "full"
            extra: dict[str, Any] = {"operation": "auto"}
            for key in ("changed_symbols", "stale_design_decisions"):
                if key in stats:
                    extra[key] = stats[key]
            conn.execute(
                "UPDATE index_run SET base_commit = ?, head_commit = ?, mode = ?, "
                "finished_at = datetime('now'), ok = 1, files_total = ?, symbols_added = ?, "
                "stats_json = ? WHERE id = ? AND project_id = ?",
                (
                    old_head or stats["head_commit"],
                    stats["head_commit"],
                    mode,
                    int(stats["files"]),
                    int(stats.get("changed_symbols", stats["symbols"])),
                    json.dumps(extra, ensure_ascii=False),
                    run_id,
                    project_id,
                ),
            )
            conn.commit()
            return True
        except Exception as exc:  # noqa: BLE001 —— 后台更新失败不能影响服务
            log.warning("auto index refresh failed for project %s: %s", project_id, exc)
            try:
                conn.rollback()
                _mark_failed(conn, project_id, run_id, exc)
            except sqlite3.Error:
                pass
            return False


async def refresh_stale_projects() -> list[int]:
    """扫描并更新所有已前进的 git 项目，返回本次刷新成功的项目 id。"""
    refreshed: list[int] = []
    for project in await asyncio.to_thread(_candidates, _db()):
        project_id = int(project["id"])
        root = Path(str(project["root_path"]))
        if not root.is_dir() or not (root / ".git").exists():
            continue
        ref = project.get("head_branch") or None
        current = await asyncio.to_thread(ref_head, str(root), ref)
        if not current or current == project.get("head_commit"):
            continue

        previous = _failures.get(project_id)
        if previous and previous[0] == current:
            wait = min(MAX_COOLDOWN_S, FAILURE_COOLDOWN_S * 2 ** (previous[2] - 1))
            if time.monotonic() - previous[1] < wait:
                continue

        plan = await asyncio.to_thread(_plan_for, project_id, root, ref)
        run_id = await asyncio.to_thread(_reserve_run, project_id)
        if run_id is None:
            continue
        if plan is not None and not (plan.added or plan.modified or plan.deleted):
            ok = await asyncio.to_thread(
                _advance_unchanged, project_id, plan, run_id, str(project.get("head_commit") or "")
            )
        else:
            ok = await asyncio.to_thread(
                _refresh_project,
                project_id,
                str(project["root_path"]),
                ref,
                run_id,
                str(project.get("head_commit") or ""),
            )
        if ok:
            _failures.pop(project_id, None)
            refreshed.append(project_id)
        else:
            count = (previous[2] if previous and previous[0] == current else 0) + 1
            _failures[project_id] = (current, time.monotonic(), count)
    return refreshed


async def auto_index_loop(interval_s: float | None = None) -> None:
    """生命周期后台循环：启动稍等片刻后按间隔轻量检查。"""
    interval = settings.auto_index_interval_s if interval_s is None else interval_s
    if interval <= 0:
        return
    try:
        await asyncio.sleep(min(3.0, interval))
        while True:
            try:
                await refresh_stale_projects()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("auto index scan failed: %s", exc)
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        return
