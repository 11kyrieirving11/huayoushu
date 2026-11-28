# 注意：本文件必须保存成「UTF-8 带 BOM」。存成 ANSI 或「UTF-8 无 BOM」时，PowerShell 5.1 会把中文读成乱码并报错「字符串缺少终止符」。
# 花有数 · 一键启动（演示用：单端口 http://127.0.0.1:8000）
# 双击运行或在 PowerShell 里执行：  .\start.ps1
#
# 第一次运行会自动：创建 Python 虚拟环境 → 装后端依赖 → 装前端依赖 → 构建前端。
# 之后再运行就只启动服务，几秒钟就好。

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot 'backend\.venv\Scripts\python.exe'
$distIndex = Join-Path $PSScriptRoot 'frontend\dist\index.html'

# 1) Python 虚拟环境
if (-not (Test-Path $venvPython)) {
    Write-Host '第一次运行，正在创建 Python 虚拟环境（约 1 分钟）…' -ForegroundColor Cyan
    py -3.12 -m venv (Join-Path $PSScriptRoot 'backend\.venv')
    if ($LASTEXITCODE -ne 0) {
        Write-Host '创建虚拟环境失败。请确认已经安装 Python 3.12，并且 py -3.12 --version 能正常输出。' -ForegroundColor Red
        exit 1
    }
    & $venvPython -m pip install --upgrade pip --quiet
    & $venvPython -m pip install -r (Join-Path $PSScriptRoot 'backend\requirements.txt')
    if ($LASTEXITCODE -ne 0) {
        Write-Host '安装后端依赖失败，请检查网络后重试。' -ForegroundColor Red
        exit 1
    }
}

# 2) 前端构建产物
if (-not (Test-Path $distIndex)) {
    Write-Host '还没有构建前端，正在安装依赖并构建（约 1-2 分钟）…' -ForegroundColor Cyan
    Push-Location (Join-Path $PSScriptRoot 'frontend')
    try {
        if (-not (Test-Path 'node_modules')) {
            npm install --no-fund --no-audit
            if ($LASTEXITCODE -ne 0) { throw 'npm install 失败' }
        }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw 'npm run build 失败' }
    }
    catch {
        Pop-Location
        Write-Host "构建前端失败：$_" -ForegroundColor Red
        exit 1
    }
    Pop-Location
}

# 3) 启动
Write-Host ''
Write-Host '花有数已启动，请在浏览器打开： http://127.0.0.1:8000' -ForegroundColor Green
Write-Host '关闭这个窗口或按 Ctrl+C 就停止服务。' -ForegroundColor DarkGray
Write-Host ''

& $venvPython -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
