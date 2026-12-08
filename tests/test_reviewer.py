"""DeepSeek 盲审器测试：合法/非法 JSON、API 异常与落盘。"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace

import pytest

import core.reviewer as reviewer_mod
from core.gate import GateResult
from core.models import Task, TaskState
from core.reviewer import Reviewer, parse_review_response


class _FakeCompletions:
    def __init__(self, content: str | None = None, error: Exception | None = None) -> None:
        self.content = content
        self.error = error
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=self.content)),
            ]
        )


class FakeClient:
    def __init__(self, content: str | None = None, error: Exception | None = None) -> None:
        self.completions = _FakeCompletions(content, error)
        self.chat = SimpleNamespace(completions=self.completions)


def _task() -> Task:
    return Task(
        task_id="task-20260101-000000-abcdef",
        repo_id="demo",
        title="盲审任务",
        executor="dsh",
        allowed_files=["app.py"],
        spec_markdown="## 1. 改动目标\n把 VALUE 改成 2。\n\n## 2. 允许修改的文件白名单\n- `app.py`",
        state=TaskState.AI_REVIEW,
        attempt=1,
        base_commit="deadbeef",
    )


@pytest.fixture
def reviewer_env(hub_config, monkeypatch):
    prompts_dir = hub_config.paths.prompts_dir
    prompts_dir.mkdir(parents=True, exist_ok=True)
    (prompts_dir / "review_system.txt").write_text("你是独立审查员。", encoding="utf-8")
    monkeypatch.setattr(reviewer_mod, "changed_files", lambda *args, **kwargs: ["app.py"])
    monkeypatch.setattr(reviewer_mod, "diff_text", lambda *args, **kwargs: "diff --git a/app.py b/app.py")
    return hub_config


def _review(reviewer_env, client) -> tuple:
    reviewer = Reviewer(reviewer_env.paths, reviewer_env, client=client)
    task = _task()
    result = reviewer.review(task, reviewer_env.repos["demo"], "C:/worktree")
    return task, result


def test_review_pass_and_persist(reviewer_env) -> None:
    client = FakeClient(
        content=json.dumps(
            {"pass": True, "severity": "none", "summary": "改动安全", "issues": []},
            ensure_ascii=False,
        )
    )
    task, result = _review(reviewer_env, client)
    assert result.passed is True
    assert result.summary == "改动安全"
    assert result.severity == "none"

    review_file = reviewer_env.paths.review_file(task.task_id)
    payload = json.loads(review_file.read_text(encoding="utf-8"))
    assert payload["passed"] is True
    assert payload["model"] == "deepseek-chat"

    call = client.completions.calls[0]
    assert call["response_format"] == {"type": "json_object"}
    assert call["messages"][0]["content"] == "你是独立审查员。"
    assert "app.py" in call["messages"][1]["content"]
    assert "## 1. 改动目标" in call["messages"][1]["content"]


def test_review_fail_with_issues(reviewer_env) -> None:
    client = FakeClient(
        content=json.dumps(
            {
                "pass": False,
                "severity": "high",
                "summary": "存在白名单外改动",
                "issues": [{"file": "evil.py", "line": 3, "severity": "high", "detail": "越界"}],
            },
            ensure_ascii=False,
        )
    )
    task, result = _review(reviewer_env, client)
    assert result.passed is False
    assert result.severity == "high"
    assert result.issues[0]["file"] == "evil.py"
    payload = json.loads(reviewer_env.paths.review_file(task.task_id).read_text(encoding="utf-8"))
    assert payload["passed"] is False


def test_review_invalid_json_is_fail_safe(reviewer_env) -> None:
    task, result = _review(reviewer_env, FakeClient(content="这不是 JSON"))
    assert result.passed is False
    assert result.error is not None and "JSON" in result.error
    raw_file = reviewer_env.paths.review_raw_file(task.task_id)
    assert raw_file.exists()
    assert "这不是 JSON" in raw_file.read_text(encoding="utf-8")
    payload = json.loads(reviewer_env.paths.review_file(task.task_id).read_text(encoding="utf-8"))
    assert payload["passed"] is False


def test_review_api_exception_is_fail_safe(reviewer_env) -> None:
    _task_obj, result = _review(reviewer_env, FakeClient(error=RuntimeError("api down")))
    assert result.passed is False
    assert result.error is not None and "api down" in result.error


def test_review_without_api_key_fails_gracefully(reviewer_env, monkeypatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    reviewer = Reviewer(reviewer_env.paths, reviewer_env)
    result = reviewer.review(_task(), reviewer_env.repos["demo"], "C:/worktree")
    assert result.passed is False
    assert result.error is not None and "DEEPSEEK_API_KEY" in result.error


def test_reviewer_uses_configured_api_key_env_and_headers(reviewer_env, monkeypatch) -> None:
    review_cfg = dataclasses.replace(
        reviewer_env.system.review,
        base_url="https://opencode.ai/inference/go/openai/v1",
        model="deepseek-v4.1-flash",
        api_key_env="AGENT_HUB_REVIEW_API_KEY",
        extra_headers={"x-opencode-session": "agent-hub-review"},
    )
    config = dataclasses.replace(
        reviewer_env,
        system=dataclasses.replace(reviewer_env.system, review=review_cfg),
    )
    monkeypatch.setenv("AGENT_HUB_REVIEW_API_KEY", "oc_sk_test")
    kwargs = Reviewer(config.paths, config)._client_kwargs()
    assert kwargs["api_key"] == "oc_sk_test"
    assert kwargs["base_url"] == "https://opencode.ai/inference/go/openai/v1"
    assert kwargs["default_headers"] == {"x-opencode-session": "agent-hub-review"}


def test_reviewer_reports_missing_configured_env(reviewer_env, monkeypatch) -> None:
    review_cfg = dataclasses.replace(
        reviewer_env.system.review,
        api_key_env="AGENT_HUB_REVIEW_API_KEY",
    )
    config = dataclasses.replace(
        reviewer_env,
        system=dataclasses.replace(reviewer_env.system, review=review_cfg),
    )
    monkeypatch.delenv("AGENT_HUB_REVIEW_API_KEY", raising=False)
    reviewer = Reviewer(config.paths, config)
    result = reviewer.review(_task(), reviewer_env.repos["demo"], "C:/worktree")
    assert result.passed is False
    assert result.error is not None and "AGENT_HUB_REVIEW_API_KEY" in result.error


def test_missing_prompt_file_fails(reviewer_env) -> None:
    (reviewer_env.paths.prompts_dir / "review_system.txt").unlink()
    client = FakeClient(content='{"pass": true}')
    reviewer = Reviewer(reviewer_env.paths, reviewer_env, client=client)
    result = reviewer.review(_task(), reviewer_env.repos["demo"], "C:/worktree")
    assert result.passed is False
    assert result.error is not None and "提示词" in result.error


def test_gate_result_is_included_in_user_message(reviewer_env) -> None:
    client = FakeClient(content='{"pass": true, "summary": "ok"}')
    reviewer = Reviewer(reviewer_env.paths, reviewer_env, client=client)
    gate = GateResult(passed=True, log_tail="3 passed", reason="")
    reviewer.review(_task(), reviewer_env.repos["demo"], "C:/worktree", gate)
    user_message = client.completions.calls[0]["messages"][1]["content"]
    assert "3 passed" in user_message


@pytest.mark.parametrize(
    ("content", "error_hint"),
    [
        ('{"severity": "high"}', "pass"),
        ('{"pass": "yes"}', "pass"),
        ('["not", "an", "object"]', "实际类型"),
        ("", "JSON"),
    ],
)
def test_parse_review_response_rejects_bad_shapes(content: str, error_hint: str) -> None:
    result = parse_review_response(content, model="deepseek-chat")
    assert result.passed is False
    assert result.error is not None and error_hint in result.error
