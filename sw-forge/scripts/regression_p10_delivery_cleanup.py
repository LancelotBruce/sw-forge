# -*- coding: utf-8 -*-
"""P10 交付门控与清理删除离线回归（不连接 SolidWorks）。

覆盖：
  A. delivery_audit: status/present/defer 状态机 + 持久化回执
     - 审计通过才允许 present，回执绑定文件 sha256/size/run
     - 文件修订变化后回执过期；defer 仅对当前修订生效且 reason 必填
     - 路径不一致/无盘文件拒绝 present；present 后清 defer；已交付不可 defer
  B. feat_delete: 实体选择解析 + DeleteBody 调用与删后回读（fake COM）
     - body_indices / bodies / body_names / 缺失项 / 越界 / 全选拒绝 / 混用 names 拒绝
  C. doc_delete: confirm 门控 + 类型/锁/打开/脏检查 + 真正删盘与回执（fake COM）

用法：
    D:\\Python\\python.exe scripts\\regression_p10_delivery_cleanup.py
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = str(ROOT / "packages" / "core" / "py")
FEATURE_PY = str(ROOT / "packages" / "feature" / "py")
for p in (CORE_PY, FEATURE_PY):
    if p not in sys.path:
        sys.path.insert(0, p)

import forge_server  # noqa: E402,F401
import ops_delivery  # noqa: E402
import ops_document  # noqa: E402
import ops_feature  # noqa: E402
import recorder  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_error(fn, prefix):
    try:
        fn()
    except sw_com.SwError as exc:
        expect(str(exc).startswith(prefix), f"错误码不符，期望 {prefix}，实际 {exc}")
        return exc
    raise AssertionError(f"应抛 {prefix}，实际没报错")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def op_row(seq, op, doc_path, res, ok=True, code=""):
    return {
        "kind": "op",
        "seq": seq,
        "t": "2026-12-28 10:00:%02d" % seq,
        "op": op,
        "ok": ok,
        "code": code,
        "args": {"doc": doc_path},
        "res": res,
        "targetDocKey": "name:" + os.path.basename(doc_path).lower(),
        "doc": {"title": os.path.basename(doc_path), "path": doc_path, "dirty": False, "solids": 1},
    }


def audit_records(doc_path, data):
    sha = sha256_bytes(data)
    return [
        {"kind": "session", "seq": 1, "t": "2026-12-28 10:00:00"},
        op_row(2, "build", doc_path, {"created": [{"step": 1, "name": "凸台-拉伸1"}]}),
        op_row(3, "save", doc_path, {"path": doc_path, "bytes": len(data),
                                     "receipt": {"sha256": sha, "size": len(data), "mtime": 1}}),
        op_row(4, "verify_delivery", doc_path, {
            "path": doc_path, "sha256": sha, "size": len(data), "mtime": 1,
            "verdict": "pass", "reopened": True,
        }),
    ]


def test_delivery_gate(sandbox):
    doc_path = os.path.join(sandbox, "gate_part.SLDPRT")
    data = b"P10-gate-v1"
    with open(doc_path, "wb") as fh:
        fh.write(data)
    gate_file = os.path.join(sandbox, "delivery-gate.json")
    old_env = os.environ.get("SW_FORGE_DELIVERY_GATE")
    os.environ["SW_FORGE_DELIVERY_GATE"] = gate_file
    orig_runs, orig_read = recorder.runs, recorder.read
    state = {"records": audit_records(doc_path, data)}
    try:
        recorder.runs = lambda limit=1: [{"run": "p10-fake-run"}]
        recorder.read = lambda run="": {"run": "p10-fake-run", "records": state["records"]}

        # 预检状态：审计已过 -> ready，尚未 presented
        st = ops_delivery.delivery_audit({"action": "status", "doc": doc_path})
        expect(st["state"] == "ready", f"初始应 ready，实际 {st['state']}；verdict={st['gateVerdict']} blockers={st['blockers']} warnings={st['warnings']}")
        expect(st["revision"] == sha256_bytes(data), "revision 应为盘上文件 sha256")
        expect(st["receipt"] is None, "初始不应有回执")

        # present -> 回执落盘，绑定 sha/size/run/verdict
        pres = ops_delivery.delivery_audit({"action": "present", "doc": doc_path, "note": "离线回归"})
        expect(pres["state"] == "presented" and pres["alreadyPresented"] is False, f"present 异常：{pres}")
        rc = pres["receipt"]
        expect(rc["revision"] == sha256_bytes(data) and rc["size"] == len(data), "回执哈希/大小不符")
        expect(rc["run"] == "p10-fake-run" and rc["verdict"] in ("pass", "warn"), "回执审计摘要不符")
        expect(os.path.isfile(gate_file), "门控状态文件未落盘")
        gate_data = json.loads(open(gate_file, encoding="utf-8").read())
        saved_rec = gate_data["records"][os.path.normcase(os.path.abspath(doc_path))]
        expect(saved_rec["receipt"]["sha256"] == sha256_bytes(data), "门控文件回执哈希不符")

        st2 = ops_delivery.delivery_audit({"action": "status", "doc": doc_path})
        expect(st2["state"] == "presented" and st2["receiptCurrent"] is True, f"present 后状态异常：{st2}")

        # 已交付同修订再 present：幂等
        pres2 = ops_delivery.delivery_audit({"action": "present", "doc": doc_path})
        expect(pres2["alreadyPresented"] is True, "同修订重复 present 应标 alreadyPresented")
        # 已交付同修订不可 defer
        expect_error(lambda: ops_delivery.delivery_audit(
            {"action": "defer", "doc": doc_path, "reason": "想延期"}), "ALREADY_PRESENTED")

        # 文件改动 -> 回执过期，旧审计 fresh_verify 失败 => blocked
        data2 = b"P10-gate-v2-modified"
        with open(doc_path, "wb") as fh:
            fh.write(data2)
        st3 = ops_delivery.delivery_audit({"action": "status", "doc": doc_path})
        expect(st3["state"] == "blocked", f"文件改动后应 blocked，实际 {st3['state']}")
        expect(st3["receiptStale"] is True and st3["receiptCurrent"] is False, "旧回执应标过期")
        expect_error(lambda: ops_delivery.delivery_audit({"action": "present", "doc": doc_path}),
                     "DELIVERY_GATE_BLOCKED")

        # defer 必须有 reason；合法 defer 仅对当前修订生效
        expect_error(lambda: ops_delivery.delivery_audit(
            {"action": "defer", "doc": doc_path, "reason": " "}), "BAD_REQUEST")
        df = ops_delivery.delivery_audit(
            {"action": "defer", "doc": doc_path, "reason": "还需改一处尺寸"})
        expect(df["state"] == "deferred" and df["revision"] == sha256_bytes(data2), f"defer 异常：{df}")
        st4 = ops_delivery.delivery_audit({"action": "status", "doc": doc_path})
        expect(st4["state"] == "deferred" and st4["deferCurrent"] is True, f"defer 后状态异常：{st4}")
        expect(st4["gateVerdict"] == "fail", "旧审计对新文件应已过期失败")

        # 写入新修订的 verify 记录后：仍是 deferred，但显式 present 可通过并清 defer
        state["records"] = audit_records(doc_path, data2)
        st5 = ops_delivery.delivery_audit({"action": "status", "doc": doc_path})
        expect(st5["state"] == "deferred" and st5["ready"] is True, f"新修订应待显式交付：{st5}")
        pres3 = ops_delivery.delivery_audit({"action": "present", "doc": doc_path})
        expect(pres3["state"] == "presented" and pres3["receipt"]["revision"] == sha256_bytes(data2),
               f"新修订 present 异常：{pres3}")
        st6 = ops_delivery.delivery_audit({"action": "status", "doc": doc_path})
        expect(st6["state"] == "presented" and st6["defer"] is None and st6["deferCurrent"] is False,
               f"present 后应清同修订 defer：{st6}")

        # 路径不一致：审计核验 A，却尝试交付 B
        other_path = os.path.join(sandbox, "gate_part_other.SLDPRT")
        with open(other_path, "wb") as fh:
            fh.write(b"other")
        # 用 doc=title 走审计 A 的 scope，再显式 path=B，触发路径核对保护
        expect_error(lambda: ops_delivery.delivery_audit(
            {"action": "present", "doc": os.path.basename(doc_path), "path": other_path}),
            "DELIVERY_PATH_MISMATCH")

        # 无盘文件拒绝 present
        missing = os.path.join(sandbox, "not_saved.SLDPRT")
        expect_error(lambda: ops_delivery.delivery_audit(
            {"action": "present", "doc": missing}), "DELIVERY_NO_FILE")

        # 无任何日志时 status=blocked，defer 仍可声明但 present 被挡
        recorder.runs = lambda limit=1: []
        recorder.read = lambda run="": {"run": "", "records": []}
        st_empty = ops_delivery.delivery_audit({"action": "status", "doc": doc_path})
        expect(st_empty["state"] == "presented", "已有当前修订回执时 status 应维持 presented")
        fresh_path = os.path.join(sandbox, "empty_case.SLDPRT")
        with open(fresh_path, "wb") as fh:
            fh.write(b"no-log")
        st_no = ops_delivery.delivery_audit({"action": "status", "doc": fresh_path})
        expect(st_no["state"] == "blocked" and st_no["gateVerdict"] == "empty", f"无日志应 blocked：{st_no}")
        expect_error(lambda: ops_delivery.delivery_audit({"action": "present", "doc": fresh_path}),
                     "DELIVERY_GATE_BLOCKED")
    finally:
        recorder.runs, recorder.read = orig_runs, orig_read
        if old_env is None:
            os.environ.pop("SW_FORGE_DELIVERY_GATE", None)
        else:
            os.environ["SW_FORGE_DELIVERY_GATE"] = old_env


class FakeBody:
    def __init__(self, owner, name):
        self.owner = owner
        self.name = name
        self.Name = name
        self.fail_select = False

    def Select2(self, append, arg):
        if self.fail_select:
            return False
        self.owner.select(self, bool(append))
        return True

    def Select(self, append, mark):
        return self.Select2(append, mark)


class FakeFeature:
    def __init__(self, name):
        self.Name = name


class FakeSelectionManager:
    def __init__(self, owner):
        self.owner = owner

    def GetSelectedObjectCount2(self, mark):
        return len(self.owner.selected)


class FakeFeatureManager:
    def __init__(self, owner):
        self.owner = owner

    def InsertDeleteBody2(self, absorbed):
        self.owner.insert_args.append(absorbed)
        if not self.owner.selected:
            return None
        removed = set(self.owner.selected)
        self.owner.bodies[:] = [b for b in self.owner.bodies if b not in removed]
        self.owner.selected.clear()
        self.owner.feature_count += 1
        feat = FakeFeature("删除实体%d" % (self.owner.feature_count))
        self.owner.last_feature = feat
        return feat


class FakePartDoc:
    def __init__(self, body_names, feature_count=5):
        self.bodies = [FakeBody(self, n) for n in body_names]
        self.selected = []
        self.select_calls = []
        self.insert_args = []
        self.last_feature = None
        self.feature_count = feature_count
        self.rebuild_calls = []
        self.SelectionManager = FakeSelectionManager(self)
        self.FeatureManager = FakeFeatureManager(self)

    def select(self, body, append):
        self.select_calls.append((body.name, append))
        if not append:
            self.selected.clear()
        if body not in self.selected:
            self.selected.append(body)

    def GetBodies2(self, body_type, visible):
        return list(self.bodies)

    def ClearSelection2(self, flag):
        self.selected.clear()

    def ForceRebuild3(self, flag):
        self.rebuild_calls.append(flag)
        return True


def test_feat_delete_bodies():
    # 纯解析
    names = ["实体1", "实体2", "实体3"]
    spec = ops_feature._parse_delete_body_request({"body_indices": [1, 3]}, names)
    expect(spec["indices"] == [0, 2] and spec["present_names"] == ["实体1", "实体3"], f"索引解析异常：{spec}")
    spec2 = ops_feature._parse_delete_body_request(
        {"bodies": ["实体2", 1, "实体2", "不存在"]}, names)
    expect(spec2["indices"] == [0, 1] and spec2["present_names"] == ["实体1", "实体2"], f"名称解析异常：{spec2}")
    expect(spec2["missing_names"] == ["不存在"], "缺失实体名应单列")
    spec3 = ops_feature._parse_delete_body_request({"body": "实体3"}, names)
    expect(spec3["indices"] == [2], "body 单值别名应可用")
    expect_error(lambda: ops_feature._parse_delete_body_request({"body_indices": [0]}, names), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_delete_body_request({"body_indices": [4]}, names), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_delete_body_request({"body_indices": [True]}, names), "BAD_REQUEST")
    expect_error(lambda: ops_feature._parse_delete_body_request({"bodies": []}, names), "BAD_REQUEST")
    expect_error(lambda: ops_feature.feat_delete({"names": "凸台-拉伸1", "body_indices": [1]}), "BAD_REQUEST")

    # fake COM 实际删除：只删中间实体，回读实体数/体积/特征数
    orig_snap, orig_count = ops_feature._geom_snapshot, ops_feature._feature_count
    try:
        doc = FakePartDoc(names)
        vol_map = {3: 1200.0, 2: 900.0, 1: 600.0, 0: 0.0}
        ops_feature._geom_snapshot = lambda d: {"volume_mm3": vol_map[len(d.bodies)]}
        ops_feature._feature_count = lambda d: d.feature_count

        dry = ops_feature._delete_bodies(doc, {"body_indices": [2], "dry_run": True})
        expect(dry["dryRun"] is True and len(doc.bodies) == 3 and doc.insert_args == [], "dryRun 不应删实体")
        expect(dry["presentBodies"] == ["实体2"], f"dryRun 回读异常：{dry}")

        res = ops_feature._delete_bodies(doc, {"body_indices": [2]})
        expect(res["removedBodies"] == ["实体2"], f"removed 异常：{res}")
        expect(res["bodyCountBefore"] == 3 and res["bodyCountAfter"] == 2, f"实体计数异常：{res}")
        expect(res["bodyNamesAfter"] == ["实体1", "实体3"], f"删后实体名异常：{res}")
        expect(doc.insert_args == [False], f"InsertDeleteBody2 应传 False：{doc.insert_args}")
        expect(doc.select_calls == [("实体2", False)], f"实体选择调用异常：{doc.select_calls}")
        expect(res["featureCountBefore"] == 5 and res["featureCountAfter"] == 6, f"特征数异常：{res}")
        expect(res["volumeDeltaMm3"] == -300.0, f"体积差异常：{res}")
        expect(doc.rebuild_calls == [False], "删完应重建一次")

        # 名称 + 编号混合、部分缺失仍删已找到的
        doc2 = FakePartDoc(names)
        res2 = ops_feature._delete_bodies(doc2, {"bodies": ["实体3", 1, "找不到"]})
        expect(res2["removedBodies"] == ["实体1", "实体3"], f"混合删除异常：{res2}")
        expect(res2["missingBodies"] == ["找不到"] and len(doc2.bodies) == 1, f"部分缺失处理异常：{res2}")

        # 全选拒绝、全缺失 NOT_FOUND
        doc3 = FakePartDoc(["实体1", "实体2"])
        expect_error(lambda: ops_feature._delete_bodies(doc3, {"body_indices": [1, 2]}),
                     "ALL_BODIES_SELECTED")
        expect(len(doc3.bodies) == 2 and doc3.insert_args == [], "全选拒绝不该动模型")
        expect_error(lambda: ops_feature._delete_bodies(doc3, {"body_names": ["无此实体"]}), "NOT_FOUND")
        expect(len(doc3.bodies) == 2, "全缺失不该动模型")
    finally:
        ops_feature._geom_snapshot, ops_feature._feature_count = orig_snap, orig_count


def test_doc_delete(sandbox):
    state = {"running": False, "open": [], "sw": object()}
    calls = {"connect": 0, "close": []}

    def get_status():
        return SimpleNamespace(running=state["running"], document=None, extra="", error="")

    def connect():
        calls["connect"] += 1
        return state["sw"]

    def open_documents(sw):
        return list(state["open"])

    def doc_title(doc):
        return doc.get("title", "")

    def doc_path(doc):
        return doc.get("path", "")

    def is_dirty(doc):
        return bool(doc.get("dirty", False))

    def close_document(sw, doc, discard=False):
        calls["close"].append(discard)
        res = {"closed": True, "title": doc.get("title", ""),
               "path": doc.get("path", ""), "dirty": bool(doc.get("dirty", False))}
        if not doc.get("stay_open_after_close"):
            state["open"] = [d for d in state["open"] if d is not doc]
        return res

    def open_titles(sw):
        return [doc_title(d) for d in state["open"]]

    names = ["get_status", "connect", "open_documents", "doc_title", "doc_path",
             "is_dirty", "close_document", "open_titles"]
    originals = {n: getattr(sw_com, n) for n in names}
    orig_locked = ops_document._file_locked
    for n, fn in (("get_status", get_status), ("connect", connect),
                  ("open_documents", open_documents), ("doc_title", doc_title),
                  ("doc_path", doc_path), ("is_dirty", is_dirty),
                  ("close_document", close_document), ("open_titles", open_titles)):
        setattr(sw_com, n, fn)
    try:
        part = os.path.join(sandbox, "delete_me.SLDPRT")
        with open(part, "wb") as fh:
            fh.write(b"P10-delete-part")
        digest = sha256_bytes(b"P10-delete-part")

        # confirm 门控：缺失/false/字符串都拒绝，且不动文件
        expect_error(lambda: ops_document.doc_delete({"path": part}), "CONFIRM_REQUIRED")
        expect_error(lambda: ops_document.doc_delete({"path": part, "confirm": False}), "CONFIRM_REQUIRED")
        expect_error(lambda: ops_document.doc_delete({"path": part, "confirm": "true"}), "CONFIRM_REQUIRED")
        expect(os.path.isfile(part), "confirm 被拒后不应删除文件")

        # 非原生后缀拒绝
        txt = os.path.join(sandbox, "not_cad.txt")
        with open(txt, "wb") as fh:
            fh.write(b"txt")
        expect_error(lambda: ops_document.doc_delete({"path": txt, "confirm": True}),
                     "UNSUPPORTED_FILE_TYPE")
        expect(os.path.isfile(txt), "非原生文件不应被删除")

        # 不存在文件
        expect_error(lambda: ops_document.doc_delete(
            {"path": os.path.join(sandbox, "missing.SLDPRT"), "confirm": True}),
            "FILE_NOT_FOUND")

        # 默认 SW 未运行：dryRun 不删，实际删成功并回执 sha256；不调 connect
        dry = ops_document.doc_delete({"path": part, "confirm": True, "dry_run": True})
        expect(dry["dryRun"] is True and dry["deleted"] is False and dry["sha256"] == digest,
               f"dryRun 异常：{dry}")
        expect(os.path.isfile(part), "dryRun 不应删文件")
        res = ops_document.doc_delete({"path": part, "confirm": True})
        expect(res["deleted"] is True and not os.path.exists(part), f"删除异常：{res}")
        expect(res["sha256"] == digest and res["size"] == len(b"P10-delete-part"),
               f"删前回执异常：{res}")
        expect(calls["connect"] == 0, "SW 未运行时不应 connect")

        # 锁文件拒绝
        part2 = os.path.join(sandbox, "locked.SLDPRT")
        with open(part2, "wb") as fh:
            fh.write(b"locked")
        ops_document._file_locked = lambda p: True
        expect_error(lambda: ops_document.doc_delete({"path": part2, "confirm": True}), "FILE_LOCKED")
        expect(os.path.isfile(part2), "锁文件不应删除")
        ops_document._file_locked = orig_locked

        # 打开文档：脏拒绝 / 未传 close 拒绝 / close=true 关后删
        state["running"] = True
        part3 = os.path.join(sandbox, "open_clean.SLDPRT")
        with open(part3, "wb") as fh:
            fh.write(b"open-clean")
        dirty_doc = {"title": "open_clean.SLDPRT", "path": part3, "dirty": True}
        state["open"] = [dirty_doc]
        expect_error(lambda: ops_document.doc_delete(
            {"path": part3, "confirm": True, "close": True}), "DOC_DIRTY")
        expect(os.path.isfile(part3), "脏文档不应删除")

        clean_doc = {"title": "open_clean.SLDPRT", "path": part3, "dirty": False}
        state["open"] = [clean_doc]
        expect_error(lambda: ops_document.doc_delete({"path": part3, "confirm": True}), "DOC_OPEN")
        expect(os.path.isfile(part3), "仍打开的文档未传 close 不应删除")

        closed_res = ops_document.doc_delete({"path": part3, "confirm": True, "close": True})
        expect(closed_res["deleted"] is True and not os.path.exists(part3), f"关闭后删除失败：{closed_res}")
        expect(closed_res["closed"] and closed_res["closed"]["title"] == "open_clean.SLDPRT",
               f"关闭回执异常：{closed_res}")
        expect(calls["close"] and calls["close"][-1] is False, "close_document 应走 discard=False")
        expect(state["open"] == [], "关闭后打开列表应为空")

        # 关闭后仍回读到目标打开：拒绝且文件保留
        part4 = os.path.join(sandbox, "still_open.SLDPRT")
        with open(part4, "wb") as fh:
            fh.write(b"still-open")
        sticky = {"title": "still_open.SLDPRT", "path": part4, "dirty": False,
                  "stay_open_after_close": True}
        state["open"] = [sticky]
        expect_error(lambda: ops_document.doc_delete(
            {"path": part4, "confirm": True, "close": True}), "DOC_STILL_OPEN")
        expect(os.path.isfile(part4), "仍打开的目标不应删除")

        # 标题解析：未保存 / 重名
        unsaved = {"title": "未命名", "path": "", "dirty": False}
        state["open"] = [unsaved]
        expect_error(lambda: ops_document.doc_delete({"doc": "未命名", "confirm": True}), "DOC_UNSAVED")

        dup_a = {"title": "dup.SLDPRT", "path": os.path.join(sandbox, "a", "dup.SLDPRT"), "dirty": False}
        dup_b = {"title": "dup.SLDPRT", "path": os.path.join(sandbox, "b", "dup.SLDPRT"), "dirty": False}
        state["open"] = [dup_a, dup_b]
        expect_error(lambda: ops_document.doc_delete({"doc": "dup.SLDPRT", "confirm": True}),
                     "DOC_AMBIGUOUS")
        expect_error(lambda: ops_document.doc_delete({"doc": "not_open.SLDPRT", "confirm": True}),
                     "DOC_NOT_OPEN")

        # 空目标参数
        expect_error(lambda: ops_document.doc_delete({"confirm": True}), "BAD_REQUEST")
    finally:
        for n, fn in originals.items():
            setattr(sw_com, n, fn)
        ops_document._file_locked = orig_locked


def main():
    sandbox = tempfile.mkdtemp(prefix="sw_forge_p10_")
    try:
        test_delivery_gate(sandbox)
        os.makedirs(os.path.join(sandbox, "bodies"), exist_ok=True)
        test_feat_delete_bodies()
        test_doc_delete(sandbox)
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)
    print("PASS: P10 交付门控状态机/回执 + feat_delete 删实体 + doc_delete 永久删文档（离线回归）")


if __name__ == "__main__":
    main()