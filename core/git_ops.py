"""Git 操作封装：工作树隔离、变更收集、提交与合并。"""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

_IDENTITY = (
    "-c",
    "user.name=agent-hub",
    "-c",
    "user.email=agent-hub@localhost",
)


class GitError(RuntimeError):
    """Git 命令失败。"""


def _run(
    args: list[str],
    *,
    cwd: str | Path,
    timeout: int = 120,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    command = ["git", *args]
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            # 必须切断 stdin：MCP stdio 或 daemon 子进程继承的 stdin 是协议管道，
            # 在 FastMCP 工具线程中外孙进程继承它会挂起（Windows 实测）。
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(f"git {args[:2]} 执行失败: {exc}") from exc
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise GitError(f"git {args[:2]} 失败: {detail}")
    return result


def is_git_repo(path: str | Path) -> bool:
    path_obj = Path(path)
    if not path_obj.exists() or not path_obj.is_dir():
        return False
    try:
        result = _run(
            ["rev-parse", "--is-inside-work-tree"],
            cwd=path_obj,
            check=False,
            timeout=15,
        )
    except GitError:
        return False
    return result.returncode == 0 and result.stdout.strip() == "true"


def resolve_commit(repo_path: str | Path, ref: str = "HEAD") -> str:
    result = _run(["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=repo_path)
    return result.stdout.strip()


def current_branch(repo_path: str | Path) -> str:
    result = _run(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_path)
    return result.stdout.strip()


def create_worktree(
    repo_path: str | Path,
    worktree_path: str | Path,
    branch: str,
    base_commit: str,
) -> Path:
    """在指定提交上创建新分支并检出到独立工作树。"""
    target = Path(worktree_path)
    if target.exists():
        raise GitError(f"工作树目录已存在: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    _run(
        ["worktree", "add", "-b", branch, str(target), base_commit],
        cwd=repo_path,
        timeout=180,
    )
    logger.info("已创建工作树 repo=%s branch=%s path=%s", repo_path, branch, target)
    return target


def delete_branch(repo_path: str | Path, branch: str | None) -> None:
    """删除分支（不存在时忽略）。"""
    if not branch:
        return
    _run(["branch", "-D", branch], cwd=repo_path, check=False)


def worktree_registered(repo_path: str | Path, worktree_path: str | Path) -> bool:
    result = _run(["worktree", "list", "--porcelain"], cwd=repo_path, check=False)
    if result.returncode != 0:
        return False
    target = Path(worktree_path).resolve()
    for line in result.stdout.splitlines():
        if line.startswith("worktree ") and Path(line[len("worktree ") :]).resolve() == target:
            return True
    return False


def remove_worktree(
    repo_path: str | Path,
    worktree_path: str | Path,
    branch: str | None = None,
) -> None:
    """移除工作树与分支，失败时兜底删除目录并 prune。"""
    target = Path(worktree_path)
    if target.exists() or worktree_registered(repo_path, target):
        result = _run(["worktree", "remove", "--force", str(target)], cwd=repo_path, check=False)
        if result.returncode != 0:
            logger.warning("git worktree remove 失败，尝试直接删除目录: %s", (result.stderr or "").strip())
            shutil.rmtree(target, ignore_errors=True)
    _run(["worktree", "prune"], cwd=repo_path, check=False)
    if branch:
        _run(["branch", "-D", branch], cwd=repo_path, check=False)
    logger.info("已清理工作树 branch=%s path=%s", branch, target)


def is_ignored(repo_path: str | Path, relative_path: str) -> bool:
    """判断相对路径是否被仓库 .gitignore 忽略（用于校验 local_files 安全）。"""
    try:
        result = _run(
            ["check-ignore", "-q", relative_path],
            cwd=repo_path,
            check=False,
            timeout=15,
        )
    except GitError:
        return False
    return result.returncode == 0


def changed_files(worktree_path: str | Path, base_commit: str) -> list[str]:
    """返回相对工作树的变更文件（已跟踪 diff + 未忽略的新文件）。"""
    tracked = _run(
        ["diff", "--name-only", "-z", base_commit], cwd=worktree_path
    ).stdout
    untracked = _run(
        ["ls-files", "--others", "--exclude-standard", "-z"], cwd=worktree_path
    ).stdout
    names = {item for item in (tracked + untracked).split("\0") if item}
    return sorted(path.replace("\\", "/") for path in names)


def diff_text(
    worktree_path: str | Path,
    base_commit: str,
    *,
    max_chars: int = 40000,
    max_untracked_chars: int = 20000,
) -> str:
    """构造给盲审模型看的变更内容（diff + 新增文件正文摘要）。"""
    parts: list[str] = []
    diff = _run(["diff", base_commit], cwd=worktree_path).stdout
    if diff:
        parts.append(diff)

    untracked = _run(
        ["ls-files", "--others", "--exclude-standard", "-z"], cwd=worktree_path
    ).stdout
    for relative in [item for item in untracked.split("\0") if item][:20]:
        file_path = Path(worktree_path) / relative
        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(content) > max_untracked_chars:
            content = content[:max_untracked_chars] + "\n...（文件内容已截断）"
        parts.append(f"\n=== 新增文件: {relative} ===\n{content}")

    text = "".join(parts)
    if not text.strip():
        return "（工作树无任何变更）"
    if len(text) > max_chars:
        text = text[:max_chars] + "\n...（diff 超长，已截断）"
    return text


def commit_all(worktree_path: str | Path, message: str) -> bool:
    """提交工作树内全部变更；无变更时返回 False。"""
    _run(["add", "-A"], cwd=worktree_path)
    status = _run(["status", "--porcelain"], cwd=worktree_path).stdout.strip()
    if not status:
        return False
    _run([*_IDENTITY, "commit", "-m", message], cwd=worktree_path, timeout=180)
    return True


def merge_branch(
    repo_path: str | Path,
    branch: str,
    *,
    message: str,
    expected_branch: str | None = None,
) -> str:
    """把任务分支 merge 回主工作树；失败时回滚 merge 状态。"""
    if expected_branch and expected_branch not in ("HEAD", ""):
        actual = current_branch(repo_path)
        if actual != expected_branch:
            raise GitError(
                f"主仓库当前分支为 {actual!r}，与配置的 default_branch={expected_branch!r} 不一致，拒绝自动合并"
            )
    dirty = _run(["status", "--porcelain", "-uno"], cwd=repo_path).stdout.strip()
    if dirty:
        raise GitError("主仓库存在未提交的已跟踪改动，拒绝自动合并")

    result = _run(
        [*_IDENTITY, "merge", "--no-ff", "--no-edit", "-m", message, branch],
        cwd=repo_path,
        timeout=300,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        _run(["merge", "--abort"], cwd=repo_path, check=False)
        raise GitError(f"合并分支 {branch} 失败: {detail}")
    return (result.stdout or "").strip() or "merged"
