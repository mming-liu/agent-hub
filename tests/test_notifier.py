"""通知与剪贴板降级测试。"""

from __future__ import annotations

import core.notifier as notifier_mod
from core.notifier import Notifier


def _import_failure():
    raise ImportError("backend missing")


def test_notify_degrades_when_winotify_missing(monkeypatch) -> None:
    monkeypatch.setattr(notifier_mod, "_import_winotify_notification", _import_failure)
    notifier = Notifier(enabled=True)
    assert notifier.notify("标题", "内容") is False


def test_copy_degrades_when_pyperclip_missing(monkeypatch) -> None:
    monkeypatch.setattr(notifier_mod, "_import_pyperclip", _import_failure)
    notifier = Notifier(enabled=True)
    assert notifier.copy("HANDOFF.md") is False


def test_notify_success_with_fake_backend(monkeypatch) -> None:
    calls: list[object] = []

    class FakeNotification:
        def __init__(self, **kwargs) -> None:
            calls.append(kwargs)

        def show(self) -> None:
            calls.append("shown")

    monkeypatch.setattr(
        notifier_mod,
        "_import_winotify_notification",
        lambda: FakeNotification,
    )
    notifier = Notifier(enabled=True)
    assert notifier.notify("任务完成", "可以合并了") is True
    assert calls[0]["title"] == "任务完成"
    assert calls[0]["msg"] == "可以合并了"
    assert "shown" in calls


def test_copy_success_with_fake_backend(monkeypatch) -> None:
    recorded: list[str] = []

    class FakePyperclip:
        copy = staticmethod(recorded.append)

    monkeypatch.setattr(notifier_mod, "_import_pyperclip", lambda: FakePyperclip)
    notifier = Notifier(enabled=True)
    assert notifier.copy("C:/tmp/HANDOFF.md") is True
    assert recorded == ["C:/tmp/HANDOFF.md"]


def test_disabled_notifier_never_calls_backend(monkeypatch) -> None:
    def explode():
        raise AssertionError("disabled notifier 不应加载后端")

    monkeypatch.setattr(notifier_mod, "_import_winotify_notification", explode)
    monkeypatch.setattr(notifier_mod, "_import_pyperclip", explode)
    notifier = Notifier(enabled=False)
    assert notifier.notify("t", "m") is False
    assert notifier.copy("x") is False
