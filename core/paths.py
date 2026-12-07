"""Agent Hub 运行时路径的唯一来源。

默认根目录为仓库根（本包所在目录的上一级），可用环境变量
``AGENT_HUB_ROOT`` 覆盖，便于 MCP Server / 自启脚本固定工作目录。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

ROOT_ENV = "AGENT_HUB_ROOT"

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def hub_root() -> Path:
    """返回 Agent Hub 根目录。"""
    override = os.environ.get(ROOT_ENV)
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parent.parent


class HubPaths:
    """所有落盘位置的集中定义。"""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root).expanduser().resolve() if root is not None else hub_root()
        self.config_dir = self.root / "config"
        self.prompts_dir = self.root / "prompts"
        self.state_dir = self.root / "state"
        self.logs_dir = self.root / "logs"
        self.worktrees_dir = self.root / ".worktrees"
        self.repos_file = self.config_dir / "repos.yaml"
        self.system_file = self.config_dir / "system.yaml"
        self.log_file = self.logs_dir / "daemon.log"

    def ensure_runtime_dirs(self) -> None:
        for path in (self.state_dir, self.logs_dir, self.worktrees_dir):
            path.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def validate_task_id(task_id: str) -> str:
        """校验 task_id，防止 MCP 入参拼出越界路径。"""
        if not isinstance(task_id, str) or not _TASK_ID_RE.match(task_id):
            raise ValueError(f"非法的 task_id: {task_id!r}")
        if ".." in task_id:
            raise ValueError(f"非法的 task_id: {task_id!r}")
        return task_id

    def task_dir(self, task_id: str) -> Path:
        return self.state_dir / self.validate_task_id(task_id)

    def meta_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "meta.json"

    def spec_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "spec.md"

    def lock_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / ".lock"

    def prompt_file(self, task_id: str, attempt: int) -> Path:
        return self.task_dir(task_id) / f"prompt_attempt_{int(attempt)}.md"

    def exec_log_file(self, task_id: str, attempt: int) -> Path:
        return self.task_dir(task_id) / f"exec_attempt_{int(attempt)}.log"

    def gate_log_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "gate.log"

    def review_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "review.json"

    def review_raw_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "review_raw.txt"

    def iter_meta_files(self) -> list[Path]:
        if not self.state_dir.exists():
            return []
        return sorted(self.state_dir.glob("*/meta.json"))

    def worktree_path(self, task_id: str) -> Path:
        return self.worktrees_dir / self.validate_task_id(task_id)
