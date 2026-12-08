"""配置加载：``config/repos.yaml`` 与 ``config/system.yaml``。"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .models import EXECUTORS
from .paths import HubPaths

logger = logging.getLogger(__name__)

_REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class ConfigError(RuntimeError):
    """配置缺失或非法。"""


@dataclass(frozen=True)
class RepoConfig:
    repo_id: str
    path: Path
    default_branch: str = "HEAD"
    test_cmd: str = "python -m pytest -q"
    test_timeout_sec: int = 900
    enabled: bool = True
    env: dict[str, str] = field(default_factory=dict)
    #: 从主仓库复制到干净 worktree 的本地忽略文件（如 .env.keys），必须是仓库忽略文件。
    local_files: tuple[str, ...] = ()


@dataclass(frozen=True)
class AdapterConfig:
    name: str
    cmd_template: str | None = None
    mode: str | None = None
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ReviewConfig:
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    timeout_sec: int = 180
    max_diff_chars: int = 40000
    #: 存放盲审凭据的环境变量名（官方 DeepSeek 或 OpenCode Go 网关均可）。
    api_key_env: str = "DEEPSEEK_API_KEY"
    #: 额外请求头，例如 OpenCode Go 网关要求的 x-opencode-session。
    extra_headers: dict[str, str] = field(default_factory=dict)


_ADAPTER_DEFAULTS: dict[str, AdapterConfig] = {
    "dsh": AdapterConfig(
        name="dsh",
        cmd_template=(
            "dsh headless \"请读取并严格执行 {prompt_file} 中的任务指令。"
            "只在当前工作目录内修改允许的文件；完成后用中文简要说明改动内容和已运行的测试。\""
        ),
    ),
    "antigravity": AdapterConfig(name="antigravity"),
    "workbuddy": AdapterConfig(name="workbuddy", mode="handoff"),
}


@dataclass(frozen=True)
class SystemConfig:
    max_auto: int = 2
    exec_timeout_sec: int = 1800
    max_attempts: int = 2
    debounce_ms: int = 500
    review: ReviewConfig = field(default_factory=ReviewConfig)
    adapters: dict[str, AdapterConfig] = field(default_factory=dict)

    def adapter(self, name: str) -> AdapterConfig:
        try:
            return self.adapters[name]
        except KeyError as exc:
            raise ConfigError(f"未配置的适配器: {name}") from exc


@dataclass(frozen=True)
class HubConfig:
    paths: HubPaths
    repos: dict[str, RepoConfig]
    system: SystemConfig

    @classmethod
    def load(cls, root: str | Path | None = None) -> "HubConfig":
        paths = HubPaths(root)
        return cls(
            paths=paths,
            repos=_load_repos(paths),
            system=_load_system(paths),
        )

    def repo(self, repo_id: str) -> RepoConfig:
        try:
            return self.repos[repo_id]
        except KeyError as exc:
            options = ", ".join(sorted(self.repos)) or "（无）"
            raise ConfigError(f"未知 repo_id: {repo_id!r}；可选值: {options}") from exc


def deepseek_api_key() -> str | None:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    return key or None


def review_api_key(review: ReviewConfig) -> str | None:
    """按 review.api_key_env 读取盲审凭据（官方 DeepSeek 或 OpenCode Go 网关）。"""
    key = os.environ.get(review.api_key_env, "").strip()
    return key or None


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"配置文件不存在: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"配置文件 YAML 解析失败 {path}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件顶层必须是映射: {path}")
    return data


def _int(value: Any, default: int, *, minimum: int, label: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{label} 必须是整数，实际为 {value!r}")
    if value < minimum:
        raise ConfigError(f"{label} 必须 >= {minimum}，实际为 {value}")
    return value


def _load_repos(paths: HubPaths) -> dict[str, RepoConfig]:
    data = _load_yaml(paths.repos_file)
    raw_repos = data.get("repos", data)
    if not isinstance(raw_repos, dict) or not raw_repos:
        raise ConfigError(f"{paths.repos_file} 未配置任何仓库（需要 repos: 映射）")

    repos: dict[str, RepoConfig] = {}
    for repo_id, entry in raw_repos.items():
        if not isinstance(repo_id, str) or not _REPO_ID_RE.match(repo_id):
            raise ConfigError(f"非法的 repo_id: {repo_id!r}（仅允许字母/数字/._-，且以字母或数字开头）")
        if not isinstance(entry, dict):
            raise ConfigError(f"仓库 {repo_id} 的配置必须是映射")
        raw_path = entry.get("path")
        if not raw_path or not isinstance(raw_path, str):
            raise ConfigError(f"仓库 {repo_id} 缺少 path")
        repo_path = Path(raw_path).expanduser()
        repo_path = (paths.root / repo_path).resolve() if not repo_path.is_absolute() else repo_path.resolve()
        env = entry.get("env") or {}
        if not isinstance(env, dict):
            raise ConfigError(f"仓库 {repo_id} 的 env 必须是映射")
        local_files_raw = entry.get("local_files") or []
        if not isinstance(local_files_raw, (list, tuple)):
            raise ConfigError(f"仓库 {repo_id} 的 local_files 必须是数组")
        local_files: list[str] = []
        for item in local_files_raw:
            if not isinstance(item, str) or not item.strip():
                raise ConfigError(f"仓库 {repo_id} 的 local_files 元素必须是非空字符串")
            normalized = item.strip().replace("\\", "/")
            if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
                raise ConfigError(f"仓库 {repo_id} 的 local_files 必须是仓库相对路径: {item!r}")
            parts = [part for part in normalized.split("/") if part not in ("", ".")]
            if not parts or ".." in parts or any(char in normalized for char in "*?[]"):
                raise ConfigError(f"仓库 {repo_id} 的 local_files 非法路径: {item!r}")
            local_files.append("/".join(parts))
        repos[repo_id] = RepoConfig(
            repo_id=repo_id,
            path=repo_path,
            default_branch=str(entry.get("default_branch") or "HEAD"),
            test_cmd=str(entry.get("test_cmd") or "python -m pytest -q"),
            test_timeout_sec=_int(
                entry.get("test_timeout_sec"),
                900,
                minimum=1,
                label=f"repos.{repo_id}.test_timeout_sec",
            ),
            enabled=bool(entry.get("enabled", True)),
            env={str(key): str(value) for key, value in env.items()},
            local_files=tuple(local_files),
        )
    return repos


def _load_system(paths: HubPaths) -> SystemConfig:
    data = _load_yaml(paths.system_file)
    concurrency = data.get("concurrency") or {}
    execution = data.get("execution") or {}
    daemon = data.get("daemon") or {}
    review = data.get("review") or {}
    adapters_raw = data.get("adapters") or {}
    for label, section in (
        ("concurrency", concurrency),
        ("execution", execution),
        ("daemon", daemon),
        ("review", review),
        ("adapters", adapters_raw),
    ):
        if not isinstance(section, dict):
            raise ConfigError(f"system.yaml 的 {label} 必须是映射")

    adapters: dict[str, AdapterConfig] = {}
    for name in EXECUTORS:
        defaults = _ADAPTER_DEFAULTS[name]
        raw = adapters_raw.get(name) or {}
        if not isinstance(raw, dict):
            raise ConfigError(f"system.yaml 的 adapters.{name} 必须是映射")
        cmd_template = raw.get("cmd_template", defaults.cmd_template)
        if cmd_template is not None:
            cmd_template = str(cmd_template).strip() or None
        mode = raw.get("mode", defaults.mode)
        if mode is not None:
            mode = str(mode).strip().lower()
        raw_env = raw.get("env") or {}
        if not isinstance(raw_env, dict):
            raise ConfigError(f"system.yaml 的 adapters.{name}.env 必须是映射")
        env = {str(key): str(value) for key, value in raw_env.items()}
        adapters[name] = AdapterConfig(
            name=name,
            cmd_template=cmd_template,
            mode=mode,
            env=env,
        )

    workbuddy = adapters["workbuddy"]
    if workbuddy.mode not in {"auto", "handoff"}:
        raise ConfigError(
            f"system.yaml 的 adapters.workbuddy.mode 必须是 auto 或 handoff，实际为 {workbuddy.mode!r}"
        )
    if workbuddy.mode == "auto" and not workbuddy.cmd_template:
        raise ConfigError("adapters.workbuddy.mode=auto 时必须配置 cmd_template")

    raw_headers = review.get("extra_headers") or {}
    if not isinstance(raw_headers, dict):
        raise ConfigError("system.yaml 的 review.extra_headers 必须是映射")
    api_key_env = str(review.get("api_key_env") or "DEEPSEEK_API_KEY").strip()
    if not api_key_env:
        raise ConfigError("system.yaml 的 review.api_key_env 不能为空")

    return SystemConfig(
        max_auto=_int(concurrency.get("max_auto"), 2, minimum=1, label="concurrency.max_auto"),
        exec_timeout_sec=_int(
            execution.get("exec_timeout_sec"), 1800, minimum=1, label="execution.exec_timeout_sec"
        ),
        max_attempts=_int(
            execution.get("max_attempts"), 2, minimum=1, label="execution.max_attempts"
        ),
        debounce_ms=_int(daemon.get("debounce_ms"), 500, minimum=0, label="daemon.debounce_ms"),
        review=ReviewConfig(
            base_url=str(review.get("base_url") or "https://api.deepseek.com"),
            model=str(review.get("model") or "deepseek-chat"),
            timeout_sec=_int(review.get("timeout_sec"), 180, minimum=1, label="review.timeout_sec"),
            max_diff_chars=_int(
                review.get("max_diff_chars"), 40000, minimum=1000, label="review.max_diff_chars"
            ),
            api_key_env=api_key_env,
            extra_headers={str(key): str(value) for key, value in raw_headers.items()},
        ),
        adapters=adapters,
    )
