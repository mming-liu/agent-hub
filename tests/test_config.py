"""配置加载测试。"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from core.config import ConfigError, HubConfig, deepseek_api_key
from core.paths import HubPaths


def _write_yaml(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")


def test_load_valid_config(hub_config, repo: Path) -> None:
    assert hub_config.paths.root.name == "hub"
    assert set(hub_config.repos) == {"demo"}
    demo = hub_config.repos["demo"]
    assert demo.path == repo.resolve()
    assert demo.default_branch == "master"
    assert demo.enabled is True
    assert hub_config.system.max_attempts == 2
    assert hub_config.system.max_auto == 2
    assert hub_config.system.debounce_ms == 50
    assert hub_config.system.adapters["dsh"].cmd_template
    assert hub_config.system.adapters["dsh"].env == {
        "DSH_PERMISSION_MODE": "danger-full-access"
    }
    assert hub_config.system.adapters["workbuddy"].mode == "handoff"
    review = hub_config.system.review
    assert review.base_url == "https://api.deepseek.com"
    assert review.api_key_env == "DEEPSEEK_API_KEY"
    assert review.extra_headers == {}


def test_relative_repo_path_resolves_against_root(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    _write_yaml(
        root / "config" / "repos.yaml",
        {"repos": {"demo": {"path": "repos/demo", "default_branch": "master"}}},
    )
    _write_yaml(
        root / "config" / "system.yaml",
        {"execution": {"max_attempts": 3}},
    )
    config = HubConfig.load(root)
    assert config.repos["demo"].path == (root / "repos" / "demo").resolve()
    assert config.system.max_attempts == 3


def test_missing_config_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="配置文件不存在"):
        HubConfig.load(tmp_path)


def test_invalid_repo_id_raises(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    _write_yaml(root / "config" / "repos.yaml", {"repos": {"bad/id": {"path": "x"}}})
    _write_yaml(root / "config" / "system.yaml", {})
    with pytest.raises(ConfigError, match="非法的 repo_id"):
        HubConfig.load(root)


def test_missing_repo_path_raises(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    _write_yaml(root / "config" / "repos.yaml", {"repos": {"demo": {}}})
    _write_yaml(root / "config" / "system.yaml", {})
    with pytest.raises(ConfigError, match="缺少 path"):
        HubConfig.load(root)


def test_invalid_workbuddy_mode_raises(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    _write_yaml(root / "config" / "repos.yaml", {"repos": {"demo": {"path": "x"}}})
    _write_yaml(
        root / "config" / "system.yaml",
        {"adapters": {"workbuddy": {"mode": "wrong"}}},
    )
    with pytest.raises(ConfigError, match="workbuddy.mode"):
        HubConfig.load(root)


def test_workbuddy_auto_requires_template(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    _write_yaml(root / "config" / "repos.yaml", {"repos": {"demo": {"path": "x"}}})
    _write_yaml(
        root / "config" / "system.yaml",
        {"adapters": {"workbuddy": {"mode": "auto", "cmd_template": ""}}},
    )
    with pytest.raises(ConfigError, match="cmd_template"):
        HubConfig.load(root)


def test_unknown_repo_lookup_message(hub_config) -> None:
    with pytest.raises(ConfigError, match="未知 repo_id"):
        hub_config.repo("nope")


def test_adapter_env_must_be_mapping(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    _write_yaml(root / "config" / "repos.yaml", {"repos": {"demo": {"path": "x"}}})
    _write_yaml(
        root / "config" / "system.yaml",
        {"adapters": {"dsh": {"env": "not-a-mapping"}}},
    )
    with pytest.raises(ConfigError, match="adapters.dsh.env"):
        HubConfig.load(root)


def test_review_channel_custom_config(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    _write_yaml(root / "config" / "repos.yaml", {"repos": {"demo": {"path": "x"}}})
    _write_yaml(
        root / "config" / "system.yaml",
        {
            "review": {
                "base_url": "https://opencode.ai/inference/go/openai/v1",
                "model": "deepseek-v4.1-flash",
                "api_key_env": "AGENT_HUB_REVIEW_API_KEY",
                "extra_headers": {"x-opencode-session": "agent-hub-review"},
            }
        },
    )
    review = HubConfig.load(root).system.review
    assert review.base_url == "https://opencode.ai/inference/go/openai/v1"
    assert review.model == "deepseek-v4.1-flash"
    assert review.api_key_env == "AGENT_HUB_REVIEW_API_KEY"
    assert review.extra_headers == {"x-opencode-session": "agent-hub-review"}


def test_review_extra_headers_must_be_mapping(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    _write_yaml(root / "config" / "repos.yaml", {"repos": {"demo": {"path": "x"}}})
    _write_yaml(
        root / "config" / "system.yaml",
        {"review": {"extra_headers": "not-a-mapping"}},
    )
    with pytest.raises(ConfigError, match="review.extra_headers"):
        HubConfig.load(root)


def test_local_files_parsed(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    _write_yaml(
        root / "config" / "repos.yaml",
        {
            "repos": {
                "demo": {
                    "path": "x",
                    "local_files": [".env.keys", "./config/.env"],
                }
            }
        },
    )
    _write_yaml(root / "config" / "system.yaml", {})
    config = HubConfig.load(root)
    assert config.repos["demo"].local_files == (".env.keys", "config/.env")


@pytest.mark.parametrize("bad", ["*.env", "/abs/.env", "../.env", "a/../../b"])
def test_local_files_reject_invalid_paths(tmp_path: Path, bad: str) -> None:
    root = tmp_path / "hub"
    _write_yaml(
        root / "config" / "repos.yaml",
        {"repos": {"demo": {"path": "x", "local_files": [bad]}}},
    )
    _write_yaml(root / "config" / "system.yaml", {})
    with pytest.raises(ConfigError, match="local_files"):
        HubConfig.load(root)


def test_deepseek_api_key_from_env(monkeypatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert deepseek_api_key() is None
    monkeypatch.setenv("DEEPSEEK_API_KEY", "  sk-test  ")
    assert deepseek_api_key() == "sk-test"


def test_hub_paths_root_override(tmp_path: Path, monkeypatch) -> None:
    from core.paths import hub_root

    monkeypatch.setenv("AGENT_HUB_ROOT", str(tmp_path))
    assert hub_root() == tmp_path.resolve()
    assert HubPaths().root == tmp_path.resolve()
