"""MCP 工具背后的业务逻辑，独立于 MCP 传输层以便单元测试。"""

from __future__ import annotations

import logging
from typing import Any

from .config import ConfigError, HubConfig, RepoConfig
from .git_ops import is_git_repo
from .models import EXECUTORS, STATE_LABELS, Task, TaskState, now_iso
from .notifier import Notifier
from .paths import HubPaths
from .spec import SpecError, assert_files_exist, validate_spec_markdown
from .state_store import (
    IllegalTransition,
    StateStore,
    StateStoreError,
    TaskNotFound,
    VersionMismatch,
)

logger = logging.getLogger(__name__)

MAX_TITLE_LEN = 200
MAX_FEEDBACK_LEN = 4000

_ACTIVE_STATES = frozenset(
    {
        TaskState.QUEUED,
        TaskState.DISPATCHING,
        TaskState.EXECUTING_AUTO,
        TaskState.WAITING_HANDOFF,
        TaskState.LOCAL_GATE,
        TaskState.AI_REVIEW,
        TaskState.READY_TO_MERGE,
    }
)

_NEXT_ACTIONS: dict[TaskState, str] = {
    TaskState.PENDING_APPROVAL: "调用 approve_task 放行执行，或调用 reject_task 打回。",
    TaskState.QUEUED: "守护进程即将开始执行，可用 get_task_status 查看进度。",
    TaskState.DISPATCHING: "正在派发执行器，可用 get_task_status 查看进度。",
    TaskState.EXECUTING_AUTO: "自动执行中，可用 get_task_status 查看进度。",
    TaskState.WAITING_HANDOFF: "等待人工热交接，完成后调用 mark_handoff_done。",
    TaskState.LOCAL_GATE: "正在执行本地门禁，可用 get_task_status 查看进度。",
    TaskState.AI_REVIEW: "正在执行 DeepSeek 盲审，可用 get_task_status 查看进度。",
    TaskState.READY_TO_MERGE: "调用 approve_task 批准合并，或调用 reject_task 打回返工。",
    TaskState.MERGING: "正在合并，稍后用 get_task_status 查看结果。",
    TaskState.DONE: "任务已完成，无需操作。",
    TaskState.BLOCKED: "可调用 reject_task 重新排队，或修改 Spec 后重新 submit_task。",
}


def _ok(**payload: Any) -> dict[str, Any]:
    return {"ok": True, **payload}


def _err(message: str, **payload: Any) -> dict[str, Any]:
    return {"ok": False, "error": message, **payload}


def _state_payload(task: Task) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "state": task.state.value,
        "state_label": STATE_LABELS[task.state],
        "next_action": _NEXT_ACTIONS[task.state],
    }


class AgentHubService:
    def __init__(
        self,
        config: HubConfig,
        *,
        store: StateStore | None = None,
        notifier: Notifier | None = None,
    ) -> None:
        self.config = config
        self.paths: HubPaths = config.paths
        self.store = store or StateStore(self.paths)
        self.notifier = notifier or Notifier()

    # ------------------------------------------------------------------ list_repos
    def list_repos(self) -> dict[str, Any]:
        repos = []
        for repo in self.config.repos.values():
            repos.append(
                {
                    "repo_id": repo.repo_id,
                    "path": str(repo.path),
                    "path_exists": repo.path.exists(),
                    "is_git_repo": is_git_repo(repo.path),
                    "default_branch": repo.default_branch,
                    "test_cmd": repo.test_cmd,
                    "test_timeout_sec": repo.test_timeout_sec,
                    "enabled": repo.enabled,
                }
            )
        return _ok(repos=repos, count=len(repos))

    # ------------------------------------------------------------------ submit_task
    def submit_task(
        self,
        repo_id: str,
        title: str,
        executor: str,
        allowed_files: list[str],
        spec_markdown: str,
    ) -> dict[str, Any]:
        if not isinstance(repo_id, str) or not repo_id.strip():
            return _err("repo_id 不能为空，请先调用 list_repos 查询")
        if not isinstance(title, str) or not title.strip():
            return _err("title 不能为空")
        title = title.strip()
        if len(title) > MAX_TITLE_LEN:
            return _err(f"title 过长（>{MAX_TITLE_LEN} 字符）")
        if not isinstance(executor, str) or executor not in EXECUTORS:
            return _err(f"executor 必须是 {' / '.join(EXECUTORS)} 之一")
        if not isinstance(spec_markdown, str):
            return _err("spec_markdown 必须是字符串")

        try:
            repo = self.config.repo(repo_id.strip())
        except ConfigError as exc:
            return _err(str(exc))
        if not repo.enabled:
            return _err(f"仓库 {repo.repo_id} 已禁用（repos.yaml 中 enabled: false）")
        if not repo.path.exists():
            return _err(f"仓库路径不存在: {repo.path}")
        if not is_git_repo(repo.path):
            return _err(f"仓库路径不是可用的 Git 仓库: {repo.path}")

        try:
            normalized = validate_spec_markdown(spec_markdown, allowed_files)
        except SpecError as exc:
            return _err(f"Spec 校验失败：{exc}")

        try:
            task = self.store.create_task(
                repo_id=repo.repo_id,
                title=title,
                executor=executor,
                allowed_files=normalized,
                spec_markdown=spec_markdown,
                max_attempts=self.config.system.max_attempts,
            )
        except StateStoreError as exc:
            logger.exception("创建任务失败 repo=%s", repo.repo_id)
            return _err(f"创建任务失败: {exc}")

        self.notifier.notify(
            "Agent Hub：新任务待批准",
            f"{task.task_id} | {repo.repo_id} | {executor} | {title}",
        )
        logger.info(
            "提交任务 task_id=%s repo=%s executor=%s files=%s",
            task.task_id,
            repo.repo_id,
            executor,
            len(normalized),
        )
        result = _ok(
            **_state_payload(task),
            repo_id=repo.repo_id,
            executor=executor,
            allowed_files=normalized,
            message=(
                "任务已创建（待批准）。请先向用户展示：目标仓库、执行器、允许修改的文件白名单、"
                "验收标准；用户确认后再调用 approve_task。"
            ),
        )
        missing = assert_files_exist(repo.path, normalized)
        if missing:
            result["warnings"] = [
                "以下白名单文件当前不存在（将作为新建文件）: " + "、".join(missing)
            ]
        return result

    # ------------------------------------------------------------------ get_task_status
    def get_task_status(self, task_id: str | None = None) -> dict[str, Any]:
        if task_id is None:
            tasks = sorted(
                self.store.list_tasks(),
                key=lambda item: item.updated_at,
                reverse=True,
            )
            return _ok(tasks=[task.summary() for task in tasks], count=len(tasks))
        task, error = self._load(task_id)
        if error is not None:
            return error
        assert task is not None
        return _ok(task=task.detail())

    # ------------------------------------------------------------------ approve_task
    def approve_task(self, task_id: str) -> dict[str, Any]:
        task, error = self._load(task_id)
        if error is not None:
            return error
        assert task is not None

        try:
            if task.state is TaskState.PENDING_APPROVAL:
                updated = self.store.transition_task(
                    task.task_id,
                    TaskState.QUEUED,
                    expected_version=task.version,
                    reason="用户批准执行",
                    approved_at=now_iso(),
                )
                self.notifier.notify(
                    "Agent Hub：任务已放行",
                    f"{updated.task_id} 已入队，守护进程将开始执行。",
                )
                return _ok(
                    **_state_payload(updated),
                    message="已放行。守护进程将开始执行，执行完成后会自动跑本地门禁与 DeepSeek 盲审。",
                )
            if task.state is TaskState.READY_TO_MERGE:
                updated = self.store.transition_task(
                    task.task_id,
                    TaskState.MERGING,
                    expected_version=task.version,
                    reason="用户批准合并",
                )
                self.notifier.notify(
                    "Agent Hub：开始合并",
                    f"{updated.task_id} 已批准合并。",
                )
                return _ok(
                    **_state_payload(updated),
                    message="已批准合并。守护进程将把任务分支合并回主分支并清理工作树。",
                )
        except (VersionMismatch, IllegalTransition, StateStoreError) as exc:
            return _err(f"操作冲突，请重新读取任务状态后再试：{exc}")

        return _err(
            f"当前状态为「{STATE_LABELS[task.state]}」（{task.state.value}），不能执行 approve_task。",
            **_state_payload(task),
        )

    # ------------------------------------------------------------------ reject_task
    def reject_task(self, task_id: str, feedback: str) -> dict[str, Any]:
        task, error = self._load(task_id)
        if error is not None:
            return error
        assert task is not None
        if not isinstance(feedback, str) or not feedback.strip():
            return _err("feedback 不能为空：请把修改意见提炼成清晰可执行的技术反馈")
        feedback = feedback.strip()
        if len(feedback) > MAX_FEEDBACK_LEN:
            return _err(f"feedback 过长（>{MAX_FEEDBACK_LEN} 字符），请提炼后再提交")

        if task.state is TaskState.DONE:
            return _err("任务已完成并合并，无法打回；如需改动请重新 submit_task。")
        if task.state is TaskState.PENDING_APPROVAL:
            try:
                updated = self.store.transition_task(
                    task.task_id,
                    TaskState.BLOCKED,
                    expected_version=task.version,
                    reason="审批阶段被打回",
                    last_feedback=feedback,
                    error=f"审批打回：{feedback}",
                )
            except (VersionMismatch, IllegalTransition, StateStoreError) as exc:
                return _err(f"操作冲突，请重新读取任务状态后再试：{exc}")
            self.notifier.notify(
                "Agent Hub：任务被打回",
                f"{updated.task_id} 在批准前被打回，未执行任何改动。",
            )
            return _ok(
                **_state_payload(updated),
                message="任务在批准前被打回并置为 BLOCKED，未执行任何改动。请修改 Spec 后重新 submit_task。",
            )

        if task.state is TaskState.QUEUED:
            try:
                updated = self.store.update_task(
                    task.task_id,
                    expected_version=task.version,
                    last_feedback=feedback,
                )
            except (VersionMismatch, StateStoreError) as exc:
                return _err(f"操作冲突，请重新读取任务状态后再试：{exc}")
            return _ok(
                **_state_payload(updated),
                message="任务仍在队列中，返工反馈已更新，下一次执行会携带该反馈。",
            )

        if task.state is TaskState.BLOCKED:
            try:
                updated = self.store.transition_task(
                    task.task_id,
                    TaskState.QUEUED,
                    expected_version=task.version,
                    reason="人工打回后重新排队（重置重试次数）",
                    attempt=0,
                    last_feedback=feedback,
                )
            except (VersionMismatch, IllegalTransition, StateStoreError) as exc:
                return _err(f"操作冲突，请重新读取任务状态后再试：{exc}")
            self.notifier.notify(
                "Agent Hub：任务重新排队",
                f"{updated.task_id} 已从 BLOCKED 恢复，将携带新反馈重新执行。",
            )
            return _ok(
                **_state_payload(updated),
                message="任务已从 BLOCKED 重新排队（重试次数已重置），守护进程将携带该反馈重新执行。",
            )

        if task.state not in _ACTIVE_STATES:
            return _err(
                f"当前状态为「{STATE_LABELS[task.state]}」，无法打回。",
                **_state_payload(task),
            )

        if task.attempt >= task.max_attempts:
            try:
                blocked = self.store.transition_task(
                    task.task_id,
                    TaskState.BLOCKED,
                    expected_version=task.version,
                    reason="人工打回且重试次数已耗尽",
                    last_feedback=feedback,
                    error=f"重试次数已耗尽（{task.attempt}/{task.max_attempts}）：{feedback}",
                )
            except (VersionMismatch, IllegalTransition, StateStoreError) as exc:
                return _err(f"操作冲突，请重新读取任务状态后再试：{exc}")
            self.notifier.notify(
                "Agent Hub：任务已熔断",
                f"{blocked.task_id} 重试次数已耗尽，进入 BLOCKED。",
            )
            return _ok(
                **_state_payload(blocked),
                message=(
                    f"重试次数已耗尽（{task.attempt}/{task.max_attempts}），任务已置为 BLOCKED。"
                    "可再次 reject_task 恢复排队，或修改 Spec 后重新 submit_task。"
                ),
            )

        try:
            updated = self.store.transition_task(
                task.task_id,
                TaskState.QUEUED,
                expected_version=task.version,
                reason=f"人工打回：{feedback[:200]}",
                last_feedback=feedback,
            )
        except (VersionMismatch, IllegalTransition, StateStoreError) as exc:
            return _err(f"操作冲突，请重新读取任务状态后再试：{exc}")

        self.notifier.notify(
            "Agent Hub：任务被打回返工",
            f"{updated.task_id} 已重新排队。",
        )
        return _ok(
            **_state_payload(updated),
            message=(
                "已打回并重新排队：执行器下一轮会携带该反馈重新执行，"
                f"当前已用 {task.attempt}/{task.max_attempts} 次尝试。"
            ),
        )

    # ------------------------------------------------------------------ mark_handoff_done
    def mark_handoff_done(self, task_id: str) -> dict[str, Any]:
        task, error = self._load(task_id)
        if error is not None:
            return error
        assert task is not None
        if task.state is not TaskState.WAITING_HANDOFF:
            return _err(
                f"当前状态为「{STATE_LABELS[task.state]}」（{task.state.value}），"
                "只有 WAITING_HANDOFF 状态的任务可以标记交接完成。",
                **_state_payload(task),
            )
        try:
            updated = self.store.transition_task(
                task.task_id,
                TaskState.LOCAL_GATE,
                expected_version=task.version,
                reason="人工确认热交接完成",
            )
        except (VersionMismatch, IllegalTransition, StateStoreError) as exc:
            return _err(f"操作冲突，请重新读取任务状态后再试：{exc}")
        self.notifier.notify(
            "Agent Hub：收到交接完成",
            f"{updated.task_id} 进入本地门禁。",
        )
        return _ok(
            **_state_payload(updated),
            message="已收到交接完成，进入本地门禁阶段（白名单校验 + 仓库测试命令）。",
        )

    # ------------------------------------------------------------------ 内部
    def _load(self, task_id: str) -> tuple[Task | None, dict[str, Any] | None]:
        if not isinstance(task_id, str) or not task_id.strip():
            return None, _err("task_id 不能为空")
        try:
            task = self.store.load_task(task_id.strip())
        except ValueError as exc:
            return None, _err(str(exc))
        except TaskNotFound:
            return None, _err(f"任务不存在: {task_id}")
        except StateStoreError as exc:
            return None, _err(f"读取任务失败: {exc}")
        return task, None
