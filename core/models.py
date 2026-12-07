"""任务状态机与任务数据模型。"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

EXECUTORS = ("dsh", "antigravity", "workbuddy")


class TaskState(str, Enum):
    """任务生命周期状态。"""

    PENDING_APPROVAL = "PENDING_APPROVAL"
    QUEUED = "QUEUED"
    DISPATCHING = "DISPATCHING"
    EXECUTING_AUTO = "EXECUTING_AUTO"
    WAITING_HANDOFF = "WAITING_HANDOFF"
    LOCAL_GATE = "LOCAL_GATE"
    AI_REVIEW = "AI_REVIEW"
    READY_TO_MERGE = "READY_TO_MERGE"
    MERGING = "MERGING"
    DONE = "DONE"
    BLOCKED = "BLOCKED"


STATE_LABELS: dict[TaskState, str] = {
    TaskState.PENDING_APPROVAL: "待批准",
    TaskState.QUEUED: "排队中",
    TaskState.DISPATCHING: "派发中",
    TaskState.EXECUTING_AUTO: "自动执行中",
    TaskState.WAITING_HANDOFF: "等待热交接",
    TaskState.LOCAL_GATE: "本地门禁中",
    TaskState.AI_REVIEW: "AI 盲审中",
    TaskState.READY_TO_MERGE: "待合并",
    TaskState.MERGING: "合并中",
    TaskState.DONE: "已完成",
    TaskState.BLOCKED: "已熔断/阻塞",
}

TERMINAL_STATES = frozenset({TaskState.DONE, TaskState.BLOCKED})

# 守护进程不会继续推进的状态（等待人工或已终结）。
IDLE_STATES = frozenset(
    {
        TaskState.PENDING_APPROVAL,
        TaskState.WAITING_HANDOFF,
        TaskState.READY_TO_MERGE,
        TaskState.DONE,
        TaskState.BLOCKED,
    }
)

# 允许的状态跃迁。非法跃迁由 StateStore 拒绝。
TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.PENDING_APPROVAL: frozenset({TaskState.QUEUED, TaskState.BLOCKED}),
    TaskState.QUEUED: frozenset({TaskState.DISPATCHING, TaskState.BLOCKED}),
    TaskState.DISPATCHING: frozenset(
        {
            TaskState.EXECUTING_AUTO,
            TaskState.WAITING_HANDOFF,
            TaskState.QUEUED,
            TaskState.BLOCKED,
        }
    ),
    TaskState.EXECUTING_AUTO: frozenset(
        {TaskState.LOCAL_GATE, TaskState.QUEUED, TaskState.BLOCKED}
    ),
    TaskState.WAITING_HANDOFF: frozenset(
        {TaskState.LOCAL_GATE, TaskState.QUEUED, TaskState.BLOCKED}
    ),
    TaskState.LOCAL_GATE: frozenset(
        {TaskState.AI_REVIEW, TaskState.QUEUED, TaskState.BLOCKED}
    ),
    TaskState.AI_REVIEW: frozenset(
        {TaskState.READY_TO_MERGE, TaskState.QUEUED, TaskState.BLOCKED}
    ),
    TaskState.READY_TO_MERGE: frozenset(
        {TaskState.MERGING, TaskState.QUEUED, TaskState.BLOCKED}
    ),
    TaskState.MERGING: frozenset({TaskState.DONE, TaskState.QUEUED, TaskState.BLOCKED}),
    TaskState.DONE: frozenset(),
    TaskState.BLOCKED: frozenset({TaskState.QUEUED}),
}


def can_transition(current: TaskState, target: TaskState) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_task_id() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"task-{stamp}-{secrets.token_hex(3)}"


UPDATABLE_FIELDS = frozenset(
    {
        "attempt",
        "last_feedback",
        "branch",
        "worktree_path",
        "base_ref",
        "base_commit",
        "approved_at",
        "finished_at",
        "gate",
        "review",
        "error",
        "max_attempts",
        "executor",
        "allowed_files",
        "spec_markdown",
        "title",
    }
)

_KNOWN_FIELDS = (
    "task_id",
    "repo_id",
    "title",
    "executor",
    "allowed_files",
    "spec_markdown",
    "state",
    "version",
    "attempt",
    "max_attempts",
    "last_feedback",
    "branch",
    "worktree_path",
    "base_ref",
    "base_commit",
    "created_at",
    "updated_at",
    "approved_at",
    "finished_at",
    "gate",
    "review",
    "error",
    "history",
)


@dataclass
class Task:
    """任务元数据（即 state/<task_id>/meta.json 的内存形态）。"""

    task_id: str
    repo_id: str
    title: str
    executor: str
    allowed_files: list[str]
    spec_markdown: str
    state: TaskState
    version: int = 0
    attempt: int = 0
    max_attempts: int = 2
    last_feedback: str | None = None
    branch: str | None = None
    worktree_path: str | None = None
    base_ref: str = "HEAD"
    base_commit: str | None = None
    created_at: str = ""
    updated_at: str = ""
    approved_at: str | None = None
    finished_at: str | None = None
    gate: dict[str, Any] | None = None
    review: dict[str, Any] | None = None
    error: str | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {name: getattr(self, name) for name in _KNOWN_FIELDS}
        data["state"] = self.state.value
        for name, value in self.extra.items():
            data.setdefault(name, value)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Task":
        values = {name: data[name] for name in _KNOWN_FIELDS if name in data}
        values["state"] = TaskState(values.get("state", TaskState.PENDING_APPROVAL))
        values.setdefault("allowed_files", [])
        values.setdefault("history", [])
        extra = {key: value for key, value in data.items() if key not in _KNOWN_FIELDS}
        return cls(extra=extra, **values)

    def summary(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "repo_id": self.repo_id,
            "title": self.title,
            "executor": self.executor,
            "state": self.state.value,
            "state_label": STATE_LABELS[self.state],
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "updated_at": self.updated_at,
        }

    def detail(self) -> dict[str, Any]:
        data = self.summary()
        data.update(
            {
                "version": self.version,
                "allowed_files": list(self.allowed_files),
                "branch": self.branch,
                "worktree_path": self.worktree_path,
                "last_feedback": self.last_feedback,
                "gate": self.gate,
                "review": self.review,
                "error": self.error,
                "created_at": self.created_at,
                "approved_at": self.approved_at,
                "finished_at": self.finished_at,
                "history": self.history[-10:],
            }
        )
        return data
