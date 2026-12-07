"""``allowed_files`` 白名单与 ``spec_markdown`` 四要素模板校验。"""

from __future__ import annotations

import re
from pathlib import Path

_WILDCARDS = ("*", "?", "[", "]")


class SpecError(ValueError):
    """Spec 或文件白名单不合法。"""


def validate_allowed_files(allowed_files: object) -> list[str]:
    """校验并规范化 allowed_files：必须是非空、仓库相对的精确文件路径。"""
    if not isinstance(allowed_files, (list, tuple)) or not allowed_files:
        raise SpecError("allowed_files 必须是非空数组（精确到相对路径，不允许通配符）")

    normalized: list[str] = []
    for raw in allowed_files:
        if not isinstance(raw, str):
            raise SpecError(f"allowed_files 元素必须是字符串，实际为 {type(raw).__name__}")
        value = raw.strip().replace("\\", "/")
        if not value:
            raise SpecError("allowed_files 不允许空路径")
        if re.match(r"^[A-Za-z]:", value) or value.startswith("/"):
            raise SpecError(f"allowed_files 必须是仓库相对路径，不允许绝对路径: {raw!r}")
        if any(char in value for char in _WILDCARDS):
            raise SpecError(f"allowed_files 不允许通配符: {raw!r}")
        parts = [part for part in value.split("/") if part not in ("", ".")]
        if not parts or ".." in parts:
            raise SpecError(f"allowed_files 非法路径: {raw!r}")
        item = "/".join(parts)
        if item not in normalized:
            normalized.append(item)

    if len(normalized) != len(allowed_files):
        raise SpecError("allowed_files 存在重复项，请去重后重新提交")
    return normalized


def _section_pattern(index: int) -> re.Pattern[str]:
    return re.compile(rf"(?m)^\s*#{{2,3}}\s*{index}\s*[.、．:：]")


_SECTION_2_BLOCK = re.compile(
    r"(?ms)^\s*#{2,3}\s*2\s*[.、．:：].*?(?=^\s*#{2,3}\s*3\s*[.、．:：]|\Z)"
)
_BACKTICK = re.compile(r"`([^`]+)`")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def spec_listed_files(spec_markdown: str) -> list[str]:
    """提取第 2 节中用反引号列出的文件路径。"""
    block = _SECTION_2_BLOCK.search(spec_markdown)
    if not block:
        return []
    paths: list[str] = []
    for line in block.group(0).splitlines()[1:]:
        if not _BULLET.match(line):
            continue
        for match in _BACKTICK.finditer(line):
            value = match.group(1).strip().replace("\\", "/")
            if value and value not in paths:
                paths.append(value)
    return paths


def validate_spec_markdown(spec_markdown: object, allowed_files: object) -> list[str]:
    """校验 spec 四要素模板，返回规范化的 allowed_files。"""
    if not isinstance(spec_markdown, str) or not spec_markdown.strip():
        raise SpecError("spec_markdown 不能为空")
    normalized = validate_allowed_files(allowed_files)

    missing = [str(index) for index in (1, 2, 3, 4) if not _section_pattern(index).search(spec_markdown)]
    if missing:
        raise SpecError(
            "spec_markdown 缺少必需章节标题: "
            + "、".join(f"## {index}." for index in missing)
            + "。请按四要素模板（改动目标 / 文件白名单 / 约束与等价性 / 验收标准）编写"
        )

    listed = spec_listed_files(spec_markdown)
    if not listed:
        raise SpecError("spec_markdown 第 2 节未用反引号（`path/to/file`）列出任何白名单文件")

    listed_set = set(listed)
    allowed_set = set(normalized)
    if listed_set != allowed_set:
        details: list[str] = []
        missing_in_spec = sorted(allowed_set - listed_set)
        extra_in_spec = sorted(listed_set - allowed_set)
        if missing_in_spec:
            details.append("Spec 未列出: " + "、".join(missing_in_spec))
        if extra_in_spec:
            details.append("Spec 多出: " + "、".join(extra_in_spec))
        raise SpecError(
            "spec_markdown 第 2 节文件白名单必须与 allowed_files 参数完全一致（"
            + "；".join(details)
            + "）"
        )
    return normalized


def assert_files_exist(repo_path: str | Path, allowed_files: list[str]) -> list[str]:
    """返回 allowed_files 中当前不存在的文件（新建文件允许不存在）。"""
    root = Path(repo_path)
    return [item for item in allowed_files if not (root / item).exists()]
