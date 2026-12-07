"""本地门禁：白名单校验 + 仓库测试命令。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import RepoConfig
from .diff_guard import check_violations
from .git_ops import changed_files
from .models import Task
from .paths import HubPaths
from .process import ProcessResult, run_command

logger = logging.getLogger(__name__)

CommandRunner = Callable[..., ProcessResult]


@dataclass(frozen=True)
class GateResult:
    passed: bool
    changed_files: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    exit_code: int | None = None
    timed_out: bool = False
    log_tail: str = ""
    log_path: str = ""
    duration_sec: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "changed_files": list(self.changed_files),
            "violations": list(self.violations),
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "log_tail": self.log_tail,
            "log_path": self.log_path,
            "duration_sec": round(self.duration_sec, 2),
            "reason": self.reason,
        }


class LocalGate:
    def __init__(self, paths: HubPaths, *, command_runner: CommandRunner | None = None) -> None:
        self.paths = paths
        self._run = command_runner or run_command

    def run(
        self,
        task: Task,
        repo: RepoConfig,
        worktree_path: str | Path,
        base_commit: str,
    ) -> GateResult:
        log_path = self.paths.gate_log_file(task.task_id)
        worktree = Path(worktree_path)

        try:
            changed = changed_files(worktree, base_commit)
        except Exception as exc:  # noqa: BLE001 - 门禁失败统一返回结果
            logger.exception("收集变更文件失败 task_id=%s", task.task_id)
            return GateResult(
                passed=False,
                reason=f"无法收集变更文件: {exc}",
                log_path=str(log_path),
            )

        violations = check_violations(changed, task.allowed_files)
        if violations:
            tail = "白名单越界文件:\n" + "\n".join(f"- {path}" for path in violations)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(tail + "\n", encoding="utf-8")
            logger.warning("门禁失败（白名单越界） task_id=%s files=%s", task.task_id, violations)
            return GateResult(
                passed=False,
                changed_files=changed,
                violations=violations,
                log_tail=tail,
                log_path=str(log_path),
                reason="存在超出 allowed_files 的改动",
            )

        if not changed:
            tail = "执行器没有产生任何文件改动。"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(tail + "\n", encoding="utf-8")
            logger.warning("门禁失败（无改动） task_id=%s", task.task_id)
            return GateResult(
                passed=False,
                changed_files=[],
                log_tail=tail,
                log_path=str(log_path),
                reason=tail,
            )

        try:
            result = self._run(
                repo.test_cmd,
                cwd=worktree,
                timeout=repo.test_timeout_sec,
                log_path=log_path,
                env=repo.env,
                shell=True,
            )
        except Exception as exc:  # noqa: BLE001 - 门禁失败统一返回结果
            logger.exception("执行门禁命令异常 task_id=%s", task.task_id)
            return GateResult(
                passed=False,
                changed_files=changed,
                reason=f"执行门禁命令异常: {exc}",
                log_path=str(log_path),
            )

        if result.timed_out:
            reason = f"门禁命令超时（>{repo.test_timeout_sec}s）"
        elif not result.ok:
            reason = f"门禁命令失败（exit_code={result.exit_code}）"
        else:
            reason = ""

        logger.info(
            "门禁完成 task_id=%s passed=%s exit_code=%s timed_out=%s",
            task.task_id,
            result.ok,
            result.exit_code,
            result.timed_out,
        )
        return GateResult(
            passed=result.ok,
            changed_files=changed,
            exit_code=result.exit_code,
            timed_out=result.timed_out,
            log_tail=result.output_tail,
            log_path=str(result.log_path),
            duration_sec=result.duration_sec,
            reason=reason,
        )
