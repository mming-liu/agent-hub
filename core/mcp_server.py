"""Agent Hub MCP Server（stdio 传输，FastMCP）。

注意：stdio 模式下 stdout 专供 MCP 协议使用，本模块**严禁**向 stdout
打印任何内容；日志统一写 logs/daemon.log，检查模式写 stderr。
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP

from .config import HubConfig
from .logging_setup import setup_logging
from .notifier import Notifier
from .service import AgentHubService

logger = logging.getLogger(__name__)

mcp = FastMCP("agent-hub")

_service: AgentHubService | None = None


def get_service() -> AgentHubService:
    """惰性初始化服务（配置在首次工具调用时加载）。"""
    global _service
    if _service is None:
        config = HubConfig.load()
        config.paths.ensure_runtime_dirs()
        setup_logging(config.paths, console=False)
        _service = AgentHubService(config, notifier=Notifier())
        logger.info("Agent Hub MCP 服务已就绪 root=%s", config.paths.root)
    return _service


def reset_service(service: AgentHubService | None = None) -> None:
    """测试用：注入或重置服务实例。"""
    global _service
    _service = service


@mcp.tool()
def list_repos() -> dict[str, Any]:
    """列出 Agent Hub 当前托管的所有仓库及其 repo_id、本地路径、默认分支、测试命令与启用状态。"""
    return get_service().list_repos()


@mcp.tool()
def submit_task(
    repo_id: str,
    title: str,
    executor: str,
    allowed_files: list[str],
    spec_markdown: str,
) -> dict[str, Any]:
    """创建任务并等待用户批准。executor 为 dsh / antigravity / workbuddy；spec_markdown 必须包含四要素章节且第 2 节文件白名单与 allowed_files 完全一致。"""
    return get_service().submit_task(
        repo_id=repo_id,
        title=title,
        executor=executor,
        allowed_files=allowed_files,
        spec_markdown=spec_markdown,
    )


@mcp.tool()
def get_task_status(task_id: str | None = None) -> dict[str, Any]:
    """读取任务最新状态、门禁日志尾部与 AI 审查结论；task_id 为空时返回全部任务摘要。"""
    return get_service().get_task_status(task_id)


@mcp.tool()
def approve_task(task_id: str) -> dict[str, Any]:
    """放行任务：PENDING_APPROVAL 时开始执行；READY_TO_MERGE 时批准合并。"""
    return get_service().approve_task(task_id)


@mcp.tool()
def reject_task(task_id: str, feedback: str) -> dict[str, Any]:
    """打回任务：把技术反馈写入 last_feedback 并重新排队（或熔断），执行器下一轮会看到该反馈。"""
    return get_service().reject_task(task_id, feedback)


@mcp.tool()
def mark_handoff_done(task_id: str) -> dict[str, Any]:
    """热交接场景下，用户告知已完成改动后调用，任务进入本地门禁与 AI 盲审。"""
    return get_service().mark_handoff_done(task_id)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--check" in args:
        service = get_service()
        payload = service.list_repos()
        sys.stderr.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        tools = sorted(mcp._tool_manager._tools)  # noqa: SLF001 - 仅用于自检
        sys.stderr.write(f"agent-hub MCP 工具已注册: {', '.join(tools)}\n")
        return 0 if payload.get("ok") else 1
    get_service()
    logger.info("启动 MCP Server（stdio）")
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
