"""状态机与任务模型测试。"""

from __future__ import annotations

import pytest

from core.models import Task, TaskState, can_transition
from core.paths import HubPaths


def test_transition_table_covers_main_flow() -> None:
    assert can_transition(TaskState.PENDING_APPROVAL, TaskState.QUEUED)
    assert can_transition(TaskState.QUEUED, TaskState.DISPATCHING)
    assert can_transition(TaskState.DISPATCHING, TaskState.EXECUTING_AUTO)
    assert can_transition(TaskState.DISPATCHING, TaskState.WAITING_HANDOFF)
    assert can_transition(TaskState.EXECUTING_AUTO, TaskState.LOCAL_GATE)
    assert can_transition(TaskState.WAITING_HANDOFF, TaskState.LOCAL_GATE)
    assert can_transition(TaskState.LOCAL_GATE, TaskState.AI_REVIEW)
    assert can_transition(TaskState.AI_REVIEW, TaskState.READY_TO_MERGE)
    assert can_transition(TaskState.READY_TO_MERGE, TaskState.MERGING)
    assert can_transition(TaskState.MERGING, TaskState.DONE)


def test_transition_table_rejects_shortcuts_and_terminals() -> None:
    assert not can_transition(TaskState.PENDING_APPROVAL, TaskState.DISPATCHING)
    assert not can_transition(TaskState.QUEUED, TaskState.DONE)
    assert not can_transition(TaskState.DONE, TaskState.QUEUED)
    assert not can_transition(TaskState.BLOCKED, TaskState.DONE)


def test_blocked_can_be_revived() -> None:
    assert can_transition(TaskState.BLOCKED, TaskState.QUEUED)


def test_task_roundtrip_preserves_extra_fields() -> None:
    task = Task(
        task_id="task-20260101-000000-abcdef",
        repo_id="demo",
        title="示例任务",
        executor="dsh",
        allowed_files=["app.py"],
        spec_markdown="## 1. 目标",
        state=TaskState.READY_TO_MERGE,
        version=3,
        attempt=1,
        extra={"custom": "value"},
    )
    task.history.append({"from": "QUEUED", "to": "DISPATCHING"})
    data = task.to_dict()
    assert data["state"] == "READY_TO_MERGE"
    restored = Task.from_dict(data)
    assert restored.state is TaskState.READY_TO_MERGE
    assert restored.extra == {"custom": "value"}
    assert restored.history == task.history
    assert restored.to_dict() == data


def test_paths_reject_path_traversal(tmp_path) -> None:
    paths = HubPaths(tmp_path)
    for bad in ("../evil", "..", "a/b", "", ".hidden"):
        with pytest.raises(ValueError):
            paths.task_dir(bad)


def test_paths_layout(tmp_path) -> None:
    paths = HubPaths(tmp_path)
    paths.ensure_runtime_dirs()
    assert paths.state_dir.is_dir()
    assert paths.logs_dir.is_dir()
    assert paths.worktrees_dir.is_dir()
    assert paths.task_dir("task-1").parent == paths.state_dir
