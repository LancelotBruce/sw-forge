# -*- coding: utf-8 -*-
"""阶段 3 离线回归：new 目标已存在时路径预检硬停 / overwrite 备份 / 失败还原（不连 SolidWorks）。

覆盖：
  - 目标存在且未 overwrite：抛 FILE_EXISTS + ACTIVE_DOC_UNCHANGED，不调 new_document/_attach_name，
    活动文档不变、原文件不动；
  - overwrite=true 不带 backupPath：旧文件移到同目录 .bak-时间戳，新文档落盘，回包带 backupPath/overwritten；
  - overwrite=true + 显式 backupPath：旧文件移到指定路径；
  - backupPath 已存在：提前报 FILE_EXISTS，旧文件与活动文档都不变；
  - 新建/落盘失败时旧文件从备份还原回原位；
  - 目标不存在：正常新建，不产生备份字段。

运行：
  python scripts/regression_new_file_exists_p3.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "packages/core/py", ROOT / "packages/feature/py"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import forge_server  # noqa: F401,E402
import ops_document  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class _Harness:
    def __init__(self, folder, active_title="原活动件", active_path="C:/old/active.SLDPRT"):
        self.folder = str(folder)
        self.active_doc = SimpleNamespace(title=active_title, path=active_path)
        self.calls = {"new": 0, "attach": 0, "forget": 0}
        self.fail_new = False
        self.fail_attach = False
        self.saved = {}

    def __enter__(self):
        self.saved = {
            "sw": ops_document._sw,
            "out_dir": ops_document._out_dir,
            "forget": ops_document._forget_binding,
            "attach": ops_document._attach_name,
            "new_document": sw_com.new_document,
            "active_doc_or_none": sw_com.active_doc_or_none,
            "doc_title": sw_com.doc_title,
            "doc_path": sw_com.doc_path,
        }
        ops_document._sw = lambda args: object()
        ops_document._out_dir = lambda args: self.folder
        ops_document._forget_binding = lambda p: self.calls.__setitem__("forget", self.calls["forget"] + 1)
        sw_com.active_doc_or_none = lambda sw: self.active_doc
        sw_com.doc_title = lambda doc: getattr(doc, "title", "")
        sw_com.doc_path = lambda doc: getattr(doc, "path", "")
        def fake_new_document(sw, kind="part", template=""):
            self.calls["new"] += 1
            if self.fail_new:
                raise RuntimeError("fake new failure")
            return {"ok": True, "kind": kind, "title": "新件", "path": "", "untitled": True}
        def fake_attach(sw, res, name, folder, kind="part"):
            self.calls["attach"] += 1
            if self.fail_attach:
                raise sw_com.SwError("SAVE_FAILED：fake save failure")
            target = os.path.join(folder, str(name) + {"assembly": ".SLDASM", "drawing": ".SLDDRW"}.get(kind, ".SLDPRT"))
            with open(target, "wb") as f:
                f.write(b"NEW")
            return {"ok": True, "name": name, "title": name, "path": target, "named": True, "untitled": False}
        sw_com.new_document = fake_new_document
        ops_document._attach_name = fake_attach
        return self

    def __exit__(self, *exc):
        ops_document._sw = self.saved["sw"]
        ops_document._out_dir = self.saved["out_dir"]
        ops_document._forget_binding = self.saved["forget"]
        ops_document._attach_name = self.saved["attach"]
        sw_com.new_document = self.saved["new_document"]
        sw_com.active_doc_or_none = self.saved["active_doc_or_none"]
        sw_com.doc_title = self.saved["doc_title"]
        sw_com.doc_path = self.saved["doc_path"]


def test_existing_without_overwrite_hard_stops():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "壳体.SLDPRT")
        with open(target, "wb") as f:
            f.write(b"OLD")
        with _Harness(td) as h:
            err = None
            try:
                ops_document.new({"name": "壳体", "dir": td, "type": "part"})
            except sw_com.SwError as exc:
                err = exc
            expect(err is not None and str(err).startswith("FILE_EXISTS"), "应报 FILE_EXISTS: %r" % err)
            expect("ACTIVE_DOC_UNCHANGED" in str(err), str(err))
            data = getattr(err, "data", {}) or {}
            expect(data.get("code") == "ACTIVE_DOC_UNCHANGED"
                   and data.get("activeDocUnchanged") is True
                   and data.get("activeDoc") == "原活动件"
                   and data.get("activeDocPath") == "C:/old/active.SLDPRT", data)
            expect(data.get("overwriteSupported") is True and data.get("suggestedActions"), data)
            expect(h.calls["new"] == 0 and h.calls["attach"] == 0, h.calls)
            expect(Path(target).read_bytes() == b"OLD", "原文件不应被改动")


def test_overwrite_auto_backup():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "壳体.SLDPRT")
        with open(target, "wb") as f:
            f.write(b"OLD")
        with _Harness(td) as h:
            out = ops_document.new({"name": "壳体", "dir": td, "type": "part", "overwrite": True})
            expect(h.calls["new"] == 1 and h.calls["attach"] == 1, h.calls)
            expect(out.get("overwritten") is True, out)
            backup = out.get("backupPath") or ""
            expect(backup and os.path.isfile(backup) and ".bak-" in os.path.basename(backup), out)
            expect(Path(backup).read_bytes() == b"OLD", "备份应保留旧文件内容")
            expect(Path(target).read_bytes() == b"NEW", "目标应为新文件内容")
            expect(h.calls["forget"] == 1, h.calls)


def test_overwrite_explicit_backup_path_and_existing_backup_rejected():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "壳体.SLDPRT")
        with open(target, "wb") as f:
            f.write(b"OLD")
        bdir = os.path.join(td, "bak")
        os.makedirs(bdir)
        with _Harness(td) as h:
            out = ops_document.new({"name": "壳体", "dir": td, "type": "part",
                                    "overwrite": True, "backupPath": bdir})
            backup = out.get("backupPath") or ""
            expect(backup == os.path.join(bdir, "壳体.SLDPRT"), out)
            expect(Path(backup).read_bytes() == b"OLD" and Path(target).read_bytes() == b"NEW", out)
            expect(h.calls["new"] == 1, h.calls)

    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "壳体.SLDPRT")
        backup = os.path.join(td, "keep.bak")
        with open(target, "wb") as f:
            f.write(b"OLD")
        with open(backup, "wb") as f:
            f.write(b"KEEP")
        with _Harness(td) as h:
            err = None
            try:
                ops_document.new({"name": "壳体", "dir": td, "type": "part",
                                  "overwrite": True, "backupPath": backup})
            except sw_com.SwError as exc:
                err = exc
            expect(err is not None and str(err).startswith("FILE_EXISTS"), "备份已存在应报 FILE_EXISTS: %r" % err)
            expect(h.calls["new"] == 0 and h.calls["attach"] == 0, h.calls)
            expect(Path(target).read_bytes() == b"OLD" and Path(backup).read_bytes() == b"KEEP",
                   "目标与已有备份都不应被改")


def test_failure_after_backup_restores_old_file():
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "壳体.SLDPRT")
        with open(target, "wb") as f:
            f.write(b"OLD-REAL")
        with _Harness(td) as h:
            h.fail_attach = True
            err = None
            try:
                ops_document.new({"name": "壳体", "dir": td, "type": "part", "overwrite": True})
            except sw_com.SwError as exc:
                err = exc
            expect(err is not None and str(err).startswith("SAVE_FAILED"), "应保留 SAVE_FAILED: %r" % err)
            expect(Path(target).read_bytes() == b"OLD-REAL", "落盘失败后应把旧文件还原回原位")
            leftovers = [n for n in os.listdir(td) if ".bak-" in n]
            expect(not leftovers, "还原后不应残留自动备份: %r" % leftovers)


def test_new_target_no_backup_fields():
    with tempfile.TemporaryDirectory() as td:
        with _Harness(td) as h:
            out = ops_document.new({"name": "全新件", "dir": td, "type": "part"})
            expect(h.calls["new"] == 1 and h.calls["attach"] == 1, h.calls)
            expect("backupPath" not in out and "overwritten" not in out, out)
            expect(Path(out["path"]).read_bytes() == b"NEW", out)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL PASS regression_new_file_exists_p3")
