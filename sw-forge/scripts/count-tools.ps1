# 按代码实读统计：JS 侧注册了多少工具、桥上有多少 op、差在哪、文档写的对不对。
#
#   pwsh -NoProfile -File scripts\count-tools.ps1
#   pwsh -NoProfile -File scripts\count-tools.ps1 -Json     # 只出 JSON，给脚本用
#
# 口径（2026-12-13 与 TOOLS.md 对齐）：
#   · 工具 = packages\*\lib\**\*.js 里 `name: 'sw_xxx'` 去重后的个数（真注册进 registry 的）
#   · op   = 桥 GET /ops 的清单；桥没起时退化成扫 py 里的 `@op` + def
#   · "只有 op 没工具" = 在 lib 里找不到 `call('<op>')` 的 op
# 文档那边只做对账告警，不改文件：数量对不上是常态，改不改由人决定。
param(
    [string]$Repo = "",
    [string]$Bridge = "http://127.0.0.1:47901",
    [switch]$Json
)

$ErrorActionPreference = "Stop"
if (-not $Repo) { $Repo = Join-Path $PSScriptRoot "..\packages" }
$Repo = [IO.Path]::GetFullPath($Repo)

# py 侧两种注册写法都要认：
#   ① `@op` 装饰器 + def（core 那批）
#   ② `OPS = { "name": func, ... }` 字典（feature / mesh / param / surface / assembly）
function Get-OpNamesFromPy([string]$path) {
    $lines = Get-Content -LiteralPath $path -Encoding utf8
    $names = New-Object System.Collections.Generic.List[string]
    $text = ($lines -join "`n")
    [regex]::Matches($text, '(?m)^@op\b[^\n]*\n(?:@[^\n]*\n)*\s*def\s+([A-Za-z_]\w*)') |
        ForEach-Object { $names.Add($_.Groups[1].Value) }
    # 只在 `OPS = {` 到下一个顶格 `}` 之间找，且只认"字符串键 → 裸函数名"的行，
    # 别的字典（工艺档、单位表）键值带引号或数字，天然被排除。
    $inOps = $false
    foreach ($ln in $lines) {
        if (-not $inOps) {
            # 只认 `OPS = {` 单独一行开头的字典；`OPS = {}`（空字典 + @op 装饰器那种）不算，
            # 否则会把后面所有 dict 全吞进来，数出一堆 "ok"/"path"。
            if ($ln -match '^OPS\s*=\s*\{\s*$') { $inOps = $true }
            continue
        }
        if ($ln -match '^\}') { $inOps = $false; continue }
        $m = [regex]::Match($ln, '^\s*"([a-z][a-z0-9_]*)"\s*:\s*[A-Za-z_]\w*\s*,?\s*$')
        if ($m.Success) { $names.Add($m.Groups[1].Value) }
    }
    return $names
}

$pkgs = @("core", "feature", "surface", "mesh", "param", "drawing", "sheetmetal", "analysis")
$byPkg = [ordered]@{}
$toolNames = New-Object System.Collections.Generic.List[string]

foreach ($p in $pkgs) {
    $dir = Join-Path $Repo "$p\lib"
    if (-not (Test-Path -LiteralPath $dir)) { continue }
    $set = New-Object System.Collections.Generic.List[string]
    Get-ChildItem -LiteralPath $dir -Recurse -Filter *.js | ForEach-Object {
        $t = Get-Content -LiteralPath $_.FullName -Raw -Encoding utf8
        [regex]::Matches($t, "name:\s*['""](sw_[a-z0-9_]+)['""]") | ForEach-Object {
            $n = $_.Groups[1].Value
            if (-not $set.Contains($n)) { $set.Add($n) }
        }
    }
    $byPkg[$p] = $set.Count
    $toolNames.AddRange($set)
}
$toolTotal = ($toolNames | Sort-Object -Unique).Count

# 所有 lib js 的正文拼一份，用来判"这个 op 有没有被工具调过"
$allJs = ""
Get-ChildItem -LiteralPath $Repo -Recurse -Filter *.js |
    Where-Object { $_.FullName -match '\\lib\\' } |
    ForEach-Object { $allJs += (Get-Content -LiteralPath $_.FullName -Raw -Encoding utf8) }

$opNames = @()
$opSource = ""
try {
    # 桥刚起时 /ops 可能还没扫完（回 0），重试两次再下结论，别把 0 当"没有 op"。
    $resp = $null
    for ($i = 0; $i -lt 3; $i++) {
        $resp = Invoke-RestMethod -Uri "$Bridge/ops" -TimeoutSec 20
        if ($resp.data.total -and $resp.data.total -gt 0) { break }
        Start-Sleep -Seconds 1
    }
    if (-not $resp.data.total) { throw "桥回 0 个 op" }
    # byFile 是 JSON 对象 → PowerShell 拿到的是 PSCustomObject，没有 .Values，
    # 必须走 PSObject.Properties（写 .Values 会静默得到空集，数出 0 个 op）。
    $opNames = @($resp.data.byFile.PSObject.Properties.Value |
                ForEach-Object { $_ } | Sort-Object -Unique)
    $opSource = "桥 $Bridge"
} catch {
    $opSource = "py 扫描（桥没起）"
    Get-ChildItem -LiteralPath $Repo -Recurse -Filter "ops_*.py" | ForEach-Object {
        $opNames += Get-OpNamesFromPy $_.FullName
    }
    $opNames = @($opNames | Sort-Object -Unique)
}
$opTotal = $opNames.Count

# 只有 op 没有 JS 工具的那些：lib 里没有任何 call('<op>') 的引用
$opOnly = @()
foreach ($o in $opNames) {
    if ($allJs -notmatch ("call\(\s*['`"]" + [regex]::Escape($o) + "['`"]")) {
        $opOnly += $o
    }
}

# 文档对账：README 与 TOOLS.md 里写的数，跟实读的比
$docReports = @()
$readme = Join-Path (Split-Path -Parent $Repo) "README.md"
if (Test-Path -LiteralPath $readme) {
    $t = Get-Content -LiteralPath $readme -Raw -Encoding utf8
    $m = [regex]::Match($t, "共 \*\*(\d+) 个注册工具 / 桥 (\d+) 个 op\*\*")
    if ($m.Success) {
        $docReports += [pscustomobject]@{ File = "README.md"; Tools = [int]$m.Groups[1].Value; Ops = [int]$m.Groups[2].Value }
    }
}
$toolsMd = Join-Path (Split-Path -Parent $Repo) "TOOLS.md"
if (Test-Path -LiteralPath $toolsMd) {
    $t = Get-Content -LiteralPath $toolsMd -Raw -Encoding utf8
    $mt = [regex]::Match($t, "(\d+) 个注册工具")
    $mo = [regex]::Match($t, "桥 op \*\*(\d+) 个\*\*")
    if ($mt.Success -or $mo.Success) {
        $docReports += [pscustomobject]@{
            File  = "TOOLS.md"
            Tools = if ($mt.Success) { [int]$mt.Groups[1].Value } else { $null }
            Ops   = if ($mo.Success) { [int]$mo.Groups[1].Value } else { $null }
        }
    }
}

if ($Json) {
    [pscustomobject]@{
        packages = $byPkg
        tools    = $toolTotal
        ops      = $opTotal
        opSource = $opSource
        opOnly   = $opOnly
        docs     = $docReports
    } | ConvertTo-Json -Depth 5
    return
}

Write-Host "工具（lib 里注册的）："
foreach ($k in $byPkg.Keys) { Write-Host ("  {0,-8} {1,3}" -f $k, $byPkg[$k]) }
Write-Host ("  {0,-8} {1,3}" -f "合计", $toolTotal)
Write-Host ""
Write-Host ("op（{0}）：{1}" -f $opSource, $opTotal)
Write-Host ("差 {0} 个：只有 op 没注册工具 ——" -f ($opTotal - $toolTotal))
foreach ($o in $opOnly) { Write-Host ("  · {0}" -f $o) }
Write-Host ""
if ($docReports.Count -eq 0) {
    Write-Host "文档：没找到可对账的数字。"
} else {
    foreach ($d in $docReports) {
        $bad = @()
        if ($null -ne $d.Tools -and $d.Tools -ne $toolTotal) { $bad += "工具 $($d.Tools)≠$toolTotal" }
        if ($null -ne $d.Ops -and $d.Ops -ne $opTotal) { $bad += "op $($d.Ops)≠$opTotal" }
        if ($bad.Count -eq 0) { Write-Host ("文档 {0}：一致。" -f $d.File) }
        else { Write-Host ("文档 {0}：滞后（{1}）" -f $d.File, ($bad -join "，")) }
    }
}
