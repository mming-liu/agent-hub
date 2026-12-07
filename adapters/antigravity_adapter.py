"""Antigravity 半自动热交接适配器。"""

from __future__ import annotations

import logging
from pathlib import Path

from core.config import RepoConfig
from core.models import Task, TaskState

from .base import BaseAdapter, DispatchResult

logger = logging.getLogger(__name__)


class AntigravityAdapter(BaseAdapter):
    name = "antigravity"

    def dispatch(self, task: Task, repo: RepoConfig, worktree_path: str | Path) -> DispatchResult:
        worktree = Path(worktree_path)
        prompt_path = self.write_prompt(task, repo, worktree)
        handoff_path = self.write_handoff(task, repo, worktree)
        copied = self.notifier.copy(str(handoff_path))
        notified = self.notifier.notify(
            "Agent Hub：热交接已就绪",
            f"任务 {task.task_id} 的 HANDOFF.md 已生成，"
            + ("路径已复制到剪贴板。" if copied else f"路径: {handoff_path}")
            + " 请在 Antigravity 中打开该工作树完成改动。",
        )
        logger.info(
            "Antigravity 热交接生成 task_id=%s handoff=%s clipboard=%s notify=%s",
            task.task_id,
            handoff_path,
            copied,
            notified,
        )
        return DispatchResult(
            state=TaskState.WAITING_HANDOFF,
            detail={
                "handoff_path": str(handoff_path),
                "prompt_file": str(prompt_path),
                "clipboard": copied,
                "notified": notified,
            },
            prompt_file=str(prompt_path),
        )
