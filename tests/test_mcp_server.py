"""MCP 工具流程测试（经由 service 与 FastMCP 注册的包装函数）。"""

from __future__ import annotations

import core.mcp_server as mcp_server
from conftest import make_spec, transition_to
from core.models import TaskState


def _submit(service, **overrides) -> dict:
    kwargs = {
        "repo_id": "demo",
        "title": "MCP 流程任务",
        "executor": "dsh",
        "allowed_files": ["app.py"],
        "spec_markdown": make_spec(["app.py"]),
    }
    kwargs.update(overrides)
    return service.submit_task(**kwargs)  # type: ignore[arg-type]


def test_list_repos_shape(service) -> None:
    result = service.list_repos()
    assert result["ok"] is True
    assert result["count"] == 1
    repo = result["repos"][0]
    assert repo["repo_id"] == "demo"
    assert repo["path_exists"] is True
    assert repo["is_git_repo"] is True
    assert repo["default_branch"] == "master"
    assert repo["enabled"] is True


def test_submit_task_validation_errors(service) -> None:
    assert _submit(service, executor="bogus")["ok"] is False
    assert _submit(service, title="   ")["ok"] is False
    assert _submit(service, allowed_files=[])["ok"] is False
    assert _submit(service, allowed_files=["*.py"])["ok"] is False
    assert _submit(service, repo_id="nope")["ok"] is False

    bad_spec = make_spec(["app.py"]).replace(
        "## 3. 严禁触碰的约束与等价性要求",
        "## 三、约束",
    )
    result = _submit(service, spec_markdown=bad_spec)
    assert result["ok"] is False
    assert "Spec" in result["error"]


def test_full_tool_flow_state_transitions(service) -> None:
    store = service.store

    created = _submit(service)
    assert created["ok"] is True
    assert created["state"] == "PENDING_APPROVAL"
    task_id = created["task_id"]

    status = service.get_task_status(task_id)
    assert status["ok"] is True
    assert status["task"]["state"] == "PENDING_APPROVAL"
    assert status["task"]["allowed_files"] == ["app.py"]

    approved = service.approve_task(task_id)
    assert approved["ok"] is True
    assert approved["state"] == "QUEUED"

    # 模拟守护进程推进到热交接等待态
    transition_to(store, task_id, TaskState.DISPATCHING)
    transition_to(store, task_id, TaskState.WAITING_HANDOFF)
    handoff_done = service.mark_handoff_done(task_id)
    assert handoff_done["ok"] is True
    assert handoff_done["state"] == "LOCAL_GATE"

    transition_to(store, task_id, TaskState.AI_REVIEW)
    transition_to(store, task_id, TaskState.READY_TO_MERGE)

    rejected = service.reject_task(task_id, "测试覆盖不足，请补充边界用例")
    assert rejected["ok"] is True
    assert rejected["state"] == "QUEUED"
    task = store.load_task(task_id)
    assert task.state is TaskState.QUEUED
    assert task.last_feedback == "测试覆盖不足，请补充边界用例"


def test_mark_handoff_done_requires_waiting_state(service) -> None:
    task_id = _submit(service)["task_id"]
    result = service.mark_handoff_done(task_id)
    assert result["ok"] is False
    assert "WAITING_HANDOFF" in result["error"]


def test_approve_task_rejects_wrong_state(service) -> None:
    task_id = _submit(service)["task_id"]
    assert service.approve_task(task_id)["ok"] is True
    second = service.approve_task(task_id)
    assert second["ok"] is False
    assert "QUEUED" in second["error"]


def test_reject_pending_approval_blocks_then_revives(service) -> None:
    task_id = _submit(service)["task_id"]

    first = service.reject_task(task_id, "需求理解有偏差，先别执行")
    assert first["ok"] is True
    assert first["state"] == "BLOCKED"

    revived = service.reject_task(task_id, "需求已澄清，按新说明执行")
    assert revived["ok"] is True
    assert revived["state"] == "QUEUED"
    task = service.store.load_task(task_id)
    assert task.attempt == 0
    assert task.last_feedback == "需求已澄清，按新说明执行"


def test_get_task_status_unknown_task(service) -> None:
    result = service.get_task_status("task-20260101-000000-ffffff")
    assert result["ok"] is False
    assert "不存在" in result["error"]


def test_get_task_status_lists_all(service) -> None:
    _submit(service)
    _submit(service, title="第二个任务")
    result = service.get_task_status(None)
    assert result["ok"] is True
    assert result["count"] == 2
    assert {item["title"] for item in result["tasks"]} == {"MCP 流程任务", "第二个任务"}


def test_mcp_tools_registered_and_wrappers_work(service) -> None:
    mcp_server.reset_service(service)
    try:
        names = sorted(mcp_server.mcp._tool_manager._tools)  # noqa: SLF001
        assert names == [
            "approve_task",
            "get_task_status",
            "list_repos",
            "mark_handoff_done",
            "reject_task",
            "submit_task",
        ]

        listed = mcp_server.list_repos()
        assert listed["ok"] is True

        created = mcp_server.submit_task(
            "demo",
            "MCP 包装函数任务",
            "dsh",
            ["app.py"],
            make_spec(["app.py"]),
        )
        assert created["ok"] is True
        task_id = created["task_id"]

        assert mcp_server.get_task_status(task_id)["ok"] is True
        assert mcp_server.approve_task(task_id)["ok"] is True
        assert mcp_server.reject_task(task_id, "请补充测试")["ok"] is True
        # 非热交接状态调用 mark_handoff_done 应返回结构化错误
        assert mcp_server.mark_handoff_done(task_id)["ok"] is False
    finally:
        mcp_server.reset_service(None)
