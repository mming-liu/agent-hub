"""基于 ``meta.json`` + FileLock 的任务状态持久化。

所有状态变更必须经过 :meth:`StateStore.transition_task`，它同时完成
版本号校验（乐观锁）与状态跃迁合法性校验，从而在守护进程与 MCP
工具并发操作同一任务时保证串行一致。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

from .models import (
    EXECUTORS,
    UPDATABLE_FIELDS,
    Task,
    TaskState,
    can_transition,
    new_task_id,
    now_iso,
)
from .paths import HubPaths

logger = logging.getLogger(__name__)


class StateStoreError(RuntimeError):
    """状态存储相关错误的基类。"""


class TaskNotFound(StateStoreError):
    pass


class VersionMismatch(StateStoreError):
    pass


class IllegalTransition(StateStoreError):
    pass


class StateStore:
    def __init__(self, paths: HubPaths, lock_timeout: float = 10.0) -> None:
        self.paths = paths
        self.lock_timeout = lock_timeout

    # ------------------------------------------------------------------ 内部
    def _lock(self, task_id: str) -> FileLock:
        return FileLock(str(self.paths.lock_file(task_id)), timeout=self.lock_timeout)

    def _read_meta(self, task_id: str) -> Task:
        meta_path = self.paths.meta_file(task_id)
        try:
            raw = meta_path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise TaskNotFound(f"任务不存在: {task_id}") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise StateStoreError(f"任务元数据损坏: {meta_path} ({exc})") from exc
        return Task.from_dict(data)

    def _write_meta(self, task: Task) -> None:
        meta_path = self.paths.meta_file(task.task_id)
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = meta_path.with_name(meta_path.name + ".tmp")
        payload = json.dumps(task.to_dict(), ensure_ascii=False, indent=2)
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.write("\n")
        os.replace(tmp_path, meta_path)

    @staticmethod
    def _apply_updates(task: Task, updates: dict[str, Any]) -> None:
        for name, value in updates.items():
            if name not in UPDATABLE_FIELDS:
                raise StateStoreError(f"不允许更新的字段: {name}")
            setattr(task, name, value)

    # ------------------------------------------------------------------ 创建/读取
    def create_task(
        self,
        *,
        repo_id: str,
        title: str,
        executor: str,
        allowed_files: list[str],
        spec_markdown: str,
        max_attempts: int = 2,
    ) -> Task:
        if executor not in EXECUTORS:
            raise StateStoreError(f"未知执行器: {executor!r}")
        task_id = new_task_id()
        task_dir = self.paths.task_dir(task_id)
        task_dir.mkdir(parents=True, exist_ok=False)
        (task_dir / "spec.md").write_text(spec_markdown, encoding="utf-8")

        stamp = now_iso()
        task = Task(
            task_id=task_id,
            repo_id=repo_id,
            title=title,
            executor=executor,
            allowed_files=list(allowed_files),
            spec_markdown=spec_markdown,
            state=TaskState.PENDING_APPROVAL,
            max_attempts=max_attempts,
            created_at=stamp,
            updated_at=stamp,
            history=[
                {
                    "from": None,
                    "to": TaskState.PENDING_APPROVAL.value,
                    "at": stamp,
                    "version": 0,
                    "reason": "任务创建，等待批准",
                }
            ],
        )
        with self._lock(task_id):
            self._write_meta(task)
        logger.info("任务已创建 task_id=%s repo=%s executor=%s", task_id, repo_id, executor)
        return task

    def load_task(self, task_id: str) -> Task:
        return self._read_meta(task_id)

    def list_tasks(self) -> list[Task]:
        tasks: list[Task] = []
        for meta_file in self.paths.iter_meta_files():
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                tasks.append(Task.from_dict(data))
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("跳过无法解析的任务元数据 %s: %s", meta_file, exc)
        return tasks

    # ------------------------------------------------------------------ 变更
    def transition_task(
        self,
        task_id: str,
        to_state: TaskState | str,
        *,
        expected_version: int | None = None,
        reason: str = "",
        **updates: Any,
    ) -> Task:
        target = TaskState(to_state)
        try:
            with self._lock(task_id):
                task = self._read_meta(task_id)
                if expected_version is not None and task.version != expected_version:
                    raise VersionMismatch(
                        f"任务 {task_id} 版本冲突：期望 {expected_version}，实际 {task.version}"
                    )
                if not can_transition(task.state, target):
                    raise IllegalTransition(
                        f"任务 {task_id} 不允许从 {task.state.value} 跃迁到 {target.value}"
                    )
                self._apply_updates(task, updates)
                # ``error`` 只描述「当前为什么被熔断」。任务一旦离开 BLOCKED
                # （人工打回重排、恢复、完成），旧错误就该清掉，否则详情里一直挂着
                # 上一次的失败原因，会把排查方向带偏。
                if target is not TaskState.BLOCKED and "error" not in updates:
                    task.error = None
                before = task.state
                task.version += 1
                task.state = target
                stamp = now_iso()
                task.updated_at = stamp
                if target is TaskState.DONE:
                    task.finished_at = stamp
                task.history.append(
                    {
                        "from": before.value,
                        "to": target.value,
                        "at": stamp,
                        "version": task.version,
                        "reason": reason,
                    }
                )
                self._write_meta(task)
        except Timeout as exc:
            raise StateStoreError(f"获取任务锁超时: {task_id}") from exc
        logger.info(
            "任务状态跃迁 task_id=%s %s -> %s version=%s reason=%s",
            task_id,
            before.value,
            target.value,
            task.version,
            reason or "-",
        )
        return task

    def update_task(
        self,
        task_id: str,
        *,
        expected_version: int | None = None,
        **updates: Any,
    ) -> Task:
        try:
            with self._lock(task_id):
                task = self._read_meta(task_id)
                if expected_version is not None and task.version != expected_version:
                    raise VersionMismatch(
                        f"任务 {task_id} 版本冲突：期望 {expected_version}，实际 {task.version}"
                    )
                self._apply_updates(task, updates)
                task.version += 1
                task.updated_at = now_iso()
                self._write_meta(task)
        except Timeout as exc:
            raise StateStoreError(f"获取任务锁超时: {task_id}") from exc
        return task


def task_dir_size(path: Path) -> int:
    """辅助函数：统计目录字节数（测试与排障用）。"""
    if not path.exists():
        return 0
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
