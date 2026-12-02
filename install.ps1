# 安装依赖并生成 .env（Windows PowerShell）
chcp 65001 > $null
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 deployment/release/manage.py install @args
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    & python deployment/release/manage.py install @args
} else {
    Write-Host "未找到 Python，请先安装 Python 3.11+：https://www.python.org/downloads/" -ForegroundColor Red
    exit 1
}
exit $LASTEXITCODE
