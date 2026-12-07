"""执行器适配器。"""

from __future__ import annotations

from core.config import HubConfig
from core.notifier import Notifier
from core.paths import HubPaths

from .antigravity_adapter import AntigravityAdapter
from .base import AdapterError, BaseAdapter, DispatchResult
from .dsh_adapter import DshAdapter
from .workbuddy_adapter import WorkbuddyAdapter

__all__ = [
    "AdapterError",
    "BaseAdapter",
    "DispatchResult",
    "AntigravityAdapter",
    "DshAdapter",
    "WorkbuddyAdapter",
    "create_adapter",
]


def create_adapter(
    executor: str,
    config: HubConfig,
    paths: HubPaths,
    notifier: Notifier | None = None,
) -> BaseAdapter:
    """按执行器名称构造适配器。"""
    settings = config.system.adapter(executor)
    timeout = config.system.exec_timeout_sec
    notifier = notifier or Notifier(enabled=False)
    if executor == "dsh":
        return DshAdapter(settings, paths, exec_timeout_sec=timeout, notifier=notifier)
    if executor == "antigravity":
        return AntigravityAdapter(settings, paths, exec_timeout_sec=timeout, notifier=notifier)
    if executor == "workbuddy":
        return WorkbuddyAdapter(settings, paths, exec_timeout_sec=timeout, notifier=notifier)
    raise AdapterError(f"未知执行器: {executor!r}")
