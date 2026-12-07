"""DSH 全自动执行器适配器。"""

from __future__ import annotations

import logging
from pathlib import Path

from core.config import RepoConfig
from core.models import Task, TaskState
from core.process import run_command

from .base import AdapterError, BaseAdapter, DispatchResult

logger = logging.getLogger(__name__)


class DshAdapter(BaseAdapter):
    name = "dsh"

    def dispatch(self, task: Task, repo: RepoConfig, worktree_path: str | Path) -> DispatchResult:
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
            "prompt_file": str(prompt_path),
            "exec_log": str(log_path),
            "exit_code": result.exit_code,
            "timed_out": result.timed_out,
            "duration_sec": round(result.duration_sec, 2),
        }
        if result.timed_out:
            raise AdapterError(
                f"DSH 执行超时（>{self.exec_timeout_sec}s），完整日志: {log_path}"
            )
        if not result.ok:
            raise AdapterError(
                f"DSH 执行失败（exit_code={result.exit_code}），完整日志: {log_path}"
            )
        logger.info("DSH 执行完成 task_id=%s duration=%.2fs", task.task_id, result.duration_sec)
        return DispatchResult(
            state=TaskState.EXECUTING_AUTO,
            detail=detail,
            prompt_file=str(prompt_path),
        )
