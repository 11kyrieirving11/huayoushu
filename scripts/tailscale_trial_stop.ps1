# 阶段 3C：停止「私人网络试用」服务。
#
# 只停止**本脚本记录的那个进程**（tmp\3c\trial.pid），并且会先核对它的命令行
# 确实是本项目的 uvicorn，绝不按进程名模糊杀进程。
# 注意：本文件必须保存成「UTF-8 带 BOM」。

param()

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$stateDir = Join-Path $root 'tmp\3c'
$pidFile = Join-Path $stateDir 'trial.pid'

Write-Host "=== 停止私人网络试用服务 ===" -ForegroundColor Cyan

if (-not (Test-Path $pidFile)) {
    Write-Host "没有找到启动记录（tmp\3c\trial.pid），说明这个脚本没有启动过服务。"
    Write-Host "如果你是用别的窗口手动起的服务，请在那个窗口按 Ctrl+C。"
    exit 0
}

$record = Get-Content $pidFile -Raw | ConvertFrom-Json
$targetPid = [int]$record.pid

$proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
if (-not $proc) {
    Write-Host "记录的进程 $targetPid 已经不在运行了，清理启动记录。" -ForegroundColor Yellow
    Remove-Item $pidFile -Force
    exit 0
}

# --- 核对身份：必须是本项目 backend 目录下的 uvicorn app.main:app --------------
$detail = Get-CimInstance Win32_Process -Filter "ProcessId = $targetPid" -ErrorAction SilentlyContinue
$cmdline = if ($detail) { [string]$detail.CommandLine } else { '' }
$execPath = if ($detail) { [string]$detail.ExecutablePath } else { '' }

$looksRight = $cmdline -match 'uvicorn' -and $cmdline -match 'app\.main:app'
$inProject = $execPath -and ($execPath -like (Join-Path $root 'backend\.venv\*'))

if (-not $looksRight -or -not $inProject) {
    Write-Host ""
    Write-Host "[拒绝] 进程 $targetPid 看起来不是本项目启动的服务，不做任何操作。" -ForegroundColor Red
    Write-Host "  可执行文件：$execPath"
    Write-Host "  命令行：$cmdline"
    Write-Host "如果确认它是残留进程，请自己用任务管理器结束，或删除 tmp\3c\trial.pid 后重试。"
    exit 1
}

Write-Host "正在停止 pid $targetPid（端口 $($record.port)）…"
Stop-Process -Id $targetPid -Force

for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 300
    if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) { break }
}

if (Get-Process -Id $targetPid -ErrorAction SilentlyContinue) {
    Write-Host "[失败] 进程 $targetPid 还在运行，请用任务管理器处理。" -ForegroundColor Red
    exit 1
}

Remove-Item $pidFile -Force

if ($record.port) {
    $left = Get-NetTCPConnection -LocalPort ([int]$record.port) -State Listen -ErrorAction SilentlyContinue
    if ($left) {
        Write-Host "进程已停止，但端口 $($record.port) 仍被别的进程监听（不是本脚本起的）。" -ForegroundColor Yellow
    } else {
        Write-Host "端口 $($record.port) 已释放。" -ForegroundColor Green
    }
}

Write-Host "已停止。Tailscale Serve 的转发配置没有改动；不想保留可以运行：tailscale serve reset" -ForegroundColor Green
exit 0
