"""Zcode 驱动器测试：事件解析（真机录制样本 + 构造样本）+ 选择与收尾。

zcode 的 stream-json 包络是 {type, payload, seq}（与 claude 不同）；
2026-12-24 真机录制：tool.updated 的一次工具调用依次出现 scheduled（带 input）、
started（input 为 null）、result/batch（无工具名）几帧——参数只在 scheduled 帧里。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from codeinsight.config import settings
from codeinsight.execution.claude_code import ClaudeCodeDriver
from codeinsight.execution.finalize import finalize
from codeinsight.execution.selection import build_driver
from codeinsight.execution.zcode import ZcodeDriver, parse_stream_line, take_progress


def _line(payload: dict, type_: str) -> str:
    return json.dumps({"type": type_, "payload": payload, "seq": 1, "sessionId": "sess_x"})


# ─── 解析 ─────────────────────────────────────────────────────


def test_parse_tool_updated_started_frame() -> None:
    """旧形态：kind=started + input 挂参数（保留兼容）。"""
    progress, final = parse_stream_line(
        _line(
            {
                "toolCallId": "t1",
                "toolName": "Edit",
                "input": {"file_path": "calc.py"},
                "kind": "started",
            },
            "tool.updated",
        )
    )
    assert progress is not None and final is None
    assert progress.kind == "tool"
    assert progress.tool == "Edit"
    assert progress.file == "calc.py"


def test_parse_scheduled_frame_carries_input() -> None:
    """真机帧（2026-12-24 录制）：参数只在 kind=scheduled 的帧里。"""
    progress, final = parse_stream_line(
        _line(
            {
                "toolCallId": "call_00_x",
                "toolName": "Read",
                "input": {"file_path": "D:/repo/calc.py"},
                "kind": "scheduled",
            },
            "tool.updated",
        )
    )
    assert progress is not None and final is None
    assert progress.tool == "Read"
    assert progress.file == "D:/repo/calc.py"
    assert progress.call_id == "call_00_x"


def test_parse_started_frame_with_null_input_is_tool_only() -> None:
    """真机帧形：started 帧 input=null，只带工具名，不应伪造参数。"""
    progress, final = parse_stream_line(
        _line(
            {"toolCallId": "call_00_x", "toolName": "Read", "input": None, "kind": "started"},
            "tool.updated",
        )
    )
    assert progress is not None and final is None
    assert progress.tool == "Read"
    assert progress.file is None and progress.detail == ""


def test_parse_batch_and_result_frames_without_tool_are_skipped() -> None:
    """result/batch 帧没有 toolName，不能变成名为 'tool' 的进度。"""
    for payload in (
        {"kind": "result", "toolName": None, "input": None},
        {"kind": "batch", "toolName": None, "input": None},
    ):
        progress, final = parse_stream_line(_line(payload, "tool.updated"))
        assert progress is None and final is None


def test_take_progress_dedupes_same_call_id() -> None:
    """scheduled 参数帧与 started 空参帧同一 toolCallId：只放行第一帧。"""
    scheduled, _ = parse_stream_line(
        _line(
            {
                "toolCallId": "c1",
                "toolName": "Bash",
                "input": {"command": "pytest -q"},
                "kind": "scheduled",
            },
            "tool.updated",
        )
    )
    started, _ = parse_stream_line(
        _line(
            {"toolCallId": "c1", "toolName": "Bash", "input": None, "kind": "started"},
            "tool.updated",
        )
    )
    seen: set[str] = set()
    assert scheduled is not None and started is not None
    assert take_progress(seen, scheduled) is True
    assert take_progress(seen, started) is False
    # 没有 call_id 的帧一律放行，不被去重影响。
    anonymous = scheduled.__class__(kind="tool", tool="Read")
    assert take_progress(seen, anonymous) is True
    assert take_progress(seen, anonymous) is True


def test_parse_tool_updated_non_started_is_skipped() -> None:
    """completed/failed 更新不发进度——时间线一行一工具，不刷双行。"""
    progress, final = parse_stream_line(
        _line({"toolName": "Edit", "kind": "completed"}, "tool.updated")
    )
    assert progress is None and final is None


def test_parse_bash_command_detail() -> None:
    progress, _ = parse_stream_line(
        _line(
            {"toolName": "Bash", "input": {"command": "pytest -q"}, "kind": "started"},
            "tool.updated",
        )
    )
    assert progress is not None and "pytest" in progress.detail


def test_parse_turn_completed_is_terminal() -> None:
    progress, final = parse_stream_line(
        _line({"response": "改完了", "toolCallCount": 2}, "turn.completed")
    )
    assert progress is None and final is not None
    assert final["ok"] is True and final["summary"] == "改完了"


def test_parse_flat_result_frame_is_terminal() -> None:
    """zcode 新版还有 claude 风格的平铺 result 帧。"""
    progress, final = parse_stream_line(
        json.dumps({"type": "result", "response": "改好了", "sessionId": "s"})
    )
    assert progress is None and final is not None
    assert final["ok"] is True and final["summary"] == "改好了"


def test_parse_turn_failed_is_terminal_error() -> None:
    _, final = parse_stream_line(_line({"error": "上游 502"}, "turn.failed"))
    assert final is not None
    assert final["ok"] is False and "502" in final["error"]


def test_parse_ignores_noise_frames() -> None:
    """真机录制里的非终点帧（session.*/model.streaming）与坏行全部跳过。"""
    for raw in (
        json.dumps({"type": "session.titleUpdated", "payload": {"title": "x"}, "seq": 1}),
        json.dumps(
            {"type": "model.streaming", "payload": {"kind": "text_delta", "delta": "好"}, "seq": 2}
        ),
        json.dumps({"type": "session.updated", "payload": {"messageCount": 3}, "seq": 3}),
        json.dumps(
            {"type": "tool.updated", "payload": {"toolName": "Read", "kind": "completed"}, "seq": 4}
        ),
        json.dumps({"type": "checkpoint.created", "payload": {}, "seq": 5}),
        "not json",
        "",
        "null",
    ):
        progress, final = parse_stream_line(raw)
        assert progress is None and final is None


def test_parse_model_streaming_never_floods_progress() -> None:
    """文本增量不该变成进度帧——执行卡只显示工具时间线。"""
    progress, _ = parse_stream_line(
        json.dumps(
            {"type": "model.streaming", "payload": {"kind": "text_delta", "delta": "长文本"}}
        )
    )
    assert progress is None


# ─── argv 组装 ────────────────────────────────────────────────


def test_argv_with_node_and_script() -> None:
    driver = ZcodeDriver(command="node", extra_args="D:/zc/ZCode/resources/glm/zcode.cjs")
    argv = driver._argv("修 bug")
    assert argv[:3] == ["node", "D:/zc/ZCode/resources/glm/zcode.cjs", "-p"]
    assert "stream-json" in argv and "yolo" in argv


def test_argv_with_path_shim() -> None:
    driver = ZcodeDriver(command="zcode")
    assert driver._argv("x")[:2] == ["zcode", "-p"]


# ─── 选择逻辑 ─────────────────────────────────────────────────


def test_selection_by_executor_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "executor", "zcode")
    monkeypatch.setattr(settings, "executor_command", "node")
    monkeypatch.setattr(settings, "executor_extra_args", "D:/zc/ZCode/resources/glm/zcode.cjs")
    driver = build_driver()
    assert isinstance(driver, ZcodeDriver)

    monkeypatch.setattr(settings, "executor", "claude-code")
    monkeypatch.setattr(settings, "executor_command", "")
    assert isinstance(build_driver(), ClaudeCodeDriver)

    monkeypatch.setattr(settings, "executor", "unknown-thing")
    assert build_driver() is None

    monkeypatch.setattr(settings, "executor", "off")
    assert build_driver() is None


# ─── 收尾件（claude/zcode 共用） ──────────────────────────────


def test_finalize_collects_changed_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from codeinsight.execution import worktree as wt
    from codeinsight.execution.driver import ExecutionRequest

    data = tmp_path / "data"
    monkeypatch.setattr(settings, "data_dir", data)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("v1\n", encoding="utf-8")
    for args in (
        ("init", "-q"),
        ("config", "user.email", "t@t"),
        ("config", "user.name", "t"),
        ("add", "-A"),
        ("commit", "-qm", "init"),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    task = wt.create_task_worktree(repo, "tf")
    request = ExecutionRequest(
        worktree=task.path,
        repo_root=repo,
        prompt="",
        base_commit=task.base_commit,
    )
    (task.path / "a.py").write_text("v2\n", encoding="utf-8")
    result = finalize(request, ok=True, summary="done", error=None, duration_s=1.0)
    assert result.ok and result.commit_sha
    assert result.changed_files == ("a.py",)
    wt.remove_task_worktree(task)
