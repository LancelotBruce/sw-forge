# 把 SolidWorks 2024 的 COM API 面全量导出，做成可查的地基。
#
# 输出两份：
#   docs\api-index.json       全部接口 + 全部方法签名（机读，一次导出长期用）
#   docs\SW2024-API-MAP.md    核心接口的几何类方法清单（人读，写工具时翻）
#
# 重跑：powershell -ExecutionPolicy Bypass -File dump-sw-api.ps1
# 说明：只读反射，不连 SolidWorks，不需要 SW 在运行。

param(
  [string]$RedistDir = '',
  [string]$OutDir    = (Join-Path $PSScriptRoot '..\docs')
)

$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)

# SolidWorks 安装目录不猜死：SW_REDIST_DIR > SW_EXE 同级的 api\redist > 各盘符常见位置
if (-not $RedistDir) {
  if ($env:SW_REDIST_DIR) {
    $RedistDir = $env:SW_REDIST_DIR
  } elseif ($env:SW_EXE) {
    $RedistDir = Join-Path (Split-Path -Path $env:SW_EXE -Parent) 'api\redist'
  } else {
    $probe = @()
    $probe += 'C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\api\redist'
    foreach ($d in [System.IO.DriveInfo]::GetDrives()) {
      if ($d.DriveType -eq 'Fixed') {
        $probe += (Join-Path $d.Name 'solidworks2024\SOLIDWORKS\api\redist')
        $probe += (Join-Path $d.Name 'SOLIDWORKS Corp\SOLIDWORKS\api\redist')
        $probe += (Join-Path $d.Name 'Program Files\SOLIDWORKS Corp\SOLIDWORKS\api\redist')
      }
    }
    $RedistDir = $probe | Where-Object { Test-Path -LiteralPath (Join-Path $_ 'SolidWorks.Interop.sldworks.dll') } | Select-Object -First 1
    if (-not $RedistDir) {
      throw '找不到 SolidWorks Interop 程序集：用 -RedistDir 指定，或设 SW_REDIST_DIR / SW_EXE'
    }
  }
}
if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Path $OutDir -Force | Out-Null }

Write-Host "加载 interop 程序集..."
foreach ($dll in @('SolidWorks.Interop.sldworks.dll', 'SolidWorks.Interop.swconst.dll')) {
  $p = Join-Path $RedistDir $dll
  if (-not (Test-Path $p)) { throw "找不到 $p" }
  [void][System.Reflection.Assembly]::LoadFrom($p)
}

$asm = [AppDomain]::CurrentDomain.GetAssemblies() |
       Where-Object { $_.GetName().Name -eq 'SolidWorks.Interop.sldworks' } |
       Select-Object -First 1
if (-not $asm) { throw '程序集没加载上' }

$BF = [System.Reflection.BindingFlags]
$flags = $BF::Public -bor $BF::Instance -bor $BF::DeclaredOnly
$types = $asm.GetTypes()
$ifaces = @($types | Where-Object { $_.IsInterface })

Write-Host ("接口 {0} 个，类型 {1} 个" -f $ifaces.Count, $types.Count)

# ---------------------------------------------------------------- 全量 JSON
Write-Host '导出 api-index.json ...'
$index = New-Object System.Collections.Generic.List[object]

foreach ($i in $ifaces) {
  $methods = New-Object System.Collections.Generic.List[object]
  $ms = @($i.GetMethods($flags) | Sort-Object Name)
  foreach ($m in $ms) {
    $ps = @()
    foreach ($p in $m.GetParameters()) {
      $ps += ('{0} {1}' -f $p.ParameterType.Name, $p.Name)
    }
    $methods.Add([ordered]@{
      name    = $m.Name
      returns = $m.ReturnType.Name
      params  = $ps
    })
  }
  $index.Add([ordered]@{
    interface = $i.Name
    methods   = $methods
    count     = $methods.Count
  })
}

$jsonPath = Join-Path $OutDir 'api-index.json'
$json = $index | ConvertTo-Json -Depth 8 -Compress
[System.IO.File]::WriteAllText($jsonPath, $json, $utf8)
$kb = [math]::Round((Get-Item $jsonPath).Length / 1KB)
Write-Host ("  {0}  KB，{1} 个接口，{2} 个方法" -f $kb, $index.Count, ($index | Measure-Object count -Sum).Sum)

# ---------------------------------------------------------------- 人读 MAP
Write-Host '生成 SW2024-API-MAP.md ...'

# 分级：一级是建模绕不开的，二级是装配/工程图，其余只进 JSON
$tier1 = @('IFeatureManager','IModelDoc2','IModelDocExtension','ISketchManager','ISketch',
           'IPartDoc','IBody2','IFeature','IMassProperty','IMassProperty2','ISelectionManager',
           'IComponent2','IAssemblyDoc','IView','IDrawingDoc')

# 只挑"造东西"的动词；Get/Set/Add 之类留 JSON 里查
$geomVerbs = @('Insert','Feature','Create','InsertRevolve','InsertSweep','InsertProtrusion',
               'InsertFill','InsertSew','InsertRuled','InsertFlatten','InsertMid','InsertMold',
               'InsertCut','PreTrim','PostTrim','Thicken','SetFreeform')

$sb = New-Object System.Text.StringBuilder
function W($s) { [void]$sb.AppendLine($s) }

W '# SolidWorks 2024 API 全貌'
W ''
W ('导出时间：' + (Get-Date -Format 'yyyy-MM-dd HH:mm') + '　来源：`SolidWorks api\redist`（本机安装目录）')
W ''
W ('接口 **{0}** 个，方法 **{1}** 个。全量签名在 `api-index.json`，本文只列建模用得上的。' -f $ifaces.Count, (($index | Measure-Object count -Sum).Sum))
W ''
W '## 接口命名规律'
W ''
W '写代码选接口之前先认这几条，能省一半翻文档的时间：'
W ''
W '1. **`IFoo` / `IFoo2` / `IFoo3` 是同一个东西的几代**，号越大越新，参数可能变。老的同名接口为了兼容一直留着，新代码用最高号。'
W '2. **`I*FeatureData` 是"参数口袋"**，不是特征本身。流程是 `feature.GetDefinition() → 改 data → data.ModifyDefinition(feat, doc, null)`。曲面因为参数多，全是这个套路。'
W '3. **`D*Events_Event` 是回调容器**，不是方法类，槽位用 `+=` 挂。'
W '4. **`I*` 是双接口的老半边**，Excel 式的 COM 双接口设计；新版 SW 文档只写 `IFoo2`。'
W ''

$byBase = @{}
foreach ($i in $ifaces) {
  $b = $i.Name
  if ($b -match '^(I[A-Za-z]+?)\d+$') { $b = $Matches[1] }
  if (-not $byBase.ContainsKey($b)) { $byBase[$b] = New-Object System.Collections.Generic.List[string] }
  $byBase[$b].Add($i.Name)
}
$multi = @($byBase.GetEnumerator() | Where-Object { $_.Value.Count -ge 2 } | Sort-Object { $_.Value.Count } -Descending)

W ('有多个世代的接口：**{0}** 组。下面列前 25 组。' -f $multi.Count)
W ''
W '| 基名 | 世代 | 该用哪个 |'
W '| --- | --- | --- |'
foreach ($e in ($multi | Select-Object -First 25)) {
  $gens = @($e.Value | Sort-Object)
  $max = $gens | Sort-Object { if ($_ -match '(\d+)$') { [int]$Matches[1] } else { 1 } } -Descending | Select-Object -First 1
  W ('| `{0}` | {1} | `{2}` |' -f $e.Key, ($gens -join ' · '), $max)
}
W ''

$fdCount = @($ifaces | Where-Object { $_.Name -match 'FeatureData' }).Count
$evCount = @($ifaces | Where-Object { $_.Name -match 'Events' }).Count
W ('其中 `FeatureData` 类接口 **{0}** 个，`Events` 类 **{1}** 个。曲面工具要打交道的多半是前者。' -f $fdCount, $evCount)
W ''

W '## 能力分域索引'
W ''
W '| 想做的事 | 主接口 | 备注 |'
W '| --- | --- | --- |'
W '| 建草图 | `ISketchManager` `ISketch` `ISketchSegment` | 43 个 Insert* 直接画线/圆/样条 |'
W '| 实体特征 | `IFeatureManager` | 拉伸/旋转/扫描/放样/圆角/倒角/抽壳/阵列 |'
W '| 曲面 | `IFeatureManager` `IBody2` `ISurface` | 见下方专节 |'
W '| 选面选边 | `IModelDocExtension` `ISelectionManager` | SelectByID2 是主入口 |'
W '| 改尺寸 | `IDimension` `IModelDoc2.Parameter` | Parameter 按名字取，最稳 |'
W '| 读模型 | `IPartDoc` `IBody2` `IMassProperty2` `IFace2` | 质量属性/包围盒/面列表 |'
W '| 装配 | `IAssemblyDoc` `IComponent2` `IMate2` | 插入零件、配合、干涉 |'
W '| 工程图 | `IDrawingDoc` `IView` `IDisplayDimension` | 98 个 Insert* 覆盖标注 |'
W '| 导出 | `IModelDocExtension.SaveAs` | 一步换格式，含 STEP/STL/PDF |'
W '| 事件 | `DAssemblyDocEvents_Event` `DPartDocEvents_Event` | 不是方法类，是回调 |'
W ''
W '## interop 程序集清单'
W ''
W '| DLL | KB | 用途 |'
W '| --- | --- | --- |'
$purpose = @{
  'SolidWorks.Interop.sldworks.dll' = '主接口（建模、装配、工程图）'
  'SolidWorks.Interop.swconst.dll' = '全部枚举常量'
  'SolidWorks.Interop.swdocumentmgr.dll' = '不启动 SW 直接读文件属性'
  'SolidWorks.Interop.swcommands.dll' = '菜单命令 ID'
  'SolidWorks.Interop.swpublished.dll' = '写插件用'
  'SolidWorks.Interop.cosworks.dll' = '仿真'
  'SolidWorks.Interop.swmotionstudy.dll' = '运动算例'
  'SolidWorks.Interop.swdimxpert.dll' = 'DimXpert 公差'
  'SolidWorks.Interop.sldcostingapi.dll' = '成本估算'
  'SolidWorks.Interop.sustainability.dll' = '可持续性'
  'SolidWorks.Interop.swbrowser.dll' = '浏览器控件'
  'SolidWorks.Interop.sw3dprinter.dll' = '3D 打印'
  'SolidWorks.Interop.SWRoutingLib.dll' = '管路'
  'SolidWorks.Interop.fworks.dll' = 'Flow Simulation'
  'SolidWorks.Interop.dsgnchk.dll' = '设计检查'
  'SolidWorks.Interop.gtswutilities.dll' = '工具函数'
  'SolidWorks.Interop.sldtoolboxconfigureaddin.dll' = 'Toolbox 配置'
}
foreach ($d in (Get-ChildItem $RedistDir -Filter 'SolidWorks.Interop.*.dll' | Sort-Object Name)) {
  $why = $purpose[$d.Name]
  if (-not $why) { $why = '' }
  W ('| `{0}` | {1} | {2} |' -f $d.Name, [math]::Round($d.Length/1KB), $why)
}
W ''

W '## 方法最多的接口'
W ''
W '| 接口 | 方法数 |'
W '| --- | --- |'
foreach ($row in ($index | Sort-Object count -Descending | Select-Object -First 20)) {
  W ('| `{0}` | {1} |' -f $row.interface, $row.count)
}
W ''

# 展开成扁平表，供跨接口检索
$flat = New-Object System.Collections.Generic.List[object]
foreach ($row in $index) {
  foreach ($m in $row.methods) {
    $flat.Add([pscustomobject]@{ iface = $row.interface; name = $m.name; params = $m.params; returns = $m.returns })
  }
}

W '## 曲面 / 高级造型专用'
W ''
$surfKeys = 'Surface|Sew|Thicken|Ruled|Flatten|Untrim|Trim|Loft|Sweep|Blend|Freeform|Boundary|Knitted|MidSurface'
$surf = @($flat | Where-Object { $_.name -match $surfKeys })
W ('全库命中 **{0}** 个方法，分布在 **{1}** 个接口。这是 SW 曲面能力的真实边界——0.2.0 的曲面工具就从这里挑。' -f $surf.Count, (@($surf | Select-Object -ExpandProperty iface -Unique).Count))
W ''
foreach ($grp in ($surf | Group-Object iface | Sort-Object Count -Descending)) {
  W ('### `{0}`　（{1} 个）' -f $grp.Name, $grp.Count)
  W ''
  foreach ($h in ($grp.Group | Sort-Object name)) {
    $sig = if ($h.params.Count -gt 0) { '(' + ($h.params -join ', ') + ')' } else { '()' }
    W ('- `{0}{1}` → {2}' -f $h.name, $sig, $h.returns)
  }
  W ''
}

W '## 建模核心接口的几何方法'
W ''
W '只列动词以 Insert / Feature / Create / Thicken 开头的——这些才是"能造出东西"的口子。其余（Get*/Set*/Add*）在 `api-index.json` 里搜。'
W ''

foreach ($name in $tier1) {
  $row = $index | Where-Object { $_.interface -eq $name }
  if (-not $row) { continue }
  $hits = @($row.methods | Where-Object {
    $n = $_.name
    $keep = $false
    foreach ($v in $geomVerbs) { if ($n.StartsWith($v)) { $keep = $true; break } }
    $keep
  })
  if ($hits.Count -eq 0) { continue }

  W ('### `{0}`　（共 {1} 个方法，其中几何类 {2} 个）' -f $name, $row.count, $hits.Count)
  W ''
  foreach ($h in ($hits | Sort-Object name)) {
    $sig = if ($h.params.Count -gt 0) { '(' + ($h.params -join ', ') + ')' } else { '()' }
    W ('- `{0}{1}` → {2}' -f $h.name, $sig, $h.returns)
  }
  W ''
}

$mdPath = Join-Path $OutDir 'SW2024-API-MAP.md'
[System.IO.File]::WriteAllText($mdPath, $sb.ToString(), $utf8)
Write-Host ("  {0}  KB" -f [math]::Round((Get-Item $mdPath).Length / 1KB))
Write-Host '完成。'