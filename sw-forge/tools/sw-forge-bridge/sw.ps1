# sw —— sw_forge 本地桥的命令行入口（Windows）
# 依赖同目录的 swd.py（常驻 HTTP 桥）。可移植：桥目录、Python 解释器、端口都不写死本机值。
# 用法：
#   sw health                 看桥和子进程活着没（含 paths 自检段）
#   sw ops                    列 op 名单（扫 py 源文件，不需要子进程）
#   sw census                 调任意 op，第二参数是 args JSON
#   sw build '{"steps":[...]}'
#   sw build '{"steps":[...]}' -NoWait     窗口到点先拿 jobId，不干等（长任务用这个）
#   sw job 1a2b3c4d            查一个 job 的状态（-JobWait 20 可以等它跑完）
#   sw jobs                    列最近 job
#   sw up / sw down / sw reload / sw log（子进程 stderr）/ sw events（桥层事件流水：BUSY/reload/子进程生死等）
#
# 环境变量（都可省）：
#   SW_FORGE_PYTHON        指定 python.exe，跳过自动探测
#   SW_FORGE_PY_DIR        packages/core/py 的位置，默认按 swd.py 所在位置往上找
#   SW_BRIDGE_PORT         固定端口；不设则 47901 起占用就往后挪，实际端口写在 .bridge-port
#   SW_BRIDGE_LOG          子进程 stderr 落盘位置
#   SW_BRIDGE_WINDOW_SEC   窗口秒数（默认 25）；sw 命令行默认 -Window 0 = 老的全阻塞行为

param(
  [Parameter(Position = 0)][string]$Op,
  [Parameter(Position = 1)][string]$ArgsJson = '{}',
  [switch]$Raw,
  [switch]$Health,
  [switch]$Ops,
  [switch]$Up,
  [switch]$Down,
  [switch]$Reload,
  [switch]$Log,
  [switch]$Events,
  [switch]$NoWait,
  [switch]$Force,
  [Alias('help','h')][switch]$ShowHelp,
  [int]$Window = 0,
  [int]$JobWait = 0,
  [int]$Port = 47901
)

$ErrorActionPreference = 'Stop'
# 桥在哪 = 脚本自己所在目录。别处克隆/解压到哪都能用，不依赖固定盘符。
$Root = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
$Daemon = Join-Path $Root 'swd.py'
$PortFile = Join-Path $Root '.bridge-port'
$BoundPort = $null
# 可选配置文件：%APPDATA%\sw-forge\config.json（或 SW_FORGE_CONFIG）——python / bridge_port
function Read-ForgeConfig {
  try {
    $cfgPath = if ($env:SW_FORGE_CONFIG) { $env:SW_FORGE_CONFIG }
               elseif ($env:APPDATA) { Join-Path $env:APPDATA 'sw-forge\config.json' }
               else { Join-Path $HOME '.config/sw-forge/config.json' }
    if (Test-Path -LiteralPath $cfgPath) {
      return (Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json)
    }
  } catch { }
  return $null
}
$ForgeConfig = Read-ForgeConfig
# 端口：显式 SW_BRIDGE_PORT 只认它（与 swd.py 同一口径）；其次配置 bridge_port；否则 47901 起占用了往后让 9 个
if ($env:SW_BRIDGE_PORT -match '^\d+$') {
  $Port = [int]$env:SW_BRIDGE_PORT
  $PortCandidates = @($Port)
} else {
  if ($ForgeConfig -and $ForgeConfig.bridge_port -match '^\d+$') { $Port = [int]$ForgeConfig.bridge_port }
  $PortCandidates = @($Port) + @($Port..($Port + 9))
}

function Test-Port {
  param($P)
  try { $c = [Net.Sockets.TcpClient]::new(); $c.Connect('127.0.0.1', $P); $c.Close(); $true }
  catch { $false }
}

function Get-BridgeHealth {
  param($P)
  try {
    $h = Invoke-RestMethod -Uri "http://127.0.0.1:$P/health" -TimeoutSec 2
    if ($h.ok -and $h.data.daemon -eq 'up') { return $h.data }
  } catch { }
  return $null
}

# 端口是"猜 + 验身份"：只认 /health 回话确认是本桥的那个。
# 光看端口通不通不行——47901 被别的程序（或另一套桥）占了会误判成"桥已在运行"。
# 同一个文件可能有两条路径（目录联接 / 符号链接 / subst / 8.3 短名）。
# 认领身份要比"真实路径"，否则一套桥会认不出自己。
function Resolve-RealPath {
  param($Path)
  if (-not $Path) { return '' }
  try {
    $full = [IO.Path]::GetFullPath($Path)
    $dir = Get-Item -LiteralPath (Split-Path -Parent $full) -Force -ErrorAction Stop
    for ($i = 0; $i -lt 5 -and $dir.LinkType -in @('Junction', 'SymbolicLink'); $i++) {
      $dir = Get-Item -LiteralPath $dir.Target -Force -ErrorAction Stop
    }
    return [IO.Path]::Combine($dir.FullName, (Split-Path -Leaf $full)).ToLowerInvariant()
  } catch { return ([IO.Path]::GetFullPath($Path)).ToLowerInvariant() }
}

function Find-BridgePort {
  $cands = @()
  if (Test-Path -LiteralPath $PortFile) {
    $raw = (Get-Content -LiteralPath $PortFile -Raw).Trim()
    if ($raw -match '^\d{2,5}$') { $cands += [int]$raw }
  }
  $cands += $PortCandidates
  $want = Resolve-RealPath $PortFile
  foreach ($p in ($cands | Select-Object -Unique)) {
    if (-not (Test-Port $p)) { continue }
    $h = Get-BridgeHealth $p
    if (-not $h) { continue }
    # 两套桥并存时按 portFile 认领，避免 A 目录的 sw 停掉 B 目录的桥
    $own = $h.paths.portFile
    if ($own -and ((Resolve-RealPath $own) -ne $want)) { continue }
    return $p
  }
  return $null
}

function Invoke-PyProbe {
  param($Exe, [string[]]$Pre, [string]$Code)
  $all = @($Pre) + @('-c', $Code)
  try { return ((& $Exe @all 2>$null) | Out-String).Trim() } catch { return '' }
}

# 解释器探测链：SW_FORGE_PYTHON → py -3 → python → python3。
# 逐个验两件事：版本 ≥ 3.9、能 import win32com（缺这个子进程一进来就崩）。
function Resolve-Python {
  if ($env:SW_FORGE_PYTHON) {
    if (-not (Test-Path -LiteralPath $env:SW_FORGE_PYTHON)) {
      throw "SW_FORGE_PYTHON 指向的文件不存在：$($env:SW_FORGE_PYTHON)"
    }
    return @{ Exe = $env:SW_FORGE_PYTHON; Pre = @(); Label = 'SW_FORGE_PYTHON' }
  }
  if ($ForgeConfig -and $ForgeConfig.python) {
    $cfgPy = [string]$ForgeConfig.python
    if ($cfgPy -and (Test-Path -LiteralPath $cfgPy)) {
      return @{ Exe = $cfgPy; Pre = @(); Label = 'config.python' }
    }
  }
  $tries = @(
    @{ Exe = 'py';      Pre = @('-3'); Label = 'py -3' },
    @{ Exe = 'python';  Pre = @();     Label = 'python' },
    @{ Exe = 'python3'; Pre = @();     Label = 'python3' }
  )
  $noCom = @()
  foreach ($t in $tries) {
    if (-not (Get-Command $t.Exe -ErrorAction SilentlyContinue)) { continue }
    $ver = Invoke-PyProbe $t.Exe $t.Pre "import sys; print('%d.%d' % sys.version_info[:2])"
    if (-not $ver) { continue }
    try { $okVer = [version]$ver -ge [version]'3.9' } catch { $okVer = $false }
    if (-not $okVer) { continue }
    if ((Invoke-PyProbe $t.Exe $t.Pre "import win32com.client; print('ok')") -ne 'ok') {
      $noCom += "$($t.Label) ($ver)"
      continue
    }
    return @{ Exe = $t.Exe; Pre = $t.Pre; Label = "$($t.Label) $ver" }
  }
  if ($noCom.Count -gt 0) {
    throw ("找到 $($noCom -join '、')，但缺 pywin32。装一下：`n  <上面那个解释器> -m pip install pywin32")
  }
  throw ("没找到 Python 3.9+。先装 Python 3.9 以上 + pywin32（pip install pywin32），`n" +
         "或用 `$env:SW_FORGE_PYTHON 指向 python.exe。")
}

function Invoke-Bridge {
  param($Method, $Path, $Body)
  $uri = "http://127.0.0.1:$BoundPort$Path"
  if ($Method -eq 'GET') { return Invoke-RestMethod -Uri $uri -Method Get -TimeoutSec 900 }
  $json = if ($Body) { $Body | ConvertTo-Json -Depth 20 -Compress } else { '{}' }
  $bytes = [Text.Encoding]::UTF8.GetBytes($json)
  return Invoke-RestMethod -Uri $uri -Method Post -Body $bytes -ContentType 'application/json; charset=utf-8' -TimeoutSec 900
}

function Start-Bridge {
  $p = Find-BridgePort
  if ($p) { $script:BoundPort = $p; Write-Host "桥已在运行：http://127.0.0.1:$p" -ForegroundColor Yellow; return }
  if (-not (Test-Path -LiteralPath $Daemon)) { throw "找不到 $Daemon" }
  $py = Resolve-Python
  $argList = @($py.Pre) + @('"' + $Daemon + '"')
  Start-Process -FilePath $py.Exe -ArgumentList $argList -WindowStyle Hidden -WorkingDirectory $Root | Out-Null
  for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 250
    $p = Find-BridgePort
    if ($p) { $script:BoundPort = $p; Write-Host "桥已启动：http://127.0.0.1:$p （$($py.Label)）" -ForegroundColor Green; return }
  }
  throw ("桥启动超时（$($py.Label)，$Daemon）。手动跑一次看报错：`n" +
         "  & '$($py.Exe)' $($py.Pre -join ' ') '$Daemon'")
}

function Stop-Bridge {
  $p = $BoundPort
  if (-not $p) { $p = Find-BridgePort }
  if (-not $p) { Write-Host '桥没在运行'; return }
  $conn = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
  if (-not $conn) { Write-Host '桥没在运行'; return }
  $procId = ($conn | Select-Object -First 1).OwningProcess
  Stop-Process -Id $procId -Force
  Write-Host "已停 daemon（pid $procId，端口 $p），执行环境里的 SW 子进程随之退出"
}

function Show-Json {
  param($Obj)
  $Obj | ConvertTo-Json -Depth 30
}

function Show-Usage {
  Write-Host @'
sw —— sw_forge 本地桥

  sw health / sw ops / sw up / sw down / sw reload / sw log / sw events
  sw jobs                     最近 job 列表
  sw job <jobId> [-JobWait 秒] 查一个 job（-JobWait 20 等它跑完）
  sw <op> '<args json>'        例: sw census '{}'
                               例: sw inspect '{"doc":"当前"}'
  sw <op> '<args>' -NoWait     长任务：窗口到点先拿 jobId，不干等
  sw <op> '<args>' -Window 60  自定义窗口秒数（0 = 老的全阻塞行为，默认）

端口 47901 起（占用自动后挪，实际端口见 .bridge-port）
改完 py 代码：sw reload（有 op 在跑会被拒，确实要中断：sw reload -Force）
'@
}

try {
  if ($ShowHelp -or $Op -in @('help', '--help', '-h', '-?')) { Show-Usage; return }
  if ($Down)   { Stop-Bridge; return }
  if ($Up)     { Start-Bridge; return }
  if ($Ops)    { Start-Bridge; Show-Json (Invoke-Bridge GET '/ops'); return }
  if ($Health) { Start-Bridge; Show-Json (Invoke-Bridge GET '/health'); return }
  if ($Log)    { Start-Bridge; Show-Json (Invoke-Bridge GET '/log?n=60'); return }
  if ($Events) { Start-Bridge; Show-Json (Invoke-Bridge GET '/events?tail=60'); return }
  if ($Reload) { Start-Bridge; Show-Json (Invoke-Bridge POST '/reload' @{ force = [bool]$Force }); return }

  # 裸子命令：sw health / sw up 这类写法必须能跑。
  # 2026-12-16 之前的坑：裸写不命中任何 switch，就被当成 op 名 POST 过去，桥回
  # UNKNOWN_OP；而 Start-Bridge 已经先把桥拉起来了，于是"报错了但看着像成功"。
  # 只认这六个词，绝不扩到 status/save 这些真 op（它们必须照常走 /op）。
  switch ($Op) {
    'up'     { Start-Bridge; return }
    'down'   { Stop-Bridge; return }
    'reload' { Start-Bridge; Show-Json (Invoke-Bridge POST '/reload' @{ force = [bool]$Force }); return }
    'log'    { Start-Bridge; Show-Json (Invoke-Bridge GET '/log?n=60'); return }
    'events' { Start-Bridge; Show-Json (Invoke-Bridge GET '/events?tail=60'); return }
    'health' { Start-Bridge; Show-Json (Invoke-Bridge GET '/health'); return }
    'ops'    { Start-Bridge; Show-Json (Invoke-Bridge GET '/ops'); return }
  }

  # 子命令而不是参数：job 的 id 就占第二位置，省一个开关
  if ($Op -eq 'jobs') { Start-Bridge; Show-Json (Invoke-Bridge GET '/jobs'); return }
  if ($Op -eq 'job') {
    Start-Bridge
    $jid = ($ArgsJson -replace '[^0-9a-fA-F]', '')
    if (-not $jid) { Write-Host '用法：sw job <jobId> [-JobWait 秒]' -ForegroundColor Yellow; return }
    Show-Json (Invoke-Bridge GET "/job?jobId=$jid&wait=$JobWait")
    return
  }

  if (-not $Op) {
    Show-Usage
    return
  }

  Start-Bridge
  # 默认 Window=0 -> 服务端回到全阻塞（脚本行为与以前一致）；-NoWait 才窗口化
  $win = $Window
  if ($NoWait -and $win -le 0) { $win = 25 }
  $body = @{ op = $Op; args = ($ArgsJson | ConvertFrom-Json); window = $win }
  $r = Invoke-Bridge POST '/op' $body
  Show-Json $r
  if ($r.pending) {
    Write-Host "op 还在跑，已交后台：jobId $($r.jobId)（不是失败）。查结果：sw job $($r.jobId) -JobWait 120" -ForegroundColor Cyan
    return
  }
  if ($r.code -eq 'BUSY') {
    Write-Host "忙：已有 op 在跑（jobId $($r.jobId)）。别重发，用 sw job $($r.jobId) 等它结束。" -ForegroundColor Yellow
    exit 1
  }
  if (-not $r.ok) { exit 1 }
}
catch {
  Write-Host ("失败：" + $_.Exception.Message) -ForegroundColor Red
  exit 2
}
