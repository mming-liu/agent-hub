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
├── examples/
│   └── first-task-aivideo.md   # aivideo 零风险首单（可直接交给 Gemini 大脑）
├── scripts/
│   ├── start_daemon.ps1        # 前台启动
│   └── install_autostart.ps1   # 注册/移除登录自启
├── tests/                      # 105 个 pytest 用例
├── state/<task_id>/            # 运行时：meta.json / spec.md / prompt / 日志 / review
├── logs/daemon.log             # 运行时日志（5MB × 5 轮转）
└── .worktrees/<task_id>/       # 每个任务的隔离工作树
```

## 1. 环境安装

```powershell
cd C:\myFloders\git\agent-hub
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Gemini 大脑（Gemini CLI，需要 Node.js >= 20）
npm install -g @google/gemini-cli
gemini --version
```

> `requirements.txt` 固定了 `mcp>=1.2,<2`：本项目使用 1.x 的 `FastMCP` 接口，mcp 2.x 已将其改名为 `MCPServer`。

## 2. 配置

### 2.1 `config/repos.yaml` —— 托管仓库

```yaml
repos:
  aivideo:
    path: C:/myFloders/git/aiVideo   # 仓库绝对路径（也可相对 Agent Hub 根目录）
    default_branch: master           # 合并目标分支，也作为 worktree 基线
    test_cmd: >-                     # 本地门禁命令（worktree 根目录执行，exit 0 才通过）
      python -m pytest -q -p no:cacheprovider
      tests/shared tests/tools tests/test_content_binding_ratchet.py
    test_timeout_sec: 900
    enabled: true                    # 可选，false 时只展示、不可派单
    local_files:                     # 可选：复制到干净 worktree 的本地忽略文件
      - .env.keys
      - .env
```

> **门禁命令怎么选**：门禁在每个任务的干净 worktree 里跑，必须**基线全绿且足够快**。
> 大仓库（如 aivideo 全量 5588 用例、历史基线未知，且本机删除审计会打断单进程全量）
> 建议先用稳定的子集作为门禁（示例约 60s），需要更严格时再扩大到全量并预留 10–20 分钟超时。
>
> **`local_files` 的用途**：`.env.keys` 这类被 gitignore 的本地文件不会进入新建的 worktree，
> 但测试可能需要。Agent Hub 会在创建 worktree 后从主仓库复制这些文件；**只允许仓库忽略的文件**，
> 否则会拒绝执行（避免密钥被提交或触发白名单越界）。注意这些文件会随 worktree 保留到任务结束。

### 2.2 `config/system.yaml` —— 全局参数

| 配置 | 含义 | 默认 |
| --- | --- | --- |
| `concurrency.max_auto` | 同时自动执行任务数 | 2 |
| `execution.exec_timeout_sec` | 单次执行器子进程超时 | 1800 |
| `execution.max_attempts` | 单任务最大执行次数，达到后熔断 BLOCKED | 2 |
| `daemon.debounce_ms` | meta.json 变更防抖窗口 | 500 |
| `review.base_url/model/timeout_sec/max_diff_chars` | 盲审模型参数（当前 OpenCode Go） | `https://opencode.ai/inference/go/openai/v1` / `deepseek-v4.1-flash` |
| `review.api_key_env` | 盲审凭据所在环境变量名 | `AGENT_HUB_REVIEW_API_KEY` |
| `review.extra_headers` | 盲审额外请求头（OpenCode Go 网关需要 `x-opencode-session`） | `{x-opencode-session: agent-hub-review}` |
| `adapters.dsh.cmd_template` | DSH 命令模板，支持 `{prompt_file}` `{worktree_path}` `{repo_path}` `{task_id}` `{attempt}` | `dsh headless "…{prompt_file}…"` |
| `adapters.dsh.env` | 传给执行器子进程的环境变量（覆盖仓库级 `env`） | `DSH_PERMISSION_MODE=danger-full-access` |
| `adapters.workbuddy.mode` | `auto`（CLI 子进程）/ `handoff`（热交接） | `handoff` |
| `adapters.antigravity` | 热交接，无需命令模板 | `{}` |

> `dsh` / `workbuddy` 若不在 PATH，请把 `cmd_template` 写成可执行文件绝对路径。
> DSH 的 `cmd_template` 采用 `dsh headless "<提示词>"` 单次任务模式，`prompt_file` 是绝对路径。
>
> **配置字段以本文件与 `core/config.py` 为准**：节点名是 `adapters`（不是 `executors`），
> `cmd_template` 是**字符串**（不是数组），分支字段是 `default_branch`（不是 `base_branch`）；
> 本机真实 DSH 没有 `dsh run --prompt-file` 子命令（实测报 `profile "run" does not exist`），
> 请勿套用其他项目的模板。权限保护由每个任务的 `allowed_files` 白名单强制执行，不需要
> `protected_paths` / `lint_cmd` 之类的额外字段。
> **Windows 沙箱说明**：本机 DSH 的 `workspace-write` 沙箱 runner 在 worktree 上执行命令时
> 会报 `SetNamedSecurityInfoW failed (Win32 5): grantWrite(...)` 并拒绝所有 shell 命令，
> 因此默认用 `DSH_PERMISSION_MODE=danger-full-access` 关闭 DSH 自身沙箱。隔离性仍由
> 「独立 worktree + `allowed_files` 白名单 + 本地门禁 + 盲审」保证，且合并必须人工批准；
> 若你的机器沙箱正常，可删除该 env 以恢复 `workspace-write`。

### 2.3 模型通道总览（当前：执行器与盲审都走 OpenCode Go 订阅）

| 环节 | 模型通道 | 凭据归属 |
| --- | --- | --- |
| Gemini（大脑，MCP 调度） | Google Gemini | Gemini CLI 的 Google OAuth |
| DSH（执行器，真正写代码） | `provider: opencode-go` / `deepseek-v4.1-flash` | DSH 自己的凭据库 `OPENCODE_GO_API_KEY` |
| 盲审 reviewer（第二道关） | OpenCode Go 网关 / `deepseek-v4.1-flash` | 用户环境变量 `AGENT_HUB_REVIEW_API_KEY`（`oc_sk…`） |
| WorkBuddy | 本机无 CLI，`handoff` 人工热交接 | 不调用模型 API |

**Agent Hub 本身不指定、不注入任何 DSH 的模型 Key**：执行器的 provider/model/凭据完全由 DSH 的
headless profile 决定（见 2.4），Agent Hub 只负责 `dsh headless` 子进程与 `DSH_PERMISSION_MODE`。

### 2.3.1 盲审凭据配置（agent-hub 侧）

**A. OpenCode Go 订阅额度（当前配置）**——复用 aivideo 的 `AGENT_PLAN_API_KEY`（`oc_sk…`），
计费走订阅 allowance（响应 usage 里 `billing_source: "go"`），不消耗 DeepSeek 官方余额：

```powershell
# 从 aivideo 的 .env.keys 复制 AGENT_PLAN_API_KEY 到本机用户环境（不回显密钥）
$line = Get-Content C:\myFloders\git\aiVideo\.env.keys | Where-Object { $_ -match '^\s*AGENT_PLAN_API_KEY\s*=' }
$key = ($line -split '=', 2)[1].Trim()
[Environment]::SetEnvironmentVariable('AGENT_HUB_REVIEW_API_KEY', $key, 'User')
# 新开终端后验证
.\.venv\Scripts\python.exe .\scripts\check_key.py
```

```yaml
review:
  base_url: https://opencode.ai/inference/go/openai/v1
  model: deepseek-v4.1-flash
  api_key_env: AGENT_HUB_REVIEW_API_KEY
  extra_headers:
    x-opencode-session: agent-hub-review   # 网关要求；任意稳定值即可
```

**B. DeepSeek 官方 API（可选回退）**——使用官方平台 Key（按量扣官方余额）：

```powershell
[Environment]::SetEnvironmentVariable('DEEPSEEK_API_KEY', 'sk-...', 'User')
```

```yaml
review:
  base_url: https://api.deepseek.com
  model: deepseek-chat
  api_key_env: DEEPSEEK_API_KEY
  # 删除 extra_headers
```

两种方式都需要**新开终端**让环境变量生效；修改后重启守护进程。未配置凭据时任务仍可派发与执行，
但盲审必然返回 `pass=false` 并最终熔断为 `BLOCKED`。

### 2.4 执行器（DSH headless）的模型通道

执行器不需要 Agent Hub 做任何模型/Key 配置，只有两件本机 DSH 侧的事：

- **profile 文件**：`C:\Users\<用户名>\.dsh\profiles\headless\cordis.patch.yml`
  中把 `agent-default-model` 指向 pi-ai 的 `opencode-go` 路由（本机已配置）：
  ```yaml
  - id: llm-pi-ai
    config:
      providers:
        opencode-go:
          models:
            - id: deepseek-v4.1-flash
              name: DeepSeek V4.1 Flash
  - id: agent-default-model
    config:
      provider: opencode-go
      model: deepseek-v4.1-flash
      reasoningEffort: max
  ```
- **凭据**：DSH 凭据库中的 `OPENCODE_GO_API_KEY`（由 DSH 自己管理，配置文件不写明文）。

校验与回退：

```powershell
# 查看合成后的 headless 默认模型（应出现 provider: opencode-go）
dsh --dump-config --profile headless | Select-String 'provider: opencode-go'
# 或直接跑一键自检，其中包含「DSH headless 模型通道」检查
.\scripts\check_ready.ps1
```

> 本机修改前的备份：`~/.dsh/profiles/headless/cordis.patch.yml.bak.20261208-101152`；
> 恢复该备份即可回到 DSH 默认的 `deepseek-official` 通道，Agent Hub 侧无需任何改动。
>
> ⚠️ **不要**在用户环境变量里保留 `DEEPSEEK_API_KEY`：DSH 的 `deepseek-official` 路由优先读它
> （实测伪造该变量会直接 AUTH 失败），会让执行器绕过 OpenCode Go 改走官方通道。Agent Hub 的
> 盲审只读 `AGENT_HUB_REVIEW_API_KEY`，与本变量无关。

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

> 守护进程带**单实例锁**（`logs/daemon.lock`）：重复启动会自动拒绝并退出码 0，
> 不会出现两个 watcher 同时推进任务。若确认没有实例但提示锁被占用，可删除该锁文件后重试。
> （启动脚本拉起的 venv `python.exe` 会再拉起真实解释器，任务管理器里看到一对父子进程属正常。）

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

### 4.4 一键就绪自检（推荐每次启动前跑）

```powershell
# 检查：虚拟环境 / 配置 / dsh 命令 / DSH headless 模型通道（opencode-go）/
#       盲审凭据（含真实网关探活）/ MCP Server / 单元测试 / 守护进程 / Gemini MCP 配置
# 退出码 = 未就绪项数量
.\scripts\check_ready.ps1

# 只想验证盲审通道凭据是否可用（消耗极少量额度）
.\.venv\Scripts\python.exe .\scripts\check_key.py
```

> 用户级环境变量写入后，必须**新开一个终端**再跑自检，否则新进程读不到 Key。

## 5. 在 Gemini 中注册 MCP Server

先安装 Gemini CLI（见第 1 节），编辑 `C:\Users\<用户名>\.gemini\settings.json`（用户级）或项目级
`<项目>\.gemini\settings.json`：

```json
{
  "mcpServers": {
    "agent-hub": {
      "command": "C:/myFloders/git/agent-hub/.venv/Scripts/python.exe",
      "args": ["-m", "core.mcp_server"],
      "cwd": "C:/myFloders/git/agent-hub",
      "env": {
        "AGENT_HUB_ROOT": "C:/myFloders/git/agent-hub",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1"
      },
      "timeout": 30000,
      "trust": true
    }
  }
}
```

要点：
- **必须配置 `cwd`**：Gemini 以用户当前目录启动 stdio 服务器，`cwd` 保证 `-m core.mcp_server`
  能在任意项目目录下找到 `core` 包。Gemini CLI 出于安全会**拦截 `PYTHONPATH`**，不要依赖它。
- 盲审凭据只需用户级环境变量 `AGENT_HUB_REVIEW_API_KEY`（见 2.3.1）；**不要让 MCP 或 Gemini
  配置里出现模型 Key**。DSH 执行器的凭据由 DSH 自己管理，与 MCP 无关。
- `trust: true` 跳过 MCP 工具的逐次确认；真正的发布闸门仍是 `approve_task`。
- Gemini CLI 对**未信任目录**会禁用全部 MCP Server：第一次在某个目录运行 `gemini` 时按提示
  选择信任（也可写入 `~/.gemini/trustedFolders.json`，值为 `"TRUST_FOLDER"`）。

验证连接（任意已信任目录）：

```powershell
gemini mcp list
# 期望输出：✓ agent-hub: ... (stdio) - Connected
```

> **首次使用 Gemini CLI 需要先登录**：直接运行 `gemini` 进入交互界面，按提示完成 Google
> OAuth 浏览器授权。未登录时 `gemini -p "..."` 会**挂起等待认证**，这不是 MCP 故障。
> 登录后可做一次工具调用验证：
>
> ```powershell
> gemini --skip-trust -p "调用 agent-hub 的 list_repos，只输出每个仓库的 repo_id"
> ```

把手册第一部分（`agent_hub.md` 的「Gemini 大脑 System Prompt」）配置为 Gemini 系统指令或
项目 `GEMINI.md`，即可获得「先查后派、先对齐再下发、追踪汇报、放行打回」的标准工作流。
推荐写入全局 `~/.gemini/GEMINI.md`（本机已写入），这样在任何目录启动 Gemini 都是同一个大脑。

## 5.1 首单验收（零风险）

完成 `check_ready.ps1` 自检并启动守护进程后，用 [examples/first-task-aivideo.md](examples/first-task-aivideo.md)
在 `aivideo` 上跑第一单：只新增 `tests/shared/test_error_fmt.py`，完整走通
「创建 → 批准 → DSH 执行 → 门禁 → 盲审 → 批准合并 → worktree 清理」。跑通即代表底座正式服役。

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
# 1) 一键就绪自检（DSH 模型通道 + 盲审凭据 + MCP + 守护进程）
.\scripts\check_ready.ps1

# 2) 全量测试
.\.venv\Scripts\python.exe -m pytest tests -q

# 3) 守护进程自检（无任务时应正常退出，并生成 logs/daemon.log）
.\scripts\start_daemon.ps1 -Once

# 4) MCP Server 自检（应列出 6 个工具）
.\.venv\Scripts\python.exe -m core.mcp_server --check

# 5) Gemini MCP 连接自检（应显示 agent-hub - Connected）
gemini mcp list

# 6) 在已信任目录启动 Gemini，输入 /mcp 确认 6 个工具在线；
#    再说一句「调用 list_repos 看看当前托管了哪些仓库」验证闭环。
```

## 7. 测试

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

覆盖：状态机/乐观锁并发、Spec 校验、Git worktree 与合并、白名单门禁（含超时）、通知降级、
盲审 JSON 容错、三个执行器适配器、适配器环境变量与 `local_files` 同步、防抖队列、崩溃恢复、
两条端到端路径（正常合并到 `DONE` 且清理工作树；连续两次失败精确进入 `BLOCKED` 且不再执行第三次）、
MCP 6 个工具的完整状态跃迁与参数校验。

## 8. 常见排错

| 现象 | 处理 |
| --- | --- |
| MCP 连接超时 / JSON 解析报错 | 检查是否有 `print()` 输出到 stdout；stdio 模式只能写 stderr / 文件 |
| 中文路径或日志乱码 | 保留 MCP `env` 中的 `PYTHONIOENCODING=utf-8`、`PYTHONUTF8=1`；脚本已设置控制台 UTF-8 |
| 找不到 `dsh` / `workbuddy` 命令 | 把 `config/system.yaml` 的 `cmd_template` 改成可执行文件绝对路径 |
| 任务直接 `BLOCKED`，错误为「准备工作树失败」 | 检查 `repos.yaml` 路径、`default_branch` 是否存在、主仓库是否可 `git worktree add` |
| 盲审总是失败 | 检查 `review.api_key_env` 指向的环境变量是否存在（当前应为 `AGENT_HUB_REVIEW_API_KEY`，值是 `oc_sk…`）；`review.base_url` / `model` / `extra_headers` 是否正确；查看 `state/<id>/review.json` 与 `review_raw.txt` |
| OpenCode Go 网关报 401/403 或缺少会话头 | 确认 `AGENT_HUB_REVIEW_API_KEY` 是 `oc_sk…`（不是 `sk-…`），且配置了 `extra_headers.x-opencode-session`；用 `scripts/check_key.py` 单独探活 |
| `check_ready.ps1` 里「DSH headless 模型通道」FAIL | `~/.dsh/profiles/headless/cordis.patch.yml` 缺少 `agent-default-model: provider: opencode-go`；按 2.4 补上或恢复备份 |
| 执行器仍走 DeepSeek 官方余额 | 检查用户环境里是否还有 `DEEPSEEK_API_KEY`（它会覆盖 DSH 自己的凭据）；删除后重启守护进程 |
| DSH 报 `MISSING_CREDENTIAL` / `ACCOUNT_SIGN_IN_REQUIRED` | DSH 凭据库中缺 `OPENCODE_GO_API_KEY`；在 DSH 中重新登录/配置该 provider，或在 profile 路由里改用 `apiKeyEnv` 指向可用的环境变量 |
| 门禁报「白名单越界」 | 执行器改动了 `allowed_files` 之外的文件；反馈会列出具体路径，返工即可 |
| 主仓库有未提交改动导致合并失败 | 自动合并要求主仓库已跟踪文件干净（`git status --porcelain -uno` 为空） |
| 桌面通知/剪贴板不可用 | 自动降级为日志，不影响主流程（`winotify` 需要 Windows） |
| DSH 执行时所有 shell 命令报 `SetNamedSecurityInfoW failed (Win32 5): grantWrite(...)` | 本机 Windows 沙箱 ACL runner 无法在工作树授权；已在 `config/system.yaml` 用 `DSH_PERMISSION_MODE=danger-full-access` 关闭 DSH 沙箱。若想恢复沙箱，修复该目录 ACL 或删除该 env |
| Gemini 显示 `MCP servers are configured but disabled because this folder is untrusted` | 该目录未被信任；在目录中运行 `gemini` 按提示信任，或把目录加入 `~/.gemini/trustedFolders.json`（`"TRUST_FOLDER"`） |
| Gemini 报 `Blocked dangerous environment variable override ... PYTHONPATH` | 改用 MCP 配置里的 `cwd` 指定项目根目录，不要用 `PYTHONPATH` |
| MCP 工具调用卡住不返回（自建工具时） | 工具线程中 `subprocess` 继承 MCP 的 stdin 协议管道会挂起；本项目 `git_ops` / `process` 已统一 `stdin=DEVNULL`，自行扩展时也必须这样做 |
| `state/` 或 `logs/` 不该提交 | 已在 `.gitignore` 忽略；任务目录仅本机运行态 |
| 需要人工排查 BLOCKED | 任务 worktree 保留在 `.worktrees/<task_id>/`，日志在 `state/<task_id>/` 与 `logs/daemon.log` |

## 9. 设计约束（安全边界）

1. **隔离**：每个任务使用独立 worktree + 独立分支 `agenthub/<task_id>`，主仓库不会被执行器直接改动；
   DSH 自身沙箱在本机被 `DSH_PERMISSION_MODE=danger-full-access` 关闭，因此边界由
   「worktree + 白名单门禁 + 人工合并」三层保证。
2. **白名单**：门禁在跑测试前先检查变更文件，任何越界改动直接判失败并回到执行器返工。
3. **双重把关**：本地测试通过后仍需独立 AI 盲审（当前 OpenCode Go）通过，才算 `READY_TO_MERGE`；合并永远需要人工 `approve_task`。
4. **不可重复推进**：所有状态变更都经过 `StateStore.transition_task` 的 FileLock + `expected_version` 乐观锁。
5. **熔断**：失败次数达到 `max_attempts` 立即 `BLOCKED`，不会无限重试烧 token；人工可通过 `reject_task` 恢复。
6. **不自动 push**：合并只发生在本地主分支，推送远端由人工决定。

## 10. 本机当前模型通道（2026-12-08）

| 环节 | 模型通道 | 模型 | 凭据位置 |
| --- | --- | --- | --- |
| Gemini（大脑） | Google Gemini | Gemini CLI 默认 | Google OAuth |
| DSH headless（执行器） | **OpenCode Go** | `deepseek-v4.1-flash` | DSH 凭据库 `OPENCODE_GO_API_KEY` |
| 盲审 reviewer | **OpenCode Go** | `deepseek-v4.1-flash` | 用户环境 `AGENT_HUB_REVIEW_API_KEY` |
| Agent Hub 本体 | 纯本地 Python（MCP / 文件 / Git / 子进程） | — | — |

- 官方 DeepSeek 通道默认**不参与**；用户级 `DEEPSEEK_API_KEY` 已移除（它会覆盖 DSH 自己的凭据）。
- 执行器切换的撤销方式：恢复 `~/.dsh/profiles/headless/cordis.patch.yml.bak.20261208-101152`。
- 盲审切换的撤销方式：按 2.3.1 B 改回 `https://api.deepseek.com` + `DEEPSEEK_API_KEY`。
- 两条通道均已用真实 E2E 验证：临时仓库任务 `DSH 执行 → 门禁 → OpenCode Go 盲审 → 合并 DONE`。
