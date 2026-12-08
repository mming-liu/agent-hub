"""守护进程端到端测试：正常路径、熔断路径、崩溃恢复与防抖队列。"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml

from adapters.base import AdapterError, DispatchResult
from conftest import FAIL_CMD, PASS_CMD, git, make_spec, transition_to, write_config
from core.config import HubConfig
from core.daemon import Daemon, DebouncedTaskQueue
from core.gate import LocalGate
from core.models import TaskState
from core.notifier import Notifier
from core.reviewer import ReviewResult
from core.service import AgentHubService
from core.state_store import StateStore


class RecordingNotifier(Notifier):
    def __init__(self) -> None:
        super().__init__(enabled=False)
        self.events: list[tuple[str, str]] = []

    def notify(self, title: str, message: str) -> bool:
        self.events.append((title, message))
        return True


class FakeAdapter:
    """在允许的文件白名单里写入改动，模拟执行器完成工作。"""

    def __init__(self, calls: list | None = None, *, fail: bool = False, observe=None) -> None:
        self.calls: list[tuple[str, int]] = calls if calls is not None else []
        self.fail = fail
        self.observe = observe

    def dispatch(self, task, repo, worktree_path) -> DispatchResult:
        self.calls.append((task.task_id, task.attempt))
        if self.observe is not None:
            self.observe(worktree_path)
        if self.fail:
            raise AdapterError("模拟执行器崩溃")
        (Path(worktree_path) / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        return DispatchResult(state=TaskState.EXECUTING_AUTO)


class FakeReviewer:
    def __init__(self, results: list[ReviewResult] | None = None) -> None:
        self.results = list(results or [])
        self.calls = 0

    def review(self, task, repo, worktree_path, gate_result=None) -> ReviewResult:
        self.calls += 1
        if self.results:
            return self.results.pop(0)
        return ReviewResult(passed=True, severity="none", summary="默认通过")


def _submit(service: AgentHubService, **overrides) -> str:
    kwargs = {
        "repo_id": "demo",
        "title": "守护进程流程任务",
        "executor": "dsh",
        "allowed_files": ["app.py"],
        "spec_markdown": make_spec(["app.py"]),
    }
    kwargs.update(overrides)
    result = service.submit_task(**kwargs)  # type: ignore[arg-type]
    assert result["ok"], result
    return result["task_id"]


def _make_daemon(
    config: HubConfig,
    *,
    adapter: FakeAdapter | None = None,
    reviewer: FakeReviewer | None = None,
    store: StateStore | None = None,
) -> Daemon:
    return Daemon(
        config,
        store=store,
        notifier=RecordingNotifier(),
        gate=LocalGate(config.paths),
        reviewer=reviewer or FakeReviewer(),
        adapter_factory=lambda executor: adapter or FakeAdapter(),
    )


def test_config_reload_picks_up_new_repo_without_restart(tmp_path, repo) -> None:
    """改 repos.yaml 后，守护进程不重启也能解析新仓库（原先是「未知 repo_id」熔断）。"""
    root = write_config(tmp_path / "hub-reload", repo)
    config = HubConfig.load(root)
    config.paths.ensure_runtime_dirs()
    daemon = _make_daemon(config)
    assert set(daemon.config.repos) == {"demo"}
    assert daemon.reload_config_if_changed() is False

    repos_file = config.paths.repos_file
    payload = yaml.safe_load(repos_file.read_text(encoding="utf-8"))
    payload["repos"]["second"] = dict(payload["repos"]["demo"])
    repos_file.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")

    assert daemon.reload_config_if_changed() is True
    assert set(daemon.config.repos) == {"demo", "second"}
    assert daemon.config.repo("second").repo_id == "second"
    assert daemon.reload_config_if_changed() is False


def test_broken_config_keeps_previous_repos(tmp_path, repo) -> None:
    """配置写坏时不崩：沿用旧配置，只记日志。"""
    root = write_config(tmp_path / "hub-reload-broken", repo)
    config = HubConfig.load(root)
    config.paths.ensure_runtime_dirs()
    daemon = _make_daemon(config)

    config.paths.repos_file.write_text("repos: [", encoding="utf-8")

    assert daemon.reload_config_if_changed() is False
    assert set(daemon.config.repos) == {"demo"}


def test_normal_flow_from_pending_to_done(hub_config, service) -> None:
    adapter = FakeAdapter()
    reviewer = FakeReviewer([ReviewResult(passed=True, severity="none", summary="审查通过")])
    daemon = _make_daemon(hub_config, adapter=adapter, reviewer=reviewer)
    task_id = _submit(service)

    assert service.approve_task(task_id)["ok"]
    state = daemon.process_task(task_id)
    assert state is TaskState.READY_TO_MERGE
    assert len(adapter.calls) == 1
    assert reviewer.calls == 1

    task = daemon.store.load_task(task_id)
    assert task.worktree_path and Path(task.worktree_path).is_dir()
    assert task.branch == f"agenthub/{task_id}"
    assert task.gate and task.gate["passed"] is True
    assert task.review and task.review["passed"] is True
    # 尚未批准合并，主仓库保持原样
    assert Path(hub_config.repos["demo"].path, "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    assert service.approve_task(task_id)["ok"]
    state = daemon.process_task(task_id)
    assert state is TaskState.DONE

    task = daemon.store.load_task(task_id)
    assert task.finished_at
    assert not Path(task.worktree_path).exists()
    assert Path(hub_config.repos["demo"].path, "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    branches = git(["branch", "--list"], hub_config.repos["demo"].path).stdout
    assert task.branch not in branches
    assert not any(hub_config.paths.worktrees_dir.iterdir())


def test_circuit_breaker_after_gate_failures(tmp_path, repo) -> None:
    root = write_config(tmp_path / "hub-gate-fail", repo, test_cmd=FAIL_CMD, max_attempts=2)
    config = HubConfig.load(root)
    config.paths.ensure_runtime_dirs()
    store = StateStore(config.paths)
    service = AgentHubService(config, store=store, notifier=Notifier(enabled=False))

    adapter = FakeAdapter([])
    daemon = _make_daemon(config, adapter=adapter, reviewer=FakeReviewer(), store=store)
    task_id = _submit(service)
    assert service.approve_task(task_id)["ok"]

    state = daemon.process_task(task_id)
    assert state is TaskState.BLOCKED
    assert [attempt for _, attempt in adapter.calls] == [1, 2]

    task = store.load_task(task_id)
    assert task.state is TaskState.BLOCKED
    assert task.attempt == 2
    assert task.error and "熔断" in task.error
    assert task.last_feedback and "本地门禁失败" in task.last_feedback

    # 再次处理不会触发第 3 次执行
    assert daemon.process_task(task_id) is TaskState.BLOCKED
    assert len(adapter.calls) == 2


def test_circuit_breaker_after_review_failures(tmp_path, repo) -> None:
    root = write_config(tmp_path / "hub-review-fail", repo, test_cmd=PASS_CMD, max_attempts=2)
    config = HubConfig.load(root)
    config.paths.ensure_runtime_dirs()
    store = StateStore(config.paths)
    service = AgentHubService(config, store=store, notifier=Notifier(enabled=False))

    adapter = FakeAdapter([])
    reviewer = FakeReviewer(
        [
            ReviewResult(passed=False, severity="high", summary="第一次审查不通过"),
            ReviewResult(passed=False, severity="high", summary="第二次审查不通过"),
        ]
    )
    daemon = _make_daemon(config, adapter=adapter, reviewer=reviewer, store=store)
    task_id = _submit(service)
    assert service.approve_task(task_id)["ok"]

    state = daemon.process_task(task_id)
    assert state is TaskState.BLOCKED
    assert len(adapter.calls) == 2
    assert reviewer.calls == 2
    task = store.load_task(task_id)
    assert task.error and "AI 盲审" in task.last_feedback


def test_adapter_failure_retries_then_blocks(hub_config, service) -> None:
    adapter = FakeAdapter(fail=True)
    daemon = _make_daemon(hub_config, adapter=adapter)
    task_id = _submit(service)
    assert service.approve_task(task_id)["ok"]

    assert daemon.process_task(task_id) is TaskState.BLOCKED
    assert [attempt for _, attempt in adapter.calls] == [1, 2]
    task = daemon.store.load_task(task_id)
    assert task.last_feedback and "执行失败" in task.last_feedback


def test_local_ignored_files_synced_into_worktree(tmp_path, repo) -> None:
    (repo / ".gitignore").write_text(".env.keys\n", encoding="utf-8")
    git(["add", ".gitignore"], repo)
    git(["commit", "-m", "ignore local env"], repo)
    (repo / ".env.keys").write_text("SECRET_KEY=1\n", encoding="utf-8")

    root = write_config(
        tmp_path / "hub-local-files",
        repo,
        local_files=[".env.keys"],
    )
    config = HubConfig.load(root)
    config.paths.ensure_runtime_dirs()
    store = StateStore(config.paths)
    service = AgentHubService(config, store=store, notifier=Notifier(enabled=False))

    observed: dict[str, object] = {}

    def observe(worktree_path) -> None:
        env_file = Path(worktree_path) / ".env.keys"
        observed["exists"] = env_file.exists()
        observed["content"] = env_file.read_text(encoding="utf-8") if env_file.exists() else None

    adapter = FakeAdapter(observe=observe)
    daemon = _make_daemon(config, adapter=adapter, reviewer=FakeReviewer(), store=store)
    task_id = _submit(service)
    assert service.approve_task(task_id)["ok"]
    assert daemon.process_task(task_id) is TaskState.READY_TO_MERGE
    assert observed["exists"] is True
    assert observed["content"] == "SECRET_KEY=1\n"


def test_local_files_must_be_gitignored(tmp_path, repo) -> None:
    (repo / ".env.keys").write_text("SECRET_KEY=1\n", encoding="utf-8")

    root = write_config(
        tmp_path / "hub-local-files-bad",
        repo,
        local_files=[".env.keys"],
    )
    config = HubConfig.load(root)
    config.paths.ensure_runtime_dirs()
    store = StateStore(config.paths)
    service = AgentHubService(config, store=store, notifier=Notifier(enabled=False))
    daemon = _make_daemon(config, reviewer=FakeReviewer(), store=store)

    task_id = _submit(service)
    assert service.approve_task(task_id)["ok"]
    assert daemon.process_task(task_id) is TaskState.BLOCKED
    task = store.load_task(task_id)
    assert task.error and "local_files" in task.error


def test_recover_requeues_and_blocks_interrupted_tasks(hub_config, service) -> None:
    daemon = _make_daemon(hub_config)
    store = daemon.store

    queued = _submit(service)
    assert service.approve_task(queued)["ok"]

    dispatching = _submit(service, title="派发中断")
    assert service.approve_task(dispatching)["ok"]
    transition_to(store, dispatching, TaskState.DISPATCHING)

    executing = _submit(service, title="执行中断")
    assert service.approve_task(executing)["ok"]
    transition_to(store, executing, TaskState.DISPATCHING)
    transition_to(store, executing, TaskState.EXECUTING_AUTO)

    local_gate = _submit(service, title="门禁中断")
    assert service.approve_task(local_gate)["ok"]
    transition_to(store, local_gate, TaskState.DISPATCHING)
    transition_to(store, local_gate, TaskState.EXECUTING_AUTO)
    transition_to(store, local_gate, TaskState.LOCAL_GATE)

    waiting = _submit(service, title="热交接等待")
    assert service.approve_task(waiting)["ok"]
    transition_to(store, waiting, TaskState.DISPATCHING)
    transition_to(store, waiting, TaskState.WAITING_HANDOFF)

    resume = daemon.recover()
    assert set(resume) == {queued, local_gate}
    assert store.load_task(dispatching).state is TaskState.BLOCKED
    assert store.load_task(executing).state is TaskState.BLOCKED
    assert store.load_task(waiting).state is TaskState.WAITING_HANDOFF
    blocked = store.load_task(executing)
    assert blocked.error and "异常中断" in blocked.error


def test_debounced_queue_deduplicates_and_waits() -> None:
    queue = DebouncedTaskQueue(delay_sec=0.1)
    queue.add("task-a")
    queue.add("task-a")
    queue.add("task-b")
    assert queue.pending_count == 2

    started = time.monotonic()
    ready = queue.drain_ready()
    elapsed = time.monotonic() - started
    assert set(ready) == {"task-a", "task-b"}
    assert elapsed >= 0.05
    assert queue.pending_count == 0

    queue.add("task-c")
    assert queue.drain_now() == ["task-c"]


def test_daemon_start_and_stop(hub_config) -> None:
    daemon = _make_daemon(hub_config)
    daemon.start()
    try:
        assert (hub_config.paths.state_dir).exists()
    finally:
        daemon.stop()


def test_instance_lock_prevents_duplicate_daemons(hub_config) -> None:
    from core.daemon import acquire_instance_lock

    first = acquire_instance_lock(hub_config.paths)
    assert first is not None
    try:
        assert acquire_instance_lock(hub_config.paths) is None
    finally:
        first.release()

    second = acquire_instance_lock(hub_config.paths)
    assert second is not None
    second.release()
