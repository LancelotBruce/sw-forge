# -*- coding: utf-8 -*-
"""离线替身统一层（SW Forge 本地化版，零第三方依赖）。

为什么要有它
------------
`scripts/regression_*.py` 里此前各写各的 `class Fake*`：截至 2026-12-30 实测
42 个脚本共 197 个假体定义、74 个不同类名，其中 `FakeDoc` 出现 28 次、
`FakeExt` 14 次、`FakeFeat` 11 次、`FakeBody` 11 次；另有 92 个脚本各写一份
`expect()`。同一个 SolidWorks 成员被反复用不同语义伪造，测试通过与否取决于
"这份假体当时写得宽不宽"，不是取决于被测代码对不对。

三条原则（照搬参考项目 `tests/fakes.py` 的思路，实现全部本地化）
---------------------------------------------------------------
1. **只实现登记过的成员**。替身层没有的成员一律抛 `FakeMissing`，禁止静默
   返回 None 造成假通过。要补成员，先在 `docs/skills/sw-forge/references/
   com-interfaces.md` 登记探针，再加进这里。
2. **记录调用序列**。`Calls` 记录每次调用，便于断言"没有调用 SelectByID2"
   "没有按名删历史配合"这类回归要求。
3. **复刻真实单位与调用约定**。这一点与参考项目相反：它的替身"单位按调用方
   传入处理、不做换算"，而我们的 bug 恰恰长在单位与派发约定上（`GetLength`
   走米、`GetPartBox(True)` 米 / `(False)` 毫米、`EditRebuild3` 取属性即已
   调用、无符号参数成员报"非选择性的参数"）。替身必须复刻这些行为，否则
   被测代码里 `_value(...)` 那一整类分支永远测不到。

两条派发模式
------------
SolidWorks 经 pywin32 动态派发时，"无参方法"取属性就已经调用并返回结果。
替身用 `dispatch` 复刻两种模式：

* `dispatch="method"`（默认）：成员是普通方法，`doc.GetTitle()` 可调。
* `dispatch="dynamic"`：`GetTitle`/`FirstFeature`/`GetNextFeature`/
  `GetTypeName2` 变成属性，`doc.GetTitle()` 会抛 `TypeError`（'bool' object
  is not callable 那一类），用来验证 `_value(...)` 的兼容写法。

用法
----
    import forge_fakes as fakes

    with fakes.patched(
        (ops_feature, {"_sw": lambda args: None,
                       "_target_doc": lambda sw, args: doc}),
        (sw_com, {"doc_title": lambda d: "reg-part"}),
    ):
        ops_feature.feat_delete({"feature": "Fillet1"})

    doc = fakes.part_doc(title="P1", box_mm=(0, 0, 0, 40, 20, 10), solid_bodies=1)
    fakes.expect(doc.Ext.select_by_id_calls == [], "不许用 SelectByID2 选面")

预留 pytest 入口见 `scripts/forge_fakes_pytest.py`（有 pytest 时可直接当夹具用，
没有也不影响任何脚本）。
"""

from __future__ import annotations

import math
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = [
    "FakeMissing", "Calls", "patched", "expect", "expect_close", "mm", "m_to_mm",
    "Variant", "Feature", "Body", "Face", "Edge", "Vertex", "Curve", "Surface",
    "Mass", "Ext", "SelMgr", "FeatMgr", "SketchMgr", "Sheet", "View",
    "Doc", "Sw", "part_doc", "drawing_doc", "asm_doc", "QUIRK_REGISTRY",
]


# ---------------------------------------------------------------- 断言与换算

def expect(cond: bool, msg: str) -> None:
    """统一断言：失败即抛 AssertionError，带上下文交给调用方脚本兜。"""
    if not cond:
        raise AssertionError(msg)


def expect_close(got: Optional[float], want: float, tol: float, msg: str) -> None:
    """浮点断言。got 为 None 时直接失败，避免 `None == 0` 的假通过。"""
    if got is None:
        raise AssertionError(f"{msg}：实际为 None")
    if abs(float(got) - float(want)) > abs(float(tol)):
        raise AssertionError(f"{msg}：实际 {got}，期望 {want}±{tol}")


def mm(value_mm: float) -> float:
    """毫米 → 米。SolidWorks API 的几何接口一律吃米。"""
    return float(value_mm) / 1000.0


def m_to_mm(value_m: Optional[float]) -> Optional[float]:
    """米 → 毫米；None 原样透传。"""
    return None if value_m is None else float(value_m) * 1000.0


class FakeMissing(AttributeError):
    """替身层没有登记该成员。

    出现这个错误通常意味着两件事之一：
      1. 被测代码在调用一个真实 SolidWorks 没有的成员（缺陷）；
      2. 真实成员存在但替身没登记（替身缺口）。
    两种情况都必须先查 `references/com-interfaces.md`，不要就地加个
    `lambda *a, **k: None` 糊过去。
    """

    def __init__(self, owner: str, name: str):
        super().__init__(
            f"{owner}.{name} 未在替身层登记；"
            "先在 references/com-interfaces.md 登记探针，再加进 forge_fakes"
        )
        self.owner = owner
        self.name = name


# ---------------------------------------------------------------- 调用记录

class Calls:
    """调用序列记录器。所有替身在 `calls` 通道上打点。"""

    def __init__(self) -> None:
        self.seq: List[Tuple[str, tuple]] = []

    def add(self, name: str, *args: Any) -> None:
        self.seq.append((name, args))

    # -- 读 --
    def names(self) -> List[str]:
        return [name for name, _ in self.seq]

    def count(self, name: str) -> int:
        return sum(1 for item, _ in self.seq if item == name)

    def of(self, name: str) -> List[tuple]:
        return [args for item, args in self.seq if item == name]

    def last(self, name: str) -> Optional[tuple]:
        rows = self.of(name)
        return rows[-1] if rows else None

    def since(self, index: int) -> List[Tuple[str, tuple]]:
        return self.seq[index:]

    # -- 断言 --
    def assert_none(self, name: str, why: str = "") -> None:
        hits = self.count(name)
        expect(hits == 0, f"不允许调用 {name}，实测 {hits} 次。{why}".strip())

    def assert_count(self, name: str, want: int, why: str = "") -> None:
        got = self.count(name)
        expect(got == want, f"{name} 调用次数应为 {want}，实测 {got}。{why}".strip())

    def mark(self) -> int:
        return len(self.seq)


# ---------------------------------------------------------------- 依赖替换

@contextmanager
def patched(*targets: Tuple[Any, Dict[str, Any]]):
    """把若干模块的成员临时换掉，退出时按原值还原。

    `targets` 每个元素是 `(module, {"attr": new_value})`。等价于 pytest 的
    monkeypatch.setattr，但零依赖，且支持一次挂多个模块——这正是此前 92 份
    `_patch/_restore` 手写代码在做的事。
    """
    saved: List[Tuple[Any, str, Any]] = []
    try:
        for module, changes in targets:
            for name, value in changes.items():
                if not hasattr(module, name):
                    raise FakeMissing(getattr(module, "__name__", str(module)), name)
                saved.append((module, name, getattr(module, name)))
                setattr(module, name, value)
        yield
    finally:
        for module, name, value in reversed(saved):
            setattr(module, name, value)


# ---------------------------------------------------------------- 怪癖登记

# 每条都对应 references/com-interfaces.md 里实测过的行为；新怪癖必须先登记
# 探针再进这张表，不许凭印象加。
QUIRK_REGISTRY: Dict[str, str] = {
    "DrawingDoc.EditRebuild3": "取属性即返回值，调用报 TypeError",
    "Sheet.GetProperties": "属性不接受参数",
    "View.GetVisibleEntityCount": "无符号参数，调用报非选择性的参数",
    "View.GetVisibleEntities": "无符号参数，调用报非选择性的参数",
    "View.Position": "写入静默不生效",
    "ModelDocExtension.Save3": "无符号参数，调用报非选择性的参数",
    "SldWorks.ActivateDoc3": "无符号参数，调用报非选择性的参数",
    "SketchSegment.GetLength": "返回米（毫米值 ÷1000）",
    "ModelDoc2.GetPartBox": "True 返回米，False 返回毫米",
}

_UNSIGNED_MEMBER_ERROR = "非选择性的参数"


class _Base:
    """所有替身的基类：未登记成员一律抛 FakeMissing。"""

    __slots__ = ()

    def __getattr__(self, name: str):
        raise FakeMissing(type(self).__name__, name)


class Variant(_Base):
    """pythoncom VARIANT 占位：只保留 vt 与 value，供 byref 回写。"""

    def __init__(self, vt: int = 0, value: Any = None):
        object.__setattr__(self, "vt", vt)
        object.__setattr__(self, "value", value)

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)


# ---------------------------------------------------------------- 几何件

class Curve(_Base):
    def __init__(self, is_circle: bool = False, diameter_mm: Optional[float] = None):
        self.is_circle = is_circle
        self.diameter_mm = diameter_mm

    def IsLine(self) -> bool:
        return not self.is_circle

    def IsCircle(self) -> bool:
        return self.is_circle

    def CircleParams(self) -> List[float]:
        radius = mm(self.diameter_mm) / 2.0 if self.diameter_mm else 0.005
        return [0.0, 0.0, 0.0, 0.0, 0.0, 1.0, radius]


class Vertex(_Base):
    def __init__(self, point_mm: Iterable[float] = (0.0, 0.0, 0.0)):
        self.point_mm = tuple(float(v) for v in point_mm)

    def GetPoint(self) -> List[float]:
        return [mm(v) for v in self.point_mm]


class Edge(_Base):
    """边线替身。长度按毫米构造，`GetLength` 返回米（复刻真实单位约定）。"""

    def __init__(self, index: int = 0, length_mm: float = 10.0,
                 start_mm: Iterable[float] = (0, 0, 0), end_mm: Iterable[float] = (0, 0, 10),
                 is_circle: bool = False, diameter_mm: Optional[float] = None,
                 selectable: bool = True, calls: Optional[Calls] = None):
        self.index = index
        self.length_mm = length_mm
        self.start_mm = tuple(start_mm)
        self.end_mm = tuple(end_mm)
        self.is_circle = is_circle
        self.diameter_mm = diameter_mm
        self.selectable = selectable
        self.selected = False
        self.select_calls: List[Tuple[Any, ...]] = []
        self.calls = calls or Calls()

    def GetLength(self) -> float:
        return mm(self.length_mm)

    def GetCurve(self) -> Curve:
        return Curve(is_circle=self.is_circle, diameter_mm=self.diameter_mm)

    def GetStartVertex(self) -> Vertex:
        return Vertex(self.start_mm)

    def GetEndVertex(self) -> Vertex:
        return Vertex(self.end_mm)

    def Select2(self, append, mark) -> bool:
        self.select_calls.append(("Select2", append, mark))
        self.calls.add("Select2", append, mark)
        self.selected = self.selectable
        return self.selectable

    def Select4(self, append, callout) -> bool:
        self.select_calls.append(("Select4", append, callout))
        self.calls.add("Select4", append, callout)
        self.selected = self.selectable
        return self.selectable

    def Select(self, append=False) -> bool:
        self.select_calls.append(("Select", append))
        self.calls.add("Select", append)
        self.selected = self.selectable
        return self.selectable


class Surface(_Base):
    def __init__(self, is_cylinder: bool = False, radius_mm: Optional[float] = None):
        self.is_cylinder = is_cylinder
        self.radius_mm = radius_mm

    def IsCylinder(self) -> bool:
        return self.is_cylinder

    def CylinderParams(self) -> List[float]:
        return [0.0, 0.0, 0.0, 0.0, 0.0, 1.0, mm(self.radius_mm) if self.radius_mm else 0.005]


class Face(_Base):
    def __init__(self, edges: Iterable[Edge] = (), is_cylinder: bool = False,
                 radius_mm: Optional[float] = None, area_mm2: Optional[float] = None):
        self.edges = list(edges)
        self.is_cylinder = is_cylinder
        self.radius_mm = radius_mm
        self.area_mm2 = area_mm2

    def GetEdges(self) -> List[Edge]:
        return list(self.edges)

    def GetSurface(self) -> Surface:
        return Surface(is_cylinder=self.is_cylinder, radius_mm=self.radius_mm)


class Body(_Base):
    def __init__(self, edges: Iterable[Edge] = (), faces: Iterable[Face] = (),
                 is_solid: bool = True, volume_mm3: Optional[float] = None):
        self.edges = list(edges)
        self.faces = list(faces)
        self.is_solid = is_solid
        self.volume_mm3 = volume_mm3

    def GetEdges(self) -> List[Edge]:
        return list(self.edges)

    def GetFaces(self) -> List[Face]:
        return list(self.faces)

    def IsSolid(self) -> bool:
        return self.is_solid


class Mass(_Base):
    """IMassProperty 替身。体积按立方毫米构造，接口返回立方米。"""

    def __init__(self, mass_kg: float = 0.0, volume_mm3: float = 1234.5,
                 area_mm2: float = 0.0, center_mm: Iterable[float] = (0, 0, 0),
                 inertia: Optional[Iterable[float]] = None, has_status: bool = False):
        self.mass_kg = mass_kg
        self.volume_mm3 = volume_mm3
        self.area_mm2 = area_mm2
        self.center_mm = tuple(center_mm)
        self.inertia = list(inertia or [0.0] * 9)
        self.override_calls: List[Any] = []
        if has_status:
            object.__setattr__(self, "Status", 1)

    def Mass(self) -> float:
        return self.mass_kg

    def Volume(self) -> float:
        return float(self.volume_mm3) / 1e9  # mm³ → m³

    def SurfaceArea(self) -> float:
        return float(self.area_mm2) / 1e6

    def CenterOfMass(self) -> List[float]:
        return [mm(v) for v in self.center_mm]

    def GetMomentOfInertia(self, _frame) -> List[float]:
        return list(self.inertia)

    def SetOverrideMass(self, enabled) -> None:
        self.override_calls.append(("SetOverrideMass", enabled))


# ---------------------------------------------------------------- 特征与选择

class Feature(_Base):
    """特征替身。`GetTypeName2` 按动态派发口径做成属性（取即得类型名）。"""

    def __init__(self, name: str = "Feature1", kind: str = "Boss-Extrude",
                 suppressed: bool = False):
        self.Name = name
        self.kind = kind
        self.suppressed = suppressed

    @property
    def GetTypeName2(self) -> str:
        return self.kind

    def IsSuppressed(self) -> bool:
        return self.suppressed


class SelMgr(_Base):
    def __init__(self, owner: "Doc"):
        self._owner = owner
        self.calls = owner.calls

    def GetSelectedObjectCount2(self, mark: int = -1) -> int:
        self.calls.add("GetSelectedObjectCount2", mark)
        return self._owner.selection_count

    def GetSelectedObject6(self, index: int, mark: int = -1):
        self.calls.add("GetSelectedObject6", index, mark)
        rows = self._owner.selected_objects
        expect(0 <= index - 1 < len(rows), f"选中对象第 {index} 个不存在（共 {len(rows)} 个）")
        return rows[index - 1]

    def ClearSelection2(self, all_flag: bool = True) -> bool:
        self.calls.add("ClearSelection2", all_flag)
        self._owner.selected_objects = []
        self._owner.selection_count = 0
        return True


class FeatMgr(_Base):
    """IFeatureManager 替身。

    圆角/倒角在零选中时抛"非选择性的参数"——这是真实 SolidWorks 行为，
    不能用宽返回掩盖（此前有脚本就靠假体不抛错通过了）。
    """

    def __init__(self, owner: "Doc"):
        self._owner = owner
        self.calls = owner.calls
        self.fillet_result = Feature("Fillet1", "Fillet")
        self.chamfer_result = Feature("Chamfer1", "Chamfer")
        self.extrude_result = Feature("Boss-Extrude1", "Boss-Extrude")
        self.cut_result = Feature("Cut-Extrude1", "Cut-Extrude")

    def _require_selection(self, member: str) -> None:
        if self._owner.selection_count <= 0:
            raise TypeError(_UNSIGNED_MEMBER_ERROR)

    def FeatureFillet(self, *args) -> Feature:
        self.calls.add("FeatureFillet", *args)
        self._require_selection("FeatureFillet")
        return self.fillet_result

    def InsertFeatureChamfer(self, *args) -> Feature:
        self.calls.add("InsertFeatureChamfer", *args)
        self._require_selection("InsertFeatureChamfer")
        return self.chamfer_result

    def FeatureExtrusion3(self, *args) -> Feature:
        self.calls.add("FeatureExtrusion3", *args)
        return self.extrude_result

    def FeatureCut4(self, *args) -> Feature:
        self.calls.add("FeatureCut4", *args)
        return self.cut_result


class SketchMgr(_Base):
    def __init__(self, owner: "Doc"):
        self._owner = owner
        self.calls = owner.calls
        self.ActiveSketch = None

    def InsertSketch(self, update: bool = True):
        self.calls.add("InsertSketch", update)
        return None

    def AddLine(self, *args):
        self.calls.add("AddLine", *args)
        return None


class Ext(_Base):
    """ModelDocExtension 替身。

    `SaveAs(Name, Version, Options, ExportData, Errors, Warnings)` 会真写文件，
    并把 `errors/warnings` 回写到 byref VARIANT —— 保存护栏那套断言要靠它。
    """

    def __init__(self, owner: "Doc"):
        self._owner = owner
        self.calls = owner.calls
        self.select_by_id_calls: List[Tuple[Any, ...]] = []
        self.select_result = False
        self.save_bytes: Optional[bytes] = b"fake-sldprt"
        self.save_errors = 0
        self.save_warnings = 0
        self.write_paths: List[str] = []

    def SelectByID2(self, *args):
        self.select_by_id_calls.append(args)
        self.calls.add("SelectByID2", *args)
        if self.select_result:
            self._owner.selection_count += 1
        return self.select_result

    def CreateMassProperty(self) -> Mass:
        self.calls.add("CreateMassProperty")
        return self._owner.mass

    def SaveAs(self, name, version=0, options=1, export_data=None, errs=None, warns=None):
        self.calls.add("SaveAs", name, version, options)
        self.write_paths.append(str(name))
        payload = self.save_bytes
        with open(str(name), "wb") as fh:
            if payload:
                fh.write(payload)
        if errs is not None:
            errs.value = self.save_errors
        if warns is not None:
            warns.value = self.save_warnings
        return True

    def Save3(self, *args):
        # 实测：Save3 报"非选择性的参数"，唯一稳定路径是 Extension.SaveAs
        self.calls.add("Save3", *args)
        raise TypeError(_UNSIGNED_MEMBER_ERROR)


# ---------------------------------------------------------------- 图纸件

class Sheet(_Base):
    def __init__(self, name: str = "Sheet1", width_mm: float = 420.0,
                 height_mm: float = 297.0):
        self.name = name
        self.width_mm = width_mm
        self.height_mm = height_mm

    @property
    def GetProperties(self) -> List[float]:
        # 实测：Sheet.GetProperties 是属性，不接受参数
        return [mm(self.width_mm), mm(self.height_mm), 0.0, 0.0, 0.0, 0.0, 1, 8]

    def GetName(self) -> str:
        return self.name


class View(_Base):
    """图纸视图替身。`Position` 写入静默不生效——实测踩过三次。"""

    def __init__(self, name: str = "Drawing View1", position_mm=(0.0, 0.0),
                 is_section: bool = False, edge_count: int = 0):
        self.name = name
        self._position = tuple(float(v) for v in position_mm)
        self.is_section = is_section
        self.edge_count = edge_count
        self.position_writes: List[Tuple[float, ...]] = []

    @property
    def Position(self) -> Tuple[float, float]:
        return self._position

    @Position.setter
    def Position(self, value) -> None:
        # 复刻"写入静默不生效"：记下写值，但读回来仍是旧值
        self.position_writes.append(tuple(value))
        self._position = self._position

    def GetVisibleEntityCount(self, *args):
        raise TypeError(_UNSIGNED_MEMBER_ERROR)

    def GetVisibleEntities(self, *args):
        raise TypeError(_UNSIGNED_MEMBER_ERROR)

    def GetName2(self) -> str:
        return self.name


# ---------------------------------------------------------------- 文档件

class Doc(_Base):
    """文档替身（零件/装配/图纸共用，按 kind 决定暴露面）。

    参数:
        kind: "part" | "asm" | "drw"
        box_mm: 包围盒 (x1, y1, z1, x2, y2, z2)，单位毫米；None 表示没建几何
        solid_bodies / surface_bodies: `GetBodies2` 的返回条数
        dispatch: "method"（默认）或 "dynamic"，后者把 GetTitle/GetPathName
            之外的无参成员属性化，用来验证 `_value(...)` 兼容写法
    """

    def __init__(self, kind: str = "part", title: str = "Part1", path: str = "",
                 box_mm: Optional[Iterable[float]] = None, material: Optional[str] = None,
                 solid_bodies: int = 1, surface_bodies: int = 0,
                 volume_mm3: float = 1234.5, mass_kg: float = 0.0,
                 dispatch: str = "method", dirty: bool = False,
                 read_only: bool = False, rebuild_ok: bool = True):
        expect(kind in ("part", "asm", "drw"), f"未知文档类型 {kind}")
        expect(dispatch in ("method", "dynamic"), f"未知派发模式 {dispatch}")
        self.kind = kind
        self._title = title
        self._path = path
        self.box_mm = tuple(float(v) for v in box_mm) if box_mm else None
        self.MaterialIdName = material
        self.solid_bodies = solid_bodies
        self.surface_bodies = surface_bodies
        self.volume_mm3 = volume_mm3
        self.mass = Mass(mass_kg=mass_kg, volume_mm3=volume_mm3)
        self.dispatch = dispatch
        self.dirty = dirty
        self.read_only = read_only
        self.rebuild_ok = rebuild_ok
        self.selection_count = 0
        self.selected_objects: List[Any] = []
        self.calls = Calls()
        self.Extension = Ext(self)
        self.SketchManager = SketchMgr(self)
        self.FeatureManager = FeatMgr(self)
        self.SelectionManager = SelMgr(self)
        self.sheets: Dict[str, Sheet] = {}
        if kind == "drw":
            self.sheets = {"Sheet1": Sheet()}
        if dispatch == "dynamic":
            # 复刻动态派发："取属性即已调用"。实例属性遮蔽类方法后，
            # doc.GetTitle 得到字符串，doc.GetTitle() 抛 TypeError。
            object.__setattr__(self, "GetTitle", title)
            object.__setattr__(self, "GetPathName", path)

    # ---- 标识 ----
    def GetTitle(self) -> str:
        self.calls.add("GetTitle")
        return self._title

    def GetPathName(self) -> str:
        return self._path

    def GetType(self) -> int:
        return {"part": 1, "asm": 2, "drw": 3}[self.kind]

    # ---- 几何 ----
    def GetPartBox(self, use_system_units: bool = True) -> List[float]:
        # 实测：True 返回米，False 返回毫米
        self.calls.add("GetPartBox", use_system_units)
        if self.box_mm is None:
            raise RuntimeError("文档还没有几何")
        values = [mm(v) for v in self.box_mm]
        return values if use_system_units else [v * 1000.0 for v in values]

    def GetBodies2(self, body_type, visible_only) -> List[Body]:
        self.calls.add("GetBodies2", body_type, visible_only)
        return ([Body(is_solid=True, volume_mm3=self.volume_mm3)] * self.solid_bodies
                + [Body(is_solid=False, volume_mm3=None)] * self.surface_bodies)

    def ForceRebuild3(self, silent) -> bool:
        self.calls.add("ForceRebuild3", silent)
        return self.rebuild_ok

    def ClearSelection2(self, all_flag) -> bool:
        self.calls.add("ClearSelection2", all_flag)
        self.selection_count = 0
        self.selected_objects = []
        return True

    def GetSelectionCount(self) -> int:
        return self.selection_count

    def IsDirty(self) -> bool:
        return self.dirty

    def GetSheetCount(self) -> int:
        return len(self.sheets)


class Drw(Doc):
    """图纸文档替身：`EditRebuild3` 取属性即返回值（实测调用会报 TypeError）。"""

    def __init__(self, **kwargs):
        kwargs.setdefault("kind", "drw")
        super().__init__(**kwargs)
        self.views: List[View] = []

    @property
    def EditRebuild3(self):
        return True

    def GetSheetNames(self) -> List[str]:
        return list(self.sheets.keys())

    def ActivateSheet(self, name) -> bool:
        self.calls.add("ActivateSheet", name)
        return name in self.sheets


class Sw(_Base):
    """ISldWorks 替身：管文档列表、新建、关闭、激活。

    `ActivateDoc3` 复刻"无符号参数"报错；可用的是 `ActivateDoc(title)`。
    """

    def __init__(self, documents: Iterable[Doc] = (), template_ok: bool = True):
        self.documents = list(documents)
        self.template_ok = template_ok
        self.calls = Calls()
        self.closed: List[str] = []
        self.preferences: Dict[int, Any] = {}
        self.new_document_factory = None
        self._active = self.documents[0] if self.documents else None

    def GetDocuments(self) -> List[Doc]:
        return list(self.documents)

    @property
    def ActiveDoc(self):
        return self._active

    def ActivateDoc(self, title):
        self.calls.add("ActivateDoc", title)
        for doc in self.documents:
            if doc._title == title:
                self._active = doc
                return doc
        return None

    def ActivateDoc3(self, *args):
        raise TypeError(_UNSIGNED_MEMBER_ERROR)

    def NewDocument(self, template, *_args):
        self.calls.add("NewDocument", template)
        if not self.template_ok:
            return None
        if self.new_document_factory is not None:
            doc = self.new_document_factory()
            self.documents.append(doc)
            self._active = doc
            return doc
        return None

    def CloseDoc(self, title) -> bool:
        self.calls.add("CloseDoc", title)
        self.closed.append(title)
        self.documents = [d for d in self.documents if d._title != title]
        if self._active is not None and self._active._title == title:
            self._active = self.documents[0] if self.documents else None
        return True

    def CloseAllDocuments(self, save) -> bool:
        self.calls.add("CloseAllDocuments", save)
        self.closed.extend(d._title for d in self.documents)
        self.documents = []
        self._active = None
        return True

    def RevisionNumber(self) -> str:
        return "33.5.0"

    def GetUserPreferenceIntegerValue(self, preference) -> int:
        return self.preferences.get(preference, 0)

    def SetUserPreferenceIntegerValue(self, preference, value) -> bool:
        self.preferences[preference] = value
        return True


# ---------------------------------------------------------------- 场景工厂

def part_doc(**kwargs) -> Doc:
    kwargs.setdefault("kind", "part")
    return Doc(**kwargs)


def drawing_doc(**kwargs) -> Drw:
    return Drw(**kwargs)


def asm_doc(**kwargs) -> Doc:
    kwargs.setdefault("kind", "asm")
    return Doc(**kwargs)
