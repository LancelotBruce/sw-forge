# SolidWorks 2024 API 全貌

导出时间：2026-12-06 08:23　来源：`D:\solidworks2024\SOLIDWORKS\api\redist`

接口 **1012** 个，方法 **16319** 个。全量签名在 `api-index.json`，本文只列建模用得上的。

## ⚠ 本机实测偏差（人工维护；重新导出时请原样保留）

导出的签名来自 type library，**不代表本机能调通**。以下每条都在 `SW2024 SP0.1` 上实测过：

| 接口（本文章节行号） | 导出签名说 | 本机实测 | 该怎么办 |
|---|---|---|---|
| `InsertProtrusionSwept4`（第 800 行，20 参） | 有 `CircularProfile` / `CircularProfileDiameter` | **只接受 11 参**（到 `ThinType` 为止，与第 1064 行的 Void 版一致），12–20 参一律 `无效的参数数目` | 没有圆轮廓通道：Ø 圆截面扫描 = `plane_on_curve` + 圆草图 + `sweep()` |
| `InsertMirrorFeature2`（第 829 行） | 5 参，返回 Feature | 接口在，但**任意 mark 组合都返回 `None`**（特征 mark 1/2/4 × 基准面 mark 0/1/2/4 全试；选择集已核对：2 项、mark=1/2、类型 22 与 4） | 实体对称改用"镜像曲线再扫一次"或 `sketch_mirror`；不要在原地反复试 mark |
| `CreateEllipse` / `CreateEllipse2` / `CreateEllipseVB` / `CreateEllipticalArc2` | 存在 | 动态绑定报"不存在/类型不匹配" | 用 96 点闭合样条代椭圆 |
| `CreateSpline` | 返回草图样条 | **自交曲线静默返回 `None`**（不抛不报） | 建之前先做自交 + 最小曲率半径自检（半径 > 管半径） |
| `FeatureFillet3` | 任意半径 | 半径 **必须 < 管半径**（Ø6.5 上 3.25 / 3.2 被拒，3.0 成功） | 端面封头取 `R = 管半径 - 0.25` 以上退让 |
| `Extension.SetMaterialPropertyName` / `MaterialPropertyValues` | 设置外观 | 前者不存在；后者 PROPERTYPUT 报"Python 实例无法转换为 COM 对象" | 外观目前只能在 GUI 手拖 |
| `IFeature.Visible=False` / `IModelDoc2.BlankRefGeom()` | 隐藏参考几何 | 调用"成功"但基准面照样显示（`SetUserPreferenceIntegerValue(203…,0)` 读回也不变） | 出图时接受辅助基准面在图里，或在 GUI 里关 |

## 接口命名规律

写代码选接口之前先认这几条，能省一半翻文档的时间：

1. **`IFoo` / `IFoo2` / `IFoo3` 是同一个东西的几代**，号越大越新，参数可能变。老的同名接口为了兼容一直留着，新代码用最高号。
2. **`I*FeatureData` 是"参数口袋"**，不是特征本身。流程是 `feature.GetDefinition() → 改 data → data.ModifyDefinition(feat, doc, null)`。曲面因为参数多，全是这个套路。
3. **`D*Events_Event` 是回调容器**，不是方法类，槽位用 `+=` 挂。
4. **`I*` 是双接口的老半边**，Excel 式的 COM 双接口设计；新版 SW 文档只写 `IFoo2`。

有多个世代的接口：**27** 组。下面列前 25 组。

| 基名 | 世代 | 该用哪个 |
| --- | --- | --- |
| `IMidSurface` | IMidSurface · IMidSurface2 · IMidSurface3 | `IMidSurface3` |
| `ILoop` | ILoop · ILoop2 | `ILoop2` |
| `IChamferFeatureData` | IChamferFeatureData · IChamferFeatureData2 | `IChamferFeatureData2` |
| `IDraftFeatureData` | IDraftFeatureData · IDraftFeatureData2 | `IDraftFeatureData2` |
| `IVariableFilletFeatureData` | IVariableFilletFeatureData · IVariableFilletFeatureData2 | `IVariableFilletFeatureData2` |
| `IFace` | IFace · IFace2 | `IFace2` |
| `IModelDoc` | IModelDoc · IModelDoc2 | `IModelDoc2` |
| `IWizardHoleFeatureData` | IWizardHoleFeatureData · IWizardHoleFeatureData2 | `IWizardHoleFeatureData2` |
| `IExtrudeFeatureData` | IExtrudeFeatureData · IExtrudeFeatureData2 | `IExtrudeFeatureData2` |
| `IBody` | IBody · IBody2 | `IBody2` |
| `IMassProperty` | IMassProperty · IMassProperty2 | `IMassProperty2` |
| `IEnumLoops` | IEnumLoops · IEnumLoops2 | `IEnumLoops2` |
| `IRibFeatureData` | IRibFeatureData · IRibFeatureData2 | `IRibFeatureData2` |
| `IEnumComponents` | IEnumComponents · IEnumComponents2 | `IEnumComponents2` |
| `IHoleSeriesFeatureData` | IHoleSeriesFeatureData · IHoleSeriesFeatureData2 | `IHoleSeriesFeatureData2` |
| `IMate` | IMate · IMate2 | `IMate2` |
| `IRevolveFeatureData` | IRevolveFeatureData · IRevolveFeatureData2 | `IRevolveFeatureData2` |
| `IPropertyManagerPage` | IPropertyManagerPage · IPropertyManagerPage2 | `IPropertyManagerPage2` |
| `IComponent` | IComponent · IComponent2 | `IComponent2` |
| `ISMNormalCutFeatureData` | ISMNormalCutFeatureData · ISMNormalCutFeatureData2 | `ISMNormalCutFeatureData2` |
| `IEnumFaces` | IEnumFaces · IEnumFaces2 | `IEnumFaces2` |
| `ISimpleHoleFeatureData` | ISimpleHoleFeatureData · ISimpleHoleFeatureData2 | `ISimpleHoleFeatureData2` |
| `IEnumDocuments` | IEnumDocuments · IEnumDocuments2 | `IEnumDocuments2` |
| `IEnumBodies` | IEnumBodies · IEnumBodies2 | `IEnumBodies2` |
| `ISimpleFilletFeatureData` | ISimpleFilletFeatureData · ISimpleFilletFeatureData2 | `ISimpleFilletFeatureData2` |

其中 `FeatureData` 类接口 **342** 个，`Events` 类 **18** 个。曲面工具要打交道的多半是前者。

## 能力分域索引

| 想做的事 | 主接口 | 备注 |
| --- | --- | --- |
| 建草图 | `ISketchManager` `ISketch` `ISketchSegment` | 43 个 Insert* 直接画线/圆/样条 |
| 实体特征 | `IFeatureManager` | 拉伸/旋转/扫描/放样/圆角/倒角/抽壳/阵列 |
| 曲面 | `IFeatureManager` `IBody2` `ISurface` | 见下方专节 |
| 选面选边 | `IModelDocExtension` `ISelectionManager` | SelectByID2 是主入口 |
| 改尺寸 | `IDimension` `IModelDoc2.Parameter` | Parameter 按名字取，最稳 |
| 读模型 | `IPartDoc` `IBody2` `IMassProperty2` `IFace2` | 质量属性/包围盒/面列表 |
| 装配 | `IAssemblyDoc` `IComponent2` `IMate2` | 插入零件、配合、干涉 |
| 工程图 | `IDrawingDoc` `IView` `IDisplayDimension` | 98 个 Insert* 覆盖标注 |
| 导出 | `IModelDocExtension.SaveAs` | 一步换格式，含 STEP/STL/PDF |
| 事件 | `DAssemblyDocEvents_Event` `DPartDocEvents_Event` | 不是方法类，是回调 |

## interop 程序集清单

| DLL | KB | 用途 |
| --- | --- | --- |
| `SolidWorks.Interop.cosworks.dll` | 502 | 仿真 |
| `SolidWorks.Interop.dsgnchk.dll` | 20 | 设计检查 |
| `SolidWorks.Interop.fworks.dll` | 17 | Flow Simulation |
| `SolidWorks.Interop.gtswutilities.dll` | 47 | 工具函数 |
| `SolidWorks.Interop.sldcostingapi.dll` | 57 | 成本估算 |
| `SolidWorks.Interop.sldtoolboxconfigureaddin.dll` | 15 | Toolbox 配置 |
| `SolidWorks.Interop.sldworks.dll` | 2690 | 主接口（建模、装配、工程图） |
| `SolidWorks.Interop.sustainability.dll` | 30 | 可持续性 |
| `SolidWorks.Interop.sw3dprinter.dll` | 20 | 3D 打印 |
| `SolidWorks.Interop.swbrowser.dll` | 28 | 浏览器控件 |
| `SolidWorks.Interop.swcommands.dll` | 185 | 菜单命令 ID |
| `SolidWorks.Interop.swconst.dll` | 452 | 全部枚举常量 |
| `SolidWorks.Interop.swdimxpert.dll` | 69 | DimXpert 公差 |
| `SolidWorks.Interop.swdocumentmgr.dll` | 353 | 不启动 SW 直接读文件属性 |
| `SolidWorks.Interop.swmotionstudy.dll` | 43 | 运动算例 |
| `SolidWorks.Interop.swpublished.dll` | 46 | 写插件用 |
| `SolidWorks.Interop.SWRoutingLib.dll` | 42 | 管路 |

## 方法最多的接口

| 接口 | 方法数 |
| --- | --- |
| `IModelDoc2` | 797 |
| `IModelDoc` | 710 |
| `IView` | 483 |
| `ISldWorks` | 361 |
| `IModelDocExtension` | 354 |
| `IFeatureManager` | 305 |
| `IDrawingDoc` | 279 |
| `IBody2` | 227 |
| `IAssemblyDoc` | 208 |
| `DAssemblyDocEvents_Event` | 196 |
| `IDisplayDimension` | 176 |
| `IPartDoc` | 174 |
| `IComponent2` | 172 |
| `DPartDocEvents_Event` | 160 |
| `IRenderMaterial` | 155 |
| `INote` | 145 |
| `IWizardHoleFeatureData2` | 130 |
| `IFeature` | 128 |
| `IModeler` | 127 |
| `IFace2` | 125 |

## 曲面 / 高级造型专用

全库命中 **473** 个方法，分布在 **65** 个接口。这是 SW 曲面能力的真实边界——0.2.0 的曲面工具就从这里挑。

### `IFeatureManager`　（47 个）

- `ConvertLoftOrSweepToNetBlend()` → Feature
- `FeatureBossThicken(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureCutThicken(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureExtruRefSurface(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean CapEnd1, Boolean CapEnd2, Boolean DeleteOriginalFace, Boolean KnitResult)` → Void
- `FeatureExtruRefSurface2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean CapEnd1, Boolean CapEnd2, Boolean DeleteOriginalFace, Boolean KnitResult)` → Void
- `FeatureExtruRefSurface3(Boolean Sd, Boolean Dir, Int32 StartCond, Double OffsetVal, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean CapEnd1, Boolean CapEnd2, Boolean DeleteOriginalFace, Boolean KnitResult)` → Void
- `get_SolidForTrim()` → Boolean
- `GetPreTrimmedBodies(Body2 TargetSurface)` → Object
- `InsertCutBlend(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `InsertCutSurface(Boolean Flip, Int32 KeepPieceIndex, Boolean UseFeatScope, Boolean UseAutoSelect, Object Bodies, Int32& Error)` → Feature
- `InsertDeleteHoleForSurface()` → Feature
- `InsertFillSurface(Int32 Resolution)` → Feature
- `InsertFillSurface2(Int32 Resolutions, Int32 Options, Object VPatchBoundaries, Object VCurvatureControlType, Object VFaces, Object VConstraintCurves)` → Feature
- `InsertFlattenSurface(Int32 AccuracyFactor)` → Feature
- `InsertFlattenSurface2(Int32 AccuracyFactor, Boolean ShouldUseTears)` → Feature
- `InsertFreeform(Int16 Continuity0, Int16 Continuity1, Int16 Continuity2, Int16 Continuity3, Boolean Symmetric0, Boolean Symmetric1)` → Feature
- `InsertFreeform2(Boolean Nsided, Boolean Symmetric0, Boolean Symmetric1, Double Angle)` → Feature
- `InsertMidSurface(Body2 PBodyIn, ModelDoc2 PPartDocIn, Double Placement, Boolean KnitFlag)` → Object
- `InsertMoldPartingSurface(Int32 Radiate, Boolean ReverseAlignment, Boolean ReverseOffset, Double OffsetDistance, Double Angle, Int32 Smooth, Double SmoothDistance, Boolean Knit)` → Feature
- `InsertMoldShutOffSurface()` → Feature
- `InsertNetBlend(Int16 Type, Int16 NCurvesDir1, Int16 NCurvesDir2, Boolean HasCenterline, Double TessTolFactor, Boolean WantsSolid, Boolean MergeBody, Boolean FeatureScope, Boolean AutoSelect, Boolean Thin, Double Thickness1, Double Thickness2, Boolean ReverseThickness, Int16 ThinSolidType, Boolean UseSharedThickness, Boolean CapEnds, Double EndThickness, Boolean AutoFillet, Double FilletRadius, Boolean ForceNonRational)` → Feature
- `InsertNetBlend2(Int16 Type, Int16 NCurvesDir1, Int16 NCurvesDir2, Boolean HasCenterline, Double TessTolFactor, Boolean WantsSolid, Boolean MergeBody, Boolean FeatureScope, Boolean AutoSelect, Boolean Thin, Double Thickness1, Double Thickness2, Boolean ReverseThickness, Int16 ThinSolidType, Boolean UseSharedThickness, Boolean CapEnds, Double EndThickness, Boolean AutoFillet, Double FilletRadius, Boolean ForceNonRational, Boolean CreateSolid)` → Feature
- `InsertProtrusionBlend(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Double StartTangentLength, Double EndTangentLength, Boolean StartTangentDir, Boolean EndTangentDir, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `InsertProtrusionBlend2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Double StartTangentLength, Double EndTangentLength, Boolean StartTangentDir, Boolean EndTangentDir, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect, Int32 GuideCurveInfluence)` → Feature
- `InsertRevolvedRefSurface(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType)` → Feature
- `InsertRuledSurfaceFromEdge(Int32 Type, Double Length, Boolean FlipPullDir, Boolean FlipDir, Boolean TrimAndSew, Double Angle, Boolean CoordInput, Double X, Double Y, Double Z)` → Feature
- `InsertRuledSurfaceFromEdge2(Int32 Type, Double Length, Boolean FlipPullDir, Boolean FlipDir, Boolean TrimAndSew, Double Angle, Boolean CoordInput, Double X, Double Y, Double Z, Boolean BConnectSurface)` → Feature
- `InsertSewRefSurface(Boolean UseGapFilters, Boolean TryToFormSolid, Boolean MergeEntities, Double KnitTolerance, Double MaxValueForGapRange)` → Feature
- `InsertSheetMetalCornerTrim(Int32 InternalCornerFlag, Int32 BreakType, Double BreakDist, Int32 ReliefType, Double Param)` → Feature
- `InsertSheetMetalLoftedBend(Int32 ThickDirType, Double Thickness)` → Feature
- `InsertSheetMetalLoftedBend2(Int32 ThickDirType, Double Thickness, Boolean BFormed, Double DRadius, Boolean BReferToEndPoint, Int32 EFacetOption, Double DChordTol, Int32 INumBends, Double DSegLength, Double DSegAngle)` → Feature
- `InsertSweepSurface(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType, Int16 PathAlign)` → Feature
- `InsertSweepSurface2(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean BAdvancedSmoothing, Int16 StartMatchingType, Int16 EndMatchingType, Int16 PathAlign, Boolean UseFeatScope, Boolean UseAutoSelect, Double TwistAngle, Boolean BMergeSmoothFaces)` → Feature
- `InsertSweepSurface3(Boolean Propagate, Int32 TwistCtrlOption, Boolean KeepTangency, Boolean BAdvancedSmoothing, Int32 StartMatchingType, Int32 EndMatchingType, Int32 PathAlign, Boolean UseFeatScope, Boolean UseAutoSelect, Double TwistAngle, Boolean BMergeSmoothFaces, Boolean CircularProfile, Double CircularProfileDiameter, Int32 Direction)` → Feature
- `InsertUntrimSurface(Int32 FaceUntrimType, Int32 EdgeUntrimType, Double Distance, Boolean BMerge)` → Feature
- `InsertUntrimSurface2(Int32 FaceUntrimType, Int32 EdgeUntrimType, Double Distance, Boolean BMerge, Boolean BTrimOppositeSide)` → Feature
- `InsertWeldmentTrimFeature(Int32 EndCond)` → Feature
- `InsertWeldmentTrimFeature2(Int32 EndCond, Int32 Options, Double GapValue, Object BodiesToTrim, Object BodiesOrFaces)` → Feature
- `PostTrimSurface(Boolean BSewSurfaceIn)` → Feature
- `PreTrimSurface(Boolean BMutualTrimIn, Boolean BSplitSystemIn, Boolean BSplitLinearIn, Boolean BRemovePickedIn)` → Boolean
- `set_SolidForTrim(Boolean CreateSolid)` → Void
- `SetFreeformBoundaryContinuity(Int16 BoundaryIndex, Int16 Continuity)` → Void
- `SetFreeformCurveData(Int16 Direction, Double CurveParameter, Double Tangent0X, Double Tangent0Y, Double Tangent0Z, Double Tangent1X, Double Tangent1Y, Double Tangent1Z)` → Void
- `SetFreeformPointData(Int16 Direction, Double CurveParameter, Double ParameterOnCurve, Double XOffset, Double YOffset, Double ZOffset)` → Void
- `SetNetBlendCenterlineData(Boolean CombineWithDir2, Int16 TwistType, Int16 PathAlignmentType, Int16 TwistAngleType, Double TwistAngle)` → Feature
- `SetNetBlendCurveData(Int16 Direction, Int16 CurveIndex, Int16 TangentType, Double SignedDraftAngle, Double SignedTangentLength, Boolean TangentLengthApplyAll)` → Feature
- `SetNetBlendDirectionData(Int16 Direction, Int16 InfluenceType, Int16 TrimCurves, Boolean BlendClosed, Boolean SplitSurfaces)` → Feature

### `IModeler`　（45 个）

- `CreateBsplineSurface(Object Props, Object UKnots, Object VKnots, Object CtrlPtCoords)` → Object
- `CreateConicalSurface(Object Center, Object Direction, Double Radius, Double SemiAngle)` → Object
- `CreateConicalSurface2(Object Center, Object Direction, Object RefDirection, Double Radius, Double SemiAngle)` → Object
- `CreateCoonsBSurface(Curve UCurve0, Curve UCurve1, Curve VCurve0, Curve VCurve1, Boolean IgnoreClosureReqt)` → Surface
- `CreateCylindricalSurface(Object Center, Object Direction, Double Radius)` → Object
- `CreateCylindricalSurface2(Object Center, Object Direction, Object RefDirection, Double Radius)` → Object
- `CreateExtrusionSurface(Object ProfileCurve, Object AxisDirection)` → Object
- `CreateLoftBody(ModelDoc2 PModDoc, Boolean IsBlendClosed, Boolean KeepTangency, Boolean ForceNonRational, Boolean IsSolidBody, Double TessTolFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Body2
- `CreateLoftBody2(ModelDoc2 PModDoc, Object Profile, Object GuideCurve, Object Centerline, Boolean IsThinBody, Int32 ThinType, Double Thickness1, Double Thickness2, Boolean FeatureScope, Boolean IsBlendClosed, Boolean KeepTangency, Boolean ForceNonRational, Boolean IsSolidBody, Double TessTolFactor, Double StartTangentLength, Double EndTangentLength, Boolean StartTangentDir, Boolean EndTangentDir, Int32 StartMatchingType, Int32 EndMatchingType, Boolean Merge)` → Body2
- `CreateLoftSurface(Object CurveArray, Boolean BBlendClosed, Boolean BForceCubic, Object GuideCrvArray, Int32 StartMatchingType, Int32 EndMatchingType, Object NormalAtStartSection, Object NormalAtEndSection, Object StartMatchingFaceList, Object EndMatchingFaceList, Boolean DegeneratedStart, Boolean DegeneratedEnd, Object StartPointOfStartSection, Object StartPointOfEndSection, Int32 SectionIndexStart, Int32 SectionIndexEnd, Int32 GuideIndexStart, Int32 GuideIndexEnd)` → Object
- `CreateOffsetSurface(Object SurfaceIn, Double Distance)` → Object
- `CreatePlanarSurface(Object VRootPoint, Object VNormal)` → Object
- `CreatePlanarSurface2(Object VRootPoint, Object VNormal, Object VRef)` → Object
- `CreateRevolutionSurface(Object ProfileCurve, Object AxisPoint, Object AxisDirection, Object ProfileEndPtParams)` → Object
- `CreateRuledSurface(Object Curve1In, Object Curve2In, Object Apex)` → Object
- `CreateRuledSurfaceFromEdge(ModelDoc2 ModDoc, Object Edges, Int32 Type, Double Length, Boolean FlipPullDir, Boolean FlipDir, Boolean TrimAndSew, Double Angle, Boolean CoordInput, Double X, Double Y, Double Z, Boolean BConnectSurface, Object& RuledSurface)` → Int32
- `CreateSheetFromSurface(Object SurfaceIn, Object UvRange)` → Object
- `CreateSphericalSurface(Object Center, Double Radius)` → Object
- `CreateSphericalSurface2(Object Center, Object Axis, Object RefDir, Double Radius)` → Object
- `CreateSweptSurface(Object CurveIn, Object Dir)` → Object
- `CreateToroidalSurface(Object Center, Object Axis, Object RefDirection, Double MajorRadius, Double MinorRadius)` → Object
- `ICreateBsplineSurface(Int32& Properties, Double& UKnotArray, Double& VKnotArray, Double& ControlPointCoordArray)` → Surface
- `ICreateConicalSurface(Double& Center, Double& Direction, Double Radius, Double SemiAngle)` → Surface
- `ICreateConicalSurface2(Double& Center, Double& Direction, Double& RefDirection, Double Radius, Double SemiAngle)` → Surface
- `ICreateCylindricalSurface(Double& Center, Double& Direction, Double Radius)` → Surface
- `ICreateCylindricalSurface2(Double& Center, Double& Direction, Double& RefDirection, Double Radius)` → Surface
- `ICreateExtrusionSurface(Curve ProfileCurve, Double& AxisDirection)` → Surface
- `ICreateLoftSurface(Int32 NCurves, Curve& CurveArray, Boolean BBlendClosed, Boolean BForceCubic, Int32 NGuides, Curve& GuideCrvArray, Int32 StartMatchingType, Int32 EndMatchingType, MathVector NormalAtStartSection, MathVector NormalAtEndSection, Int32 NStartMatchingFaces, Face2& StartMatchingFaceList, Int32 NEndMatchingFaces, Face2& EndMatchingFaceList, Boolean DegeneratedStart, Boolean DegeneratedEnd, MathPoint StartPointOfStartSection, MathPoint StartPointOfEndSection, Int32 SectionIndexStart, Int32 SectionIndexEnd, Int32 GuideIndexStart, Int32 GuideIndexEnd)` → Surface
- `ICreateOffsetSurface(Surface SurfaceIn, Double Distance)` → Surface
- `ICreatePlanarSurface(Double& RootPoint, Double& Normal)` → Surface
- `ICreatePlanarSurface2(Double& RootPoint, Double& Normal, Double& Ref)` → Surface
- `ICreateRevolutionSurface(Curve ProfileCurve, Double& AxisPoint, Double& AxisDirection, Double& ProfileEndPtParams)` → Surface
- `ICreateRuledSurface(Curve Curve1In, Curve Curve2In, Double& Apex)` → Surface
- `ICreateRuledSurfaceFromEdge(ModelDoc2 ModDoc, Int32 NumOfEdges, Edge& Edges, Int32 Type, Double Length, Boolean FlipPullDir, Boolean FlipDir, Boolean TrimAndSew, Double Angle, Boolean CoordInput, Double X, Double Y, Double Z, Boolean BConnectSurface, Body2& RuledSurface)` → Int32
- `ICreateSheetFromSurface(Surface SurfaceIn, Double& UvRange)` → Body
- `ICreateSheetFromSurface2(Surface SurfaceIn, Double& UvRange)` → Body2
- `ICreateSphericalSurface(Double& Center, Double Radius)` → Surface
- `ICreateSphericalSurface2(Double& Center, Double& Axis, Double& RefDir, Double Radius)` → Surface
- `ICreateSweptSurface(Curve CurveIn, Double& Dir)` → Surface
- `ICreateToroidalSurface(Double& Center, Double& Axis, Double& RefDirection, Double MajorRadius, Double MinorRadius)` → Surface
- `IReplaceSurfaces(Int32 NFaces, Face& FaceArray, Surface& NewSurfArray, Int32& SenseArray, Double Tolerance)` → Boolean
- `IReplaceSurfaces2(Int32 NFaces, Face2& FaceArray, Surface& NewSurfArray, Int32& SenseArray, Double Tolerance)` → Boolean
- `ProjectCurveOnSurface(Curve CurveIn, Surface SurfaceIn, MathVector ProjDir)` → Curve
- `ReplaceSurfaces(Int32 NFaces, Object FaceArray, Object NewSurfArray, Object SenseArray, Double Tolerance)` → Boolean
- `ThickenSheet(Body2 Sheet, Double Thickness, Int32 Direction)` → Body2

### `IBody2`　（41 个）

- `CreateBlendSurface(Object Surface1, Double Range1, Object Surface2, Double Range2, Object StartVec, Object EndVec, Int32 HaveHelpVec, Object HelpVec, Int32 HaveHelpBox, Object HelpBox)` → Object
- `CreateBodyFromSurfaces()` → Boolean
- `CreateBoundedSurface(Boolean UOpt, Boolean VOpt, Object UvParams)` → Boolean
- `CreateBsplineSurface(Object Props, Object UKnots, Object VKnots, Object CtrlPtCoords)` → Object
- `CreateExtrusionSurface(Object ProfileCurve, Object AxisDirection)` → Object
- `CreateNewSurface()` → Object
- `CreateOffsetSurface(Object SurfaceIn, Double Distance)` → Object
- `CreatePlanarSurface(Object VRootPoint, Object VNormal)` → Object
- `CreatePlanarTrimSurfaceDLL(Object Points, Object Normal)` → Boolean
- `CreateRevolutionSurface(Object ProfileCurve, Object AxisPoint, Object AxisDirection, Object ProfileEndPtParams)` → Object
- `CreateRuledSurface(Object Curve1, Object Curve2, Object ApexPoint)` → Object
- `CreateTempBodyFromSurfaces()` → Object
- `CreateTrimmedSurface()` → Boolean
- `DeleteBlends(Int32 NumOfFaces, Object FaceList)` → Boolean
- `DeleteBlends2(Int32 NumOfFaces, Object FaceList, Boolean DoLocalCheck)` → Boolean
- `DeleteBlends3(Object FaceList, Boolean DoLocalCheck, Boolean UsePlanarCap)` → Boolean
- `ExtendSurface(Object EdgesToExtend, Boolean ExtendLinear, Int32 EndCondition, Double Dist, Vertex PUpToVtx, Face PUpToFace)` → Body2
- `GetMiddleSurface(Double PlacementPercentage, Object& Face1List, Object& Face2List, Object& Thickness, Object& MiddleSurfaceBody)` → Int32
- `ICreateBlendSurface(Surface Surface1, Double Range1, Surface Surface2, Double Range2, Double& StartVec, Double& EndVec, Int32 HaveHelpVec, Double& HelpVec, Int32 HaveHelpBox, Double& HelpBox)` → Surface
- `ICreateBoundedSurface(Boolean UOpt, Boolean VOpt, Double& UvParams)` → Void
- `ICreateBsplineSurface(Object Props, Object UKnots, Object VKnots, Object CtrlPtCoords)` → Surface
- `ICreateBsplineSurfaceDLL(Int32& Properties, Double& UKnotArray, Double& VKnotArray, Double& ControlPointCoordArray)` → Surface
- `ICreateExtrusionSurface(Curve ProfileCurve, Object AxisDirection)` → Surface
- `ICreateExtrusionSurfaceDLL(Curve ProfileCurve, Double& AxisDirection)` → Surface
- `ICreateNewSurface()` → Surface
- `ICreateOffsetSurface(Surface SurfaceIn, Double Distance)` → Surface
- `ICreatePlanarSurface(Object VRootPoint, Object VNormal)` → Surface
- `ICreatePlanarSurfaceDLL(Double& RootPoint, Double& Normal)` → Surface
- `ICreatePlanarTrimSurfaceDLL(Int32 VertexCount, Double& Points, Double& Normal)` → Void
- `ICreatePsplineSurfaceDLL(Int32 Dim, Int32 UOrder, Int32 VOrder, Int32 Ncol, Int32 Nrow, Double& Coeffs, Int32 Basis, Double& Xform, Double ScaleFactor)` → Surface
- `ICreateRevolutionSurface(Curve ProfileCurve, Object AxisPoint, Object AxisDirection, Object ProfileEndPtParams)` → Surface
- `ICreateRevolutionSurfaceDLL(Curve ProfileCurve, Double& AxisPoint, Double& AxisDirection, Double& ProfileEndPtParams)` → Surface
- `ICreateRuledSurface(Curve Curve1, Curve Curve2, Double& ApexPoint)` → Surface
- `ICreateTempBodyFromSurfaces()` → Body2
- `IDeleteBlends(Int32 NumOfFaces, Face2& FaceList)` → Boolean
- `IDeleteBlends2(Int32 NumOfFaces, Face2& FaceList, Boolean DoLocalCheck)` → Boolean
- `IDeleteBlends3(Int32 NumOfFaces, Face2& FaceList, Boolean DoLocalCheck, Boolean UsePlanarCap)` → Boolean
- `IExtendSurface(Int32 EdgeCount, Edge& EdgesToExtend, Boolean ExtendLinear, Int32 EndCondition, Double Dist, Vertex PUpToVtx, Face PUpToFace)` → Body2
- `IGetMiddleSurface(Double PlacementPercentage, Object& Face1List, Object& Face2List, Object& Thickness, Body2& MiddleSurfaceBody)` → Int32
- `ISetCurrentSurface(Surface SurfaceIn)` → Void
- `SetCurrentSurface(Object SurfaceIn)` → Void

### `IModelDoc2`　（38 个）

- `AddLoftSection()` → Void
- `CreatePlaneAtSurface(Int32 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle)` → Void
- `CreatePlaneAtSurface2(Int32 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle)` → Object
- `CreatePlaneAtSurface3(Int16 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle, Boolean AutoSize)` → Object
- `FeatureBossThicken(Double Thickness, Int32 Direction, Int32 FaceIndex)` → Void
- `FeatureBossThicken2(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume)` → Void
- `FeatureCutThicken(Double Thickness, Int32 Direction, Int32 FaceIndex)` → Void
- `FeatureCutThicken2(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume)` → Void
- `FeatureExtruRefSurface(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2)` → Void
- `FeatureExtruRefSurface2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2)` → Void
- `ICreatePlaneAtSurface2(Int32 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle)` → RefPlane
- `ICreatePlaneAtSurface3(Int16 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle, Boolean AutoSize)` → RefPlane
- `IInsertMidSurfaceExt(Double Placement, Boolean KnitFlag)` → MidSurface2
- `InsertCutBlend(Boolean Closed)` → Void
- `InsertCutBlend2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertCutBlend3(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertCutBlend4(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType)` → Void
- `InsertCutSurface(Boolean Flip, Int32 KeepPieceIndex)` → Void
- `InsertExtendSurface(Boolean ExtendLinear, Int32 EndCondition, Double Distance)` → Void
- `InsertLoftRefSurface(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertLoftRefSurface2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertMidSurfaceExt(Double Placement, Boolean KnitFlag)` → Object
- `InsertOffsetSurface(Double Thickness, Boolean Reverse)` → Void
- `InsertPlanarRefSurface()` → Boolean
- `InsertProtrusionBlend(Boolean Closed)` → Void
- `InsertProtrusionBlend2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertProtrusionBlend3(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertProtrusionBlend4(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType)` → Void
- `InsertRadiateSurface(Double Distance, Boolean FlipDir, Boolean TangentPropagate)` → Void
- `InsertRevolvedRefSurface(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType)` → Void
- `InsertSewRefSurface()` → Void
- `InsertSurfaceFinishSymbol2(Int32 SymType, Int32 LeaderType, Double LocX, Double LocY, Double LocZ, Int32 LaySymbol, Int32 ArrowType, String MachAllowance, String OtherVals, String ProdMethod, String SampleLen, String MaxRoughness, String MinRoughness, String RoughnessSpacing)` → Boolean
- `InsertSweepRefSurface(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertSweepRefSurface2(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertTangencySurface(Boolean OneSide, Boolean IsFlip)` → Void
- `PostTrimSurface(Boolean BSewSurfaceIn)` → Void
- `PreTrimSurface(Boolean BMutualTrimIn)` → Void
- `SketchTrim(Int32 Op, Int32 SelEnd, Double X, Double Y)` → Void

### `IModelDoc`　（34 个）

- `CreatePlaneAtSurface(Int32 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle)` → Void
- `CreatePlaneAtSurface2(Int32 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle)` → Object
- `FeatureBossThicken(Double Thickness, Int32 Direction, Int32 FaceIndex)` → Void
- `FeatureBossThicken2(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume)` → Void
- `FeatureCutThicken(Double Thickness, Int32 Direction, Int32 FaceIndex)` → Void
- `FeatureCutThicken2(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume)` → Void
- `FeatureExtruRefSurface(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2)` → Void
- `ICreatePlaneAtSurface2(Int32 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle)` → RefPlane
- `IInsertMidSurfaceExt(Double Placement, Boolean KnitFlag)` → MidSurface
- `InsertCutBlend(Boolean Closed)` → Void
- `InsertCutBlend2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertCutBlend3(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertCutBlend4(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType)` → Void
- `InsertCutSurface(Boolean Flip, Int32 KeepPieceIndex)` → Void
- `InsertExtendSurface(Boolean ExtendLinear, Int32 EndCondition, Double Distance)` → Void
- `InsertLoftRefSurface(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertLoftRefSurface2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertMidSurfaceExt(Double Placement, Boolean KnitFlag)` → Object
- `InsertOffsetSurface(Double Thickness, Boolean Reverse)` → Void
- `InsertPlanarRefSurface()` → Boolean
- `InsertProtrusionBlend(Boolean Closed)` → Void
- `InsertProtrusionBlend2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertProtrusionBlend3(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertProtrusionBlend4(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType)` → Void
- `InsertRadiateSurface(Double Distance, Boolean FlipDir, Boolean TangentPropagate)` → Void
- `InsertRevolvedRefSurface(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType)` → Void
- `InsertSewRefSurface()` → Void
- `InsertSurfaceFinishSymbol2(Int32 SymType, Int32 LeaderType, Double LocX, Double LocY, Double LocZ, Int32 LaySymbol, Int32 ArrowType, String MachAllowance, String OtherVals, String ProdMethod, String SampleLen, String MaxRoughness, String MinRoughness, String RoughnessSpacing)` → Boolean
- `InsertSweepRefSurface(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertSweepRefSurface2(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertTangencySurface(Boolean OneSide, Boolean IsFlip)` → Void
- `PostTrimSurface(Boolean BSewSurfaceIn)` → Void
- `PreTrimSurface(Boolean BMutualTrimIn)` → Void
- `SketchTrim(Int32 Op, Int32 SelEnd, Double X, Double Y)` → Void

### `IBody`　（32 个）

- `CreateBlendSurface(Object Surface1, Double Range1, Object Surface2, Double Range2, Object StartVec, Object EndVec, Int32 HaveHelpVec, Object HelpVec, Int32 HaveHelpBox, Object HelpBox)` → Object
- `CreateBodyFromSurfaces()` → Boolean
- `CreateBoundedSurface(Boolean UOpt, Boolean VOpt, Object UvParams)` → Boolean
- `CreateBsplineSurface(Object Props, Object UKnots, Object VKnots, Object CtrlPtCoords)` → Object
- `CreateExtrusionSurface(Object ProfileCurve, Object AxisDirection)` → Object
- `CreateNewSurface()` → Object
- `CreateOffsetSurface(Object SurfaceIn, Double Distance)` → Object
- `CreatePlanarSurface(Object VRootPoint, Object VNormal)` → Object
- `CreateRevolutionSurface(Object ProfileCurve, Object AxisPoint, Object AxisDirection, Object ProfileEndPtParams)` → Object
- `CreateTempBodyFromSurfaces()` → Object
- `CreateTrimmedSurface()` → Boolean
- `DeleteBlends(Int32 NumOfFaces, Object FaceList)` → Boolean
- `DeleteBlends2(Int32 NumOfFaces, Object FaceList, Boolean DoLocalCheck)` → Boolean
- `ICreateBlendSurface(Surface Surface1, Double Range1, Surface Surface2, Double Range2, Double& StartVec, Double& EndVec, Int32 HaveHelpVec, Double& HelpVec, Int32 HaveHelpBox, Double& HelpBox)` → Surface
- `ICreateBoundedSurface(Boolean UOpt, Boolean VOpt, Double& UvParams)` → Void
- `ICreateBsplineSurface(Object Props, Object UKnots, Object VKnots, Object CtrlPtCoords)` → Surface
- `ICreateBsplineSurfaceDLL(Int32& Properties, Double& UKnotArray, Double& VKnotArray, Double& ControlPointCoordArray)` → Surface
- `ICreateExtrusionSurface(Curve ProfileCurve, Object AxisDirection)` → Surface
- `ICreateExtrusionSurfaceDLL(Curve ProfileCurve, Double& AxisDirection)` → Surface
- `ICreateNewSurface()` → Surface
- `ICreateOffsetSurface(Surface SurfaceIn, Double Distance)` → Surface
- `ICreatePlanarSurface(Object VRootPoint, Object VNormal)` → Surface
- `ICreatePlanarSurfaceDLL(Double& RootPoint, Double& Normal)` → Surface
- `ICreatePlanarTrimSurfaceDLL(Int32 VertexCount, Double& Points, Double& Normal)` → Void
- `ICreatePsplineSurfaceDLL(Int32 Dim, Int32 UOrder, Int32 VOrder, Int32 Ncol, Int32 Nrow, Double& Coeffs, Int32 Basis, Double& Xform, Double ScaleFactor)` → Surface
- `ICreateRevolutionSurface(Curve ProfileCurve, Object AxisPoint, Object AxisDirection, Object ProfileEndPtParams)` → Surface
- `ICreateRevolutionSurfaceDLL(Curve ProfileCurve, Double& AxisPoint, Double& AxisDirection, Double& ProfileEndPtParams)` → Surface
- `ICreateTempBodyFromSurfaces()` → Body
- `IDeleteBlends(Int32 NumOfFaces, Face& FaceList)` → Boolean
- `IDeleteBlends2(Int32 NumOfFaces, Face& FaceList, Boolean DoLocalCheck)` → Boolean
- `ISetCurrentSurface(Surface SurfaceIn)` → Void
- `SetCurrentSurface(Object SurfaceIn)` → Void

### `IToolingSplitFeatureData`　（17 个）

- `get_CavitySurfaces()` → Object
- `get_CoreSurfaces()` → Object
- `get_InterlockSurface()` → Boolean
- `get_PartingSurfaces()` → Object
- `GetCavitySurfacesCount()` → Int32
- `GetCoreSurfacesCount()` → Int32
- `GetPartingSurfacesCount()` → Int32
- `IGetCavitySurfaces(Int32 Count)` → Body2
- `IGetCoreSurfaces(Int32 Count)` → Body2
- `IGetPartingSurfaces(Int32 Count)` → Body2
- `ISetCavitySurfaces(Int32 Count, Body2& BodyArr)` → Void
- `ISetCoreSurfaces(Int32 Count, Body2& BodyArr)` → Void
- `ISetPartingSurfaces(Int32 Count, Body2& BodyArr)` → Void
- `set_CavitySurfaces(Object SurfVar)` → Void
- `set_CoreSurfaces(Object SurfVar)` → Void
- `set_InterlockSurface(Boolean BInterLock)` → Void
- `set_PartingSurfaces(Object SurfVar)` → Void

### `ISurface`　（15 个）

- `AddTrimmingLoop(Int32 NCrvs, Object VOrder, Object VDim, Object VPeriodic, Object VNumKnots, Object VNumCtrlPoints, Object VKnots, Object VCtrlPointDbls)` → Boolean
- `AddTrimmingLoop2(Int32 NCrvs, Object VOrder, Object VDim, Object VPeriodic, Object VNumKnots, Object VNumCtrlPoints, Object VKnots, Object VCtrlPointDbls, Object UvRange)` → Boolean
- `CreateTrimmedSheet(Object Curves)` → Object
- `CreateTrimmedSheet4(Object Curves, Boolean PreserveAnalyticCurves)` → Object
- `CreateTrimmedSheet5(Object Curves, Boolean PreserveAnalyticCurves, Double Tolerance)` → Object
- `GetIntersectSurfaceCount(Surface OtherSurface)` → Int32
- `IAddTrimmingLoop(Int32 CurveCount, Int32& Order, Int32& Dim, Int32& Periodic, Int32& NumKnots, Int32& NumCtrlPoints, Double& Knots, Double& CtrlPointDbls)` → Void
- `IAddTrimmingLoop2(Int32 CurveCount, Int32& Order, Int32& Dim, Int32& Periodic, Int32& NumKnots, Int32& NumCtrlPoints, Double& Knots, Double& CtrlPointDbls, Double& UvRange)` → Void
- `ICreateTrimmedSheet(Int32 NCurves, Curve& Curves)` → Body
- `ICreateTrimmedSheet2(Int32 NCurves, Curve& Curves)` → Body2
- `ICreateTrimmedSheet3(Int32 NCurves, Curve& Curves)` → Body2
- `ICreateTrimmedSheet4(Int32 NCurves, Curve& Curves, Boolean PreserveAnalyticCurves)` → Body
- `IIntersectSurface(Surface OtherSurf, Int32 CurveCount, Curve& CurveArray, Double& BoundsArray)` → Boolean
- `IntersectSurface(Object OtherSurf, Object& CurveArray, Object& BoundsArray)` → Boolean
- `IsBlending()` → Boolean

### `IFace2`　（15 个）

- `AttachSurface(Surface SurfIn, Boolean SenseIn)` → Boolean
- `DetachSurface()` → Boolean
- `FaceInSurfaceSense()` → Boolean
- `GetSurface()` → Object
- `GetTrimCurves(Boolean WantCubic)` → Object
- `GetTrimCurves2(Boolean WantCubic, Boolean WantNRational)` → Object
- `GetTrimCurveTopology()` → Object
- `GetTrimCurveTopologyCount()` → Int32
- `GetTrimCurveTopologyTypes()` → Object
- `IGetSurface()` → Surface
- `IGetTrimCurve()` → Double
- `IGetTrimCurveSize(Boolean WantCubic)` → Int32
- `IGetTrimCurveSize2(Int32 WantCubic, Int32 WantNRational)` → Int32
- `IGetTrimCurveTopology()` → Object
- `IGetTrimCurveTopologyTypes()` → Int32

### `IFace`　（13 个）

- `FaceInSurfaceSense()` → Boolean
- `GetSurface()` → Object
- `GetTrimCurves(Boolean WantCubic)` → Object
- `GetTrimCurves2(Boolean WantCubic, Boolean WantNRational)` → Object
- `GetTrimCurveTopology()` → Object
- `GetTrimCurveTopologyCount()` → Int32
- `GetTrimCurveTopologyTypes()` → Object
- `IGetSurface()` → Surface
- `IGetTrimCurve()` → Double
- `IGetTrimCurveSize(Boolean WantCubic)` → Int32
- `IGetTrimCurveSize2(Int32 WantCubic, Int32 WantNRational)` → Int32
- `IGetTrimCurveTopology()` → IntPtr
- `IGetTrimCurveTopologyTypes()` → Int32

### `IComplexCornerTreatmentFeatureData`　（12 个）

- `get_PlanarTrimOption()` → Int32
- `get_PlanarTrimToolType()` → Int32
- `get_UserDefinedTrimFaces()` → Object
- `GetBodyTrimMembers()` → Object
- `GetPlanarTrimMembers()` → Object
- `GetTrimToolMember(Int32& MemberObjType)` → Object
- `set_PlanarTrimOption(Int32 Retval)` → Void
- `set_PlanarTrimToolType(Int32 Retval)` → Void
- `set_UserDefinedTrimFaces(Object Retval)` → Void
- `SetBodyTrimMembers(Object BodyMemList)` → Boolean
- `SetPlanarTrimMembers(Object PlanarMemList)` → Boolean
- `SetTrimToolMember(Object Member)` → Boolean

### `IWeldmentTrimExtendFeatureData`　（10 个）

- `get_BodiesToBeTrimmed()` → Object
- `GetBodiesToBeTrimmedCount()` → Int32
- `GetTrimmingBoundary(Int32& Type)` → Object
- `GetTrimmingBoundaryCount()` → Int32
- `IGetBodiesToBeTrimmed(Int32 Count)` → Body2
- `IGetTrimmingBoundary(Int32 Count, Int32& Type)` → Object
- `ISetBodiesToBeTrimmed(Int32 Count, Body2& BodiesIn)` → Void
- `ISetTrimmingBoundary(Int32 Count, Object& TrimBoundArr)` → Void
- `set_BodiesToBeTrimmed(Object BodiesOut)` → Void
- `SetTrimmingBoundary(Object TrimBoundVar)` → Void

### `ISimpleCornerTreatmentFeatureData`　（10 个）

- `get_CornerTreatmentTrimType()` → Int32
- `get_PlanarTrimOption()` → Int32
- `get_PlanarTrimToolType()` → Int32
- `get_UserDefinedTrimFaces()` → Object
- `get_WeldTrimGap()` → Double
- `set_CornerTreatmentTrimType(Int32 Retval)` → Void
- `set_PlanarTrimOption(Int32 Retval)` → Void
- `set_PlanarTrimToolType(Int32 Retval)` → Void
- `set_UserDefinedTrimFaces(Object Retval)` → Void
- `set_WeldTrimGap(Double Retval)` → Void

### `IFillSurfaceFeatureData`　（9 个）

- `get_OptimizeSurface()` → Boolean
- `get_ReverseSurface()` → Boolean
- `GetPatchBoundary(Object& EntType)` → Object
- `GetPatchBoundaryCount()` → Int32
- `IGetPatchBoundary(Int32 Count, Int32& EntType)` → Object
- `ISetPatchBoundary(Int32 Count, Object& DispArr)` → Boolean
- `set_OptimizeSurface(Boolean BOpt)` → Void
- `set_ReverseSurface(Boolean BRev)` → Void
- `SetPatchBoundary(Object PatchVar)` → Boolean

### `ITwoMemberCornerTreatmentFeatureData`　（8 个）

- `get_CornerTreatmentTrimType()` → Int32
- `get_MiterTrimPlanePoint()` → Object
- `get_PlanarTrimOption()` → Int32
- `get_WeldTrimGap()` → Double
- `set_CornerTreatmentTrimType(Int32 Retval)` → Void
- `set_MiterTrimPlanePoint(Object Retval)` → Void
- `set_PlanarTrimOption(Int32 Retval)` → Void
- `set_WeldTrimGap(Double Retval)` → Void

### `IFlatPatternFeatureData`　（8 个）

- `get_CornerTrimRatioToThickness()` → Double
- `get_CornerTrimReliefDistance()` → Double
- `get_CornerTrimReliefType()` → Int32
- `GetAddCornerTrim(Feature& PFeat)` → Boolean
- `set_CornerTrimRatioToThickness(Double Ratio)` → Void
- `set_CornerTrimReliefDistance(Double ReliefDistance)` → Void
- `set_CornerTrimReliefType(Int32 ReliefType)` → Void
- `SetAddCornerTrim(Boolean BCT)` → Void

### `IDrSection`　（6 个）

- `get_CutSurfaceBodies()` → Boolean
- `get_DisplaySurfaceBodies()` → Boolean
- `GetDisplayOnlySurfaceCut()` → Boolean
- `set_CutSurfaceBodies(Boolean Retval)` → Void
- `set_DisplaySurfaceBodies(Boolean Retval)` → Void
- `SetDisplayOnlySurfaceCut(Boolean Display)` → Void

### `ISurfaceTrimFeatureData`　（5 个）

- `get_TrimTools()` → Object
- `GetTrimToolsCount()` → Int32
- `IGetTrimTools(Int32 Count)` → Object
- `ISetTrimTools(Int32 Count, Object& DispArr)` → Void
- `set_TrimTools(Object ToolVar)` → Void

### `ISplitBodyFeatureData`　（5 个）

- `get_TrimTools()` → Object
- `GetTrimToolsCount()` → Int32
- `IGetTrimTools(Int32 Count)` → Object
- `ISetTrimTools(Int32 Count, Object& DispArr)` → Void
- `set_TrimTools(Object ToolVar)` → Void

### `IReplaceFaceFeatureData`　（5 个）

- `get_ReplacementSurfaces()` → Object
- `GetReplacementSurfacesCount()` → Int32
- `IGetReplacementSurfaces(Int32 Count)` → Feature
- `ISetReplacementSurfaces(Int32 Count, Feature& SurfDisp)` → Void
- `set_ReplacementSurfaces(Object SurfDisp)` → Void

### `ICurve`　（5 个）

- `CreateSurfaceCurve(Surface Surf, Int32& Error)` → Curve
- `CreateTrimmedCurve(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → Object
- `CreateTrimmedCurve2(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → Curve
- `ICreateTrimmedCurve(Double& Start, Double& End)` → Curve
- `IsTrimmedCurve()` → Boolean

### `ISimpleHoleFeatureData2`　（4 个）

- `get_SurfaceOffset()` → Double
- `get_TranslateSurface()` → Boolean
- `set_SurfaceOffset(Double SurfaceOffset)` → Void
- `set_TranslateSurface(Boolean ValOut)` → Void

### `IThreadFeatureData`　（4 个）

- `get_TrimEndFace()` → Boolean
- `get_TrimStartFace()` → Boolean
- `set_TrimEndFace(Boolean Retval)` → Void
- `set_TrimStartFace(Boolean Retval)` → Void

### `IPartDoc`　（4 个）

- `CreateSurfaceFeatureFromBody(Object Body, Int32 Options)` → Object
- `ICreateSurfaceFeatureFromBody()` → Feature
- `ICreateSurfaceFeatureFromBodyCount(Body Body, Int32 Options)` → Int32
- `ICreateSurfaceFeatureFromBodyCount2(Body2 Body, Int32 Options)` → Int32

### `ITessellation`　（4 个）

- `get_SurfacePlaneAngleTolerance()` → Double
- `get_SurfacePlaneTolerance()` → Double
- `set_SurfacePlaneAngleTolerance(Double Tolerance)` → Void
- `set_SurfacePlaneTolerance(Double Tolerance)` → Void

### `ISweptFlangeFeatureData`　（4 个）

- `get_FlattenAlongPath()` → Boolean
- `get_TrimSideBends()` → Boolean
- `set_FlattenAlongPath(Boolean Retval)` → Void
- `set_TrimSideBends(Boolean Retval)` → Void

### `IModelDocExtension`　（4 个）

- `GetFlattenSheetMetalPersistReference(Object DispObj)` → Object
- `IGetFlattenSheetMetalPersistReference(Object DispObj, Int32 Count)` → Byte
- `InsertSurfaceFinishSymbol3(Int32 SymType, Int32 LeaderType, Double LocX, Double LocY, Double LocZ, Int32 LaySymbol, Int32 ArrowType, String MachAllowance, String OtherVals, String ProdMethod, String SampleLen, String MaxRoughness, String MinRoughness, String RoughnessSpacing)` → SFSymbol
- `SketchOffsetOnSurface(Double Offset, Boolean Reverse, Boolean UseFront, Boolean MakeConstruct)` → Boolean

### `IView`　（3 个）

- `GetSMBoundaryBoxDisplayData()` → Object
- `GetSMBoundaryBoxDisplayData2()` → Object
- `IGetSMBoundaryBoxDisplayData()` → DisplayData

### `IImportIgesData`　（2 个）

- `get_IncludeSurfaces()` → Boolean
- `set_IncludeSurfaces(Boolean Surfaces)` → Void

### `ISimpleHoleFeatureData`　（2 个）

- `get_SurfaceOffset()` → Double
- `set_SurfaceOffset(Double SurfaceOffset)` → Void

### `ISketchManager`　（2 个）

- `CreateBoundaryHatch(Double Angle, Double Scale, Int32 Color, String Hatchname, String Layername)` → Object
- `SketchTrim(Int32 Option, Double X, Double Y, Double Z)` → Boolean

### `IExtrudeFeatureData2`　（2 个）

- `GetTranslateSurface(Boolean Fwd)` → Boolean
- `SetTranslateSurface(Boolean Fwd, Boolean ValIn)` → Void

### `ISurfaceCutFeatureData`　（2 个）

- `get_SurfaceForCut()` → Object
- `set_SurfaceForCut(Object SurfDisp)` → Void

### `ISurfExtrudeFeatureData`　（2 个）

- `GetTranslateSurface(Boolean Fwd)` → Boolean
- `SetTranslateSurface(Boolean Fwd, Boolean Trans)` → Void

### `ISimpleFilletFeatureData2`　（2 个）

- `get_TrimAndAttachSurfaces()` → Int32
- `set_TrimAndAttachSurfaces(Int32 Retval)` → Void

### `ISweepFeatureData`　（2 个）

- `get_SweepType()` → Int32
- `GetCutSweepOption()` → Int32

### `ISwScene`　（2 个）

- `get_FlattenFloor()` → Boolean
- `set_FlattenFloor(Boolean Yes)` → Void

### `ITexture`　（2 个）

- `get_BlendColor()` → Boolean
- `set_BlendColor(Boolean BVal)` → Void

### `IThickenFeatureData`　（2 个）

- `get_Surface()` → Object
- `set_Surface(Object PDispSurf)` → Void

### `IDrawingDoc`　（2 个）

- `InsertSurfaceFinishSymbol(Int32 SymType, Int32 LeaderType, Double LocX, Double LocY, Double LocZ, Int32 LaySymbol, Int32 ArrowType, String MachAllowance, String OtherVals, String ProdMethod, String SampleLen, String MaxRoughness, String MinRoughness, String RoughnessSpacing)` → Boolean
- `ModifySurfaceFinishSymbol(Int32 SymType, Int32 LeaderType, Double LocX, Double LocY, Double LocZ, Int32 LaySymbol, Int32 ArrowType, String MachAllowance, String OtherVals, String ProdMethod, String SampleLen, String MaxRoughness, String MinRoughness, String RoughnessSpacing)` → Boolean

### `IDragOperator`　（2 个）

- `get_IgnoreComplexSurfaces()` → Boolean
- `set_IgnoreComplexSurfaces(Boolean Result)` → Void

### `IEdgeFlangeFeatureData`　（2 个）

- `get_UsePositionTrimSideBends()` → Boolean
- `set_UsePositionTrimSideBends(Boolean TrimSideBends)` → Void

### `IFillPatternFeatureData`　（2 个）

- `get_PatternFillBoundaryArray()` → Object
- `set_PatternFillBoundaryArray(Object ArrayOut)` → Void

### `IBoundaryBossFeatureData`　（2 个）

- `get_TrimByD1()` → Boolean
- `set_TrimByD1(Boolean Retval)` → Void

### `IRuledSurfaceFeatureData`　（2 个）

- `get_TrimAndKnit()` → Boolean
- `set_TrimAndKnit(Boolean TrimAndKnit)` → Void

### `IJoinFeatureData`　（2 个）

- `get_ForceSurfaceContact()` → Boolean
- `set_ForceSurfaceContact(Boolean VbForce)` → Void

### `ILoop`　（2 个）

- `ISweepPlanarLoop(Double X, Double Y, Double Z, Double DraftAngle, Face& StopFacesOut)` → Body
- `SweepPlanarLoop(Double X, Double Y, Double Z, Double DraftAngle)` → Object

### `ILoop2`　（2 个）

- `ISweepPlanarLoop(Double X, Double Y, Double Z, Double DraftAngle, Face2& StopFacesOut)` → Body2
- `SweepPlanarLoop(Double X, Double Y, Double Z, Double DraftAngle)` → Object

### `IMaterialVisualPropertiesData`　（2 个）

- `get_BlendColor()` → Boolean
- `set_BlendColor(Boolean Blend)` → Void

### `IMirrorPartFeatureData`　（2 个）

- `get_SurfaceBodies()` → Boolean
- `set_SurfaceBodies(Boolean ImportSurf)` → Void

### `IImport3DInterconnectData`　（2 个）

- `get_SurfaceBodies()` → Boolean
- `set_SurfaceBodies(Boolean Retval)` → Void

### `IMiterFlangeFeatureData`　（2 个）

- `get_UsePositionTrimSideBends()` → Boolean
- `set_UsePositionTrimSideBends(Boolean TrimSideBends)` → Void

### `IMirrorSolidFeatureData`　（2 个）

- `get_KnitSurface()` → Boolean
- `set_KnitSurface(Boolean BKnit)` → Void

### `ICornerMember`　（2 个）

- `get_TrimOrder()` → Int32
- `set_TrimOrder(Int32 Retval)` → Void

### `IPackAndGo`　（2 个）

- `get_FlattenToSingleFolder()` → Boolean
- `set_FlattenToSingleFolder(Boolean Flatten)` → Void

### `IRenderMaterial`　（2 个）

- `get_BumpBlend()` → Double
- `set_BumpBlend(Double BumpBlend)` → Void

### `IBoundingBoxFeatureData`　（2 个）

- `get_IncludeSurfaces()` → Boolean
- `set_IncludeSurfaces(Boolean Retval)` → Void

### `IMouse`　（1 个）

- `MouseWheelXYZ(Double X, Double Y, Double Z, Int32 Clicks, Int32 Flags)` → Boolean

### `IFeatureStatistics`　（1 个）

- `get_SurfaceBodiesCount()` → Int32

### `IMeshBody`　（1 个）

- `SurfaceFromMesh(Int32 SurfaceType, Double FacetTolerance, Double ExtendSurfaceSize, Int32& ErrorCode)` → Object

### `IMassProperty2`　（1 个）

- `get_SurfaceArea()` → Double

### `IMassProperty`　（1 个）

- `get_SurfaceArea()` → Double

### `ISketch`　（1 个）

- `IsBoundaryBoxSketch()` → Boolean

### `IGraphicsBody`　（1 个）

- `SurfaceFromMesh(Int32 SurfaceType, Double FacetTolerance, Double ExtendSurfaceSize, Int32& ErrorCode)` → Object

### `ISFSymbol`　（1 个）

- `GetSymbolSurfaceTexture()` → Int32

## 建模核心接口的几何方法

只列动词以 Insert / Feature / Create / Thicken 开头的——这些才是"能造出东西"的口子。其余（Get*/Set*/Add*）在 `api-index.json` 里搜。

### `IFeatureManager`　（共 305 个方法，其中几何类 188 个）

- `CreateCoordinateSystem(Object OriginPointEntity, Object XAxisEntities, Object YAxisEntities, Object ZAxisEntities)` → Feature
- `InsertMoveFace(Int32 MoveType, Boolean ReverseDir, Double Angle, Double Distance)` → Feature
- `InsertMoveFace2(Int32 MoveType, Boolean ReverseDir, Double Angle, Double Distance, Object TranslationParams, Object RotationParams)` → Feature
- `InsertMoveFace3(Int32 MoveType, Boolean ReverseDir, Double Angle, Double Distance, Object TranslationParams, Object RotationParams, Int32 EndConditionType, Double OffsetDistance)` → Feature
- `InsertMultiFaceDraft(Double Angle, Boolean FlipDir, Boolean EdgeDraft, Int32 PropType, Boolean IsStepDraft, Boolean IsBodyDraft)` → Feature
- `InsertNetBlend(Int16 Type, Int16 NCurvesDir1, Int16 NCurvesDir2, Boolean HasCenterline, Double TessTolFactor, Boolean WantsSolid, Boolean MergeBody, Boolean FeatureScope, Boolean AutoSelect, Boolean Thin, Double Thickness1, Double Thickness2, Boolean ReverseThickness, Int16 ThinSolidType, Boolean UseSharedThickness, Boolean CapEnds, Double EndThickness, Boolean AutoFillet, Double FilletRadius, Boolean ForceNonRational)` → Feature
- `InsertNetBlend2(Int16 Type, Int16 NCurvesDir1, Int16 NCurvesDir2, Boolean HasCenterline, Double TessTolFactor, Boolean WantsSolid, Boolean MergeBody, Boolean FeatureScope, Boolean AutoSelect, Boolean Thin, Double Thickness1, Double Thickness2, Boolean ReverseThickness, Int16 ThinSolidType, Boolean UseSharedThickness, Boolean CapEnds, Double EndThickness, Boolean AutoFillet, Double FilletRadius, Boolean ForceNonRational, Boolean CreateSolid)` → Feature
- `InsertProtrusionBlend(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Double StartTangentLength, Double EndTangentLength, Boolean StartTangentDir, Boolean EndTangentDir, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `InsertProtrusionBlend2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Double StartTangentLength, Double EndTangentLength, Boolean StartTangentDir, Boolean EndTangentDir, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect, Int32 GuideCurveInfluence)` → Feature
- `InsertProtrusionSwept(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `InsertProtrusionSwept2(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Int16 PathAlign, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `InsertProtrusionSwept3(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean BAdvancedSmoothing, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Int16 PathAlign, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect, Double TwistAngle, Boolean BMergeSmoothFaces)` → Feature
- `InsertProtrusionSwept4(Boolean Propagate, Boolean Alignment, Int32 TwistCtrlOption, Boolean KeepTangency, Boolean BAdvancedSmoothing, Int32 StartMatchingType, Int32 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int32 ThinType, Int32 PathAlign, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect, Double TwistAngle, Boolean BMergeSmoothFaces, Boolean CircularProfile, Double CircularProfileDiameter, Int32 Direction)` → Feature
- `InsertReferencePoint(Int32 NRefPointType, Int32 NRefPointAlongCurveType, Double DDistance_or_Percent, Int32 NumberOfRefPoints)` → Object
- `InsertRefPlane(Int32 FirstConstraint, Double FirstConstraintAngleOrDistance, Int32 SecondConstraint, Double SecondConstraintAngleOrDistance, Int32 ThirdConstraint, Double ThirdConstraintAngleOrDistance)` → Object
- `InsertRevolvedRefSurface(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType)` → Feature
- `InsertRib(Boolean Is2Sided, Boolean ReverseThicknessDir, Double Thickness, Int32 ReferenceEdgeIndex, Boolean ReverseMaterialDir, Boolean IsDrafted, Boolean DraftOutward, Double DraftAngle, Boolean IsNormToSketch, Boolean IsDraftedFromWall)` → Void
- `InsertRuledSurfaceFromEdge(Int32 Type, Double Length, Boolean FlipPullDir, Boolean FlipDir, Boolean TrimAndSew, Double Angle, Boolean CoordInput, Double X, Double Y, Double Z)` → Feature
- `InsertRuledSurfaceFromEdge2(Int32 Type, Double Length, Boolean FlipPullDir, Boolean FlipDir, Boolean TrimAndSew, Double Angle, Boolean CoordInput, Double X, Double Y, Double Z, Boolean BConnectSurface)` → Feature
- `InsertSaveOutBodies()` → Boolean
- `InsertMoveCopyBody2(Double TransX, Double TransY, Double TransZ, Double TransDist, Double RotPointX, Double RotPointY, Double RotPointZ, Double RotAngleX, Double RotAngleY, Double RotAngleZ, Boolean BCopy, Int32 NumCopies)` → Feature
- `InsertMoveCopyBody(Double TransX, Double TransY, Double TransZ, Double TransDist, Double RotPointX, Double RotPointY, Double RotPointZ, Double RotAngleX, Double RotAngleY, Double RotAngleZ, Boolean BCopy, Int32 NumCopies)` → Feature
- `InsertMoldShutOffSurface()` → Feature
- `InsertMoldPartingSurface(Int32 Radiate, Boolean ReverseAlignment, Boolean ReverseOffset, Double OffsetDistance, Double Angle, Int32 Smooth, Double SmoothDistance, Boolean Knit)` → Feature
- `InsertFreeform(Int16 Continuity0, Int16 Continuity1, Int16 Continuity2, Int16 Continuity3, Boolean Symmetric0, Boolean Symmetric1)` → Feature
- `InsertFreeform2(Boolean Nsided, Boolean Symmetric0, Boolean Symmetric1, Double Angle)` → Feature
- `InsertGlobalBoundingBox(Int32 BBoxType, Boolean IncludeHiddenBodies, Boolean IncludeSurfaceBodies, Int32& Status)` → Object
- `InsertGridFeature(Object HeightDoubles)` → Feature
- `InsertGroundPlane(Boolean ReverseDirection)` → Feature
- `InsertGussetFeature(Double Depth, Int16 DirType, Int16 LocType, Boolean BIsProfile, Double ProfileD1, Double ProfileD2, Double ProfileD3, Double ProfileAngle, Double ProfileD4, Boolean BOffset, Double DProfileOffset, Int32 CrvIndex, Boolean BReverseDir, Boolean BReverseFace, Boolean BUseLenDim)` → Feature
- `InsertGussetFeature2(Double Depth, Int16 DirType, Int16 LocType, Boolean BIsProfile, Double ProfileD1, Double ProfileD2, Double ProfileD3, Double ProfileAngle, Double ProfileD4, Boolean BOffset, Double DProfileOffset, Int32 CrvIndex, Boolean BReverseDir, Boolean BReverseFace, Boolean BUseLenDim, Object Faces)` → Feature
- `InsertGussetFeature3(Double Depth, Int16 DirType, Int16 LocType, Boolean BIsProfile, Double ProfileD1, Double ProfileD2, Double ProfileD3, Double ProfileAngle, Double ProfileD4, Boolean BOffset, Double DProfileOffset, Int32 CrvIndex, Boolean BReverseDir, Boolean BReverseFace, Boolean BUseLenDim, Double ProfileD5, Double ProfileD6, Double ProfileChamferAngle, Boolean BUseLenDimForChamfer, Boolean BNeedChamferInGusset)` → Feature
- `InsertIndent(Double Thickness, Double Clearance, Boolean Exclude, Boolean ClrDir, Boolean Cut, Boolean CutDir)` → Feature
- `InsertScale(Int16 Type, Boolean Uniform, Double Xscale, Double YScale, Double ZScale)` → Feature
- `InsertLiveSectionPlane(Int16 Type)` → Feature
- `InsertMacroFeature2(String BaseName, String ProgId, Object MacroMethods, Object ParamNames, Object ParamTypes, Object ParamValues, Object DimTypes, Object DimValues, Body2 EditBody, Object IconFiles, Int32 Options)` → Feature
- `InsertMacroFeature3(String BaseName, String ProgId, Object MacroMethods, Object ParamNames, Object ParamTypes, Object ParamValues, Object DimTypes, Object DimValues, Object EditBodies, Object IconFiles, Int32 Options)` → Feature
- `InsertMateReference(String BstrMateReferenceName, Entity PrimaryReferenceEntity, Int32 PrimaryReferenceType, Int32 PrimaryReferenceAlignment, Entity SecondaryReferenceEntity, Int32 SecondaryReferenceType, Int32 SecondaryReferenceAlignment, Entity TertiaryReferenceEntity, Int32 TertiaryReferenceType, Int32 TertiaryReferenceAlignment)` → Feature
- `InsertMateReference2(String BstrMateReferenceName, Entity PrimaryReferenceEntity, Int32 PrimaryReferenceType, Int32 PrimaryReferenceAlignment, Boolean PrimaryReferenceAlignAxes, Entity SecondaryReferenceEntity, Int32 SecondaryReferenceType, Int32 SecondaryReferenceAlignment, Boolean SecondaryReferenceAlignAxes, Entity TertiaryReferenceEntity, Int32 TertiaryReferenceType, Int32 TertiaryReferenceAlignment)` → Feature
- `InsertMidSurface(Body2 PBodyIn, ModelDoc2 PPartDocIn, Double Placement, Boolean KnitFlag)` → Object
- `InsertMirrorFeature(Boolean BMirrorBody, Boolean BGeometryPattern, Boolean BMerge, Boolean BKnit)` → Feature
- `InsertMirrorFeature2(Boolean BMirrorBody, Boolean BGeometryPattern, Boolean BMerge, Boolean BKnit, Int32 ScopeOptions)` → Feature
- `InsertMoldCoreCavitySolids(Double Dist1, Double Dist2, Boolean Setback, Double Angle)` → Feature
- `InsertMoldPartingLine(Boolean BFlipDir)` → Feature
- `InsertMacroFeature(String BaseName, String ProgId, Object MacroMethods, Object ParamNames, Object ParamTypes, Object ParamValues, Body2 EditBody, Int32 Options)` → Feature
- `InsertFormToolFeature(String Path, Boolean Flip, Double RotAngle, String Config, Boolean OverrideDoc, Boolean ShowPunch, Boolean ShowProfile, Boolean ShowCenter, Boolean LinkToPart)` → Feature
- `InsertSecurityNote(String Text, Feature FeatureOwner)` → Note
- `InsertSheetMetal3dBend(Double Angle, Boolean BUseDefaultRadius, Double Radius, Boolean FlipDir, Int16 BendPos, CustomBendAllowance PCBA)` → Feature
- `InsertSweepSurface2(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean BAdvancedSmoothing, Int16 StartMatchingType, Int16 EndMatchingType, Int16 PathAlign, Boolean UseFeatScope, Boolean UseAutoSelect, Double TwistAngle, Boolean BMergeSmoothFaces)` → Feature
- `InsertSweepSurface3(Boolean Propagate, Int32 TwistCtrlOption, Boolean KeepTangency, Boolean BAdvancedSmoothing, Int32 StartMatchingType, Int32 EndMatchingType, Int32 PathAlign, Boolean UseFeatScope, Boolean UseAutoSelect, Double TwistAngle, Boolean BMergeSmoothFaces, Boolean CircularProfile, Double CircularProfileDiameter, Int32 Direction)` → Feature
- `InsertTableDrivenPattern(String FileName, Object PointVar, Boolean UseCentrod, Boolean GeomPatt)` → Feature
- `InsertTableDrivenPattern2(String FileName, Object PointVar, Boolean UseCentroid, Boolean GeomPattern, Boolean PropVisProps)` → Feature
- `InsertUntrimSurface(Int32 FaceUntrimType, Int32 EdgeUntrimType, Double Distance, Boolean BMerge)` → Feature
- `InsertUntrimSurface2(Int32 FaceUntrimType, Int32 EdgeUntrimType, Double Distance, Boolean BMerge, Boolean BTrimOppositeSide)` → Feature
- `InsertVariablePitchHelix(Boolean Reversed, Boolean Clockwise, Int32 Helixdef, Double Startangle)` → Boolean
- `InsertVaryInstanceIncrement(String DName, Int32 PatternType, Int32 IncrementType, Int32 Direction, Double IncrementValue)` → Boolean
- `InsertVaryInstanceOverride(String DName, Int32 PatternType, Int32 OverrideType, Int32 Direction, Int32 InstanceRowIndex, Int32 InstanceColumnIndex, Double OverrideValue)` → Boolean
- `InsertWeldmentCutList()` → Feature
- `InsertWeldmentCutList2(Object Bodies)` → Feature
- `InsertWeldmentFeature()` → Feature
- `InsertWeldmentTrimFeature(Int32 EndCond)` → Feature
- `InsertWeldmentTrimFeature2(Int32 EndCond, Int32 Options, Double GapValue, Object BodiesToTrim, Object BodiesOrFaces)` → Feature
- `InsertWrapFeature(Int32 Type, Double Thickness, Boolean ReverseDir)` → Feature
- `InsertWrapFeature2(Int32 Type, Double Thickness, Boolean ReverseDir, Int32 Method, Int32 MeshFactor)` → Feature
- `PostTrimSurface(Boolean BSewSurfaceIn)` → Feature
- `PreTrimSurface(Boolean BMutualTrimIn, Boolean BSplitSystemIn, Boolean BSplitLinearIn, Boolean BRemovePickedIn)` → Boolean
- `SetFreeformBoundaryContinuity(Int16 BoundaryIndex, Int16 Continuity)` → Void
- `InsertSweepSurface(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType, Int16 PathAlign)` → Feature
- `InsertSubWeldFolder2(Object BodyArray)` → Feature
- `InsertSubWeldFolder()` → Feature
- `InsertSubFolder()` → Feature
- `InsertSheetMetalBaseFlange(Double Thickness, Boolean ThickenDir, Double Radius, Double ExtrudeDist1, Double ExtrudeDist2, Boolean FlipExtruDir, Int32 EndCondition1, Int32 EndCondition2, Int32 DirToUse, CustomBendAllowance PCBA, Boolean UseDefaultRelief, Int32 ReliefType, Double ReliefWidth, Double ReliefDepth, Double ReliefRatio, Boolean UseReliefRatio)` → Feature
- `InsertSheetMetalBaseFlange2(Double Thickness, Boolean ThickenDir, Double Radius, Double ExtrudeDist1, Double ExtrudeDist2, Boolean FlipExtruDir, Int32 EndCondition1, Int32 EndCondition2, Int32 DirToUse, CustomBendAllowance PCBA, Boolean UseDefaultRelief, Int32 ReliefType, Double ReliefWidth, Double ReliefDepth, Double ReliefRatio, Boolean UseReliefRatio, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `InsertSheetMetalCornerTrim(Int32 InternalCornerFlag, Int32 BreakType, Double BreakDist, Int32 ReliefType, Double Param)` → Feature
- `InsertSheetMetalEdgeFlange(Edge FlangeEdge, Feature SketchFeat, Int32 BooleanOptions, Double DAngle, Double DRadius, Int32 BendPosition, Double DOffsetDist, Int32 ReliefType, Double DReliefRatio, Double DReliefWidth, Double DReliefDepth, Int32 FlangeSharpType, CustomBendAllowance PCBA)` → Feature
- `InsertSheetMetalEdgeFlange2(Object FlangeEdges, Object SketchFeats, Int32 BooleanOptions, Double FlangeAngle, Double FlangeRadius, Int32 BendPosition, Double FlangeOffsetDist, Int32 ReliefType, Double FlangeReliefRatio, Double FlangeReliefWidth, Double FlangeReliefDepth, Int32 FlangeSharpType, CustomBendAllowance CustomBendAllowance)` → Feature
- `InsertSheetMetalGussetFeature(Boolean BOffset, Double DOffset, Boolean BFlipOffsetSide, Int32 ProfDimType, Double DIndentDepth, Double DLength, Boolean BUseAngle, Double DHeight, Double DAngle, Boolean BFlipSides, Double DWidth, Double DThickness, Boolean BDraft, Double DDraftAngle, Boolean BInnerCornerFillet, Double DInnerCornerFilletRadius, Boolean BOuterCornerFillet, Double DOuterCornerFilletRadius, Int32 GussetType, Boolean BEdgeFillet, Double DEdgeFilletRadius)` → Feature
- `InsertSheetMetalGussetFeature2(Boolean BOffset, Double DOffset, Boolean BFlipOffsetSide, Int32 ProfDimType, Double DIndentDepth, Double DLength, Boolean BUseAngle, Double DHeight, Double DAngle, Boolean BFlipSides, Double DWidth, Double DThickness, Boolean BDraft, Double DDraftAngle, Boolean BInnerCornerFillet, Double DInnerCornerFilletRadius, Boolean BOuterCornerFillet, Double DOuterCornerFilletRadius, Int32 GussetType, Boolean BEdgeFillet, Double DEdgeFilletRadius, Object ArrayOfFaces, Object ArrayRefLines, Object ArrayRefPoints)` → Feature
- `InsertSheetMetalGussetFeature3(Boolean BOffset, Double DOffset, Boolean BFlipOffsetSide, Int32 ProfDimType, Double DIndentDepth, Double DLength, Boolean BUseAngle, Double DHeight, Double DAngle, Boolean BFlipSides, Double DWidth, Double DThickness, Boolean BDraft, Double DDraftAngle, Boolean BInnerCornerFillet, Double DInnerCornerFilletRadius, Boolean BOuterCornerFillet, Double DOuterCornerFilletRadius, Int32 GussetType, Boolean BEdgeFillet, Double DEdgeFilletRadius, Boolean BOverrideDoc, Boolean BShowProfile, Boolean BShowCenter)` → Feature
- `InsertSheetMetalHem(Int32 Type, Int32 Position, Boolean Reverse, Double DLength, Double DGap, Double DAngle, Double DRad, Double DMiterGap, CustomBendAllowance PCBA)` → Feature
- `InsertSewRefSurface(Boolean UseGapFilters, Boolean TryToFormSolid, Boolean MergeEntities, Double KnitTolerance, Double MaxValueForGapRange)` → Feature
- `InsertSheetMetalHem2(Int32 Type, Int32 Position, Boolean Reverse, Double DLength, Double DGap, Double DAngle, Double DRad, Double DMiterGap, CustomBendAllowance PCBA, Boolean UseDefaultRelief, Int32 ReliefType, Int32 ReliefTearTypes, Boolean UseReliefRatio, Double ReliefRatio, Double ReliefWidth, Double ReliefDepth)` → Feature
- `InsertSheetMetalLoftedBend2(Int32 ThickDirType, Double Thickness, Boolean BFormed, Double DRadius, Boolean BReferToEndPoint, Int32 EFacetOption, Double DChordTol, Int32 INumBends, Double DSegLength, Double DSegAngle)` → Feature
- `InsertSheetMetalMiterFlange(Boolean UseDefaultRadius, Double GlobalRadius, Double RipGap, Boolean UseDefaultRelief, Boolean UseReliefRatio, Double ReliefRatio, Double ReliefWidth, Double ReliefDepth, Int32 ReliefType, Boolean TrimSideBends, Int32 FlangePos, Double OffsetDist1, Double OffsetDist2, CustomBendAllowance PCBA)` → Feature
- `InsertSlicing(Object SlicingData, Int32& Errors)` → Object
- `InsertSplitLineIntersect(Int32 CompleteOption)` → Feature
- `InsertStructuralWeldment(String Path, Int32 EndCond, Double Angle)` → Feature
- `InsertStructuralWeldment2(String Path, Int32 EndCond, Double Angle, Boolean Merge)` → Feature
- `InsertStructuralWeldment3(String Path, Int32 EndCond, Double Angle, Boolean Merge, Object Groups)` → Feature
- `InsertStructuralWeldment4(String Path, Int32 ConnectedSegmentsOption, Boolean AllowProtrusion, Object Groups)` → Feature
- `InsertStructuralWeldment5(String Path, Int32 ConnectedSegmentsOption, Boolean AllowProtrusion, Object Groups, String ConfigurationName)` → Feature
- `InsertSheetMetalLoftedBend(Int32 ThickDirType, Double Thickness)` → Feature
- `InsertFlexFeature(Double RotX, Double RotY, Double RotZ, Double TanX, Double TanY, Double TanZ, Double RadX, Double RadY, Double RadZ, Double Angle, Double PivotX, Double PivotY, Double PivotZ, Int32 Type, Double LeftTrim, Double RightTrim, Boolean HardEdges)` → Feature
- `InsertFlattenSurface2(Int32 AccuracyFactor, Boolean ShouldUseTears)` → Feature
- `InsertFlattenSurface(Int32 AccuracyFactor)` → Feature
- `FeatureExtruRefSurface(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean CapEnd1, Boolean CapEnd2, Boolean DeleteOriginalFace, Boolean KnitResult)` → Void
- `FeatureExtruRefSurface2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean CapEnd1, Boolean CapEnd2, Boolean DeleteOriginalFace, Boolean KnitResult)` → Void
- `FeatureExtruRefSurface3(Boolean Sd, Boolean Dir, Int32 StartCond, Double OffsetVal, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean CapEnd1, Boolean CapEnd2, Boolean DeleteOriginalFace, Boolean KnitResult)` → Void
- `FeatureExtrusion(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureExtrusion2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect, Int32 T0, Double StartOffset, Boolean FlipStartOffset)` → Feature
- `FeatureExtrusion3(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect, Int32 T0, Double StartOffset, Boolean FlipStartOffset)` → Feature
- `FeatureExtrusionThin(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean Merge, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureExtrusionThin2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean Merge, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad, Boolean UseFeatScope, Boolean UseAutoSelect, Int32 T0, Double StartOffset, Boolean FlipStartOffset)` → Feature
- `FeatureFillet(Int32 Options, Double R1, Int32 Ftyp, Int32 OverflowType, Object Radii, Object SetBackDistances, Object PointRadiusArray)` → Object
- `FeatureFillet2(Int32 Options, Double R1, Double Rho, Int32 Ftyp, Int32 OverflowType, Int32 ConicRhoType, Object Radii, Object RhoArr, Object SetBackDistances, Object PointRadiusArray, Object PointRhoArray)` → Object
- `FeatureFillet3(Int32 Options, Double R1, Double R2, Double Rho, Int32 Ftyp, Int32 OverflowType, Int32 ConicRhoType, Object Radii, Object Dist2Arr, Object RhoArr, Object SetBackDistances, Object PointRadiusArray, Object PointDist2Array, Object PointRhoArray)` → Object
- `FeatureFillPattern(Int32 PatternLayoutType, Int32 LayoutSpacingType, Double InstanceSpacing, Double StaggerAngle, Double Margins, Double LoopSpacing, Int32 NoOfInstances, Int32 PatternLayoutPolygonSides, Int32 FeaturesToPatternType, Int32 CreateSeedCutType, Double Diameter, Double Dimension, Double Rotation, Double Diagonal, Int32 CreateSeedCutPolygonSides, Double OuterRadius, Double InnerRadius, Boolean FlipShapeDirection, Boolean GeometryPattern)` → Feature
- `FeatureFolderLocation(Feature Feature)` → Feature
- `FeatureLinearPattern(Int32 Num1, Double Spacing1, Int32 Num2, Double Spacing2, Boolean FlipDir1, Boolean FlipDir2, String DName1, String DName2)` → Feature
- `FeatureLinearPattern2(Int32 Num1, Double Spacing1, Int32 Num2, Double Spacing2, Boolean FlipDir1, Boolean FlipDir2, String DName1, String DName2, Boolean GeometryPattern)` → Feature
- `FeatureLinearPattern3(Int32 Num1, Double Spacing1, Int32 Num2, Double Spacing2, Boolean FlipDir1, Boolean FlipDir2, String DName1, String DName2, Boolean GeometryPattern, Boolean VaryInstance)` → Feature
- `FeatureLinearPattern4(Int32 Num1, Double Spacing1, Int32 Num2, Double Spacing2, Boolean FlipDir1, Boolean FlipDir2, String DName1, String DName2, Boolean GeometryPattern, Boolean VaryInstance, Boolean HasOffset1, Boolean HasOffset2, Boolean CtrlByNum1, Boolean CtrlByNum2, Boolean FromCentroid1, Boolean FromCentroid2, Boolean RevOffset1, Boolean RevOffset2, Double Offset1, Double Offset2)` → Feature
- `FeatureLinearPattern5(Int32 Num1, Double Spacing1, Int32 Num2, Double Spacing2, Boolean FlipDir1, Boolean FlipDir2, String DName1, String DName2, Boolean GeometryPattern, Boolean VaryInstance, Boolean HasOffset1, Boolean HasOffset2, Boolean CtrlByNum1, Boolean CtrlByNum2, Boolean FromCentroid1, Boolean FromCentroid2, Boolean RevOffset1, Boolean RevOffset2, Double Offset1, Double Offset2, Boolean D2PatternSeedOnly, Boolean SyncSubAssemblies)` → Feature
- `FeatureLocalCurveDrivenPattern(Boolean FlipDir1, Int32 Num1, Boolean EqualSpacing1, Double Spacing1, Int32 ReferencePoint, Int32 CurveMethod, Int32 AlignMethod, Boolean Direction2, Boolean FlipDir2, Int32 Num2, Boolean EqualSpacing2, Double Spacing2, Boolean PatternSeedOnly)` → Feature
- `FeatureDimensionPattern(Int32 Num1, Double Spacing1, Int32 Num2, Double Spacing2, Boolean DiagonalOnly, String DName1, String DName2, Boolean VaryInstance)` → Feature
- `FeatureCutThin2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad, Boolean UseFeatScope, Boolean UseAutoSelect, Int32 T0, Double StartOffset, Boolean FlipStartOffset)` → Feature
- `FeatureCutThin(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureCutThicken(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `CreateCoordinateSystemUsingNumericalValues(Boolean UseLocation, Double DeltaX, Double DeltaY, Double DeltaZ, Boolean UseRotation, Double AngleX, Double AngleY, Double AngleZ)` → Feature
- `CreateCustomBendAllowance()` → CustomBendAllowance
- `CreateDefinition(Int32 Type)` → Object
- `CreateFeature(Object FeatureData)` → Feature
- `CreateFormTool()` → Feature
- `CreateFormTool2(Double OriginX, Double OriginY)` → Feature
- `CreateSaveBodyFeature(Object Bodies, Object FilePaths, String AssemName, Boolean ConsumeBody, Boolean CopyCustomProperty)` → Object
- `CreateStructuralMemberGroup()` → StructuralMemberGroup
- `FeatureAdvancedTableDrivenPattern()` → Feature
- `FeatureLocalSketchDrivenPattern(Int32 ReferencePoint)` → Feature
- `FeatureBossThicken(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureCircularPattern(Int32 Num, Double Spacing, Boolean FlipDir, String DName)` → Feature
- `FeatureCircularPattern2(Int32 Num, Double Spacing, Boolean FlipDir, String DName, Boolean GeometryPattern)` → Feature
- `FeatureCircularPattern3(Int32 Number, Double Spacing, Boolean FlipDirection, String DName, Boolean GeometryPattern, Boolean EqualSpacing)` → Feature
- `FeatureCircularPattern4(Int32 Number, Double Spacing, Boolean FlipDirection, String DName, Boolean GeometryPattern, Boolean EqualSpacing, Boolean VaryInstance)` → Feature
- `FeatureCircularPattern5(Int32 Number, Double Spacing, Boolean FlipDirection, String DName, Boolean GeometryPattern, Boolean EqualSpacing, Boolean VaryInstance, Boolean SyncSubAssemblies, Boolean BDir2, Boolean BSymmetric, Int32 Number2, Double Spacing2, String DName2, Boolean EqualSpacing2)` → Feature
- `FeatureCut(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean NormalCut, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureCut2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean NormalCut, Boolean UseFeatScope, Boolean UseAutoSelect, Boolean AssemblyFeatureScope, Boolean AutoSelectComponents, Boolean PropagateFeatureToParts)` → Feature
- `FeatureCut3(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean NormalCut, Boolean UseFeatScope, Boolean UseAutoSelect, Boolean AssemblyFeatureScope, Boolean AutoSelectComponents, Boolean PropagateFeatureToParts, Int32 T0, Double StartOffset, Boolean FlipStartOffset)` → Feature
- `FeatureCut4(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean NormalCut, Boolean UseFeatScope, Boolean UseAutoSelect, Boolean AssemblyFeatureScope, Boolean AutoSelectComponents, Boolean PropagateFeatureToParts, Int32 T0, Double StartOffset, Boolean FlipStartOffset, Boolean OptimizeGeometry)` → Feature
- `FeatureChainPattern(Int32 PitchMethod, Boolean FlipDirection, Boolean FillPath, Int32 Number, Double Spacing, Boolean GroupOneFlipPlane, Boolean GroupTwoChain, Boolean GroupTwoFlipPlane, Int32 AlignMethod, Int32 Options)` → Feature
- `FeatureRevolve(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Int32 Options, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSel)` → Feature
- `FeatureRevolve2(Boolean SingleDir, Boolean IsSolid, Boolean IsThin, Boolean IsCut, Boolean ReverseDir, Boolean BothDirectionUpToSameEntity, Int32 Dir1Type, Int32 Dir2Type, Double Dir1Angle, Double Dir2Angle, Boolean OffsetReverse1, Boolean OffsetReverse2, Double OffsetDistance1, Double OffsetDistance2, Int32 ThinType, Double ThinThickness1, Double ThinThickness2, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureRevolveCut(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Int32 Options, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `InsertDeleteBody()` → Feature
- `InsertDeleteBody2(Boolean KeepBodies)` → Feature
- `InsertDeleteHoleForSurface()` → Feature
- `InsertDerivedPattern()` → Feature
- `InsertDerivedPattern2()` → Feature
- `InsertDwgOrDxfFile(String FileName)` → Feature
- `InsertDwgOrDxfFile2(String FileName, Object DxfDwgImportData)` → Feature
- `InsertEdgeMerge(Double Angular_tolerance, Double Edge_length_tolerance)` → Feature
- `InsertEndCapFeature(Double Depth, Boolean BIsGivenOffset, Boolean BIsChamfer, Double OffsetValue, Double WallThicknessRatio, Double ChamferValue)` → Feature
- `InsertCutSwept5(Boolean Propagate, Boolean Alignment, Int32 TwistCtrlOption, Boolean KeepTangency, Boolean BAdvancedSmoothing, Int32 StartMatchingType, Int32 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int32 ThinType, Int32 PathAlign, Boolean UseFeatScope, Boolean UseAutoSelect, Double TwistAngle, Boolean BMergeSmoothFaces, Boolean AssemblyFeatureScope, Boolean AutoSelectComponents, Boolean PropagateFeatureToParts, Boolean CircularProfile, Double CircularProfileDiameter, Int32 Direction)` → Feature
- `InsertEndCapFeature2(Double Depth, Boolean BIsGivenOffset, Boolean BIsChamfer, Double OffsetValue, Double WallThicknessRatio, Double ChamferValue, Object Faces)` → Feature
- `InsertFeatureChamfer(Int32 Options, Int32 ChamferType, Double Width, Double Angle, Double OtherDist, Double VertexChamDist1, Double VertexChamDist2, Double VertexChamDist3)` → Feature
- `InsertFeatureLock()` → Feature
- `InsertFeatureTreeFolder()` → Boolean
- `InsertFeatureTreeFolder2(Int32 Type)` → Feature
- `InsertFilletBeadFeature(Int16 Type1, Double Size1, Double Length1, Double Pitch, Int16 Type2, Double Size2, Double Length2, Int32 Flag, Int32 EdgeNum1, Object DeSelEdge1, Int32 EdgeNum2, Object DeSelEdge2)` → Feature
- `InsertFilletBeadFeature2(Int16 Type1, Double Size1, Double Length1, Int16 PenetrationType1, Double PenetrationValue1, Double Pitch, Int16 Type2, Double Size2, Double Length2, Int16 PenetrationType2, Double PenetrationValue2, Int32 Flag, Int32 EdgeNum1, Object DeSelEdge1, Int32 EdgeNum2, Object DeSelEdge2)` → Feature
- `InsertFilletBeadFeature3(Int16 Type1, Double Size1, Double Length1, Int16 PenetrationType1, Double PenetrationValue1, Double Pitch, Int16 Type2, Double Size2, Double Length2, Int16 PenetrationType2, Double PenetrationValue2, Int32 Flag, Int32 EdgeNum1, Object DeSelEdge1, Int32 EdgeNum2, Object DeSelEdge2, Object FaceSet1, Object FaceSet2)` → Feature
- `InsertFillSurface(Int32 Resolution)` → Feature
- `InsertFillSurface2(Int32 Resolutions, Int32 Options, Object VPatchBoundaries, Object VCurvatureControlType, Object VFaces, Object VConstraintCurves)` → Feature
- `InsertEndCapFeature3(Double Depth, Boolean BIsGivenOffset, Boolean BIsChamfer, Double OffsetValue, Double WallThicknessRatio, Double ChamferValue, Boolean BIsCornerTreatment, Double DepthOffset, Boolean BIsReverse, Int32 BIsEndCapInward)` → Feature
- `SetFreeformCurveData(Int16 Direction, Double CurveParameter, Double Tangent0X, Double Tangent0Y, Double Tangent0Z, Double Tangent1X, Double Tangent1Y, Double Tangent1Z)` → Void
- `InsertCutSwept4(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean BAdvancedSmoothing, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Int16 PathAlign, Boolean UseFeatScope, Boolean UseAutoSelect, Double TwistAngle, Boolean BMergeSmoothFaces, Boolean AssemblyFeatureScope, Boolean AutoSelectComponents, Boolean PropagateFeatureToParts)` → Feature
- `InsertCutSwept2(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Int16 PathAlign, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureRevolveCut2(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Int32 Options, Boolean UseFeatScope, Boolean UseAutoSelect, Boolean AssemblyFeatureScope, Boolean AutoSelectComponents, Boolean PropagateFeatureToParts)` → Feature
- `FeatureRevolveThin(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Double Thickness1, Double Thickness2, Int32 ReverseThinDir, Boolean Merge, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureRevolveThinCut(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Double Thickness1, Double Thickness2, Int32 ReverseThinDir, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `FeatureSketchDrivenPattern(Boolean UseCentroid, Boolean BGeomPatt)` → Feature
- `InsertCenterOfMass()` → Feature
- `InsertCenterOfMassReferencePoint()` → Feature
- `InsertCombineFeature(Int32 OperationType, Body2 MainBody, Object ToolVar)` → Feature
- `InsertConnectionPoint(Int32 Type, Int32 SubType, Boolean ReverseDirection, Double Diameter, Double StubLength, Double MinimumStraight, Double EndLengthAdjustment, Double ConductorSplitLength, String SchematicPinID, Double CableWidth, Double CableThickness, Boolean SwitchPin1Position, String SpecificationFieldName, String SpecificationValue)` → Boolean
- `InsertConvertToSheetMetal(Double Thickness, Boolean ReverseThickDir, Boolean FindBends, Double Radius, Double Gap, Int32 ReliefType, Double ReliefRatio)` → Boolean
- `InsertCutSwept3(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean BAdvancedSmoothing, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Int16 PathAlign, Boolean UseFeatScope, Boolean UseAutoSelect, Double TwistAngle, Boolean BMergeSmoothFaces)` → Feature
- `InsertConvertToSheetMetal2(Double Thickness, Boolean ReverseThickDir, Boolean FindBends, Double Radius, Double Gap, Int32 ReliefType, Double ReliefRatio, Int32 OverlapType, Double OverlapRatio, Boolean KeepBody)` → Boolean
- `InsertCosmeticThread(Int16 Type, Double Depth, Double Length, String Note)` → String
- `InsertCosmeticThread2(Int16 Type, Double Depth, Double Length, String Note)` → Feature
- `InsertCosmeticThread3(Int32 Standard, String StandardType, String Size, Double Diameter, Int32 EndType, Double Depth, String Note)` → Feature
- `InsertCosmeticWeldBead(Double WeldSize)` → Feature
- `InsertCosmeticWeldBead2(Int32 WeldMode, Object WeldFromFaceOrEdgeSet, Object WeldToFaceOrEdgeSet, Double WeldSize)` → Object
- `InsertCrossBreak(Double Angle, Double Radius)` → Feature
- `InsertCutBlend(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `InsertCutSurface(Boolean Flip, Int32 KeepPieceIndex, Boolean UseFeatScope, Boolean UseAutoSelect, Object Bodies, Int32& Error)` → Feature
- `InsertCutSwept(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType, Boolean UseFeatScope, Boolean UseAutoSelect)` → Feature
- `InsertCoordinateSystem(Boolean XFlippedIn, Boolean YFlippedIn, Boolean ZFlippedIn)` → Feature
- `SetFreeformPointData(Int16 Direction, Double CurveParameter, Double ParameterOnCurve, Double XOffset, Double YOffset, Double ZOffset)` → Void

### `IModelDoc2`　（共 797 个方法，其中几何类 198 个）

- `Create3PointArc(Double P1x, Double P1y, Double P1z, Double P2x, Double P2y, Double P2z, Double P3x, Double P3y, Double P3z)` → Boolean
- `InsertFamilyTableNew()` → Void
- `InsertFamilyTableOpen(String FileName)` → Boolean
- `InsertFeatureReplaceFace()` → Void
- `InsertFeatureShell(Double Thickness, Boolean Outward)` → Void
- `InsertFeatureShellAddThickness(Double Thickness)` → Void
- `InsertFramePoint(Double Xx, Double Yy, Double Zz)` → Void
- `InsertGtol()` → Object
- `InsertHatchedFace()` → Void
- `InsertHelix(Boolean Reversed, Boolean Clockwised, Boolean Tapered, Boolean Outward, Int32 Helixdef, Double Height, Double Pitch, Double Revolution, Double TaperAngle, Double Startangle)` → Void
- `InsertFamilyTableEdit()` → Void
- `InsertLibraryFeature(String LibFeatPartNameIn)` → Void
- `InsertLoftRefSurface2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertMacroFeature(String CmdFile, String CmdModule, String CmdProcedure, Object ParamNames, Object ParamTypes, Object ParamValues, String PmFile, String PmModule, String PmProcedure)` → Object
- `InsertMfDraft(Double Angle, Boolean FlipDir, Boolean IsEdgeDraft, Int32 PropType)` → Void
- `InsertMfDraft2(Double Angle, Boolean FlipDir, Boolean IsEdgeDraft, Int32 PropType, Boolean StepDraft)` → Void
- `InsertMidSurfaceExt(Double Placement, Boolean KnitFlag)` → Object
- `InsertNewNote3(String UpperText, Boolean NoLeader, Boolean BentLeader, Int16 ArrowStyle, Int16 LeaderSide, Double Angle, Int16 BalloonStyle, Int16 BalloonFit, Boolean SmartArrow)` → Void
- `InsertNote(String Text)` → Object
- `InsertObject()` → Void
- `InsertObjectFromFile(String FilePath, Boolean CreateLink, Double Xx, Double Yy, Double Zz)` → Boolean
- `InsertLoftRefSurface(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertExtendSurface(Boolean ExtendLinear, Int32 EndCondition, Double Distance)` → Void
- `InsertDome(Double Height, Boolean ReverseDir, Boolean DoEllipticSurface)` → Void
- `InsertDeleteHole()` → Void
- `InsertCompositeCurve()` → Boolean
- `InsertConnectionPoint()` → Void
- `InsertCoordinateSystem(Boolean XFlippedIn, Boolean YFlippedIn, Boolean ZFlippedIn)` → Boolean
- `InsertCosmeticThread(Int16 Type, Double Depth, Double Length, String Note)` → Void
- `InsertCurveFile(String FileName)` → Boolean
- `InsertCurveFileBegin()` → Void
- `InsertCurveFileEnd()` → Boolean
- `InsertCurveFilePoint(Double X, Double Y, Double Z)` → Boolean
- `InsertCutBlend(Boolean Closed)` → Void
- `InsertCutBlend2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertCutBlend3(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertCutBlend4(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType)` → Void
- `InsertCutSurface(Boolean Flip, Int32 KeepPieceIndex)` → Void
- `InsertCutSwept(Boolean Propagate, Boolean Alignment, Boolean KeepNormalConstant)` → Void
- `InsertCutSwept2(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertCutSwept3(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertCutSwept4(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType)` → Void
- `InsertDatumTag2()` → Object
- `InsertDatumTargetSymbol(String Datum1, String Datum2, String Datum3, Int16 AreaStyle, Boolean AreaOutside, Double Value1, Double Value2, String ValueStr1, String ValueStr2, Boolean ArrowsSmart, Int16 ArrowStyle, Int16 LeaderLineStyle, Boolean LeaderBent, Boolean ShowArea, Boolean ShowSymbol)` → Boolean
- `InsertDeleteFace()` → Void
- `InsertDeleteFace2(Int32 Refill)` → Boolean
- `InsertOffsetSurface(Double Thickness, Boolean Reverse)` → Void
- `InsertPlanarRefSurface()` → Boolean
- `InsertPoint()` → Void
- `InsertProjectedSketch()` → Void
- `InsertSheetMetalHem(Int32 Type, Int32 Position, Boolean Reverse, Double DLength, Double DGap, Double DAngle, Double DRad, Double DMiterGap)` → Void
- `InsertSheetMetalJog(Double Angle, Double Radius, Double OffsetDist, Boolean FlipDir, Boolean FixProjLen, Int16 DimPos, Int16 BendPos)` → Void
- `InsertSheetMetalMiterFlange(Boolean UseReliefRatio, Boolean UseDefaultGap, Boolean UseAutoRelief, Double GlobalRadius, Double RipGap, Double AutoReliefRatio, Double AutoReliefWidth, Double AutoReliefDepth, Int32 ReliefType, Int32 RipLocation, Boolean TrimSideBends)` → Void
- `InsertSheetMetalUnfold()` → Void
- `InsertSketch()` → Void
- `InsertSketch2(Boolean UpdateEditRebuild)` → Void
- `InsertSketchForEdgeFlange(Object FlangeEdge, Double DAngle, Boolean FlipDir)` → Object
- `InsertSketchPicture(String FileName)` → Boolean
- `InsertSketchPictureData(Int16 Width, Int16 Height, Int32 PDataIn)` → Void
- `InsertSketchPictureDatax64(Int32 Width, Int32 Height, Int64 PDataIn)` → Void
- `InsertSketchText(Double Ptx, Double Pty, Double Ptz, String Text, Int32 Alignment, Int32 FlipDirection, Int32 HorizontalMirror, Int32 WidthFactor, Int32 SpaceBetweenChars)` → Object
- `InsertSplinePoint(Double X, Double Y, Double Z)` → Void
- `InsertSplitLineProject(Boolean IsDirectional, Boolean FlipDir)` → Void
  - ✅ 2026-12-13 实机：选择集必须 草图 `Mark=4` + 面 `Mark=1`；面用 `face.Select2(True,1)` 会返回 False，须走 `Extension.SelectByRay(..., 第10参=1)`。无返回值，用面数增量+`GetLastFeatureAdded` 自证（箱体 6→7 面，体积不变；特征类型 `PLine`）。
- `InsertSplitLineSil()` → Void
- `InsertStackedBalloon(Int32 Style, Int32 Size, Int32 UpperTextStyle, String UpperText, Int32 LowerTextStyle, String LowerText)` → Note
- `InsertSurfaceFinishSymbol2(Int32 SymType, Int32 LeaderType, Double LocX, Double LocY, Double LocZ, Int32 LaySymbol, Int32 ArrowType, String MachAllowance, String OtherVals, String ProdMethod, String SampleLen, String MaxRoughness, String MinRoughness, String RoughnessSpacing)` → Boolean
- `InsertSweepRefSurface(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertSweepRefSurface2(Boolean Propagate, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertTangencySurface(Boolean OneSide, Boolean IsFlip)` → Void
- `InsertWeldSymbol2(String Dim1, String Symbol, String Dim2, Boolean Symmetric, Boolean FieldWeld, Boolean ShowOtherSide, Boolean DashOnTop, Boolean Peripheral, Boolean HasProcess, String ProcessValue)` → Void
- `InsertWeldSymbol3()` → Object
- `InsertSheetMetalFold()` → Void
- `InsertBOMBalloon2(Int32 Style, Int32 Size, Int32 UpperTextStyle, String UpperText, Int32 LowerTextStyle, String LowerText)` → Object
- `InsertSheetMetalEdgeFlange(Object FlangeEdge, Object SketchFeat, Int32 BooleanOptions, Double DAngle, Double DRadius, Int32 BendPosition, Double DOffsetDist, Int32 ReliefType, Double DReliefRatio, Double DReliefWidth, Double DReliefDepth)` → Object
- `InsertSheetMetalBreakCorner(Int32 Type, Double Distance)` → Void
- `InsertProjectedSketch2(Int32 Reverse)` → Object
  - ✅ 2026-12-13 实机：两草图求交可用（草图 Mark=0 依次追加），返回对象的名字是「曲线1」、类型是 **`RefCurve`**（不是 `ProjectedCurve`）。草图会被"占用"，同一张草图第二次投影报 `SELECT_FAILED`。API 文档标 Obsolete，SW2024 COM 仍可调。
- `InsertProtrusionBlend(Boolean Closed)` → Void
- `InsertProtrusionBlend2(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertProtrusionBlend3(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertProtrusionBlend4(Boolean Closed, Boolean KeepTangency, Boolean ForceNonRational, Double TessToleranceFactor, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType)` → Void
- `InsertProtrusionSwept(Boolean Propagate, Boolean Alignment, Boolean KeepNormalConstant)` → Void
- `InsertProtrusionSwept2(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational)` → Void
- `InsertProtrusionSwept3(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType)` → Void
- `InsertProtrusionSwept4(Boolean Propagate, Boolean Alignment, Int16 TwistCtrlOption, Boolean KeepTangency, Boolean ForceNonRational, Int16 StartMatchingType, Int16 EndMatchingType, Boolean IsThinBody, Double Thickness1, Double Thickness2, Int16 ThinType)` → Void
- `InsertRadiateSurface(Double Distance, Boolean FlipDir, Boolean TangentPropagate)` → Void
- `InsertRefPoint()` → Boolean
- `InsertRevolvedRefSurface(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType)` → Void
- `InsertRib(Boolean Is2Sided, Boolean ReverseThicknessDir, Double Thickness, Int32 ReferenceEdgeIndex, Boolean ReverseMaterialDir, Boolean IsDrafted, Boolean DraftOutward, Double DraftAngle)` → Void
- `InsertRib2(Boolean Is2Sided, Boolean ReverseThicknessDir, Double Thickness, Int32 ReferenceEdgeIndex, Boolean ReverseMaterialDir, Boolean IsDrafted, Boolean DraftOutward, Double DraftAngle, Boolean IsNormToSketch)` → Void
- `InsertRip(Double Gap)` → Void
- `InsertRoutePoint()` → Void
- `InsertScale(Double ScaleFactor_x, Double ScaleFactor_y, Double ScaleFactor_z, Boolean IsUniform, Int32 ScaleType)` → Void
- `InsertSewRefSurface()` → Void
- `InsertShape(Int32 PressureOn, Int32 TangentsOn, Double PressureGain, Double TangentGain, Double CurveSpringGain, Double Alpha, Double Beta, Double Gamma, Double Delta, Int32 Degree, Int32 Split, Int32 Tuning)` → Int32
- `InsertSheetMetal3dBend(Double Angle, Double Radius, Boolean FlipDir, Int16 BendPos)` → Void
- `InsertSheetMetalBaseFlange(Double Thickness, Boolean ThickenDir, Double Radius, Double ExtrudeDist1, Double ExtrudeDist2, Boolean FlipExtruDir, Int32 EndCondition1, Int32 EndCondition2, Int32 DirToUse)` → Void
- `InsertSheetMetalClosedCorner()` → Void
- `InsertBOMBalloon()` → Void
- `InsertBkgImage(String NewName)` → Void
- `InsertBendTableOpen(String FileName)` → Boolean
- `CreateLine(Object P1, Object P2)` → Boolean
- `CreateLine2(Double P1x, Double P1y, Double P1z, Double P2x, Double P2y, Double P2z)` → Object
- `CreateLinearSketchStepAndRepeat(Int32 NumX, Int32 NumY, Double SpacingX, Double SpacingY, Double AngleX, Double AngleY, String DeleteInstances)` → Boolean
- `CreateLineDB(Double Sx, Double Sy, Double Sz, Double Ex, Double Ey, Double Ez)` → Boolean
- `CreateLineVB(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → Void
- `CreatePlaneAtAngle(Double Val, Boolean FlipDir)` → Void
- `CreatePlaneAtAngle2(Double Val, Boolean FlipDir)` → Object
- `CreatePlaneAtAngle3(Double Val, Boolean FlipDir, Boolean AutoSize)` → Object
- `CreatePlaneAtOffset(Double Val, Boolean FlipDir)` → Void
- `CreatePlaneAtOffset2(Double Val, Boolean FlipDir)` → Object
- `CreatePlaneAtOffset3(Double Val, Boolean FlipDir, Boolean AutoSize)` → Object
- `CreatePlaneAtSurface(Int32 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle)` → Void
- `CreatePlaneAtSurface2(Int32 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle)` → Object
- `CreatePlaneAtSurface3(Int16 InterIndex, Boolean ProjOpt, Boolean ReverseDir, Boolean NormalPlane, Double Angle, Boolean AutoSize)` → Object
- `CreatePlaneFixed(Object P1, Object P2, Object P3, Boolean UseGlobal)` → Boolean
- `CreatePlaneFixed2(Object P1, Object P2, Object P3, Boolean UseGlobal)` → Object
- `CreatePlanePerCurveAndPassPoint(Boolean OrigAtCurve)` → Void
- `CreatePlanePerCurveAndPassPoint2(Boolean OrigAtCurve)` → Object
- `CreatePlanePerCurveAndPassPoint3(Boolean OrigAtCurve, Boolean AutoSize)` → Object
- `CreatePlaneThru3Points()` → Void
- `CreatePlaneThru3Points2()` → Object
- `CreateGroup()` → Void
- `CreatePlaneThru3Points3(Boolean AutoSize)` → Object
- `CreateFeatureMgrView3(Int32& Bitmap, String ToolTip, Int32 WhichPane)` → Object
- `CreateFeatureMgrView(Int32& Bitmap)` → Object
- `CreateArc(Object P1, Object P2, Object P3, Int16 Dir)` → Boolean
- `CreateArc2(Double XC, Double YC, Double Zc, Double Xp1, Double Yp1, Double Zp1, Double Xp2, Double Yp2, Double Zp2, Int16 Direction)` → Object
- `CreateArcByCenter(Double P1x, Double P1y, Double P1z, Double P2x, Double P2y, Double P2z, Double P3x, Double P3y, Double P3z)` → Boolean
- `CreateArcDB(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2, Double X3, Double Y3, Double Z3, Int16 Dir)` → Boolean
- `CreateArcVB(Double P1x, Double P1y, Double P1z, Double P2x, Double P2y, Double P2z, Double P3x, Double P3y, Double P3z, Int16 Dir)` → Void
- `CreateCenterLine(Object P1, Object P2)` → Boolean
- `CreateCenterLineVB(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → Void
- `CreateCircle(Double P1x, Double P1y, Double P1z, Double P2x, Double P2y, Double P2z)` → Boolean
- `CreateCircle2(Double XC, Double YC, Double Zc, Double Xp, Double Yp, Double Zp)` → Object
- `CreateCircleByRadius(Object P1, Double Radius)` → Boolean
- `CreateCircleByRadius2(Double XC, Double YC, Double Zc, Double Radius)` → Object
- `CreateCircleDB(Double Cx, Double Cy, Double Cz, Double Radius)` → Boolean
- `CreateCircleVB(Double P1x, Double P1y, Double P1z, Double Radius)` → Void
- `CreateCircularSketchStepAndRepeat(Double ArcRadius, Double ArcAngle, Int32 PatternNum, Double PatternSpacing, Boolean PatternRotate, String DeleteInstances)` → Boolean
- `CreateClippedSplines(Object ParamsIn, Double X1, Double Y1, Double X2, Double Y2)` → Object
- `CreateEllipse(Object Center, Object Major, Object Minor)` → Boolean
- `CreateEllipse2(Double CenterX, Double CenterY, Double CenterZ, Double MajorX, Double MajorY, Double MajorZ, Double MinorX, Double MinorY, Double MinorZ)` → Object
- `CreateEllipseVB(Double CenterX, Double CenterY, Double CenterZ, Double MajorX, Double MajorY, Double MajorZ, Double MinorX, Double MinorY, Double MinorZ)` → Boolean
- `CreateEllipticalArc2(Double CenterX, Double CenterY, Double CenterZ, Double MajorX, Double MajorY, Double MajorZ, Double MinorX, Double MinorY, Double MinorZ, Double StartX, Double StartY, Double StartZ, Double EndX, Double EndY, Double EndZ)` → Object
- `CreateEllipticalArcByCenter(Object Center, Object Major, Object Minor, Object Start, Object End)` → Boolean
- `CreateEllipticalArcByCenterVB(Double CenterX, Double CenterY, Double CenterZ, Double MajorX, Double MajorY, Double MajorZ, Double MinorX, Double MinorY, Double MinorZ, Double StartX, Double StartY, Double StartZ, Double EndX, Double EndY, Double EndZ)` → Boolean
- `CreateFeatureMgrView2(Int32& Bitmap, String ToolTip)` → Object
- `PostTrimSurface(Boolean BSewSurfaceIn)` → Void
- `CreatePlaneThruLineAndPt(Boolean AutoSize)` → Object
- `CreatePoint(Double PointX, Double PointY, Double PointZ)` → Boolean
- `FeatureCutThin(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad)` → Void
- `FeatureCutThin2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad)` → Void
- `FeatureExtruRefSurface(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2)` → Void
- `FeatureExtruRefSurface2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2)` → Void
- `FeatureFillet(Double R1, Boolean Propagate, Boolean Ftyp, Boolean VarRadTyp, Int32 OverflowType)` → Void
- `FeatureFillet2(Double R1, Boolean Propagate, Boolean Ftyp, Boolean VarRadTyp, Int32 OverflowType, Int32 NRadii, Object Radii)` → Int32
- `FeatureFillet3(Double R1, Boolean Propagate, Int32 Ftyp, Boolean VarRadTyp, Int32 OverflowType, Int32 NRadii, Object Radii, Boolean UseHelpPoint, Boolean UseTangentHoldLine)` → Int32
- `FeatureFillet4(Double R1, Boolean Propagate, Boolean UniformRadius, Int32 Ftyp, Boolean VarRadTyp, Int32 OverflowType, Int32 NRadii, Object Radii, Boolean UseHelpPoint, Boolean UseTangentHoldLine, Boolean CornerType, Int32 SetbackDistCount, Object SetBackDistances)` → Int32
- `FeatureFillet5(Int32 Options, Double R1, Int32 Ftyp, Int32 OverflowType, Object Radii, Object SetBackDistances, Object PointRadiusArray)` → Int32
- `FeatureLinearPattern(Int32 Num1, Double Spacing1, Int32 Num2, Double Spacing2, Boolean FlipDir1, Boolean FlipDir2, String DName1, String DName2)` → Void
- `FeatureReferenceCurve(Int32 NumOfCurves, Object BaseCurves, Boolean Merge, String FromFileName, Int32& ErrorCode)` → Object
- `FeatureRevolve2(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Int32 Options)` → Int32
- `FeatureRevolveCut2(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Int32 Options)` → Int32
- `FeatureSketchDrivenPattern(Boolean UseCentroid)` → Void
- `Insert3DSketch()` → Void
- `Insert3DSketch2(Boolean UpdateEditRebuild)` → Void
- `Insert3DSplineCurve(Boolean CurveClosed)` → Void
- `InsertAxis()` → Boolean
- `InsertAxis2(Boolean AutoSize)` → Boolean
- `InsertBendTableEdit()` → Void
- `InsertBendTableNew(String FileName, String Units, String Type)` → Boolean
- `FeatureCutThicken2(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume)` → Void
- `CreatePlaneThruPtParallelToPlane(Boolean AutoSize)` → Object
- `FeatureCutThicken(Double Thickness, Int32 Direction, Int32 FaceIndex)` → Void
- `FeatureCut4(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Int32 KeepPieceIndex, Boolean NormalCut)` → Void
- `CreatePoint2(Double PointX, Double PointY, Double PointZ)` → Object
- `CreatePointDB(Double X, Double Y, Double Z)` → Boolean
- `CreateSpline(Object PointData)` → Object
- `CreateSplineByEqnParams(Object ParamsIn)` → Object
- `CreateSplinesByEqnParams(Object ParamsIn)` → Object
- `CreateTangentArc(Double P1x, Double P1y, Double P1z, Double P2x, Double P2y, Double P2z)` → Boolean
- `CreateTangentArc2(Double P1x, Double P1y, Double P1z, Double P2x, Double P2y, Double P2z, Int32 ArcTypeIn)` → Boolean
- `FeatureBoss(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2)` → Void
- `FeatureBoss2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2)` → Void
- `FeatureBossThicken(Double Thickness, Int32 Direction, Int32 FaceIndex)` → Void
- `FeatureBossThicken2(Double Thickness, Int32 Direction, Int32 FaceIndex, Boolean FillVolume)` → Void
- `FeatureBossThin(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad)` → Void
- `FeatureBossThin2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad)` → Void
- `FeatureByPositionReverse(Int32 Num)` → Object
- `FeatureChamfer(Double Width, Double Angle, Boolean Flip)` → Void
- `FeatureChamferType(Int16 ChamferType, Double Width, Double Angle, Boolean Flip, Double OtherDist, Double VertexChamDist1, Double VertexChamDist2, Double VertexChamDist3)` → Void
- `FeatureCirPattern(Int32 Num, Double Spacing, Boolean FlipDir, String DName)` → Void
- `FeatureCurvePattern(Int32 Num1, Double Spacing1, Int32 Num2, Double Spacing2, Boolean FlipDir1, Boolean FlipDir2, Boolean EqualSpacing1, Boolean EqualSpacing2, Boolean UseCentroid, Boolean AlignToSeed, Boolean OffsetCurve, Boolean PatternSeedOnly)` → Void
- `FeatureCut(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2)` → Void
- `FeatureCut2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Int32 KeepPieceIndex)` → Void
- `FeatureCut3(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Int32 KeepPieceIndex)` → Void
- `FeatureCut5(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Int32 KeepPieceIndex, Boolean NormalCut)` → Void
- `PreTrimSurface(Boolean BMutualTrimIn)` → Void

### `IModelDocExtension`　（共 354 个方法，其中几何类 39 个）

- `Create3DBoundingBox()` → Void
- `InsertBomTable(String TemplateName, Int32 X, Int32 Y, Int32 BomType, String ConfigurationName)` → BomTableAnnotation
- `InsertBomTable2(String TemplateName, Int32 X, Int32 Y, Int32 BomType, String ConfigurationName, Boolean Hidden)` → BomTableAnnotation
- `InsertBomTable3(String TemplateName, Int32 X, Int32 Y, Int32 BomType, String ConfigurationName, Boolean Hidden, Int32 IndentedNumberingType, Boolean DetailedCutList)` → BomTableAnnotation
- `InsertBomTable4(String TemplateName, Int32 X, Int32 Y, Int32 BomType, String ConfigurationName, Boolean Hidden, Int32 IndentedNumberingType, Boolean DetailedCutList, Boolean DissolvePartLevelRows)` → Object
- `InsertCamera()` → Camera
- `InsertChainDimensions(Object Entities)` → Object
- `InsertDatumTargetSymbol2(String Datum1, String Datum2, String Datum3, Int16 AreaStyle, Boolean AreaOutside, Double Value1, Double Value2, String ValueStr1, String ValueStr2, Boolean ArrowsSmart, Int16 ArrowStyle, Int16 LeaderLineStyle, Boolean LeaderBent, Boolean ShowArea, Boolean ShowSymbol)` → DatumTargetSym
- `InsertBOMBalloon2(BalloonOptions BalloonOptions)` → Note
- `InsertDatumTargetSymbol3(String Datum1, String Datum2, String Datum3, Int32 AreaStyle, Boolean AreaOutside, Double Value1, Double Value2, String ValueStr1, String ValueStr2, Boolean ArrowsSmart, Int32 ArrowStyle, Int32 LeaderLineStyle, Boolean LeaderBent, Boolean ShowArea, Boolean ShowSymbol, Int32 MoveableDatumStyle)` → DatumTargetSym
- `InsertDwgOrDxfFile(String FileName)` → Boolean
- `InsertGeneralTableAnnotation(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, String TableTemplate, Int32 Rows, Int32 Columns)` → TableAnnotation
- `InsertGeneralToleranceTableAnnotation(String TemplateName, Int32 X, Int32 Y)` → GeneralToleranceTableAnnotation
- `InsertObjectFromFile(String FilePath, Boolean CreateLink, Int32 Aspect, Double XPos, Double YPos, Double ZPos)` → SwOLEObject
- `InsertScene(String SceneDefinitionFile)` → Boolean
- `InsertStackedBalloon(Int32 Style, Int32 Size, Int32 UpperTextStyle, String UpperText, Int32 LowerTextStyle, String LowerText, Double CustomSize, Boolean ShowQuantity, Int16 QuantityPlacement, String QuantityDenotationText)` → Note
- `InsertStackedBalloon2(StackedBalloonOptions BalloonOptions)` → Note
- `InsertDeleteFace(Int32 Option)` → Boolean
- `InsertSurfaceFinishSymbol3(Int32 SymType, Int32 LeaderType, Double LocX, Double LocY, Double LocZ, Int32 LaySymbol, Int32 ArrowType, String MachAllowance, String OtherVals, String ProdMethod, String SampleLen, String MaxRoughness, String MinRoughness, String RoughnessSpacing)` → SFSymbol
- `InsertBOMBalloon(Int32 Style, Int32 Size, Int32 UpperTextStyle, String UpperText, Int32 LowerTextStyle, String LowerText, Double CustomSize, Boolean ShowQuantity, Int16 QuantityPlacement, String QuantityDenotationText)` → Object
- `InsertAnnotationView(Int32 AnnotationViewingDirection, Object DirectionReference, Boolean FlipDirection, Object HorizontalDirectionReference, Int32 AngleMadeWithHorizontal)` → AnnotationView
- `CreateAdvancedHoleElementData(Int32 ElmType)` → Object
- `CreateBalloonOptions()` → BalloonOptions
- `CreateCallout(Int32 NumberOfRows, Object Handler)` → Callout
- `CreateDecal()` → Decal
- `CreateMassProperty()` → MassProperty
- `CreateMassProperty2()` → Object
- `CreateMeasure()` → Measure
- `InsertAttachment(String FileName, Boolean Linked)` → Boolean
- `CreateOLEObject(Int32 Aspect, Object Position, Object Buffer, Int32& ErrorCode)` → SwOLEObject
- `CreatePresentation2(String PathName, String ThemeXML, Int32 Options, Object NamedViewArray, Object TextNameArray, Object TextArray)` → Void
- `CreateRenderMaterial(String PathName)` → RenderMaterial
- `CreateStackedBalloonOptions()` → StackedBalloonOptions
- `CreateStructureSystem(Object PrimaryMembersData, Object SecondaryMembersData)` → Feature
- `CreateStructureSystemMemberData(Int32 MemberType)` → Object
- `CreateTexture(String MatName, Double Scale, Double Angle, Boolean Blend)` → Texture
- `InsertAnnotationFavorite(String BstrFileName, Double X, Double Y, Double Z)` → Annotation
- `CreatePresentation(String PathName, String ThemeXML, Int32 Options, Object TextNameArray, Object TextArray, Object TextureArray)` → Boolean
- `InsertTitleBlockTable(String TemplateName, Int32 X, Int32 Y)` → TitleBlockTableAnnotation

### `ISketchManager`　（共 99 个方法，其中几何类 43 个）

- `Create3PointArc(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2, Double X3, Double Y3, Double Z3)` → SketchSegment
- `CreatePoint(Double X, Double Y, Double Z)` → SketchPoint
- `CreatePolygon(Double XC, Double YC, Double Zc, Double Xp, Double Yp, Double Zp, Int32 Sides, Boolean Inscribed)` → Object
- `CreateRegionHatch(Double X, Double Y, Double Z, Double Angle, Double Scale, Int32 Color, String Hatchname, String Layername)` → SketchHatch
- `CreateSketchBelt(Double Length, Double Thickness, Int32 Engage, Int32 PulleyCount, Int32 Side1, Int32 Side2, Int32 Side3, Int32 Side4, Int32 Side5, Int32 Side6, Int32 Side7, Int32 Side8, Int32 Side9, Int32 Side10, Int32 Side11, Int32 Side12)` → Boolean
- `CreateSketchPlane(Int32 Relation1, Int32 Relation2, Int32 Relation3)` → Boolean
- `CreateSketchSlot(Int32 SlotCreationType, Int32 SlotLengthType, Double Width, Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2, Double X3, Double Y3, Double Z3, Int32 CenterArcDirection, Boolean AddDimension)` → SketchSlot
- `CreateSpline(Object PointData)` → SketchSegment
- `CreateSpline2(Object PointData, Boolean SimulateNaturalEnds)` → SketchSegment
- `CreateParallelogram(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2, Double X3, Double Y3, Double Z3)` → Object
- `CreateSpline3(Object PointData, Object Surfs, Object Direction, Boolean SimulateNaturalEnds, Object& Status)` → Object
- `CreateSplineParamData()` → SplineParamData
- `CreateSplinesByEqnParams(Object Parameters)` → Object
- `CreateSplinesByEqnParams2(SplineParamData ParamData)` → Object
- `CreateTangentArc(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2, Int32 ArcType)` → SketchSegment
- `Insert3DSketch(Boolean UpdateEditRebuild)` → Void
- `InsertExplodeLineSketch()` → Boolean
- `InsertSketch(Boolean UpdateEditRebuild)` → Void
- `InsertSketchBlockInstance(SketchBlockDefinition BlockDef, MathPoint Position, Double Scale, Double Angle)` → SketchBlockInstance
- `CreateSplineByEqnParams(Object Parameters)` → SketchSegment
- `InsertSketchPicture(String FileName)` → SketchPicture
- `CreateParabola(Double XFocus, Double YFocus, Double ZFocus, Double XApex, Double YApex, Double ZApex, Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → SketchSegment
- `CreateLine(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → SketchSegment
- `Create3PointCenterRectangle(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2, Double X3, Double Y3, Double Z3)` → Object
- `Create3PointCornerRectangle(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2, Double X3, Double Y3, Double Z3)` → Object
- `CreateArc(Double XC, Double YC, Double Zc, Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2, Int16 Direction)` → SketchSegment
- `CreateBoundaryHatch(Double Angle, Double Scale, Int32 Color, String Hatchname, String Layername)` → Object
- `CreateCenterLine(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → SketchSegment
- `CreateCenterRectangle(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → Object
- `CreateChamfer(Int32 Type, Double Distance, Double AngleORdist)` → SketchSegment
- `CreateCircle(Double XC, Double YC, Double Zc, Double Xp, Double Yp, Double Zp)` → SketchSegment
- `CreateLinearSketchStepAndRepeat(Int32 NumX, Int32 NumY, Double SpacingX, Double SpacingY, Double AngleX, Double AngleY, String DeleteInstances, Boolean XSpacingDim, Boolean YSpacingDim, Boolean AngleDim, Boolean CreateNumOfInstancesDimInXDir, Boolean CreateNumOfInstancesDimInYDir)` → Boolean
- `CreateCircleByRadius(Double XC, Double YC, Double Zc, Double Radius)` → SketchSegment
- `CreateConic(Double XFocus, Double YFocus, Double ZFocus, Double XApex, Double YApex, Double ZApex, Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → SketchSegment
- `CreateConstructionGeometry()` → Void
- `CreateCornerRectangle(Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2)` → Object
- `CreateEllipse(Double XC, Double YC, Double Zc, Double XMajor, Double YMajor, Double ZMajor, Double XMinor, Double YMinor, Double ZMinor)` → SketchSegment
- `CreateEllipticalArc(Double XC, Double YC, Double Zc, Double XMajor, Double YMajor, Double ZMajor, Double XMinor, Double YMinor, Double ZMinor, Double X1, Double Y1, Double Z1, Double X2, Double Y2, Double Z2, Int16 Direction)` → SketchSegment
- `CreateEquationSpline(String YExpression, Double RangeStart, Double RangeEnd, Boolean IsAngleRange, Double RotationAngle, Double XOffset, Double YOffset, Boolean LockStart, Boolean LockEnd)` → SketchSpline
- `CreateEquationSpline2(String XExpression, String YExpression, String ZExpression, String RangeStart, String RangeEnd, Boolean IsAngleRange, Double RotationAngle, Double XOffset, Double YOffset, Boolean LockStart, Boolean LockEnd)` → SketchSpline
- `CreateFillet(Double Radius, Int32 ConstrainedCorners)` → SketchSegment
- `CreateCircularSketchStepAndRepeat(Double ArcRadius, Double ArcAngle, Int32 PatternNum, Double PatternSpacing, Boolean PatternRotate, String DeleteInstances, Boolean RadiusDim, Boolean AngleDim, Boolean CreateNumOfInstancesDim)` → Boolean
- `InsertSketchPicture2(String FileName, Boolean HighestResolution)` → SketchPicture

### `ISketch`　（共 108 个方法，其中几何类 1 个）

- `InsertRouteLine(Object ItemsToConnect, Object Reverse, Object AlternatePath, Object AlongXYZ)` → Boolean

### `IPartDoc`　（共 174 个方法，其中几何类 35 个）

- `CreateExplodedView()` → Boolean
- `FeatureRevolveThinCut(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Double Thickness1, Double Thickness2, Int32 ReverseThinDir)` → Void
- `FeatureStock()` → Void
- `FeatureXpert()` → Void
- `InsertBasePart(String FileName)` → Boolean
- `InsertBendNotes(Object FlatPatternFeature)` → Object
- `InsertBends(Double Radius, String UseBendTable, Double UseKfactor, Double UseBendAllowance, Boolean UseAutoRelief, Double OffsetRatio)` → Boolean
- `FeatureRevolveThin2(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Double Thickness1, Double Thickness2, Int32 ReverseThinDir, Boolean Merge)` → Void
- `InsertBends2(Double Radius, String UseBendTable, Double UseKfactor, Double UseBendAllowance, Boolean UseAutoRelief, Double OffsetRatio, Boolean DoFlatten)` → Boolean
- `InsertCombineFeature(Int32 OperationType, Object MainBody, Object ToolVar)` → Boolean
- `InsertImportedFeature(String FileName, Int32& Errors)` → Object
- `InsertMirrorAll()` → Boolean
- `InsertMirrorFeature(Boolean GeometryPattern)` → Boolean
- `InsertPart(String FileName, Boolean ImportPlane, Boolean ImportAxis, Boolean ImportCThread)` → Feature
- `InsertPart2(String FileName, Int32 Options)` → Feature
- `InsertBendTable(Double X, Double Y, String StartValue, String TableTemplate)` → Object
- `InsertPart3(String FileName, Int32 Options, String ConfigurationName)` → Feature
- `FeatureRevolveThin(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Double Thickness1, Double Thickness2, Int32 ReverseThinDir)` → Void
- `FeatureRevolve2(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType, Boolean Merge)` → Void
- `CreateFeatureFromBody(Object Body)` → Object
- `CreateFeatureFromBody2(Object Body, Boolean MakeRefSurface)` → Object
- `CreateFeatureFromBody3(Object Body, Boolean MakeRefSurface, Int32 Options)` → Object
- `CreateNewBody()` → Object
- `CreateSurfaceFeatureFromBody(Object Body, Int32 Options)` → Object
- `FeatureById(Int32 ID)` → Object
- `FeatureRevolveCut(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType)` → Void
- `FeatureByName(String Name)` → Object
- `FeatureExtrusion2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean Merge)` → Void
- `FeatureExtrusion3(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean Merge)` → Void
- `FeatureExtrusionThin(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad)` → Void
- `FeatureExtrusionThin2(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean Merge, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad)` → Void
- `FeatureExtrusionThin3(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2, Boolean TranslateSurface1, Boolean TranslateSurface2, Boolean Merge, Double Thk1, Double Thk2, Double EndThk, Int32 RevThinDir, Int32 CapEnds, Boolean AddBends, Double BendRad)` → Void
- `FeatureRevolve(Double Angle, Boolean ReverseDir, Double Angle2, Int32 RevType)` → Void
- `FeatureExtrusion(Boolean Sd, Boolean Flip, Boolean Dir, Int32 T1, Int32 T2, Double D1, Double D2, Boolean Dchk1, Boolean Dchk2, Boolean Ddir1, Boolean Ddir2, Double Dang1, Double Dang2, Boolean OffsetReverse1, Boolean OffsetReverse2)` → Void
- `InsertStockTurned()` → Void

### `IBody2`　（共 227 个方法，其中几何类 15 个）

- `CreateBaseFeature(Object BodyIn)` → Boolean
- `CreateBlendSurface(Object Surface1, Double Range1, Object Surface2, Double Range2, Object StartVec, Object EndVec, Int32 HaveHelpVec, Object HelpVec, Int32 HaveHelpBox, Object HelpBox)` → Object
- `CreateBodyFromFaces(Int32 NumOfFaces, Object FaceList)` → Object
- `CreateBodyFromSurfaces()` → Boolean
- `CreateBoundedSurface(Boolean UOpt, Boolean VOpt, Object UvParams)` → Boolean
- `CreateBsplineSurface(Object Props, Object UKnots, Object VKnots, Object CtrlPtCoords)` → Object
- `CreateExtrusionSurface(Object ProfileCurve, Object AxisDirection)` → Object
- `CreateNewSurface()` → Object
- `CreateOffsetSurface(Object SurfaceIn, Double Distance)` → Object
- `CreatePlanarSurface(Object VRootPoint, Object VNormal)` → Object
- `CreatePlanarTrimSurfaceDLL(Object Points, Object Normal)` → Boolean
- `CreateRevolutionSurface(Object ProfileCurve, Object AxisPoint, Object AxisDirection, Object ProfileEndPtParams)` → Object
- `CreateRuledSurface(Object Curve1, Object Curve2, Object ApexPoint)` → Object
- `CreateTempBodyFromSurfaces()` → Object
- `CreateTrimmedSurface()` → Boolean

### `IComponent2`　（共 172 个方法，其中几何类 1 个）

- `FeatureByName(String Name)` → Feature

### `IAssemblyDoc`　（共 208 个方法，其中几何类 24 个）

- `CreateExplodedView()` → Boolean
- `InsertNewVirtualPart(Object FaceOrPlaneToSelect, Component2& InsertedComponent)` → Int32
- `InsertNewVirtualAssembly(Component2& InsertedComponent)` → Int32
- `InsertNewPart2(String FilePathIn, Object Face_or_Plane_to_select)` → Int32
- `InsertNewPart()` → Void
- `InsertNewAssembly(String FileName)` → Int32
- `InsertLoadReference(Mate2 Mate)` → MateLoadReference
- `InsertJoin2(Boolean HideParts, Boolean ForceContact)` → Boolean
- `InsertJoin()` → Void
- `InsertImportedComponent(String FileName, Double X, Double Y, Double Z, Object& CompInserted)` → Int32
- `InsertEnvelope(String CompName, String ConfigName, Double X, Double Y, Double Z)` → Component2
- `InsertDerivedPattern()` → Boolean
- `InsertCavity4(Double ScaleFactor_x, Double ScaleFactor_y, Double ScaleFactor_z, Boolean IsUniform, Int32 ScaleType, Int32 KeepPieceIndex)` → Void
- `InsertCavity3(Double ScaleFactor, Int32 ScaleType, Int32 KeepPieceIndex)` → Void
- `InsertCavity2(Double ScaleFactor, Int32 ScaleType)` → Void
- `InsertCavity()` → Void
- `FeatureExtrusion()` → Void
- `FeatureByName(String Name)` → Object
- `CreateSpeedPak(Int32 SpeedPakType)` → Boolean
- `CreateSmartComponent(Component2 ComponentIn, Object RelatedComponents, Object RelatedFeatures, Boolean AutoSizeDiameter, Entity LpMateReference, Object BoundingValues)` → Boolean
- `CreateMateData(Int32 Type)` → Object
- `CreateMate(Object MateData)` → Object
- `InsertWeld(String Type, String Shape, Double TopDelta, Double BottomDelta, Double Radius, String Part)` → Void
- `InsertWeld2(String Type, String Shape, Double TopDelta, Double BottomDelta, Double Radius, String Part, Object TopFaces, Object StopFace, Object ContactFaces)` → Void

### `IView`　（共 483 个方法，其中几何类 19 个）

- `CreateViewArrow(String DrawingViewNameIn, String ArrowNameIn)` → Boolean
- `InsertViewAsBlock(MathPoint InsertionPoint, MathPoint Position)` → Boolean
- `InsertPunchTable(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, String StartValue, String TableTemplate)` → PunchTableAnnotation
- `InsertHoleTable3(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, String StartValue, String Template, Int32 TagOrder, Int32 TagType, Object ManualTags)` → Object
- `InsertHoleTable2(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, String StartValue, String TableTemplate)` → HoleTableAnnotation
- `InsertHoleTable(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, String TableTemplate)` → HoleTableAnnotation
- `InsertCutListPropertyNote(Double X, Double Y, Double Z)` → Void
- `InsertBreak3(Int32 Orientation, Double Position1, Double Position2, Int32 Style, Int32 ShapeIntensity, Boolean BreakSketchBlocks)` → Object
- `InsertWeldmentTable(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, String Configuration, String TableTemplate)` → WeldmentCutListAnnotation
- `InsertBreak2(Int32 Orientation, Double Position1, Double Position2, Int32 Style, Int32 ShapeIntensity)` → BreakLine
- `InsertBomTable5(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, Int32 BomType, String Configuration, String TableTemplate, Boolean Hidden, Int32 IndentedNumberingType, Boolean DetailedCutList, Boolean DissolvePartLevelRows)` → Object
- `InsertBomTable4(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, Int32 BomType, String Configuration, String TableTemplate, Boolean Hidden, Int32 IndentedNumberingType, Boolean DetailedCutList)` → BomTableAnnotation
- `InsertBomTable3(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, Int32 BomType, String Configuration, String TableTemplate, Boolean Hidden)` → BomTableAnnotation
- `InsertBomTable2(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, Int32 BomType, String Configuration, String TableTemplate)` → BomTableAnnotation
- `InsertBomTable(String Template, Double Xloc, Double Yloc, Int32& Errors)` → Object
- `InsertBendTable(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, String StartValue, String TableTemplate)` → BendTableAnnotation
- `InsertAlternateView(String ConfigurationName)` → View
- `InsertBreak(Int32 Orientation, Double Position1, Double Position2, Int32 Style)` → BreakLine
- `InsertWeldTable(Boolean UseAnchorPoint, Boolean IncludeAnnotations, Boolean CombineSameType, Double X, Double Y, Int32 AnchorType, String Configuration, String TableTemplate)` → Boolean

### `IDrawingDoc`　（共 279 个方法，其中几何类 98 个）

- `Create1stAngleViews(String ModelName)` → Boolean
- `InsertCustomSymbol(String SymbolPath)` → Void
- `InsertCircularNotePattern(Double ArcRadius, Double ArcAngle, Int32 PatternNum, Double PatternSpacing, Boolean PatternRotate, String DeleteInstances)` → Boolean
- `InsertChainDim()` → Void
- `InsertCenterMark3(Int32 Style, Boolean Propagate, Boolean Slot)` → CenterMark
- `InsertCenterMark2(Int32 Style, Boolean Propagate)` → CenterMark
- `InsertCenterMark(Boolean UseDoc, Double Size, Boolean ShowLines, Double Angle)` → CenterMark
- `InsertCenterLine2()` → Centerline
- `InsertCenterLine()` → Boolean
- `InsertBreakVertical()` → Void
- `InsertCustomSymbol2(String FileName)` → Object
- `InsertBreakHorizontal()` → Void
- `InsertBaseDim()` → Void
- `InsertAngularRunningDim()` → Void
- `FeatureByName(String Name)` → Object
- `CreateViewport3(Double LowerLeftX, Double LowerLeftY, Int16 SketchSize, Double Scale)` → View
- `CreateViewport2(Double LowerLeftX, Double LowerLeftY, Double UpperRightX, Double UpperRightY, Int16 SketchSize, Double Scale)` → String
- `CreateViewport(Double LowerLeftX, Double LowerLeftY, Double UpperRightX, Double UpperRightY, Int16 SketchSize)` → String
- `CreateUnfoldedViewAt3(Double X, Double Y, Double Z, Boolean NotAligned)` → View
- `CreateUnfoldedViewAt2(Double X, Double Y, Double Z, Boolean NotAligned)` → Boolean
- `CreateUnfoldedViewAt(Double X, Double Y, Double Z)` → Boolean
- `InsertBlock(String FileName, Double X, Double Y, Double Angle, Double Scale)` → BlockInstance
- `InsertDatumTag()` → Void
- `InsertDowelSymbol()` → Object
- `InsertGroup()` → Void
- `InsertThreadCallout()` → Void
- `InsertTableAnnotation2(Boolean UseAnchorPoint, Double X, Double Y, Int32 AnchorType, String TableTemplate, Int32 Rows, Int32 Columns)` → TableAnnotation
- `InsertTableAnnotation(Double X, Double Y, Int32 AnchorType, Int32 Rows, Int32 Columns)` → TableAnnotation
- `InsertSurfaceFinishSymbol(Int32 SymType, Int32 LeaderType, Double LocX, Double LocY, Double LocZ, Int32 LaySymbol, Int32 ArrowType, String MachAllowance, String OtherVals, String ProdMethod, String SampleLen, String MaxRoughness, String MinRoughness, String RoughnessSpacing)` → Boolean
- `InsertRevisionSymbol(Double X, Double Y)` → Note
- `InsertRevisionCloud(Int32 CloudShape)` → Object
- `InsertRefDim()` → Void
- `InsertOrdinate()` → Void
- `InsertNewNote2(String UpperText, String LowerText, Boolean NoLeader, Boolean BentLeader, Int16 ArrowStyle, Int16 LeaderSide, Double Angle, Int16 BalloonStyle, Int16 BalloonFit, Int16 UpperNoteContent, Int16 LowerNoteContent)` → Void
- `InsertNewNote(String Text, Boolean NoLeader, Boolean BalloonNote, Boolean BentLeader, Int16 ArrowStyle, Int16 LeaderSide)` → Void
- `InsertMultiJogLeader3(Object Points, Int32 StartPointArrowStyle, Int32 EndPointArrowStyle)` → Object
- `InsertMultiJogLeader2(Object Points)` → Object
- `InsertMultiJogLeader()` → Void
- `InsertModelInPredefinedView(String ModelName)` → Boolean
- `InsertModelDimensions(Int32 Option)` → Void
- `InsertModelAnnotations4(Int32 Option, Int32 Types, Boolean AllViews, Boolean DuplicateDims, Boolean HiddenFeatureDims, Boolean UsePlacementInSketch, Boolean InsertAllAnnotations, Boolean InsertAllReferenceGeometry)` → Object
- `InsertModelAnnotations3(Int32 Option, Int32 Types, Boolean AllViews, Boolean DuplicateDims, Boolean HiddenFeatureDims, Boolean UsePlacementInSketch)` → Object
- `InsertModelAnnotations2(Int32 Option, Boolean AllTypes, Int32 Types, Boolean AllViews, Boolean DuplicateDims, Boolean HiddenFeatureDims)` → Boolean
- `InsertModelAnnotations(Int32 Option, Boolean AllTypes, Int32 Types, Boolean AllViews)` → Boolean
- `InsertLinearNotePattern(Int32 NumX, Int32 NumY, Double SpacingX, Double SpacingY, Double AngleX, Double AngleY, String DeleteInstances)` → Boolean
- `InsertHorizontalOrdinate()` → Void
- `CreateText2(String TextString, Double TextX, Double TextY, Double TextZ, Double TextHeight, Double TextAngle)` → Object
- `CreateText(String TextString, Double TextX, Double TextY, Double TextZ, Double TextHeight, Double TextAngle)` → Boolean
- `CreateSectionViewAt5(Double X, Double Y, Double Z, String SectionLabel, Int32 Options, Object ExcludedComponents, Double SectionDepth)` → View
- `CreateSectionViewAt4(Double X, Double Y, Double Z, String SectionLabel, Int32 Options, Object ExcludedComponents)` → View
- `CreateDetailViewAt4(Double X, Double Y, Double Z, Int32 Style, Double Scale1, Double Scale2, String LabelIn, Int32 Showtype, Boolean FullOutline, Boolean JaggedOutline, Boolean NoOutline, Int32 ShapeIntensity)` → Object
- `CreateDetailViewAt3(Double X, Double Y, Double Z, Int32 Style, Double Scale1, Double Scale2, String LabelIn, Int32 Showtype, Boolean FullOutline)` → Object
- `CreateDetailViewAt2(Double X, Double Y, Double Z)` → Boolean
- `CreateDetailViewAt(Double X, Double Y, Double Z)` → Boolean
- `CreateDetailView()` → Void
- `CreateCustomSymbol(Object Segments, Object Points, Object Notes)` → Object
- `CreateConstructionGeometry()` → Void
- `CreateCompoundNote(Double Height, Double X, Double Y, Double Z)` → Object
- `CreateBreakOutSection(Double Depth)` → Boolean
- `CreateBlockDefinition(String Name, String XRefFileName, Boolean Instance, Object Segments, Object Points, Object Notes, Object Dimensions, Object Blocks)` → Object
- `CreateAuxiliaryViewAt2(Double X, Double Y, Double Z, Boolean NotAligned, String Label, Boolean Showarrow, Boolean Flip)` → Object
- `CreateAuxiliaryViewAt(Double X, Double Y, Double Z, Boolean NotAligned)` → Boolean
- `CreateAuxiliaryView()` → Void
- `CreateAutoBalloonOptions()` → AutoBalloonOptions
- `CreateAngDim4(Object P0, Object P1, Object P2, Object P3, Object P4, Object P5, Object P6, Object TextPoint, Double TextHeight)` → Object
- `CreateAngDim3(Object VP0, Object VP1, Object VP2, Object VP3, Object VP4, Object VP5, Object VP6, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot, Object VTextPoint)` → Object
- `CreateAngDim2(Object VP0, Object VP1, Object VP2, Object VP3, Object VP4, Object VP5, Object VP6, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot, Object VTextPoint)` → Boolean
- `CreateAngDim(Object VP0, Object VP1, Object VP2, Object VP3, Object VP4, Object VP5, Object VP6, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot)` → Boolean
- `Create3rdAngleViews2(String ModelName)` → Boolean
- `Create3rdAngleViews(String ModelName)` → Boolean
- `Create1stAngleViews2(String ModelName)` → Boolean
- `CreateDiamDim(Double DimVal, Object VP0, Object VP1, Object VP2, Object VP3, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot)` → Boolean
- `InsertVerticalOrdinate()` → Void
- `CreateDiamDim2(Double DimVal, Object VP0, Object VP1, Object VP2, Object VP3, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot, Object VTextPoint)` → Boolean
- `CreateDiamDim4(Object P0, Object P1, Object P2, Object P3, Object TextPoint, Double Val, Double TextHeight)` → Object
- `CreateSectionViewAt3(Double X, Double Y, Double Z, Boolean NotAligned, Boolean IsOffsetSection, String Label, Boolean Chgdirection, Boolean Scwithmodel, Boolean Partial, Boolean Dispsurfcut, Object ExcludedComponents)` → View
- `CreateSectionViewAt2(Double X, Double Y, Double Z, Boolean NotAligned, Boolean IsOffsetSection, String Label, Boolean Chgdirection, Boolean Scwithmodel, Boolean Partial, Boolean Dispsurfcut)` → Object
- `CreateSectionViewAt(Double X, Double Y, Double Z, Boolean NotAligned, Boolean IsOffsetSection)` → Boolean
- `CreateSectionView()` → Void
- `CreateRelativeView(String ModelName, Double XPos, Double YPos, Int32 ViewDirFront, Int32 ViewDirRight)` → View
- `CreateOrdinateDim4(Object P0, Object P1, Object P2, Object P3, Object P4, Object P5, Double Val, Double Angle, Double TextHeight)` → Object
- `CreateOrdinateDim3(Object P0, Object P1, Object P2, Object P3, Object P4, Double Angle, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot, Object P5)` → Object
- `CreateOrdinateDim2(Object P0, Object P1, Object P2, Object P3, Object P4, Double Angle, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot, Object P5)` → Boolean
- `CreateOrdinateDim(Object P0, Object P1, Object P2, Object P3, Object P4, Double Angle, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot)` → Boolean
- `CreateLinearDim4(Object P0, Object P1, Object P2, Object P3, Object P4, Object TextPoint, Double Val, Double Angle, Double TextHeight)` → Object
- `CreateLinearDim3(Object P0, Object P1, Object P2, Object P3, Object P4, Double Val, Int32 PrimPrec, String Text, Object TextPoint, Double Angle, Double TextHeight, String Prefix, String Suffix, String Callout1, String Callout2, Int32 TolType, String TolMin, String TolMax, Int32 TolPrec, Double ArrowSize, Int32 ArrowStyle, Int32 ArrowDir, Double WitnessGap, Double WitnessOvershoot, Boolean DualDisplay, Int32 DualPrec)` → Object
- `CreateLinearDim2(Object P0, Object P1, Object P2, Object P3, Object P4, Double Val, Int32 PrimPrec, String Text, Object TextPoint, Double Angle, Double TextHeight, String Prefix, String Suffix, String Callout1, String Callout2, Int32 TolType, String TolMin, String TolMax, Int32 TolPrec, Double ArrowSize, Int32 ArrowStyle, Int32 ArrowDir, Double WitnessGap, Double WitnessOvershoot, Boolean DualDisplay, Int32 DualPrec)` → Boolean
- `CreateLinearDim(Object P0, Object P1, Object P2, Object P3, Object P4, Double Angle, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot)` → Boolean
- `CreateLayer2(String Layername, String LayerDesc, Int32 LayerColor, Int32 LayerStyle, Int32 LayerWidth, Boolean BOn, Boolean BPrint)` → Boolean
- `CreateLayer(String Layername, String LayerDesc, Int32 LayerColor, Int32 LayerStyle, Int32 LayerWidth, Boolean BOn)` → Boolean
- `CreateFlatPatternViewFromModelView3(String ModelName, String ConfigName, Double LocX, Double LocY, Double LocZ, Boolean HideBendLines, Boolean FlipView)` → View
- `CreateFlatPatternViewFromModelView2(String ModelName, String ConfigName, Double LocX, Double LocY, Double LocZ, Boolean HideBendLines)` → Boolean
- `CreateFlatPatternViewFromModelView(String ModelName, String ConfigName, Double LocX, Double LocY, Double LocZ)` → Boolean
- `CreateDrawViewFromModelView3(String ModelName, String ViewName, Double LocX, Double LocY, Double LocZ)` → View
- `CreateDrawViewFromModelView2(String ModelName, String ViewName, Double LocX, Double LocY, Double LocZ)` → View
- `CreateDrawViewFromModelView(String ModelName, String ViewName, Double LocX, Double LocY, Double LocZ)` → Boolean
- `CreateDiamDim3(Double DimVal, Object VP0, Object VP1, Object VP2, Object VP3, Double ArrowSize, String Text, Double TextHeight, Double WitnessGap, Double WitnessOvershoot, Object VTextPoint)` → Object
- `InsertWeldSymbol(String Dim1, String Symbol, String Dim2, Boolean Symmetric, Boolean FieldWeld, Boolean ShowOtherSide, Boolean DashOnTop, Boolean Peripheral, Boolean HasProcess, String ProcessValue)` → Void

