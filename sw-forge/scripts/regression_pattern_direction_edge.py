# -*- coding: utf-8 -*-
"""T59 离线回归：线性阵列方向边选择的失效兜底（伪 COM，不连 SolidWorks）。

运行：
  python scripts/regression_pattern_direction_edge.py

背景：
  T13 实机夹具全量跑实测——`feat_pattern` 先枚举边、再 `_clear_selection` + 选种子，
  最后才选中方向边；选完种子后，先前枚举缓存下来的 IEdge 偶发失效，
  `Select2(True, 1)` 回 False 就抛 `SELECT_FAILED：选不中方向直边`。
  同一几何单独跑却能过，属非确定性。修法是首次失败后按两条路重取真实边：
  持久引用（`GetPersistReference3` / `GetObjectByPersistReference3`）、
  按端点坐标重枚举，并回包 `directionEdgeSource` 留证。

覆盖：
  - `_edge_endpoints_m` / `_same_edge_by_points`（端点顺序不敏感、容差边界）
  - 缓存边一次选中 → `directionEdgeSource=cached`
  - 缓存边失效 + 持久引用可用 → `persist`（且不再走重枚举）
  - 缓存边失效 + 持久引用不可用 + 端点可对上 → `reenum`（挑到新建对象，不是旧对象）
  - 三条路都失败 → `SELECT_FAILED`，报错点明三条路（不静默吞掉）
  - `FeatureLinearPattern4` 只被调用一次，参数个数仍为 20（没改 SW 调用契约）
"""

import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for sub in ("core", "feature", "surface", "mesh", "param", "drawing", "sheetmetal", "analysis"):
    path = os.path.join(ROOT, "packages", sub, "py")
    if os.path.isdir(path) and path not in sys.path:
        sys.path.insert(0, path)

import forge_server as fs  # noqa: E402,F401  （装 sw_forge_runtime 别名并注册 op 模块路径）
import ops_feature as ops  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    flag = "PASS" if ok else "FAIL"
    print("%s %s%s" % (flag, name, ("：" + detail) if detail else ""))
    return ok


# ---------------------------------------------------------------- 伪 COM 物件


class FakeVertex:
    def __init__(self, point_m):
        self._p = point_m

    def GetPoint(self):
        return list(self._p)


class FakeEdge:
    """selectable=False 模拟"缓存对象已失效，Select2 恒 False"。"""

    def __init__(self, a_m, b_m, selectable=True, tag=""):
        self.a, self.b = list(a_m), list(b_m)
        self.selectable = selectable
        self.tag = tag
        self.select_count = 0

    def GetStartVertex(self):
        return FakeVertex(self.a)

    def GetEndVertex(self):
        return FakeVertex(self.b)

    def Select2(self, append, mark):
        self.select_count += 1
        return self.selectable


class FakeBody:
    def __init__(self, edges):
        self._edges = list(edges)

    def GetEdges(self):
        return list(self._edges)


class FakeExt:
    def __init__(self, persist_target=None, persist_ok=True, legacy_only=False):
        self._persist_target = persist_target
        self._persist_ok = persist_ok
        self._legacy_only = legacy_only
        self.persist_calls = 0
        self.get_calls = 0

    def GetLastFeatureAdded(self):
        return None

    def GetPersistReference3(self, edge, out=None):
        """兼容两种实机形态：SW2025 单参数返回值（Byte 数组）/ 老版本 byref out。"""
        self.persist_calls += 1
        if not self._persist_ok:
            raise RuntimeError("no persist reference")
        if out is None:
            if self._legacy_only:
                # 实机实测：单参数形态在只认 byref 的老版本上会报 DISP_E_BADPARAMCOUNT
                raise RuntimeError("bad parameter count")
            return b"REF-EDGE"
        out.value = b"REF-EDGE"
        return True

    def GetObjectByPersistReference3(self, pref, err):
        self.get_calls += 1
        return self._persist_target


class FakeSeed:
    def __init__(self, ok=True):
        self.ok = ok

    def Select2(self, append, mark):
        return self.ok

    def Name(self):
        return "切除-拉伸1"


class FakeFeatureManager:
    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def FeatureLinearPattern4(self, *args):
        self.calls.append(args)
        return object() if self.result else None


class FakeDoc:
    def __init__(self, bodies, ext):
        self._bodies = bodies
        self.Extension = ext
        self.FeatureManager = FakeFeatureManager()

    def GetBodies2(self, sel, vis):
        return list(self._bodies)


def make_edge_pair(reverse=False):
    """一条沿 X、跨度 40 mm 的直边（米制）。"""
    a = [0.0, 0.0, 0.0]
    b = [0.040, 0.0, 0.0]
    return (b, a) if reverse else (a, b)


def run_handler(doc, seed, args=None, byref_ok=True):
    """用伪 doc 跑真实 feat_pattern 线性分支。

    只替换"怎么拿到 doc/sw"与"清选择集"，其余（边枚举、方向挑选、选中兜底、
    FeatureLinearPattern4 调用参数）全走生产代码。
    """
    payload = {"doc": "T59", "kind": "linear", "count": 3, "spacing_mm": 25.0,
               "axis": "x", "feature": "切除-拉伸1"}
    payload.update(args or {})

    saved = {}
    for name, repl in (
        ("_sw", lambda _args: object()),
        ("_target_doc", lambda _sw, _args: doc),
        ("_find_feature", lambda _doc, _name: seed),
        ("_clear_selection", lambda _doc: None),
    ):
        saved[name] = getattr(ops, name)
        setattr(ops, name, repl)
    saved_byref = ops.sw_com._byref_variant
    if byref_ok:
        ops.sw_com._byref_variant = lambda: types.SimpleNamespace(value=None)
    else:
        def _boom():
            raise RuntimeError("VARIANT unavailable")
        ops.sw_com._byref_variant = _boom
    try:
        return ops.feat_pattern(payload)
    finally:
        for name, fn in saved.items():
            setattr(ops, name, fn)
        ops.sw_com._byref_variant = saved_byref


# ---------------------------------------------------------------- 断言


def test_endpoint_helpers():
    a, b = make_edge_pair()
    e1 = FakeEdge(a, b)
    e2 = FakeEdge(b, a)  # 端点顺序反
    check("端点读取（米）", ops._edge_endpoints_m(e1) == (a, b), str(ops._edge_endpoints_m(e1)))
    check("同端点不同顺序判同一条", ops._same_edge_by_points(e2, (a, b)))
    far = FakeEdge([0.0, 0.0, 0.0], [0.040, 0.001, 0.0])
    check("端点超出容差不判同", not ops._same_edge_by_points(far, (a, b)))


def test_cached_ok():
    a, b = make_edge_pair()
    cached = FakeEdge(a, b, True, "cached")
    doc = FakeDoc([FakeBody([cached])], FakeExt())
    reply = run_handler(doc, FakeSeed())
    check("缓存边可选中→cached", reply["directionEdgeSource"] == "cached",
          "source=%s" % reply["directionEdgeSource"])
    check("一次选中不重复选", cached.select_count == 1, "select_count=%d" % cached.select_count)
    check("阵列调用只一次且 20 参数",
          len(doc.FeatureManager.calls) == 1 and len(doc.FeatureManager.calls[0]) == 20,
          "calls=%s" % [len(c) for c in doc.FeatureManager.calls])


def test_persist_route():
    a, b = make_edge_pair()
    cached = FakeEdge(a, b, False, "stale")          # 缓存对象失效
    fresh = FakeEdge(a, b, True, "from-persist")     # 持久引用取回的同一条边
    ext = FakeExt(persist_target=fresh)
    doc = FakeDoc([FakeBody([cached])], ext)
    reply = run_handler(doc, FakeSeed())
    check("失效边→持久引用重取 persist", reply["directionEdgeSource"] == "persist",
          "source=%s" % reply["directionEdgeSource"])
    check("持久引用路径真正走通", ext.persist_calls == 1 and ext.get_calls == 1,
          "persist=%d get=%d" % (ext.persist_calls, ext.get_calls))
    check("持久引用拿到的是新对象", fresh.select_count == 1 and cached.select_count == 1,
          "fresh=%d cached=%d" % (fresh.select_count, cached.select_count))


def test_reenum_route():
    a, b = make_edge_pair()
    cached = FakeEdge(a, b, False, "stale")
    body1_other = FakeEdge([0.0, 0.010, 0.0], [0.040, 0.010, 0.0], True, "other")
    rebuilt = FakeEdge(b, a, True, "rebuilt")  # 重建后的新对象，端点顺序反
    ext = FakeExt(persist_target=None)          # 持久引用拿不到
    doc = FakeDoc([FakeBody([cached, body1_other]), FakeBody([rebuilt])], ext)
    reply = run_handler(doc, FakeSeed())
    check("持久引用不可用→端点重枚举 reenum", reply["directionEdgeSource"] == "reenum",
          "source=%s" % reply["directionEdgeSource"])
    check("重枚举挑到端点一致的新边", rebuilt.select_count == 1 and body1_other.select_count == 0,
          "rebuilt=%d other=%d" % (rebuilt.select_count, body1_other.select_count))


def test_all_routes_fail():
    a, b = make_edge_pair()
    cached = FakeEdge(a, b, False, "stale")
    stale_copy = FakeEdge(a, b, False, "stale-copy")
    ext = FakeExt(persist_target=stale_copy)  # 持久引用也只能拿到失效对象
    doc = FakeDoc([FakeBody([cached, stale_copy])], ext)
    try:
        run_handler(doc, FakeSeed())
        check("三条路都失败→报错", False, "没有抛错")
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        check("三条路都失败→报错", "SELECT_FAILED" in msg and "三条路都失败" in msg, msg)
    check("失败时不调阵列", not doc.FeatureManager.calls, "calls=%d" % len(doc.FeatureManager.calls))


def test_byref_unavailable():
    """持久引用两条形态都不可用（老/新 API 都不给）时不能崩，仍按端点重枚举。"""
    a, b = make_edge_pair()
    cached = FakeEdge(a, b, False, "stale")
    rebuilt = FakeEdge(a, b, True, "rebuilt")
    doc = FakeDoc([FakeBody([cached]), FakeBody([rebuilt])], FakeExt(persist_ok=False))
    reply = run_handler(doc, FakeSeed(), byref_ok=False)
    check("持久引用 API 不可用时不崩，仍能 reenum",
          reply["directionEdgeSource"] == "reenum", "source=%s" % reply["directionEdgeSource"])


def test_legacy_byref_route():
    """只认 byref 形态的老版本：单参数报错后走 byref，仍算 persist。"""
    a, b = make_edge_pair()
    cached = FakeEdge(a, b, False, "stale")
    fresh = FakeEdge(a, b, True, "from-persist-legacy")
    ext = FakeExt(persist_target=fresh, legacy_only=True)
    doc = FakeDoc([FakeBody([cached])], ext)
    reply = run_handler(doc, FakeSeed())
    check("单参数形态报错→byref 形态仍取回 persist",
          reply["directionEdgeSource"] == "persist", "source=%s" % reply["directionEdgeSource"])
    check("byref 形态确实被用到", ext.persist_calls == 2 and ext.get_calls == 1,
          "persist=%d get=%d" % (ext.persist_calls, ext.get_calls))


def test_seed_select_fail():
    a, b = make_edge_pair()
    cached = FakeEdge(a, b, True)
    doc = FakeDoc([FakeBody([cached])], FakeExt())
    try:
        run_handler(doc, FakeSeed(ok=False))
        check("种子选不中仍报错", False, "没有抛错")
    except Exception as exc:  # noqa: BLE001
        check("种子选不中仍报错", "选不中种子特征" in str(exc), str(exc))


def main():
    test_endpoint_helpers()
    test_cached_ok()
    test_persist_route()
    test_reenum_route()
    test_all_routes_fail()
    test_byref_unavailable()
    test_legacy_byref_route()
    test_seed_select_fail()
    failed = [r for r in RESULTS if not r[1]]
    print()
    print("汇总：%d/%d PASS" % (len(RESULTS) - len(failed), len(RESULTS)))
    if failed:
        for name, _ok, detail in failed:
            print("  FAIL %s %s" % (name, detail))
        return 1
    print("ALL PASS regression_pattern_direction_edge")
    return 0


if __name__ == "__main__":
    sys.exit(main())
