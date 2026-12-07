"""执行器适配器基类：提示词构建、命令渲染与热交接单生成。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import AdapterConfig, RepoConfig
from core.models import Task, TaskState
from core.notifier import Notifier
from core.paths import HubPaths


class AdapterError(RuntimeError):
    """执行器派发失败（子进程失败、超时、模板非法等）。"""


@dataclass(frozen=True)
class DispatchResult:
    state: TaskState
    detail: dict[str, Any] = field(default_factory=dict)
    prompt_file: str | None = None


class BaseAdapter(ABC):
    name: str = "base"

    def __init__(
        self,
        settings: AdapterConfig,
        paths: HubPaths,
        *,
        exec_timeout_sec: int = 1800,
        notifier: Notifier | None = None,
    ) -> None:
        self.settings = settings
        self.paths = paths
        self.exec_timeout_sec = exec_timeout_sec
        self.notifier = notifier or Notifier(enabled=False)

    # ------------------------------------------------------------------ 提示词
    def build_prompt(self, task: Task, repo: RepoConfig, worktree_path: str | Path) -> str:
        attempt = max(task.attempt, 1)
        lines = [
            f"# Agent Hub 任务 {task.task_id}（第 {attempt}/{task.max_attempts} 次尝试）",
            "",
            "你是在一个隔离的 Git worktree 中独立完成任务的执行者。",
            f"- 工作目录: {worktree_path}",
            f"- 目标仓库: {repo.repo_id}（{repo.path}）",
            f"- 任务分支: {task.branch or '（尚未创建）'}",
            f"- 仓库测试命令: {repo.test_cmd}",
            "",
            "## 硬性约束",
            "1. 只允许修改下列文件白名单中的文件；新增文件也必须在此清单内，任何越界改动都会被门禁直接判失败。",
            "2. 不得执行 git commit / git push / git checkout / git reset 等改变仓库历史的命令，Agent Hub 会代为提交与合并。",
            "3. 不得修改或删除既有测试来让门禁通过；如需新增测试，只能新增到白名单文件内。",
            "4. 保持现有公开接口与行为兼容，除非任务 Spec 明确要求变更。",
            "5. 遵循仓库的行尾与编码约定（如 .gitattributes 要求 LF 时必须使用 LF，不要引入 CRLF）；"
            "保存文件前确认编码为 UTF-8。",
            "",
            "## 文件白名单",
            *[f"- `{path}`" for path in task.allowed_files],
            "",
            "## 任务 Spec",
            task.spec_markdown.strip(),
        ]
        if task.last_feedback:
            lines += [
                "",
                "## 上一轮反馈（必须逐条修复，不要重复犯错）",
                task.last_feedback.strip(),
            ]
        lines += [
            "",
            "## 完成标准",
            "改动完成且能在工作目录内通过仓库测试命令；结束时用中文简述改动内容与测试结果。",
        ]
        return "\n".join(lines) + "\n"

    def write_prompt(self, task: Task, repo: RepoConfig, worktree_path: str | Path) -> Path:
        attempt = max(task.attempt, 1)
        prompt_path = self.paths.prompt_file(task.task_id, attempt)
        prompt_path.parent.mkdir(parents=True, exist_ok=True)
        prompt_path.write_text(self.build_prompt(task, repo, worktree_path), encoding="utf-8")
        return prompt_path

    # ------------------------------------------------------------------ 命令模板
    def process_env(self, repo: RepoConfig) -> dict[str, str]:
        """执行器子进程环境变量：仓库级 env 与适配器 env 合并，适配器优先。"""
        return {**repo.env, **self.settings.env}

    def render_command(self, task: Task, repo: RepoConfig, prompt_path: Path) -> str:
        template = self.settings.cmd_template
        if not template:
            raise AdapterError(f"执行器 {self.name} 未配置 cmd_template")
        values = {
            "prompt_file": str(prompt_path),
            "worktree_path": task.worktree_path or "",
            "repo_path": str(repo.path),
            "task_id": task.task_id,
            "attempt": task.attempt,
        }
        try:
            return template.format(**values)
        except KeyError as exc:
            raise AdapterError(f"cmd_template 含未知占位符: {exc}") from exc
        except ValueError as exc:
            raise AdapterError(f"cmd_template 渲染失败: {exc}") from exc

    # ------------------------------------------------------------------ 热交接
    def build_handoff(self, task: Task, repo: RepoConfig, worktree_path: str | Path) -> str:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        lines = [
            "# Agent Hub 热交接单",
            "",
            f"- 任务: `{task.task_id}`",
            f"- 标题: {task.title}",
            f"- 仓库: `{repo.repo_id}`（{repo.path}）",
            f"- 执行器: `{task.executor}`",
            f"- 分支: `{task.branch or '（尚未创建）'}`",
            f"- 工作树: `{worktree_path}`",
            f"- 尝试: 第 {max(task.attempt, 1)}/{task.max_attempts} 次",
            f"- 生成时间: {stamp}",
            "",
            "## 1. 改动目标（Spec）",
            task.spec_markdown.strip(),
            "",
            "## 2. 允许修改的文件白名单（严禁越界）",
            *[f"- `{path}`" for path in task.allowed_files],
            "",
            "## 3. 约束",
            "- 只允许改动上面白名单中的文件，新增文件也必须在白名单内。",
            "- 不要自行 commit / push / merge；Agent Hub 会统一提交、跑门禁、盲审并合并。",
            "- 不得删除或改写既有测试来让门禁通过。",
            "",
            "## 4. 验收标准",
            f"- 在工作树根目录执行 `{repo.test_cmd}` 必须通过。",
            "- 改动需完成 Spec 的全部要求，不产生白名单外的文件改动。",
            "",
            "## 完成方式",
            "1. 在本工作树内按 Spec 完成改动；",
            f"2. 在 `{worktree_path}` 运行测试命令确认通过；",
            "3. 回到 Gemini 大脑说「已改完」，由 Agent Hub 自动执行本地门禁与 DeepSeek 盲审。",
        ]
        if task.last_feedback:
            lines += [
                "",
                "## 上一轮反馈（必须逐条处理）",
                task.last_feedback.strip(),
            ]
        return "\n".join(lines) + "\n"

    def write_handoff(self, task: Task, repo: RepoConfig, worktree_path: str | Path) -> Path:
        handoff_path = Path(worktree_path) / "HANDOFF.md"
        handoff_path.write_text(self.build_handoff(task, repo, worktree_path), encoding="utf-8")
        return handoff_path

    # ------------------------------------------------------------------ 派发
    @abstractmethod
    def dispatch(self, task: Task, repo: RepoConfig, worktree_path: str | Path) -> DispatchResult:
        """执行派发；成功返回下一状态，失败抛 AdapterError。"""
