# 阶段 3C：启动「私人网络试用」服务（trial 环境 + Tailscale Serve）
#
# 这个脚本只做三件事：校验配置、确认 Tailscale 就绪、按 127.0.0.1 启动 uvicorn。
# 它**不会**调用 `tailscale funnel`，也不会把端口暴露到公网。
# 应用本身仍然只监听 127.0.0.1，别的设备是通过 Tailscale Serve 转发进来的。
#
# 用法（在项目根目录）：
#   powershell -ExecutionPolicy Bypass -File scripts\tailscale_trial_start.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\tailscale_trial_start.ps1 -Port 8000
#
# 注意：本文件必须保存成「UTF-8 带 BOM」，否则 Windows PowerShell 5.1 会把中文读成乱码。

param(
    [int]$Port = 8000,
    [switch]$SkipTailscaleCheck
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'backend'
$python = Join-Path $backend '.venv\Scripts\python.exe'
$stateDir = Join-Path $root 'tmp\3c'
$pidFile = Join-Path $stateDir 'trial.pid'
$logFile = Join-Path $stateDir 'trial.log'
$errFile = Join-Path $stateDir 'trial.err.log'

function Fail([string]$message) {
    Write-Host ""
    Write-Host "[失败] $message" -ForegroundColor Red
    exit 1
}

Write-Host "=== 启动私人网络试用（trial）===" -ForegroundColor Cyan

if (-not (Test-Path $python)) {
    Fail "找不到后端虚拟环境：$python`n请先在项目根目录运行 .\start.ps1 让它自动创建，或手动创建 backend\.venv。"
}

New-Item -ItemType Directory -Force -Path $stateDir | Out-Null

# --- 1. 只允许 trial 环境 ---------------------------------------------------
$env:HUAYOUSHU_ENV = 'trial'
$env:HUAYOUSHU_REMOTE_MODE = 'tailscale'
$env:HUAYOUSHU_TAILSCALE_MODE = 'serve'
$env:HUAYOUSHU_BIND_HOST = '127.0.0.1'
$env:HUAYOUSHU_BIND_PORT = "$Port"

# --- 2. 校验路径隔离与监听配置（错了就停下，不要带病启动）-------------------
Push-Location $backend
try {
    $checkOutput = & $python -X utf8 -c "from app import config; b = config.bind_summary(); print(config.ENV); print(b['host']); print(b['access_label'])"
    if ($LASTEXITCODE -ne 0) {
        Fail "配置校验没通过（上面是 Python 的报错）。常见原因：数据库路径不在 data\trial 下，或远程模式没配对。"
    }
} finally {
    Pop-Location
}
$envName = ($checkOutput -split "`n")[0].Trim()
$bindHost = ($checkOutput -split "`n")[1].Trim()
$accessLabel = ($checkOutput -split "`n")[2].Trim()

if ($envName -ne 'trial') { Fail "环境校验失败：期望 trial，实际是 $envName。" }
if ($bindHost -ne '127.0.0.1') { Fail "监听地址必须是 127.0.0.1（Serve 负责转发），实际是 $bindHost。" }

Write-Host "环境：$envName（$accessLabel）" 
Write-Host "数据库：data\trial\huayoushu_trial.db（与本机个人库分开）"

# --- 3. Tailscale 只读检查 --------------------------------------------------
if (-not $SkipTailscaleCheck) {
    & $python -X utf8 (Join-Path $root 'scripts\tailscale_check.py') --port $Port
    $tsCode = $LASTEXITCODE
    if ($tsCode -ne 0) {
        Write-Host ""
        Fail "Tailscale 还没准备好（退出码 $tsCode）。按上面的「下一步」处理完再启动。`n如果你只想在自己电脑上用，运行 .\start.ps1 就是本机模式，不需要 Tailscale。"
    }
}

# --- 4. 端口占用 / 已有实例检查 --------------------------------------------
$listening = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    $owners = ($listening | Select-Object -ExpandProperty OwningProcess -Unique) -join ', '
    Fail "端口 $Port 已经被占用（进程 $owners）。请先停掉那个服务，或用 -Port 换一个端口。"
}

if (Test-Path $pidFile) {
    $previous = Get-Content $pidFile -Raw | ConvertFrom-Json
    $alive = Get-Process -Id $previous.pid -ErrorAction SilentlyContinue
    if ($alive) {
        Fail "已经有一个由本脚本启动的实例在跑（pid $($previous.pid)，端口 $($previous.port)）。`n要重启请先运行 scripts\tailscale_trial_stop.ps1。"
    }
    Remove-Item $pidFile -Force
}

# --- 5. 启动（只监听回环）---------------------------------------------------
$args = @(
    '-m', 'uvicorn', 'app.main:app',
    '--host', '127.0.0.1',
    '--port', "$Port"
)

$proc = Start-Process -FilePath $python -ArgumentList $args -WorkingDirectory $backend `
    -RedirectStandardOutput $logFile -RedirectStandardError $errFile `
    -WindowStyle Hidden -PassThru

$record = [ordered]@{
    pid        = $proc.Id
    port       = $Port
    env        = $envName
    host       = '127.0.0.1'
    mode       = 'tailscale-serve'
    started_at = (Get-Date).ToString('s')
}
$record | ConvertTo-Json | Set-Content -Path $pidFile -Encoding UTF8

# --- 6. 等它就绪并自检 ------------------------------------------------------
$healthy = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
        if ($health.ok) { $healthy = $true; break }
    } catch {
        if ($proc.HasExited) { break }
    }
}

if (-not $healthy) {
    $tail = ''
    if (Test-Path $errFile) { $tail = (Get-Content $errFile -Tail 20 -Encoding UTF8) -join "`n" }
    Write-Host ""
    Write-Host "[失败] 服务没起来，下面是最后 20 行错误日志：" -ForegroundColor Red
    Write-Host $tail
    if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
    exit 1
}

# --- 7. 告诉用户怎么访问 ----------------------------------------------------
$remoteHint = '（Tailscale 域名未知：请运行 py -3.12 scripts\tailscale_check.py 查看）'
$tsJsonRaw = & tailscale status --json 2>$null
if ($LASTEXITCODE -eq 0 -and $tsJsonRaw) {
    try {
        $ts = $tsJsonRaw | ConvertFrom-Json
        if ($ts.Self.DNSName) { $remoteHint = 'https://' + ($ts.Self.DNSName.TrimEnd('.')) }
    } catch { }
}

Write-Host ""
Write-Host "服务已启动（pid $($proc.Id)）" -ForegroundColor Green
Write-Host "本机访问：  http://127.0.0.1:$Port" 
Write-Host "私人网络访问：$remoteHint"
Write-Host "  （只有加入同一条 Tailscale 网络、并且用邀请码注册过账号的人能进）"
Write-Host "日志：tmp\3c\trial.log    停止：scripts\tailscale_trial_stop.ps1"
Write-Host "提醒：没有开启 Funnel，公网访问不了 —— 这是故意的。" -ForegroundColor Yellow
exit 0
