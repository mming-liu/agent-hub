#requires -Version 5.1
<#
.SYNOPSIS
    Agent Hub 首单/日常启动前的一键就绪自检。

.DESCRIPTION
    依次检查：虚拟环境、配置文件、dsh 命令、DEEPSEEK_API_KEY（可选真实 API 探活）、
    MCP Server 自检、单元测试、守护进程、Antigravity CLI（agy）与其 MCP 配置。
    退出码 = 未就绪项数量（0 表示 READY）。

.PARAMETER SkipApiProbe
    只检查 Key 是否存在，不发起真实 DeepSeek API 调用。

.PARAMETER SkipTests
    跳过 pytest 单元测试（约 18s）。

.EXAMPLE
    .\scripts\check_ready.ps1
    .\scripts\check_ready.ps1 -SkipApiProbe
#>
param(
    [switch] $SkipApiProbe,
    [switch] $SkipTests
)

$ErrorActionPreference = 'Continue'

$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$script:issues = 0

function Check([string] $label, [bool] $ok, [string] $detail = '') {
    if ($ok) {
        Write-Host "[PASS] $label $detail" -ForegroundColor Green
    }
    else {
        Write-Host "[FAIL] $label $detail" -ForegroundColor Red
        $script:issues++
    }
}

Push-Location $Root
try {
    Check '虚拟环境' (Test-Path $Python) $Python
    Check '配置文件' ((Test-Path (Join-Path $Root 'config\repos.yaml')) -and (Test-Path (Join-Path $Root 'config\system.yaml'))) 'config/repos.yaml + system.yaml'

    $dsh = Get-Command dsh -ErrorAction SilentlyContinue
    Check 'dsh 命令' ([bool]$dsh) $(if ($dsh) { $dsh.Source } else { '不在 PATH，请检查 DSH 安装' })
    if ($dsh) {
        $dshDump = (& dsh --dump-config --profile headless 2>&1) -join "`n"
        $headlessUsesGo = [bool]($dshDump -match 'provider:\s*opencode-go')
        Check 'DSH headless 模型通道' $headlessUsesGo $(if ($headlessUsesGo) { 'opencode-go（OpenCode Go 订阅）' } else { '不是 opencode-go，请检查 ~/.dsh/profiles/headless/cordis.patch.yml' })
    }

    $systemText = Get-Content (Join-Path $Root 'config\system.yaml') -Raw -Encoding UTF8
    $reviewKeyEnv = 'DEEPSEEK_API_KEY'
    if ($systemText -match 'api_key_env:\s*(\S+)') { $reviewKeyEnv = $Matches[1] }
    $key = [Environment]::GetEnvironmentVariable($reviewKeyEnv, 'Process')
    $keySource = 'Process'
    if (-not $key) {
        $key = [Environment]::GetEnvironmentVariable($reviewKeyEnv, 'User')
        $keySource = 'User'
    }
    Check "盲审凭据 $reviewKeyEnv" ([bool]$key) $(if ($key) { "已配置（$keySource，长度 $($key.Length)）" } else { "未配置：需用户级环境变量 $reviewKeyEnv + 新开终端" })

    # 当前 shell 可能早于 Key 写入（继承的是旧环境），显式注入后再探活，避免子进程误报未配置。
    if ($key) { Set-Item -Path "Env:$reviewKeyEnv" -Value $key }

    if (-not $SkipApiProbe -and $key) {
        & $Python 'scripts\check_key.py'
        Check '盲审通道探活' ($LASTEXITCODE -eq 0)
    }

    & $Python -m core.mcp_server --check *> $null
    Check 'MCP Server 自检' ($LASTEXITCODE -eq 0) '6 个工具已注册'

    if (-not $SkipTests) {
        & $Python -m pytest -q *> $null
        Check '单元测试' ($LASTEXITCODE -eq 0) 'pytest -q'
    }

    $daemon = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*core.daemon*' })
    Check '守护进程' ($daemon.Count -gt 0) $(if ($daemon.Count -gt 0) { "运行中 pid=$($daemon[0].ProcessId)" } else { '未运行：稍后执行 .\scripts\start_daemon.ps1' })

    # 唯一入口已从停服的 Gemini CLI 迁到 Antigravity CLI（agy）；
    # agy 的全局 MCP 配置在 ~/.gemini/config/mcp_config.json，与桌面版共用。
    $agyBin = Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
    Check 'Antigravity CLI (agy)' ((Test-Path $agyBin) -or [bool](Get-Command agy -ErrorAction SilentlyContinue)) $(if (Test-Path $agyBin) { $agyBin } else { '未安装：irm https://antigravity.google/cli/install.ps1 | iex' })

    $agyMcp = Join-Path $env:USERPROFILE '.gemini\config\mcp_config.json'
    $hasMcp = $false
    if (Test-Path $agyMcp) {
        try {
            $mcpConfig = Get-Content $agyMcp -Raw -Encoding UTF8 | ConvertFrom-Json
            $hasMcp = [bool]$mcpConfig.mcpServers.'agent-hub'
        }
        catch {
            # JSON 损坏会在下面按未配置处理
        }
    }
    Check 'agy MCP 配置' $hasMcp '~/.gemini/config/mcp_config.json -> agent-hub'
}
finally {
    Pop-Location
}

if ($script:issues -eq 0) {
    Write-Host "`nREADY：可以启动守护进程并派发首单。" -ForegroundColor Green
}
else {
    Write-Host "`n有 $($script:issues) 项未就绪，按上面的提示处理后重跑本脚本。" -ForegroundColor Yellow
}
exit $script:issues
