"""Windows 桌面通知与剪贴板封装；不可用时降级为日志，绝不炸主流程。"""

from __future__ import annotations

import logging
from typing import Callable

logger = logging.getLogger(__name__)

ToastBackend = Callable[[str, str], None]
ClipboardBackend = Callable[[str], None]


def _import_winotify_notification() -> type:
    from winotify import Notification  # 仅 Windows 可用

    return Notification


def _import_pyperclip() -> object:
    import pyperclip

    return pyperclip


class Notifier:
    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled
        self._toast: ToastBackend | None = None
        self._clipboard: ClipboardBackend | None = None

    def _load_toast(self) -> ToastBackend:
        notification_cls = _import_winotify_notification()

        def toast(title: str, message: str) -> None:
            notification = notification_cls(app_id="Agent Hub", title=title, msg=message)
            notification.show()

        return toast

    def _load_clipboard(self) -> ClipboardBackend:
        pyperclip = _import_pyperclip()
        return pyperclip.copy

    def notify(self, title: str, message: str) -> bool:
        """弹桌面通知；失败返回 False 并写日志。"""
        logger.info("通知 | %s | %s", title, message)
        if not self.enabled:
            return False
        try:
            if self._toast is None:
                self._toast = self._load_toast()
            self._toast(title, message)
            return True
        except Exception:  # noqa: BLE001 - 通知失败不影响主流程
            logger.warning("桌面通知不可用，已降级为日志（title=%s）", title)
            return False

    def copy(self, text: str) -> bool:
        """复制文本到剪贴板；失败返回 False 并写日志。"""
        if not self.enabled:
            return False
        try:
            if self._clipboard is None:
                self._clipboard = self._load_clipboard()
            self._clipboard(text)
            return True
        except Exception:  # noqa: BLE001 - 剪贴板失败不影响主流程
            logger.warning("剪贴板不可用，已降级为日志（长度=%s）", len(text))
            return False
