"""spec_markdown 四要素模板与白名单校验测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import make_spec
from core.spec import (
    SpecError,
    assert_files_exist,
    spec_listed_files,
    validate_allowed_files,
    validate_spec_markdown,
)


def test_valid_spec_returns_normalized_files() -> None:
    spec = make_spec(["app.py", "tests/test_app.py"])
    normalized = validate_spec_markdown(spec, ["app.py", "./tests\\test_app.py"])
    assert normalized == ["app.py", "tests/test_app.py"]


def test_missing_required_section() -> None:
    spec = make_spec(["app.py"]).replace(
        "## 3. 严禁触碰的约束与等价性要求",
        "## 三、约束",
    )
    with pytest.raises(SpecError, match="缺少必需章节标题"):
        validate_spec_markdown(spec, ["app.py"])


def test_whitelist_missing_from_spec_section2() -> None:
    spec = make_spec(["app.py"])
    with pytest.raises(SpecError, match="完全一致"):
        validate_spec_markdown(spec, ["app.py", "other.py"])


def test_whitelist_extra_in_spec_section2() -> None:
    spec = make_spec(["app.py", "other.py"])
    with pytest.raises(SpecError, match="完全一致"):
        validate_spec_markdown(spec, ["app.py"])


def test_section2_without_backticked_files() -> None:
    spec = make_spec(["app.py"]).replace("- `app.py`", "- app.py")
    with pytest.raises(SpecError, match="反引号"):
        validate_spec_markdown(spec, ["app.py"])


def test_empty_spec() -> None:
    with pytest.raises(SpecError, match="不能为空"):
        validate_spec_markdown("   ", ["app.py"])


@pytest.mark.parametrize(
    "allowed",
    [
        [],
        "app.py",
        ["app.py", "app.py"],
        ["*.py"],
        ["src/*"],
        ["C:/abs/app.py"],
        ["/abs/app.py"],
        ["../outside.py"],
        ["src/../../outside.py"],
        ["  "],
        [123],
    ],
)
def test_invalid_allowed_files(allowed) -> None:
    with pytest.raises(SpecError):
        validate_allowed_files(allowed)


def test_spec_listed_files_supports_bullet_styles() -> None:
    spec = make_spec(["a.py", "b.py"]).replace("- `b.py`", "* `b.py`")
    assert spec_listed_files(spec) == ["a.py", "b.py"]


def test_assert_files_exist(repo: Path) -> None:
    assert assert_files_exist(repo, ["app.py", "brand_new.py"]) == ["brand_new.py"]
