# -*- coding: utf-8 -*-
"""view/capture 临时剖视参数离线回归（不连 SolidWorks）。

覆盖：
  - section 参数解析：None/False/空串/off 不启用；True/{} 默认 front；
    字符串当基准面名；dict 原样透传；非法类型报 BAD_REQUEST。
  - _TransientSection：拍前开剖面、拍后/异常都 remove；恢复调用前视角；
    调用前干净时尝试清掉仅由剖视带来的脏标记并如实报告；
    remove 失败、视角恢复失败不静默，写入字段并留给回包 notes。
  - 接线：ops_view.view / capture(viewport/window) 都包在 section_ctx 里；
    forge_mcp 的 sw_view 描述包含 view/capture 的 section 参数。

    python.exe scripts/regression_view_section_wrap.py
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

# ops_view 依赖 sw_forge_runtime；离线用最小桩，避免起整台桥。
if "sw_forge_runtime" not in sys.modules:
    _rt = types.ModuleType("sw_forge_runtime")
    _rt._sw = lambda args: None
    _rt._target_doc = lambda sw, args: None
    _rt._abs_path = lambda p: p
    _rt._extension_save_as = lambda *a, **k: None
    _rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = _rt

import ops_view  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class FakeMV:
    def __init__(self):
        self.Orientation3 = "orient-before"
        self.Translation3 = "trans-before"
        self.Scale2 = 1.25


class FakeDoc:
    def __init__(self):
        self.ActiveView = FakeMV()
        self._dirty = False
        self.calls = []

    def GetSaveFlag(self):
        return self._dirty

    def SetSaveFlag(self):
        self.calls.append("saveflag")
        self._dirty = False

    def GraphicsRedraw2(self):
        self.calls.append("redraw")


class BadRestoreMV(FakeMV):
    def __init__(self):
        object.__setattr__(self, "_orient", "orient-before")
        object.__setattr__(self, "_trans", "trans-before")
        object.__setattr__(self, "_scale", 1.25)

    @property
    def Orientation3(self):
        return object.__getattribute__(self, "_orient")

    @Orientation3.setter
    def Orientation3(self, value):
        raise RuntimeError("orientation setter rejected")

    @property
    def Translation3(self):
        return object.__getattribute__(self, "_trans")

    @Translation3.setter
    def Translation3(self, value):
        object.__setattr__(self, "_trans", value)

    @property
    def Scale2(self):
        return object.__getattribute__(self, "_scale")

    @Scale2.setter
    def Scale2(self, value):
        object.__setattr__(self, "_scale", value)


def main():
    # 1) 参数解析
    expect(ops_view._section_spec({}) is None, "缺省不应启用")
    expect(ops_view._section_spec({"section": None}) is None, "None 不应启用")
    expect(ops_view._section_spec({"section": False}) is None, "False 不应启用")
    expect(ops_view._section_spec({"section": ""}) is None, "空串不应启用")
    expect(ops_view._section_spec({"section": "off"}) is None, "off 不应启用")
    expect(ops_view._section_spec({"section": True}) == {}, "True 应等于空对象")
    expect(ops_view._section_spec({"section": "right"}) == {"on": "right"},
           "字符串应转成 on 基准面名")
    src_spec = {"on": "right", "reverse": True, "offset_mm": 10}
    got = ops_view._section_spec({"section": src_spec})
    expect(got == src_spec and got is not src_spec, "dict 应拷贝透传")
    try:
        ops_view._section_spec({"section": ["right"]})
    except sw_com.SwError as exc:
        expect("BAD_REQUEST" in str(exc), str(exc))
    else:
        raise AssertionError("非法 section 类型应报 BAD_REQUEST")

    # 2) 正常路径：开 -> 拍（体外在 with 内）-> 关 -> 恢复视角 -> 清脏
    orig_section = ops_view.sw_com.section_view
    orig_dirty = ops_view.sw_com.is_dirty
    try:
        calls = []

        def fake_section(doc, args):
            if args.get("remove"):
                calls.append("remove")
                return {"ok": True, "removed": True, "created": False}
            calls.append("apply")
            doc._dirty = True
            return {"ok": True, "created": True, "plane": "右视基准面",
                    "offsetMm": 0.0, "rotXDeg": 0.0, "rotYDeg": 0.0,
                    "reverse": True, "cap": True}

        ops_view.sw_com.section_view = fake_section
        ops_view.sw_com.is_dirty = lambda d: d.GetSaveFlag()

        doc = FakeDoc()
        with ops_view._TransientSection(doc, {"on": "right", "reverse": True},
                                        dirty_before=False) as sess:
            doc.calls.append("shot")
            expect(doc._dirty is True, "开剖面后脏标记应为 True")
            expect(doc.ActiveView.Orientation3 == "orient-before",
                   "拍前不应改变视角")
            # 模拟 shot 改视角/平移/缩放
            doc.ActiveView.Orientation3 = "orient-after-shot"
            doc.ActiveView.Translation3 = "trans-after-shot"
            doc.ActiveView.Scale2 = 3.0
        expect(calls == ["apply", "remove"], calls)
        expect(doc.calls == ["shot", "redraw", "saveflag"], doc.calls)
        expect(doc.ActiveView.Orientation3 == "orient-before",
               doc.ActiveView.Orientation3)
        expect(doc.ActiveView.Translation3 == "trans-before",
               doc.ActiveView.Translation3)
        expect(doc.ActiveView.Scale2 == 1.25, doc.ActiveView.Scale2)
        f = sess.fields()
        expect(f["applied"] is True and f["cleaned"] is True, f)
        expect(f["viewRestored"] is True, f)
        expect(f["plane"] == "右视基准面" and f["reverse"] is True, f)
        expect(f["dirtyRestored"] is True and "cleanupError" not in f, f)

        # 3) with 内异常也必须 remove + 恢复
        calls.clear()
        doc2 = FakeDoc()
        sess2 = ops_view._TransientSection(doc2, {"on": "right"},
                                           dirty_before=False)
        try:
            with sess2:
                doc2.ActiveView.Scale2 = 9.0
                raise RuntimeError("shot exploded")
        except RuntimeError as exc:
            expect("shot exploded" in str(exc), str(exc))
        else:
            raise AssertionError("body 异常应继续抛出")
        expect(calls == ["apply", "remove"], calls)
        expect(doc2.ActiveView.Scale2 == 1.25, doc2.ActiveView.Scale2)
        expect(sess2.cleanup is not None, "异常路径也必须记录 cleanup")

        # 4) remove 失败：不抛出，但 fields 里如实报错
        calls.clear()

        def section_remove_fails(doc, args):
            if args.get("remove"):
                calls.append("remove")
                raise RuntimeError("remove failed")
            calls.append("apply")
            return {"ok": True, "created": True, "plane": "前视基准面"}

        ops_view.sw_com.section_view = section_remove_fails
        doc3 = FakeDoc()
        with ops_view._TransientSection(doc3, {"on": "front"},
                                        dirty_before=True) as sess3:
            pass
        f3 = sess3.fields()
        expect(calls == ["apply", "remove"], calls)
        expect(f3["cleaned"] is False, f3)
        expect("remove failed" in f3.get("cleanupError", ""), f3)
        expect("dirtyRestored" not in f3, "本来脏的文档不应声称清脏")

        # 5) 视角恢复失败：不抛出，fields 报 viewRestored=False
        calls.clear()
        ops_view.sw_com.section_view = fake_section
        doc4 = FakeDoc()
        doc4.ActiveView = BadRestoreMV()
        with ops_view._TransientSection(doc4, {"on": "right"},
                                        dirty_before=True) as sess4:
            doc4.ActiveView.Scale2 = 8.0
        f4 = sess4.fields()
        expect(f4["viewRestored"] is False, f4)
        expect(any("orientation" in x.lower() for x in
                   f4.get("viewRestoreErrors", [])), f4)
        expect(doc4.ActiveView.Scale2 == 1.25, "其他视角项仍应尽力恢复")

        # 6) 开剖面失败：清理 attempted，原异常继续抛
        calls.clear()

        def section_open_fails(doc, args):
            if args.get("remove"):
                calls.append("remove")
                return {"ok": True, "removed": True}
            calls.append("apply")
            raise RuntimeError("create failed")

        ops_view.sw_com.section_view = section_open_fails
        try:
            ops_view._TransientSection(FakeDoc(), {"on": "bad"},
                                       dirty_before=False).__enter__()
        except RuntimeError as exc:
            expect("create failed" in str(exc), str(exc))
        else:
            raise AssertionError("开剖面失败应继续抛出")
        expect(calls == ["apply", "remove"], calls)
    finally:
        ops_view.sw_com.section_view = orig_section
        ops_view.sw_com.is_dirty = orig_dirty

    # 7) 源码接线
    src_view = (ROOT / "packages/core/py/ops_view.py").read_text(encoding="utf-8")
    src_view += (ROOT / "packages/core/py/view_impl.py").read_text(encoding="utf-8")
    src_view += (ROOT / "packages/core/py/capture_impl.py").read_text(encoding="utf-8")
    expect(src_view.count("with section_ctx as section_session:") == 3,
           "view/capture(viewport)/capture(window) 三处都要包 section_ctx")
    expect("_section_spec(args, doc=doc" in src_view, "view/capture 未解析 section 参数")
    expect("section_session.fields()" in src_view, "回包未挂 section 字段")
    expect("tint_ctx" in src_view and "_TransientTint" in src_view,
           "view/capture 未接入临时 tint 上下文")
    expect('shot.dirty_state_fields(dirty_before, dirty_after, "view")' in src_view,
           "view 原有 dirty 字面量接线不能破坏")
    src_mcp = (ROOT / "packages/core/py/forge_mcp.py").read_text(encoding="utf-8")
    expect("view/capture 都支持可选 section 参数" in src_mcp,
           "forge_mcp 的 sw_view 描述未提到 section 参数")
    expect("tint" in src_mcp and "section:\\\"auto\\\"" in src_mcp,
           "forge_mcp 的 sw_view 描述未提到 tint / section:auto")
    print("PASS regression_view_section_wrap (6 parse + 5 session + 5 wiring)")


if __name__ == "__main__":
    main()