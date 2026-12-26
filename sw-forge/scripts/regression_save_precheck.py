# -*- coding: utf-8 -*-
"""P0/P1 离线回归：保存前验证 + SaveAs errors 判失败 + 纯曲面件例外（不连 SolidWorks）。

运行：
  python scripts/regression_save_precheck.py
"""

import os
import sys
import tempfile
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server as fs  # noqa: E402,F401  (注册 sw_forge_runtime)
import ops_document  # noqa: E402
import ops_delivery  # noqa: E402
import sw_com  # noqa: E402
import sw_document  # noqa: E402


def _patch(obj, **changes):
    saved = {}
    for key, value in changes.items():
        saved[key] = getattr(obj, key)
        setattr(obj, key, value)
    return saved


def _restore(obj, saved):
    for key, value in saved.items():
        setattr(obj, key, value)


def _run_precheck(doc, **overrides):
    base = {
        "_doc_type": lambda d: sw_com.SW_DOC_PART,
        "_ensure_rebuilt_before_save": lambda d: "",
        "needs_rebuild": lambda d: False,
        "feature_errors": lambda d: {"ok": True, "errors": [], "warnings": [], "error": ""},
        "geometry_snapshot": lambda d: {"volume_mm3": 1234.5},
    }
    base.update(overrides)
    saved_sw = _patch(sw_com, **base)
    saved_solid = _patch(ops_document, _solid_count=lambda d: 1)
    saved_surface = _patch(ops_delivery, _body_count=lambda d, t: 0)
    try:
        return ops_document._save_precheck(doc)
    finally:
        _restore(sw_com, saved_sw)
        _restore(ops_document, saved_solid)
        _restore(ops_delivery, saved_surface)


def test_precheck_valid_solid_and_surface_only():
    out = _run_precheck(object())
    assert out["ok"] is True and out["surfaceOnly"] is False
    assert out["solidCount"] == 1 and out["volume_mm3"] == 1234.5
    assert out["blockers"] == []

    saved_sw = _patch(sw_com, _doc_type=lambda d: sw_com.SW_DOC_PART,
                      _ensure_rebuilt_before_save=lambda d: "",
                      needs_rebuild=lambda d: False,
                      feature_errors=lambda d: {"ok": True, "errors": [], "warnings": [], "error": ""},
                      geometry_snapshot=lambda d: {"volume_mm3": None})
    saved_solid = _patch(ops_document, _solid_count=lambda d: 0)
    saved_surface = _patch(ops_delivery, _body_count=lambda d, t: 2)
    try:
        out2 = ops_document._save_precheck(object())
    finally:
        _restore(sw_com, saved_sw)
        _restore(ops_document, saved_solid)
        _restore(ops_delivery, saved_surface)
    assert out2["ok"] is True and out2["surfaceOnly"] is True
    assert out2["solidCount"] == 0 and out2["surfaceBodyCount"] == 2
    assert out2["blockers"] == []


def test_precheck_blockers():
    # 特征错误
    out = _run_precheck(object(), feature_errors=lambda d: {
        "ok": True, "warnings": [], "error": "",
        "errors": [{"name": "拉伸1", "code": 3}]})
    assert out["ok"] is False
    assert any(b.startswith("FEATURE_ERRORS") for b in out["blockers"]), out

    # 重建后仍待重建
    out = _run_precheck(object(), needs_rebuild=lambda d: True)
    assert out["ok"] is False
    assert any(b.startswith("REBUILD_PENDING") for b in out["blockers"]), out

    # 扫描失败 fail-closed
    out = _run_precheck(object(), feature_errors=lambda d: {
        "ok": False, "errors": [], "warnings": [], "error": "boom"})
    assert out["ok"] is False
    assert any(b.startswith("VERIFICATION_UNAVAILABLE") for b in out["blockers"]), out

    # 空零件：无实体也无曲面
    saved_sw = _patch(sw_com, _doc_type=lambda d: sw_com.SW_DOC_PART,
                      _ensure_rebuilt_before_save=lambda d: "",
                      needs_rebuild=lambda d: False,
                      feature_errors=lambda d: {"ok": True, "errors": [], "warnings": [], "error": ""},
                      geometry_snapshot=lambda d: {"volume_mm3": 0})
    saved_solid = _patch(ops_document, _solid_count=lambda d: 0)
    saved_surface = _patch(ops_delivery, _body_count=lambda d, t: 0)
    try:
        out = ops_document._save_precheck(object())
    finally:
        _restore(sw_com, saved_sw)
        _restore(ops_document, saved_solid)
        _restore(ops_delivery, saved_surface)
    assert out["ok"] is False
    assert any(b.startswith("NO_VALID_SOLID") for b in out["blockers"]), out

    # 实体零件体积非正
    out = _run_precheck(object(), geometry_snapshot=lambda d: {"volume_mm3": 0})
    assert out["ok"] is False
    assert any(b.startswith("NO_VALID_SOLID") for b in out["blockers"]), out

    # 装配体不套用零件体积口径
    out = _run_precheck(object(), _doc_type=lambda d: sw_com.SW_DOC_ASSEMBLY,
                        geometry_snapshot=lambda d: {"volume_mm3": None})
    assert out["ok"] is True, out


def test_save_op_precheck_blocks_before_write():
    saved = _patch(
        ops_document,
        _sw=lambda args: object(),
        _target_doc=lambda sw, args: object(),
        _save_precheck=lambda doc: {
            "ok": False, "docType": "零件", "blockers": ["FEATURE_ERRORS：1 个特征有错误"],
            "featureErrorScan": {}, "warnings": []},
    )
    called = {"save": 0}
    saved_sw = _patch(sw_com,
                      doc_path=lambda doc: os.path.join(tempfile.gettempdir(), "swp.SLDPRT"),
                      save_in_place=lambda doc: called.__setitem__("save", called["save"] + 1) or {"ok": True})
    try:
        try:
            ops_document.save({"doc": "A", "precheck": True})
        except sw_com.SwError as exc:
            assert str(exc).startswith("SAVE_PRECHECK_FAILED")
            assert getattr(exc, "data", {}).get("blockers")
        else:
            raise AssertionError("precheck 失败应拦住保存")
        assert called["save"] == 0
    finally:
        _patch(ops_document, **saved)
        _restore(sw_com, saved_sw)


def test_save_as_errors_nonzero_is_failure():
    class FakeVariant:
        def __init__(self, vt, value=None):
            self.value = value

    fake_pycom = SimpleNamespace(VT_BYREF=1, VT_I4=2, VT_DISPATCH=3)
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "x.SLDPRT")

        class FakeDoc:
            GetPathName = os.path.join(td, "old.SLDPRT")

            def __init__(self, errors_code):
                self.errors_code = errors_code
                outer = self

                class Ext:
                    def SaveAs(self, name, version, options, export_data, errs, warns):
                        with open(name, "wb") as fh:
                            fh.write(b"fake-sldprt")
                        errs.value = outer.errors_code
                        warns.value = 0
                        return True

                self.Extension = Ext()

        saved_swd = _patch(sw_document,
                           pythoncom=fake_pycom,
                           VARIANT=FakeVariant,
                           _ensure_rebuilt_before_save=lambda doc: "")
        try:
            bad = sw_document.save_as(FakeDoc(42), target)
            assert bad["ok"] is False
            assert "errors=42" in bad["error"], bad
            assert not os.path.exists(target), "errors 非零时应回滚掉目标文件"

            good = sw_document.save_as(FakeDoc(0), target)
            assert good["ok"] is True, good
            assert os.path.getsize(target) == len(b"fake-sldprt")
        finally:
            _restore(sw_document, saved_swd)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()