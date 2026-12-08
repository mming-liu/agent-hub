"""watchdog 事件守护进程：驱动完整任务状态机。

职责：
- 监听 ``state/**/meta.json`` 变更，经防抖队列交给线程池处理；
- 通过 ``state_store.transition_task`` 的乐观锁保证同一任务不会被重复推进；
- 串起 QUEUED → DISPATCHING → EXECUTING_AUTO / WAITING_HANDOFF → LOCAL_GATE
  → AI_REVIEW → READY_TO_MERGE → MERGING → DONE 全流程；
- 达到 ``max_attempts`` 后熔断为 BLOCKED；
- 启动时执行崩溃恢复扫描。
"""

from __future__ import annotations

import argparse
import logging
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from filelock import FileLock, Timeout

from adapters import BaseAdapter, create_adapter
from adapters.base import AdapterError
from core.config import HubConfig, review_api_key
from core.gate import GateResult, LocalGate
from core.git_ops import (
    GitError,
    commit_all,
    create_worktree,
    delete_branch,
    is_git_repo,
    is_ignored,
    merge_branch,
    remove_worktree,
    resolve_commit,
)
from core.logging_setup import setup_logging
from core.models import IDLE_STATES, Task, TaskState
from core.notifier import Notifier
from core.paths import HubPaths
from core.reviewer import ReviewResult, Reviewer
from core.state_store import (
    IllegalTransition,
    StateStore,
    StateStoreError,
    TaskNotFound,
    VersionMismatch,
)

logger = logging.getLogger(__name__)

MAX_STEPS_PER_TASK = 50
AdapterFactory = Callable[[str], BaseAdapter]


def _brief(text: str, limit: int = 500) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class DebouncedTaskQueue:
    """线程安全防抖队列：最后一次 add 后静默 delay 秒才交付 task_id。"""

    def __init__(self, delay_sec: float = 0.5) -> None:
        self.delay_sec = max(delay_sec, 0.0)
        self._condition = threading.Condition()
        self._pending: list[str] = []
        self._last_add = 0.0
        self._closed = False

    def add(self, task_id: str) -> None:
        with self._condition:
            if task_id not in self._pending:
                self._pending.append(task_id)
            self._last_add = time.monotonic()
            self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    @property
    def pending_count(self) -> int:
        with self._condition:
            return len(self._pending)

    def drain_ready(self, stop_event: threading.Event | None = None) -> list[str]:
        """阻塞到防抖窗口结束，返回并清空待处理 task_id（停止时返回空列表）。"""
        with self._condition:
            while True:
                if self._closed:
                    return []
                if stop_event is not None and stop_event.is_set():
                    return []
                if not self._pending:
                    self._condition.wait(0.5)
                    continue
                remaining = self.delay_sec - (time.monotonic() - self._last_add)
                if remaining > 0:
                    self._condition.wait(min(remaining, 0.5))
                    continue
                items = self._pending
                self._pending = []
                return items

    def drain_now(self) -> list[str]:
        """测试用：立即取出全部待处理 task_id。"""
        with self._condition:
            items = self._pending
            self._pending = []
            return items


class MetaFileHandler(FileSystemEventHandler):
    """只关心 state/<task_id>/meta.json 的写入事件。"""

    def __init__(self, callback: Callable[[str], None]) -> None:
        self._callback = callback

    def _maybe(self, path: str) -> None:
        meta_path = Path(path)
        if meta_path.name != "meta.json":
            return
        task_id = meta_path.parent.name
        try:
            HubPaths.validate_task_id(task_id)
        except ValueError:
            return
        self._callback(task_id)

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._maybe(str(event.src_path))

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._maybe(str(event.src_path))

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._maybe(str(event.dest_path))


class Daemon:
    def __init__(
        self,
        config: HubConfig,
        *,
        store: StateStore | None = None,
        gate: LocalGate | None = None,
        reviewer: Reviewer | None = None,
        notifier: Notifier | None = None,
        adapter_factory: AdapterFactory | None = None,
    ) -> None:
        self.config = config
        self.paths = config.paths
        self.store = store or StateStore(self.paths)
        self.notifier = notifier or Notifier()
        self.gate = gate or LocalGate(self.paths)
        self.reviewer = reviewer or Reviewer(self.paths, config)
        self.adapter_factory: AdapterFactory = adapter_factory or self._default_adapter
        self.queue = DebouncedTaskQueue(config.system.debounce_ms / 1000.0)
        self._inflight: set[str] = set()
        self._lock = threading.Lock()
        self._pool: ThreadPoolExecutor | None = None
        self._observer: Observer | None = None
        self._stop = threading.Event()
        # 配置热加载：repos.yaml / system.yaml 变更后无需重启守护进程。
        self._config_sig = self._config_signature()
        self._config_lock = threading.Lock()
        self._reviewer_injected = reviewer is not None

    # ------------------------------------------------------------------ 组装
    def _default_adapter(self, executor: str) -> BaseAdapter:
        return create_adapter(executor, self.config, self.paths, self.notifier)

    # ------------------------------------------------------------------ 配置热加载
    def _config_signature(self) -> tuple[int, int]:
        """(repos.yaml, system.yaml) 的修改时间戳，用于判断配置是否需要重载。"""

        def _stamp(path: Path) -> int:
            try:
                return path.stat().st_mtime_ns
            except OSError:
                return 0

        return (_stamp(self.config.paths.repos_file), _stamp(self.config.paths.system_file))

    def reload_config_if_changed(self) -> bool:
        """配置文件变更时重载 HubConfig，返回是否发生了重载。

        守护进程原先只在 ``main()`` 里加载一次配置：改了 repos.yaml 后，MCP Server
        （每次调用都是新进程）能看到新仓库，守护进程却还拿着旧清单，派单 1.5 秒后
        被熔断成「未知 repo_id」。这里在推进任务前比对时间戳，变了就重载。
        配置写坏时保留旧配置继续服务，只记日志，不让整个守护进程停摆。
        """
        signature = self._config_signature()
        if signature == self._config_sig:
            return False
        with self._config_lock:
            if signature == self._config_sig:  # 并发的另一个线程已经重载过
                return False
            root = self.config.paths.root
            try:
                new_config = HubConfig.load(root)
            except Exception:  # noqa: BLE001 - 配置写坏时沿用旧配置
                logger.exception("配置热重载失败，继续沿用启动时的配置 root=%s", root)
                self._config_sig = signature
                return False
            old_repos = set(self.config.repos)
            new_repos = set(new_config.repos)
            if new_config.system.max_auto != self.config.system.max_auto:
                logger.warning(
                    "并发上限 max_auto 由 %s 改为 %s，需重启守护进程才生效",
                    self.config.system.max_auto,
                    new_config.system.max_auto,
                )
            self.config = new_config
            self.paths = new_config.paths
            if not self._reviewer_injected:
                self.reviewer = Reviewer(self.paths, new_config)
            self._config_sig = signature
            logger.info(
                "配置已热重载 repos=%s 新增=%s 移除=%s",
                ", ".join(sorted(new_repos)) or "-",
                ", ".join(sorted(new_repos - old_repos)) or "-",
                ", ".join(sorted(old_repos - new_repos)) or "-",
            )
            return True

    # ------------------------------------------------------------------ 崩溃恢复
    def recover(self) -> list[str]:
        """扫描遗留任务：可安全重排的重新排队，异常中断的熔断。"""
        resume: list[str] = []
        for task in self.store.list_tasks():
            if task.state in (TaskState.QUEUED, TaskState.LOCAL_GATE, TaskState.AI_REVIEW):
                logger.info(
                    "崩溃恢复：任务重新排队 task_id=%s state=%s",
                    task.task_id,
                    task.state.value,
                )
                resume.append(task.task_id)
            elif task.state in (
                TaskState.DISPATCHING,
                TaskState.EXECUTING_AUTO,
                TaskState.MERGING,
            ):
                reason = (
                    f"守护进程启动时发现任务停留在 {task.state.value}，"
                    "判定为异常中断，已熔断等待人工处理"
                )
                logger.warning("崩溃恢复：%s task_id=%s", reason, task.task_id)
                self._block(task, reason)
        return sorted(resume)

    # ------------------------------------------------------------------ 事件入口
    def enqueue(self, task_id: str) -> None:
        self.queue.add(task_id)

    def start(self) -> list[str]:
        self.paths.ensure_runtime_dirs()
        self._pool = ThreadPoolExecutor(
            max_workers=self.config.system.max_auto,
            thread_name_prefix="agent-hub",
        )
        recovered = self.recover()
        for task_id in recovered:
            self.queue.add(task_id)
        observer = Observer()
        observer.schedule(MetaFileHandler(self.queue.add), str(self.paths.state_dir), recursive=True)
        observer.daemon = True
        observer.start()
        self._observer = observer
        logger.info(
            "守护进程已启动 root=%s state_dir=%s max_auto=%s 恢复任务数=%s",
            self.paths.root,
            self.paths.state_dir,
            self.config.system.max_auto,
            len(recovered),
        )
        return recovered

    def stop(self) -> None:
        self._stop.set()
        self.queue.close()

    def run_forever(self) -> None:
        self.start()
        try:
            while not self._stop.is_set():
                task_ids = self.queue.drain_ready(self._stop)
                for task_id in task_ids:
                    self._submit(task_id)
        finally:
            self.stop()
            if self._observer is not None:
                self._observer.stop()
                self._observer.join(timeout=5)
                self._observer = None
            if self._pool is not None:
                self._pool.shutdown(wait=False, cancel_futures=True)
                self._pool = None
            logger.info("守护进程已停止")

    def _submit(self, task_id: str) -> None:
        with self._lock:
            if task_id in self._inflight:
                return
            self._inflight.add(task_id)
        pool = self._pool
        if pool is None:
            with self._lock:
                self._inflight.discard(task_id)
            return
        try:
            pool.submit(self._run_task, task_id)
        except RuntimeError:  # 线程池已关闭
            with self._lock:
                self._inflight.discard(task_id)

    def _run_task(self, task_id: str) -> None:
        try:
            self.process_task(task_id)
        except TaskNotFound:
            logger.warning("任务不存在，跳过 task_id=%s", task_id)
        except Exception:  # noqa: BLE001 - 后台线程兜底
            logger.exception("处理任务异常 task_id=%s", task_id)
        finally:
            with self._lock:
                self._inflight.discard(task_id)

    # ------------------------------------------------------------------ 状态机
    def process_task(self, task_id: str) -> TaskState:
        """在单次调用内尽可能推进任务，直到进入等待态或终结态。"""
        self.reload_config_if_changed()
        for _ in range(MAX_STEPS_PER_TASK):
            task = self.store.load_task(task_id)
            state = task.state
            if state in IDLE_STATES:
                return state
            try:
                if state is TaskState.QUEUED:
                    self._dispatch(task)
                elif state in (TaskState.EXECUTING_AUTO, TaskState.LOCAL_GATE):
                    self._run_gate(task)
                elif state is TaskState.AI_REVIEW:
                    self._run_review(task)
                elif state is TaskState.MERGING:
                    self._merge(task)
                else:
                    logger.debug("任务处于等待态 task_id=%s state=%s", task_id, state.value)
                    return state
            except (VersionMismatch, IllegalTransition) as exc:
                logger.warning("状态冲突，结束本轮 task_id=%s: %s", task_id, exc)
                return self.store.load_task(task_id).state
            except StateStoreError as exc:
                logger.error("状态存储异常，结束本轮 task_id=%s: %s", task_id, exc)
                return self.store.load_task(task_id).state
            except Exception as exc:  # noqa: BLE001 - 未知异常一律熔断避免死循环
                logger.exception("任务处理异常，进入熔断 task_id=%s", task_id)
                self._block_safe(task_id, f"守护进程处理异常: {exc}")
                return TaskState.BLOCKED
        logger.warning("单轮处理步数超过上限 task_id=%s", task_id)
        return self.store.load_task(task_id).state

    # ------------------------------------------------------------------ 各阶段
    def _dispatch(self, task: Task) -> None:
        repo = self.config.repo(task.repo_id)
        if not repo.enabled:
            self._block(task, f"仓库 {repo.repo_id} 已禁用，无法派发")
            return

        attempt = task.attempt + 1
        try:
            task = self.store.transition_task(
                task.task_id,
                TaskState.DISPATCHING,
                expected_version=task.version,
                attempt=attempt,
                reason=f"第 {attempt} 次派发",
            )
        except (VersionMismatch, IllegalTransition):
            raise

        try:
            task, worktree = self._ensure_worktree(task, repo)
        except GitError as exc:
            logger.error("准备工作树失败 task_id=%s: %s", task.task_id, exc)
            self._block(task, f"准备工作树失败: {exc}")
            return

        try:
            adapter = self.adapter_factory(task.executor)
            result = adapter.dispatch(task, repo, worktree)
        except AdapterError as exc:
            logger.warning("执行器派发失败 task_id=%s: %s", task.task_id, exc)
            self._handle_failure(task.task_id, f"执行失败：{exc}")
            return
        except Exception as exc:  # noqa: BLE001 - 适配器异常也走返工/熔断
            logger.exception("执行器派发异常 task_id=%s", task.task_id)
            self._handle_failure(task.task_id, f"执行异常：{exc}")
            return

        logger.info(
            "派发完成 task_id=%s executor=%s 下一状态=%s",
            task.task_id,
            task.executor,
            result.state.value,
        )
        self.store.transition_task(
            task.task_id,
            result.state,
            expected_version=task.version,
            reason=f"执行器 {task.executor} 派发完成",
        )

    def _ensure_worktree(self, task: Task, repo: Any) -> tuple[Task, Path]:
        if task.worktree_path:
            existing = Path(task.worktree_path)
            if existing.exists() and is_git_repo(existing):
                self._sync_local_files(repo, existing)
                return task, existing
            logger.warning(
                "任务工作树丢失，尝试重建 task_id=%s path=%s", task.task_id, existing
            )
            remove_worktree(repo.path, existing, task.branch)
            task = self.store.update_task(
                task.task_id,
                expected_version=task.version,
                worktree_path=None,
                branch=None,
            )

        if not is_git_repo(repo.path):
            raise GitError(f"目标仓库不是 Git 仓库: {repo.path}")

        base_ref = repo.default_branch or "HEAD"
        base_commit = resolve_commit(repo.path, base_ref)
        branch = f"agenthub/{task.task_id}"
        worktree = self.paths.worktree_path(task.task_id)
        delete_branch(repo.path, branch)
        create_worktree(repo.path, worktree, branch, base_commit)
        self._sync_local_files(repo, worktree)
        updated = self.store.update_task(
            task.task_id,
            expected_version=task.version,
            branch=branch,
            worktree_path=str(worktree),
            base_ref=base_ref,
            base_commit=base_commit,
        )
        return updated, worktree

    def _sync_local_files(self, repo: Any, worktree: Path) -> None:
        """把主仓库的本地忽略文件（如 .env.keys）同步到 worktree。

        门禁测试可能在干净检出里读取这些文件；同时强制它们必须是仓库忽略文件，
        避免被 commit_all 提交或触发白名单越界。
        """
        for relative in getattr(repo, "local_files", ()) or ():
            source = Path(repo.path) / relative
            if not source.is_file():
                logger.debug("local_files 源文件不存在，跳过: %s", source)
                continue
            if not is_ignored(worktree, relative):
                raise GitError(
                    f"local_files 必须是仓库忽略文件（否则可能被提交）: {relative}"
                )
            target = worktree / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            logger.info("已同步本地忽略文件到工作树: %s", relative)


    def _run_gate(self, task: Task) -> None:
        if task.state is TaskState.EXECUTING_AUTO:
            task = self.store.transition_task(
                task.task_id,
                TaskState.LOCAL_GATE,
                expected_version=task.version,
                reason="自动执行完成，进入本地门禁",
            )
        repo = self.config.repo(task.repo_id)
        if not task.worktree_path or not task.base_commit:
            self._block(task, "任务缺少工作树或基线提交，无法执行本地门禁")
            return
        result = self.gate.run(task, repo, task.worktree_path, task.base_commit)
        payload = result.to_dict()
        if result.passed:
            self.store.transition_task(
                task.task_id,
                TaskState.AI_REVIEW,
                expected_version=task.version,
                reason="本地门禁通过",
                gate=payload,
            )
            return
        self._handle_failure(
            task.task_id,
            self._gate_feedback(result),
            updates={"gate": payload},
        )

    def _run_review(self, task: Task) -> None:
        repo = self.config.repo(task.repo_id)
        if not task.worktree_path or not task.base_commit:
            self._block(task, "任务缺少工作树或基线提交，无法执行 AI 盲审")
            return
        gate_result: GateResult | None = None
        if task.gate:
            try:
                gate_result = GateResult(**task.gate)
            except TypeError:
                gate_result = None
        review: ReviewResult = self.reviewer.review(
            task, repo, task.worktree_path, gate_result
        )
        payload = review.to_dict()
        if review.passed:
            self.store.transition_task(
                task.task_id,
                TaskState.READY_TO_MERGE,
                expected_version=task.version,
                reason="AI 盲审通过",
                review=payload,
            )
            self.notifier.notify(
                "Agent Hub：待合并",
                f"任务 {task.task_id} 已通过本地门禁与 AI 盲审，等待 approve_task 合并。",
            )
            return
        self._handle_failure(
            task.task_id,
            self._review_feedback(review),
            updates={"review": payload},
        )

    def _merge(self, task: Task) -> None:
        repo = self.config.repo(task.repo_id)
        if not task.worktree_path or not task.branch:
            self._block(task, "任务缺少工作树或分支信息，无法合并")
            return
        worktree = Path(task.worktree_path)
        if not worktree.exists():
            self._block(task, f"工作树不存在，无法合并: {worktree}")
            return

        handoff = worktree / "HANDOFF.md"
        if handoff.exists():
            handoff.unlink()

        try:
            committed = commit_all(
                worktree,
                f"agent-hub: {task.title} ({task.task_id})",
            )
        except GitError as exc:
            self._block(task, f"提交工作树改动失败: {exc}")
            return
        if not committed:
            self._block(task, "合并前工作树没有可提交的改动")
            return

        try:
            merge_branch(
                repo.path,
                task.branch,
                message=f"Merge agent-hub task {task.task_id}: {task.title}"[:200],
                expected_branch=repo.default_branch,
            )
        except GitError as exc:
            self._block(task, f"自动合并失败: {exc}")
            return

        self.store.transition_task(
            task.task_id,
            TaskState.DONE,
            expected_version=task.version,
            reason=f"已合并到 {repo.repo_id} 主分支",
        )
        try:
            remove_worktree(repo.path, worktree, task.branch)
        except Exception:  # noqa: BLE001 - 清理失败不影响任务完成
            logger.exception("清理工作树失败 task_id=%s", task.task_id)
        logger.info("任务完成 task_id=%s repo=%s", task.task_id, repo.repo_id)
        self.notifier.notify(
            "Agent Hub：任务完成",
            f"任务 {task.task_id} 已合并到 {repo.repo_id} 主分支并清理工作树。",
        )

    # ------------------------------------------------------------------ 失败处理
    def _handle_failure(
        self,
        task_id: str,
        feedback: str,
        *,
        updates: dict[str, Any] | None = None,
    ) -> None:
        updates = dict(updates or {})
        try:
            task = self.store.load_task(task_id)
        except StateStoreError:
            return
        if task.state in (TaskState.DONE, TaskState.BLOCKED):
            return

        if task.attempt >= task.max_attempts:
            self._block(
                task,
                f"连续 {task.attempt} 次尝试未通过，触发熔断。最后一次反馈：{feedback}",
                updates={**updates, "last_feedback": feedback},
            )
            return

        try:
            self.store.transition_task(
                task_id,
                TaskState.QUEUED,
                expected_version=task.version,
                reason="失败返工",
                last_feedback=feedback,
                **updates,
            )
        except (VersionMismatch, IllegalTransition, StateStoreError) as exc:
            logger.warning("无法将任务重新排队 task_id=%s: %s", task_id, exc)
            return
        logger.warning(
            "任务返工 task_id=%s 第 %s/%s 次尝试未通过",
            task_id,
            task.attempt,
            task.max_attempts,
        )
        self.notifier.notify(
            "Agent Hub：任务返工",
            f"任务 {task_id} 第 {task.attempt} 次尝试未通过，已重新排队"
            f"（上限 {task.max_attempts} 次）。",
        )

    def _block(self, task: Task, reason: str, *, updates: dict[str, Any] | None = None) -> Task | None:
        if task.state is TaskState.BLOCKED:
            return task
        payload = {"error": reason, **(updates or {})}
        try:
            blocked = self.store.transition_task(
                task.task_id,
                TaskState.BLOCKED,
                expected_version=task.version,
                reason=_brief(reason, 300),
                **payload,
            )
        except (VersionMismatch, IllegalTransition, StateStoreError) as exc:
            logger.warning("无法熔断任务 task_id=%s: %s", task.task_id, exc)
            return None
        logger.error("任务已熔断 task_id=%s reason=%s", task.task_id, _brief(reason))
        self.notifier.notify(
            "Agent Hub：任务已熔断",
            f"任务 {task.task_id} 进入 BLOCKED：{_brief(reason, 200)}",
        )
        return blocked

    def _block_safe(self, task_id: str, reason: str) -> None:
        try:
            task = self.store.load_task(task_id)
        except StateStoreError:
            return
        self._block(task, reason)

    @staticmethod
    def _gate_feedback(result: GateResult) -> str:
        parts = [f"本地门禁失败：{result.reason or '测试未通过'}"]
        if result.violations:
            parts.append("存在白名单越界文件（这属于严重违规）：")
            parts.extend(f"- {path}" for path in result.violations)
        if result.log_tail:
            parts.append("测试日志尾部：")
            parts.append(result.log_tail[-3000:])
        return "\n".join(parts)

    @staticmethod
    def _review_feedback(review: ReviewResult) -> str:
        parts = [f"AI 盲审未通过（severity={review.severity}）：{review.summary}"]
        for issue in review.issues:
            if isinstance(issue, dict):
                location = issue.get("file") or "未知文件"
                if issue.get("line"):
                    location = f"{location}:{issue['line']}"
                parts.append(f"- [{issue.get('severity', '?')}] {location} {issue.get('detail', '')}")
            else:
                parts.append(f"- {issue}")
        if review.error:
            parts.append(f"错误信息: {review.error}")
        return "\n".join(parts)


def acquire_instance_lock(paths: HubPaths) -> FileLock | None:
    """获取守护进程单实例锁；已有实例在运行（锁被占用）时返回 None。"""
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(paths.logs_dir / "daemon.lock"), timeout=0)
    try:
        lock.acquire()
    except Timeout:
        return None
    return lock


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m core.daemon",
        description="Agent Hub 事件守护进程（watchdog 驱动任务状态机）",
    )
    parser.add_argument("--root", default=None, help="Agent Hub 根目录（默认取 AGENT_HUB_ROOT 或仓库根）")
    parser.add_argument(
        "--once",
        action="store_true",
        help="仅执行一次崩溃恢复并同步处理可推进任务，然后退出（调试用）",
    )
    args = parser.parse_args(argv)

    config = HubConfig.load(args.root)
    paths = config.paths
    paths.ensure_runtime_dirs()
    setup_logging(paths, console=True)

    instance_lock = acquire_instance_lock(paths)
    if instance_lock is None:
        logger.error(
            "检测到已有守护进程在运行（%s 被占用），本次不启动。如确认没有实例，可删除该锁文件后重试。",
            paths.logs_dir / "daemon.lock",
        )
        return 0

    try:
        logger.info("加载配置完成 root=%s repos=%s", paths.root, ", ".join(sorted(config.repos)))
        review_cfg = config.system.review
        if not review_api_key(review_cfg):
            logger.warning(
                "未配置盲审凭据环境变量 %s（base_url=%s）：AI 盲审将失败并熔断任务",
                review_cfg.api_key_env,
                review_cfg.base_url,
            )

        daemon = Daemon(config)
        if args.once:
            recovered = daemon.recover()
            for task_id in recovered:
                daemon.process_task(task_id)
            logger.info("--once 处理完成，任务数=%s", len(recovered))
            return 0

        try:
            daemon.run_forever()
        except KeyboardInterrupt:
            logger.info("收到 Ctrl+C，守护进程退出")
            daemon.stop()
        return 0
    finally:
        instance_lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
