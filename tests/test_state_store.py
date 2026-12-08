"""StateStore 持久化与并发控制测试。"""

from __future__ import annotations

import json
import threading

import pytest

from core.models import TaskState
from core.state_store import (
    IllegalTransition,
    StateStore,
    StateStoreError,
    TaskNotFound,
    VersionMismatch,
)


@pytest.fixture
def store(hub_config) -> StateStore:
    return StateStore(hub_config.paths)


def _create(store: StateStore, **overrides):
    kwargs = {
        "repo_id": "demo",
        "title": "示例任务",
        "executor": "dsh",
        "allowed_files": ["app.py"],
        "spec_markdown": "## 1. 改动目标\n改 VALUE",
        "max_attempts": 2,
    }
    kwargs.update(overrides)
    return store.create_task(**kwargs)


def test_create_task_persists_meta_and_spec(store: StateStore, hub_config) -> None:
    task = _create(store)
    assert task.state is TaskState.PENDING_APPROVAL
    assert task.version == 0
    assert task.history and task.history[0]["to"] == "PENDING_APPROVAL"

    meta_path = hub_config.paths.meta_file(task.task_id)
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    assert payload["task_id"] == task.task_id
    assert payload["state"] == "PENDING_APPROVAL"
    assert payload["allowed_files"] == ["app.py"]
    assert hub_config.paths.spec_file(task.task_id).read_text(encoding="utf-8") == task.spec_markdown

    loaded = store.load_task(task.task_id)
    assert loaded == task


def test_transition_bumps_version_and_history(store: StateStore) -> None:
    task = _create(store)
    queued = store.transition_task(
        task.task_id,
        TaskState.QUEUED,
        expected_version=task.version,
        reason="批准",
        approved_at="2026-01-01T00:00:00+00:00",
    )
    assert queued.state is TaskState.QUEUED
    assert queued.version == 1
    assert queued.approved_at is not None
    assert queued.history[-1]["from"] == "PENDING_APPROVAL"
    assert queued.history[-1]["to"] == "QUEUED"
    assert queued.history[-1]["reason"] == "批准"


def test_expected_version_mismatch(store: StateStore) -> None:
    task = _create(store)
    store.transition_task(task.task_id, TaskState.QUEUED, expected_version=0)
    with pytest.raises(VersionMismatch):
        store.transition_task(task.task_id, TaskState.DISPATCHING, expected_version=0)


def test_illegal_transition(store: StateStore) -> None:
    task = _create(store)
    with pytest.raises(IllegalTransition):
        store.transition_task(task.task_id, TaskState.DONE, expected_version=task.version)


def test_unknown_update_field_rejected(store: StateStore) -> None:
    task = _create(store)
    with pytest.raises(StateStoreError):
        store.transition_task(
            task.task_id,
            TaskState.QUEUED,
            expected_version=task.version,
            not_a_field="x",
        )


def test_update_task_keeps_state(store: StateStore) -> None:
    task = _create(store)
    updated = store.update_task(
        task.task_id,
        expected_version=task.version,
        last_feedback="先改这里",
    )
    assert updated.state is TaskState.PENDING_APPROVAL
    assert updated.version == task.version + 1
    assert updated.last_feedback == "先改这里"


def test_load_missing_task(store: StateStore) -> None:
    with pytest.raises(TaskNotFound):
        store.load_task("task-20260101-000000-ffffff")


def test_concurrent_transition_only_one_wins(store: StateStore) -> None:
    task = _create(store)
    queued = store.transition_task(task.task_id, TaskState.QUEUED, expected_version=0)
    expected_version = queued.version

    outcomes: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            store.transition_task(
                task.task_id,
                TaskState.DISPATCHING,
                expected_version=expected_version,
            )
            outcome = "ok"
        except VersionMismatch:
            outcome = "conflict"
        except Exception as exc:  # pragma: no cover - 用于定位异常
            outcome = f"error:{exc}"
        with lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert outcomes.count("ok") == 1
    assert outcomes.count("conflict") == 7
    assert store.load_task(task.task_id).state is TaskState.DISPATCHING


def test_error_cleared_when_leaving_blocked(store: StateStore) -> None:
    """恢复/重排后不能把上一次的熔断原因继续挂在详情里。"""
    task = _create(store)
    queued = store.transition_task(task.task_id, TaskState.QUEUED, expected_version=task.version)
    blocked = store.transition_task(
        queued.task_id,
        TaskState.BLOCKED,
        expected_version=queued.version,
        error="未知 repo_id: 'wechat-ai-pipeline'",
    )
    assert blocked.error == "未知 repo_id: 'wechat-ai-pipeline'"

    revived = store.transition_task(
        blocked.task_id,
        TaskState.QUEUED,
        expected_version=blocked.version,
        reason="人工打回后重新排队",
    )
    assert revived.state is TaskState.QUEUED
    assert revived.error is None


def test_transition_can_still_set_explicit_error(store: StateStore) -> None:
    """显式传入的 error 优先于「离开 BLOCKED 时清空」的默认行为。"""
    task = _create(store)
    queued = store.transition_task(
        task.task_id,
        TaskState.QUEUED,
        expected_version=task.version,
        error="排队时的临时说明",
    )
    assert queued.error == "排队时的临时说明"


def test_list_tasks(store: StateStore) -> None:
    first = _create(store, title="任务一")
    second = _create(store, title="任务二")
    tasks = store.list_tasks()
    assert {task.task_id for task in tasks} == {first.task_id, second.task_id}
