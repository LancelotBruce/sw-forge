# 从本仓指定 tag 的检出目录构建发行包。
#
#   pwsh -NoProfile -File scripts\build-release.ps1 -SourceRepo . -Tag v0.2.3 -OutDir dist
#
# SourceRepo 是 sw-forge 仓库根（下面有 sw-forge/ 目录和 LICENSE），也可以指向临时检出的 tag 目录。
# 产物：完整 zip、稳定别名 zip、脱敏纯工具包 lite zip（不含 ForgeDock）、八个 npm tgz、SHA256SUMS.txt。
param(
    [Parameter(Mandatory = $true)]
    [string]$SourceRepo,
    [Parameter(Mandatory = $true)]
    [string]$Tag,
    [string]$OutDir = 'dist'
)

$ErrorActionPreference = 'Stop'

if ($Tag -notmatch '^v\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?$') {
    throw "Tag 格式应为 v0.2.3 或 v0.2.6-beta.1，实际：$Tag"
}
$version = $Tag.TrimStart('v')
$isPrerelease = $Tag.Contains('-')
$source = [IO.Path]::GetFullPath($SourceRepo)
$swForge = Join-Path $source 'sw-forge'
if (-not (Test-Path -LiteralPath (Join-Path $swForge 'packages\core\py\forge_server.py'))) {
    throw "不是上游 sw-forge 仓库：$source"
}
$coreManifest = Join-Path $swForge 'packages\core\package.json'
$corePkg = Get-Content -LiteralPath $coreManifest -Raw -Encoding UTF8 | ConvertFrom-Json
if ([string]$corePkg.version -ne $version) {
    throw "版本不一致：tag $Tag，core package.json 为 $($corePkg.version)"
}

foreach ($tool in @('node', 'npm', 'python')) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "缺少命令：$tool"
    }
}

$out = [IO.Path]::GetFullPath($OutDir)
if (Test-Path -LiteralPath $out) { Remove-Item -LiteralPath $out -Recurse -Force }
New-Item -ItemType Directory -Force -Path $out | Out-Null

$stage = Join-Path $out '_stage'
$bundleRoot = Join-Path $stage 'sw-forge'
New-Item -ItemType Directory -Force -Path $stage | Out-Null
Copy-Item -LiteralPath $swForge -Destination $bundleRoot -Recurse -Force

$license = Join-Path $source 'LICENSE'
if (Test-Path -LiteralPath $license) {
    Copy-Item -LiteralPath $license -Destination (Join-Path $bundleRoot 'LICENSE') -Force
}

Get-ChildItem -LiteralPath $bundleRoot -Recurse -Force -Directory |
    Where-Object { $_.Name -in @('node_modules', '__pycache__', '.git') } |
    Sort-Object { $_.FullName.Length } -Descending |
    ForEach-Object { if (Test-Path -LiteralPath $_.FullName) { Remove-Item -LiteralPath $_.FullName -Recurse -Force } }
Get-ChildItem -LiteralPath $bundleRoot -Recurse -Force -File -Include *.pyc, *.pyo |
    Remove-Item -Force -ErrorAction SilentlyContinue

# 把 workspace:* 协议改写为具体版本号，让打包出的 npm 包和本地目录安装都能直接使用。
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$featurePackages = @('feature', 'surface', 'mesh', 'param', 'drawing', 'sheetmetal', 'analysis')
$allPackages = @('core') + $featurePackages
foreach ($pkg in $featurePackages) {
    $manifestPath = Join-Path $bundleRoot "packages\$pkg\package.json"
    if (Test-Path -LiteralPath $manifestPath) {
        $raw = [IO.File]::ReadAllText($manifestPath, [Text.Encoding]::UTF8)
        $updated = [regex]::Replace($raw, '"sw-forge"\s*:\s*"workspace:\*"', '"sw-forge": "' + $version + '"')
        if ($updated -ne $raw) {
            [IO.File]::WriteAllText($manifestPath, $updated, $utf8NoBom)
        }
    }
}

$commit = ''
if (Test-Path -LiteralPath (Join-Path $source '.git')) {
    try {
        $gitCmd = Get-Command git -ErrorAction SilentlyContinue
        if ($gitCmd) {
            $commit = (& $gitCmd.Source -C $source rev-parse HEAD 2>$null | Select-Object -First 1)
            $commit = ([string]$commit).Trim()
        }
    } catch { $commit = '' }
}

$meta = [ordered]@{
    name = 'sw-forge'
    version = $version
    tag = $Tag
    prerelease = $isPrerelease
    upstream = 'https://github.com/LancelotBruce/sw-forge'
    commit = $commit
    built_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
}
$meta | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $bundleRoot 'RELEASE.json') -Encoding UTF8

$zipPath = Join-Path $out "sw-forge-$Tag.zip"
Compress-Archive -LiteralPath $bundleRoot -DestinationPath $zipPath -Force
if (-not $isPrerelease) {
    Copy-Item -LiteralPath $zipPath -Destination (Join-Path $out 'sw-forge-bundle.zip') -Force
}

foreach ($pkg in $allPackages) {
    $pkgDir = Join-Path $bundleRoot "packages\$pkg"
    Push-Location -LiteralPath $pkgDir
    try {
        & npm pack --pack-destination $out
        if ($LASTEXITCODE -ne 0) { throw "npm pack 失败：$pkg" }
    } finally {
        Pop-Location
    }
}

Remove-Item -LiteralPath $stage -Recurse -Force

# 脱敏纯工具包（不含 ForgeDock）：复用公开技能包构建器的精确改写与禁用词扫描。
$liteZip = Join-Path $out "sw-forge-lite-$Tag.zip"
$publicBuilder = Join-Path $swForge 'scripts\build-public-skill.py'
& python $publicBuilder -o $liteZip
if ($LASTEXITCODE -ne 0) { throw "脱敏纯工具包构建失败" }
$liteStage = Join-Path $out "sw-forge-lite-$Tag"
if (Test-Path -LiteralPath $liteStage) { Remove-Item -LiteralPath $liteStage -Recurse -Force }

$files = Get-ChildItem -LiteralPath $out -File |
    Where-Object { $_.Name -ne 'SHA256SUMS.txt' } |
    Sort-Object Name
$sums = foreach ($f in $files) {
    $hash = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash.ToLower()
    "$hash  $($f.Name)"
}
$sums | Set-Content -LiteralPath (Join-Path $out 'SHA256SUMS.txt') -Encoding ASCII
Write-Host "已构建 $($files.Count) 个发行文件：$out"