# -*- coding: utf-8 -*-
"""core 文档类 op 的共享辅助：路径/命名/参数校验/保存前关闭/交付回执。

这些函数不带 @op，只供 ops_document / ops_props / ops_view / ops_sketch_datum
以及 ops_dev 复用；每个 ops_*.py 通过 make_op_registry() 各自维护独立的 OPS 表。
"""

import hashlib
import io
import os
import time

import paths
import sw_com
from sw_forge_runtime import _abs_path, _extension_save_as


def make_op_registry():
    """给单个 ops_*.py 建独立的 OPS 表与 @op 装饰器。"""
    ops = {}

    def op(func):
        ops[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
        return func

    return ops, op


# ---------------------------------------------------------------- 交付回执（K4）
# 导出/保存只回一个路径的时候，调用方没法证明"我手上这份文件就是这次写出来的
# 那一份"——12-16 实测 save 有 404 s 长尾 + 一次 SAVE_FAILED，事后只能靠体积
# 猜。这里补 sha256 + size，交付可同源核验。
#
# 为什么带阈值：STL/装配体可能几百 MB，逐次全量哈希会把一次 0.7 s 的保存拖成
# 好几秒。超过 SHA256_MAX_MB 就跳过并显式标记 sha256_skipped（宁可不给，也不
# 让"回执"变成性能事故）；调用方要哈希可以带 hash=true 强制算。
SHA256_MAX_MB = 512

def _file_locked(path):
    """目标文件被别的进程独占时为 True。

    为什么要有（R6）：另存/导出到"曾经被 SW 打开过"的旧文件名时，句柄不会立刻
    释放，SaveAs 只回「错误 None / 警告 None」，调用方要等到 404 s 长尾之后才看到
    SAVE_FAILED。这里提前用写方式试开一次，把 6 分钟的空等变成 1 ms 的 FAILED。

    注意用 io.open 不是 open：本模块自己有一个 `def open(args)`（打开文档那个 op），
    模块级定义把内置 open 遮住了——这里踩过一次 TypeError（2026-12-20）。
    """
    if not os.path.exists(path):
        return False
    try:
        with io.open(path, "r+b"):
            return False
    except OSError:
        return True

def _want_hash(args):
    """args.hash：None=按大小自动决定；true/false=强制算/不算。"""
    v = args.get("hash")
    if v is None:
        return None
    return bool(v)

def _receipt(path, want_hash=None):
    """文件回执：{path, size, sha256, local_copy}。拿不到就少给字段，绝不抛错。"""
    out = {"local_copy": path}
    try:
        st = os.stat(path)
        out["size"] = st.st_size
        out["mtime"] = int(st.st_mtime)
    except OSError:
        return out
    if want_hash is None:
        want_hash = st.st_size <= SHA256_MAX_MB * 1024 * 1024
    if not want_hash:
        out["sha256"] = None
        out["sha256_skipped"] = True
        return out
    try:
        h = hashlib.sha256()
        with io.open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        out["sha256"] = h.hexdigest()
    except OSError as exc:
        out["sha256"] = None
        out["sha256_error"] = "%s: %s" % (type(exc).__name__, exc)
    return out

def _solid_count(doc):
    """实体数。拿不到时返回 -1，调用方按"不是空壳"处理。"""
    for call in (lambda: doc.GetBodies2(0, False),
                 lambda: doc.Extension.GetBodies2(0, False)):
        try:
            r = call()
            return 0 if r is None else len(list(r))
        except Exception:  # noqa: BLE001
            continue
    return -1

def _out_dir(args):
    """自动落盘的目录：参数 outDir > 环境变量 SW_FORGE_OUT_DIR > 配置 > $SW_FORGE_WORK/out。"""
    raw = str(sw_com.arg(args, "outDir") or "").strip()
    if not raw:
        raw = paths.out_dir()
    return _abs_path(raw)

def _tests_dir(args):
    """测试件目录：参数 dir > 环境变量 SW_FORGE_TEST_DIR > 配置 > $SW_FORGE_WORK/tests。"""
    raw = str(sw_com.arg(args, "dir") or "").strip()
    if not raw:
        raw = paths.tests_dir()
    return _abs_path(raw)

def _check_args(args, allowed, op_name):
    """参数白名单：不认识的名字一律报错，绝不"听不懂就当没传"。

    2026-12-16 实撞：`close {title:"零件6"}` 里正名是 doc，title 被静默忽略，
    于是"没指定文档"→关掉全部；再叠 save:false 就成了丢改动全关。参数名写错
    应该立刻报错，而不是变成另一个更危险的默认动作。
    """
    unknown = sorted(k for k in (args or {}) if k not in allowed)
    if unknown:
        raise sw_com.SwError(
            "BAD_REQUEST：%s 不认识参数 %s（可用：%s）"
            % (op_name, "、".join(unknown), "、".join(sorted(allowed)))
        )

def _doc_name(args):
    """取这次要用的文档名：name，兼容旧写法 title。"""
    raw = str(sw_com.arg(args, "name") or sw_com.arg(args, "title") or "").strip()
    return _safe_stem(raw) if raw else ""

def _doc_ext(kind):
    return {"assembly": ".SLDASM", "drawing": ".SLDDRW"}.get(str(kind or "part"), ".SLDPRT")

def _doc_target_path(name, folder, kind="part"):
    return os.path.join(folder, str(name) + _doc_ext(kind))

def _backup_target_path(target, backup_path=None):
    """overwrite=true 时旧文件的备份落点：显式 backupPath 优先，否则同目录 .bak-时间戳。"""
    if backup_path:
        p = _abs_path(str(backup_path).strip())
        if os.path.isdir(p) or not os.path.splitext(p)[1]:
            p = os.path.join(p, os.path.basename(target))
        return p
    stem, ext = os.path.splitext(target)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    cand = "%s.bak-%s%s" % (stem, stamp, ext)
    n = 1
    while os.path.exists(cand):
        cand = "%s.bak-%s-%d%s" % (stem, stamp, n, ext)
        n += 1
    return cand

def _attach_name(sw, res, name, folder, kind="part"):
    """把刚建好的文档当场落盘成 folder\\name+后缀，回包补上 path/title/named。

    存不上就把这个没名字的壳关掉（丢改动），不留在 SW 里当垃圾。
    """
    doc = sw_com.active_doc(sw)
    if doc is None:
        raise sw_com.SwError("NO_DOC：新建之后拿不到活动文档，没法命名落盘")
    target = _doc_target_path(name, folder, kind)
    if os.path.exists(target):
        # 预检之后被并发/外部占位：把刚建的空壳关掉，别留在文档列表里
        closed_shell = False
        try:
            sw_com.close_document(sw, doc, discard=True)
            closed_shell = True
        except Exception:  # noqa: BLE001
            pass
        err = sw_com.SwError(
            "FILE_EXISTS：%s 已存在，命名要唯一（版本件加 _v2，测试件换编号）；已关闭刚建的空壳=%s"
            % (target, closed_shell))
        err.data = {
            "code": "FILE_EXISTS",
            "precheck": "FILE_EXISTS",
            "target": target,
            "closedNewShell": closed_shell,
            "hint": "出现时机在上次路径检查之后，原文件未被覆盖；关闭空壳后请重新 new 并换名或先备份。",
        }
        raise err
    os.makedirs(folder, exist_ok=True)
    result = sw_com.save_as(doc, target)
    if not result.get("ok"):
        try:
            sw_com.close_document(sw, doc, discard=True)
        except Exception:  # noqa: BLE001
            pass
        raise sw_com.SwError(
            "SAVE_FAILED：新建的 %r 存不到 %s（%s / 错误 %s）"
            % (name, target, result.get("error"), result.get("errors")))
    out = dict(res or {})
    out.update({
        "name": str(name),
        "title": sw_com.doc_title(doc),
        "path": target,
        "untitled": False,
        "named": True,
        "bytes": result.get("bytes"),
    })
    return out

def _test_stem(folder, direction, index=None):
    """测试件命名：`测试_<方向>_<NN>`，编号不传就取目录里下一个空位。"""
    direction = _safe_stem(direction)
    prefix = "测试_%s_" % direction
    if index not in (None, ""):
        try:
            return "%s%02d" % (prefix, int(index))
        except (TypeError, ValueError):
            raise sw_com.SwError("BAD_REQUEST：index 要给整数，收到 %r" % (index,))
    nxt = 1
    if os.path.isdir(folder):
        for fn in os.listdir(folder):
            if fn.startswith(prefix) and fn.lower().endswith(".sldprt"):
                tail = fn[len(prefix):-len(".sldprt")]
                if tail.isdigit():
                    nxt = max(nxt, int(tail) + 1)
    return "%s%02d" % (prefix, nxt)

def _save_before_close(sw, doc, args):
    """关闭前的保存。返回 {saved, savedPath, error}。

    两种情形分开处理，因为 SW 的保存入口不一样：
      已命名  → IModelDoc2.Save2(0) 原地存（静默，实测 297 ms，不弹框）
      未命名  → 没有路径可写，必须走 Extension.SaveAs 指定目标

    未命名文档的目标解析顺序：saveAs 参数 > outDir/标题.SLDPRT。
    文件名会做一遍清洗（Windows 非法字符 → 下划线），并避开已存在的路径
    （加 -1、-2 后缀），绝不静默覆盖别人的文件。
    """
    out = {"saved": False, "savedPath": "", "error": ""}
    path = ""
    try:
        path = sw_com.doc_path(doc)
    except Exception:  # noqa: BLE001
        path = ""
    try:
        dirty = sw_com.is_dirty(doc)
    except Exception:  # noqa: BLE001
        dirty = True

    if not dirty and path:
        # 已经落盘且没有改动，没什么可存的
        out["saved"] = True
        out["savedPath"] = path
        return out

    if path:
        result = sw_com.save_in_place(doc)
        if not result["ok"]:
            out["error"] = result["error"] or "Save2 失败"
            return out
        out["saved"] = True
        out["savedPath"] = path
        return out

    # 未命名：必须给个路径
    target = str(sw_com.arg(args, "saveAs") or "").strip()
    if not target:
        try:
            title = sw_com.doc_title(doc) or "未命名"
        except Exception:  # noqa: BLE001
            title = "未命名"
        safe = _safe_stem(title)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = _out_dir(args)
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, "%s-%s.SLDPRT" % (safe, stamp))
    else:
        target = _abs_path(target)
        if not target.lower().endswith((".sldprt", ".sldasm", ".slddrw")):
            target = target + ".SLDPRT"
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)

    if os.path.exists(target):
        out["error"] = "FILE_EXISTS：%s 已存在，未覆盖" % target
        return out

    result = _extension_save_as(doc, target)
    if not result["ok"]:
        out["error"] = "另存失败 %s（错误 %s / 警告 %s）" % (
            target, result.get("errors"), result.get("warnings"))
        return out
    # 回读：SaveAs 成功但脏标记没清的情况要当失败
    try:
        if sw_com.is_dirty(doc):
            out["error"] = "另存报成功但文档仍有未保存改动"
            return out
    except Exception:  # noqa: BLE001
        pass
    out["saved"] = True
    out["savedPath"] = target
    return out

def _safe_stem(title: str) -> str:
    """把文档标题洗成合法文件名（Windows 保留字符换成下划线）。"""
    bad = '<>:"/\\|?*'
    cleaned = "".join("_" if c in bad else c for c in str(title)).strip(" .")
    return cleaned or "未命名"
