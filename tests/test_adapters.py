"""执行器适配器测试：DSH 提示词/超时、HANDOFF 生成、WorkBuddy 分流。"""

from __future__ import annotations

from pathlib import Path

import pytest

import adapters.dsh_adapter as dsh_adapter_mod
import adapters.workbuddy_adapter as workbuddy_adapter_mod
from adapters import AntigravityAdapter, DshAdapter, WorkbuddyAdapter, create_adapter
from adapters.base import AdapterError
from core.config import AdapterConfig
from core.models import Task, TaskState
from core.notifier import Notifier
from core.process import ProcessResult
from conftest import make_spec

TASK_ID = "task-20260101-000000-abcdef"


class RecordingNotifier(Notifier):
    def __init__(self) -> None:
        super().__init__(enabled=False)
        self.notified: list[tuple[str, str]] = []
        self.copied: list[str] = []

    def notify(self, title: str, message: str) -> bool:
        self.notified.append((title, message))
        return True

    def copy(self, text: str) -> bool:
        self.copied.append(text)
        return True


def _task(hub_config, *, attempt: int = 1, last_feedback: str | None = None) -> Task:
    return Task(
        task_id=TASK_ID,
        repo_id="demo",
        title="示例任务",
        executor="dsh",
        allowed_files=["app.py"],
        spec_markdown=make_spec(["app.py"]),
        state=TaskState.DISPATCHING,
        attempt=attempt,
        max_attempts=2,
        last_feedback=last_feedback,
        branch=f"agenthub/{TASK_ID}",
        worktree_path=str(hub_config.paths.worktrees_dir / TASK_ID),
    )


def test_dsh_dispatch_writes_prompt_and_runs(monkeypatch, hub_config) -> None:
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs) -> ProcessResult:
        captured["command"] = command
        captured["cwd"] = kwargs["cwd"]
        captured["timeout"] = kwargs["timeout"]
        captured["env"] = kwargs["env"]
        return ProcessResult(
            exit_code=0,
            timed_out=False,
            log_path=Path(kwargs["log_path"]),
            output_tail="done",
            duration_sec=0.2,
        )

    monkeypatch.setattr(dsh_adapter_mod, "run_command", fake_run)
    task = _task(hub_config, last_feedback="上一轮测试失败，请修复")
    adapter = DshAdapter(
        hub_config.system.adapters["dsh"],
        hub_config.paths,
        exec_timeout_sec=17,
    )
    result = adapter.dispatch(task, hub_config.repos["demo"], task.worktree_path)

    assert result.state is TaskState.EXECUTING_AUTO
    prompt_path = hub_config.paths.prompt_file(TASK_ID, 1)
    prompt = prompt_path.read_text(encoding="utf-8")
    assert "第 1/2 次尝试" in prompt
    assert "`app.py`" in prompt
    assert "上一轮反馈" in prompt
    assert "上一轮测试失败，请修复" in prompt
    assert task.spec_markdown.strip() in prompt
    assert captured["command"].startswith("dsh headless")
    assert str(prompt_path) in captured["command"]
    assert captured["timeout"] == 17
    assert captured["cwd"] == Path(task.worktree_path)
    assert captured["env"]["DSH_PERMISSION_MODE"] == "danger-full-access"


def test_adapter_env_overrides_repo_env(monkeypatch, hub_config) -> None:
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs) -> ProcessResult:
        captured["env"] = kwargs["env"]
        return ProcessResult(
            exit_code=0,
            timed_out=False,
            log_path=Path(kwargs["log_path"]),
            output_tail="ok",
            duration_sec=0.1,
        )

    monkeypatch.setattr(dsh_adapter_mod, "run_command", fake_run)
    from core.config import RepoConfig

    settings = AdapterConfig(
        name="dsh",
        cmd_template="dsh headless {prompt_file}",
        env={"MODE": "adapter", "EXTRA": "adapter"},
    )
    repo = RepoConfig(
        repo_id="demo",
        path=hub_config.repos["demo"].path,
        env={"MODE": "repo", "REPO_ONLY": "repo"},
    )
    adapter = DshAdapter(settings, hub_config.paths)
    task = _task(hub_config)
    adapter.dispatch(task, repo, task.worktree_path)
    assert captured["env"]["MODE"] == "adapter"
    assert captured["env"]["EXTRA"] == "adapter"
    assert captured["env"]["REPO_ONLY"] == "repo"


def test_dsh_timeout_raises(monkeypatch, hub_config) -> None:
    def fake_run(command, **kwargs) -> ProcessResult:
        return ProcessResult(
            exit_code=None,
            timed_out=True,
            log_path=Path(kwargs["log_path"]),
            output_tail="",
            duration_sec=60.0,
        )

    monkeypatch.setattr(dsh_adapter_mod, "run_command", fake_run)
    adapter = DshAdapter(
        hub_config.system.adapters["dsh"],
        hub_config.paths,
        exec_timeout_sec=60,
    )
    task = _task(hub_config)
    with pytest.raises(AdapterError, match="超时"):
        adapter.dispatch(task, hub_config.repos["demo"], task.worktree_path)


def test_dsh_nonzero_exit_raises(monkeypatch, hub_config) -> None:
    def fake_run(command, **kwargs) -> ProcessResult:
        return ProcessResult(
            exit_code=3,
            timed_out=False,
            log_path=Path(kwargs["log_path"]),
            output_tail="error",
            duration_sec=0.1,
        )

    monkeypatch.setattr(dsh_adapter_mod, "run_command", fake_run)
    adapter = DshAdapter(hub_config.system.adapters["dsh"], hub_config.paths)
    task = _task(hub_config)
    with pytest.raises(AdapterError, match="exit_code=3"):
        adapter.dispatch(task, hub_config.repos["demo"], task.worktree_path)


def test_antigravity_generates_handoff(hub_config, tmp_path) -> None:
    notifier = RecordingNotifier()
    adapter = AntigravityAdapter(
        hub_config.system.adapters["antigravity"],
        hub_config.paths,
        notifier=notifier,
    )
    task = _task(hub_config)
    worktree = tmp_path / "wt-antigravity"
    worktree.mkdir()
    result = adapter.dispatch(task, hub_config.repos["demo"], worktree)

    assert result.state is TaskState.WAITING_HANDOFF
    handoff = worktree / "HANDOFF.md"
    assert handoff.exists()
    content = handoff.read_text(encoding="utf-8")
    assert TASK_ID in content
    assert "`app.py`" in content
    assert "允许修改的文件白名单" in content
    assert "严禁越界" in content
    assert task.spec_markdown.strip() in content
    assert "python -c" in content  # 仓库测试命令
    assert notifier.copied == [str(handoff)]
    assert notifier.notified and "热交接" in notifier.notified[0][0]


def test_workbuddy_handoff_mode(hub_config, tmp_path) -> None:
    notifier = RecordingNotifier()
    adapter = WorkbuddyAdapter(
        hub_config.system.adapters["workbuddy"],
        hub_config.paths,
        notifier=notifier,
    )
    assert adapter.mode == "handoff"
    task = _task(hub_config)
    worktree = tmp_path / "wt-workbuddy"
    worktree.mkdir()
    result = adapter.dispatch(task, hub_config.repos["demo"], worktree)
    assert result.state is TaskState.WAITING_HANDOFF
    assert result.detail["mode"] == "handoff"
    assert (worktree / "HANDOFF.md").exists()
    assert notifier.copied


def test_workbuddy_auto_mode_runs_process(monkeypatch, hub_config) -> None:
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs) -> ProcessResult:
        captured["command"] = command
        return ProcessResult(
            exit_code=0,
            timed_out=False,
            log_path=Path(kwargs["log_path"]),
            output_tail="ok",
            duration_sec=0.1,
        )

    monkeypatch.setattr(workbuddy_adapter_mod, "run_command", fake_run)
    settings = AdapterConfig(
        name="workbuddy",
        mode="auto",
        cmd_template='workbuddy --cwd "{worktree_path}" --prompt-file "{prompt_file}"',
    )
    adapter = WorkbuddyAdapter(settings, hub_config.paths)
    task = _task(hub_config)
    result = adapter.dispatch(task, hub_config.repos["demo"], task.worktree_path)
    assert result.state is TaskState.EXECUTING_AUTO
    assert result.detail["mode"] == "auto"
    assert "workbuddy --cwd" in captured["command"]


def test_workbuddy_unknown_mode_raises(hub_config) -> None:
    adapter = WorkbuddyAdapter(
        AdapterConfig(name="workbuddy", mode="bogus"),
        hub_config.paths,
    )
    task = _task(hub_config)
    with pytest.raises(AdapterError, match="mode"):
        adapter.dispatch(task, hub_config.repos["demo"], task.worktree_path)


def test_render_command_unknown_placeholder(hub_config) -> None:
    adapter = DshAdapter(
        AdapterConfig(name="dsh", cmd_template="dsh {no_such_placeholder}"),
        hub_config.paths,
    )
    task = _task(hub_config)
    with pytest.raises(AdapterError, match="未知占位符"):
        adapter.dispatch(task, hub_config.repos["demo"], task.worktree_path)


def test_create_adapter_factory(hub_config) -> None:
    notifier = RecordingNotifier()
    assert isinstance(create_adapter("dsh", hub_config, hub_config.paths, notifier), DshAdapter)
    assert isinstance(
        create_adapter("antigravity", hub_config, hub_config.paths, notifier),
        AntigravityAdapter,
    )
    assert isinstance(
        create_adapter("workbuddy", hub_config, hub_config.paths, notifier),
        WorkbuddyAdapter,
    )
