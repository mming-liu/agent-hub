"""变更文件白名单守卫。"""

from __future__ import annotations

# 执行器/门禁自身产生的临时文件，不计入白名单越界。
TRANSIENT_FILES = frozenset({"HANDOFF.md"})

# 常见工具产物目录（仓库未 .gitignore 时兜底忽略）。
IGNORED_PREFIXES = (
    "__pycache__/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    ".tmp/",
    ".venv/",
    "node_modules/",
    ".agent-hub/",
)


def is_tolerated(path: str) -> bool:
    if path in TRANSIENT_FILES:
        return True
    return any(path.startswith(prefix) for prefix in IGNORED_PREFIXES)


def is_ignored_artifact(path: str) -> bool:
    normalized = path.replace("\\", "/")
    return "/__pycache__/" in normalized or is_tolerated(normalized)


def check_violations(changed_files: list[str], allowed_files: list[str]) -> list[str]:
    """返回越界修改的文件（排序后）。"""
    allowed = {item.replace("\\", "/") for item in allowed_files}
    violations: list[str] = []
    for raw in changed_files:
        path = raw.replace("\\", "/")
        if is_tolerated(path):
            continue
        if path not in allowed:
            violations.append(path)
    return sorted(violations)
