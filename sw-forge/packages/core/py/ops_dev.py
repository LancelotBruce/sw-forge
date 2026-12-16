# -*- coding: utf-8 -*-
"""
开发期草稿文档工具：给写探针 / 调试脚本时建临时测试件的口子。

   dev_new    建一个草稿零件并登记进草稿账本（本进程最多同时 SW_FORGE_SCRATCH_LIMIT 个，默认 2）
   dev_list   账本现状：哪些草稿还开着、谁建的、什么类型
   dev_close  关掉指定草稿；all=true 或省略 doc 时清空账本里的全部草稿（丢改动）

为什么要有这一格 op：
  以前探针直接 sw_com.new_document() 建「零件N」，跑完不关，SW 里堆了 16 个空壳。
  守卫已经沉在 sw_com（scratch_part / new_scratch_part / sweep_scratch_docs），
  这里把它挂到桥上，让脚本 / 模型侧都能走同一份账本（%TEMP%\\sw-forge-scratch\\open.json），
  并且带自愈：连上时先把账本里已经不在现场的条目划掉（进程被硬杀也能收尾）。
"""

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
    """开发/调试用：建一个草稿零件（不进正式文档预算，受草稿上限约束）。"""
    sw = _sw(args)
    kind = str(args.get("type") or "part").strip().lower()
    doc = sw_com.new_scratch_part(sw, kind=kind, template=str(args.get("template") or ""))
    title = sw_com.doc_title(doc)
    try:
        _own_add(doc, "dev_new")
    except Exception:  # noqa: BLE001
        pass
    return {
        "ok": True,
        "kind": kind,
        "title": title,
        "untitled": True,
        "scratchOpen": len(sw_com._scratch_load()),
        "scratchLimit": sw_com._scratch_limit(),
        "note": "草稿文档用完了记得 dev_close（或 dev_close {all:true}）关掉",
    }


@op
def dev_list(args):
    """开发/调试用：列出草稿账本里还开着的文档。"""
    sw = _sw(args)
    rows = _ledger_view(sw)
    try:
        census = _doc_census(sw)
        docs = census.get("documents", [])
    except Exception:  # noqa: BLE001
        docs = []
    untitled = [d.get("title") for d in docs if not d.get("path")]
    return {
        "ok": True,
        "scratch": rows,
        "scratchCount": len(rows),
        "scratchLimit": sw_com._scratch_limit(),
        "untitledOpen": untitled,
    }


@op
def dev_close(args):
    """开发/调试用：关掉草稿（丢改动）。给 doc 关指定那个，all=true 或省略则清空全部草稿。"""
    sw = _sw(args)
    title = str(args.get("doc") or args.get("title") or "").strip()
    close_all = bool(args.get("all", False)) or not title

    if close_all:
        res = sw_com.sweep_scratch_docs(sw)
        return {"ok": True, "closed": res.get("closed", []), "failed": res.get("failed", [])}

    items = sw_com._scratch_reconcile(sw)
    if not any(it.get("title") == title for it in items):
        raise sw_com.SwError("NOT_SCRATCH：%s 不在草稿账本里（不是 dev_new / scratch_part 建的，不关）" % title)
    live = sw_com._scratch_live(sw)
    doc = live.get(title)
    if doc is None:
        return {"ok": True, "closed": [], "failed": [], "note": "%s 已不在打开列表里" % title}
    res = sw_com.close_scratch_part(sw, doc)
    closed = [title] if res.get("closed") else []
    failed = [] if res.get("closed") else [{"title": title, "error": res.get("error") or "未关闭"}]
    return {"ok": True, "closed": closed, "failed": failed}