"""DeepSeek 独立盲审：调用官方 API，结果落盘 state/<task_id>/review.json。"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import HubConfig, RepoConfig
from .gate import GateResult
from .git_ops import changed_files, diff_text
from .models import Task
from .paths import HubPaths

logger = logging.getLogger(__name__)

REVIEW_PROMPT_FILENAME = "review_system.txt"


@dataclass(frozen=True)
class ReviewResult:
    passed: bool
    severity: str = "unknown"
    summary: str = ""
    issues: list[dict[str, Any]] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    error: str | None = None
    raw: str | None = None
    model: str | None = None
    reviewed_at: str = ""

    def to_dict(self, *, include_raw: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "passed": self.passed,
            "severity": self.severity,
            "summary": self.summary,
            "issues": self.issues,
            "suggestions": self.suggestions,
            "error": self.error,
            "model": self.model,
            "reviewed_at": self.reviewed_at,
        }
        if include_raw:
            data["raw"] = self.raw
        return data


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _failed(summary: str, error: str, *, raw: str | None = None, model: str | None = None) -> ReviewResult:
    return ReviewResult(
        passed=False,
        severity="high",
        summary=summary,
        error=error,
        raw=raw,
        model=model,
        reviewed_at=_now(),
    )


def parse_review_response(content: str, *, model: str = "") -> ReviewResult:
    """解析审查模型的 JSON 输出；任何异常形态都收敛为 pass=False。"""
    reviewed_at = _now()
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        return _failed(
            "审查模型返回内容不是合法 JSON",
            f"JSON 解析失败: {exc}",
            raw=content,
            model=model,
        )
    if not isinstance(data, dict):
        return _failed("审查结果不是 JSON 对象", f"实际类型: {type(data).__name__}", raw=content, model=model)

    passed_value = data.get("pass", data.get("passed"))
    if not isinstance(passed_value, bool):
        return _failed(
            "审查结果缺少布尔字段 pass",
            "响应缺少 pass/passed 布尔字段",
            raw=content,
            model=model,
        )

    severity = str(data.get("severity") or ("none" if passed_value else "high")).strip().lower()
    summary = str(data.get("summary") or "").strip()
    if not summary:
        summary = "审查通过" if passed_value else "审查不通过"
    issues = data.get("issues")
    if not isinstance(issues, list):
        issues = []
    suggestions_raw = data.get("suggestions")
    suggestions = (
        [str(item) for item in suggestions_raw if isinstance(item, (str, int, float))]
        if isinstance(suggestions_raw, list)
        else []
    )
    return ReviewResult(
        passed=passed_value,
        severity=severity,
        summary=summary,
        issues=issues,
        suggestions=suggestions,
        raw=content,
        model=model,
        reviewed_at=reviewed_at,
    )


class Reviewer:
    def __init__(
        self,
        paths: HubPaths,
        config: HubConfig,
        *,
        client: Any | None = None,
        system_prompt: str | None = None,
    ) -> None:
        self.paths = paths
        self.review_cfg = config.system.review
        self._client = client
        self._system_prompt = system_prompt

    # ------------------------------------------------------------------ 提示词
    def system_text(self) -> str:
        if self._system_prompt is not None:
            return self._system_prompt
        prompt_path = self.paths.prompts_dir / REVIEW_PROMPT_FILENAME
        if not prompt_path.exists():
            raise RuntimeError(f"审查提示词文件不存在: {prompt_path}")
        return prompt_path.read_text(encoding="utf-8")

    def _client_kwargs(self) -> dict[str, Any]:
        key = os.environ.get(self.review_cfg.api_key_env, "").strip()
        if not key:
            raise RuntimeError(
                f"{self.review_cfg.api_key_env} 未配置，无法执行 AI 盲审"
                f"（base_url={self.review_cfg.base_url}, model={self.review_cfg.model}）"
            )
        kwargs: dict[str, Any] = {
            "api_key": key,
            "base_url": self.review_cfg.base_url,
            "timeout": self.review_cfg.timeout_sec,
            "max_retries": 1,
        }
        if self.review_cfg.extra_headers:
            kwargs["default_headers"] = dict(self.review_cfg.extra_headers)
        return kwargs

    def _resolve_client(self) -> Any:
        if self._client is not None:
            return self._client
        from openai import OpenAI

        self._client = OpenAI(**self._client_kwargs())
        return self._client

    # ------------------------------------------------------------------ 主流程
    def review(
        self,
        task: Task,
        repo: RepoConfig,
        worktree_path: str | Path,
        gate_result: GateResult | None = None,
    ) -> ReviewResult:
        try:
            system_text = self.system_text()
        except Exception as exc:  # noqa: BLE001
            logger.error("加载审查提示词失败 task_id=%s: %s", task.task_id, exc)
            return self._persist(task, _failed("审查提示词加载失败", str(exc)))

        base_commit = task.base_commit
        if not base_commit:
            return self._persist(task, _failed("缺少 base_commit", "任务元数据缺失 base_commit"))
        try:
            changed = changed_files(worktree_path, base_commit)
            diff = diff_text(worktree_path, base_commit, max_chars=self.review_cfg.max_diff_chars)
        except Exception as exc:  # noqa: BLE001
            logger.exception("收集审查材料失败 task_id=%s", task.task_id)
            return self._persist(task, _failed("收集代码变更失败", str(exc)))

        user_message = self._build_user_message(task, repo, changed, diff, gate_result)
        try:
            client = self._resolve_client()
            response = client.chat.completions.create(
                model=self.review_cfg.model,
                messages=[
                    {"role": "system", "content": system_text},
                    {"role": "user", "content": user_message},
                ],
                response_format={"type": "json_object"},
                temperature=0,
            )
            content = response.choices[0].message.content or ""
        except Exception as exc:  # noqa: BLE001 - API 异常必须降级为不通过
            logger.error("DeepSeek 审查调用失败 task_id=%s: %s", task.task_id, exc)
            return self._persist(
                task,
                _failed("DeepSeek 审查调用失败", str(exc), model=self.review_cfg.model),
            )

        result = parse_review_response(content, model=self.review_cfg.model)
        logger.info(
            "盲审完成 task_id=%s passed=%s severity=%s summary=%s",
            task.task_id,
            result.passed,
            result.severity,
            result.summary,
        )
        return self._persist(task, result)

    def _build_user_message(
        self,
        task: Task,
        repo: RepoConfig,
        changed: list[str],
        diff: str,
        gate_result: GateResult | None,
    ) -> str:
        lines = [
            "## 任务信息",
            f"- task_id: {task.task_id}",
            f"- repo_id: {task.repo_id}",
            f"- title: {task.title}",
            f"- executor: {task.executor}",
            f"- attempt: {task.attempt}/{task.max_attempts}",
            "",
            "## 允许修改的文件白名单",
            *[f"- `{path}`" for path in task.allowed_files],
            "",
            "## 实际变更文件",
            *([f"- `{path}`" for path in changed] or ["- （无）"]),
            "",
            "## 本地门禁结果",
        ]
        if gate_result is None:
            lines.append("- 未提供")
        else:
            lines.append(f"- passed: {gate_result.passed}")
            if gate_result.reason:
                lines.append(f"- reason: {gate_result.reason}")
            if gate_result.log_tail:
                lines.append("- 日志尾部:")
                lines.append("```text")
                lines.append(gate_result.log_tail[-4000:])
                lines.append("```")
        lines += [
            "",
            "## 任务 Spec",
            task.spec_markdown.strip(),
            "",
            "## 代码变更（git diff）",
            "```diff",
            diff,
            "```",
        ]
        return "\n".join(lines) + "\n"

    def _persist(self, task: Task, result: ReviewResult) -> ReviewResult:
        review_path = self.paths.review_file(task.task_id)
        try:
            review_path.parent.mkdir(parents=True, exist_ok=True)
            review_path.write_text(
                json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            if result.raw is not None or result.error:
                self.paths.review_raw_file(task.task_id).write_text(
                    result.raw or "",
                    encoding="utf-8",
                )
        except OSError:
            logger.exception("写入审查结果失败 task_id=%s", task.task_id)
        return result
