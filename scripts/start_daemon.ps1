#requires -Version 5.1
<#
.SYNOPSIS
    启动 Agent Hub 守护进程。

.DESCRIPTION
    前台运行，Ctrl+C 退出。所有日志写入 logs/daemon.log（同时输出到控制台）。
    额外参数会透传给 `python -m core.daemon`，例如：
        .\scripts\start_daemon.ps1 -Once

.PARAMETER DaemonArgs
    透传给 core.daemon 的参数（如 -Once / --root C:\path）。
#>
param(
    [switch] $Once,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $DaemonArgs
)

$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'

if (-not (Test-Path $Python)) {
    throw "未找到虚拟环境 Python: $Python`n请先执行: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
}

$daemonArguments = @()
if ($Once) { $daemonArguments += '--once' }
if ($DaemonArgs) { $daemonArguments += $DaemonArgs }

$env:AGENT_HUB_ROOT = $Root
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

Set-Location $Root
Write-Host "Agent Hub 守护进程启动中... root=$Root"
# 守护进程日志同时写 logs/daemon.log 与控制台。
$ErrorActionPreference = 'Continue'
& $Python -m core.daemon @daemonArguments
$daemonExitCode = $LASTEXITCODE
exit $daemonExitCode
