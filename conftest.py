"""pytest 共享夹具与工具函数。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PASS_CMD = 'python -c "import sys; sys.exit(0)"'
FAIL_CMD = 'python -c "import sys; print(\'boom\'); sys.exit(1)"'
SLOW_CMD = 'python -c "import time; time.sleep(5)"'


def git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def init_repo(path: Path) -> Path:
    """初始化一个含单次提交的临时 Git 仓库。"""
    path.mkdir(parents=True, exist_ok=True)
    git(["init", "-b", "master"], path)
    git(["config", "user.name", "test"], path)
    git(["config", "user.email", "test@example.com"], path)
    (path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (path / "other.py").write_text("OTHER = 1\n", encoding="utf-8")
    tests_dir = path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_app.py").write_text(
        "from app import VALUE\n\n\ndef test_value():\n    assert VALUE == 1\n",
        encoding="utf-8",
    )
    git(["add", "-A"], path)
    git(["commit", "-m", "init"], path)
    return path


def make_spec(files: list[str], target: str = "把 VALUE 从 1 改成 2。") -> str:
    file_lines = "\n".join(f"- `{item}`" for item in files)
    return (
        "## 1. 改动目标\n"
        f"{target}\n\n"
        "## 2. 允许修改的文件白名单\n"
        f"{file_lines}\n\n"
        "## 3. 严禁触碰的约束与等价性要求\n"
        "不得修改白名单以外的任何文件；不得破坏现有公开接口与既有行为。\n\n"
        "## 4. 验收标准与测试要求\n"
        "本地测试命令必须通过，且 git diff 只包含白名单文件。\n"
    )


def write_config(
    root: Path,
    repo_path: Path,
    *,
    test_cmd: str = PASS_CMD,
    test_timeout_sec: int = 60,
    max_attempts: int = 2,
    max_auto: int = 2,
    exec_timeout_sec: int = 60,
    workbuddy_mode: str = "handoff",
    review_max_diff_chars: int = 4000,
    local_files: list[str] | None = None,
) -> Path:
    config_dir = root / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    repos = {
        "demo": {
            "path": str(repo_path),
            "default_branch": "master",
            "test_cmd": test_cmd,
            "test_timeout_sec": test_timeout_sec,
        }
    }
    if local_files is not None:
        repos["demo"]["local_files"] = local_files
    repos_file = config_dir / "repos.yaml"
    repos_file.write_text(
        yaml.safe_dump({"repos": repos}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    system = {
        "concurrency": {"max_auto": max_auto},
        "execution": {
            "exec_timeout_sec": exec_timeout_sec,
            "max_attempts": max_attempts,
        },
        "daemon": {"debounce_ms": 50},
        "review": {
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "timeout_sec": 5,
            "max_diff_chars": review_max_diff_chars,
        },
        "adapters": {
            "dsh": {
                "cmd_template": 'dsh headless "读取 {prompt_file} 并执行"',
                "env": {"DSH_PERMISSION_MODE": "danger-full-access"},
            },
            "antigravity": {},
            "workbuddy": {"mode": workbuddy_mode},
        },
    }
    (config_dir / "system.yaml").write_text(
        yaml.safe_dump(system, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return root


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return init_repo(tmp_path / "repo")


@pytest.fixture
def hub_config(tmp_path: Path, repo: Path):
    from core.config import HubConfig

    root = write_config(tmp_path / "hub", repo)
    config = HubConfig.load(root)
    config.paths.ensure_runtime_dirs()
    return config


@pytest.fixture
def service(hub_config):
    from core.notifier import Notifier
    from core.service import AgentHubService

    return AgentHubService(hub_config, notifier=Notifier(enabled=False))


def transition_to(store, task_id: str, target, **updates):
    """按乐观锁把任务推进到目标状态（测试中模拟守护进程）。"""
    task = store.load_task(task_id)
    return store.transition_task(
        task_id,
        target,
        expected_version=task.version,
        **updates,
    )
