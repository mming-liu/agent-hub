#requires -Version 5.1
<#
.SYNOPSIS
    注册 / 移除 Agent Hub 守护进程的 Windows 登录自启快捷方式。

.DESCRIPTION
    在用户「启动」文件夹创建 AgentHubDaemon.lnk，登录后以隐藏窗口运行
    scripts/start_daemon.ps1，守护进程日志仍写入 logs/daemon.log。

.PARAMETER Uninstall
    删除自启快捷方式。

.EXAMPLE
    .\scripts\install_autostart.ps1
    .\scripts\install_autostart.ps1 -Uninstall
#>
param(
    [switch] $Uninstall
)

$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$StartupDir = [Environment]::GetFolderPath('Startup')
$ShortcutPath = Join-Path $StartupDir 'AgentHubDaemon.lnk'
$StartScript = Join-Path $PSScriptRoot 'start_daemon.ps1'
$Python = Join-Path $Root '.venv\Scripts\python.exe'

if ($Uninstall) {
    if (Test-Path $ShortcutPath) {
        Remove-Item $ShortcutPath -Force
        Write-Host "已移除登录自启: $ShortcutPath"
    }
    else {
        Write-Host "未发现自启快捷方式，无需移除: $ShortcutPath"
    }
    exit 0
}

if (-not (Test-Path $Python)) {
    throw "未找到虚拟环境 Python: $Python`n请先执行: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
}
if (-not (Test-Path $StartScript)) {
    throw "未找到启动脚本: $StartScript"
}

$PowerShellExe = $null
foreach ($candidate in @('powershell.exe', 'pwsh.exe')) {
    $command = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($command) {
        $PowerShellExe = $command.Source
        break
    }
}
if (-not $PowerShellExe) {
    throw "未找到 PowerShell 可执行文件（powershell.exe / pwsh.exe）"
}

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $PowerShellExe
$shortcut.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$StartScript`""
$shortcut.WorkingDirectory = $Root
$shortcut.WindowStyle = 7
$shortcut.Description = 'Agent Hub 守护进程（登录自启）'
$shortcut.Save()

Write-Host "已注册登录自启: $ShortcutPath"
Write-Host "目标: $PowerShellExe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$StartScript`""
Write-Host "可运行以下命令移除: .\scripts\install_autostart.ps1 -Uninstall"
