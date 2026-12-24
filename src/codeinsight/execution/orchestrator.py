"""编排器：执行任务的状态机与后台执行（请求 0018 / ADR 0035）。

```
planned ──approve──▶ executing ──(完成)──▶ review ──merge──▶ merged（学习卡后台生成）
   │                    │                     │
 reject                abort                  abort
   ▼                    ▼                     ▼
rejected             aborted                aborted（均删隔离 worktree，仓库回原样）
                     （失败/超时）▶ failed
```

自动合入（`CI_EXECUTOR_AUTO_MERGE`，默认开）：执行完成进入 review 后，
若实际改动文件都在批准计划 `plan.files` 范围内，直接走与手动 merge 相同的
干净检查与 `--no-ff` 合入路径进入 merged；`plan.files` 为空、改动越界、
工作区不干净或合入失败时停留在 review，并把原因写入
`result_json.auto_merge_note`（不标 failed）。

线程模型：一个常驻后台线程跑专属 asyncio 事件环，执行任务以协程提交
（`run_coroutine_threadsafe`）；HTTP 线程只做同步的 DB 迁移与提交。
每个协程自己开 SQLite 连接——连接不跨线程共享。
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import threading
from concurrent.futures import Future
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from codeinsight.config import settings
from codeinsight.execution import worktree
from codeinsight.execution.driver import ExecutionProgress, ExecutionRequest
from codeinsight.execution.selection import build_driver as driver_from_settings
from codeinsight.storage.sqlite import db_path, open_sqlite

PLANNED = "planned"
EXECUTING = "executing"
REVIEW = "review"
MERGED = "merged"
REJECTED = "rejected"
ABORTED = "aborted"
FAILED = "failed"

# (当前状态, 动作) → 目标状态。不在表里的迁移一律 409。
TRANSITIONS: dict[tuple[str, str], str] = {
    (PLANNED, "approve"): EXECUTING,
    (PLANNED, "reject"): REJECTED,
    (EXECUTING, "abort"): ABORTED,
    (REVIEW, "abort"): ABORTED,
    (REVIEW, "merge"): MERGED,
}

_PROGRESS_CAP = 200


class TransitionError(Exception):
    """非法状态迁移或任务不存在。API 层转 409/404。"""

    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


# ─── 后台事件环 ───────────────────────────────────────────────

_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()
_tasks: dict[str, asyncio.Task[None]] = {}


def _ensure_loop() -> asyncio.AbstractEventLoop:
    global _loop
    with _loop_lock:
        if _loop is not None and not _loop.is_closed():
            return _loop

        ready = threading.Event()

        def _run() -> None:
            global _loop
            _loop = asyncio.new_event_loop()
            asyncio.set_event_loop(_loop)
            ready.set()
            _loop.run_forever()

        threading.Thread(target=_run, name="ci-exec", daemon=True).start()
        ready.wait(timeout=10)
        assert _loop is not None
        return _loop


def _submit(task_id: str, coro: Any) -> Future[None]:
    loop = _ensure_loop()

    async def _wrapped() -> None:
        # 注册**环内**的 Task：跨线程取消必须 cancel 环内对象。
        running = asyncio.current_task()
        if running is not None:
            _tasks[task_id] = running
        try:
            await coro
        finally:
            _tasks.pop(task_id, None)

    return asyncio.run_coroutine_threadsafe(_wrapped(), loop)


# ─── DB 助手 ──────────────────────────────────────────────────


def _open() -> sqlite3.Connection:
    conn = open_sqlite(db_path(settings.data_dir), row_factory=True)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _load(conn: sqlite3.Connection, project_id: int, task_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM execution_task WHERE id = ? AND project_id = ?", (task_id, project_id)
    ).fetchone()
    if row is None:
        raise TransitionError(f"执行任务不存在：{task_id}", status_code=404)
    return dict(row)


def _patch(conn: sqlite3.Connection, task_id: str, **fields: Any) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE execution_task SET {sets} WHERE id = ?", (*fields.values(), task_id))
    conn.commit()
    _sync_turn(conn, task_id)


def _sync_turn(conn: sqlite3.Connection, task_id: str) -> None:
    """把执行任务最新公开状态写回对应会话回合，刷新/重启后历史不再停在 planned。"""
    row = conn.execute("SELECT * FROM execution_task WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return
    task = dict(row)
    cid = task.get("conversation_id")
    if not cid:
        return
    payload = json.dumps(execution_public(task), ensure_ascii=False)
    conn.execute(
        "UPDATE conversation_turn SET answer_json=json_set(answer_json,'$.execution',json(?)) "
        "WHERE project_id=? AND conversation_id=? "
        "AND json_extract(answer_json,'$.execution.task_id')=?",
        (payload, task["project_id"], cid, task_id),
    )
    conn.commit()


def _result_json(row: dict[str, Any]) -> dict[str, Any]:
    return json.loads(row.get("result_json") or "{}")


# ─── 对外接口 ─────────────────────────────────────────────────


def new_task_id() -> str:
    return f"exec-{secrets.token_hex(4)}"


def create_execution(
    project_id: int, question: str, plan: dict[str, Any], conversation_id: str | None
) -> dict[str, Any]:
    task_id = new_task_id()
    conn = _open()
    try:
        conn.execute(
            "INSERT INTO execution_task (id, project_id, conversation_id, question, plan_json,"
            " status, driver, result_json) VALUES (?, ?, ?, ?, ?, 'planned', ?, '{}')",
            (
                task_id,
                project_id,
                conversation_id,
                question,
                json.dumps(plan, ensure_ascii=False),
                settings.executor if settings.executor != "off" else "claude-code",
            ),
        )
        conn.commit()
        return _load(conn, project_id, task_id)
    finally:
        conn.close()


def get_execution(project_id: int, task_id: str) -> dict[str, Any]:
    conn = _open()
    try:
        return _load(conn, project_id, task_id)
    finally:
        conn.close()


def recover_executions(conn: sqlite3.Connection) -> None:
    """仅启动时收束失去跟踪的任务；不重跑或清理分支和工作树。"""
    rows = conn.execute(
        "SELECT id,result_json FROM execution_task WHERE status='executing'"
    ).fetchall()
    for task_id, encoded in rows:
        if task_id in _tasks:
            continue
        result = json.loads(encoded or "{}")
        result["error"] = "服务重启，执行跟踪已中断；分支和工作树已保留，请检查后处理。"
        conn.execute(
            "UPDATE execution_task SET status='failed',result_json=?,finished_at=? WHERE id=? AND status='executing'",
            (json.dumps(result, ensure_ascii=False), sql_now(), task_id),
        )
    conn.commit()


def execution_public(row: dict[str, Any]) -> dict[str, Any]:
    """契约 §16.2 的 execution 元数据形状。"""
    result = _result_json(row)
    return {
        "task_id": row["id"],
        "status": row["status"],
        "plan": json.loads(row["plan_json"]),
        "progress": result.get("progress", []),
        "diff_summary": result.get("diff_summary"),
        "change_card": result.get("change_card"),
        "summary": result.get("summary", ""),
        "auto_merge_note": result.get("auto_merge_note"),
        "error": result.get("error") or result.get("change_card_error"),
    }


def transition(project_id: int, task_id: str, action: str) -> dict[str, Any]:
    """执行 approve/reject/abort/merge；返回迁移后的任务行。"""
    if action not in {"approve", "reject", "abort", "merge"}:
        raise TransitionError(f"未知动作：{action}", status_code=400)

    conn = _open()
    try:
        row = _load(conn, project_id, task_id)
        target = TRANSITIONS.get((row["status"], action))
        if target is None:
            raise TransitionError(f"任务处于 {row['status']}，不允许 {action}", status_code=409)

        if action == "approve":
            _patch(conn, task_id, status=EXECUTING)
            _submit(task_id, _execute_and_review(task_id))
        elif action in ("reject", "abort"):
            if action == "abort":
                _cancel_running(task_id)
            _cleanup_worktree_safely(row)
            _patch(
                conn,
                task_id,
                status=target,
                finished_at=sql_now(),
            )
        elif action == "merge":
            _do_merge(conn, row, target)
    finally:
        conn.close()
    return get_execution(project_id, task_id)


def sql_now() -> str:
    """与 sqlite datetime('now') 同口径的 UTC 时间串。"""
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _cancel_running(task_id: str) -> None:
    """从 HTTP 线程取消后台环里的协程（handle 是环内 Task）。"""
    task = _tasks.get(task_id)
    loop = _loop
    if task is None or loop is None:
        return
    loop.call_soon_threadsafe(task.cancel)


def _cleanup_worktree_safely(row: dict[str, Any]) -> None:
    if not row.get("worktree_path") or not row.get("branch"):
        return
    try:
        worktree.remove_task_worktree(
            worktree.TaskWorktree(
                path=Path(row["worktree_path"]),
                branch=row["branch"],
                base_commit=row.get("commit_before") or "HEAD",
                repo_root=_repo_root(row),
            )
        )
    except Exception:
        # 清理失败不挡状态迁移；目录残留可人工删（worktree_path 已留痕）。
        pass


def _repo_root(row: dict[str, Any]) -> Path:
    conn = _open()
    try:
        proj = conn.execute(
            "SELECT root_path FROM project WHERE id = ?", (row["project_id"],)
        ).fetchone()
    finally:
        conn.close()
    if proj is None or not proj["root_path"]:
        raise TransitionError("项目缺少 root_path，无法操作 worktree", status_code=409)
    return Path(proj["root_path"])


# ─── 后台协程 ─────────────────────────────────────────────────


async def _execute_and_review(task_id: str) -> None:
    """approved 之后的主流程：建 worktree → 执行 → review/failed。"""
    conn = _open()
    try:
        row = _load_by_id(conn, task_id)
    finally:
        conn.close()

    repo_root = _repo_root_of(row["project_id"])
    driver = driver_from_settings()
    if driver is None:
        _mark(task_id, FAILED, error="执行器已关闭（CI_EXECUTOR=off）")
        return

    progress: list[dict[str, Any]] = []

    def emit(p: ExecutionProgress) -> None:
        entry = {"kind": p.kind, "tool": p.tool, "file": p.file, "detail": p.detail}
        if len(progress) < _PROGRESS_CAP:
            progress.append(entry)
            _merge_result(task_id, progress=progress)

    try:
        task = worktree.create_task_worktree(repo_root, task_id)
        _patch_by_id(
            task_id,
            branch=task.branch,
            worktree_path=str(task.path),
            commit_before=task.base_commit,
        )
        request = ExecutionRequest(
            worktree=task.path,
            repo_root=repo_root,
            prompt=_task_prompt(row),
            base_commit=task.base_commit,
            timeout_s=settings.executor_timeout_s,
            commit_message=f"ci-exec: {row['question'][:60]}",
        )
        result = await driver.execute(request, emit)
    except asyncio.CancelledError:
        _cleanup_row_worktree(task_id)
        _mark(task_id, ABORTED, error="用户中止")
        return
    except Exception as exc:
        _cleanup_row_worktree(task_id)
        _mark(task_id, FAILED, error=f"{type(exc).__name__}: {exc}")
        return

    if result.ok:
        try:
            summary_diff = worktree.diff_summary(
                _task_worktree_of(row, task_id), result.commit_sha or ""
            )
        except Exception as exc:  # noqa: BLE001 —— 收尾失败也要把任务移出 executing
            _cleanup_row_worktree(task_id)
            _mark(
                task_id,
                FAILED,
                summary=result.summary,
                error=f"生成变更摘要失败：{type(exc).__name__}: {exc}",
            )
            return
        _mark(
            task_id,
            REVIEW,
            summary=result.summary,
            commit_after=result.commit_sha,
            changed_files=list(result.changed_files),
            diff_summary=summary_diff,
        )
        if settings.executor_auto_merge:
            _auto_merge_after_review(task_id)
    else:
        _cleanup_row_worktree(task_id)
        _mark(task_id, FAILED, summary=result.summary, error=result.error)


def normalize_plan_path(path: str) -> str:
    """计划文件与 git diff 相对路径的归一化：去 ./ 前缀、统一分隔符、忽略大小写。"""
    normalized = path.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.casefold()


def _auto_merge_blocker(plan: dict[str, Any], changed_files: Any) -> str | None:
    """返回停留 review 的原因；返回 None 表示实际改动全在批准计划范围内可自动合入。"""
    raw_planned = plan.get("files") if isinstance(plan, dict) else None
    planned = {
        normalize_plan_path(p) for p in (raw_planned or []) if isinstance(p, str) and p.strip()
    }
    changed_map = {
        normalize_plan_path(p): p for p in (changed_files or []) if isinstance(p, str) and p.strip()
    }
    if not planned:
        return "批准的计划未列出改动文件（plan.files 为空），停在 review 等待人工确认"
    if not changed_map:
        return "执行结果未报告改动文件，停在 review 等待人工确认"
    outside = sorted(set(changed_map) - planned)
    if outside:
        preview = "、".join(changed_map[path] for path in outside[:5])
        suffix = f" 等 {len(outside)} 个" if len(outside) > 5 else ""
        return f"实际改动超出批准的计划文件范围：{preview}{suffix}，停在 review 等待人工确认"
    return None


def _auto_merge_after_review(task_id: str) -> None:
    """review 后尝试自动合入；越界或合入失败时降级留在 review 并写原因。"""
    conn = _open()
    try:
        row = _load_by_id(conn, task_id)
        result = _result_json(row)
        plan = json.loads(row["plan_json"])
        reason = _auto_merge_blocker(plan, result.get("changed_files"))
        if reason is None:
            try:
                _do_merge(conn, row, MERGED)
            except Exception as exc:  # noqa: BLE001 —— 合入异常降级回 review，不标 failed
                reason = f"自动合入失败：{exc}"
        if reason is not None:
            result = _result_json(_load_by_id(conn, task_id))
            result["auto_merge_note"] = reason
            _patch(conn, task_id, result_json=json.dumps(result, ensure_ascii=False))
    finally:
        conn.close()


def _do_merge(conn: sqlite3.Connection, row: dict[str, Any], target: str) -> None:
    """merge 动作的同步部分：干净检查 → 合入 → 交后台生成学习卡。"""
    repo_root = _repo_root(row)
    try:
        dirty = worktree.dirty_paths(repo_root)
        if dirty:
            preview = "、".join(dirty[:5])
            suffix = f" 等 {len(dirty)} 项" if len(dirty) > 5 else ""
            raise TransitionError(
                f"用户工作区有未提交改动（{preview}{suffix}），请先处理（你的改动永远优先）",
                status_code=409,
            )
        task = worktree.TaskWorktree(
            path=Path(row["worktree_path"]),
            branch=row["branch"],
            base_commit=row["commit_before"] or "HEAD",
            repo_root=repo_root,
        )
        merged_sha = worktree.merge_into_current(task, f"merge {row['id']}: {row['question'][:50]}")
    except worktree.WorktreeError as exc:
        raise TransitionError(f"合入失败：{exc}", status_code=409) from exc
    _patch(conn, row["id"], status=target, commit_after=merged_sha, finished_at=sql_now())
    # 学习卡与清理在后台：增量索引以秒计，不该占住 HTTP 请求。
    _submit(row["id"], _finalize_learning(row["id"]))


async def _finalize_learning(task_id: str) -> None:
    """merged 之后的闭环：增量索引 → 变更学习卡 → 清理 worktree。

    走与后台自动索引相同的"预留 index_run 行"路径：先占位再构建，
    `auto_index` 见到未完成的行会跳过本项目，避免两边并发发布互相踩
    身份校验失败、把 base_commit 记成 NULL（请求 0033）。
    """
    import asyncio

    from codeinsight.api.indexing import _default_concepts_dir
    from codeinsight.cognitive.changes.service import build_changes
    from codeinsight.cognitive.indexing.staging import build_and_publish_index

    conn = _open()
    try:
        row = _load_by_id(conn, task_id)
        proj = conn.execute(
            "SELECT name, root_path FROM project WHERE id = ?", (row["project_id"],)
        ).fetchone()
    finally:
        conn.close()
    if proj is None:
        return

    project_id = int(row["project_id"])
    root = Path(proj["root_path"])
    # 自动索引可能在合入前就开始了：预留失败时短暂等待它结束（有界）。
    run_id: int | None = None
    old_head = ""
    for _ in range(60):
        conn = _open()
        try:
            conn.execute("BEGIN IMMEDIATE")
            running = conn.execute(
                "SELECT 1 FROM index_run WHERE project_id = ? AND finished_at IS NULL LIMIT 1",
                (project_id,),
            ).fetchone()
            if running is not None:
                conn.rollback()
                run_id = None
            else:
                state = conn.execute(
                    "SELECT head_commit FROM repo_state WHERE project_id = ?", (project_id,)
                ).fetchone()
                old_head = str(state[0]) if state and state[0] else ""
                cur = conn.execute(
                    "INSERT INTO index_run(project_id, head_commit, mode, started_at, ok, stats_json) "
                    "VALUES (?, '', 'incremental', ?, 0, ?)",
                    (
                        project_id,
                        sql_now().replace(" ", "T"),
                        json.dumps({"operation": "execution_learning"}),
                    ),
                )
                run_id = int(cur.lastrowid)
                conn.commit()
        except Exception:  # noqa: BLE001 —— 数据库忙时下一轮重试
            run_id = None
        finally:
            conn.close()
        if run_id is not None:
            break
        await asyncio.sleep(0.5)

    if run_id is None:
        _merge_result(task_id, change_card_error="增量索引失败：索引正被其他任务占用，稍后重试")
        _cleanup_row_worktree(task_id)
        return

    try:
        conn = _open()
        try:
            stats = build_and_publish_index(
                conn,
                project_id,
                root,
                None,
                max_chunk_lines=settings.max_chunk_lines,
                concepts_dir=_default_concepts_dir(),
                incremental=True,
            )
            mode = "incremental" if stats.get("changed_symbols") is not None else "full"
            extra: dict[str, Any] = {"operation": "execution_learning"}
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
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 —— 索引失败降级，不影响 merge 结果本身
        conn = _open()
        try:
            conn.execute(
                "UPDATE index_run SET finished_at = datetime('now'), ok = 0, stats_json = ? "
                "WHERE id = ? AND project_id = ?",
                (
                    json.dumps(
                        {"operation": "execution_learning", "error": str(exc)[:500]},
                        ensure_ascii=False,
                    ),
                    run_id,
                    project_id,
                ),
            )
            conn.commit()
        except Exception:  # noqa: BLE001 —— 记录失败也要继续降级
            pass
        finally:
            conn.close()
        _merge_result(task_id, change_card_error=f"增量索引失败：{exc}")
        _cleanup_row_worktree(task_id)
        return

    conn = _open()
    try:
        changes = build_changes(conn, project_id)
        _refresh_exploration(conn, project_id, row.get("conversation_id"))
    finally:
        conn.close()
    _merge_result(task_id, change_card=_change_card(changes))
    _cleanup_row_worktree(task_id)


def _refresh_exploration(
    conn: sqlite3.Connection, project_id: int, conversation_id: str | None
) -> None:
    """合并后的索引已推进到新 commit：把会话探索脉络的版本指针追平，避免被判 stale 清空。"""
    if not conversation_id:
        return
    state = conn.execute(
        "SELECT head_commit, index_epoch FROM repo_state WHERE project_id = ?", (project_id,)
    ).fetchone()
    if state is None:
        return
    row = conn.execute(
        "SELECT exploration_json FROM conversation WHERE project_id = ? AND id = ?",
        (project_id, conversation_id),
    ).fetchone()
    if row is None or not row[0]:
        return
    try:
        payload = json.loads(row[0])
    except json.JSONDecodeError:
        return
    if not isinstance(payload, dict) or payload.get("index_epoch") is None:
        return
    payload["head_commit"] = state[0]
    payload["index_epoch"] = state[1]
    conn.execute(
        "UPDATE conversation SET exploration_json = ? WHERE project_id = ? AND id = ?",
        (json.dumps(payload, ensure_ascii=False), project_id, conversation_id),
    )
    conn.commit()


def _change_card(changes: dict[str, Any]) -> dict[str, Any]:
    """/changes 的数据 → 契约 §16.3 的 change_card（全部来自索引事实）。"""
    facts = [
        {
            "text": f"{s['qualname']}：{s['change']}",
            "citation": {
                "path": s["path"],
                "lineno": s["lineno"],
                "end_lineno": s["lineno"],
                "qualname": s["qualname"],
                "snippet": "",
                "target": s.get("target"),
            },
        }
        for s in changes.get("changed_symbols", [])
    ]
    impacted = changes.get("impacted", {})
    return {
        "facts": facts,
        "impacted": {
            "modules": impacted.get("modules", []),
            "symbols": impacted.get("symbols", []),
        },
        "concept_ids": impacted.get("concept_ids", []),
    }


# ─── 行级小助手 ───────────────────────────────────────────────


def _load_by_id(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM execution_task WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise TransitionError(f"执行任务不存在：{task_id}", status_code=404)
    return dict(row)


def _patch_by_id(task_id: str, **fields: Any) -> None:
    conn = _open()
    try:
        _patch(conn, task_id, **fields)
    finally:
        conn.close()


def _merge_result(task_id: str, **fields: Any) -> None:
    """往 result_json 里合并字段（进度/摘要/diff/学习卡共用）。"""
    conn = _open()
    try:
        row = _load_by_id(conn, task_id)
        result = _result_json(row)
        result.update(fields)
        _patch(conn, task_id, result_json=json.dumps(result, ensure_ascii=False))
    finally:
        conn.close()


def _mark(task_id: str, status: str, **result_fields: Any) -> None:
    conn = _open()
    try:
        row = _load_by_id(conn, task_id)
        result = _result_json(row)
        result.update(result_fields)
        _patch(
            conn,
            task_id,
            status=status,
            result_json=json.dumps(result, ensure_ascii=False),
            finished_at=sql_now(),
        )
    finally:
        conn.close()


def _cleanup_row_worktree(task_id: str) -> None:
    conn = _open()
    try:
        row = _load_by_id(conn, task_id)
    finally:
        conn.close()
    _cleanup_worktree_safely(row)


def _task_prompt(row: dict[str, Any]) -> str:
    from codeinsight.execution.prompt import ContextBundle, build_task_prompt

    bundle = ContextBundle(
        requirement=row["question"],
        plan_json=json.loads(row["plan_json"]),
    )
    return build_task_prompt(bundle, commit_message=f"ci-exec: {row['question'][:60]}")


def _task_worktree_of(row: dict[str, Any], task_id: str) -> worktree.TaskWorktree:
    fresh = get_execution(row["project_id"], task_id)
    return worktree.TaskWorktree(
        path=Path(fresh["worktree_path"]),
        branch=fresh["branch"],
        base_commit=fresh["commit_before"] or "HEAD",
        repo_root=_repo_root_of(row["project_id"]),
    )


def _repo_root_of(project_id: int) -> Path:
    conn = _open()
    try:
        proj = conn.execute("SELECT root_path FROM project WHERE id = ?", (project_id,)).fetchone()
    finally:
        conn.close()
    if proj is None or not proj["root_path"]:
        raise TransitionError("项目缺少 root_path", status_code=409)
    return Path(proj["root_path"])
