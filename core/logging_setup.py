"""日志初始化：轮转文件日志 + 可选 stderr 输出。"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

from .paths import HubPaths

_FORMAT = "%(asctime)s %(levelname)-8s [%(threadName)s] %(name)s: %(message)s"
_configured = False


def setup_logging(
    paths: HubPaths,
    *,
    level: int = logging.INFO,
    console: bool = True,
    force: bool = False,
) -> Path:
    """配置根 logger，返回日志文件路径。

    重复调用默认幂等；测试需要时可用 ``force=True`` 重建 handler。
    """
    global _configured
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = paths.log_file
    if _configured and not force:
        return log_file

    root = logging.getLogger()
    if force:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()

    root.setLevel(level)
    formatter = logging.Formatter(_FORMAT)

    file_handler = logging.handlers.RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    if console:
        stream_handler = logging.StreamHandler(stream=sys.stderr)
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)

    # 第三方库降噪
    logging.getLogger("watchdog").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    _configured = True
    return log_file
