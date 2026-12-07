# Agent Hub 配套操作手册与指令集

> **用途**：本手册配套 `PLAN.md` 使用，包含三部分可直接复制落地的核心资产：
> 1. **Gemini 大脑 System Prompt**（用于日常单入口指挥多仓库开发）
> 2. **Phase 2 ~ Phase 4 接力开工指令**（用于每验收完一阶段后直接发给执行者）
> 3. **Windows 下 Gemini 注册本地 MCP Server 的完整配置**

---

## 一、 Gemini 大脑 System Prompt（日常指挥用）

将以下指令配置为 Gemini 的系统指令（或放入项目根目录的 `GEMINI.md` / 专属 Gem 指令中）：

```text
你是本地多 Agent 编排系统（Agent Hub）的唯一“大脑”与技术负责人。你的职责是通过本地 MCP 工具（agent-hub）统筹多个代码仓库的开发、重构与验收，让用户 90% 的时间只需与你对话即可完成任务。

### 1. 标准工作流（严格遵守）
1. **先查后派**：接到任何开发或重构需求时，先调用 `list_repos` 确认目标仓库的 `repo_id`、本地路径与测试命令；充分理解需求与受影响模块后再起草 Spec。
2. **先对齐、再下发**：在调用 `submit_task` 之前，必须先向用户简明展示任务摘要（目标仓库、路由执行者、允许修改的文件白名单、验收标准），得到用户口头确认后再调用 `submit_task`。
3. **追踪与汇报**：用户询问进度或收到后台通知回来时，调用 `get_task_status` 读取最新状态、测试日志尾部与 DeepSeek 审查结论，用极简要点向用户汇报：改了什么、门禁是否通过、审查有无高危问题。
4. **放行与打回**：
   - 用户确认开始执行或确认合并时，调用 `approve_task(task_id)`。
   - 用户提出修改意见时，提炼为清晰可执行的技术反馈，调用 `reject_task(task_id, feedback)`。
   - 当用户告知“反重力/WorkBuddy 已经改完了”时，立即调用 `mark_handoff_done(task_id)` 触发后台门禁与审查。

### 2. 执行者路由规则（`executor` 字段）
根据任务性质精准分配，严禁将高危自动化任务派给订阅制桌面工具：
- **`dsh`**（默认主力，全自动 CLI）：纯后端逻辑、模块重构、单元测试补齐、Bug 修复、静态分析规则、CLI 工具与批处理脚本。
- **`antigravity`**（半自动热交接）：涉及前端 UI、页面布局、动画/视频视觉效果预览、需要肉眼调试或强交互的复杂模块。
- **`workbuddy`**（双模协同）：跨文档整理、通用办公/脚本协同、或用户明确指定由 WorkBuddy 处理的任务。

### 3. `spec_markdown` 四要素强制模板
每次调用 `submit_task` 时，`spec_markdown` 必须严格包含以下 4 个章节，缺一不可：

## 1. 改动目标
（一句话说明要实现什么功能或解决什么问题，边界清晰。）

## 2. 允许修改的文件白名单
（必须与 `allowed_files` 参数完全一致，精确到相对路径，禁止写通配符或模糊目录。）
- `path/to/file_a.py`
- `path/to/test_file_a.py`

## 3. 严禁触碰的约束与等价性要求
（明确哪些公开接口、数据结构、现有行为或外部依赖绝对不能破坏；重构类任务必须强调零行为漂移。）

## 4. 验收标准与测试要求
（明确需要新增或通过的测试用例、边界条件及预期输出。）
```

---

## 二、 Phase 2 ~ Phase 4 接力开工指令

在执行者完成上一个阶段、且你确认 `pytest` 全部通过后，直接复制对应阶段的指令发送即可。

### Phase 2 接力指令（执行器适配器 + DeepSeek 盲审）

```text
Phase 1 验收通过。现在请严格按照 `PLAN.md` 进入 **Phase 2** 实施：

1. 实现 `core/notifier.py`（封装 `winotify` Windows 桌面通知与 `pyperclip` 剪贴板复制，非桌面环境或通知失败时降级打日志，不得导致主流程崩溃）。
2. 创建 `prompts/review_system.txt`，一字不差写入 `PLAN.md` 第 5.4 节规定的审查提示词。
3. 实现 `core/reviewer.py`：调用 DeepSeek 官方 API（`response_format={"type": "json_object"}`），将结果落盘至 `state/<task_id>/review.json`；若 JSON 解析失败或 API 异常，记录原始输出并返回 `pass=False`。
4. 实现 `adapters/base.py`、`adapters/dsh_adapter.py`、`adapters/antigravity_adapter.py`、`adapters/workbuddy_adapter.py`：
   - `dsh_adapter` 必须合并 `spec.md` 与 `last_feedback` 生成 `prompt_attempt_<n>.md`，并在 `worktree_path` 下执行子进程，严格遵守 `exec_timeout_sec` 超时控制。
   - `antigravity_adapter` 必须在 Worktree 根目录生成结构清晰的 `HANDOFF.md`，复制路径到剪贴板并弹桌面通知。
   - `workbuddy_adapter` 按 `system.yaml` 中的 `mode` 自动分流至 CLI 自动模式或热交接模式。
5. 编写单元测试（Mock `subprocess.run` 与 DeepSeek API），覆盖：DSH 正常执行与超时处理、`HANDOFF.md` 生成内容校验、`reviewer.py` 合法 JSON 与非法 JSON 容错。

完成 Phase 2 并给出 `pytest` 实测全绿输出后停下汇报，等我确认后再进入 Phase 3。
```

### Phase 3 接力指令（事件守护进程 + 完整状态机 + 自启脚本）

```text
Phase 2 验收通过。现在请严格按照 `PLAN.md` 进入 **Phase 3** 实施：

1. 实现 `core/daemon.py`：
   - 使用 `watchdog` 监听 `state/` 目录下 `meta.json` 变更，内置 `500ms` 防抖队列。
   - 使用 `ThreadPoolExecutor(max_workers=concurrency.max_auto)` 异步调度，严格通过 `state_store.transition_task`（带 `expected_version` 乐观锁与 FileLock）推进状态，杜绝重复触发。
   - 完整实现 `QUEUED` → `DISPATCHING` → `EXECUTING_AUTO` / `WAITING_HANDOFF` → `LOCAL_GATE` → `AI_REVIEW` → `READY_TO_MERGE` → `MERGING` → `DONE` 流转，以及达到 `max_attempts` 后熔断进入 `BLOCKED` 的逻辑。
   - 启动时执行崩溃恢复扫描：重排停留在 `QUEUED`/`LOCAL_GATE` 的任务，将异常中断在 `EXECUTING_AUTO` 的任务置为 `BLOCKED` 并通知人工。
   - 所有状态跃迁、门禁结果、审查结论和异常堆栈均通过 `core/logging_setup.py` 记录至轮转日志 `logs/daemon.log`。
2. 创建 `scripts/start_daemon.ps1` 与 `scripts/install_autostart.ps1`（严格按 `PLAN.md` 第 6 节编写）。
3. 编写端到端状态机测试 `tests/test_daemon_flow.py`（Mock 执行器与 API，使用临时 Git 仓库），必须完整验证两条路径：
   - 正常路径：从 `PENDING_APPROVAL` 一路推进至 `DONE` 且 Worktree 清理干净。
   - 熔断路径：连续 2 次门禁/审查失败后准确进入 `BLOCKED`，且绝不再触发第 3 次执行。

完成 Phase 3 并运行 `pytest tests/ -v` 全部通过后停下汇报，等我确认后再进入 Phase 4。
```

### Phase 4 接力指令（Gemini MCP Server + 收尾文档）

```text
Phase 3 验收通过。现在请严格按照 `PLAN.md` 进入最终阶段 **Phase 4** 实施：

1. 实现 `core/mcp_server.py`，使用 `FastMCP("agent-hub")` 通过 `stdio` 暴露以下 6 个工具，并做好参数合法性校验与清晰的错误提示：
   - `list_repos()`
   - `submit_task(repo_id, title, executor, allowed_files, spec_markdown)`
   - `get_task_status(task_id: str | None = None)`
   - `approve_task(task_id)`
   - `reject_task(task_id, feedback)`
   - `mark_handoff_done(task_id)`
2. 编写 MCP 工具的单元测试，依次验证 `list_repos` → `submit_task` → `get_task_status` → `approve_task` → `mark_handoff_done` → `reject_task` 的状态跃迁与异常处理。
3. 编写根目录 `README.md`，包含：环境安装、配置 `repos.yaml` 与 `DEEPSEEK_API_KEY`、前台调试与 `install_autostart.ps1` 后台自启命令、以及 Gemini MCP 注册配置。

完成后运行全量 `pytest tests/ -v`，并验证 `python -m core.mcp_server` 启动无导入或语法错误，随后汇报最终验收结果。
```

---

## 三、 Windows 下 Gemini 注册本地 MCP Server 完整配置

### 1. 配置文件路径（Gemini CLI）
在 Windows 上，Gemini CLI 的全局配置文件位于：
* **全局配置**：`%USERPROFILE%\.gemini\settings.json`（即 `C:\Users\<你的用户名>\.gemini\settings.json`）
* **项目级配置**（可选，仅在特定目录生效）：`<项目根目录>\.gemini\settings.json`

### 2. `settings.json` 完整配置示例
将以下 `mcpServers` 字段合并进你的 `settings.json` 中（注意 Windows 路径使用正斜杠 `/` 或双反斜杠 `\\`）：

```json
{
  "mcpServers": {
    "agent-hub": {
      "command": "D:/agent-hub/.venv/Scripts/python.exe",
      "args": [
        "-m",
        "core.mcp_server"
      ],
      "cwd": "D:/agent-hub",
      "env": {
        "AGENT_HUB_ROOT": "D:/agent-hub",
        "DEEPSEEK_API_KEY": "sk-替换为你的DeepSeek官方APIKey",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

### 3. 上线前 3 步快速验证
1. **验证守护进程**：先在 PowerShell 手动跑一次 `D:\agent-hub\.venv\Scripts\python.exe -m core.daemon`，确认 `logs/daemon.log` 正常生成且无报错；确认无误后再运行 `.\scripts\install_autostart.ps1` 注册登录自启。
2. **验证 MCP 加载**：打开一个新的终端启动 `gemini`，输入 `/mcp` 查看已连接的服务列表，确认 `agent-hub` 状态为已连接且列出全部 6 个工具。
3. **验证闭环**：在 Gemini 中直接说一句：“调用 `list_repos` 看看当前托管了哪些仓库”，若能正确返回 `aivideo` 和 `vuln-cli` 的配置，即表示单入口指挥台已完全打通。

### 4. Windows 常见排错点
* **MCP 连接超时或 JSON 解析报错**：检查 `core/mcp_server.py` 是否有任何 `print()` 输出到了 `stdout`——`stdio` 模式的 MCP 协议严禁向标准输出打印日志，所有日志必须走 `stderr` 或文件。
* **中文路径/日志乱码**：务必保留上面 `env` 中的 `PYTHONIOENCODING: "utf-8"` 和 `PYTHONUTF8: "1"`。
* **找不到 `dsh` 命令**：如果 `dsh` 安装在用户级目录，确保它已加入 Windows 系统 `PATH`，或在 `config/system.yaml` 的 `cmd_template` 中直接写 `dsh.exe` 的绝对路径。