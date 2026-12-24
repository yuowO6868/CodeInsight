"""执行层测试：驱动器解析（录制样本）+ worktree 隔离（真实临时仓）+ prompt。

驱动器不真起 claude——stream-json 的解析用录制的样本人工构造回归；
worktree 助手对真实临时 git 仓操作，验证用户检出零影响的关键不变量。
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from codeinsight.execution import orchestrator, worktree
from codeinsight.execution.claude_code import (
    ClaudeCodeDriver,
    _result_to_outcome,
    parse_stream_line,
)
from codeinsight.execution.prompt import ContextBundle, build_task_prompt

# ─── stream-json 解析 ─────────────────────────────────────────


def test_parse_tool_use_line() -> None:
    line = json.dumps(
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "id": "t1", "name": "Edit",
                             "input": {"file_path": "backend/a.py"}}]
            },
        }
    )
    progress, final = parse_stream_line(line)
    assert progress is not None and final is None
    assert progress.kind == "tool"
    assert progress.tool == "Edit"
    assert progress.file == "backend/a.py"


def test_parse_bash_shows_command_snippet() -> None:
    line = json.dumps(
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q tests/"}}
        ]}}
    )
    progress, _ = parse_stream_line(line)
    assert progress is not None
    assert progress.tool == "Bash"
    assert "pytest" in progress.detail
    assert progress.file is None


def test_parse_result_line() -> None:
    line = json.dumps({"type": "result", "subtype": "success", "result": "改完了"})
    progress, final = parse_stream_line(line)
    assert progress is None
    assert final is not None and final["subtype"] == "success"
    ok, summary, error = _result_to_outcome(final)
    assert (ok, summary, error) == (True, "改完了", None)


def test_parse_error_max_turns() -> None:
    _, final = parse_stream_line(json.dumps({"type": "result", "subtype": "error_max_turns"}))
    ok, _, error = _result_to_outcome(final)
    assert ok is False and "error_max_turns" in (error or "")


def test_parse_garbage_lines_are_skipped() -> None:
    """坏行/未知形状跳过不抛错——进度流断了不能毁掉执行（ADR 0012）。"""
    for junk in ("", "not json", '{"type":"weird"}', "[1,2]", "null"):
        progress, final = parse_stream_line(junk)
        assert progress is None and final is None


# ─── worktree 隔离（真实临时 git 仓） ─────────────────────────


@pytest.fixture
def user_repo(tmp_path: Path) -> Path:
    """模拟用户的真实仓库：一提交 + 干净检出。"""
    repo = tmp_path / "userrepo"
    repo.mkdir()
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    for args in (
        ("init", "-q"),
        ("config", "user.email", "t@t"),
        ("config", "user.name", "t"),
        ("add", "-A"),
        ("commit", "-qm", "init"),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return repo


def _monkey_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """worktree 目录指到临时数据目录，不污染真实 .ci/。"""
    from codeinsight import config

    monkeypatch.setattr(config.settings, "data_dir", tmp_path / "data")


def test_worktree_isolates_user_checkout(
    user_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """核心不变量：worktree 里的提交不改变用户检出（分支、文件内容、干净度）。"""
    _monkey_settings(monkeypatch, tmp_path)
    base = worktree.head_sha(user_repo)
    current_branch = worktree._git(user_repo, "rev-parse", "--abbrev-ref", "HEAD")

    task = worktree.create_task_worktree(user_repo, "t1")
    (task.path / "app.py").write_text("print('v2')\n", encoding="utf-8")
    worktree.ensure_committed(task, "ci-exec: 改 app")

    # 用户侧零影响
    assert (user_repo / "app.py").read_text(encoding="utf-8") == "print('v1')\n"
    assert worktree.repo_is_clean(user_repo)
    assert worktree._git(user_repo, "rev-parse", "--abbrev-ref", "HEAD") == current_branch
    # 任务分支上有提交
    assert worktree._git(user_repo, "rev-parse", task.branch) != base


def test_diff_summary_counts(user_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _monkey_settings(monkeypatch, tmp_path)
    task = worktree.create_task_worktree(user_repo, "t2")
    (task.path / "app.py").write_text("print('v2 extra')\n", encoding="utf-8")
    (task.path / "new.py").write_text("x = 1\n", encoding="utf-8")
    head = worktree.ensure_committed(task, "two files")
    summary = worktree.diff_summary(task, head)
    assert summary["files_changed"] == 2
    assert summary["insertions"] >= 1
    statuses = {f["path"]: f["status"] for f in summary["files"]}
    assert statuses["new.py"] == "added"
    assert statuses["app.py"] == "modified"


def test_remove_worktree_restores_repo(
    user_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """拒绝/放弃路径：目录删干净、任务分支消失、worktree 列表不留残迹。"""
    _monkey_settings(monkeypatch, tmp_path)
    task = worktree.create_task_worktree(user_repo, "t3")
    worktree.remove_task_worktree(task)
    assert not task.path.exists()
    listing = worktree._git(user_repo, "worktree", "list")
    assert str(task.path) not in listing


def test_merge_requires_clean_repo_and_uses_no_ff(
    user_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _monkey_settings(monkeypatch, tmp_path)
    task = worktree.create_task_worktree(user_repo, "t4")
    (task.path / "app.py").write_text("print('v3')\n", encoding="utf-8")
    worktree.ensure_committed(task, "change")
    merged = worktree.merge_into_current(task, "merge: t4")
    assert (user_repo / "app.py").read_text(encoding="utf-8") == "print('v3')\n"
    assert merged != worktree.head_sha(task.path)


# ─── prompt 组装 ──────────────────────────────────────────────


def test_build_task_prompt_contains_plan_and_boundaries() -> None:
    bundle = ContextBundle(
        requirement="给 API 加限流",
        plan_json={"intent": "加限流", "files": ["backend/api.py"], "approach": "中间件",
                   "risks": ["误伤内部调用"]},
        symbols_block="backend/api.py:42 stream_chat",
        conventions="注释用中文",
    )
    prompt = build_task_prompt(bundle, commit_message="ci-exec: 限流")
    assert "给 API 加限流" in prompt
    assert "backend/api.py" in prompt
    assert "已经用户批准" in prompt
    assert "不要 push" in prompt
    assert "git add -A" in prompt
    # 边界指令放末尾（长上下文首尾权重高）
    assert prompt.rstrip().endswith("改了什么、为什么这样改、还有什么没做。")


def test_driver_from_settings_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from codeinsight.config import settings
    from codeinsight.execution.selection import build_driver as driver_from_settings

    monkeypatch.setattr(settings, "executor", "off")
    assert driver_from_settings() is None
    monkeypatch.setattr(settings, "executor", "claude-code")
    driver = driver_from_settings()
    assert isinstance(driver, ClaudeCodeDriver)


# ─── 计划内自动合入 ───────────────────────────────────────────


@pytest.fixture
def execution_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """迷你已索引 git 仓 + 隔离数据目录，供自动合入流程走真实 git 闭环。"""
    from codeinsight.cognitive.indexing import index_project
    from codeinsight.config import settings
    from codeinsight.storage.sqlite import db_path, ensure_schema, open_sqlite

    data = tmp_path / "data"
    monkeypatch.setattr(settings, "data_dir", data)
    monkeypatch.setattr(settings, "executor_auto_merge", True)
    ensure_schema(db_path(data))

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    for args in (
        ("init", "-q"),
        ("config", "user.email", "t@t"),
        ("config", "user.name", "t"),
        ("add", "-A"),
        ("commit", "-qm", "init"),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    index_project(db_path(data), root=repo, name="mini")
    conn = open_sqlite(db_path(data), row_factory=True)
    try:
        pid = int(conn.execute("SELECT id FROM project WHERE name = 'mini'").fetchone()["id"])
    finally:
        conn.close()
    return {"repo": repo, "project_id": pid}


def _wait_until(cond, timeout: float = 20.0, interval: float = 0.1) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(interval)
    raise AssertionError("等待条件超时")


def _approve_execution(
    env: dict, plan_files: list[str], monkeypatch: pytest.MonkeyPatch
) -> tuple[int, str]:
    from fake_driver import FakeDriver

    monkeypatch.setattr(orchestrator, "driver_from_settings", lambda: FakeDriver(ok=True))
    pid = env["project_id"]
    row = orchestrator.create_execution(
        pid, "改 app", {"intent": "x", "files": plan_files, "approach": "", "risks": []}, None
    )
    orchestrator.transition(pid, row["id"], "approve")
    return pid, row["id"]


def _note(pid: int, tid: str) -> str:
    public = orchestrator.execution_public(orchestrator.get_execution(pid, tid))
    return public.get("auto_merge_note") or ""


def test_normalize_plan_path_handles_prefix_separator_and_case() -> None:
    assert orchestrator.normalize_plan_path("./src\\A.py") == "src/a.py"
    assert orchestrator.normalize_plan_path(".\\app.py") == "app.py"
    assert orchestrator.normalize_plan_path(" APP.PY ") == "app.py"


def test_auto_merge_within_plan_files(
    execution_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, tid = _approve_execution(execution_env, ["./app.py"], monkeypatch)
    _wait_until(lambda: orchestrator.get_execution(pid, tid)["status"] == "merged")
    done = orchestrator.get_execution(pid, tid)
    assert orchestrator.execution_public(done)["auto_merge_note"] is None
    assert (execution_env["repo"] / "app.py").read_text(encoding="utf-8") == "print('v2 done')\n"
    # 等后台学习卡收尾清理完，避免测试结束后残留后台任务
    _wait_until(
        lambda: not Path(orchestrator.get_execution(pid, tid)["worktree_path"]).exists(),
        timeout=60,
    )


def test_auto_merge_skips_when_changes_outside_plan(
    execution_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, tid = _approve_execution(execution_env, ["other.py"], monkeypatch)
    _wait_until(lambda: bool(_note(pid, tid)))
    done = orchestrator.get_execution(pid, tid)
    assert done["status"] == "review"
    note = _note(pid, tid)
    assert "超出" in note and "app.py" in note
    assert (execution_env["repo"] / "app.py").read_text(encoding="utf-8") == "print('v1')\n"


def test_auto_merge_falls_back_to_review_when_workspace_dirty(
    execution_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    (execution_env["repo"] / "draft.txt").write_text("wip\n", encoding="utf-8")
    pid, tid = _approve_execution(execution_env, ["app.py"], monkeypatch)
    _wait_until(lambda: bool(_note(pid, tid)))
    done = orchestrator.get_execution(pid, tid)
    assert done["status"] == "review"
    note = _note(pid, tid)
    assert "自动合入失败" in note and "未提交" in note
    assert (execution_env["repo"] / "app.py").read_text(encoding="utf-8") == "print('v1')\n"


def test_auto_merge_disabled_keeps_manual_review_flow(
    execution_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from codeinsight.config import settings

    monkeypatch.setattr(settings, "executor_auto_merge", False)
    pid, tid = _approve_execution(execution_env, ["app.py"], monkeypatch)
    _wait_until(lambda: orchestrator.get_execution(pid, tid)["status"] == "review")
    done = orchestrator.get_execution(pid, tid)
    assert done["status"] == "review"
    assert _note(pid, tid) == ""
    assert (execution_env["repo"] / "app.py").read_text(encoding="utf-8") == "print('v1')\n"

    merged = orchestrator.transition(pid, tid, "merge")
    assert merged["status"] == "merged"
    assert (execution_env["repo"] / "app.py").read_text(encoding="utf-8") == "print('v2 done')\n"
    _wait_until(
        lambda: not Path(orchestrator.get_execution(pid, tid)["worktree_path"]).exists(),
        timeout=60,
    )


# ─── 权限与诊断（请求 0033）───────────────────────────────────


def test_claude_driver_argv_allows_commands_but_blocks_push() -> None:
    """无头执行必须能跑测试与提交：bypassPermissions + 禁用 push。"""
    driver = ClaudeCodeDriver(command="claude")
    argv = driver._argv("修 bug")
    assert argv[:2] == ["claude", "-p"]
    assert "bypassPermissions" in argv and "acceptEdits" not in argv
    assert "--disallowedTools" in argv
    assert "Bash(git push:*)" in argv


def test_dirty_paths_lists_tracked_and_untracked_entries(user_repo: Path) -> None:
    assert worktree.dirty_paths(user_repo) == []
    (user_repo / "draft.txt").write_text("wip\n", encoding="utf-8")
    (user_repo / "app.py").write_text("print('changed')\n", encoding="utf-8")
    entries = worktree.dirty_paths(user_repo)
    joined = " ".join(entries)
    assert "draft.txt" in joined and "app.py" in joined
    assert worktree.repo_is_clean(user_repo) is False
