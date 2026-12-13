# SW2024 API 全量导出：把 16,319 个方法变成可查的地基

日期：2026-12-06　环境：`client:582478:955901067662283`（本地 Windows）

## 为什么先做这个

用户的原话是"补充 SW2024 开放的所有端口，虽然工具没写进去，但可以先打地基"。
判断是对的：写工具时最耗时的不是调 COM，是**猜参数**——`FeatureBossThicken` 到底几个参数、
`InsertSweepSurface` 到第几代了、`IBody` 和 `IBody2` 该用哪个。这些答案都在 DLL 里，
一次反射导出，后面所有工具都省了这一步。

## 怎么做的

`redist` 下的 interop 程序集是纯托管 DLL，**不启动 SolidWorks 就能反射**。
这一条很关键：以前探测 COM 要 SW 在跑，SW 一关就报 `-2147221021`，进度全卡住。反射不需要。

```powershell
[void][System.Reflection.Assembly]::LoadFrom("$dir\SolidWorks.Interop.sldworks.dll")
[void][System.Reflection.Assembly]::LoadFrom("$dir\SolidWorks.Interop.swconst.dll")
$asm = [AppDomain]::CurrentDomain.GetAssemblies() |
       Where-Object { $_.GetName().Name -eq 'SolidWorks.Interop.sldworks' }
```

## 结果

| 指标 | 数值 |
| --- | --- |
| 类型 | 1,835 |
| 接口 | 1,012 |
| 接口方法 | 16,319 |
| 多世代接口组 | 27 |
| `FeatureData` 接口 | 342 |
| `Events` 接口 | 18 |
| 曲面相关方法 | 473（散在 65 个接口） |

方法最多的：`IModelDoc2` 797、`IModelDoc` 710、`IView` 483、`ISldWorks` 361、
`IModelDocExtension` 354、`IFeatureManager` 305、`IDrawingDoc` 279、`IBody2` 227。

产物：`sw-forge\docs\api-index.json`（1.4 MB）+ `SW2024-API-MAP.md`（142 KB），
生成脚本 `sw-forge\scripts\dump-sw-api.ps1`。

## 六条坑

1. **中文 ps1 必须用 pwsh 7 跑。**
   文件是 UTF-8 无 BOM，`powershell.exe`（5.1）按 GBK 解码，中文字符串的引号被吃掉，
   报一堆 `Unexpected token`、`Missing closing '}'`，看着像语法错，其实是编码错。

2. **`[System.Reflection.BindingFlags]'Public,Instance,DeclaredOnly'` 不成立。**
   枚举不能从逗号字符串转换，必须 `[BindingFlags]::Public -bor [BindingFlags]::Instance -bor [BindingFlags]::DeclaredOnly`。
   （`[Parameter]` 那种 attribute 才吃字符串。）

3. **`GetMethods()` 默认带继承方法。**
   不加 `DeclaredOnly` 会把 `ToString`/`GetHashCode`/`Equals`/`GetType` 混进来，每个接口多 4 条，
   1012 个接口就虚增 4000 多。数量会不对。

4. **`ConvertTo-Json` 默认深度 2。**
   方法里嵌 `params` 数组，深度不够会被压成 `System.Object[]` 字符串，JSON 直接废。要 `-Depth 8`。

5. **PS 里定义 `function W($s)` 之后，调用写 `W '...'`，不能写 `$W '...'`。**
   `$W` 是把变量当命令用，解析器直接报 `Unexpected token`。这条坑了一次整篇脚本。

6. **别只导 JSON 就完事。**
   1.4 MB 的 JSON 机器好查、人不好读。必须再生成一份人读版，
   而且人读版要带**结论**（多代接口用哪个、哪 65 个接口管曲面），不能只是把 JSON 排版一遍。

## 一个认知修正

接口数 1012 里有大量重复：`IBody`/`IBody2`、`IFace`/`IFace2`、`IMate`/`IMate2`……
这是 COM 双接口的兼容遗产，不是两个不同的东西。真正要写代码时用的接口远少于 1012，
核心就十来个（见 `SW2024-API-MAP.md` 的能力分域索引）。**"所有端口"不等于"所有都要用"。**

## 下一步

- 从 473 个曲面方法里挑 0.2.0 的 6 个（`InsertRevolvedRefSurface`、`InsertSweepSurface3`、
  `InsertProtrusionBlend2`、`InsertFillSurface2`、`FeatureBossThicken`、`InsertSewRefSurface`）。
- `inspect` 的 `geometry_snapshot` 可以补 `IFace2.GetSurface()` 返回的曲面类型分布，
  现在只能拿到体积和包围盒。