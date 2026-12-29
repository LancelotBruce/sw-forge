<#
.SYNOPSIS
  sw-forge 主链 golden 回归：extrude / cut / pattern / fillet / mirror / section

.DESCRIPTION
  用一个几何完全可整算的固定配方建测试件，逐步核对体积、bbox、新增特征名。
  先 `-Record` 录一次基线，之后每次改完代码跑默认模式对账，偏差即报红。

  配方（x∈[0,80], y∈[0,10], z∈[-80,80]，右视面 x=0 镜像后不重叠）：
    S1 基体 80x160x10                    V = 128000
    S2 Ø16 通孔（x=40,z=0，through_all）  V = 125989.3807
    S3 孔线性阵列 x3 spacing 20 沿 z       V = 121968.1421
    S4 四条竖边 R3 圆角                   V = 121890.8853
    S5 关于右视面镜像（force，体积翻倍）    V = 243781.7706
    S6 剖面显示 + 撤销                     V 不变

  设计约束：每一步的几何都必须能被理论体积整除校验，且不产生重叠/相切，
  这样基线不只是"上次跑出来的数"，而是能对照公式解释的数。

.EXAMPLE
  pwsh -NoProfile -File scripts\golden-regression.ps1 -Record
.EXAMPLE
  pwsh -NoProfile -File scripts\golden-regression.ps1
#>
param(
  [switch]$Record,
  [switch]$Keep,
  [switch]$ResetGate,
  [int]$Port = 47901,
  [int]$BusyWaitSec = 120,
  [string]$BaselinePath = (Join-Path $PSScriptRoot 'golden-baseline.json')
)

$ErrorActionPreference = 'Stop'
$base = "http://127.0.0.1:$Port"
$script:LeaseToken = $null

function Invoke-Op {
  param([string]$Op, [hashtable]$OpArgs = @{}, [int]$TimeoutSec = 900)
  $deadline = (Get-Date).AddSeconds([Math]::Max(0, $BusyWaitSec))
  while ($true) {
    $payload = @{ op = $Op; args = $OpArgs }
    if ($script:LeaseToken) { $payload['leaseToken'] = $script:LeaseToken }
    $body = $payload | ConvertTo-Json -Depth 20 -Compress
    $bytes = [Text.Encoding]::UTF8.GetBytes($body)
    $r = Invoke-RestMethod -Uri "$base/op" -Method Post -Body $bytes `
      -ContentType 'application/json; charset=utf-8' -TimeoutSec $TimeoutSec
    if ($r.pending) {
      $j = $null
      for ($k = 0; $k -lt 20; $k++) {
        $j = Invoke-RestMethod -Uri "$base/job?jobId=$($r.jobId)&wait=120" -TimeoutSec ($TimeoutSec + 60)
        if ($j.data.result) { break }
        if ($j.data.state -eq 'error') { break }
      }
      if ($j -and $j.data.result) { return $j.data.result }
      return $j
    }
    if ($r.ok) { return $r }
    if ("$($r.code)" -match 'BUSY') {
      if ((Get-Date) -lt $deadline) {
        $wait = 2
        if ($r.retryAfterSec) { $wait = [Math]::Max(1, [Math]::Min(10, [int]$r.retryAfterSec)) }
        Start-Sleep -Seconds $wait
        continue
      }
      return $r
    }
    return $r
  }
}

function Measure-Part {
  param([string]$Doc)
  $m = Invoke-Op 'inspect' @{ doc = $Doc; features = $true }
  if (-not $m.ok) { return $null }
  return $m.data
}

# ---------------------------------------------------------------- 环境检查
$st = Invoke-Op 'status' @{}
if ($null -eq $st) {
  Write-Host "桥无响应（不是 SW 未连接）；先确认桥进程与端口。" -ForegroundColor Red
  exit 2
}
if (-not $st.ok) {
  if ("$($st.code)" -match 'BUSY') {
    $who = if ($st.leaseHolder) { "预约 $($st.leaseHolder)" } elseif ($st.activeOp) { "$($st.activeOp)" } else { '其他请求' }
    Write-Host "桥被占用（$who），等了 $BusyWaitSec 秒仍未空闲；这不是 SW 未连接，稍后重试即可。" -ForegroundColor Yellow
    if ($st.hint) { Write-Host "  $($st.hint)" -ForegroundColor DarkYellow }
  } else {
    Write-Host "status 失败：$($st.code) $($st.message)" -ForegroundColor Red
  }
  exit 2
}
if ("$($st.data.sw)" -eq '未连接') {
  Write-Host "SW 未连接，先把 SOLIDWORKS 打开再跑。" -ForegroundColor Red
  exit 2
}

# 短时独占预约：golden 依赖活动文档，防止并发会话中途 build/切换文档打断流水线。
$leaseBody = @{ holder = 'golden-regression'; ttlSec = 300; waitSec = $BusyWaitSec } | ConvertTo-Json -Compress
$lease = $null
try {
  $lease = Invoke-RestMethod -Uri "$base/lease" -Method Post -Body ([Text.Encoding]::UTF8.GetBytes($leaseBody)) `
    -ContentType 'application/json; charset=utf-8' -TimeoutSec ($BusyWaitSec + 30)
} catch {
  $lease = $null
}
if (-not $lease -or -not $lease.ok) {
  $code = if ($lease) { "$($lease.code)" } else { 'NO_RESPONSE' }
  if ($code -match 'BUSY') {
    $who = if ($lease.leaseHolder) { "预约 $($lease.leaseHolder)" } elseif ($lease.activeOp) { "$($lease.activeOp)" } else { '其他请求' }
    Write-Host "桥被占用（$who），等了 $BusyWaitSec 秒仍未抢到独占窗口；稍后重试，不是 SW 未连接。" -ForegroundColor Yellow
    if ($lease.hint) { Write-Host "  $($lease.hint)" -ForegroundColor DarkYellow }
  } else {
    Write-Host "独占预约失败：$code $($lease.message)（若桥是旧版没有 /lease，需要先重启桥）" -ForegroundColor Red
  }
  exit 2
}
$script:LeaseToken = $lease.data.token

try {
if ($ResetGate) {
  $null = Invoke-Op 'dev_gate' @{ reset = $true; note = 'golden 回归窗口' }
}

# ---------------------------------------------------------------- 新建测试件
$made = Invoke-Op 'dev_new' @{
  name    = 'golden'
  purpose = 'golden 六链基线：extrude/cut/pattern/fillet/mirror/section'
}
if (-not $made.ok) {
  Write-Host "dev_new 失败：$($made.code) $($made.message)" -ForegroundColor Red
  exit 2
}
$doc = $made.data.path
$title = $made.data.title
Write-Host "测试件：$title" -ForegroundColor Cyan

# 开工卡闸门（SW_FORGE_CARD_GATE=on）：测试件也要先落卡，否则 build 回 NO_WORK_CARD。
# 卡放在工作根 cards\ 下，文件名用文档标题；收尾删测试件时一并删卡。
$cardsDir = Join-Path (Split-Path (Split-Path $doc -Parent) -Parent) 'cards'
New-Item -ItemType Directory -Force -Path $cardsDir | Out-Null
$cardPath = Join-Path $cardsDir ($title + '.json')
@{
  version     = 1
  part        = [IO.Path]::GetFileNameWithoutExtension($title)
  solidCount  = 1
  features    = @('凸台-拉伸1', '切除-拉伸1', '阵列(线性)1', '圆角1', '镜向1')
  volumeMm3   = 243781.77
  volumeTolPct = 2
  note        = 'golden 六链回归测试件（脚本自动生成，收尾删除）'
} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $cardPath -Encoding utf8

# ---------------------------------------------------------------- 配方
# 竖边：板的四个角 (x=0/80, z=-/+80)。射线必须从板外朝内打，否则沿 +z 会穿过
# 整个零件命中对侧同一条边（实测只圆到 2 条边、体积只减一半）。
$edgeSpecs = @(
  @{ origin_mm = @(0, 5, -85);  direction_mm = @(0, 0, 1) }
  @{ origin_mm = @(0, 5, 85);   direction_mm = @(0, 0, -1) }
  @{ origin_mm = @(80, 5, -85); direction_mm = @(0, 0, 1) }
  @{ origin_mm = @(80, 5, 85);  direction_mm = @(0, 0, -1) }
)

$steps = @(
  @{ name = 'S1 基体 80x160x10'; op = 'build'; expect = 128000.0
     args = @{ atomic = $true; steps = @(
        @{ op = 'sketch'; on = 'top'; entities = @(@{ type = 'rectangle'; center = @(40, 0); corner = @(80, 80) }) }
        @{ op = 'extrude'; depth = 10 }
     ) } }
  @{ name = 'S2 Ø16 通孔 through_all'; op = 'build'; expect = 125989.3807
     args = @{ atomic = $true; steps = @(
        @{ op = 'sketch'; on = 'top'; entities = @(@{ type = 'circle'; center = @(40, 0); radius = 8 }) }
        @{ op = 'cut'; end = 'through_all' }
     ) } }
  @{ name = 'S3 孔阵列 x3 spacing20 沿z'; op = 'feat_pattern'; expect = 121968.1421
     args = @{ kind = 'linear'; feature = '切除-拉伸1'; count = 3; spacing_mm = 20; axis = 'z' } }
  @{ name = 'S4 四条竖边 R3'; op = 'feat_fillet'; expect = 121890.8853
     args = @{ radius_mm = 3; edges = $edgeSpecs } }
  @{ name = 'S5 关于右视面镜像'; op = 'feat_mirror'; expect = 243781.7706
     args = @{ about = 'right'; force = $true } }
  @{ name = 'S6 剖面 on + remove'; op = 'section'; expect = 243781.7706
     args = @{ on = 'front'; reverse = $true; cap = $true } }
)

# ---------------------------------------------------------------- 逐跑
$rows = @()
$failed = $null
$prevVol = 0.0
foreach ($s in $steps) {
  $a = @{} + $s.args
  $a['doc'] = $doc
  $t0 = Get-Date
  $r = Invoke-Op $s.op $a
  $dt = [int]((Get-Date) - $t0).TotalMilliseconds
  $m = Measure-Part $doc
  $vol = if ($m) { [double]$m.volume_mm3 } else { $null }
  $bbox = if ($m) { ($m.bbox.size_mm | ForEach-Object { [math]::Round($_, 2) }) -join 'x' } else { '-' }
  $newFeat = if ($m -and $m.features) { ($m.features | Select-Object -Last 3 | ForEach-Object { "$($_.name)[$($_.type)]" }) -join ',' } else { '-' }
  $rows += [pscustomobject]@{
    Step     = $s.name
    Ok       = [bool]$r.ok
    Code     = if ($r.ok) { '' } else { "$($r.code)" }
    Volume   = $vol
    Delta    = if ($null -ne $vol) { [math]::Round($vol - $prevVol, 4) } else { $null }
    Expect   = $s.expect
    Emerge   = if ($null -ne $vol) { [math]::Round($vol - $s.expect, 4) } else { $null }
    Bbox     = $bbox
    Tail     = $newFeat
    Ms       = $dt
  }
  if (-not $r.ok) { $failed = "$($s.name) -> $($r.code) $($r.message)"; break }
  if ($null -ne $vol) { $prevVol = $vol }
}

$rows | Format-Table -AutoSize | Out-String -Width 200 | Write-Host

# ---------------------------------------------------------------- 剖面撤销
if (-not $failed) {
  $c = Invoke-Op 'section' @{ doc = $doc; remove = $true }
  $m2 = Measure-Part $doc
  $same = if ($m2) { [math]::Abs([double]$m2.volume_mm3 - $prevVol) -lt 0.01 } else { $false }
  Write-Host ("S6b 剖面撤销：ok={0} 体积不变={1} ({2})" -f $c.ok, $same, $(if ($m2) { [math]::Round([double]$m2.volume_mm3, 4) } else { 'n/a' }))
  if (-not $c.ok -or -not $same) { $failed = "剖面撤销异常" }
}

# ---------------------------------------------------------------- 收尾
if (-not $Keep) {
  $null = Invoke-Op 'dev_close' @{ doc = $doc; delete = $true }
  Remove-Item -LiteralPath $cardPath -ErrorAction SilentlyContinue
  Write-Host "测试件已删除：$title"
} else {
  Write-Host "测试件保留：$doc"
}

if ($failed) {
  Write-Host "FAIL：$failed" -ForegroundColor Red
  exit 1
}

# ---------------------------------------------------------------- 基线
if ($Record) {
  $payload = [pscustomobject]@{
    recordedAt = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    recipe     = 'x[0,80] y[0,10] z[-80,80]'
    steps      = $rows | Select-Object Step, Volume, Expect, Bbox, Tail
  }
  $payload | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $BaselinePath -Encoding utf8
  Write-Host "基线已写入 $BaselinePath" -ForegroundColor Green
  exit 0
}

if (-not (Test-Path -LiteralPath $BaselinePath)) {
  Write-Host "没有基线，先跑 -Record 录一次：$BaselinePath" -ForegroundColor Yellow
  exit 0
}

$bl = Get-Content -LiteralPath $BaselinePath -Raw -Encoding utf8 | ConvertFrom-Json
$bad = 0
for ($i = 0; $i -lt $bl.steps.Count; $i++) {
  $b = $bl.steps[$i]
  $c = $rows[$i]
  if ($null -eq $c.Volume) { Write-Host "X $($b.Step)：没读到体积"; $bad++; continue }
  $tol = [math]::Max(0.05, [math]::Abs([double]$b.Volume) * 1e-6)
  if ([math]::Abs($c.Volume - [double]$b.Volume) -gt $tol) {
    Write-Host ("X {0}: 体积 {1} vs 基线 {2}（差 {3}）" -f $b.Step, [math]::Round($c.Volume, 4), $b.Volume, [math]::Round($c.Volume - [double]$b.Volume, 4)) -ForegroundColor Red
    $bad++
  }
  if ($c.Bbox -ne $b.Bbox) {
    Write-Host ("X {0}: bbox {1} vs 基线 {2}" -f $b.Step, $c.Bbox, $b.Bbox) -ForegroundColor Red
    $bad++
  }
  if ($c.Tail -ne $b.Tail) {
    Write-Host ("! {0}: 尾部特征 {1} vs 基线 {2}（编号漂移或类型变了）" -f $b.Step, $c.Tail, $b.Tail) -ForegroundColor Yellow
  }
}
if ($bad -eq 0) {
  Write-Host "PASS：6 步体积/bbox 全部与基线一致（容差 0.05 mm3）" -ForegroundColor Green
  exit 0
}
Write-Host "FAIL：$bad 项不匹配" -ForegroundColor Red
exit 1
} finally {
  if ($script:LeaseToken) {
    try {
      $relBody = @{ token = $script:LeaseToken } | ConvertTo-Json -Compress
      $rel = Invoke-RestMethod -Uri "$base/lease/release" -Method Post -Body ([Text.Encoding]::UTF8.GetBytes($relBody)) `
        -ContentType 'application/json; charset=utf-8' -TimeoutSec 10
      if (-not $rel.ok) { Write-Host "预约释放失败：$($rel.code)" -ForegroundColor Yellow }
    } catch {
      Write-Host "预约释放请求失败：$($_.Exception.Message)" -ForegroundColor Yellow
    }
    $script:LeaseToken = $null
  }
}
