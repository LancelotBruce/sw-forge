# 把 docs\skills\sw-forge\SKILL.md 与 references\*.md 装到豆包的用户技能目录。
#
# 口径（用户 2026-12-13）：仓库里留一份最新的就是源，豆包装一份可用的，
# 不留历史版本、不留 .bak —— 要回旧版用 git，别在文件系统上堆副本。
# 2026-12-22（S1）：references\ 随主 SKILL 一起同步；NOTES-internals.md 不进装机件。
#
#   pwsh -NoProfile -File scripts\install-skill.ps1          # 装/更新
#   pwsh -NoProfile -File scripts\install-skill.ps1 -DryRun  # 只看差在哪
param(
    [string]$Target = "$env:USERPROFILE\Doubao\skills\sw-forge",
    [string]$Name = "sw-forge",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$srcRoot = Join-Path $PSScriptRoot "..\docs\skills\$Name"
$srcRoot = [IO.Path]::GetFullPath($srcRoot)
$srcSkill = Join-Path $srcRoot "SKILL.md"
if (-not (Test-Path -LiteralPath $srcSkill)) {
    throw "仓库里没有 $Name 的 SKILL.md：$srcSkill"
}

$srcFiles = New-Object System.Collections.Generic.List[string]
$srcFiles.Add($srcSkill)
$srcRefDir = Join-Path $srcRoot "references"
if (Test-Path -LiteralPath $srcRefDir) {
    Get-ChildItem -LiteralPath $srcRefDir -Filter "*.md" -File | Sort-Object Name | ForEach-Object {
        $srcFiles.Add($_.FullName)
    }
}

function Get-RelPath([string]$base, [string]$full) {
    $b = [IO.Path]::GetFullPath($base).TrimEnd('\') + '\'
    $f = [IO.Path]::GetFullPath($full)
    if (-not $f.StartsWith($b, [StringComparison]::OrdinalIgnoreCase)) {
        throw "路径不在基准目录内：$full"
    }
    return $f.Substring($b.Length)
}

function Get-Sha([string]$path) {
    if (Test-Path -LiteralPath $path) {
        return (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash
    }
    return ""
}

$rows = @()
$diffCount = 0
$expectedRefs = @{}
foreach ($src in $srcFiles) {
    $rel = Get-RelPath $srcRoot $src
    $dst = Join-Path $Target $rel
    $srcHash = Get-Sha $src
    $dstHash = Get-Sha $dst
    $same = ($srcHash -eq $dstHash)
    if (-not $same) { $diffCount++ }
    if ($rel -match '^references\\') { $expectedRefs[(Split-Path -Leaf $rel)] = $true }
    $rows += [pscustomobject]@{
        File   = $rel
        Status = if ($same) { "一致" } else { "需同步" }
        Repo   = $srcHash.Substring(0, [Math]::Min(12, $srcHash.Length))
        Inst   = if ($dstHash) { $dstHash.Substring(0, [Math]::Min(12, $dstHash.Length)) } else { "（无）" }
        Src    = $src
        Dst    = $dst
    }
}

$stale = @()
$dstRefDir = Join-Path $Target "references"
if (Test-Path -LiteralPath $dstRefDir) {
    Get-ChildItem -LiteralPath $dstRefDir -Filter "*.md" -File | Sort-Object Name | ForEach-Object {
        if (-not $expectedRefs.ContainsKey($_.Name)) {
            $stale += $_
            $diffCount++
        }
    }
}

Write-Host ("仓库 : {0}" -f $srcRoot)
Write-Host ("装机 : {0}" -f $Target)
Write-Host ""
$rows | Format-Table File, Status, Repo, Inst -AutoSize
foreach ($s in $stale) {
    Write-Host ("多余文件（将删除）：references\{0}" -f $s.Name)
}

if ($diffCount -eq 0) {
    Write-Host "一致，不用动。"
    return
}
if ($DryRun) {
    Write-Host ("DryRun：需要同步 {0} 处（未写盘）。" -f $diffCount)
    return
}

foreach ($row in $rows) {
    if ($row.Status -eq "一致") { continue }
    $dstDir = Split-Path -Parent $row.Dst
    if (-not (Test-Path -LiteralPath $dstDir)) {
        New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
    }
    Copy-Item -LiteralPath $row.Src -Destination $row.Dst -Force
    $srcHash = Get-Sha $row.Src
    $after = Get-Sha $row.Dst
    if ($after -ne $srcHash) {
        throw "拷完哈希不符：$($row.Dst) → $after ≠ $srcHash"
    }
}
foreach ($s in $stale) {
    Remove-Item -LiteralPath $s.FullName -Force
}
$totalBytes = ($srcFiles | ForEach-Object { (Get-Item -LiteralPath $_).Length } | Measure-Object -Sum).Sum
Write-Host ("已同步：SKILL.md + {0} 个 references 文件（共 {1} 字节）；豆包侧下次新开会话读到的就是这份。" -f $expectedRefs.Count, $totalBytes)