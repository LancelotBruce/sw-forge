# diff-installed —— 仓库包 vs DSH 已安装副本的逐文件 sha256 差异表（O6）
#
# 为什么需要：DSH profile 用 `file:` 依赖装包，pnpm 在 node_modules 里放的是**实副本**
# （实测 62/63 个文件是独立文件，不是符号链接/硬链接）。所以改仓库 ≠ DSH 看见，
# 两者会悄悄分叉；热重载前先看这张表，才知道"重载了但没生效"到底是谁的锅。
#
# 用法：
#   .\diff-installed.ps1                  # 自动找 node_modules，打表；有差异退出码 1
#   .\diff-installed.ps1 -Apply           # 把仓库版本的差异文件复制到已安装目录（只增改，不删）
#   .\diff-installed.ps1 -InstallRoot 'E:\DevTools\dsh\profiles\desktop\node_modules'
#
# 环境变量：SW_FORGE_INSTALL_ROOT 指到 node_modules 目录；DSH_HOME 指到 dsh 安装根。

param(
  [string]$Packages,
  [string]$InstallRoot,
  [switch]$Apply
)

$ErrorActionPreference = 'Stop'
if (-not $Packages) { $Packages = Join-Path (Split-Path -Parent $PSScriptRoot) 'packages' }
if (-not (Test-Path -LiteralPath $Packages)) { throw "找不到 packages 目录：$Packages" }

function Find-InstallRoot {
  $cands = @()
  if ($env:SW_FORGE_INSTALL_ROOT) { $cands += $env:SW_FORGE_INSTALL_ROOT }
  if ($env:DSH_HOME) { $cands += (Join-Path $env:DSH_HOME 'profiles\desktop\node_modules') }
  foreach ($d in (Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Root -match '^[A-Za-z]:\\$' })) {
    $cands += (Join-Path $d.Root 'DevTools\dsh\profiles\desktop\node_modules')
  }
  foreach ($c in $cands) {
    if ($c -and (Test-Path -LiteralPath (Join-Path $c 'sw-forge'))) { return $c }
  }
  return $null
}

if (-not $InstallRoot) { $InstallRoot = Find-InstallRoot }
if (-not $InstallRoot) {
  throw "没找到已安装副本。用 -InstallRoot 或 SW_FORGE_INSTALL_ROOT 指到 profiles\<名>\node_modules"
}

$skipDir = @('node_modules', '__pycache__', '.git')
$skipExt = @('.pyc', '.pyo')

function Get-FileMap {
  param($Root)
  $map = @{}
  if (-not (Test-Path -LiteralPath $Root)) { return $map }
  Get-ChildItem -LiteralPath $Root -Recurse -File -Force | ForEach-Object {
    $rel = $_.FullName.Substring($Root.Length).TrimStart('\')
    $parts = $rel.Split('\')
    if ($parts | Where-Object { $skipDir -contains $_ }) { return }
    if ($skipExt -contains $_.Extension.ToLowerInvariant()) { return }
    if ($_.Name -like '*.bak*') { return }
    $map[$rel] = $_
  }
  return $map
}

"仓库:     $Packages"
"已安装:   $InstallRoot"
""

$rows = @()
$copied = 0
foreach ($pkgJson in (Get-ChildItem -LiteralPath $Packages -Directory | ForEach-Object {
        $j = Join-Path $_.FullName 'package.json'
        if (Test-Path -LiteralPath $j) { $j } })) {
  $pkgDir = Split-Path -Parent $pkgJson
  $name = (Get-Content -LiteralPath $pkgJson -Raw | ConvertFrom-Json).name
  $inst = Join-Path $InstallRoot $name
  if (-not (Test-Path -LiteralPath $inst)) {
    $rows += [pscustomobject]@{ Pkg = $name; File = '(整包缺失)'; Status = '仅仓库'; Repo = ''; Inst = '' }
    continue
  }
  $repoMap = Get-FileMap $pkgDir
  $instMap = Get-FileMap $inst
  foreach ($rel in ($repoMap.Keys | Sort-Object)) {
    $r = $repoMap[$rel]
    if (-not $instMap.ContainsKey($rel)) {
      $rows += [pscustomobject]@{ Pkg = $name; File = $rel; Status = '仅仓库'; Repo = (Get-FileHash -LiteralPath $r.FullName -Algorithm SHA256).Hash.Substring(0, 12); Inst = '' }
      if ($Apply) { $dst = Join-Path $inst $rel; New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dst) | Out-Null; Copy-Item -LiteralPath $r.FullName -Destination $dst -Force; $copied++ }
      continue
    }
    $i = $instMap[$rel]
    $hr = (Get-FileHash -LiteralPath $r.FullName -Algorithm SHA256).Hash
    $hi = (Get-FileHash -LiteralPath $i.FullName -Algorithm SHA256).Hash
    if ($hr -ne $hi) {
      $rows += [pscustomobject]@{ Pkg = $name; File = $rel; Status = '内容不同'; Repo = $hr.Substring(0, 12); Inst = $hi.Substring(0, 12) }
      if ($Apply) { Copy-Item -LiteralPath $r.FullName -Destination $i.FullName -Force; $copied++ }
    }
  }
  foreach ($rel in ($instMap.Keys | Sort-Object)) {
    if (-not $repoMap.ContainsKey($rel)) {
      $rows += [pscustomobject]@{ Pkg = $name; File = $rel; Status = '仅安装'; Repo = ''; Inst = (Get-FileHash -LiteralPath $instMap[$rel].FullName -Algorithm SHA256).Hash.Substring(0, 12) }
    }
  }
}

if ($rows.Count -eq 0) {
  "一致：仓库与已安装副本逐文件 sha256 全同。"
  exit 0
}

$rows | Format-Table -AutoSize | Out-String -Width 200

$byStatus = $rows | Group-Object Status | ForEach-Object { "$($_.Name) $($_.Count)" }
"小结：$($byStatus -join ' / ')（共 $($rows.Count) 处）"
if ($Apply) {
  "已复制 $copied 个文件到已安装目录。对齐后需要重载才生效；台侧整目录指纹跟着变，别忘了最后再重载一次。"
  exit 0
}
"提示：这些都是「仓库改了、DSH 看不见」的部分。同步加 -Apply，或按台侧流程重新安装；"
"      只增改不删除——'仅安装' 的条目需要人工判断是不是该留。"
exit 1
