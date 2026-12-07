"""Git 工作树、变更收集、提交与合并测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import git
from core import git_ops


@pytest.fixture
def worktree(repo: Path, tmp_path: Path):
    base = git_ops.resolve_commit(repo, "master")
    worktree_path = tmp_path / "wt"
    branch = "agenthub/task-test"
    git_ops.create_worktree(repo, worktree_path, branch, base)
    return repo, worktree_path, branch, base


def test_worktree_create_and_changed_files(worktree) -> None:
    repo, worktree_path, branch, base = worktree
    assert git_ops.is_git_repo(worktree_path)
    assert git_ops.is_git_repo(repo)
    assert git_ops.current_branch(worktree_path) == branch

    (worktree_path / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (worktree_path / "new_file.py").write_text("NEW = 1\n", encoding="utf-8")

    changed = git_ops.changed_files(worktree_path, base)
    assert changed == ["app.py", "new_file.py"]

    diff = git_ops.diff_text(worktree_path, base)
    assert "VALUE = 2" in diff
    assert "新增文件: new_file.py" in diff


def test_commit_and_merge_back(worktree) -> None:
    repo, worktree_path, branch, base = worktree
    (worktree_path / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert git_ops.commit_all(worktree_path, "change app") is True
    assert git_ops.commit_all(worktree_path, "no change") is False

    git_ops.merge_branch(
        repo,
        branch,
        message="Merge task test",
        expected_branch="master",
    )
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"

    git_ops.remove_worktree(repo, worktree_path, branch)
    assert not worktree_path.exists()
    assert branch not in git(["branch", "--list"], repo).stdout


def test_merge_rejects_when_on_unexpected_branch(worktree) -> None:
    repo, _worktree_path, branch, _base = worktree
    with pytest.raises(git_ops.GitError, match="default_branch"):
        git_ops.merge_branch(
            repo,
            branch,
            message="merge",
            expected_branch="develop",
        )


def test_create_worktree_rejects_existing_path(repo: Path, tmp_path: Path) -> None:
    base = git_ops.resolve_commit(repo, "master")
    existing = tmp_path / "already"
    existing.mkdir()
    with pytest.raises(git_ops.GitError, match="工作树目录已存在"):
        git_ops.create_worktree(repo, existing, "agenthub/x", base)


def test_resolve_unknown_ref_raises(repo: Path) -> None:
    with pytest.raises(git_ops.GitError):
        git_ops.resolve_commit(repo, "no-such-branch")


def test_git_subprocess_cuts_off_inherited_stdin(repo: Path, monkeypatch) -> None:
    """回归：MCP 工具线程里继承 stdio 管道的 git 子进程会挂起，必须 DEVNULL。"""

    captured: dict[str, object] = {}

    class FakeCompleted:
        returncode = 0
        stdout = "true"
        stderr = ""

    def fake_run(command, **kwargs):
        captured.update(kwargs)
        return FakeCompleted()

    monkeypatch.setattr(git_ops.subprocess, "run", fake_run)
    assert git_ops.is_git_repo(repo) is True
    assert captured["stdin"] is git_ops.subprocess.DEVNULL
