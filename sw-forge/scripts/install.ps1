# sw-forge 通用安装器（Windows / PowerShell 5.1+）
#
#   pwsh -NoProfile -File scripts\install.ps1
#   pwsh -NoProfile -File scripts\install.ps1 -WorkDir D:\data\sw-forge -Python C:\Python312\python.exe
#   pwsh -NoProfile -File scripts\install.ps1 -DryRun     # 只打印计划，不写盘、不启动
#
# 做什么：
#   1) 定位仓库根（本脚本上一级）与 Python，校验 packages\core\py\forge_server.py
#   2) 写配置文件 %APPDATA%\sw-forge\config.json（SW_FORGE_CONFIG 可改位置）
#   3) 生成启动器 <WorkDir>\bin\sw.cmd 与 sw-forge-mcp.cmd
#   4) -SetEnv：写入用户级环境变量 SW_FORGE_HOME / SW_FORGE_WORK 并把 bin 加进 PATH
#   5) 同步 SKILL.md 到豆包技能目录（-NoSkill 跳过）
#   6) 启动桥并做 /health 自检（-NoStart 跳过）
param(
    [string]$WorkDir = '',
    [string]$Python = '',
    [string]$ForgeHome = '',
    [string]$SwExe = '',
    [int]$Port = 0,
    [string]$BinDir = '',
    [string]$SkillTarget = "$env:USERPROFILE\Doubao\skills\sw-forge",
    [switch]$SetEnv,
    [switch]$NoSkill,
    [switch]$NoStart,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

function Expand-PathValue([string]$p) {
    if (-not $p) { return '' }
    return [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($p.Trim('"')))
}

# ---------------------------------------------------------------- 1. 仓库与 Python
$Repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$CoreScript = Join-Path $Repo 'packages\core\py\forge_server.py'
$McpScript = Join-Path $Repo 'packages\core\py\forge_mcp.py'
$SwPs1 = Join-Path $Repo 'tools\sw-forge-bridge\sw.ps1'
if (-not (Test-Path -LiteralPath $CoreScript)) {
    throw "仓库结构不对，找不到：$CoreScript"
}
if (-not $ForgeHome) { $ForgeHome = $Repo } else { $ForgeHome = Expand-PathValue $ForgeHome }

# 配置文件路径（与 paths.py / swd.py / sw.ps1 同口径）
$appData = if ($env:APPDATA) { $env:APPDATA } else { Join-Path $HOME 'AppData\Roaming' }
$ConfigPath = if ($env:SW_FORGE_CONFIG) { Expand-PathValue $env:SW_FORGE_CONFIG } else {
    Join-Path $appData 'sw-forge\config.json'
}
$OldCfg = $null
if (Test-Path -LiteralPath $ConfigPath) {
    try { $OldCfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $OldCfg = $null }
}

function Resolve-PythonExe {
    $cands = @()
    if ($Python) { $cands += (Expand-PathValue $Python) }
    if ($env:SW_FORGE_PYTHON) { $cands += (Expand-PathValue $env:SW_FORGE_PYTHON) }
    if ($OldCfg -and $OldCfg.python) { $cands += (Expand-PathValue ([string]$OldCfg.python)) }
    # py 启动器优先于 PATH 上的 python：某些环境（IDE/沙箱）会把 python 指到临时解释器
    try {
        $viaPy = & py -3 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $viaPy) { $cands += ($viaPy | Select-Object -First 1).Trim() }
    } catch { }
    foreach ($name in @('python', 'python3')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source) { $cands += $cmd.Source }
    }
    foreach ($p in ($cands | Where-Object { $_ } | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $p)) { continue }
        try {
            $v = & $p -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $v) { return $p }
        } catch { }
    }
    throw '找不到可用的 Python：用 -Python 指定 python.exe，或设 SW_FORGE_PYTHON'
}

if (-not $Python) { $Python = Resolve-PythonExe } else { $Python = Expand-PathValue $Python }
if (-not (Test-Path -LiteralPath $Python)) { throw "Python 不存在：$Python" }

# ---------------------------------------------------------------- 2. 配置
if (-not $WorkDir) {
    if ($OldCfg -and $OldCfg.work) { $WorkDir = Expand-PathValue ([string]$OldCfg.work) }
    elseif ($env:SW_FORGE_WORK) { $WorkDir = Expand-PathValue $env:SW_FORGE_WORK }
    else {
        if ($env:LOCALAPPDATA) { $base = $env:LOCALAPPDATA } else { $base = Join-Path $HOME 'AppData\Local' }
        $WorkDir = Join-Path $base 'sw-forge'
    }
} else { $WorkDir = Expand-PathValue $WorkDir }

$cfg = [ordered]@{}
if ($OldCfg) {
    foreach ($prop in $OldCfg.PSObject.Properties) { $cfg[$prop.Name] = $prop.Value }
}
$cfg['home'] = $ForgeHome
$cfg['work'] = $WorkDir
$cfg['python'] = $Python
if ($SwExe) { $cfg['sw_exe'] = Expand-PathValue $SwExe }
elseif ($OldCfg -and $OldCfg.PSObject.Properties['sw_exe']) { $cfg['sw_exe'] = [string]$OldCfg.sw_exe }
if ($Port -gt 0) { $cfg['bridge_port'] = $Port }

if (-not $BinDir) { $BinDir = Join-Path $WorkDir 'bin' } else { $BinDir = Expand-PathValue $BinDir }

# ---------------------------------------------------------------- 3. 启动器
$swCmd = @"
@echo off
setlocal
if not defined SW_FORGE_HOME set "SW_FORGE_HOME=$ForgeHome"
if not defined SW_FORGE_WORK set "SW_FORGE_WORK=$WorkDir"
if not defined SW_FORGE_PYTHON set "SW_FORGE_PYTHON=$Python"
powershell -NoProfile -ExecutionPolicy Bypass -File "$SwPs1" %*
exit /b %ERRORLEVEL%
"@

$mcpCmd = @"
@echo off
setlocal
if not defined SW_FORGE_HOME set "SW_FORGE_HOME=$ForgeHome"
if not defined SW_FORGE_WORK set "SW_FORGE_WORK=$WorkDir"
if not defined SW_FORGE_PYTHON set "SW_FORGE_PYTHON=$Python"
"$Python" "$McpScript" %*
exit /b %ERRORLEVEL%
"@

Write-Host '== sw-forge 安装 =='
Write-Host ("仓库     : {0}" -f $Repo)
Write-Host ("配置     : {0}" -f $ConfigPath)
Write-Host ("home     : {0}" -f $ForgeHome)
Write-Host ("work     : {0}" -f $WorkDir)
Write-Host ("Python   : {0}" -f $Python)
Write-Host ("启动器   : {0}\sw.cmd, sw-forge-mcp.cmd" -f $BinDir)
if ($cfg.Contains('sw_exe') -and $cfg['sw_exe']) { Write-Host ("SW_EXE   : {0}" -f $cfg['sw_exe']) }
if ($cfg.Contains('bridge_port')) { Write-Host ("桥端口   : {0}" -f $cfg['bridge_port']) }

if ($DryRun) {
    Write-Host 'DryRun：未写盘、未启动。'
    Write-Host 'config.json 将写入：'
    Write-Host (($cfg | ConvertTo-Json -Depth 5))
    return
}

foreach ($d in @((Split-Path -Parent $ConfigPath), $BinDir, $WorkDir, (Join-Path $WorkDir 'logs'), (Join-Path $WorkDir 'out'), (Join-Path $WorkDir 'shots'), (Join-Path $WorkDir 'tests'))) {
    if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
}
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText($ConfigPath, ($cfg | ConvertTo-Json -Depth 5), $utf8NoBom)
Write-Host "已写配置：$ConfigPath"

$swCmdPath = Join-Path $BinDir 'sw.cmd'
$mcpCmdPath = Join-Path $BinDir 'sw-forge-mcp.cmd'
[IO.File]::WriteAllText($swCmdPath, ($swCmd -replace "`r?`n", "`r`n") + "`r`n", $utf8NoBom)
[IO.File]::WriteAllText($mcpCmdPath, ($mcpCmd -replace "`r?`n", "`r`n") + "`r`n", $utf8NoBom)
Write-Host "已生成启动器：$swCmdPath、$mcpCmdPath"

# ---------------------------------------------------------------- 4. 依赖与可选用户环境变量
try {
    $dep = & $Python -c "import win32com.client, sys; print('ok')" 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Host "警告：$Python 缺 pywin32（import win32com 失败），请先运行：$Python -m pip install pywin32" -ForegroundColor Yellow
    }
} catch {
    Write-Host "警告：无法用 $Python 检查 pywin32：$($_.Exception.Message)" -ForegroundColor Yellow
}

if ($SetEnv) {
    [Environment]::SetEnvironmentVariable('SW_FORGE_HOME', $ForgeHome, 'User')
    [Environment]::SetEnvironmentVariable('SW_FORGE_WORK', $WorkDir, 'User')
    [Environment]::SetEnvironmentVariable('SW_FORGE_PYTHON', $Python, 'User')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $parts = @()
    if ($userPath) { $parts = $userPath -split ';' | Where-Object { $_ } }
    if ($parts -notcontains $BinDir) {
        [Environment]::SetEnvironmentVariable('Path', (($parts + $BinDir) -join ';'), 'User')
        Write-Host "已把 $BinDir 追加到用户 PATH（新开终端生效）"
    }
    Write-Host '已写用户环境变量 SW_FORGE_HOME / SW_FORGE_WORK / SW_FORGE_PYTHON（新开终端生效）'
}

# ---------------------------------------------------------------- 5. SKILL.md
if (-not $NoSkill) {
    $installSkill = Join-Path $PSScriptRoot 'install-skill.ps1'
    if (Test-Path -LiteralPath $installSkill) {
        & $installSkill -Target $SkillTarget
    } else {
        Write-Host "跳过技能同步：找不到 $installSkill" -ForegroundColor Yellow
    }
}

# ---------------------------------------------------------------- 6. 桥自检
if (-not $NoStart) {
    if (-not (Test-Path -LiteralPath $SwPs1)) {
        Write-Host "跳过桥自检：找不到 $SwPs1" -ForegroundColor Yellow
    } else {
        & $SwPs1 -Up
        $port = 0
        $portFile = Join-Path $Repo 'tools\sw-forge-bridge\.bridge-port'
        for ($i = 0; $i -lt 20; $i++) {
            if (Test-Path -LiteralPath $portFile) {
                $raw = (Get-Content -LiteralPath $portFile -Raw).Trim()
                if ($raw -match '^\d{2,5}$') { $port = [int]$raw; break }
            }
            Start-Sleep -Milliseconds 500
        }
        if (-not $port -and $cfg.Contains('bridge_port')) { $port = [int]$cfg['bridge_port'] }
        if (-not $port) { $port = 47901 }
        $health = $null
        for ($i = 0; $i -lt 20; $i++) {
            try {
                $h = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 3
                if ($h.ok) { $health = $h.data; break }
            } catch { }
            Start-Sleep -Milliseconds 500
        }
        if ($health) {
            Write-Host ("自检通过：port={0} child={1} ready={2} opCount={3} workDir={4}" -f `
                $health.port, $health.child, $health.ready, $health.opCount, $health.paths.workDir) -ForegroundColor Green
        } else {
            Write-Host "警告：桥自检未通过（端口 $port），看看 $WorkDir\logs\sw-bridge-stderr.log，或跑 sw health" -ForegroundColor Yellow
            exit 1
        }
    }
}

Write-Host '完成。'