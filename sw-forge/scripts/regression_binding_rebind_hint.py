"""离线回归：SW_INSTANCE_MISMATCH 明确提示外部 sw_com 修改与 rebind_doc:true。

覆盖：
1. 外部进程（如 sw_com.rollback）改了 update_stamp 后，未带 rebind_doc 被拒，错误提示含
   “外部独立进程 / sw_com.rollback / update_stamp / 确认目标无误后加 rebind_doc:true”；
2. 同目标加 rebind_doc:true 重发可通过并刷新绑定；
3. split_args 正确剥离控制字段，不把 rebind_doc 传给业务 op。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "core" / "py"))

import doc_guard  # noqa: E402
from sw_core import SwError  # noqa: E402


def expect(cond, msg=""):
    if not cond:
        raise AssertionError(msg or "expect failed")


def main():
    os.environ.pop("SW_FORGE_DOC_GUARD", None)
    os.environ.pop("SW_FORGE_READ_ONLY", None)
    fake_sw = object()
    fake_doc = object()
    identity = {"processId": 4321, "configuration": "默认", "updateStamp": 22}
    bind_calls = []

    saved = {
        "_reject_ambiguous": doc_guard._reject_ambiguous,
        "focus_doc": doc_guard.sw_com.focus_doc,
        "doc_title": doc_guard.sw_com.doc_title,
        "doc_path": doc_guard.sw_com.doc_path,
        "_capture_identity": doc_guard._capture_identity,
        "_identity_state": doc_guard._identity_state,
        "_bind_set": doc_guard._bind_set,
        "identity": dict(identity),
    }
    try:
        doc_guard._reject_ambiguous = lambda sw, name: None
        doc_guard.sw_com.focus_doc = lambda sw, name: fake_doc
        doc_guard.sw_com.doc_title = lambda doc: "BindTest.Part"
        doc_guard.sw_com.doc_path = lambda doc: ""
        doc_guard._capture_identity = lambda sw, doc: identity
        # 模拟独立进程 sw_com.rollback 把 update_stamp 从 20 改到 22
        doc_guard._identity_state = lambda path, title, ident: (
            False, [("updateStamp", 20, 22)])

        def fake_bind_set(path, title, ident):
            bind_calls.append((path, title, dict(ident)))

        doc_guard._bind_set = fake_bind_set

        err = None
        try:
            doc_guard.check(fake_sw, "build", {"doc": "BindTest.Part"}, rebind=False)
        except SwError as exc:
            err = exc
        expect(err is not None, "身份失配必须被拒")
        text = str(err)
        expect(text.startswith("SW_INSTANCE_MISMATCH"), text)
        expect("外部独立进程" in text and "sw_com.rollback" in text, text)
        expect("update_stamp" in text and "绑定=20" in text and "当前=22" in text, text)
        expect("确认目标无误后加 rebind_doc:true" in text, text)
        expect(bind_calls == [], "未确认前不应刷新绑定")

        ret = doc_guard.check(fake_sw, "build", {"doc": "BindTest.Part"}, rebind=True)
        expect(ret == "", "rebind_doc:true 重发应通过")
        expect(len(bind_calls) == 1 and bind_calls[0][0] == ""
               and bind_calls[0][2]["updateStamp"] == 22, bind_calls)

        # 重启场景：PID 11188→8492，提示应明确“进程 PID 已变化/重启后重开目标”并给 rebind_doc:true
        doc_guard._identity_state = lambda path, title, ident: (
            False, [("processId", 11188, 8492)])
        err2 = None
        try:
            doc_guard.check(fake_sw, "save", {"doc": "BindTest.Part"}, rebind=False)
        except SwError as exc:
            err2 = exc
        expect(err2 is not None, "PID 变化必须被拒")
        t2 = str(err2)
        expect("PID" in t2 and "重启" in t2 and "rebind_doc:true" in t2, t2)
        expect("外部独立进程" not in t2, "PID 变化不应误导成外部进程改档：" + t2)

        clean, rebind = doc_guard.split_args({"doc": "BindTest.Part", "rebind_doc": True})
        expect(rebind is True and "rebind_doc" not in clean and clean["doc"] == "BindTest.Part",
               (clean, rebind))
        clean2, rebind2 = doc_guard.split_args({"doc": "BindTest.Part"})
        expect(rebind2 is False and clean2 == {"doc": "BindTest.Part"}, (clean2, rebind2))
    finally:
        doc_guard._reject_ambiguous = saved["_reject_ambiguous"]
        doc_guard.sw_com.focus_doc = saved["focus_doc"]
        doc_guard.sw_com.doc_title = saved["doc_title"]
        doc_guard.sw_com.doc_path = saved["doc_path"]
        doc_guard._capture_identity = saved["_capture_identity"]
        doc_guard._identity_state = saved["_identity_state"]
        doc_guard._bind_set = saved["_bind_set"]

    print("PASS regression_binding_rebind_hint (mismatch hint + rebind_doc + split_args)")


if __name__ == "__main__":
    main()