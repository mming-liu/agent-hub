"""本地门禁测试：白名单、测试命令、失败与超时。"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import FAIL_CMD, PASS_CMD, SLOW_CMD
from core import git_ops
from core.config import RepoConfig
from core.gate import LocalGate
from core.models import Task, TaskState


def _task(task_id: str, allowed: list[str]) -> Task:
    return Task(
        task_id=task_id,
        repo_id="demo",
        title="门禁测试",
        executor="dsh",
        allowed_files=allowed,
        spec_markdown="## 1. 目标",
        state=TaskState.EXECUTING_AUTO,
    )


@pytest.fixture
def gate_env(repo: Path, tmp_path: Path):
    base = git_ops.resolve_commit(repo, "master")
    worktree = tmp_path / "wt"
    git_ops.create_worktree(repo, worktree, "agenthub/task-gate", base)
    (worktree / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    return repo, worktree, base


def _repo_cfg(repo: Path, test_cmd: str, timeout: int = 30) -> RepoConfig:
    return RepoConfig(
        repo_id="demo",
        path=repo,
        default_branch="master",
        test_cmd=test_cmd,
        test_timeout_sec=timeout,
    )


def test_gate_passes_with_allowed_change(hub_config, gate_env) -> None:
    repo, worktree, base = gate_env
    result = LocalGate(hub_config.paths).run(
        _task("task-gate-pass", ["app.py"]),
        _repo_cfg(repo, PASS_CMD),
        worktree,
        base,
    )
    assert result.passed is True
    assert result.changed_files == ["app.py"]
    assert result.violations == []
    assert Path(result.log_path).exists()
    assert result.exit_code == 0


def test_gate_fails_on_test_failure(hub_config, gate_env) -> None:
    repo, worktree, base = gate_env
    result = LocalGate(hub_config.paths).run(
        _task("task-gate-fail", ["app.py"]),
        _repo_cfg(repo, FAIL_CMD),
        worktree,
        base,
    )
    assert result.passed is False
    assert result.exit_code == 1
    assert "boom" in result.log_tail
    assert "门禁命令失败" in result.reason


def test_gate_blocks_whitelist_violation(hub_config, gate_env) -> None:
    repo, worktree, base = gate_env
    marker = worktree / "should_not_run.txt"
    test_cmd = f'python -c "open(r\'{marker}\', \'w\').write(\'x\')"'
    result = LocalGate(hub_config.paths).run(
        _task("task-gate-violation", ["other.py"]),
        _repo_cfg(repo, test_cmd),
        worktree,
        base,
    )
    assert result.passed is False
    assert result.violations == ["app.py"]
    assert result.exit_code is None
    assert "白名单越界" in result.log_tail
    # 越界时门禁命令必须被跳过
    assert not marker.exists()


def test_gate_fails_when_no_changes(hub_config, repo: Path, tmp_path: Path) -> None:
    base = git_ops.resolve_commit(repo, "master")
    worktree = tmp_path / "wt-empty"
    git_ops.create_worktree(repo, worktree, "agenthub/task-empty", base)
    result = LocalGate(hub_config.paths).run(
        _task("task-gate-empty", ["app.py"]),
        _repo_cfg(repo, PASS_CMD),
        worktree,
        base,
    )
    assert result.passed is False
    assert "没有产生任何文件改动" in result.reason


def test_gate_timeout(hub_config, gate_env) -> None:
    repo, worktree, base = gate_env
    result = LocalGate(hub_config.paths).run(
        _task("task-gate-timeout", ["app.py"]),
        _repo_cfg(repo, SLOW_CMD, timeout=1),
        worktree,
        base,
    )
    assert result.passed is False
    assert result.timed_out is True
    assert "超时" in result.reason
