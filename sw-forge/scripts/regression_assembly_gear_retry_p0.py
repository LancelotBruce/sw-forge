# -*- coding: utf-8 -*-
"""T3 gear 配合重试/清理/回包回归（离线，不需要 SolidWorks）。

覆盖：
  - AddMate5 瞬时返回空/异常后自动重试，成功回包带 matesBefore/matesAfter/attempts
  - 失败清理只删除本次新建特征对象，绝不按名字误删历史齿轮配合
  - 回读校验失败时删本次新特征、恢复位姿快照后重试
  - 连续失败最终报错仍带 matesBefore/matesAfter/attempts/rollback

用法：
    D:\\Python\\python.exe scripts\\regression_assembly_gear_retry_p0.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import ops_assembly  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeComp:
    def __init__(self, name):
        self.Name2 = name
        self.IsSuppressed = False


class FakeMate:
    def __init__(self, name, type_name="MateGearDim", bad=False):
        self.Name = name
        self._type = type_name
        self.bad = bad

    def GetTypeName2(self):
        return self._type

    def IsSuppressed(self):
        return False


class FakeExt:
    def __init__(self, doc):
        self._doc = doc

    def GetLastFeatureAdded(self):
        return self._doc.last_added


class FakeDoc:
    def __init__(self, mates):
        self.mates = list(mates)
        self.last_added = None
        self.script = []
        self.delete_calls = []
        self.restore_calls = 0
        self.clear_calls = 0
        self.Extension = FakeExt(self)

    def ClearSelection2(self, _all=True):
        self.clear_calls += 1
        return True

    def AddMate5(self, *_args):
        step = self.script.pop(0) if self.script else {"error": "脚本耗尽"}
        if isinstance(step, Exception):
            raise step
        if step.get("error"):
            raise RuntimeError(step["error"])
        if "last" in step:
            self.last_added = step["last"]
        if step.get("ret") is None:
            return None
        mate = step.get("object")
        if mate is None:
            mate = FakeMate(step.get("name", "齿轮配合4"), bad=bool(step.get("bad")))
            self.mates.append(mate)
        self.last_added = mate
        return mate

    def GetSpecificFeature2(self):
        return None


def _patches(doc):
    """返回一组 (obj, attr, replacement) 供离线隔离外部 COM。"""
    import ops_assembly as oa

    def fake_list_mates(_doc, _comps):
        return ([{"name": m.Name, "type": "gear"} for m in _doc.mates], [])

    def fake_find_gear(_doc, name=None):
        rows = [(m.Name, m) for m in _doc.mates if m.GetTypeName2() == "MateGearDim"]
        if name is not None:
            rows = [r for r in rows if r[0] == name]
        return rows

    def fake_gear_info(feature):
        if getattr(feature, "bad", False):
            return {
                "readBack": False,
                "error": "模拟回读失败",
                "numerator": None,
                "denominator": None,
                "reverse": None,
                "entities": [],
                "ratio": None,
            }
        return {
            "readBack": True,
            "error": None,
            "numerator": 30.0,
            "denominator": 20.0,
            "reverse": False,
            "entities": ["太阳轮_v1-1", "行星轮_v1-1"],
            "ratio": 1.5,
        }

    def fake_delete(_doc, feature):
        _doc.delete_calls.append(feature)
        if feature in _doc.mates:
            _doc.mates.remove(feature)
            return True, "offline-delete"
        return False, "不在当前配合列表"

    def fake_restore(_doc, _state):
        _doc.restore_calls += 1
        return {"ok": True, "componentsChecked": 2, "componentsRestored": [],
                "limitAnglesChecked": 0, "limitAnglesRestored": [], "failed": []}

    def fake_snapshot(comps):
        return [{"comp": c, "name": c.Name2, "values": [0.0] * 15, "fixed": False}
                for c in comps]

    def fake_match_face(comp, _sel, with_meta=True):
        return object(), {"kind": "cylinder", "radiusMm": 10.0}, {"matched": 1}

    return [
        (oa.sw_com, "tree_items", lambda _doc: []),
        (oa.sw_com, "rebuild", lambda _doc: None),
        (oa, "_list_mates", fake_list_mates),
        (oa, "_find_gear_mate_feature", fake_find_gear),
        (oa, "_gear_mate_info", fake_gear_info),
        (oa, "_delete_feature_quiet", fake_delete),
        (oa, "_restore_pose_state", fake_restore),
        (oa, "_pose_snapshot_simple", fake_snapshot),
        (oa, "_match_faces", fake_match_face),
        (oa, "_select_face", lambda _face, _append=False: True),
        (oa, "_drop_face_cache", lambda: None),
        (oa, "_comp_position", lambda _comp: [0.0, 0.0, 0.0]),
        (oa, "_snap", lambda _doc: {}),
        (oa, "_mate_count", lambda _doc: len(_doc.mates)),
    ]


def _invoke(doc, comps, chosen, mates_before):
    import ops_assembly as oa
    saved = []
    for obj, attr, repl in _patches(doc):
        saved.append((obj, attr, getattr(obj, attr)))
        setattr(obj, attr, repl)
    try:
        return oa._create_gear_mate(
            doc, chosen, ["太阳轮 圆柱面 r=10.00", "行星轮 圆柱面 r=10.00"],
            2, mates_before, 0, "aligned", False, (20.0, 30.0), comps,
        )
    finally:
        for obj, attr, old in reversed(saved):
            setattr(obj, attr, old)


def _call_error(doc, comps, chosen, mates_before):
    try:
        _invoke(doc, comps, chosen, mates_before)
    except sw_com.SwError as exc:
        return exc
    raise AssertionError("应抛 SwError，实际成功")


def _setup():
    hist = FakeMate("齿轮配合3")
    doc = FakeDoc([hist])
    doc.last_added = hist
    comps = [FakeComp("太阳轮_v1-1"), FakeComp("行星轮_v1-1")]
    chosen = [
        (comps[0], ("face", {"kind": "cylinder", "radiusMm": 10.0})),
        (comps[1], ("face", {"kind": "cylinder", "radiusMm": 10.0})),
    ]
    return doc, hist, comps, chosen


def test_retry_after_empty_then_success():
    doc, hist, comps, chosen = _setup()
    doc.script = [
        {"ret": None, "last": hist},  # AddMate5 偶发返回空，GetLastFeatureAdded 还指向历史配合
        {"ret": True, "name": "齿轮配合4"},
    ]
    res = _invoke(doc, comps, chosen, 1)
    expect(res["mate"] == "齿轮配合4", "应返回本次新配合：%s" % res.get("mate"))
    expect(res["matesBefore"] == 1 and res["matesAfter"] == 2,
           "成功回包配合数应为 1→2：%s→%s" % (res["matesBefore"], res["matesAfter"]))
    expect(res["retryCount"] == 1 and len(res["attempts"]) == 2,
           "应重试 1 次并保留 attempts：%s / %s" % (res["retryCount"], res["attempts"]))
    expect(doc.delete_calls == [], "首轮没新建特征，不应删除任何东西：%s" % doc.delete_calls)
    expect(hist in doc.mates and len(doc.mates) == 2, "历史配合必须保留：%s" % [m.Name for m in doc.mates])
    expect(doc.restore_calls == 1, "失败轮应回滚位姿 1 次，实际 %s" % doc.restore_calls)


def test_retry_after_exception_then_success():
    doc, hist, comps, chosen = _setup()
    doc.script = [
        {"error": "瞬时 COM 错误"},
        {"ret": True, "name": "齿轮配合4"},
    ]
    res = _invoke(doc, comps, chosen, 1)
    expect(res["mate"] == "齿轮配合4" and res["retryCount"] == 1, "异常后应重试成功：%s" % res)
    expect(res["matesBefore"] == 1 and res["matesAfter"] == 2, "成功回包计数错误：%s" % res)
    expect(hist in doc.mates and not doc.delete_calls, "历史配合不能被误删")


def test_validation_failure_deletes_only_new_feature_then_succeeds():
    doc, hist, comps, chosen = _setup()
    doc.script = [
        {"ret": True, "name": "齿轮配合4", "bad": True},
        {"ret": True, "name": "齿轮配合5"},
    ]
    res = _invoke(doc, comps, chosen, 1)
    expect(res["mate"] == "齿轮配合5", "第二轮应成功返回齿轮配合5：%s" % res.get("mate"))
    expect(len(doc.delete_calls) == 1 and doc.delete_calls[0].Name == "齿轮配合4",
           "只应删除本次新建的坏特征：%s" % [m.Name for m in doc.delete_calls])
    expect(hist in doc.mates and doc.delete_calls[0] is not hist, "历史配合被误删")
    expect(res["matesBefore"] == 1 and res["matesAfter"] == 2, "回包计数错误：%s" % res)
    expect(res["retryCount"] == 1 and doc.restore_calls == 1, "回滚次数/重试次数不对")


def test_permanent_empty_failure_keeps_history_and_reports_counts():
    doc, hist, comps, chosen = _setup()
    doc.script = [{"ret": None, "last": hist} for _ in range(3)]
    err = _call_error(doc, comps, chosen, 1)
    data = getattr(err, "data", None) or {}
    expect(str(err).startswith("MATE_FAILED"), "应报 MATE_FAILED：%s" % err)
    expect("配合数 1→1" in str(err), "报错文本应带配合数：%s" % err)
    expect(data.get("matesBefore") == 1 and data.get("matesAfter") == 1,
           "失败回包计数错误：%s" % data.get("matesBefore"))
    expect(len(data.get("attempts") or []) == 3, "应记录 3 次尝试：%s" % data.get("attempts"))
    expect(data.get("rollbackOk") is True, "失败回包应说明回滚成功：%s" % data.get("rollbackOk"))
    expect(doc.delete_calls == [] and doc.mates == [hist],
           "全空失败绝不能按名字删历史配合：%s" % [m.Name for m in doc.delete_calls])
    expect(doc.restore_calls == 3, "每次失败都应尝试回滚位姿：%s" % doc.restore_calls)


def test_permanent_validation_failure_deletes_only_new_objects():
    doc, hist, comps, chosen = _setup()
    doc.script = [
        {"ret": True, "name": "齿轮配合4", "bad": True},
        {"ret": True, "name": "齿轮配合5", "bad": True},
        {"ret": True, "name": "齿轮配合6", "bad": True},
    ]
    err = _call_error(doc, comps, chosen, 1)
    data = getattr(err, "data", None) or {}
    expect(data.get("matesBefore") == 1 and data.get("matesAfter") == 1,
           "失败回包计数错误：%s" % data)
    expect(len(data.get("attempts") or []) == 3, "应记录 3 次尝试")
    expect([m.Name for m in doc.delete_calls] == ["齿轮配合4", "齿轮配合5", "齿轮配合6"],
           "只删除本轮新建的 3 个坏特征：%s" % [m.Name for m in doc.delete_calls])
    expect(doc.mates == [hist], "历史配合必须保持：%s" % [m.Name for m in doc.mates])
    expect(doc.restore_calls == 3, "每次失败都应回滚位姿")


def test_historical_object_returned_never_deleted():
    doc, hist, comps, chosen = _setup()
    # 极端模拟：AddMate5 返回历史对象本身，不能被当成本次新特征删除
    doc.script = [{"ret": True, "object": hist} for _ in range(3)]
    err = _call_error(doc, comps, chosen, 1)
    data = getattr(err, "data", None) or {}
    expect(doc.delete_calls == [], "历史对象不能被删除：%s" % doc.delete_calls)
    expect(doc.mates == [hist], "历史配合应原样保留")
    expect(data.get("matesBefore") == 1 and data.get("matesAfter") == 1, "失败回包计数错误")


def main():
    tests = [
        test_retry_after_empty_then_success,
        test_retry_after_exception_then_success,
        test_validation_failure_deletes_only_new_feature_then_succeeds,
        test_permanent_empty_failure_keeps_history_and_reports_counts,
        test_permanent_validation_failure_deletes_only_new_objects,
        test_historical_object_returned_never_deleted,
    ]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS regression_assembly_gear_retry_p0 (%d tests)" % len(tests))


if __name__ == "__main__":
    main()