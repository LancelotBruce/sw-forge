# sw-forge 一键安装器（Windows / PowerShell 5.1+）
#
#   irm https://raw.githubusercontent.com/LancelotBruce/sw-forge/main/install.ps1 | iex
#
# 可选参数（下载脚本后运行）：
#   pwsh -NoProfile -File install.ps1 -NoStart -NoSkill
#   pwsh -NoProfile -File install.ps1 -BundlePath .\sw-forge-bundle.zip -InstallRoot C:\Temp\sw-forge\app
param(
    [string]$BundlePath = '',
    [string]$InstallRoot = '',
    [string]$WorkDir = '',
    [string]$Python = '',
    [string]$SwExe = '',
    [int]$Port = 0,
    [switch]$NoStart,
    [switch]$NoSkill,
    [switch]$SetEnv
)

$ErrorActionPreference = 'Stop'

if (-not $InstallRoot) {
    $base = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $HOME 'AppData\Local' }
    $InstallRoot = Join-Path $base 'sw-forge\app'
}
$InstallRoot = [IO.Path]::GetFullPath($InstallRoot)

$tempDir = $null
if (-not $BundlePath) {
    $tempDir = Join-Path ([IO.Path]::GetTempPath()) ('sw-forge-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Force -Path $tempDir | Out-Null
    $BundlePath = Join-Path $tempDir 'sw-forge-bundle.zip'
    $url = 'https://github.com/LancelotBruce/sw-forge/releases/latest/download/sw-forge-bundle.zip'
    Write-Host "下载 sw-forge 最新发行包：$url"
    $oldProgress = $ProgressPreference
    $ProgressPreference = 'SilentlyContinue'
    try {
        Invoke-WebRequest -Uri $url -OutFile $BundlePath -UseBasicParsing
    } finally {
        $ProgressPreference = $oldProgress
    }
}

$BundlePath = [IO.Path]::GetFullPath($BundlePath)
if (-not (Test-Path -LiteralPath $BundlePath)) { throw "找不到发行包：$BundlePath" }

if (Test-Path -LiteralPath $InstallRoot) {
    Remove-Item -LiteralPath $InstallRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
Write-Host "解压到：$InstallRoot"
Expand-Archive -LiteralPath $BundlePath -DestinationPath $InstallRoot -Force

$installer = Get-ChildItem -LiteralPath $InstallRoot -Directory |
    ForEach-Object { Join-Path $_.FullName 'scripts\install.ps1' } |
    Where-Object { Test-Path -LiteralPath $_ } |
    Select-Object -First 1
if (-not $installer) {
    throw "发行包结构不对：找不到 sw-forge\scripts\install.ps1"
}

$forward = @{}
if ($NoStart) { $forward['NoStart'] = $true }
if ($NoSkill) { $forward['NoSkill'] = $true }
if ($SetEnv) { $forward['SetEnv'] = $true }
if ($WorkDir) { $forward['WorkDir'] = $WorkDir }
if ($Python) { $forward['Python'] = $Python }
if ($SwExe) { $forward['SwExe'] = $SwExe }
if ($Port -gt 0) { $forward['Port'] = $Port }

try {
    & $installer @forward
    $exitCode = $LASTEXITCODE
} finally {
    if ($tempDir -and (Test-Path -LiteralPath $tempDir)) {
        Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
if ($exitCode -and $exitCode -ne 0) { exit $exitCode }