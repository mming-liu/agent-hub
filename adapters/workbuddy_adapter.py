"""WorkBuddy 双模适配器：CLI 自动模式 / 热交接模式。"""

from __future__ import annotations

import logging
from pathlib import Path

from core.config import AdapterConfig, RepoConfig
from core.models import Task, TaskState
from core.notifier import Notifier
from core.paths import HubPaths
from core.process import run_command

from .base import AdapterError, BaseAdapter, DispatchResult

logger = logging.getLogger(__name__)


class WorkbuddyAdapter(BaseAdapter):
    name = "workbuddy"

    def __init__(
        self,
        settings: AdapterConfig,
        paths: HubPaths,
        *,
        exec_timeout_sec: int = 1800,
        notifier: Notifier | None = None,
    ) -> None:
        super().__init__(
            settings,
            paths,
            exec_timeout_sec=exec_timeout_sec,
            notifier=notifier,
        )
        self.mode = (settings.mode or "handoff").lower()

    def dispatch(self, task: Task, repo: RepoConfig, worktree_path: str | Path) -> DispatchResult:
        if self.mode == "auto":
            return self._dispatch_auto(task, repo, worktree_path)
        if self.mode == "handoff":
            return self._dispatch_handoff(task, repo, worktree_path)
        raise AdapterError(f"Unsupported workbuddy mode: {self.mode}")

    def _dispatch_auto(self, task: Task, repo: RepoConfig, worktree_path: str | Path) -> DispatchResult:
        worktree = Path(worktree_path)
        prompt_path = self.write_prompt(task, repo, worktree)
        command = self.render_command(task, repo, prompt_path)
        attempt = max(task.attempt, 1)
        log_path = self.paths.exec_log_file(task.task_id, attempt)
        result = run_command(
            command,
            cwd=worktree,
            timeout=self.exec_timeout_sec,
            log_path=log_path,
            env=self.process_env(repo),
            shell=True,
        )
        detail = {
            "mode": "auto",
            "prompt_file": str(prompt_path),
            "exec_log": str(log_path),
            "exit_code": result.exit_code,
            "timed_out": result.timed_out,
            "duration_sec": round(result.duration_sec, 2),
        }
        if result.timed_out:
            raise AdapterError(
                f"WorkBuddy 执行超时（>{self.exec_timeout_sec}s），完整日志: {log_path}"
            )
        if not result.ok:
            raise AdapterError(
                f"WorkBuddy 执行失败（exit_code={result.exit_code}），完整日志: {log_path}"
            )
        return DispatchResult(
            state=TaskState.EXECUTING_AUTO,
            detail=detail,
            prompt_file=str(prompt_path),
        )

    def _dispatch_handoff(
        self, task: Task, repo: RepoConfig, worktree_path: str | Path
    ) -> DispatchResult:
        worktree = Path(worktree_path)
        prompt_path = self.write_prompt(task, repo, worktree)
        handoff_path = self.write_handoff(task, repo, worktree)
        copied = self.notifier.copy(str(handoff_path))
        notified = self.notifier.notify(
            "Agent Hub：WorkBuddy 热交接已就绪",
            f"任务 {task.task_id} 的 HANDOFF.md 已生成，"
            + ("路径已复制到剪贴板。" if copied else f"路径: {handoff_path}"),
        )
        logger.info(
            "WorkBuddy 热交接生成 task_id=%s handoff=%s clipboard=%s notify=%s",
            task.task_id,
            handoff_path,
            copied,
            notified,
        )
        return DispatchResult(
            state=TaskState.WAITING_HANDOFF,
            detail={
                "mode": "handoff",
                "handoff_path": str(handoff_path),
                "prompt_file": str(prompt_path),
                "clipboard": copied,
                "notified": notified,
            },
            prompt_file=str(prompt_path),
        )
