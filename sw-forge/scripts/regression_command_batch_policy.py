# -*- coding: utf-8 -*-
"""离线回归：COM command_batch 诊断状态 + verify_delivery commandBatch 回执。

覆盖：
1. command_batch(status=...) 在 被关闭 / 外部占用 / 标志读不到 / marker 写失败 /
   成功获取 / 外层嵌套 六种路径下回写 entered/mode/reason/occupied，且不改原跳过语义；
2. verify_delivery 的 commandBatch 汇总：正常进入时 fallback=false；
   模拟 com_in_progress 时 fallback=true、skipped 列出 memoryDiag/treeHygiene 与原因，
   stderr 输出 `[verify_delivery] batch=fallback ...`。
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "core" / "py"))

import forge_server  # noqa: E402,F401
import sw_core  # noqa: E402
import sw_com  # noqa: E402
import ops_delivery  # noqa: E402


def expect(cond, msg=""):
    if not cond:
        raise AssertionError(msg or "expect failed")


class FakeSW:
    def __init__(self, flag=False):
        self._flag = bool(flag)
        self.writes = []

    @property
    def CommandInProgress(self):
        return self._flag

    @CommandInProgress.setter
    def CommandInProgress(self, value):
        self._flag = bool(value)
        self.writes.append(bool(value))

    def GetProcessID(self):
        return None


class UnreadableSW:
    @property
    def CommandInProgress(self):
        raise RuntimeError("flag unreadable")


def test_command_batch_status():
    tmp = tempfile.mkdtemp(prefix="swforge-batch-status-")
    marker = os.path.join(tmp, "com-batch-active.json")
    old_marker = os.environ.get("SW_FORGE_COM_BATCH_FILE")
    old_enable = os.environ.get("SW_FORGE_COM_BATCH")
    os.environ["SW_FORGE_COM_BATCH_FILE"] = marker
    try:
        # 1) SW_FORGE_COM_BATCH=0 -> disabled，不碰标志
        os.environ["SW_FORGE_COM_BATCH"] = "0"
        sw = FakeSW(False)
        st = {}
        with sw_core.command_batch(sw, op="offline_test", status=st):
            expect(sw.CommandInProgress is False, "disabled 不应置位")
        expect(st.get("entered") is False and st.get("reason") == "disabled", st)
        os.environ.pop("SW_FORGE_COM_BATCH", None)

        # 2) 外部占用（CommandInProgress=True）-> 不抢、不恢复、报告 com_in_progress
        sw = FakeSW(True)
        st = {}
        with sw_core.command_batch(sw, op="offline_test", status=st):
            expect(sw.CommandInProgress is True, "占用中不应改写标志")
        expect(st.get("entered") is False and st.get("reason") == "com_in_progress"
               and st.get("occupied") is True, st)
        expect(sw.CommandInProgress is True and sw.writes == [], "占用时不应写标志")

        # 3) 标志读不到 -> flag_unreadable，不崩不写
        st = {}
        with sw_core.command_batch(UnreadableSW(), op="offline_test", status=st):
            pass
        expect(st.get("entered") is False and st.get("reason") == "flag_unreadable", st)

        # 4) marker 写失败 -> marker_write_failed，不置位
        blocker = os.path.join(tmp, "blocker")
        Path(blocker).write_text("x", encoding="utf-8")
        os.environ["SW_FORGE_COM_BATCH_FILE"] = os.path.join(blocker, "child.json")
        sw = FakeSW(False)
        st = {}
        with sw_core.command_batch(sw, op="offline_test", status=st):
            expect(sw.CommandInProgress is False, "marker 写失败不应置位")
        expect(st.get("entered") is False and st.get("reason") == "marker_write_failed", st)
        os.environ["SW_FORGE_COM_BATCH_FILE"] = marker

        # 5) 正常获取 + 嵌套：进入时置位、退出恢复、marker 删除
        sw = FakeSW(False)
        st = {}
        with sw_core.command_batch(sw, op="offline_test", status=st):
            expect(sw.CommandInProgress is True, "获取后应为 True")
            expect(os.path.isfile(marker), "获取后应有 marker")
            st_nested = {}
            with sw_core.command_batch(sw, op="offline_test", status=st_nested):
                expect(sw.CommandInProgress is True, "嵌套中应保持 True")
            expect(st_nested.get("entered") is True and st_nested.get("mode") == "nested"
                   and st_nested.get("reason") == "already_in_batch", st_nested)
        expect(st.get("entered") is True and st.get("mode") == "acquired"
               and st.get("reason") == "", st)
        expect(sw.CommandInProgress is False, "退出应恢复 False")
        expect(not os.path.exists(marker), "退出应清理 marker")
    finally:
        if old_marker is None:
            os.environ.pop("SW_FORGE_COM_BATCH_FILE", None)
        else:
            os.environ["SW_FORGE_COM_BATCH_FILE"] = old_marker
        if old_enable is None:
            os.environ.pop("SW_FORGE_COM_BATCH", None)
        else:
            os.environ["SW_FORGE_COM_BATCH"] = old_enable


def test_verify_command_batch_report():
    tmpdir = tempfile.mkdtemp(prefix="swforge-verify-batch-")
    path = os.path.join(tmpdir, "part.SLDPRT")
    with open(path, "wb") as fh:
        fh.write(b"fake-solidworks-file-body")
    st_file = os.stat(path)
    with open(path, "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    receipt_file = os.path.join(tmpdir, "verify-receipts.json")
    old_env = os.environ.get("SW_FORGE_VERIFY_RECEIPTS")
    os.environ["SW_FORGE_VERIFY_RECEIPTS"] = receipt_file
    saved = {
        "_sw": ops_delivery._sw,
        "focus_doc": sw_com.focus_doc,
        "doc_title": sw_com.doc_title,
        "doc_path": sw_com.doc_path,
        "is_dirty": sw_com.is_dirty,
        "command_batch": sw_com.command_batch,
        "_latest_file_receipt": ops_delivery._latest_file_receipt,
        "_check_diag_color": ops_delivery._check_diag_color,
        "_check_tree_hygiene": ops_delivery._check_tree_hygiene,
        "_check_hole_acceptance": ops_delivery._check_hole_acceptance,
    }
    fake_sw = object()
    fake_doc = object()

    class _NullBatch:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_lookup(want):
        cur = ops_delivery._disk_facts(path)
        return {
            "seq": 1, "op": "save", "t": "2026-12-29 12:00:00", "run": "r1",
            "receipt": {"local_copy": path, "size": cur["size"],
                        "mtime": cur["mtime"], "sha256": cur["sha256"]},
        }

    try:
        ops_delivery._sw = lambda args: fake_sw
        sw_com.focus_doc = lambda sw, ref: fake_doc
        sw_com.doc_title = lambda doc: "part.SLDPRT"
        sw_com.doc_path = lambda doc: path
        sw_com.is_dirty = lambda doc: False
        ops_delivery._latest_file_receipt = fake_lookup
        ops_delivery._check_diag_color = lambda *a, **kw: None
        ops_delivery._check_tree_hygiene = lambda *a, **kw: None
        ops_delivery._check_hole_acceptance = lambda *a, **kw: None

        # 正常：两段只读扫描都进入批量
        def fake_ok(sw, **kw):
            st = kw.get("status")
            if isinstance(st, dict):
                st.update(entered=True, mode="acquired", reason="", occupied=False)
            return _NullBatch()

        sw_com.command_batch = fake_ok
        r_ok = ops_delivery.verify_delivery({"doc": "part.SLDPRT", "reopen": False})
        cb = r_ok.get("commandBatch") or {}
        expect(cb.get("attempted") == 2 and cb.get("entered") == 2, cb)
        expect(cb.get("fallback") is False and cb.get("skipped") == [], cb)

        # 模拟 SW 被占用：两段都退回慢路径，回执和 stderr 都要能看出来
        def fake_occupied(sw, **kw):
            st = kw.get("status")
            if isinstance(st, dict):
                st.update(entered=False, mode="", reason="com_in_progress", occupied=True)
            return _NullBatch()

        sw_com.command_batch = fake_occupied
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            r_bad = ops_delivery.verify_delivery({"doc": "part.SLDPRT", "reopen": False})
        cb = r_bad.get("commandBatch") or {}
        expect(cb.get("attempted") == 2 and cb.get("entered") == 0, cb)
        expect(cb.get("fallback") is True, cb)
        expect([x.get("phase") for x in cb.get("skipped", [])] == ["memoryDiag", "treeHygiene"],
               cb.get("skipped"))
        expect(all(x.get("reason") == "com_in_progress" for x in cb.get("skipped", [])), cb)
        err_text = err.getvalue()
        expect("batch=fallback phase=memoryDiag reason=com_in_progress" in err_text, err_text)
        expect("batch=fallback phase=treeHygiene reason=com_in_progress" in err_text, err_text)
        # 落盘回执也要带同样诊断（便于事后排查突然回到十几秒的场景）
        stored = json.loads(Path(receipt_file).read_text(encoding="utf-8"))
        rec = list(stored["records"].values())[0]
        expect((rec.get("commandBatch") or {}).get("fallback") is True, rec.get("commandBatch"))
    finally:
        ops_delivery._sw = saved["_sw"]
        sw_com.focus_doc = saved["focus_doc"]
        sw_com.doc_title = saved["doc_title"]
        sw_com.doc_path = saved["doc_path"]
        sw_com.is_dirty = saved["is_dirty"]
        sw_com.command_batch = saved["command_batch"]
        ops_delivery._latest_file_receipt = saved["_latest_file_receipt"]
        ops_delivery._check_diag_color = saved["_check_diag_color"]
        ops_delivery._check_tree_hygiene = saved["_check_tree_hygiene"]
        ops_delivery._check_hole_acceptance = saved["_check_hole_acceptance"]
        if old_env is None:
            os.environ.pop("SW_FORGE_VERIFY_RECEIPTS", None)
        else:
            os.environ["SW_FORGE_VERIFY_RECEIPTS"] = old_env
        _ = st_file


def main():
    test_command_batch_status()
    test_verify_command_batch_report()
    print("PASS regression_command_batch_policy (status 六路径 / verify commandBatch 回执与回退告警)")


if __name__ == "__main__":
    main()
