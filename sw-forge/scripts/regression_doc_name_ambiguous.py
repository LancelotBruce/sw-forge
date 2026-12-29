"""离线回归：同名不同扩展名的已打开文档不能被 DOC_AMBIGUOUS 误伤。

覆盖：
1. 同名的 .SLDPRT 与 .SLDDRW 同时打开时，传 `油泵盖_v3.SLDDRW` 只匹配工程图；
2. 传 `油泵盖_v3.SLDPRT` 只匹配零件；
3. 传无扩展名裸名 `油泵盖_v3` 仍应报 DOC_AMBIGUOUS；
4. 两个目录下同名同扩展名的工程图仍应报 DOC_AMBIGUOUS；
5. 工程图标题 `油泵盖_v3 - 图纸1` 只匹配带图纸标题的工程图。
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


def expect_error(fn, code):
    try:
        fn()
    except SwError as exc:
        expect(code in str(exc), f"期望 {code}，实际：{exc}")
        return
    raise AssertionError(f"期望抛 {code}，但没有报错")


def main():
    saved = {
        "open_documents": doc_guard.sw_com.open_documents,
        "doc_path": doc_guard.sw_com.doc_path,
        "doc_title": doc_guard.sw_com.doc_title,
    }
    try:
        docs = [
            ("part", r"E:\out\油泵盖_v3.SLDPRT", "油泵盖_v3.SLDPRT"),
            ("drawing", r"E:\out\油泵盖_v3.SLDDRW", "油泵盖_v3 - 图纸1"),
        ]
        doc_map = {key: (path, title) for key, path, title in docs}

        doc_guard.sw_com.open_documents = lambda sw: [d[0] for d in docs]
        doc_guard.sw_com.doc_path = lambda doc: doc_map[doc][0]
        doc_guard.sw_com.doc_title = lambda doc: doc_map[doc][1]

        # 1/2：带扩展名应精确命中各自文档，不能被同 stem 的另一个文档拖成歧义
        doc_guard._reject_ambiguous(object(), "油泵盖_v3.SLDDRW")
        doc_guard._reject_ambiguous(object(), "油泵盖_v3.SLDPRT")
        doc_guard._reject_ambiguous(object(), r"E:\out\油泵盖_v3.SLDDRW")

        # 3：裸名不猜，保持原有的歧义保护
        expect_error(lambda: doc_guard._reject_ambiguous(object(), "油泵盖_v3"), "DOC_AMBIGUOUS")

        # 4：同名同扩展名在不同目录，仍然必须报歧义
        dup_docs = [
            ("dup_a", r"E:\a\dup.SLDDRW", "dup - 图纸1"),
            ("dup_b", r"E:\b\dup.SLDDRW", "dup - 图纸1"),
        ]
        dup_map = {key: (path, title) for key, path, title in dup_docs}
        doc_guard.sw_com.open_documents = lambda sw: [d[0] for d in dup_docs]
        doc_guard.sw_com.doc_path = lambda doc: dup_map[doc][0]
        doc_guard.sw_com.doc_title = lambda doc: dup_map[doc][1]
        expect_error(lambda: doc_guard._reject_ambiguous(object(), "dup.SLDDRW"), "DOC_AMBIGUOUS")

        # 5：图纸标题只匹配带「 - 图纸N」的工程图；同 stem 的零件不被算进来
        doc_guard.sw_com.open_documents = lambda sw: [d[0] for d in docs]
        doc_guard.sw_com.doc_path = lambda doc: doc_map[doc][0]
        doc_guard.sw_com.doc_title = lambda doc: doc_map[doc][1]
        doc_guard._reject_ambiguous(object(), "油泵盖_v3 - 图纸1")
        doc_guard._reject_ambiguous(object(), "油泵盖_v3.slddrw")
    finally:
        doc_guard.sw_com.open_documents = saved["open_documents"]
        doc_guard.sw_com.doc_path = saved["doc_path"]
        doc_guard.sw_com.doc_title = saved["doc_title"]

    print("PASS regression_doc_name_ambiguous (扩展名精确匹配 + 裸名/重名歧义保护)")


if __name__ == "__main__":
    main()