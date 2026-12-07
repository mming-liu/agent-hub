# aivideo 零风险首单（可直接交给 Gemini 大脑）

> 目标：在 `aivideo` 上完整走通一次「submit_task → 批准 → DSH 真实改代码 → 本地门禁 →
> DeepSeek 盲审 → 批准合并 → worktree 清理」，且**只新增一个测试文件**、不动任何生产代码。
>
> 用法：在 Gemini 中让大脑读取本文件，按下面的参数调用 `submit_task`；先展示摘要给用户确认，
> 用户同意后才 `approve_task`。

## submit_task 参数

- `repo_id`: `aivideo`
- `title`: `为 shared.error_fmt.parse_retry_after 补充边界单元测试`
- `executor`: `dsh`
- `allowed_files`:

```json
["tests/shared/test_error_fmt.py"]
```

- `spec_markdown`:

```markdown
## 1. 改动目标
为 `shared/error_fmt.py::parse_retry_after` 新增一个独立的边界单元测试文件，覆盖毫秒/秒/中文等多种限流错误文本格式与解析失败回退，不修改任何生产代码。

## 2. 允许修改的文件白名单
- `tests/shared/test_error_fmt.py`

## 3. 严禁触碰的约束与等价性要求
- 只允许新建上述测试文件，禁止修改 `shared/error_fmt.py`、其他测试或任何生产代码。
- 仓库 `.gitattributes` 要求 Python 文件使用 LF 行尾；必须写成 LF、UTF-8（无 BOM），否则仓库的 workspace hygiene 门禁会失败。
- 测试文件与测试数据不得出现作品专有名词（仓库有内容无关性棘轮扫描：锦衣夜行/杨旭/听香/张十三/杀青州/77119/照月湾/杨府别庄）。
- 不得访问网络、不得读取真实 API Key、不得把日志写到仓库目录（需要临时文件请用 pytest 的 tmp_path）。
- 测试必须独立、可重复、无副作用，不依赖 `.env.keys` 或外部服务。

## 4. 验收标准与测试要求
- 新建 `tests/shared/test_error_fmt.py`，使用 pytest 参数化覆盖 `parse_retry_after` 至少以下情形：
  1. `"Please retry after 32 seconds"` / `"retry after 32s"` → 32.0
  2. `"Please try again in 500ms"` → 0.5（毫秒优先于秒）
  3. `'"retryDelay": "32s"'`（Google 风格）→ 32.0
  4. `"Retry-After: 32"` → 32.0
  5. `"32秒后重试"` / `"请等待32秒"` → 32.0
  6. 非法/无法解析的文本（如 `"boom"`、空串）→ None
  7. 超出上限（如 `"retry after 999999s"`）→ 600.0（限幅）
- 本地门禁会自动执行 `python -m pytest -q -p no:cacheprovider tests/shared tests/tools tests/test_content_binding_ratchet.py`；新增测试必须全部通过，不得改动既有测试来凑绿。
```

## 验证节奏

1. Gemini 调用 `submit_task` → 任务 `PENDING_APPROVAL`；
2. 用户 `approve_task` → 守护进程创建隔离 worktree，DSH 执行；
3. 自动门禁（上述 pytest 子集，约 60s）+ DeepSeek 盲审；
4. 到 `READY_TO_MERGE` 后用户 `approve_task` 合并，worktree 自动清理；
5. 全程如失败会自动返工；重试耗尽进入 `BLOCKED`，用 `get_task_status` 查原因。

## 备选首单

如果更偏好纯计算类测试，可换成 `shared/rate_limit.py` 的边界单测：

- `title`: `为 shared.rate_limit 的限流等待计算补充边界单元测试`
- `allowed_files`: `["tests/shared/test_rate_limit.py"]`
- 覆盖：`rate_limit_window(None/0/负数/120)`、`min_seconds` 覆盖、`compute_429_wait` 的服务端 retry-after 优先与最小等待/backoff。
