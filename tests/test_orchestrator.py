"""编排器与计划器测试：状态机全路径（FakeDriver 注入）+ 真实临时 git 仓。

不真起 claude——driver_from_settings 被 monkeypatch 成 FakeDriver；
增量索引与学习卡走真实引擎（迷你仓，秒级），验证的是编排闭环本身。
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from codeinsight.config import settings
from codeinsight.execution import orchestrator, worktree
from codeinsight.execution.planner import normalize_plan
from codeinsight.storage.sqlite import db_path, ensure_schema, open_sqlite
from fake_driver import FakeDriver


@pytest.fixture
def mini_repo_indexed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """迷你 git 仓 + 已建过一次全量索引的项目行（增量闭环的基准）。"""
    from codeinsight.cognitive.indexing import index_project

    data = tmp_path / "data"
    monkeypatch.setattr(settings, "data_dir", data)
    ensure_schema(db_path(data))

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    for args in (
        ("init", "-q"), ("config", "user.email", "t@t"), ("config", "user.name", "t"),
        ("add", "-A"), ("commit", "-qm", "init"),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    index_project(db_path(data), root=repo, name="mini")  # 全量基准，供后续增量
    conn = open_sqlite(db_path(data), row_factory=True)
    try:
        pid = conn.execute("SELECT id FROM project WHERE name = 'mini'").fetchone()["id"]
    finally:
        conn.close()
    return {"repo": repo, "data": data, "project_id": int(pid)}


def _wait_until(cond, timeout: float = 20.0, interval: float = 0.1) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(interval)
    raise AssertionError("等待条件超时")


def _use_fake_driver(monkeypatch: pytest.MonkeyPatch, driver: FakeDriver) -> None:
    monkeypatch.setattr(orchestrator, "driver_from_settings", lambda: driver)


# ─── 计划归一 ─────────────────────────────────────────────────


def test_normalize_plan_drops_unknown_and_invalid_fields() -> None:
    plan = normalize_plan(
        {
            "intent": "加限流",
            "files": ["backend/api.py", 5, None, " backend/api.py ", ""],
            "approach": "中间件",
            "risks": ["误伤", "", 7],
            "extra": "丢弃",
        },
        "帮我加限流",
    )
    assert plan == {
        "intent": "加限流",
        "files": ["backend/api.py"],
        "approach": "中间件",
        "risks": ["误伤"],
    }


def test_normalize_plan_falls_back_to_minimal() -> None:
    assert normalize_plan({}, "帮我修 X") == {
        "intent": "帮我修 X",
        "files": [],
        "approach": "",
        "risks": [],
    }
    assert normalize_plan("not a dict", "帮我修 X")["files"] == []
    assert normalize_plan({"files": "not a list", "risks": None}, "q")["files"] == []


# ─── 状态机 ───────────────────────────────────────────────────


def test_create_and_public_shape(mini_repo_indexed: dict) -> None:
    row = orchestrator.create_execution(
        mini_repo_indexed["project_id"], "帮我加限流",
        {"intent": "加限流", "files": ["app.py"], "approach": "", "risks": []},
        conversation_id="conv-1",
    )
    assert row["status"] == "planned"
    public = orchestrator.execution_public(row)
    assert public["task_id"] == row["id"]
    assert public["plan"]["files"] == ["app.py"]
    assert public["diff_summary"] is None and public["change_card"] is None


def test_approve_runs_to_review_with_user_repo_untouched(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = FakeDriver(ok=True)
    _use_fake_driver(monkeypatch, driver)
    pid = mini_repo_indexed["project_id"]

    row = orchestrator.create_execution(pid, "改 app", {"intent": "x", "files": [], "approach": "", "risks": []}, None)
    after = orchestrator.transition(pid, row["id"], "approve")
    assert after["status"] == "executing"

    _wait_until(lambda: orchestrator.get_execution(pid, row["id"])["status"] == "review")
    done = orchestrator.get_execution(pid, row["id"])
    public = orchestrator.execution_public(done)
    assert public["summary"] == "改完了"
    assert public["diff_summary"]["files_changed"] == 1
    assert public["progress"][0]["tool"] == "Edit"
    # 用户检出零影响（ADR 0035 核心不变量）
    assert (mini_repo_indexed["repo"] / "app.py").read_text(encoding="utf-8") == "print('v1')\n"
    assert worktree.repo_is_clean(mini_repo_indexed["repo"])


def test_reject_from_planned_cleans_nothing_to_clean(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_fake_driver(monkeypatch, FakeDriver())
    pid = mini_repo_indexed["project_id"]
    row = orchestrator.create_execution(pid, "q", {"intent": "", "files": [], "approach": "", "risks": []}, None)
    after = orchestrator.transition(pid, row["id"], "reject")
    assert after["status"] == "rejected"
    assert not orchestrator._tasks  # 没有后台任务被提交


def test_invalid_transitions_raise(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_fake_driver(monkeypatch, FakeDriver())
    pid = mini_repo_indexed["project_id"]
    row = orchestrator.create_execution(pid, "q", {"intent": "", "files": [], "approach": "", "risks": []}, None)
    with pytest.raises(orchestrator.TransitionError) as exc:
        orchestrator.transition(pid, row["id"], "merge")  # planned 不能直接 merge
    assert exc.value.status_code == 409
    with pytest.raises(orchestrator.TransitionError) as exc404:
        orchestrator.transition(pid, "exec-nope", "approve")
    assert exc404.value.status_code == 404


def test_failed_execution_marks_and_cleans(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_fake_driver(monkeypatch, FakeDriver(ok=False))
    pid = mini_repo_indexed["project_id"]
    row = orchestrator.create_execution(pid, "q", {"intent": "", "files": [], "approach": "", "risks": []}, None)
    orchestrator.transition(pid, row["id"], "approve")
    _wait_until(lambda: orchestrator.get_execution(pid, row["id"])["status"] == "failed")
    done = orchestrator.get_execution(pid, row["id"])
    assert orchestrator.execution_public(done)["error"] == "boom"
    assert done["worktree_path"] is None or not Path(done["worktree_path"]).exists()


def test_merge_flow_produces_change_card(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_fake_driver(monkeypatch, FakeDriver(ok=True))
    pid = mini_repo_indexed["project_id"]
    row = orchestrator.create_execution(pid, "改 app", {"intent": "", "files": [], "approach": "", "risks": []}, None)
    orchestrator.transition(pid, row["id"], "approve")
    _wait_until(lambda: orchestrator.get_execution(pid, row["id"])["status"] == "review")

    merged = orchestrator.transition(pid, row["id"], "merge")
    assert merged["status"] == "merged"
    # 合入即生效；学习卡由后台增量索引生成，等它落库
    assert (mini_repo_indexed["repo"] / "app.py").read_text(encoding="utf-8") == "print('v2 done')\n"
    _wait_until(
        lambda: (orchestrator.execution_public(orchestrator.get_execution(pid, row["id"]))
                 ["change_card"] is not None),
        timeout=60,
    )
    card = orchestrator.execution_public(orchestrator.get_execution(pid, row["id"]))["change_card"]
    assert any("app" in f["citation"]["path"] for f in card["facts"])
    # 收尾：学习卡完成后 worktree 应被清理
    _wait_until(
        lambda: not Path(orchestrator.get_execution(pid, row["id"])["worktree_path"]).exists(),
        timeout=30,
    )


def test_merge_requires_clean_user_repo(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_fake_driver(monkeypatch, FakeDriver(ok=True))
    pid = mini_repo_indexed["project_id"]
    row = orchestrator.create_execution(pid, "q", {"intent": "", "files": [], "approach": "", "risks": []}, None)
    orchestrator.transition(pid, row["id"], "approve")
    _wait_until(lambda: orchestrator.get_execution(pid, row["id"])["status"] == "review")

    # 用户未提交改动：合入必须被拒
    (mini_repo_indexed["repo"] / "draft.txt").write_text("wip", encoding="utf-8")
    with pytest.raises(orchestrator.TransitionError) as exc:
        orchestrator.transition(pid, row["id"], "merge")
    assert exc.value.status_code == 409
    (mini_repo_indexed["repo"] / "draft.txt").unlink()


# ─── 开发任务提醒（不是硬闸门，只附加一句提醒）────────────────


@pytest.mark.parametrize(
    "question",
    [
        "为 TaskBoard 增加任务优先级功能，要求字段默认 medium",
        "帮我修复 TaskBoard 前端删除已完成任务后统计不更新的缺陷",
        "请给 app.py 加一个限流函数",
        "implement priority filter for tasks",
    ],
)
def test_dev_task_hint_matches_modification_requests(question: str) -> None:
    from codeinsight.execution.planner import dev_task_hint

    assert "propose_execution" in dev_task_hint(question)


@pytest.mark.parametrize(
    "question",
    [
        "对话流程是怎么走的？",
        "为什么删除任务后统计不更新？",
        "这个函数的原理是什么",
        "帮我看看这个项目有哪些模块",
        "如何理解这里的状态机",
    ],
)
def test_dev_task_hint_skips_questions(question: str) -> None:
    from codeinsight.execution.planner import dev_task_hint

    assert dev_task_hint(question) == ""


# ─── 回合回写与执行事实（请求 0033）───────────────────────────


def _seed_turn_with_execution(data: Path, project_id: int, task_id: str, cid: str) -> None:
    import json as _json

    conn = open_sqlite(db_path(data), row_factory=True)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO conversation(project_id, id, title) VALUES (?, ?, ?)",
            (project_id, cid, "执行测试"),
        )
        conn.execute(
            "INSERT INTO conversation_turn(project_id, conversation_id, request_id, question,"
            " answer_json, status) VALUES (?, ?, ?, ?, ?, 'completed')",
            (
                project_id,
                cid,
                "req-1",
                "改 app",
                _json.dumps(
                    {
                        "text": "计划已准备好，等待批准。",
                        "execution": {
                            "task_id": task_id,
                            "status": "planned",
                            "plan": {"intent": "x", "files": [], "approach": "", "risks": []},
                            "progress": [],
                            "diff_summary": None,
                            "change_card": None,
                            "summary": "",
                            "error": None,
                        },
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _turn_answer(data: Path, cid: str) -> dict:
    import json as _json

    conn = open_sqlite(db_path(data), row_factory=True)
    try:
        row = conn.execute(
            "SELECT answer_json FROM conversation_turn WHERE conversation_id=? AND request_id='req-1'",
            (cid,),
        ).fetchone()
        return _json.loads(row[0])
    finally:
        conn.close()


def test_execution_state_is_written_back_to_conversation_turn(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """approve/review/merged 每次迁移都把最新状态写回回合快照，刷新后不再停在 planned。"""
    _use_fake_driver(monkeypatch, FakeDriver(ok=True))
    monkeypatch.setattr(settings, "executor_auto_merge", False)
    pid = mini_repo_indexed["project_id"]
    row = orchestrator.create_execution(
        pid,
        "改 app",
        {"intent": "x", "files": ["app.py"], "approach": "", "risks": []},
        conversation_id="conv-exec-sync",
    )
    cid = "conv-exec-sync"
    _seed_turn_with_execution(mini_repo_indexed["data"], pid, row["id"], cid)
    after = orchestrator.transition(pid, row["id"], "approve")
    assert after["status"] == "executing"
    assert _turn_answer(mini_repo_indexed["data"], cid)["execution"]["status"] == "executing"

    _wait_until(lambda: orchestrator.get_execution(pid, row["id"])["status"] == "review")
    assert _turn_answer(mini_repo_indexed["data"], cid)["execution"]["status"] == "review"

    orchestrator.transition(pid, row["id"], "merge")
    assert _turn_answer(mini_repo_indexed["data"], cid)["execution"]["status"] == "merged"
    _wait_until(
        lambda: "change_card" in (orchestrator.get_execution(pid, row["id"])["result_json"] or ""),
        timeout=60,
    )


def test_history_includes_execution_facts(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模型上下文里的执行回合要带最终状态与改动，而不是只看到'等待批准'。"""
    from codeinsight.storage.conversations import PersistentConversationStore

    _use_fake_driver(monkeypatch, FakeDriver(ok=True))
    monkeypatch.setattr(settings, "executor_auto_merge", False)
    pid = mini_repo_indexed["project_id"]
    row = orchestrator.create_execution(
        pid,
        "改 app",
        {"intent": "x", "files": ["app.py"], "approach": "", "risks": []},
        conversation_id="conv-history",
    )
    cid = "conv-history"
    _seed_turn_with_execution(mini_repo_indexed["data"], pid, row["id"], cid)
    orchestrator.transition(pid, row["id"], "approve")
    _wait_until(lambda: orchestrator.get_execution(pid, row["id"])["status"] == "review")
    orchestrator.transition(pid, row["id"], "merge")
    conn = open_sqlite(db_path(mini_repo_indexed["data"]), row_factory=True)
    try:
        history = PersistentConversationStore(conn).history(f"{pid}:{cid}")
    finally:
        conn.close()
    assistant = history[1]["content"]
    assert "[执行任务事实：" in assistant
    assert "merged" in assistant and "已合入当前分支" in assistant


def test_merge_conflict_lists_dirty_paths(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """409 文案要指出到底哪些路径脏了，避免黑箱阻塞（请求 0033）。"""
    _use_fake_driver(monkeypatch, FakeDriver(ok=True))
    monkeypatch.setattr(settings, "executor_auto_merge", False)
    pid = mini_repo_indexed["project_id"]
    row = orchestrator.create_execution(
        pid, "q", {"intent": "", "files": [], "approach": "", "risks": []}, None
    )
    orchestrator.transition(pid, row["id"], "approve")
    _wait_until(lambda: orchestrator.get_execution(pid, row["id"])["status"] == "review")
    (mini_repo_indexed["repo"] / "draft.txt").write_text("wip", encoding="utf-8")
    with pytest.raises(orchestrator.TransitionError) as exc:
        orchestrator.transition(pid, row["id"], "merge")
    assert exc.value.status_code == 409
    assert "draft.txt" in str(exc.value)
    (mini_repo_indexed["repo"] / "draft.txt").unlink()


def test_merge_refreshes_exploration_pointer(
    mini_repo_indexed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """合并后的索引推进后，会话探索脉络指针要追平，否则被判 stale 清空。"""
    import json as _json

    _use_fake_driver(monkeypatch, FakeDriver(ok=True))
    monkeypatch.setattr(settings, "executor_auto_merge", False)
    pid = mini_repo_indexed["project_id"]
    cid = "conv-explore"
    conn = open_sqlite(db_path(mini_repo_indexed["data"]), row_factory=True)
    conn.execute(
        "INSERT OR IGNORE INTO conversation(project_id, id, title, exploration_json) VALUES (?, ?, ?, ?)",
        (
            pid,
            cid,
            "探索",
            _json.dumps(
                {"current_question": "q", "items": [{"text": "t"}], "head_commit": "old", "index_epoch": 1}
            ),
        ),
    )
    conn.commit()
    conn.close()
    row = orchestrator.create_execution(
        pid,
        "改 app",
        {"intent": "x", "files": ["app.py"], "approach": "", "risks": []},
        conversation_id=cid,
    )
    orchestrator.transition(pid, row["id"], "approve")
    _wait_until(lambda: orchestrator.get_execution(pid, row["id"])["status"] == "review")
    orchestrator.transition(pid, row["id"], "merge")
    _wait_until(
        lambda: orchestrator.get_execution(pid, row["id"])["worktree_path"]
        and not Path(orchestrator.get_execution(pid, row["id"])["worktree_path"]).exists(),
        timeout=60,
    )
    conn = open_sqlite(db_path(mini_repo_indexed["data"]), row_factory=True)
    try:
        state = _json.loads(
            conn.execute(
                "SELECT exploration_json FROM conversation WHERE project_id=? AND id=?",
                (pid, cid),
            ).fetchone()[0]
        )
        head = conn.execute(
            "SELECT head_commit, index_epoch FROM repo_state WHERE project_id=?", (pid,)
        ).fetchone()
    finally:
        conn.close()
    assert state["head_commit"] == head[0] and state["index_epoch"] == head[1]
    assert state["items"] == [{"text": "t"}]
