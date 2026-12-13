# 把 docs\skills\sw-forge\SKILL.md 装到豆包的用户技能目录。
#
# 口径（用户 2026-12-13）：仓库里留一份最新的就是源，豆包装一份可用的，
# 不留历史版本、不留 .bak —— 要回旧版用 git，别在文件系统上堆副本。
#
#   pwsh -NoProfile -File scripts\install-skill.ps1          # 装/更新
#   pwsh -NoProfile -File scripts\install-skill.ps1 -DryRun  # 只看差在哪
param(
    [string]$Target = "$env:USERPROFILE\Doubao\skills\sw-forge",
    [string]$Name = "sw-forge",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$src = Join-Path $PSScriptRoot "..\docs\skills\$Name\SKILL.md"
$src = [IO.Path]::GetFullPath($src)
if (-not (Test-Path -LiteralPath $src)) {
    throw "仓库里没有 $Name 的 SKILL.md：$src"
}
$dst = Join-Path $Target "SKILL.md"

$srcHash = (Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash
$dstHash = if (Test-Path -LiteralPath $dst) {
    (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash
} else { "" }

Write-Host ("仓库 : {0}  {1}" -f $srcHash.Substring(0, 8), $src)
Write-Host ("装机 : {0}  {1}" -f ($(if ($dstHash) { $dstHash.Substring(0, 8) } else { "（无）" })), $dst)

if ($srcHash -eq $dstHash) {
    Write-Host "一致，不用动。"
    return
}
if ($DryRun) {
    Write-Host "DryRun：需要同步（未写盘）。"
    return
}

$dir = Split-Path -Parent $dst
if (-not (Test-Path -LiteralPath $dir)) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}
Copy-Item -LiteralPath $src -Destination $dst -Force
$after = (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash
if ($after -ne $srcHash) {
    throw "拷完哈希不符：$after ≠ $srcHash"
}
Write-Host "已同步（$((Get-Item -LiteralPath $dst).Length) 字节）。豆包侧下次新开会话读到的就是这份。"
