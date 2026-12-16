# -*- coding: utf-8 -*-
"""
开发期草稿文档工具：写探针 / 调试脚本时建测试件的口子。

   dev_new    建**当场命名并落盘**的测试件：work\\tests\\测试_<方向>_<NN>.SLDPRT
   dev_list   现状：测试件有哪些、草稿账本里还挂着什么、有没有没名字的空壳
   dev_close  关掉指定测试件（delete=true 连文件一起删，只删测试目录）；
              all=true 才清空草稿账本里的全部

为什么要有这一格 op：
  以前探针直接 sw_com.new_document() 建「零件N」，跑完不关，SW 里堆了 16 个空壳。
  现在两道闸：名字必须有（dev_new 不给 name 直接报错），落盘目录固定（tests/），
  于是文档列表里每个件都有身份，关的时候点名就准。
  草稿账本那套（%TEMP%\\sw-forge-scratch\\open.json）仍然保留，给直连 COM 的探针用。
"""

import os

import ops_doc
import sw_com
from sw_forge_runtime import _sw, _own_add, _doc_census, log

OPS = {}


def op(func):
    """注册装饰器（与 ops_doc 同款：函数名原样做 op 名）。"""
    OPS[func.__name__] = func
    return func


def _ledger_view(sw):
    items = sw_com._scratch_reconcile(sw)
    live = sw_com._scratch_live(sw)
    out = []
    for it in items:
        title = it.get("title", "")
        doc = live.get(title)
        row = {"title": title, "pid": it.get("pid")}
        if doc is not None:
            try:
                row["dirty"] = bool(sw_com.is_dirty(doc))
            except Exception:  # noqa: BLE001
                pass
        out.append(row)
    return out


@op
def dev_new(args):
    """开发/调试用：建一个**当场命名并落盘**的测试件。

    2026-12-16 起不再产「零件N」这种没名字的草稿。测试件一律：
      work\\tests\\测试_<方向>_<NN>.SLDPRT
    名字必须给（name="方向"），编号自动往下排，也可 index 指定（补测/复现）。
    好处：文档列表里一眼认出是谁；关的时候点名就准，不会误伤别人的件。
    """
    ops_doc._check_args(args, {"name", "title", "index", "type", "template",
                               "dir", "launch"}, "dev_new")
    sw = _sw(args)
    direction = ops_doc._doc_name(args)
    if not direction:
        raise sw_com.SwError(
            'BAD_REQUEST：dev_new 必须带名字 name="测试方向"（如 name:"圆周阵列"），'
            "会建成 测试_圆周阵列_03.SLDPRT")
    folder = ops_doc._tests_dir(args)
    stem = ops_doc._test_stem(folder, direction, args.get("index"))
    kind = str(args.get("type") or "part").strip().lower()
    res = sw_com.new_document(sw, kind=kind, template=str(args.get("template") or ""))
    out = ops_doc._attach_name(sw, res, stem, folder, kind=kind)
    out["testDir"] = folder
    out["note"] = "测试件已命名落盘；收尾 dev_close {doc:<title>, delete:true} 连文件一起清"
    return out


@op
def dev_list(args):
    """开发/调试用：列出测试件与还挂着的草稿。"""
    sw = _sw(args)
    rows = _ledger_view(sw)
    try:
        census = _doc_census(sw)
        docs = census.get("documents", [])
    except Exception:  # noqa: BLE001
        docs = []
    untitled = [d.get("title") for d in docs if not d.get("path")]
    folder = ops_doc._tests_dir(args).lower()
    tests = [{"title": d.get("title"), "path": d.get("path"), "dirty": d.get("dirty")}
             for d in docs if str(d.get("path") or "").lower().startswith(folder)]
    return {
        "ok": True,
        "scratch": rows,
        "scratchCount": len(rows),
        "scratchLimit": sw_com._scratch_limit(),
        "tests": tests,
        "testCount": len(tests),
        "testDir": ops_doc._tests_dir(args),
        "untitledOpen": untitled,
    }


@op
def dev_close(args):
    """开发/调试用：关掉测试件/草稿。

    给 doc 关指定那个；all=true 才清空草稿账本里的全部（没点名不再默认全关）。
    delete=true 连落盘文件一起删——只删测试目录里的，别处一律不碰。
    """
    ops_doc._check_args(args, {"doc", "title", "all", "delete", "launch"}, "dev_close")
    sw = _sw(args)
    title = str(args.get("doc") or args.get("title") or "").strip()
    close_all = bool(args.get("all", False)) or not title
    want_delete = bool(args.get("delete", False))
    folder = ops_doc._tests_dir(args)

    if close_all:
        res = sw_com.sweep_scratch_docs(sw)
        return {"ok": True, "closed": res.get("closed", []), "failed": res.get("failed", [])}

    items = sw_com._scratch_reconcile(sw)
    live = sw_com._scratch_live(sw)
    doc = live.get(title)
    if doc is None and not any(it.get("title") == title for it in items):
        # 命名测试件不在草稿账本里（已落盘就不算草稿）：按标题/路径找现场文档
        low = title.lower()
        for cand in sw_com.open_documents(sw):
            cand_title = sw_com.doc_title(cand)
            cand_path = sw_com.doc_path(cand) or ""
            if low in (cand_title.lower(), cand_path.lower()) or \
                    os.path.basename(cand_path).lower() == low:
                doc = cand
                title = cand_title
                break
        if doc is None:
            return {"ok": True, "closed": [], "failed": [],
                    "note": "%s 既不在草稿账本里也没开着" % title}
    if doc is None:
        return {"ok": True, "closed": [], "failed": [], "note": "%s 已不在打开列表里" % title}

    path = ""
    try:
        path = sw_com.doc_path(doc) or ""
    except Exception:  # noqa: BLE001
        path = ""
    in_tests = bool(path) and path.lower().startswith(folder.lower())
    if want_delete and path and not in_tests:
        raise sw_com.SwError(
            "NOT_TEST：%s 不在测试目录（%s）里，dev_close 不删它" % (path, folder))

    res = sw_com.close_document(sw, doc, discard=True)
    closed = [title] if res.get("closed") else []
    failed = [] if res.get("closed") else [{"title": title, "error": res.get("error") or "未关闭"}]
    deleted = ""
    if closed and want_delete and in_tests and os.path.isfile(path):
        try:
            os.remove(path)
            deleted = path
        except OSError as exc:  # noqa: PERF203
            failed.append({"title": title, "error": "关了但删文件失败：%s" % exc})
    return {"ok": True, "closed": closed, "failed": failed, "deleted": deleted}