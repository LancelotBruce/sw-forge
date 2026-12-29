# -*- coding: utf-8 -*-
"""离线回归：保存前验证（复用 snapshot、避免二次重建）+ SaveAs errors/空文件判失败（不连 SolidWorks）。

替身统一层改造（2026-12-30，T 号待排期）：原来这里自带 `_patch/_restore` 与
两份内联 `FakeDoc/FakeVariant`，现全部换成 `forge_fakes`。语义未放宽：替身
新增"未登记成员抛 FakeMissing"，若哪天 `save_as` 去调真实不存在的成员，这里
会先报错而不是静默通过。
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
for _path in (CORE, HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import forge_server as fs  # noqa: E402,F401
import forge_fakes as fakes  # noqa: E402
import ops_delivery  # noqa: E402
import ops_document  # noqa: E402
import sw_com  # noqa: E402
import sw_document  # noqa: E402


def _run_precheck(snap, rebuild_error=""):
    with fakes.patched(
        (sw_com, {"_doc_type": lambda d: sw_com.SW_DOC_PART,
                  "_ensure_rebuilt_before_save": lambda d: rebuild_error}),
        (ops_delivery, {"_take_snapshot": lambda sw, ref, doc, diag="auto": snap}),
    ):
        return ops_document._save_precheck(object(), object(), "doc")


def _good_snap(**kw):
    snap = {
        "needsRebuild": False,
        "solidCount": 1,
        "surfaceBodyCount": 0,
        "volume_mm3": 1234.5,
        "featureErrorScan": {"ok": True, "errors": [], "warnings": [], "error": ""},
    }
    snap.update(kw)
    return snap


def test_precheck_valid_solid_and_surface_only():
    out = _run_precheck(_good_snap())
    assert out["ok"] is True and out["surfaceOnly"] is False and out["blockers"] == []

    out2 = _run_precheck(_good_snap(solidCount=0, surfaceBodyCount=2, volume_mm3=None))
    assert out2["ok"] is True and out2["surfaceOnly"] is True and out2["blockers"] == []


def test_precheck_blockers():
    out = _run_precheck(_good_snap(featureErrorScan={
        "ok": True, "warnings": [], "error": "",
        "errors": [{"name": "拉伸1", "code": 3}]}))
    assert not out["ok"] and any(b.startswith("FEATURE_ERRORS") for b in out["blockers"])

    out = _run_precheck(_good_snap(needsRebuild=True))
    assert not out["ok"] and any(b.startswith("REBUILD_PENDING") for b in out["blockers"])

    out = _run_precheck(_good_snap(featureErrorScan={
        "ok": False, "errors": [], "warnings": [], "error": "boom"}))
    assert not out["ok"] and any(b.startswith("VERIFICATION_UNAVAILABLE") for b in out["blockers"])

    out = _run_precheck(_good_snap(solidCount=0, surfaceBodyCount=0, volume_mm3=0))
    assert not out["ok"] and any(b.startswith("NO_VALID_SOLID") for b in out["blockers"])

    out = _run_precheck(_good_snap(volume_mm3=0))
    assert not out["ok"] and any(b.startswith("NO_VALID_SOLID") for b in out["blockers"])

    out = _run_precheck(_good_snap(), rebuild_error="REBUILD_FAILED：x")
    assert not out["ok"] and any(b.startswith("REBUILD_FAILED") for b in out["blockers"])


def test_save_op_precheck_blocks_and_avoids_double_rebuild():
    called = {"save": 0}
    with fakes.patched(
        (ops_document, {
            "_sw": lambda args: object(),
            "_target_doc": lambda sw, args: object(),
            "_save_precheck": lambda sw, doc, ref: {
                "ok": False, "docType": "零件", "blockers": ["FEATURE_ERRORS：1 个特征有错误"],
                "featureErrorScan": {}, "warnings": []},
        }),
        (sw_com, {
            "doc_path": lambda doc: os.path.join(tempfile.gettempdir(), "swp.SLDPRT"),
            "save_in_place": lambda doc, rebuilt=False: (
                called.__setitem__("save", called["save"] + 1) or {"ok": True}),
        }),
    ):
        try:
            ops_document.save({"doc": "A", "precheck": True})
        except sw_com.SwError as exc:
            assert str(exc).startswith("SAVE_PRECHECK_FAILED")
            assert getattr(exc, "data", {}).get("blockers")
        else:
            raise AssertionError("precheck 失败应拦住保存")
        assert called["save"] == 0

    # 验证成功路径把 rebuilt=True 传给保存函数，避免再重建一次
    seen = {}
    with fakes.patched(
        (ops_document, {
            "_sw": lambda args: object(),
            "_target_doc": lambda sw, args: object(),
            "_save_precheck": lambda sw, doc, ref: {"ok": True, "blockers": []},
            "_receipt": lambda path, want_hash=False: {},
        }),
        (sw_com, {
            "doc_path": lambda doc: os.path.join(tempfile.gettempdir(), "swp.SLDPRT"),
            "save_in_place": lambda doc, rebuilt=False: (
                seen.__setitem__("rebuilt", rebuilt) or {"ok": True, "ms": 1}),
        }),
        (ops_document.os.path, {"getsize": lambda p: 1}),
    ):
        ops_document.save({"doc": "A", "precheck": True})
        assert seen.get("rebuilt") is True, seen


def test_save_as_errors_nonzero_is_failure():
    with fakes.patched(
        (sw_document, {
            "pythoncom": type("fake_pycom", (), {"VT_BYREF": 1, "VT_I4": 2, "VT_DISPATCH": 5}),
            "VARIANT": fakes.Variant,
            "_ensure_rebuilt_before_save": lambda doc: "",
        }),
    ):
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "x.SLDPRT")
            bad_doc = fakes.part_doc(path=os.path.join(td, "old.SLDPRT"))
            bad_doc.Extension.save_errors = 42
            bad = sw_document.save_as(bad_doc, target)
            assert bad["ok"] is False and "errors=42" in bad["error"], bad
            assert not os.path.exists(target), "errors 非零时应回滚掉目标文件"

            good_doc = fakes.part_doc(path=os.path.join(td, "old.SLDPRT"))
            good = sw_document.save_as(good_doc, target)
            assert good["ok"] is True, good
            assert os.path.getsize(target) == len(b"fake-sldprt")
            assert good_doc.Extension.write_paths == [target]


def test_save_as_and_export_empty_output_is_failure():
    with fakes.patched(
        (sw_document, {
            "pythoncom": type("fake_pycom", (), {"VT_BYREF": 1, "VT_I4": 2, "VT_DISPATCH": 5}),
            "VARIANT": fakes.Variant,
            "_ensure_rebuilt_before_save": lambda doc: "",
        }),
    ):
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "x.stl")

            def empty_doc():
                doc = fakes.part_doc(path=os.path.join(td, "old.SLDPRT"))
                doc.Extension.save_bytes = b""
                return doc

            # 新目标：0 字节判失败并删掉半成品
            bad = sw_document.save_as(empty_doc(), target, rebuilt=True)
            assert bad["ok"] is False and bad["error"].startswith("EMPTY_OUTPUT"), bad
            assert not os.path.exists(target), "空文件应回滚删除"

            # 导出同样走 save_as：_extension_save_as 委托路径也必须拒绝 0 字节
            bad_export = fs._extension_save_as(empty_doc(), target, rebuilt=True)
            assert bad_export["ok"] is False and bad_export["error"].startswith("EMPTY_OUTPUT"), bad_export
            assert not os.path.exists(target)

            # 已有目标：空输出必须回滚并恢复旧文件，备份不残留
            with open(target, "wb") as fh:
                fh.write(b"old-good-file")
            bad2 = sw_document.save_as(empty_doc(), target, rebuilt=True)
            assert bad2["ok"] is False and bad2["error"].startswith("EMPTY_OUTPUT"), bad2
            with open(target, "rb") as fh:
                assert fh.read() == b"old-good-file"
            assert not any(n.startswith("x.stl.saveas-backup-") for n in os.listdir(td))


def test_save_in_place_empty_output_is_failure():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "x.SLDPRT")
        with open(target, "wb") as fh:
            fh.write(b"fake-sldprt")
        with fakes.patched(
            (sw_document, {
                "is_read_only": lambda doc: False,
                "doc_path": lambda doc: target,
                "is_dirty": lambda doc: False,
                "_ensure_rebuilt_before_save": lambda doc: "",
                "_value": lambda doc, name, *args: 0,
            }),
        ):
            good = sw_document.save_in_place(object())
            assert good["ok"] is True and good["bytes"] == len(b"fake-sldprt"), good
            # 模拟 SW 报成功但把文件写成 0 字节
            open(target, "wb").close()
            bad = sw_document.save_in_place(object())
            assert bad["ok"] is False and bad["error"].startswith("EMPTY_OUTPUT"), bad
            assert bad["bytes"] == 0


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("PASS %d tests" % len(tests))


if __name__ == "__main__":
    main()
