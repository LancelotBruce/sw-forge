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

什么不该进这一层
----------------
**故障注入夹具**（故意让成员抛错、返回 None、或者干脆没有某个子对象，用来验证
被测代码的回落/降级路径）不进统一层。这一层只实现真实 SolidWorks 的**正常口径**，
把"故意坏"混进来会让 `FakeMissing` 那条护栏失去意义。
例：`regression_verify_surface.py` 的 `FakeExt`/`FakeDoc` 就是故意让 `GetBodies2`
抛错、或返回 `None`、或没有 `Extension`，属于故障夹具，留在脚本侧。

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
    "nearest_point_mm",
    "Variant", "Feature", "Body", "Face", "Edge", "Vertex", "Curve", "Surface",
    "Mass", "Ext", "SelMgr", "FeatMgr", "SketchMgr", "Sheet", "View",
    "Doc", "Sw", "part_doc", "drawing_doc", "asm_doc", "QUIRK_REGISTRY",
    "box_body",
    "add_feature", "append_feature", "has_feature", "drop_feature", "feature_names",
]


# ---------------------------------------------------------------- 断言与换算

def expect(cond: bool, msg: str = "") -> None:
    """统一断言：失败即抛 AssertionError，带上下文交给调用方脚本兜。

    msg 允许省略，便于接管原先自带 `def expect(cond, msg="")` 的旧回归脚本。
    """
    if not cond:
        raise AssertionError(msg or "expect failed")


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


def nearest_point_mm(edge: "Edge", point_mm: Iterable[float]) -> List[float]:
    """线段口径：边上离 `point_mm` 最近的点（mm），按端点夹紧。

    这是本项目的便利函数，不是 SW API（SW 只有 `GetClosestPointOn`，入参米）。
    圆边/圆弧边不走直线投影：圆弧最近点要解二次方程，而 SW 的取点约定我们
    还没实机测过，宁可直接抛错也不编造一个坐标。
    """
    if getattr(edge, "is_circle", False):
        raise RuntimeError("圆边没有直线最近点口径（未实测 SW 取点约定）")
    a = tuple(float(v) for v in edge.start_mm)
    b = tuple(float(v) for v in edge.end_mm)
    ab = [b[i] - a[i] for i in range(3)]
    denom = sum(v * v for v in ab)
    if denom <= 1e-18:
        return [a[0], a[1], a[2]]
    t = sum((float(point_mm[i]) - a[i]) * ab[i] for i in range(3)) / denom
    t = max(0.0, min(1.0, t))
    return [a[i] + ab[i] * t for i in range(3)]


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
    "Surface.IsPlane/IsCylinder/IsCone/IsSphere/IsTorus/Identity": "属性不是方法，调用报 'bool' object is not callable",
    "Face.GetBox": "6 数 min/max 三元组，单位米",
    "Face.GetArea": "返回平方米（mm² ÷ 1e6）",
    "ModelDoc2.GetBodies2": "body_type 0=实体、1=曲面体、其余（生产侧传 -1）=全给",
    "ModelDocExtension.SelectByRay": "容差=线段到射线的垂距（只算起点前方），命中的是实体自身的边/面对象",
    "SelectionMgr.GetSelectedObjectType3": "swSelectType_e：1=边、2=面（其余取值未实测）",
    "ModelDocExtension.GetPersistReference3": "返回可复用字节串，同一对象多次调用同一串；取回走 GetObjectByPersistReference3，对不上空返回",
    "ModelDoc2._add_selection": "同一条边/面重复选中不翻倍（选择集按实体去重），替身也按 is 去重",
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
    """边线替身。长度按毫米构造，`GetLength` 返回米（复刻真实单位约定）。

    `label` 只给回归脚本断言"命中了哪条边"用（真实 SW 没有这个名字）；
    相邻面用 `adjacent_faces` 显式给，没给就抛 RuntimeError，不静默返回空表。
    """

    def __init__(self, index: int = 0, length_mm: float = 10.0,
                 start_mm: Iterable[float] = (0, 0, 0), end_mm: Iterable[float] = (0, 0, 10),
                 is_circle: bool = False, diameter_mm: Optional[float] = None,
                 selectable: bool = True, calls: Optional[Calls] = None,
                 label: str = "", adjacent_faces: Optional[Iterable["Face"]] = None):
        self.index = index
        self.length_mm = length_mm
        self.start_mm = tuple(start_mm)
        self.end_mm = tuple(end_mm)
        self.is_circle = is_circle
        self.diameter_mm = diameter_mm
        self.selectable = selectable
        self.selected = False
        self.label = label
        self.adjacent_faces = None if adjacent_faces is None else list(adjacent_faces)
        self.owner: Any = None
        self.select_calls: List[Tuple[Any, ...]] = []
        self.calls = calls or Calls()

    def __repr__(self) -> str:  # 断言失败时能一眼看出是哪条边
        return f"Edge({self.label or self.index})"

    def GetLength(self) -> float:
        return mm(self.length_mm)

    def GetCurve(self) -> Curve:
        return Curve(is_circle=self.is_circle, diameter_mm=self.diameter_mm)

    def GetStartVertex(self) -> Vertex:
        return Vertex(self.start_mm)

    def GetEndVertex(self) -> Vertex:
        return Vertex(self.end_mm)

    def GetClosestPointOn(self, x, y, z) -> List[float]:
        """边上离该点最近的点：入参米，出参 4 个数（x,y,z 米 + 0.0）。"""
        self.calls.add("GetClosestPointOn", x, y, z)
        p = nearest_point_mm(self, [m_to_mm(x), m_to_mm(y), m_to_mm(z)])
        return [mm(p[0]), mm(p[1]), mm(p[2]), 0.0]

    def GetTwoAdjacentFaces2(self) -> List["Face"]:
        """边两侧的面。没显式构造相邻面就抛错，避免"读到空表"混成正常口径。"""
        self.calls.add("GetTwoAdjacentFaces2")
        if self.adjacent_faces is None:
            raise RuntimeError("这个边没有相邻面（构造时传 adjacent_faces）")
        return list(self.adjacent_faces)

    def Select2(self, append, mark) -> bool:
        self.select_calls.append(("Select2", append, mark))
        self.calls.add("Select2", append, mark)
        self.selected = self.selectable
        if self.selectable:
            self._register_selection(append)
        return self.selectable

    def Select4(self, append, callout) -> bool:
        self.select_calls.append(("Select4", append, callout))
        self.calls.add("Select4", append, callout)
        self.selected = self.selectable
        if self.selectable:
            self._register_selection(append)
        return self.selectable

    def Select(self, append=False) -> bool:
        self.select_calls.append(("Select", append))
        self.calls.add("Select", append)
        self.selected = self.selectable
        if self.selectable:
            self._register_selection(append)
        return self.selectable

    def _register_selection(self, append: bool) -> None:
        """选中后写进所属文档的选择集（真实 SW 的 Select2/4 就是干这个）。"""
        if self.owner is not None:
            self.owner._add_selection(self, replace=not append)


class Surface(_Base):
    """面曲面替身。`IsPlane`/`IsCylinder`/... 是**属性**不是方法（见 QUIRK_REGISTRY）。"""

    def __init__(self, is_cylinder: bool = False, radius_mm: Optional[float] = None,
                 kind: str = "", identity: Optional[int] = None):
        self.is_cylinder = is_cylinder
        self.radius_mm = radius_mm
        self.kind = kind or ("cylinder" if is_cylinder else "plane")
        self.Identity = identity

    @property
    def IsPlane(self) -> bool:
        return self.kind == "plane"

    @property
    def IsCylinder(self) -> bool:
        return self.kind == "cylinder"

    @property
    def IsCone(self) -> bool:
        return self.kind == "cone"

    @property
    def IsSphere(self) -> bool:
        return self.kind == "sphere"

    @property
    def IsTorus(self) -> bool:
        return self.kind == "torus"

    def CylinderParams(self) -> List[float]:
        return [0.0, 0.0, 0.0, 0.0, 0.0, 1.0, mm(self.radius_mm) if self.radius_mm else 0.005]


class Face(_Base):
    def __init__(self, edges: Iterable[Edge] = (), is_cylinder: bool = False,
                 radius_mm: Optional[float] = None, area_mm2: Optional[float] = None,
                 box_mm: Optional[Iterable[float]] = None,
                 normal: Iterable[float] = (1.0, 0.0, 0.0),
                 material: Any = None, surface_kind: str = "",
                 identity: Optional[int] = None, name: str = "",
                 feature: Optional["Feature"] = None):
        self.name = name
        self.edges = list(edges)
        self.is_cylinder = is_cylinder
        self.radius_mm = radius_mm
        self.area_mm2 = area_mm2
        self.box_mm = tuple(float(v) for v in box_mm) if box_mm else None
        self.Normal = list(normal)
        self.material = material
        self.surface_kind = surface_kind
        self.identity = identity
        self.feature = feature

    def GetFeature(self) -> Optional["Feature"]:
        """面所属特征。真实 SW 取到的是那个特征；没构造就返回 None（无父特征的自由面）。"""
        return self.feature

    def GetEdges(self) -> List[Edge]:
        return list(self.edges)

    def GetBox(self) -> List[float]:
        """面包围盒：6 个数（min/max 三元组），单位米（真实 API 口径）。"""
        if self.box_mm is None:
            raise RuntimeError("这个面没有几何")
        return [mm(v) for v in self.box_mm]

    def GetArea(self) -> float:
        """面积：平方米（真实 API 口径，mm² ÷ 1e6）。"""
        if self.area_mm2 is None:
            raise RuntimeError("这个面没有面积")
        return float(self.area_mm2) / 1e6

    def GetMaterialPropertyValues2(self, scope=0) -> Any:
        return self.material

    def GetSurface(self) -> Surface:
        return Surface(is_cylinder=self.is_cylinder, radius_mm=self.radius_mm,
                       kind=self.surface_kind, identity=self.identity)


class Body(_Base):
    def __init__(self, edges: Iterable[Edge] = (), faces: Iterable[Face] = (),
                 is_solid: bool = True, volume_mm3: Optional[float] = None,
                 box_mm: Optional[Iterable[float]] = None, name: str = "",
                 material: Any = None, face_count: Optional[int] = None,
                 vertex_count: Optional[int] = None, hidden: bool = False,
                 type_id: int = 0):
        self.Name = name
        self.MaterialPropertyValues2 = material
        self.face_count = face_count
        self.vertex_count = vertex_count
        self.hidden = bool(hidden)
        self.type_id = int(type_id)
        self.hide_calls: List[bool] = []
        self.select_calls: List[Tuple[str, bool, int]] = []
        self.owner: Any = None
        self.edges = list(edges)
        self.faces = list(faces)
        self.is_solid = is_solid
        self.volume_mm3 = volume_mm3
        self.box_mm = tuple(float(v) for v in box_mm) if box_mm else None

    def GetEdges(self) -> List[Edge]:
        return list(self.edges)

    def GetFaces(self) -> List[Face]:
        return list(self.faces)

    def IsSolid(self) -> bool:
        return self.is_solid

    # ---- 选择（口径与 Feature 一致：记录成员名、append、mark） ----
    def Select(self, append: bool = False, mark: int = 0) -> bool:
        self.select_calls.append(("Select", bool(append), int(mark)))
        self._register_selection(append)
        return True

    def Select2(self, append: bool, mark: int) -> bool:
        self.select_calls.append(("Select2", bool(append), int(mark)))
        self._register_selection(append)
        return True

    def Select4(self, append: bool, callout=None) -> bool:
        self.select_calls.append(("Select4", bool(append), 0))
        self._register_selection(append)
        return True

    def _register_selection(self, append: bool) -> None:
        if self.owner is not None:
            self.owner._add_selection(self, replace=not append)

    def GetFaceCount(self) -> int:
        return int(self.face_count) if self.face_count is not None else len(self.faces)

    def GetVertexCount(self) -> int:
        return int(self.vertex_count or 0)

    def GetType(self) -> int:
        """0=实体体，1=曲面体（真实口径）。"""
        return self.type_id

    def IsHidden(self) -> bool:
        return self.hidden

    def HideBody(self, hide=True) -> bool:
        self.hide_calls.append(bool(hide))
        self.hidden = bool(hide)
        return True

    def GetMassProperties(self, accuracy: float = 1.0) -> List[float]:
        """IMassProperty-式数组：前三个是质心（米），第 4 个是体积（立方米）。"""
        vol = (float(self.volume_mm3 or 0.0)) / 1e9
        return [0.0, 0.0, 0.0, vol, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]

    def GetBodyBox(self) -> List[float]:
        """包络盒：6 个数（x1,y1,z1,x2,y2,z2），单位米（真实 API 口径）。"""
        if self.box_mm is None:
            raise RuntimeError("这个体没有几何")
        return [mm(v) for v in self.box_mm]

    def GetExtremePoint(self, dx, dy, dz, ox=0.0, oy=0.0, oz=0.0):
        """沿方向取体上极值点：返回 (True, x, y, z)（米）。

        取包围盒在该方向上的极限角点——对盒体模型是精确的，对旋转/曲面体只是
        近似；`solid_box_mm` 拿它当"紧盒"，所以这里只对齐方向语义，不当几何真值。
        """
        if self.box_mm is None:
            return (False, 0.0, 0.0, 0.0)
        d = (float(dx), float(dy), float(dz))
        pick = []
        for axis in range(3):
            lo, hi = self.box_mm[axis], self.box_mm[axis + 3]
            pick.append(mm(hi if d[axis] > 0 else lo))
        return (True, pick[0], pick[1], pick[2])


def _unit(v: Iterable[float]) -> List[float]:
    vals = [float(x) for x in v]
    n = math.sqrt(sum(x * x for x in vals)) or 1.0
    return [x / n for x in vals]


def segment_ray_dist_mm(a: Iterable[float], b: Iterable[float],
                        origin_mm: Iterable[float], direction: Iterable[float]) -> float:
    """线段到射线（起点 + 单位方向，只朝前）的最近距离（mm）。

    这就是 `SelectByRay` 的 `radius` 口径：**到射线的垂距**，而且只算射线前方
    （起点身后的实体打不到）。两支点：①`_edge_pick_info` 的注释明确写了
    "originDistMm 是沿射线前进方向的距离，与 ray_radius_mm（射线垂距容差）
    不是一个口径"；②`sw_feature.fillet` 用"斜向射线对准边中点 + 1mm 容差"，
    按起点距离算需要 5mm 才命中，与生产实际回包不符。
    """
    a = [float(v) for v in a]
    b = [float(v) for v in b]
    p = [float(v) for v in origin_mm]
    d = _unit(direction)
    ab = [b[i] - a[i] for i in range(3)]
    ap = [a[i] - p[i] for i in range(3)]
    s0 = sum(ap[i] * d[i] for i in range(3))
    s1 = s0 + sum(ab[i] * d[i] for i in range(3))
    nab2 = sum(v * v for v in ab)
    nap2 = sum(v * v for v in ap)
    abap = sum(ab[i] * ap[i] for i in range(3))
    dad = sum(ab[i] * d[i] for i in range(3))
    # 垂直距离平方 f(u) = A u² + B u + C
    qua = nab2 - dad * dad
    qub = 2.0 * (abap - s0 * dad)
    cands = [0.0, 1.0]
    if abs(s1 - s0) > 1e-12:
        u_zero = -s0 / (s1 - s0)          # 越过分界 s=0 的位置
        if 0.0 <= u_zero <= 1.0:
            cands.append(u_zero)
    if qua > 1e-18:
        u_min = -qub / (2.0 * qua)        # 垂距极小的位置
        if 0.0 <= u_min <= 1.0:
            cands.append(u_min)
    best = float("inf")
    for u in cands:
        q = [a[i] + ab[i] * u for i in range(3)]
        vec = [q[i] - p[i] for i in range(3)]
        s = sum(vec[i] * d[i] for i in range(3))
        if s < 0.0:                        # 起点身后：按到起点的直线距离
            dist = math.sqrt(sum(v * v for v in vec))
        else:                              # 前方：到射线的垂距
            dist = math.sqrt(max(0.0, sum(v * v for v in vec) - s * s))
        best = min(best, dist)
    return best


def box_body(box_mm: Iterable[float], label_prefix: str = "") -> Body:
    """按包围盒造一个"长方体实体"替身：12 条直线边 + 6 个平面。

    给需要"射线真能打到实体棱上"的回归脚本用。盒里的角点就是真实几何，
    不让替身凭包围盒凭空造一条几何未知的边——那样 `SelectByRay` 命中与否
    就与被测代码无关了。`label` 供断言"命中了哪条边"（真实 SW 没有这个名字）。
    """
    x0, y0, z0, x1, y1, z1 = (float(v) for v in box_mm[:6])
    pairs = [
        # 沿 Z 的 4 条竖棱
        ((x0, y0, z0), (x0, y0, z1)), ((x1, y0, z0), (x1, y0, z1)),
        ((x1, y1, z0), (x1, y1, z1)), ((x0, y1, z0), (x0, y1, z1)),
        # 沿 X 的 4 条
        ((x0, y0, z0), (x1, y0, z0)), ((x0, y1, z0), (x1, y1, z0)),
        ((x0, y0, z1), (x1, y0, z1)), ((x0, y1, z1), (x1, y1, z1)),
        # 沿 Y 的 4 条
        ((x0, y0, z0), (x0, y1, z0)), ((x1, y0, z0), (x1, y1, z0)),
        ((x0, y0, z1), (x0, y1, z1)), ((x1, y0, z1), (x1, y1, z1)),
    ]
    edges = []
    for i, (a, b) in enumerate(pairs):
        length = math.sqrt(sum((b[k] - a[k]) ** 2 for k in range(3)))
        edges.append(Edge(index=i, label=f"{label_prefix}e{i}", length_mm=length,
                          start_mm=a, end_mm=b, adjacent_faces=[]))
    faces = [
        Face(area_mm2=(y1 - y0) * (z1 - z0), box_mm=(x0, y0, z0, x0, y1, z1),
             normal=(-1.0, 0.0, 0.0), surface_kind="plane", name="x-"),
        Face(area_mm2=(y1 - y0) * (z1 - z0), box_mm=(x1, y0, z0, x1, y1, z1),
             normal=(1.0, 0.0, 0.0), surface_kind="plane", name="x+"),
        Face(area_mm2=(x1 - x0) * (z1 - z0), box_mm=(x0, y0, z0, x1, y0, z1),
             normal=(0.0, -1.0, 0.0), surface_kind="plane", name="y-"),
        Face(area_mm2=(x1 - x0) * (z1 - z0), box_mm=(x0, y1, z0, x1, y1, z1),
             normal=(0.0, 1.0, 0.0), surface_kind="plane", name="y+"),
        Face(area_mm2=(x1 - x0) * (y1 - y0), box_mm=(x0, y0, z0, x1, y1, z0),
             normal=(0.0, 0.0, -1.0), surface_kind="plane", name="z-"),
        Face(area_mm2=(x1 - x0) * (y1 - y0), box_mm=(x0, y0, z1, x1, y1, z1),
             normal=(0.0, 0.0, 1.0), surface_kind="plane", name="z+"),
    ]
    volume = (x1 - x0) * (y1 - y0) * (z1 - z0)
    return Body(edges=edges, faces=faces, is_solid=True, volume_mm3=volume,
                box_mm=(x0, y0, z0, x1, y1, z1))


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

class VolumeEngine(_Base):
    """离线体积记账：草图轮廓面积 × 拉伸深度 ≈ 材料增减量。

    存在的理由：`sw_feature.extrude(cut=True)` 写后要复核"切除后体积必须减少"
    （CUT_ZERO_REMOVAL）。无 CAD 时体积恒为常数，这条护栏永远判失败，离线
    就永远走不通切除。这里按草图轮廓做面积估算，只保证**方向与量级可判**，
    **不做真实布尔运算**，回包里的体积只能当方向性证据，不能当几何真值。
    """

    def __init__(self, scale: float = 1.0):
        self.scale = float(scale)

    def sketch_area_mm2(self, sketch) -> float:
        """闭合轮廓面积：线段环走鞋带公式（取绝对值最大的一环），圆按 πr²。"""
        segs = list(getattr(sketch, "segments", []) or [])
        circles = [s for s in segs if getattr(s, "kind", "") == "Circle"]
        if circles:
            return sum(math.pi * float(s.radius_mm or 0.0) ** 2 for s in circles)
        pts = []
        for seg in segs:
            if getattr(seg, "kind", "") != "Line":
                continue
            for p in (getattr(seg, "start", None), getattr(seg, "end", None)):
                if p is None:
                    continue
                xy = (float(p.x_mm), float(p.y_mm))
                if not pts or pts[-1] != xy:
                    pts.append(xy)
        if len(pts) < 3:
            return 0.0
        acc = 0.0
        for i in range(len(pts)):
            x1, y1 = pts[i][0], pts[i][1]
            x2, y2 = pts[(i + 1) % len(pts)][0], pts[(i + 1) % len(pts)][1]
            acc += x1 * y2 - x2 * y1
        return abs(acc) / 2.0

    def delta_mm3(self, sketch, depth_mm: float) -> float:
        return self.sketch_area_mm2(sketch) * abs(float(depth_mm)) * self.scale


class Feature(_Base):
    """特征替身。`GetTypeName2` 按动态派发口径做成属性（取即得类型名）。

    `next_feature` 用于复刻特征树的 `FirstFeature` / `GetNextFeature` 链式遍历：
    真实代码拿一个特征只能靠 `GetNextFeature` 往下走，替身必须同样链接。
    """

    def __init__(self, name: str = "Feature1", kind: str = "Boss-Extrude",
                 suppressed: bool = False, specific: Any = None,
                 instances: int = 1, type_raises: bool = False):
        self.Name = name
        self.kind = kind
        # 复刻「读类型失败」现场（COM 偶发抛错）：取 GetTypeName2 直接抛，
        # 用来验证调用方在类型读不到时是否按「不是草图」保守跳过，而不是盲删。
        self.type_raises = type_raises
        self.suppressed = suppressed
        self.next_feature: Optional["Feature"] = None
        self.specific = specific
        self.instances = int(instances)
        self.owner: Any = None
        self.subs: List["Feature"] = []
        self._next_sub: Optional["Feature"] = None
        self.select_calls: List[Tuple[Any, ...]] = []

    def GetFirstSubFeature(self) -> Optional["Feature"]:
        return self.subs[0] if self.subs else None

    def GetNextSubFeature(self) -> Optional["Feature"]:
        return self._next_sub

    def _link_subs(self, subs: List["Feature"]) -> None:
        """把子特征建成链：每个子特征的 GetNextSubFeature 指向下一个，最后一个指 None。"""
        self.subs = list(subs)
        for i, sub in enumerate(self.subs):
            sub._next_sub = self.subs[i + 1] if i + 1 < len(self.subs) else None

    def GetInstancesCount(self) -> int:
        return self.instances

    def GetErrorCode2(self, *args) -> int:
        return 0

    def GetErrorCode(self) -> int:
        return 0

    @property
    def GetTypeName2(self) -> str:
        if self.type_raises:
            raise RuntimeError("COM 读类型失败")
        return self.kind

    def IsSuppressed(self) -> bool:
        return self.suppressed

    def GetNextFeature(self) -> Optional["Feature"]:
        return self.next_feature

    def GetSpecificFeature2(self) -> Any:
        return self.specific

    def Select2(self, append=False, mark=0) -> bool:
        self.select_calls.append(("Select2", append, mark))
        self._register_selection(append)
        return True

    def Select4(self, append=False, callout=None) -> bool:
        self.select_calls.append(("Select4", append, callout))
        self._register_selection(append)
        return True

    def Select(self, append=False) -> bool:
        self.select_calls.append(("Select", append))
        self._register_selection(append)
        return True

    def _register_selection(self, append: bool) -> None:
        if self.owner is not None:
            self.owner._add_selection(self, replace=not append)


class SelMgr(_Base):
    def __init__(self, owner: "Doc"):
        self._owner = owner
        self.calls = owner.calls

    def GetSelectedObjectCount2(self, mark: int = -1) -> int:
        self.calls.add("GetSelectedObjectCount2", mark)
        return len(self._owner.selected_objects)

    def GetSelectedObject6(self, index: int, mark: int = -1):
        self.calls.add("GetSelectedObject6", index, mark)
        rows = self._owner.selected_objects
        expect(0 <= index - 1 < len(rows), f"选中对象第 {index} 个不存在（共 {len(rows)} 个）")
        return rows[index - 1]

    def GetSelectedObjectType3(self, index: int, mark: int = -1) -> int:
        """选中对象的 swSelectType_e：1=边、2=面。

        只登记这两种：`_pick_edges_by_ray` 用 `!= 1` 跳过非边实体，边/面之外
        （实体、特征、草图）的枚举值我们没实机核过，直接抛错，不猜数字。
        """
        self.calls.add("GetSelectedObjectType3", index, mark)
        rows = self._owner.selected_objects
        expect(0 <= index - 1 < len(rows), f"选中对象第 {index} 个不存在（共 {len(rows)} 个）")
        obj = rows[index - 1]
        kinds = ((Edge, 1), (Face, 2))
        for cls, value in kinds:
            if isinstance(obj, cls):
                return value
        raise RuntimeError(
            f"GetSelectedObjectType3 未登记 {type(obj).__name__} 的 swSelectType_e 取值")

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
        self.fillet_result = Feature("圆角1", "Fillet")
        self.chamfer_result = Feature("倒角1", "Chamfer")
        self.extrude_result = Feature("凸台-拉伸1", "Boss-Extrude")
        self.cut_result = Feature("切除-拉伸1", "Cut-Extrude")
        # 各前缀的序号：与真实 SW 一致，删了再建会接着长序号，不会回退
        self.seq: Dict[str, int] = {}

    def _emit(self, prefix: str, kind: str, instances: int = 1) -> Feature:
        """建特征并挂进特征树（真实 SW 建完即出现在树里）。

        若此刻选择集里有草图特征，就把它记成本特征的子特征——真实 SW 里
        拉伸/切除的子特征链就是被消耗的草图，孤草图判定（sketch_bounds）靠它。
        """
        profile = None
        for obj in reversed(self._owner.selected_objects):
            if isinstance(obj, Feature) and obj.kind == "ProfileFeature":
                profile = obj
                break
        n = self.seq.get(prefix, 0) + 1
        self.seq[prefix] = n
        feat = self._owner._append_feature(
            Feature(f"{prefix}{n}", kind, instances=instances))
        if profile is not None:
            feat._link_subs([profile])
        return feat

    def GetFeatureCount(self, *args) -> int:
        self.calls.add("GetFeatureCount", *args)
        return self._owner.GetFeatureCount()

    def InsertMoveCopyBody2(self, *args) -> Feature:
        """实体移动/复制：前 10 参是平移+欧拉角+中心（米/弧度），args[10] 复制标志、args[11] 份数。

        复制时按选中实体新增等价实体（真 API 是同一份几何多出实体），并清空选择集。
        """
        self.calls.add("InsertMoveCopyBody2", *args)
        doc = self._owner
        is_copy = bool(args[10]) if len(args) > 10 else False
        num = int(args[11]) if len(args) > 11 else 1
        picked = [o for o in doc.selected_objects if isinstance(o, Body)]
        feat = self._emit("实体-移动/复制", "MoveCopyBody")
        if is_copy and picked:
            for src in picked:
                for _ in range(max(num, 1)):
                    doc.bodies = list(doc.bodies or []) + [Body(
                        is_solid=src.is_solid, volume_mm3=src.volume_mm3,
                        box_mm=src.box_mm, name=src.Name)]
        doc.ClearSelection2(True)
        return feat

    def GetFeatures(self, visible_only: bool = True) -> List[Feature]:
        self.calls.add("GetFeatures", visible_only)
        return list(self._owner.features)

    def _require_selection(self, member: str) -> None:
        if self._owner.selection_count <= 0:
            raise TypeError(_UNSIGNED_MEMBER_ERROR)

    def FeatureFillet(self, *args) -> Feature:
        self.calls.add("FeatureFillet", *args)
        self._require_selection("FeatureFillet")
        self.fillet_result = self._emit("圆角", "Fillet")
        return self.fillet_result

    def FeatureFillet3(self, *args) -> Feature:
        self.calls.add("FeatureFillet3", *args)
        self._require_selection("FeatureFillet3")
        self.fillet_result = self._emit("圆角", "Fillet")
        return self.fillet_result

    def InsertFeatureChamfer(self, *args) -> Feature:
        self.calls.add("InsertFeatureChamfer", *args)
        self._require_selection("InsertFeatureChamfer")
        self.chamfer_result = self._emit("倒角", "Chamfer")
        return self.chamfer_result

    def FeatureExtrusion3(self, *args) -> Feature:
        self.calls.add("FeatureExtrusion3", *args)
        self.extrude_result = self._emit("凸台-拉伸", "Boss-Extrude")
        self._book_volume(args, add=True)
        return self.extrude_result

    def FeatureCut4(self, *args) -> Feature:
        self.calls.add("FeatureCut4", *args)
        self.cut_result = self._emit("切除-拉伸", "Cut-Extrude")
        self._book_volume(args, add=False)
        return self.cut_result

    def _book_volume(self, args, add: bool) -> None:
        """有 VolumeEngine 时按"轮廓面积×深度"记账；没有就保持体积不变。"""
        engine = getattr(self._owner, "volume_engine", None)
        if engine is None:
            return
        sketch = None
        for obj in reversed(self._owner.selected_objects):
            if isinstance(obj, Sketch):
                sketch = obj
                break
            cand = getattr(obj, "specific", None)
            if isinstance(cand, Sketch):
                sketch = cand
                break
        if sketch is None:
            sketch = self._owner.SketchManager.last_sketch
        if sketch is None:
            return
        depth_mm = abs(float(args[5])) * 1000.0 if len(args) > 5 else 0.0
        delta = engine.delta_mm3(sketch, depth_mm)
        self._owner.volume_mm3 = (self._owner.volume_mm3 + delta if add
                                  else max(0.0, self._owner.volume_mm3 - delta))
        self._owner.mass.volume_mm3 = self._owner.volume_mm3

    def FeatureLinearPattern2(self, *args) -> Feature:
        self.calls.add("FeatureLinearPattern2", *args)
        self._require_selection("FeatureLinearPattern2")
        count = int(args[0]) if args else 2
        return self._emit("线性阵列", "LPattern", instances=count)

    def FeatureCircularPattern2(self, *args) -> Feature:
        self.calls.add("FeatureCircularPattern2", *args)
        self._require_selection("FeatureCircularPattern2")
        count = int(args[0]) if args else 2
        return self._emit("圆周阵列", "CirPattern", instances=count)


class SketchPoint(_Base):
    """草图画点。X/Y/Z 是**米**（真实 API 单位），构造时按毫米给。"""

    def __init__(self, x_mm: float = 0.0, y_mm: float = 0.0, z_mm: float = 0.0):
        self.x_mm, self.y_mm, self.z_mm = float(x_mm), float(y_mm), float(z_mm)

    @property
    def X(self) -> float:
        return mm(self.x_mm)

    @property
    def Y(self) -> float:
        return mm(self.y_mm)

    @property
    def Z(self) -> float:
        return mm(self.z_mm)


class SketchSegment(_Base):
    """草图线段/圆/圆弧替身。

    `GetLength` 与真实一致：返回**米**。草图层零覆盖是此前最大的盲区，
    这条替身就是为了让 `sw_sketch.sketch()` 能在无 SolidWorks 环境跑完。
    """

    KINDS = ("Line", "Arc", "Circle", "Spline", "Ellipse", "Centerline", "Point")

    def __init__(self, kind: str = "Line", start_mm=(0.0, 0.0, 0.0),
                 end_mm=(10.0, 0.0, 0.0), radius_mm: Optional[float] = None,
                 construction: bool = False, seg_id: int = 1):
        expect(kind in self.KINDS, f"未知草图段类型 {kind}")
        self.kind = kind
        self.start = SketchPoint(*start_mm)
        self.end = SketchPoint(*end_mm)
        self.radius_mm = radius_mm
        self.ConstructionGeometry = construction
        self.id = seg_id
        self.select_calls: List[Tuple[Any, ...]] = []

    @property
    def GetTypeName2(self) -> str:
        return self.kind

    def GetStartPoint(self) -> SketchPoint:
        return self.start

    def GetEndPoint(self) -> SketchPoint:
        return self.end

    def GetLength(self) -> float:
        if self.kind == "Circle" and self.radius_mm is not None:
            return 2.0 * math.pi * mm(self.radius_mm)
        dx = self.end.x_mm - self.start.x_mm
        dy = self.end.y_mm - self.start.y_mm
        dz = self.end.z_mm - self.start.z_mm
        return mm(math.sqrt(dx * dx + dy * dy + dz * dz))

    def IsCircle(self) -> bool:
        return self.kind == "Circle"

    def GetRadius(self) -> float:
        expect(self.radius_mm is not None, "非圆段没有半径")
        return mm(self.radius_mm)

    def Select2(self, append, mark) -> bool:
        self.select_calls.append(("Select2", append, mark))
        return True

    def Select4(self, append, callout) -> bool:
        self.select_calls.append(("Select4", append, callout))
        return True

    def Select(self, append=False) -> bool:
        self.select_calls.append(("Select", append))
        return True


class Transform(_Base):
    """`ITransform` 替身：`ArrayData` 按**紧凑 12 数**口径给（与 `spatial.frame_from_model_to_sketch` 一致，
    2026-12-22 实机复核过）：前 9 个是列主序 3×3 旋转，9..11 是平移（米），其余补 0/1。

    默认单位阵 = "草图局部坐标与模型坐标同向同原点"。只有前视基准面严格如此，
    其它面上的草图用它只够跑通读数，不能当几何真值（验收要实机对账）。
    """

    def __init__(self, array: Optional[Iterable[float]] = None):
        self.ArrayData = list(array) if array else [
            1.0, 0.0, 0.0,
            0.0, 1.0, 0.0,
            0.0, 0.0, 1.0,
            0.0, 0.0, 0.0,
            0.0, 0.0, 0.0, 1.0,
        ]


class Sketch(_Base):
    """草图对象替身（`ISketch`）：段与点从这里回读。"""

    def __init__(self, name: str = "Sketch1"):
        self.Name = name
        self.segments: List[SketchSegment] = []
        self.ModelToSketchTransform = Transform()

    def GetSketchSegments(self) -> List[SketchSegment]:
        return list(self.segments)

    def GetSketchPoints2(self) -> List[SketchPoint]:
        points: List[SketchPoint] = []
        for seg in self.segments:
            points.extend([seg.start, seg.end])
        return points

    def GetSketchPoints(self) -> List[SketchPoint]:
        return self.GetSketchPoints2()

    def GetRelations(self) -> int:
        return 0


class SketchMgr(_Base):
    """SketchManager 替身：进出草图 + 画图元。

    `InsertSketch(True)` 在真实 API 里是**进出共用**：不在草图里就进，已在就退。
    替身按同样语义维护 `ActiveSketch`，这样 `sw_sketch.sketch()` 的进/出两段
    才能都被测到。
    """

    def __init__(self, owner: "Doc"):
        self._owner = owner
        self.calls = owner.calls
        self._active: Optional[Sketch] = None
        self.last_sketch: Optional[Sketch] = None
        self._seq = 0

    @property
    def ActiveSketch(self) -> Optional[Sketch]:
        return self._active

    def InsertSketch(self, update: bool = True) -> None:
        self.calls.add("InsertSketch", update)
        if self._active is None:
            self._seq += 1
            self._active = Sketch(f"草图{self._seq}")
            self._owner._append_feature(Feature(self._active.Name, "ProfileFeature",
                                                specific=self._active))
        else:
            self.last_sketch = self._active
            self._active = None
        return None

    def Insert3DSketch(self, update: bool = True) -> None:
        self.calls.add("Insert3DSketch", update)
        return self.InsertSketch(update)

    def _require_active(self, member: str) -> Sketch:
        if self._active is None:
            # 真实 SolidWorks 在非草图态调 CreateLine 会直接报错
            raise RuntimeError(f"{member} 需要先进入草图")
        return self._active

    def _new_segment(self, kind: str, start_mm, end_mm, radius_mm=None) -> SketchSegment:
        sketch = self._require_active(kind)
        seg = SketchSegment(kind=kind, start_mm=start_mm, end_mm=end_mm,
                            radius_mm=radius_mm, seg_id=len(sketch.segments) + 1)
        sketch.segments.append(seg)
        return seg

    def CreateLine(self, x1, y1, z1, x2, y2, z2) -> SketchSegment:
        self.calls.add("CreateLine")
        # 入参是米（真实 API 单位），替身内部一律存毫米 → 必须 m_to_mm
        return self._new_segment("Line", (m_to_mm(x1), m_to_mm(y1), m_to_mm(z1)),
                                 (m_to_mm(x2), m_to_mm(y2), m_to_mm(z2)))

    def CreateCenterLine(self, x1, y1, z1, x2, y2, z2) -> SketchSegment:
        self.calls.add("CreateCenterLine")
        seg = self._new_segment("Centerline", (m_to_mm(x1), m_to_mm(y1), m_to_mm(z1)),
                                (m_to_mm(x2), m_to_mm(y2), m_to_mm(z2)))
        seg.ConstructionGeometry = True
        return seg

    def CreateCircle(self, xc, yc, zc, xp, yp, zp) -> SketchSegment:
        self.calls.add("CreateCircle")
        cx, cy, cz = m_to_mm(xc), m_to_mm(yc), m_to_mm(zc)
        px, py = m_to_mm(xp), m_to_mm(yp)
        radius_mm = math.sqrt((px - cx) ** 2 + (py - cy) ** 2)
        return self._new_segment("Circle", (cx, cy, cz), (cx, cy, cz),
                                 radius_mm=radius_mm)

    def CreateArc(self, *args) -> SketchSegment:
        self.calls.add("CreateArc", *args)
        return self._new_segment("Arc", (0.0, 0.0, 0.0), (10.0, 0.0, 0.0))

    def CreatePoint(self, x, y, z) -> SketchPoint:
        self.calls.add("CreatePoint")
        return SketchPoint(m_to_mm(x), m_to_mm(y), m_to_mm(z))

    def CreateSpline3(self, *args) -> SketchSegment:
        self.calls.add("CreateSpline3", *args)
        return self._new_segment("Spline", (0.0, 0.0, 0.0), (10.0, 0.0, 0.0))

    def CreateEllipse(self, *args) -> SketchSegment:
        self.calls.add("CreateEllipse", *args)
        return self._new_segment("Ellipse", (0.0, 0.0, 0.0), (10.0, 0.0, 0.0))

    def AddToDB(self, value: bool = True) -> bool:
        self.calls.add("AddToDB", value)
        return True

    def SketchModifyRotate(self, cx, cy, cz, angle_rad) -> bool:
        self.calls.add("SketchModifyRotate", cx, cy, cz, angle_rad)
        return True


class Ext(_Base):
    """ModelDocExtension 替身。

    `SaveAs(Name, Version, Options, ExportData, Errors, Warnings)` 会真写文件，
    并把 `errors/warnings` 回写到 byref VARIANT —— 保存护栏那套断言要靠它。
    """

    def __init__(self, owner: "Doc"):
        self._owner = owner
        self.calls = owner.calls
        self.select_by_id_calls: List[Tuple[Any, ...]] = []
        self.select_by_ray_calls: List[Tuple[Any, ...]] = []
        # 每条射线一条回执：起点/容差/命中的边或面/跳过（无最近点口径的圆边）
        self.ray_receipts: List[Dict[str, Any]] = []
        # None = 按名字自动判定（能对上文档里的特征/基准面就算选中）；
        # True/False = 强制成功/失败，供"选不中"这类分支用
        self.select_result: Optional[bool] = None
        self.save_bytes: Optional[bytes] = b"fake-sldprt"
        self.save_errors = 0
        self.save_warnings = 0
        self.write_paths: List[str] = []
        # 持久引用：真实 SW 给的是 Byte 数组，跨会话/id 稳定；替身按对象身份记账
        self.persist_registry: Dict[bytes, Any] = {}

    def GetPersistReference3(self, obj: Any) -> List[int]:
        """给对象发一串可复用的持久引用字节。同一对象多次调用返回同一串。"""
        self.calls.add("GetPersistReference3")
        for raw, kept in self.persist_registry.items():
            if kept is obj:
                return list(raw)
        raw = bytes([0x50, 0x52, len(self.persist_registry) & 0xFF])
        self.persist_registry[raw] = obj
        return list(raw)

    def GetObjectByPersistReference3(self, raw: Any, err: Any = None) -> Any:
        """按持久引用取回对象；对不上返回 None（真实 SW 也是空返回 + 错误码）。"""
        self.calls.add("GetObjectByPersistReference3")
        try:
            key = bytes(int(v) & 0xFF for v in list(raw))
        except Exception:  # noqa: BLE001
            key = bytes(raw or b"")
        return self.persist_registry.get(key)

    def SelectByID2(self, name=None, type_name=None, *args):
        self.select_by_id_calls.append((name, type_name) + args)
        self.calls.add("SelectByID2", name, type_name)
        if self.select_result is False:
            return False
        if self.select_result is True:
            self._owner._add_selection(name)
            return True
        known = {feat.Name for feat in self._owner.features}
        hit = str(name or "") in known
        if hit:
            self._owner._add_selection(name)
        return hit

    def SelectByRay(self, x, y, z, dx, dy, dz, radius, type_wanted=0,
                    append=False, mark=0, option=0):
        """11 参口径（本机实测）。type_wanted: 1=边、2=面。

        边的命中口径是**线段到射线的垂距 ≤ 容差**（只算射线前方），见
        `segment_ray_dist_mm`：生产的射线是"从起点外侧斜着对准目标"，
        按到起点的距离算会系统性漏命中。注意 `originDistMm`（起点到边的
        直线距离）是另一个口径，用于候选回执，不能拿来判命中。
        命中的是**实体自己的边/面对象**（真实 SW 选中的就是那个实体）。
        """
        self.select_by_ray_calls.append((x, y, z, dx, dy, dz, radius,
                                         type_wanted, append, mark, option))
        self.calls.add("SelectByRay", type_wanted, append)
        origin_mm = [m_to_mm(x), m_to_mm(y), m_to_mm(z)]
        radius_mm = m_to_mm(radius)
        bodies = list(self._owner.GetBodies2(-1, True) or [])
        if int(type_wanted) == 1:
            hits, skipped = self._ray_edges(bodies, origin_mm, radius_mm, [dx, dy, dz])
        else:
            hits, skipped = self._ray_faces(bodies, origin_mm, [dx, dy, dz], radius_mm)
        if not append:
            self._owner.selected_objects = []
            self._owner.selection_count = 0
        for obj in hits:
            # 真实 SW 选同一实体两次不会翻倍（按"边"去重，不是按射线点）
            if any(obj is old for old in self._owner.selected_objects):
                continue
            self._owner._add_selection(obj)
        self.ray_receipts.append({
            "origin_mm": [round(v, 6) for v in origin_mm],
            "radius_mm": radius_mm,
            "type_wanted": int(type_wanted),
            "append": bool(append),
            "hits": [self._label_of(o) for o in hits],
            "count": len(hits),
            "skipped": skipped,
        })
        return bool(hits)

    @staticmethod
    def _label_of(obj: Any) -> str:
        return getattr(obj, "label", "") or f"{type(obj).__name__}#{getattr(obj, 'index', '')}"

    def _ray_edges(self, bodies, origin_mm, radius_mm, direction):
        """边级射线命中：按"线段到射线的垂距 ≤ 容差"判（见 segment_ray_dist_mm）。

        圆边跳过并记进 skipped：圆弧的最近点/垂距口径未实机核过，不编造。
        """
        hits, skipped = [], []
        for body in bodies:
            for edge in list(getattr(body, "edges", None) or []):
                if getattr(edge, "is_circle", False):
                    skipped.append(self._label_of(edge))
                    continue
                dist = segment_ray_dist_mm(edge.start_mm, edge.end_mm,
                                           origin_mm, direction)
                if dist <= radius_mm + 1e-6:
                    hits.append(edge)
        return hits, skipped

    def _ray_faces(self, bodies, origin_mm, direction, radius_mm):
        """面级射线命中：沿射线采样找面上/盒内落点（旧口径保留，供 feat_pick 类用）。"""
        hits, skipped = [], []
        d = [float(v) for v in direction]
        norm = math.sqrt(sum(v * v for v in d)) or 1.0
        d = [v / norm for v in d]
        faces = []
        for body in bodies:
            faces.extend(list(getattr(body, "faces", None) or []))
        for face in faces:
            box = getattr(face, "box_mm", None)
            if not box:
                skipped.append(self._label_of(face))
                continue
            lo, hi = box[:3], box[3:6]
            for step in range(0, 200):
                t = step * 0.5
                q = [origin_mm[i] + d[i] * t for i in range(3)]
                if all(lo[i] - radius_mm <= q[i] <= hi[i] + radius_mm for i in range(3)):
                    hits.append(face)
                    break
        return hits, skipped

    def CreateMassProperty(self) -> Mass:
        self.calls.add("CreateMassProperty")
        return self._owner.mass

    def GetLastFeatureAdded(self) -> Optional["Feature"]:
        self.calls.add("GetLastFeatureAdded")
        return self._owner._last_feature

    @property
    def NeedsRebuild2(self) -> bool:
        # 真实 SW 是属性；保存前"重建后仍待重建"这条判据靠它
        self.calls.add("NeedsRebuild2")
        return bool(self._owner.needs_rebuild)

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
        planes: 零件是否默认带三个基准面（真实零件有）；预检类回归要「空树但可读」
            时传 False，否则 FirstFeature 不为 None，会和「空树」混淆
    """

    def __init__(self, kind: str = "part", title: str = "Part1", path: str = "",
                 box_mm: Optional[Iterable[float]] = None, material: Optional[str] = None,
                 solid_bodies: int = 1, surface_bodies: int = 0,
                 volume_mm3: float = 1234.5, mass_kg: float = 0.0,
                 dispatch: str = "method", dirty: bool = False,
                 read_only: bool = False, rebuild_ok: bool = True,
                 planes: bool = True, bodies: Optional[Iterable["Body"]] = None):
        expect(kind in ("part", "asm", "drw"), f"未知文档类型 {kind}")
        expect(dispatch in ("method", "dynamic"), f"未知派发模式 {dispatch}")
        self.kind = kind
        self._title = title
        self._path = path
        self.box_mm = tuple(float(v) for v in box_mm) if box_mm else None
        self.MaterialIdName = material
        self.solid_bodies = solid_bodies
        self.surface_bodies = surface_bodies
        # 需要「带具体面/外观的实体」时传 bodies；传了就不再用条数造空体
        self.bodies: Optional[List["Body"]] = list(bodies) if bodies is not None else None
        for body in self.bodies or []:
            body.owner = self
            for edge in getattr(body, "edges", []) or []:
                edge.owner = self
            for face in getattr(body, "faces", []) or []:
                face.owner = self
        self.volume_mm3 = volume_mm3
        self.volume_engine: Optional[VolumeEngine] = None
        self.mass = Mass(mass_kg=mass_kg, volume_mm3=volume_mm3)
        self.dispatch = dispatch
        self.dirty = dirty
        self.needs_rebuild = False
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
        self.features: List[Feature] = []
        self._last_feature: Optional[Feature] = None
        if kind == "part" and planes:
            # 真实零件默认带三个基准面；`_pick_plane` 读树找 RefPlane，替身照给
            for name in ("前视基准面", "上视基准面", "右视基准面"):
                self._append_feature(Feature(name, "RefPlane"))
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
        if self.bodies is not None:
            # 0=只要实体、1=只要曲面体、其余（生产侧用 -1）=全给
            if body_type == 0:
                picked = [b for b in self.bodies if bool(b.is_solid)]
            elif body_type == 1:
                picked = [b for b in self.bodies if not bool(b.is_solid)]
            else:
                picked = list(self.bodies)
            # visible_only=True 时真 API 只给可见体；隐藏体由 HideBody 翻转
            return [b for b in picked if not b.hidden] if visible_only else picked
        return ([Body(is_solid=True, volume_mm3=self.volume_mm3, box_mm=self.box_mm)
                 for _ in range(self.solid_bodies)]
                + [Body(is_solid=False, volume_mm3=None, box_mm=self.box_mm)
                   for _ in range(self.surface_bodies)])

    def ForceRebuild3(self, silent) -> bool:
        self.calls.add("ForceRebuild3", silent)
        return self.rebuild_ok

    def EditRebuild3(self) -> bool:
        # 零件/装配：正常方法（图纸件的怪癖在 Drw 里单独覆盖）
        self.calls.add("EditRebuild3")
        return self.rebuild_ok

    def ClearSelection2(self, all_flag) -> bool:
        self.calls.add("ClearSelection2", all_flag)
        self.selection_count = 0
        self.selected_objects = []
        return True

    def GetSelectionCount(self) -> int:
        return self.selection_count

    def _add_selection(self, obj, replace: bool = False) -> None:
        """进选择集：`replace=True` 时冲掉旧的（对应 append=False）。

        同一对象重复选中在真实 SW 里不会翻倍（选择集按实体去重），
        所以这里也按 `is` 去重——否则"同一索引点两次"这种现场问题
        会被替身顺手抹平，测不出来。
        """
        if replace:
            self.selected_objects = []
            self.selection_count = 0
        if any(obj is old for old in self.selected_objects):
            return
        self.selected_objects.append(obj)
        self.selection_count = len(self.selected_objects)

    # ---- 质量属性 ----
    def GetMassProperties2(self, status=None) -> List[float]:
        self.calls.add("GetMassProperties2")
        return self.GetMassProperties()

    def GetMassProperties(self) -> List[float]:
        """12 个数：[重心 x,y,z（米）, 体积 m³, 表面积 m², 质量 kg, …]"""
        self.calls.add("GetMassProperties")
        cx, cy, cz = (mm(v) for v in self.mass.center_mm)
        return [cx, cy, cz,
                float(self.mass.volume_mm3) / 1e9,
                float(self.mass.area_mm2) / 1e6,
                float(self.mass.mass_kg),
                0.0, 0.0, 0.0, 0.0, 0.0, 0.0]

    def IsDirty(self) -> bool:
        return self.dirty

    def GetSheetCount(self) -> int:
        return len(self.sheets)

    # ---- 特征树 ----
    def _append_feature(self, feature: "Feature") -> "Feature":
        feature.owner = self
        if self._last_feature is not None:
            self._last_feature.next_feature = feature
        self.features.append(feature)
        self._last_feature = feature
        return feature

    @property
    def FirstFeature(self) -> Optional["Feature"]:
        return self.features[0] if self.features else None

    def GetFeatureCount(self) -> int:
        return len(self.features)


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


# ---------------------------------------------------------------- 特征树改动

# 迁移脚本时最常见的三件事：往树里塞一个特征、按名字查有没有、按名字删掉。
# 真实特征树只能靠 FirstFeature/GetNextFeature 走，比对时也只能拿 Name/GetTypeName2，
# 所以这三件事统一按「名字」口径提供，脚本里不再各自写 `doc.features.append("Boss1")`。

def add_feature(doc: Doc, name: str, kind: str = "Boss-Extrude", **kwargs) -> Feature:
    """往替身文档特征树尾部追加一个特征并返回它（链式关系同时接好）。"""
    return doc._append_feature(Feature(name=name, kind=kind, **kwargs))


def append_feature(doc: Doc, feature: Feature) -> Feature:
    """把已经构造好的 Feature 挂进树（带特殊行为如 type_raises 时用这个，别重新造一个）。"""
    return doc._append_feature(feature)


def feature_names(doc: Doc) -> List[str]:
    """按树序返回特征名列表。"""
    return [f.Name for f in doc.features]


def has_feature(doc: Doc, name: str) -> bool:
    """树里是否已有同名特征。"""
    return any(f.Name == name for f in doc.features)


def drop_feature(doc: Doc, name: str) -> bool:
    """按名字从树里摘掉一个特征，摘到了返回 True（原逻辑是 list.remove）。"""
    kept = [f for f in doc.features if f.Name != name]
    if len(kept) == len(doc.features):
        return False
    doc.features = kept
    doc._last_feature = kept[-1] if kept else None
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
