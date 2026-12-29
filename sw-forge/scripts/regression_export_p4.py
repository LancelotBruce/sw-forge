# -*- coding: utf-8 -*-
"""P4 离线回归：导出格式扩展、多配置/批量导出、轻量 Pack&Go。

运行：
  python scripts/regression_export_p4.py
"""

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import forge_server  # noqa: E402,F401
import export_pack  # noqa: E402
import ops_document  # noqa: E402
import sw_com  # noqa: E402


class FakeCfg:
    def __init__(self, name):
        self.Name = name


class FakeCfgMgr:
    def __init__(self, doc):
        self.doc = doc

    @property
    def ActiveConfiguration(self):
        return FakeCfg(self.doc.active)


class FakePdfData:
    def __init__(self):
        self.calls = []

    def SetSheets(self, code, names):
        self.calls.append((code, names))
        return True


class FakeExtension:
    def __init__(self, pack_factory=None):
        self.pack_factory = pack_factory
        self.get_pack_calls = 0

    def GetPackAndGo(self):
        self.get_pack_calls += 1
        if self.pack_factory is None:
            raise RuntimeError("no native pack")
        return self.pack_factory()

    def SavePackAndGo(self, package):
        return package.save_result


class FakePackage:
    def __init__(self, target_writer=None, save_result=(0,)):
        self.save_result = save_result
        self.writer = target_writer
        self.props = {}
        self.save_to = None
        self.document_count = 3

    def __setattr__(self, key, value):
        if key not in ("save_result", "writer", "props", "save_to", "document_count"):
            self.props[key] = value
        object.__setattr__(self, key, value)

    def GetDocumentNamesCount(self):
        return self.document_count

    def SetSaveToName(self, flag, path):
        self.save_to = (flag, path)
        if self.writer:
            self.writer(path)
        return True


class FakeComp:
    def __init__(self, path, suppressed=False):
        self.path = path
        self.suppressed = suppressed

    def GetPathName(self):
        return self.path

    def IsSuppressed(self):
        return self.suppressed


class FakeDoc:
    def __init__(self, path="", doc_type=1, configs=("默认",), active="默认",
                 deps=None, comps=None, extension=None):
        self.path = path
        self.doc_type = doc_type
        self.configs = list(configs)
        self.active = active
        self.deps = list(deps or [])
        self.comps = list(comps or [])
        self.strings = {}
        self.saved_flag = False
        self.Extension = extension or FakeExtension()
        self.ConfigurationManager = FakeCfgMgr(self)
        self.prefs = {78: 0}
        self.pref_log = []

    def GetPathName(self):
        return self.path

    def GetTitle(self):
        return os.path.basename(self.path) or "未命名"

    def GetType(self):
        return self.doc_type

    def GetConfigurationNames(self):
        return list(self.configs)

    def ShowConfiguration2(self, name):
        if name not in self.configs:
            return False
        old = self.active
        self.active = name
        return old != name

    def GetDependencies2(self, *args):
        out = []
        for index, path in enumerate(self.deps):
            out.extend(["组件%d" % index, path])
        return tuple(out)

    def GetComponents(self, top_only=False):
        return list(self.comps)

    def SetSaveFlag(self):
        self.saved_flag = True

    def GetUserPreferenceIntegerValue(self, pref_id):
        return self.prefs.get(pref_id)

    def SetUserPreferenceIntegerValue(self, pref_id, value):
        self.pref_log.append((pref_id, value))
        self.prefs[pref_id] = value


class FakeSw:
    def __init__(self, docs=None):
        self.docs = list(docs or [])
        self.closed_titles = []
        self.OpenDoc6_calls = []
        self.pdf_data = FakePdfData()

    @property
    def ActiveDoc(self):
        return self.docs[0] if self.docs else None

    def GetOpenDocumentByName(self, path):
        key = os.path.normcase(os.path.abspath(path))
        for doc in self.docs:
            if doc.path and os.path.normcase(os.path.abspath(doc.path)) == key:
                return doc
        return None

    def OpenDoc6(self, path, doc_type, options, config, errs, warns):
        self.OpenDoc6_calls.append((path, doc_type, options))
        return None, 1, 0

    def CloseDoc(self, title):
        self.closed_titles.append(title)
        self.docs = [d for d in self.docs if d.GetTitle() != title]

    def GetExportFileData(self, code):
        assert code == 1, code
        return self.pdf_data


def expect_error(code, fn):
    try:
        fn()
    except sw_com.SwError as exc:
        assert str(exc).startswith(code), (code, str(exc))
        return str(exc)
    raise AssertionError("expected SwError %s" % code)


_SAVE_CALLS = []
_WRITE_COUNTER = [0]


def fake_save_as(doc, path, backup=True, rebuilt=False, options=1, export_data=None):
    _SAVE_CALLS.append({
        "path": path,
        "options": options,
        "export_data": export_data,
        "doc": doc,
    })
    _WRITE_COUNTER[0] += 1
    if "savefail" in os.path.basename(path).lower():
        return {"ok": False, "path": path, "bytes": 0, "errors": 5, "warnings": 0,
                "backup": "", "error": "deliberate failure"}
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if doc.doc_type == 2 and os.path.splitext(path)[1].lower() == ".stl":
        # 模拟 SW2025 装配体 STL 导出：目标单文件不生成，按组件分件落盘。
        stem = os.path.splitext(path)[0]
        for comp in ("框架-1", "托板-1", "支撑-1"):
            with open("%s - %s.STL" % (stem, comp), "wb") as fh:
                fh.write(("percomp:%s:%d" % (comp, _WRITE_COUNTER[0])).encode("utf-8"))
        return {"ok": False, "path": path, "bytes": 0, "errors": 0, "warnings": 0,
                "backup": "", "error": "SaveAs 返回 True 且目标不存在"}
    with open(path, "wb") as fh:
        fh.write(("export:%s:%d" % (os.path.basename(path), _WRITE_COUNTER[0])).encode("utf-8"))
    size = os.path.getsize(path)
    return {"ok": True, "path": path, "bytes": size, "errors": 0, "warnings": 0,
            "backup": "", "error": ""}


def test_validators():
    for ext in export_pack.SUPPORTED_EXPORT_EXTENSIONS:
        assert export_pack.normalize_export_extension(ext) == ext
        assert export_pack.normalize_export_extension(ext.lstrip(".")) == ext
    assert export_pack.normalize_export_extension("IGES") == ".iges"
    assert export_pack.normalize_export_extension("parasolid") == ".x_t"
    for bad in (".obj", "3mf", ".brep", ".svg"):
        msg = expect_error("BAD_REQUEST", lambda b=bad: export_pack.normalize_export_extension(b))
        assert "不支持" in msg and ".obj" not in msg.split("支持：")[0] or "OBJ/3MF/BREP/SVG" in msg
    assert export_pack.parse_stl_quality({}) is None
    assert export_pack.parse_stl_quality({"quality": "coarse"}) == "coarse"
    assert export_pack.parse_stl_quality({"stl_quality": "fine"}) == "fine"
    expect_error("BAD_REQUEST", lambda: export_pack.parse_stl_quality({"quality": "custom"}))
    assert export_pack.parse_pdf_sheets(None) is None
    assert export_pack.parse_pdf_sheets("all") == "all"
    assert export_pack.parse_pdf_sheets("current") == "active"
    expect_error("BAD_REQUEST", lambda: export_pack.parse_pdf_sheets("first"))
    expect_error("BAD_REQUEST", lambda: export_pack.validate_single_options(".step", "fine", None))
    expect_error("BAD_REQUEST", lambda: export_pack.validate_single_options(".stl", None, "all"))
    assert export_pack.parse_configuration_request(None) is None
    assert export_pack.parse_configuration_request(True) == "all"
    assert export_pack.parse_configuration_request("all") == "all"
    assert export_pack.parse_configuration_request(["A", "B", "A"]) == ["A", "B"]
    expect_error("BAD_REQUEST", lambda: export_pack.parse_configuration_request([]))
    assert export_pack.sanitize_config_filename('a/b:c*?') == "a_b_c__"
    assert export_pack.detect_mode({"path": "x.step"}) == "single"
    assert export_pack.detect_mode({"sources": ["x.sldprt"], "output_dir": "out"}) == "batch"
    assert export_pack.detect_mode({"mode": "pack_and_go", "output_dir": "out"}) == "pack_and_go"
    expect_error("BAD_REQUEST", lambda: export_pack.detect_mode({"mode": "zip"}))


def test_single_export():
    with tempfile.TemporaryDirectory() as td:
        doc = FakeDoc(path=os.path.join(td, "part.SLDPRT"))
        sw = FakeSw([doc])
        _SAVE_CALLS.clear()
        target = os.path.join(td, "out.stl")
        res = export_pack.export_single_doc(sw, doc, target, ".stl", want_hash=True)
        assert res["ok"] and res["format"] == "stl" and os.path.getsize(target) > 0
        assert set(["ok", "path", "bytes", "format", "receipt"]).issubset(res.keys())
        assert res["receipt"]["sha256"]
        assert _SAVE_CALLS[-1]["options"] == 1 and _SAVE_CALLS[-1]["export_data"] is None

        # STL quality sets and restores preference; new-format options=3 SaveCopy
        doc.prefs[78] = 0
        doc.pref_log.clear()
        res2 = export_pack.export_single_doc(sw, doc, os.path.join(td, "out2.stl"), ".stl",
                                            quality="coarse")
        assert res2["quality"] == "coarse"
        assert _SAVE_CALLS[-1]["options"] == 3
        assert doc.prefs[78] == 0
        assert doc.pref_log == [(78, 1), (78, 0)]

        # IGES passes SaveCopy and whitelist
        res3 = export_pack.export_single_doc(sw, doc, os.path.join(td, "out.igs"), ".igs")
        assert res3["format"] == "igs"
        assert _SAVE_CALLS[-1]["options"] == 3

        # PDF sheets on drawing builds ExportData
        drawing = FakeDoc(path=os.path.join(td, "d.SLDDRW"), doc_type=3)
        sw2 = FakeSw([drawing])
        res4 = export_pack.export_single_doc(sw2, drawing, os.path.join(td, "d.pdf"), ".pdf",
                                            sheets="active")
        assert res4["sheets"] == "active"
        assert sw2.pdf_data.calls == [(2, None)]
        assert _SAVE_CALLS[-1]["export_data"] is sw2.pdf_data

        # sheets on non-drawing rejected before save
        expect_error("BAD_REQUEST", lambda: export_pack.export_single_doc(
            sw, doc, os.path.join(td, "p.pdf"), ".pdf", sheets="all"))

        # existing target without overwrite
        msg = expect_error("FILE_EXISTS", lambda: export_pack.export_single_doc(
            sw, doc, target, ".stl"))
        assert "overwrite=true" in msg
        # overwrite allowed
        res5 = export_pack.export_single_doc(sw, doc, target, ".stl", overwrite=True)
        assert res5["ok"]
        # save failure mapped to EXPORT_FAILED
        expect_error("EXPORT_FAILED", lambda: export_pack.export_single_doc(
            sw, doc, os.path.join(td, "savefail.step"), ".step"))
        # unsupported fails before save
        expect_error("BAD_REQUEST", lambda: export_pack.export_single_doc(
            sw, doc, os.path.join(td, "x.obj"), ".obj"))

        # 装配体 STL 由 SW 按组件落盘：目标单文件不存在但必须识别为成功并回传 files
        asm_doc = FakeDoc(path=os.path.join(td, "asm.SLDASM"), doc_type=2)
        sw_asm = FakeSw([asm_doc])
        asm_target = os.path.join(td, "asm.stl")
        res_pc = export_pack.export_single_doc(
            sw_asm, asm_doc, asm_target, ".stl", want_hash=True)
        assert res_pc["ok"] is True and res_pc["perComponent"] is True, res_pc
        assert res_pc["outputMode"] == "perComponent" and res_pc["pathGenerated"] is False
        assert res_pc["requestedPath"] == asm_target and res_pc["path"] == asm_target
        assert not os.path.exists(asm_target)
        assert len(res_pc["files"]) == 3 and len(res_pc["receipts"]) == 3
        assert all(f["bytes"] > 0 and f["sha256"] for f in res_pc["files"])
        assert res_pc["bytes"] == sum(f["bytes"] for f in res_pc["files"])
        assert res_pc["receipt"]["kind"] == "per_component" and res_pc["receipt"]["fileCount"] == 3

        # ops_document.export wrapper routes single through helper
        old_sw, old_target = ops_document._sw, ops_document._target_doc
        try:
            ops_document._sw = lambda args: sw
            ops_document._target_doc = lambda s, args: doc
            out = ops_document.export({"path": os.path.join(td, "wrap.step"), "overwrite": True})
            assert out["ok"] and out["format"] == "step"
            expect_error("BAD_REQUEST", lambda: ops_document.export({
                "path": os.path.join(td, "bad.obj")}))
        finally:
            ops_document._sw, ops_document._target_doc = old_sw, old_target


def test_batch_export():
    with tempfile.TemporaryDirectory() as td:
        src_dir = os.path.join(td, "src")
        out_dir = os.path.join(td, "out")
        os.makedirs(src_dir)
        src_a = os.path.join(src_dir, "partA.SLDPRT")
        src_b = os.path.join(src_dir, "partB.SLDPRT")
        for path in (src_a, src_b):
            with open(path, "wb") as fh:
                fh.write(b"source")
        doc_a = FakeDoc(path=src_a, configs=("Small", "Large"), active="Small")
        doc_b = FakeDoc(path=src_b, configs=("默认",), active="默认")
        opened_b = [doc_b]
        sw = FakeSw([doc_a])

        def fake_focus(sw_obj, path):
            if os.path.normcase(os.path.abspath(path)) == os.path.normcase(src_b):
                if doc_b not in sw_obj.docs:
                    sw_obj.docs.insert(0, doc_b)
                else:
                    sw_obj.docs.remove(doc_b)
                    sw_obj.docs.insert(0, doc_b)
                return doc_b
            if os.path.normcase(os.path.abspath(path)) == os.path.normcase(src_a):
                sw_obj.docs.remove(doc_a)
                sw_obj.docs.insert(0, doc_a)
                return doc_a
            return sw_obj.docs[0]

        old_focus = sw_com.focus_doc
        old_open = sw_com.open_document_by_path
        old_close = sw_com.close_document
        sw_com.focus_doc = fake_focus

        def fake_open(sw_obj, path, doc_type, options=1):
            opened_b[0].path = path
            if opened_b[0] not in sw_obj.docs:
                sw_obj.docs.insert(0, opened_b[0])
            return opened_b[0], 0, 0

        def fake_close(sw_obj, doc, discard=True):
            sw_obj.docs = [d for d in sw_obj.docs if d is not doc]
            sw_obj.closed_titles.append(doc.GetTitle())
            return {"closed": True, "title": doc.GetTitle(), "error": ""}

        sw_com.open_document_by_path = fake_open
        sw_com.close_document = fake_close
        _SAVE_CALLS.clear()
        try:
            report = export_pack.batch_export({
                "sources": [src_a, src_b],
                "formats": ["step", "stl"],
                "output_dir": out_dir,
                "configurations": "all",
                "quality": "fine",
                "close_documents": True,
            }, lambda args: sw)
            assert report["ok"] is True, report
            assert report["summary"]["documents"] == 2
            # doc_a 2 configs * 2 formats + doc_b 1 config * 2 formats = 6
            assert report["summary"]["outputs"] == 6 and report["summary"]["succeeded"] == 6
            names = sorted(os.listdir(out_dir))
            assert "partA__Small.step" in names and "partA__Large.stl" in names
            assert "partB__默认.step" in names
            assert len(names) == 6
            assert all(c["options"] == 3 for c in _SAVE_CALLS)
            assert doc_a.active == "Small"  # restored after config loop
            assert sw.closed_titles and "partB.SLDPRT" in sw.closed_titles[-1]
            assert doc_a in sw.docs  # already-open doc not closed
            # focus restored to original active doc at end
            assert sw.docs[0] is doc_a

            # Failure isolation: one existing target without overwrite, one success
            out2 = os.path.join(td, "out2")
            os.makedirs(out2)
            existing = os.path.join(out2, "partA__Small.step")
            with open(existing, "wb") as fh:
                fh.write(b"old")
            report2 = export_pack.batch_export({
                "sources": [src_a],
                "formats": ["step"],
                "output_dir": out2,
                "configurations": ["Small"],
                "overwrite": False,
            }, lambda args: sw)
            assert report2["ok"] is False
            assert report2["summary"]["failed"] == 1
            assert "FILE_EXISTS" in report2["documents"][0]["outputs"][0]["error"]
            with open(existing, "rb") as fh:
                assert fh.read() == b"old"

            # Duplicate output names from two same-stem sources in different dirs
            sub = os.path.join(td, "other")
            os.makedirs(sub)
            dup_src = os.path.join(sub, "partA.SLDPRT")
            with open(dup_src, "wb") as fh:
                fh.write(b"x")
            doc_dup = FakeDoc(path=dup_src)
            sw_open_state = [doc_a, doc_dup]
            old_focus2 = sw_com.focus_doc
            sw_com.focus_doc = lambda s, p: s.docs[0]
            old_sw_doc = sw.docs
            sw.docs = sw_open_state
            try:
                report3 = export_pack.batch_export({
                    "sources": [src_a, dup_src],
                    "formats": ["step"],
                    "output_dir": os.path.join(td, "out3"),
                }, lambda args: sw)
            finally:
                sw_com.focus_doc = old_focus2
                sw.docs = old_sw_doc
            assert report3["ok"] is False
            assert any("DUPLICATE_OUTPUT" in (o.get("error") or "")
                       for d in report3["documents"] for o in d["outputs"])

            # Illegal config name reported per document, no output
            report4 = export_pack.batch_export({
                "sources": [src_a],
                "formats": ["step"],
                "output_dir": os.path.join(td, "out4"),
                "configurations": ["NoSuch"],
            }, lambda args: sw)
            assert report4["ok"] is False
            assert "没有配置" in report4["documents"][0]["error"]
        finally:
            sw_com.focus_doc = old_focus
            sw_com.open_document_by_path = old_open
            sw_com.close_document = old_close


def test_pack_and_go():
    with tempfile.TemporaryDirectory() as td:
        src_dir = os.path.join(td, "model")
        os.makedirs(src_dir)
        main = os.path.join(src_dir, "main.SLDASM")
        dep = os.path.join(src_dir, "sub", "part.SLDPRT")
        os.makedirs(os.path.dirname(dep))
        drawing = os.path.join(src_dir, "main.SLDDRW")
        for path, data in ((main, b"main"), (dep, b"part"), (drawing, b"draw")):
            with open(path, "wb") as fh:
                fh.write(data)

        unsup = os.path.join(src_dir, "hidden.SLDPRT")
        with open(unsup, "wb") as fh:
            fh.write(b"hidden")
        toolbox = os.path.join(src_dir, "Toolbox", "bolt.sldprt")
        os.makedirs(os.path.dirname(toolbox))
        with open(toolbox, "wb") as fh:
            fh.write(b"bolt")

        doc = FakeDoc(
            path=main, doc_type=2,
            deps=[dep, unsup, toolbox],
            comps=[FakeComp(unsup, suppressed=True), FakeComp(toolbox, suppressed=False)],
            extension=FakeExtension(None),
        )
        sw = FakeSw([doc])
        out_dir = os.path.join(td, "pack")
        res = export_pack.pack_and_go(
            sw, doc, out_dir, overwrite=False, include_toolbox_components=False)
        assert res["ok"] and res["mode"] == "pack_and_go"
        assert res["backend"] == "staged_dependencies"
        assert res["manualReviewRequired"] is True
        assert res["fallbackReason"]
        paths = [o["path"] for o in res["outputs"]]
        assert any(p.endswith("main.SLDASM") for p in paths)
        assert any(p.endswith("main.SLDDRW") for p in paths)
        assert any(p.endswith("part.SLDPRT") for p in paths)
        assert not any(p.endswith("hidden.SLDPRT") for p in paths)  # suppressed skipped
        assert not any(p.endswith("bolt.sldprt") for p in paths)  # toolbox skipped
        manifest = res["manifest"]
        assert os.path.isfile(manifest)
        with open(manifest, encoding="utf-8") as fh:
            data = json.load(fh)
        assert data["backend"] == "staged_dependencies" and data["limitations"]
        # Relative layout preserved under common parent
        assert os.path.isfile(os.path.join(out_dir, "sub", "part.SLDPRT"))
        # Non-empty target without overwrite fails
        expect_error("FILE_EXISTS", lambda: export_pack.pack_and_go(
            sw, doc, out_dir, overwrite=False))
        # overwrite=true succeeds
        res_ow = export_pack.pack_and_go(sw, doc, out_dir, overwrite=True)
        assert res_ow["ok"] and res_ow["backend"] == "staged_dependencies"

        # blocked policy raises when native unavailable
        expect_error("PACK_AND_GO_FAILED", lambda: export_pack.pack_and_go(
            sw, doc, os.path.join(td, "blocked"), fallback_policy="blocked"))

        # unsaved doc rejected
        unsaved = FakeDoc(path="")
        expect_error("MODEL_NOT_SAVED", lambda: export_pack.pack_and_go(
            sw, unsaved, os.path.join(td, "unsaved")))

        # Native success path
        native_out = os.path.join(td, "native")

        def writer(target_prefix):
            os.makedirs(target_prefix, exist_ok=True)
            with open(os.path.join(target_prefix, "main.SLDASM"), "wb") as fh:
                fh.write(b"native-main")
            with open(os.path.join(target_prefix, "part.SLDPRT"), "wb") as fh:
                fh.write(b"native-part")

        pkg_holder = {}

        def pkg_factory():
            pkg = FakePackage(target_writer=writer, save_result=(0,))
            pkg_holder["pkg"] = pkg
            return pkg

        native_doc = FakeDoc(path=main, doc_type=2, deps=[dep],
                             extension=FakeExtension(pkg_factory))
        native_sw = FakeSw([native_doc])
        res_native = export_pack.pack_and_go(
            native_sw, native_doc, native_out,
            include_drawings=False, include_toolbox_components=False,
            include_suppressed=True, flatten=True)
        assert res_native["ok"] and res_native["backend"] == "native"
        assert res_native["status_codes"] == [0]
        assert res_native["producedCount"] == 2
        assert len(res_native["outputs"]) == 2
        assert not os.path.exists(os.path.join(native_out, export_pack.PACK_AND_GO_MANIFEST))
        pkg = pkg_holder["pkg"]
        assert pkg.props["IncludeDrawings"] is False
        assert pkg.props["IncludeToolboxComponents"] is False
        assert pkg.props["IncludeSuppressed"] is True
        assert pkg.props["FlattenToSingleFolder"] is True
        assert pkg.save_to == (True, native_out + os.sep)

        # Native nonzero status falls back to staging
        fail_out = os.path.join(td, "nativefail")
        fail_doc = FakeDoc(path=main, doc_type=2, deps=[dep],
                           extension=FakeExtension(lambda: FakePackage(save_result=(3,))))
        res_fail = export_pack.pack_and_go(FakeSw([fail_doc]), fail_doc, fail_out)
        assert res_fail["backend"] == "staged_dependencies"
        assert "非零" in res_fail["fallbackReason"]


def main():
    old_save = sw_com.save_as
    sw_com.save_as = fake_save_as
    try:
        for name, fn in [
            ("validators", test_validators),
            ("single_export", test_single_export),
            ("batch_export", test_batch_export),
            ("pack_and_go", test_pack_and_go),
        ]:
            fn()
            print("PASS %s" % name)
    finally:
        sw_com.save_as = old_save
    print("P4 离线回归全部 PASS")


if __name__ == "__main__":
    main()