# Agent Hub

本地多 Agent 编排系统：**Gemini 大脑**通过本地 MCP Server（stdio）统一指挥多个代码仓库——
DSH 全自动执行、Antigravity / WorkBuddy 人工热交接，全部在隔离 Git worktree 中完成，
再由**本地门禁**与 **DeepSeek 独立盲审**双重把关，人工批准后自动合并回主分支。

```
┌──────────────┐   MCP(stdio)   ┌────────────────────────────────────────────────┐
│  Gemini CLI  │ ◀────────────▶ │ core/mcp_server.py（6 个工具）                 │
│  （唯一大脑）│                └───────────────┬────────────────────────────────┘
└──────────────┘                                │ 写 state/<task_id>/meta.json
                                                ▼
                                   ┌────────────────────────┐
                                   │ watchdog 守护进程        │
                                   │ core/daemon.py          │
                                   │ 500ms 防抖 + 线程池 + 乐观锁│
                                   └───────┬────────────────┘
                    ┌───────────────────────┼──────────────────────────┐
                    ▼                       ▼                          ▼
          DSH 全自动适配器        Antigravity/WorkBuddy 热交接    本地门禁 + DeepSeek 盲审
          （子进程执行）          （生成 HANDOFF.md）             （白名单/测试/JSON 审查）
                    └───────────────────────┼──────────────────────────┘
                                            ▼
                                  Git worktree → 人工批准 → 合并 → 清理
```

## 目录结构

```
agent-hub/
├── config/
│   ├── repos.yaml          # 托管仓库清单（repo_id / path / 测试命令）
│   └── system.yaml         # 并发、超时、审查模型、执行器命令模板
├── core/
│   ├── config.py           # 配置加载与校验
│   ├── paths.py            # 所有运行时路径
│   ├── models.py           # 任务状态机与 Task 数据模型
│   ├── state_store.py      # meta.json + FileLock + 乐观锁状态跃迁
│   ├── spec.py             # spec 四要素模板 / 白名单校验
│   ├── git_ops.py          # worktree 隔离、diff、提交、合并
│   ├── diff_guard.py       # 白名单越界检查
│   ├── process.py          # 子进程执行（超时、进程树清理、日志落盘）
│   ├── gate.py             # 本地门禁
│   ├── reviewer.py         # DeepSeek 盲审
│   ├── notifier.py         # Windows 通知 + 剪贴板（失败降级）
│   ├── daemon.py           # 事件守护进程（python -m core.daemon）
│   ├── service.py          # 6 个 MCP 工具的业务实现
│   ├── mcp_server.py       # FastMCP stdio 服务（python -m core.mcp_server）
│   └── logging_setup.py    # logs/daemon.log 轮转日志
├── adapters/
│   ├── base.py             # 提示词构建 / 命令渲染 / HANDOFF.md
│   ├── dsh_adapter.py      # 全自动
│   ├── antigravity_adapter.py
│   └── workbuddy_adapter.py
├── prompts/review_system.txt   # DeepSeek 盲审提示词（可按团队规范调整）
├── scripts/
│   ├── start_daemon.ps1        # 前台启动
│   └── install_autostart.ps1   # 注册/移除登录自启
├── tests/                      # 95 个 pytest 用例
├── state/<task_id>/            # 运行时：meta.json / spec.md / prompt / 日志 / review
├── logs/daemon.log             # 运行时日志（5MB × 5 轮转）
└── .worktrees/<task_id>/       # 每个任务的隔离工作树
```

## 1. 环境安装

```powershell
cd C:\myFloders\git\agent-hub
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

> `requirements.txt` 固定了 `mcp>=1.2,<2`：本项目使用 1.x 的 `FastMCP` 接口，mcp 2.x 已将其改名为 `MCPServer`。

## 2. 配置

### 2.1 `config/repos.yaml` —— 托管仓库

```yaml
repos:
  aivideo:
    path: C:/myFloders/git/aiVideo   # 仓库绝对路径（也可相对 Agent Hub 根目录）
    default_branch: master           # 合并目标分支，也作为 worktree 基线
    test_cmd: python -m pytest -q    # 本地门禁命令（worktree 根目录执行，exit 0 才通过）
    test_timeout_sec: 900
    enabled: true                    # 可选，false 时只展示、不可派单
```

### 2.2 `config/system.yaml` —— 全局参数

| 配置 | 含义 | 默认 |
| --- | --- | --- |
| `concurrency.max_auto` | 同时自动执行任务数 | 2 |
| `execution.exec_timeout_sec` | 单次执行器子进程超时 | 1800 |
| `execution.max_attempts` | 单任务最大执行次数，达到后熔断 BLOCKED | 2 |
| `daemon.debounce_ms` | meta.json 变更防抖窗口 | 500 |
| `review.base_url/model/timeout_sec/max_diff_chars` | DeepSeek 盲审参数 | `deepseek-chat` |
| `adapters.dsh.cmd_template` | DSH 命令模板，支持 `{prompt_file}` `{worktree_path}` `{repo_path}` `{task_id}` `{attempt}` | `dsh headless "…{prompt_file}…"` |
| `adapters.workbuddy.mode` | `auto`（CLI 子进程）/ `handoff`（热交接） | `handoff` |
| `adapters.antigravity` | 热交接，无需命令模板 | `{}` |

> `dsh` / `workbuddy` 若不在 PATH，请把 `cmd_template` 写成可执行文件绝对路径。
> DSH 的 `cmd_template` 采用 `dsh headless "<提示词>"` 单次任务模式，`prompt_file` 是绝对路径。

### 2.3 DeepSeek API Key

```powershell
# 当前会话
$env:DEEPSEEK_API_KEY = "sk-..."
# 永久（用户级，需新开终端生效）
[Environment]::SetEnvironmentVariable('DEEPSEEK_API_KEY', 'sk-...', 'User')
```

未配置 Key 时任务仍可派发与执行，但盲审必然返回 `pass=false` 并最终熔断为 `BLOCKED`。

## 3. 状态机

| 状态 | 含义 | 下一步 |
| --- | --- | --- |
| `PENDING_APPROVAL` | 任务已创建，等待用户批准 | `approve_task` → `QUEUED`；`reject_task` → `BLOCKED` |
| `QUEUED` | 已入队 | 守护进程 → `DISPATCHING` |
| `DISPATCHING` | 创建 worktree / 执行器运行中 | `EXECUTING_AUTO` 或 `WAITING_HANDOFF` |
| `EXECUTING_AUTO` | 自动执行结束 | → `LOCAL_GATE` |
| `WAITING_HANDOFF` | 等待人工热交接 | `mark_handoff_done` → `LOCAL_GATE` |
| `LOCAL_GATE` | 白名单校验 + 仓库测试 | 通过 → `AI_REVIEW`；失败 → 返工/熔断 |
| `AI_REVIEW` | DeepSeek 盲审 | 通过 → `READY_TO_MERGE`；不通过 → 返工/熔断 |
| `READY_TO_MERGE` | 等待人工批准合并 | `approve_task` → `MERGING`；`reject_task` → `QUEUED` |
| `MERGING` | 自动提交并合并主分支 | → `DONE` |
| `DONE` | 已合并，worktree 已清理 | — |
| `BLOCKED` | 熔断 / 被打回，等待人工 | `reject_task` 可重新排队（重置重试次数） |

- **返工**：门禁失败、盲审不通过、执行器异常都会把反馈写入 `last_feedback` 并重新排队；
  执行器下一次会收到 `prompt_attempt_<n>.md`（含完整 Spec + 上一轮反馈 + 越界/失败详情）。
- **熔断**：`attempt >= max_attempts` 时进入 `BLOCKED`，绝不触发第 N+1 次执行。
- **崩溃恢复**：守护进程启动时重新排队停在 `QUEUED`/`LOCAL_GATE`/`AI_REVIEW` 的任务；
  停留在 `DISPATCHING`/`EXECUTING_AUTO`/`MERGING` 的任务视为异常中断 → `BLOCKED` 并通知人工。

## 4. 运行

### 4.1 前台调试

```powershell
# 只做一次崩溃恢复并同步处理可推进任务，然后退出（适合排查）
.\scripts\start_daemon.ps1 -Once
# 或
.\.venv\Scripts\python.exe -m core.daemon --once

# 常驻前台（Ctrl+C 退出）
.\scripts\start_daemon.ps1
```

日志：`logs/daemon.log`（同时输出控制台）。

### 4.2 登录自启（Windows）

```powershell
# 注册：在「启动」文件夹创建 AgentHubDaemon.lnk，登录后隐藏窗口运行
.\scripts\install_autostart.ps1
# 移除
.\scripts\install_autostart.ps1 -Uninstall
```

### 4.3 MCP Server 自检

```powershell
.\.venv\Scripts\python.exe -m core.mcp_server --check
```

应输出托管仓库列表与 6 个已注册工具名，退出码 0。stdio 模式下**严禁向 stdout 打印日志**，
本项目所有日志写 `logs/daemon.log`（`--check` 的检查结果写 stderr）。

## 5. 在 Gemini 中注册 MCP Server

编辑 `C:\Users\<用户名>\.gemini\settings.json`（全局）或项目级 `<项目>\.gemini\settings.json`：

```json
{
  "mcpServers": {
    "agent-hub": {
      "command": "C:/myFloders/git/agent-hub/.venv/Scripts/python.exe",
      "args": ["-m", "core.mcp_server"],
      "cwd": "C:/myFloders/git/agent-hub",
      "env": {
        "AGENT_HUB_ROOT": "C:/myFloders/git/agent-hub",
        "DEEPSEEK_API_KEY": "sk-替换为你的DeepSeek官方APIKey",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

把手册第一部分（`agent_hub.md` 的「Gemini 大脑 System Prompt」）配置为 Gemini 系统指令或项目
`GEMINI.md`，即可获得「先查后派、先对齐再下发、追踪汇报、放行打回」的标准工作流。

### MCP 工具

| 工具 | 作用 |
| --- | --- |
| `list_repos()` | 列出仓库 `repo_id`、路径、默认分支、测试命令、可用性 |
| `submit_task(repo_id, title, executor, allowed_files, spec_markdown)` | 创建任务（`PENDING_APPROVAL`），强制校验 Spec 四要素与白名单一致性 |
| `get_task_status(task_id=None)` | 查看任务状态、门禁日志尾部、审查结论；不传 `task_id` 返回全部摘要 |
| `approve_task(task_id)` | `PENDING_APPROVAL` → 执行；`READY_TO_MERGE` → 合并 |
| `reject_task(task_id, feedback)` | 写入返工反馈并重新排队；次数耗尽则 BLOCKED；BLOCKED 时可恢复 |
| `mark_handoff_done(task_id)` | 热交接完成后触发本地门禁与盲审 |

`submit_task` 的 `spec_markdown` 必须包含以下四节，且第 2 节反引号文件列表与 `allowed_files` 完全一致：

```markdown
## 1. 改动目标
## 2. 允许修改的文件白名单
- `path/to/file.py`
## 3. 严禁触碰的约束与等价性要求
## 4. 验收标准与测试要求
```

## 6. 验证清单

```powershell
# 1) 全量测试
.\.venv\Scripts\python.exe -m pytest tests -q

# 2) 守护进程自检（无任务时应正常退出，并生成 logs/daemon.log）
.\scripts\start_daemon.ps1 -Once

# 3) MCP Server 自检（应列出 6 个工具）
.\.venv\Scripts\python.exe -m core.mcp_server --check

# 4) Gemini 内输入 /mcp，确认 agent-hub 已连接并列出 6 个工具；
#    再说一句「调用 list_repos 看看当前托管了哪些仓库」验证闭环。
```

## 7. 测试

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

覆盖：状态机/乐观锁并发、Spec 校验、Git worktree 与合并、白名单门禁（含超时）、通知降级、
盲审 JSON 容错、三个执行器适配器、防抖队列、崩溃恢复、两条端到端路径
（正常合并到 `DONE` 且清理工作树；连续两次失败精确进入 `BLOCKED` 且不再执行第三次）、
MCP 6 个工具的完整状态跃迁与参数校验。

## 8. 常见排错

| 现象 | 处理 |
| --- | --- |
| MCP 连接超时 / JSON 解析报错 | 检查是否有 `print()` 输出到 stdout；stdio 模式只能写 stderr / 文件 |
| 中文路径或日志乱码 | 保留 MCP `env` 中的 `PYTHONIOENCODING=utf-8`、`PYTHONUTF8=1`；脚本已设置控制台 UTF-8 |
| 找不到 `dsh` / `workbuddy` 命令 | 把 `config/system.yaml` 的 `cmd_template` 改成可执行文件绝对路径 |
| 任务直接 `BLOCKED`，错误为「准备工作树失败」 | 检查 `repos.yaml` 路径、`default_branch` 是否存在、主仓库是否可 `git worktree add` |
| 盲审总是失败 | 是否配置 `DEEPSEEK_API_KEY`；`review.model` / `base_url` 是否正确；查看 `state/<id>/review.json` 与 `review_raw.txt` |
| 门禁报「白名单越界」 | 执行器改动了 `allowed_files` 之外的文件；反馈会列出具体路径，返工即可 |
| 主仓库有未提交改动导致合并失败 | 自动合并要求主仓库已跟踪文件干净（`git status --porcelain -uno` 为空） |
| 桌面通知/剪贴板不可用 | 自动降级为日志，不影响主流程（`winotify` 需要 Windows） |
| MCP 工具调用卡住不返回（自建工具时） | 工具线程中 `subprocess` 继承 MCP 的 stdin 协议管道会挂起；本项目 `git_ops` / `process` 已统一 `stdin=DEVNULL`，自行扩展时也必须这样做 |
| `state/` 或 `logs/` 不该提交 | 已在 `.gitignore` 忽略；任务目录仅本机运行态 |
| 需要人工排查 BLOCKED | 任务 worktree 保留在 `.worktrees/<task_id>/`，日志在 `state/<task_id>/` 与 `logs/daemon.log` |

## 9. 设计约束（安全边界）

1. **隔离**：每个任务使用独立 worktree + 独立分支 `agenthub/<task_id>`，主仓库不会被执行器直接改动。
2. **白名单**：门禁在跑测试前先检查变更文件，任何越界改动直接判失败并回到执行器返工。
3. **双重把关**：本地测试通过后仍需 DeepSeek 盲审通过，才算 `READY_TO_MERGE`；合并永远需要人工 `approve_task`。
4. **不可重复推进**：所有状态变更都经过 `StateStore.transition_task` 的 FileLock + `expected_version` 乐观锁。
5. **熔断**：失败次数达到 `max_attempts` 立即 `BLOCKED`，不会无限重试烧 token；人工可通过 `reject_task` 恢复。
6. **不自动 push**：合并只发生在本地主分支，推送远端由人工决定。
