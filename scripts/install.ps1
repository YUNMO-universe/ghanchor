# GHAanchor Windows 安装脚本
# 用法：在 PowerShell 中执行  powershell -ExecutionPolicy Bypass -File scripts\install.ps1
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "[1/3] 检查 Python..." -ForegroundColor Cyan
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    Write-Host "未找到 python，请先安装 Python 3.9+ 并勾选 Add to PATH。" -ForegroundColor Red
    exit 1
}
& $python.Source --version

Write-Host "[2/3] 安装 ghanchor（用户级）..." -ForegroundColor Cyan
& $python.Source -m pip install --user --upgrade .

Write-Host "[3/3] 初始化目录与自检..." -ForegroundColor Cyan
$cmd = Get-Command ghanchor -ErrorAction SilentlyContinue
if (-not $cmd) {
    $scripts = & $python.Source -c "import sysconfig; print(sysconfig.get_path('scripts'))"
    $candidate = Join-Path $scripts "ghanchor.exe"
    if (Test-Path $candidate) { $cmd = Get-Item $candidate } else { $cmd = $null }
}
if ($cmd) {
    & $cmd.Source doctor
} else {
    Write-Host "安装完成，但当前 PATH 中未找到 ghanchor。请重开终端，或使用 python -m ghanchor。" -ForegroundColor Yellow
}

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)

Write-Host ""
if ($isAdmin) {
    Write-Host "接下来可以执行：" -ForegroundColor Green
    Write-Host "  ghanchor apply                 # 选优并写入 hosts"
    Write-Host "  ghanchor service install       # 注册每 5 分钟保活"
    Write-Host "  ghanchor up                    # 一键：hosts + 本地中继 + 守护"
} else {
    Write-Host "当前不是管理员终端。写入 hosts / 注册计划任务请以管理员身份重开 PowerShell 后执行：" -ForegroundColor Yellow
    Write-Host "  ghanchor apply"
    Write-Host "  ghanchor service install"
}
