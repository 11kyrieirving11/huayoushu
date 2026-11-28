$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

$python = Join-Path $PSScriptRoot '..\backend\.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-Host '还没有安装后端依赖。请先在项目根目录运行 .\start.ps1 一次，它会自动装好。' -ForegroundColor Yellow
    exit 1
}

$envArgs = @()
if ($args.Count -gt 0) {
    $envArgs = $args
}

& $python (Join-Path $PSScriptRoot 'make_admin.py') @envArgs
exit $LASTEXITCODE
