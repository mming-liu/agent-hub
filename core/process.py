"""子进程执行封装：统一日志落盘、超时与进程树清理。"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

logger = logging.getLogger(__name__)

_MAX_LOG_CHARS = 200_000
_TAIL_CHARS = 8_000


@dataclass(frozen=True)
class ProcessResult:
    exit_code: int | None
    timed_out: bool
    log_path: Path
    output_tail: str
    duration_sec: float

    @property
    def ok(self) -> bool:
        return not self.timed_out and self.exit_code == 0


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    """尽力杀掉整个进程树，避免执行器留下孤儿进程。"""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        else:
            proc.kill()
    except Exception:  # noqa: BLE001 - 清理失败只记录
        logger.warning("终止子进程失败 pid=%s", proc.pid, exc_info=True)


def _write_log(log_path: Path, header: str, output: str) -> None:
    stored = output
    if len(stored) > _MAX_LOG_CHARS:
        stored = "...（前部输出已截断）...\n" + stored[-_MAX_LOG_CHARS:]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(header + stored, encoding="utf-8", errors="replace")


def run_command(
    command: str | Sequence[str],
    *,
    cwd: str | Path,
    timeout: int,
    log_path: str | Path,
    env: Mapping[str, str] | None = None,
    shell: bool = False,
) -> ProcessResult:
    """执行命令并把完整输出落盘，返回退出码与输出尾部。"""
    cwd_path = Path(cwd)
    log_file = Path(log_path)

    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    if env:
        child_env.update({str(key): str(value) for key, value in env.items()})

    display = command if isinstance(command, str) else " ".join(command)
    start = time.monotonic()
    logger.info("启动子进程 cwd=%s timeout=%ss cmd=%s", cwd_path, timeout, display)

    try:
        proc: subprocess.Popen[str] = subprocess.Popen(
            command,
            cwd=str(cwd_path),
            env=child_env,
            shell=shell,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        duration = time.monotonic() - start
        message = f"无法启动进程: {exc}"
        _write_log(
            log_file,
            f"# cmd: {display}\n# cwd: {cwd_path}\n# 启动失败\n\n",
            message,
        )
        logger.error("%s cmd=%s", message, display)
        return ProcessResult(
            exit_code=None,
            timed_out=False,
            log_path=log_file,
            output_tail=message,
            duration_sec=duration,
        )

    timed_out = False
    output = ""
    exit_code: int | None
    try:
        output, _ = proc.communicate(timeout=timeout)
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        logger.warning("子进程超时，准备终止 pid=%s timeout=%ss", proc.pid, timeout)
        _kill_tree(proc)
        try:
            output, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            output = ""
        exit_code = None

    duration = time.monotonic() - start
    output = output or ""
    header = (
        f"# cmd: {display}\n"
        f"# cwd: {cwd_path}\n"
        f"# exit_code: {exit_code}\n"
        f"# timed_out: {timed_out}\n"
        f"# duration_sec: {duration:.2f}\n\n"
    )
    _write_log(log_file, header, output)
    logger.info(
        "子进程结束 exit_code=%s timed_out=%s duration=%.2fs log=%s",
        exit_code,
        timed_out,
        duration,
        log_file,
    )
    return ProcessResult(
        exit_code=exit_code,
        timed_out=timed_out,
        log_path=log_file,
        output_tail=output[-_TAIL_CHARS:] if output else "",
        duration_sec=duration,
    )
