# -*- coding: utf-8 -*-
"""离线回归：verify_delivery 分阶段耗时 + opt-in 同哈希复用 reopen + view/shot timing。

覆盖：
1. reuse 判定：无旧回执/上次未 reopen/上次失败/哈希变/size-mtime 变/路径变均不可复用；
   完全一致才复用，并返回 hash_unchanged；
2. verify_delivery(reopen=false) 回执带 timing（focus/statHash/receiptLookup/memoryDiag/persist/total），
   不把内部 _startedAtPerf 写进回执；
3. verify_delivery(reopen=true, reuse_reopen_if_unchanged=true) 命中同哈希回执时，
   不调用关闭/重开/快照，回执 reopenSkipped=true、reopenReuse 摘要、reopen_reused 检查；
   哈希变了不复用（退回完整重开路径，本用例绝不真进 SW，借 close 抛错证明走了重开）。
4. ops_view/view 与 shot.look 的 timing 字段接线检查。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "core" / "py"))

import forge_server  # noqa: E402,F401
import ops_delivery  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg=""):
    if not cond:
        raise AssertionError(msg or "expect failed")


def test_reuse_decision():
    facts = {"path": r"C:\tmp\a.SLDPRT", "sha256": "a" * 64, "size": 100, "mtime": 200}
    good = {"reopened": True, "ok": True, "verdict": "pass", "sha256": "a" * 64,
            "size": 100, "mtime": 200, "path": facts["path"], "verifiedAt": "2026-12-26 10:00:00"}
    expect(ops_delivery._reopen_reuse_decision(good, facts) == (True, "hash_unchanged"),
           "一致回执应可复用")
    expect(ops_delivery._reopen_reuse_decision(None, facts)[1] == "no_previous_verify", "无旧回执")
    bad = dict(good, reopened=False)
    expect(ops_delivery._reopen_reuse_decision(bad, facts)[1] == "previous_not_reopened", "未 reopen")
    bad = dict(good, ok=False)
    expect(ops_delivery._reopen_reuse_decision(bad, facts)[1] == "previous_verify_not_ok", "上次失败")
    bad = dict(good, verdict="fail")
    expect(ops_delivery._reopen_reuse_decision(bad, facts)[1] == "previous_verify_not_ok", "上次 fail")
    bad = dict(good, sha256="b" * 64)
    expect(ops_delivery._reopen_reuse_decision(bad, facts)[1] == "sha256_changed", "哈希变化")
    bad = dict(good, mtime=201)
    expect(ops_delivery._reopen_reuse_decision(bad, facts)[1] == "stat_changed", "mtime 变化")
    bad = dict(good, path=r"C:\tmp\b.SLDPRT")
    expect(ops_delivery._reopen_reuse_decision(bad, facts)[1] == "path_changed", "路径变化")


def test_verify_timing_and_reuse():
    tmpdir = tempfile.mkdtemp(prefix="swforge-verify-timing-")
    path = os.path.join(tmpdir, "part.SLDPRT")
    with open(path, "wb") as fh:
        fh.write(b"fake-solidworks-file-body")
    st = os.stat(path)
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
        "close_document": sw_com.close_document,
        "_take_snapshot": ops_delivery._take_snapshot,
    }
    fake_sw = object()
    fake_doc = object()
    batch_calls = []
    try:
        ops_delivery._sw = lambda args: fake_sw
        sw_com.focus_doc = lambda sw, ref: fake_doc
        sw_com.doc_title = lambda doc: "part.SLDPRT"
        sw_com.doc_path = lambda doc: path
        sw_com.is_dirty = lambda doc: False

        class _NullBatch:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_command_batch(sw, **kw):
            batch_calls.append(kw.get("op"))
            st = kw.get("status")
            if isinstance(st, dict):
                st.update(entered=True, mode="acquired", reason="", occupied=False)
            return _NullBatch()

        sw_com.command_batch = fake_command_batch

        def fake_lookup(want):
            expect(ops_delivery._norm_path(want) == ops_delivery._norm_path(path), want)
            cur = ops_delivery._disk_facts(path)
            return {
                "seq": 7, "op": "save", "t": "2026-12-26 10:00:00", "run": "r1",
                "receipt": {"local_copy": path, "size": cur["size"],
                            "mtime": cur["mtime"], "sha256": cur["sha256"]},
            }

        ops_delivery._latest_file_receipt = fake_lookup
        ops_delivery._check_diag_color = lambda doc, receipt, checks, phase, allow: checks.append(
            ops_delivery._check_row("diag_color_clean", True, 0, 0, "phase=%s" % phase))
        ops_delivery._take_snapshot = lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("reuse 命中时不应重开/快照"))
        sw_com.close_document = lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("reuse 命中时不应关闭文档"))

        r1 = ops_delivery.verify_delivery({"doc": "part.SLDPRT", "reopen": False})
        tm = r1.get("timing") or {}
        for key in ("focusMs", "statHashMs", "receiptLookupMs", "memoryDiagMs",
                    "persistMs", "totalMs"):
            expect(isinstance(tm.get(key), (int, float)) and tm[key] >= 0, (key, tm))
        expect(batch_calls.count("verify_delivery") >= 2,
               "只读扫描阶段应包在 command_batch 内（memoryDiag/treeHygiene）: %r" % (batch_calls,))
        cb = r1.get("commandBatch") or {}
        expect(cb.get("fallback") is False and cb.get("entered") == cb.get("attempted") >= 2,
               "verify 回执应带 commandBatch 批量诊断且未回退: %r" % (cb,))
        expect("_startedAtPerf" not in r1, "内部计时应从回执剔除")
        stored = json.loads(Path(receipt_file).read_text(encoding="utf-8"))
        rec = list(stored["records"].values())[0]
        expect("_startedAtPerf" not in rec and isinstance(rec.get("timing"), dict), rec)
        expect(isinstance(rec["timing"].get("totalMs"), (int, float)), rec)

        # 写入一个同哈希的成功 reopen 回执，随后验证 opt-in 复用路径
        prev = {
            "path": path, "doc": "part.SLDPRT", "sha256": sha, "size": st.st_size,
            "mtime": int(st.st_mtime), "reopened": True, "ok": True, "verdict": "pass",
            "verifiedAt": "2026-12-26 10:05:00", "receiptFile": receipt_file,
        }
        payload = {"version": 1, "updatedAt": "2026-12-26 10:05:00",
                   "records": {ops_delivery._norm_path(path): prev}}
        Path(receipt_file).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        r2 = ops_delivery.verify_delivery({"doc": "part.SLDPRT", "reopen": True,
                                           "reuse_reopen_if_unchanged": True})
        expect(r2.get("reopenSkipped") is True and r2.get("reopened") is False, r2)
        expect(r2.get("reopenSkippedReason") == "hash_unchanged", r2)
        expect((r2.get("reopenReuse") or {}).get("verifiedAt") == "2026-12-26 10:05:00", r2)
        ids = [c.get("id") for c in r2.get("checks", [])]
        expect("reopen_reused" in ids, ids)
        tm2 = r2.get("timing") or {}
        for key in ("previousVerifyMs", "persistMs", "totalMs"):
            expect(isinstance(tm2.get(key), (int, float)) and tm2[key] >= 0, (key, tm2))

        # 同参数但把盘上文件改掉 => 哈希变化，必须退回完整重开路径（这里 close 抛错证明没复用）
        with open(path, "ab") as fh:
            fh.write(b"-changed")
        old_mtime = os.stat(path).st_mtime
        os.utime(path, (old_mtime, old_mtime))
        # 旧 verify 回执仍记录旧哈希；假 save 回执跟上新盘上哈希，确保能进入 reuse 判定
        Path(receipt_file).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        r3_code = None
        r3_data = None
        try:
            ops_delivery.verify_delivery({"doc": "part.SLDPRT", "reopen": True,
                                          "reuse_reopen_if_unchanged": True})
        except sw_com.SwError as exc:
            r3_code = str(exc)
            r3_data = getattr(exc, "data", None)
        expect(r3_data is not None and r3_data.get("reopenReuseMiss") in (
            "sha256_changed", "stat_changed"), (r3_code, r3_data and r3_data.get("reopenReuseMiss")))
        expect(r3_data.get("reopened") is False or r3_data.get("verdict") == "fail", r3_data)
    finally:
        ops_delivery._sw = saved["_sw"]
        sw_com.focus_doc = saved["focus_doc"]
        sw_com.doc_title = saved["doc_title"]
        sw_com.doc_path = saved["doc_path"]
        sw_com.is_dirty = saved["is_dirty"]
        sw_com.command_batch = saved["command_batch"]
        ops_delivery._latest_file_receipt = saved["_latest_file_receipt"]
        ops_delivery._check_diag_color = saved["_check_diag_color"]
        sw_com.close_document = saved["close_document"]
        ops_delivery._take_snapshot = saved["_take_snapshot"]
        if old_env is None:
            os.environ.pop("SW_FORGE_VERIFY_RECEIPTS", None)
        else:
            os.environ["SW_FORGE_VERIFY_RECEIPTS"] = old_env


def test_wiring():
    view_src = (ROOT / "packages/core/py/ops_view.py").read_text(encoding="utf-8")
    view_src += (ROOT / "packages/core/py/view_impl.py").read_text(encoding="utf-8")
    shot_src = (ROOT / "packages/core/py/shot.py").read_text(encoding="utf-8")
    delivery_src = (ROOT / "packages/core/py/ops_delivery.py").read_text(encoding="utf-8")
    delivery_src += (ROOT / "packages/core/py/delivery_verify_impl.py").read_text(encoding="utf-8")
    for key in ("resolveMs", "geometryMs", "gateMs", "prepMs", "shotMs", "restoreMs",
                "geometryDiagMs", "dirtyCheckMs", "totalMs"):
        expect(key in view_src, "ops_view 缺 timing 字段 %s" % key)
    for key in ("captureMs", "cellMs", "composeMs", "shadowMs", "totalMs"):
        expect(key in shot_src, "shot.look 缺 timing 字段 %s" % key)
    for key in ("focusMs", "statHashMs", "receiptLookupMs", "memoryDiagMs",
                "snapshotBeforeMs", "closeMs", "openMs", "snapshotAfterMs",
                "compareMs", "afterDiagMs", "restoreMs", "reuse_reopen_if_unchanged"):
        expect(key in delivery_src, "verify_delivery 缺 timing/复用字段 %s" % key)
    expect(delivery_src.count('sw_com.command_batch(sw, op="verify_delivery", status=state)') == 1,
           "verify_delivery 只读阶段应经统一 _run_readonly 包 command_batch 并回写 status")
    for phase in ("memoryDiag", "treeHygiene", "snapshotBefore", "snapshotAfter", "afterDiag"):
        expect('_run_readonly("%s"' % phase in delivery_src,
               "verify_delivery 缺只读阶段批量接线: %s" % phase)
    expect('"commandBatch"' in delivery_src and "sw-forge.verify-batch.v1" in delivery_src,
           "verify_delivery 回执缺 commandBatch 诊断字段")


def main():
    test_reuse_decision()
    test_verify_timing_and_reuse()
    test_wiring()
    print("PASS regression_verify_timing_reuse (reuse 判定 / timing / 同哈希复用 / 接线)")


if __name__ == "__main__":
    main()