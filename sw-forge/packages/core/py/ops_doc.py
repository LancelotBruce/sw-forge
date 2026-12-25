# -*- coding: utf-8 -*-
"""
文档与 IO：核心包的十个 op。

  status   看 SW 在不在、当前文档是谁、一共开着几个（含内存）
  new      新建零件 / 装配 / 工程图
  open     打开已有文件
  close    先保存再关闭，回收内存（唯一会减文档数的 op）
  census   只读清点：文档数、空壳、未保存、按类型分布（守卫的现状面板）
  build    草图 + 拉伸 + 切除（一次调用多步）
  inspect  质量属性、包围盒、特征树
  save     保存（已命名文档原地存；给路径就另存）
  export   导出 STL / STEP / PDF
  view     看图：四个标准视角 + 体积/包围盒，拼成一张 PNG/JPG 看板（BMP 视觉模型不收）

底层几何调用来自 sw_com.py——那是 dsh-sw-drawing 里已经跑通、踩平过坑的一层，
原样拿过来用，不重写。

约定：本文件只是"操作表"的一格。forge_server.py 扫到 ops_*.py 会自动合并 OPS，
所以新增一个包只需要往自己的 py/ 里丢一个 ops_<域>.py，不用改主循环。
"""

import hashlib
import io
import os
import platform
import time

import capabilities
import paths
import sw_com
import shot
from sw_forge_runtime import (
    _sw, _target_doc, _need, _abs_path, _extension_save_as, _doc_census, log,
    OWNED, _own_add, _own_refresh, _own_mine,
)
import sw_forge_runtime

OPS = {}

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



def op(cls=None):
    """注册装饰器。写 OPS["x"] = f 也行，这个只是顺手。"""
    def wrap(func):
        OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
        return func
    if callable(cls):
        return wrap(cls)
    return wrap


@op
def status(args):
    """链路 + SolidWorks 状态 + 文档面板。

    0.3.0 起这里直接报文档数和明细：分析稿指出的核心问题是"agent 不知道
    现在堆了几个文档"，而 census 要人主动去调。status 是每次开工第一个调的
    工具，把账挂在这儿才有可能被看见。
    """
    st = sw_com.get_status()
    data = {
        "bridge": "ok",
        "python": platform.python_version(),
        "sw": "运行中" if st.running else "未连接",
    }
    if st.document:
        data["document"] = st.document
    if st.extra:
        data["instance"] = st.extra
    if st.error:
        data["notes"] = st.error

    # SW 在跑就把文档账一起报上来；连不上时这一节不该让 status 整个失败
    if st.running:
        try:
            sw = sw_com.connect()
            # S5/G3：给 doctor --live / 健康诊断用的主机版本门禁快照；只读
            try:
                data["hostVersion"] = capabilities.evaluate(capabilities._read_revision(sw))
            except Exception as exc:  # noqa: BLE001
                data["hostVersionError"] = "%s: %s" % (type(exc).__name__, exc)
            census = _doc_census(sw)
            data["documents"] = census["documents"]
            data["docCount"] = census["total"]
            data["mine"] = census["mine"]
            data["memoryMb"] = census["memoryMb"]
        except Exception as exc:  # noqa: BLE001
            data["censusError"] = "%s: %s" % (type(exc).__name__, exc)
    return data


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


_NEW_ARGS = {"type", "template", "force", "name", "title", "dir", "launch"}


@op
def new(args):
    """新建文档。给了 name 就当场命名落盘，不留"零件N"这种没名字的壳。

    2026-12-16 起：**建件即命名**。文档列表里全是「零件N」时，关错一次就
    找不回来（当天一次 close 误关三个文档，就是这么撞上的）。
      new {name:"滚花螺母_v5"}                  → 存到 out 目录
      new {name:"滚花螺母_v5", dir:"D:\\x"}      → 存到指定目录
    """
    _check_args(args, _NEW_ARGS, "new")
    sw = _sw(args)
    kind = str(args.get("type") or "part").strip().lower()
    name = _doc_name(args)

    if name:
        res = sw_com.new_document(sw, kind=kind, template=str(args.get("template") or ""))
        return _attach_name(sw, res, name, _out_dir(args), kind=kind)

    # 护栏：agent 循环里反复调 new 会在 SW 里堆出一排"零件N"空壳，关都关不完。
    # 当前文档若正是同类型、未保存、无实体的空壳，直接复用；要强制新建传 force=true。
    if not bool(args.get("force", False)):
        want = {"part": sw_com.SW_DOC_PART,
                "assembly": sw_com.SW_DOC_ASSEMBLY,
                "drawing": sw_com.SW_DOC_DRAWING}.get(kind)
        cur = getattr(sw, "ActiveDoc", None)
        if (want is not None and cur is not None
                and not sw_com.doc_path(cur)
                and sw_com._doc_type(cur) == want
                and _solid_count(cur) == 0):
            sw_com._clear_selection(cur)
            return {
                "ok": True,
                "reused": True,
                "kind": kind,
                "title": sw_com.doc_title(cur),
                "path": "",
                "type": sw_com.DOC_TYPE_NAMES.get(want, "未知"),
                "untitled": True,
                "note": "复用当前空白文档；要强制再建一个传 force=true",
            }

    return sw_com.new_document(sw, kind=kind, template=str(args.get("template") or ""))


@op
def open(args):
    path = _abs_path(_need(args, "path"))
    if not os.path.isfile(path):
        raise sw_com.SwError("FILE_NOT_FOUND：文件不存在 %s" % path)

    ext = os.path.splitext(path)[1].lower()
    doc_type = {".sldprt": sw_com.SW_DOC_PART,
                ".sldasm": sw_com.SW_DOC_ASSEMBLY,
                ".slddrw": sw_com.SW_DOC_DRAWING}.get(ext)
    if doc_type is None:
        raise sw_com.SwError("BAD_REQUEST：只支持 .sldprt / .sldasm / .slddrw，收到 %s" % ext)

    sw = _sw(args)
    # 2026-12-13 改默认：原来是 readOnly=True，导致"另存完 → close → open"拿回
    # 只读文档，后续 build/save 全静默失败（三通管那次就撞上了）。改默认可写，
    # 真要只读请显式传 readOnly=true。
    readonly = bool(sw_com.arg(args, "readOnly", False))
    lightweight = bool(args.get("lightweight", False))
    # swOpenDocOptions_Silent=1, _ReadOnly=2, _LoadLightweight=32
    options = 1 | (2 if readonly else 0)
    if lightweight:
        options |= 32
    # OpenDoc6 的签名是 6 个参数：FileName, Type, Options, Configuration, Errors, Warnings。
    # 漏掉 Configuration 会让 pywin32 报 "非选择性的参数"(-2147352561)；Errors/Warnings
    # 在 gen_py 早期绑定下必须传普通 int 而不是 VARIANT（2026-12-13 修，同 focus_doc 根因）。
    doc, err_code, warn_code = sw_com.open_document_by_path(sw, path, doc_type, options)

    if doc is None:
        raise sw_com.SwError(
            "OPEN_FAILED：SW 打不开 %s（错误码 %s，警告码 %s）"
            % (path, err_code, warn_code)
        )

    # OpenDoc6 对已打开的文档只返回、不激活——活动文档留在原地，
    # 后续 build/export 会静默打到别的文档上（调用方"open 就是切过去"的直觉）。
    # 2026-12-09 修：原来这里 `ActivateDoc3(doc, 0)` 参数形状不对（要 String Name
    # + byref Errors），静默失败，等于从没激活过。改走 sw_com._activate_doc。
    activated = sw_com._activate_doc(doc)

    return {
        "ok": True,
        "op": "open",
        "path": path,
        "title": sw_com.doc_title(doc),
        "type": sw_com.DOC_TYPE_NAMES.get(doc_type, "未知"),
        "readOnly": readonly,
        "lightweight": lightweight,
        "activated": activated,
    }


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


def _attach_name(sw, res, name, folder, kind="part"):
    """把刚建好的文档当场落盘成 folder\\name+后缀，回包补上 path/title/named。

    存不上就把这个没名字的壳关掉（丢改动），不留在 SW 里当垃圾。
    """
    doc = sw_com.active_doc(sw)
    if doc is None:
        raise sw_com.SwError("NO_DOC：新建之后拿不到活动文档，没法命名落盘")
    target = os.path.join(folder, str(name) + _doc_ext(kind))
    if os.path.exists(target):
        raise sw_com.SwError(
            "FILE_EXISTS：%s 已存在，命名要唯一（版本件加 _v2，测试件换编号）" % target)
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


@op
def close(args):
    """先保存、再关闭。关掉文档把内存还回去——唯一会减文档数的 op。

    默认姿势（0.3.1 起）：**有未保存改动就先存盘，存成功才关**。
    人的建模习惯就是这样：改完→存→关。不存就关等于丢掉刚做的活。

    三步，任何一步失败就放弃关闭并报错（绝不"存不上也照关"）：
      1. dirty 判定（GetSaveFlag）
      2. 有路径 → Save2(0) 原地存；没路径（新建未命名）→ 需要路径另存
      3. 回读确认 GetSaveFlag 已转 False，再 CloseDoc

    参数：
      doc      关哪一个（标题或路径）。**要么点名，要么显式 all=true**，不接受
               "什么都不给就等于关全部"——那种默认动作太危险（见下）。
      all      true 才允许关掉归属簿里全部文档（已保存的也关）。
      untitled true 只关没落盘的（path 为空）——保守姿势。
      save     默认 true：有改动先保存。false 则不存直接关（等于丢弃改动）。
      saveAs   未命名文档的落盘路径。不传则自动存到 outDir。
      outDir   自动落盘目录，默认 $SW_FORGE_OUT_DIR 或 $SW_FORGE_WORK/out（可用环境变量/配置文件改）。
      force    关不是本桥建的文档时必须显式传 true。

    2026-12-16 硬化的两条（都是实撞出来的）：
      1. 参数名写错直接报错：`close {title:"零件6"}` 曾把 title 静默忽略，
         于是"没点名"→关掉全部 3 个文档（含不归它的活件）。
      2. 不点名且没 all=true → 报 NEED_TARGET 并列出当前文档，不再默默全关。
    """
    # 2026-12-24：title 是有意废弃的字段（曾被静默忽略，未点名时误关过全部文档），
    # 不做别名兼容；但要直接告诉调用方正确写法，避免 MCP/Agent 反复试错。
    if "title" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：close 用 doc 定位文档，不接受 title（历史上 title 被忽略并"
            "导致误关全部文档，已刻意拒绝）。请改传 doc=「文档标题或完整路径」。")
    if "delete" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：close 只关闭文档、不删除磁盘文件。清理测试件请用 "
            "dev_close {doc=「标题」, delete=true}（仅允许删测试目录内文件）；"
            "保留改动后关闭用 close {doc, save:true}，丢弃改动用 close {doc, save:false}。")
    _check_args(args, {"doc", "all", "untitled", "save", "saveAs", "outDir",
                       "force", "launch"}, "close")
    sw = _sw(args)
    _own_refresh(sw)

    before_mb = sw_com.sw_memory_mb()
    want_save = bool(args.get("save", True))
    targets = []

    if args.get("doc"):
        want = str(args["doc"]).strip().lower()
        for doc in sw_com.open_documents(sw):
            title = sw_com.doc_title(doc)
            path = sw_com.doc_path(doc)
            if want in (title.lower(), path.lower()) or os.path.basename(path).lower() == want:
                targets.append(doc)
        if not targets:
            raise sw_com.SwError("DOC_NOT_OPEN：没有打开名为 %r 的文档" % str(args["doc"]))
        # 显式点名才允许关不是本桥建的（仍然 require force，避免手滑）
        for doc in targets:
            if not _own_mine(sw, doc) and not bool(args.get("force", False)):
                raise sw_com.SwError(
                    "NOT_MINE：%r 不是本桥新建/打开的文档，不能自动关。"
                    "要关用户自己开的件，请让他手动关，或传 force=true 明确表示知道。"
                    % sw_com.doc_title(doc)
                )
    else:
        # 不点名就必须明说"关全部/只关未落盘"，否则报错并列出当前文档。
        only_untitled = bool(args.get("untitled", False))
        if not only_untitled and not bool(args.get("all", False)):
            opened = []
            for doc in sw_com.open_documents(sw):
                try:
                    opened.append(sw_com.doc_title(doc) or "(无标题)")
                except Exception:  # noqa: BLE001
                    continue
            raise sw_com.SwError(
                "NEED_TARGET：close 要指明关哪个——doc=<标题或路径>；"
                "真要关掉全部请显式 all=true。当前打开：%s"
                % ("、".join(opened) if opened else "（无）")
            )
        for doc in sw_com.open_documents(sw):
            if not _own_mine(sw, doc):
                continue
            if only_untitled and sw_com.doc_path(doc):
                continue
            targets.append(doc)

    if not targets:
        return {
            "ok": True,
            "closed": [],
            "skipped": 0,
            "note": "没有需要关的文档（本桥当前没有%s文档）"
                    % ("未命名的" if not args.get("all") else ""),
            "memoryMb": {"before": before_mb, "after": sw_com.sw_memory_mb()},
        }

    closed, failed = [], []
    for doc in targets:
        try:
            title_hint = sw_com.doc_title(doc)
        except Exception:  # noqa: BLE001
            title_hint = ""

        saved_info = {"saved": False, "savedPath": "", "error": ""}
        if want_save:
            saved_info = _save_before_close(sw, doc, args)
            if not saved_info["saved"]:
                # 存不上就不关：这是用户明确要的语义（保存了再关）。
                failed.append({
                    "title": title_hint,
                    "error": "没保存，所以没关：%s" % (saved_info["error"] or "未知原因"),
                })
                continue

        # 已经存过（脏标记为 False），关的时候不要再 SetSaveFlag 覆盖语义；
        # 只有显式 save=false 才走丢弃路径。
        discard = not want_save
        result = sw_com.close_document(sw, doc, discard=discard)
        if result["closed"]:
            # 用关闭那一刻现读的标题核对，不能用缓存的
            closed.append({
                "title": result["title"],
                "path": result["path"],
                "dirty": result["dirty"],
                "saved": saved_info["saved"],
                "savedPath": saved_info["savedPath"],
            })
            key = "untitled:" + result["title"]
            OWNED.pop(key, None)
            if result["path"]:
                OWNED.pop(os.path.normcase(os.path.abspath(result["path"])), None)
        else:
            failed.append({
                "title": title_hint,
                "error": result.get("error") or "未知原因",
            })

    # 核对：回读还开着的标题。SW 释放内存有 1~2 秒延迟，稍等再测。
    time.sleep(1.5)
    remaining = sw_com.open_titles(sw)
    # 关完立刻对账回写盘：`untitled:<标题>` 这种键留在账本里，下次 SW 复用同名
    # 新件就会被误认成"本桥建的"（标题键没路径兜底，会串）。
    try:
        _own_refresh(sw)
    except Exception:  # noqa: BLE001
        pass
    after_mb = sw_com.sw_memory_mb()
    freed = None
    if before_mb is not None and after_mb is not None:
        freed = before_mb - after_mb

    data = {
        "ok": not failed,
        "closed": closed,
        "failed": failed,
        "remaining": remaining,
        "memoryMb": {"before": before_mb, "after": after_mb, "freed": freed},
    }
    if failed:
        data["error"] = "有 %d 个文档没关掉（见 failed）" % len(failed)
    return data


@op
def census(args):
    """只读清点：文档预算守卫的现状面板。不出判定、不阻断。

    返回三个口径（total / blanks / unsaved）、空壳清单（标题加创建序号）、
    有实体未保存的清单、按类型分布，以及最近一次 op 的耗时——
    看 agent 是在空转还是在正常批量生产，比看错误码直观。
    """
    sw = _sw(args)
    data = _doc_census(sw)
    data["lastOp"] = {
        "op": sw_forge_runtime.LAST_OP["op"],
        "durationMs": sw_forge_runtime.LAST_OP["duration_ms"],
    }
    return data


@op
def build(args):
    sw = _sw(args)
    doc = _target_doc(sw, args)
    steps = args.get("steps") or []
    return sw_com.build(doc, steps, atomic=bool(args.get("atomic", True)))


@op
def doc_tree(args):
    """轻量读取当前文档的真实特征树（只走特征链，不做几何/拓扑诊断）。

    ForgeDock 的左侧特征树用它；和 inspect 分开是为了避免 inspect 的几何快照
    与拓扑自检拖慢界面刷新。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_DOC：没有活动文档")
    doc_type = sw_com._doc_type(doc)
    active = sw_com.active_doc_or_none(sw)
    title = sw_com.doc_title(doc)
    active_title = sw_com.doc_title(active) if active is not None else ""
    state = {"visited": 0, "visible": 0, "truncated": False}
    budget = 4000
    max_depth = 64

    def _value(obj, name, *call_args):
        return sw_com._value(obj, name, *call_args)

    def _suppressed(feat):
        try:
            return bool(_value(feat, "IsSuppressed"))
        except Exception:  # noqa: BLE001
            try:
                raw = _value(feat, "IsSuppressed2", 1, None)
                if isinstance(raw, (tuple, list)):
                    return bool(raw[0]) if raw else None
                return bool(raw)
            except Exception:  # noqa: BLE001
                return None

    def _node_key(feat, name, type_name):
        try:
            fid = int(_value(feat, "GetID"))
            return "id:%s" % fid, fid
        except Exception:  # noqa: BLE001
            return "nm:%s|%s" % (name, type_name), None

    skip_types = getattr(sw_com, "TREE_SKIP_TYPES", set())
    skip_types = set(skip_types) | {
        "ReferenceCoordinateSystem", "OriginProfileFeature", "Origin",
        "NotesAreaFtrFolder", "AnnotationViewFeat", "FtrFolder",
        "AmbientLight", "DirectionLight", "DirectionalLight",
        "SpotLight", "PointLight", "NativeConfigurationTableFeature",
    }

    def _feature_info(feat):
        try:
            name = str(_value(feat, "Name"))
        except Exception:  # noqa: BLE001
            name = "?"
        try:
            type_name = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            type_name = "?"
        key, fid = _node_key(feat, name, type_name)
        return key, name, type_name, fid

    def _sub_features(feat, limit: int = 120):
        """沿 GetNextSubFeature 读子特征链（不能用 GetNextFeature，会串到顶层）。"""
        try:
            sub = _value(feat, "GetFirstSubFeature")
        except Exception:  # noqa: BLE001
            sub = None
        seen_sub: set = set()
        count = 0
        while sub is not None and count < limit:
            count += 1
            try:
                skey, _, _, _ = _feature_info(sub)
            except Exception:  # noqa: BLE001
                break
            if skey in seen_sub:
                break
            seen_sub.add(skey)
            yield sub
            try:
                sub = _value(sub, "GetNextSubFeature")
            except Exception:  # noqa: BLE001
                break

    # 顶层链里同时会列出被吸收到特征底下的草图（例如“曲面-扫描1”的子特征“草图1”
    # 仍会出现在 FirstFeature/GetNextFeature 链里）。先收集所有被别的特征挂成
    # 子特征的 key，避免它们既作为顶层露出、又丢掉子层级。
    top_feats = []
    seen_top: set = set()
    try:
        feat = _value(doc, "FirstFeature")
    except Exception:  # noqa: BLE001
        feat = None
    while feat is not None and len(top_feats) < budget:
        key, _, _, _ = _feature_info(feat)
        if key in seen_top:
            break
        seen_top.add(key)
        top_feats.append(feat)
        try:
            feat = _value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break

    claimed: set = set()
    claim_seen: set = set()

    def collect_claimed(feat, depth: int = 0):
        if feat is None or depth > max_depth:
            return
        key, _, _, _ = _feature_info(feat)
        if key in claim_seen:
            return
        claim_seen.add(key)
        for sub in _sub_features(feat):
            skey, _, _, _ = _feature_info(sub)
            claimed.add(skey)
            collect_claimed(sub, depth + 1)

    for feat in top_feats:
        collect_claimed(feat)

    placed: set = set()

    def build_feature(feat, depth: int):
        if feat is None:
            return []
        if state["visited"] >= budget or depth > max_depth:
            state["truncated"] = True
            return []
        key, name, type_name, fid = _feature_info(feat)
        if key in placed:
            return []
        placed.add(key)
        state["visited"] += 1

        if type_name in skip_types:
            # 文件夹节点不展示，但里面的真实特征提上来
            out = []
            for sub in _sub_features(feat):
                out.extend(build_feature(sub, depth))
            return out

        children = []
        for sub in _sub_features(feat):
            children.extend(build_feature(sub, depth + 1))

        kind = "sketch" if "Profile" in type_name else "feature"
        node = {
            "key": key,
            "name": name,
            "type": type_name,
            "kind": kind,
            "suppressed": _suppressed(feat),
            "children": children,
        }
        if fid is not None:
            node["id"] = fid
        state["visible"] += 1
        return [node]

    nodes = []
    for feat in top_feats:
        key, _, _, _ = _feature_info(feat)
        if key in claimed:
            continue
        nodes.extend(build_feature(feat, 0))

    return {
        "ok": True,
        "title": title,
        "path": sw_com.doc_path(doc),
        "docType": sw_com.DOC_TYPE_NAMES.get(doc_type, "未知"),
        "active": bool(active_title and active_title == title),
        "nodes": nodes,
        "count": state["visible"],
        "truncated": bool(state["truncated"]),
        "readAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


@op
def inspect(args):
    sw = _sw(args)
    doc = _target_doc(sw, args)
    doc_type = sw_com._doc_type(doc)
    data = {
        "ok": True,
        "doc": sw_com.doc_title(doc),
        "path": sw_com.doc_path(doc),
        "type": sw_com.DOC_TYPE_NAMES.get(doc_type, "未知"),
        # 同时报 activeDoc：doc 与 activeDoc 不一致就说明读的不是调用方以为的那件
        "activeDoc": sw_com.doc_title(sw_com.active_doc_or_none(sw)),
        # 只有零件能数实体；工程图/装配体给 None，别拿 -1 冒充
        "solidCount": _solid_count(doc) if doc_type == sw_com.SW_DOC_PART else None,
    }
    timing: dict = {}
    try:
        t_snap = time.perf_counter()
        data.update(sw_com.geometry_snapshot(doc))
        timing["snapshotMs"] = round((time.perf_counter() - t_snap) * 1000, 1)
    except Exception as exc:  # noqa: BLE001
        log("geometry_snapshot 失败: %s" % exc)
        data["geometryError"] = str(exc)
    if args.get("features", True):
        try:
            t_feat = time.perf_counter()
            feats = sw_com.list_features(doc)
            data["features"] = feats
            # 2026-12-21：`features` 是**顶层链**，文件夹/Origin/实体文件夹都在里面，
            # 拿 len() 当"特征数"会对不上账（前端盖 v1 报 68，其中 8 个是文件夹节点）。
            # 三个口径分开给，别再靠数数组长度下结论。
            data["treeNodeCount"] = len(feats)
            data["sketchCount"] = sum(1 for f in feats if f.get("type") == "ProfileFeature")
            # 文件夹的 TypeName2 是 FavoriteFolder / SolidBodyFolder / MaterialFolder…，
            # 没有统一的 "FtrFolder"，只能按后缀认。
            data["folderCount"] = sum(1 for f in feats
                                      if str(f.get("type") or "").endswith("Folder"))
            data["originCount"] = sum(1 for f in feats
                                      if f.get("type") in ("OriginProfileFeature", "Origin")
                                      or f.get("name") == "原点")
            data["suppressedCount"] = sum(1 for f in feats if f.get("suppressed") is True)
            data["modelingFeatureCount"] = (len(feats) - data["sketchCount"]
                                            - data["folderCount"] - data["originCount"])
            timing["featuresMs"] = round((time.perf_counter() - t_feat) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            data["featuresError"] = str(exc)
    # 拓扑/回转体自检（R1，2026-12-16）：由最耗时的逐面遍历改为
    #   diag: "auto"(默认) 面数 ≤ 150 或命中缓存才跑；true/1/on 强制；false/0/off 跳过。
    # geometry_diag 自己还按「标题+路径+落盘指纹+特征树+体积」缓存结果。
    diag_arg = args.get("diag", "auto")
    diag_on = False
    diag_off = False
    if isinstance(diag_arg, bool):
        diag_on, diag_off = diag_arg, not diag_arg
    else:
        s = str(diag_arg or "auto").strip().lower()
        diag_on = s in ("1", "true", "yes", "on", "force")
        diag_off = s in ("0", "false", "no", "off", "none", "skip")
    if doc_type == sw_com.SW_DOC_PART and not diag_off:
        try:
            t_diag = time.perf_counter()
            data["geometry_diag"] = sw_com.geometry_diag(
                doc,
                force=diag_on,
                volume_mm3=data.get("volume_mm3"),
                features=data.get("features"),
            )
            timing["diagMs"] = round((time.perf_counter() - t_diag) * 1000, 1)
        except Exception as exc:  # noqa: BLE001
            log("geometry_diag 失败: %s" % exc)
            data["geometryDiagError"] = str(exc)
    elif diag_off:
        data["geometry_diag"] = {"ok": False, "skipped": True, "reason": "diag=false（调用方跳过拓扑自检）"}
    if timing:
        # 分阶段耗时：慢的时候先看这一段，别靠猜（2026-12-16 加）
        data["timing"] = timing
    return data


@op
def save(args):
    """没给 path：原地保存（Save2）。给了 path：另存（Extension.SaveAs）。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    path = str(args.get("path") or "").strip()

    if not path:
        current = sw_com.doc_path(doc)
        if not current:
            raise sw_com.SwError(
                "BAD_REQUEST：这是新建还没命名过的文档，必须给 path 才能保存"
            )
        # Save2 返回的是错误码不是布尔：0 才是成功。用 bool() 判断会把成功
        # 当成失败（0.3.0 的老 bug），这里走带回读的封装。
        result = sw_com.save_in_place(doc)
        if not result["ok"]:
            raise sw_com.SwError("SAVE_FAILED：SW 拒绝保存 %s（%s）" % (current, result["error"]))
        out = {"ok": True, "path": current, "bytes": os.path.getsize(current),
               "ms": result.get("ms")}
        out["receipt"] = _receipt(current, _want_hash(args))
        if result.get("slow"):
            out["slow"] = True
            out["hint"] = result.get("hint")
        return out

    target = _abs_path(path)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    if os.path.exists(target) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % target)
    # R6：覆盖一个"被别的进程占着"的旧文件，SaveAs 会静默失败并把调用方挂到长尾。
    # 提前探一次锁；目标就是本文档自己的路径时跳过（SW 自己持有句柄属正常）。
    if os.path.exists(target):
        mine = os.path.normcase(os.path.abspath(sw_com.doc_path(doc) or "x"))
        if os.path.normcase(target) != mine and _file_locked(target):
            raise sw_com.SwError(
                "FILE_LOCKED：目标 %s 正被别的进程占用（常见是 SW 打开过同名文件、"
                "句柄没释放）。换一个文件名，或先关掉占用它的程序；"
                "别用 overwrite 反复试——SaveAs 在这种状态下只回「错误 None」" % target
            )
    result = _extension_save_as(doc, target)
    if not result["ok"]:
        hint = ""
        # 2026-12-14 实测：目标文件曾被 SW 打开过、关闭后句柄仍被 SLDWORKS.exe 占着，
        # SaveAs 只回「错误 None / 警告 None」，看不出是文件锁。这里补一句。
        if os.path.exists(target):
            hint = ("；目标已存在且可能仍被 SW 占用（关闭过的文档句柄不会立刻释放），"
                    "重启 SW 或换新文件名再存")
        raise sw_com.SwError(
            "SAVE_FAILED：另存失败 %s（错误 %s / 警告 %s）%s"
            % (target, result.get("errors"), result.get("warnings"), hint)
        )
    return {"ok": True, "path": target, "bytes": result["bytes"],
            "receipt": _receipt(target, _want_hash(args))}


@op
def export(args):
    """导出 STL / STEP / PDF。只写目标文件，不动源文件。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    path = _abs_path(_need(args, "path"))
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    if os.path.exists(path) and not bool(args.get("overwrite", False)):
        raise sw_com.SwError("FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % path)
    # R6：同 save 的锁预检。导出的目标通常是"上一轮导出的那份 STL"，最容易撞锁。
    if os.path.exists(path):
        mine = os.path.normcase(os.path.abspath(sw_com.doc_path(doc) or "x"))
        if os.path.normcase(path) != mine and _file_locked(path):
            raise sw_com.SwError(
                "FILE_LOCKED：目标 %s 正被别的进程占用（常见是 SW/预览器打开过、句柄没释放）。"
                "换文件名，或先关掉占用它的程序" % path
            )

    result = _extension_save_as(doc, path)
    if not result["ok"]:
        raise sw_com.SwError(
            "EXPORT_FAILED：导出失败 %s（错误 %s / 警告 %s）"
            % (path, result.get("errors"), result.get("warnings"))
        )
    return {
        "ok": True,
        "path": path,
        "bytes": result["bytes"],
        "format": os.path.splitext(path)[1].lower().lstrip("."),
        "receipt": _receipt(path, _want_hash(args)),
    }


@op
def view(args):
    """看图。

    0.3.1 起不再是"随手截一张 BMP，方向看你屏幕当时停在哪"：
      · 四个标准视角（iso / front / top / right）各切一次再截，方向确定；
      · SaveBMP 出 BMP 后拼成一张 PNG/JPG —— 视觉模型只吃 png/jpeg/webp/gif，
        BMP 会被直接拒，这是旧版看不了图的根因；
      · 同一张图上写体积、表面积、包围盒，图里图外两套证据一起给。

    仍然不抓窗口：SW 图形区是 OpenGL，PrintWindow 抓出来是黑的；抓屏要抢前台
    而且会带进别人的窗口。特征树/工具栏那部分由 inspect 的 features 文本覆盖。
    诊断着色门禁（条 13）：与 capture 相同，默认拒拍带诊断色/材质覆盖的模型
    （DIAG_TINT_ACTIVE / DIAG_COLOR_RESIDUE）；内部校验图传 allow_diag_color=true
    （回包 diagnosticColor=true），临时色可 auto_clear_diag=true 先清再拍，正式配色传
    allow_color_override=true；回包附 colorGate 状态。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)

    # SW 里挂着对话框（文件打开框之类）时，切视角和 Zoomtofit 会被静默吞掉，
    # SaveBMP 截出来是上一帧的残留——一张"看着像但其实不是当前模型"的图比没图
    # 更坏，所以这里直接拒，而不是硬截。
    try:
        if bool(sw_com._value(sw, "CommandInProgress")):
            raise sw_com.SwError(
                "SW_BUSY：SolidWorks 正在等一个对话框或命令（CommandInProgress=true），"
                "这时候视角和 Zoomtofit 都不生效。先让用户把手上的对话框关掉再看图。"
            )
    except sw_com.SwError:
        raise
    except Exception:  # noqa: BLE001
        pass

    facts = {}
    try:
        facts = sw_com.geometry_snapshot(doc)
    except Exception as exc:  # noqa: BLE001
        log("view 取几何数字失败: %s" % exc)

    # 看板图同样属于交付预览：与 capture 共用诊断着色门禁（条 13），带色默认拒出图。
    gate = _diag_color_gate(doc, args, "view")

    title = str(args.get("title") or "").strip()
    if not title:
        try:
            p = sw_com.doc_path(doc)
            title = "%s   %s" % (sw_com.doc_title(doc), p if p else "（未保存）")
        except Exception:  # noqa: BLE001
            title = ""

    # 2026-12-14 加：截图前清选择集 + 临时关参考几何，结束后原样还原。
    # 否则刚 `feat_pick` 选中的面会带高亮框、`基准面1/基准轴1` 也一起入镜，
    # 出图里凭空多出来的线与面得逐个解释（#4 手轮的等轴测就吃了这个）。
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    ref_before = {}
    ref_before_doc = {}
    try:
        ref_before = sw_com.set_ref_geometry(
            sw, {"planes": False, "sketches": False, "origins": False, "axes": False})
        # 文档级是另一套开关，全局关了文档里仍可能显示（见 set_ref_geometry_doc）
        ref_before_doc = sw_com.set_ref_geometry_doc(
            doc, {"planes": False, "sketches": False, "origins": False, "axes": False})
    except Exception as exc:  # noqa: BLE001
        log("view 隐藏参考几何失败: %s" % exc)

    raw_path = str(args.get("path") or "").strip()
    auto_path = not raw_path
    result = shot.look(
        doc,
        out_path=raw_path,
        views=args.get("views"),
        total_w=args.get("width") or 1400,
        cols=args.get("cols") or 2,
        title=title,
        facts=facts,
        quality=args.get("quality") or 88,
        keep_bmp=bool(sw_com.arg(args, "keepBmp", False)),
        annotate=bool(args.get("annotate", True)),
    )
    if auto_path:
        result["autoPath"] = True
        result["note"] = "没给 path，自动落到 %s（下次想固定位置就传 path）" % result.get("path")
    if ref_before_doc:
        try:
            sw_com.restore_ref_geometry_doc(doc, ref_before_doc)
        except Exception as exc:  # noqa: BLE001
            log("view 还原文档级参考几何失败: %s" % exc)
    if ref_before:
        try:
            sw_com.restore_ref_geometry(sw, ref_before)
        except Exception as exc:  # noqa: BLE001
            log("view 还原参考几何失败: %s" % exc)    # 看板之外再附一份拓扑自检：图可能送不进无视觉模型的对话，文本结论必须在。
    try:
        if sw_com._doc_type(doc) == sw_com.SW_DOC_PART:
            result["geometry_diag"] = sw_com.geometry_diag(
                doc, volume_mm3=facts.get("volume_mm3") if isinstance(facts, dict) else None)
    except Exception as exc:  # noqa: BLE001
        log("view geometry_diag 失败: %s" % exc)
        result["geometryDiagError"] = str(exc)
    return _merge_gate_fields(result, gate)


# ---------------------------------------------------------------------------
# 2026-12-09 收口：hole / pattern / fillet / chamfer / shell 不再注册成 op。
#   这五个在 feature 包有等价工具（sw_feat_hole_simple / sw_feat_pattern /
#   sw_feat_fillet / sw_feat_chamfer / sw_feat_shell，feature 0.4.0 已实机验收），
#   而 core 这份从未进过 DSH 会话，两份都挂着只会让 op 表重复、模型不知该调哪个。
#   实现仍留在 sw_com（hole/pattern/fillet/chamfer/shell），要复用把 @op 加回来即可。
#   dimension 是 feature 包没有的，保留对外（唯一真缺的那个）。
# ---------------------------------------------------------------------------


@op
def section(args):
    """剖面视图：任意基准面 / 任意实体平面 + 偏移 + 双轴旋转，看零件内部。

    对应 SW 的「视图 > 显示 > 剖面视图」面板，字段一一对得上：
      剖面方法 平面/分区       -> zonal
      显示剖面盖 / 保留顶盖色  -> cap / keep_cap_color
      仅限图形的剖面           -> graphics_only
      剖面1：基准面 + 偏移 + 旋转X + 旋转Y + 反向 + 颜色
                               -> on|face_point_mm / offset_mm / rot_x_deg
                                  / rot_y_deg / reverse / cap_color

    "任意角度、任意空间任意面"三条路：
      ① 正交面：`{"on":"top"}` 这种，最常用；
      ② 自己建的斜基准面：先 `plane`（角度/多参考/过点平行都行）拿到 `基准面N`，
         再 `{"on":"基准面N"}`；
      ③ 直接点实体上的平面：`{"face_point_mm":[x,y,z]}`——斜面、键槽底面这类
         模型里现成的面都能当剖切面（曲面会报 NOT_PLANAR）。
    再加 `offset_mm` + `rot_x_deg/rot_y_deg`（绕面内两轴转），任意姿态都够。

    两个坑写在前面：
      · **剖面是显示状态不是特征**：inspect 的体积/面数/包围盒一个都不变，
        别拿数字当"切对了"的证据——要证据就 `view` 出图（SaveBMP 带剖切）。
      · `reverse=false`（默认）切掉的是**基准面法向所指那一侧**。拿上视基准面
        剖 y∈[0,60] 的件，默认会把整件切光（看起来一片空白），要 `reverse:true`。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    return sw_com.section_view(doc, args)


@op
def dimension(args):
    """2.2 尺寸：AutoDimension2 基准线法标注 + 回读 + 净间距核对（可 annotate=false 纯读）。"""
    doc = _target_doc(_sw(args), args)
    seg_a = _need(args, "seg_a")
    seg_b = _need(args, "seg_b")
    expect = args.get("expect_mm")
    return sw_com.dimension(
        doc, seg_a, seg_b,
        expect_mm=float(expect) if expect is not None else None,
        annotate=bool(args.get("annotate", True)),
        sketch=str(args.get("sketch") or "").strip() or None,
    )


@op
def plane(args):
    """基准面。四种模式：

    ── 偏移模式（默认）────────────────────────────────────────────
    在标准基准面上偏移出一个平行新基准面。
    用途：loft 的两张轮廓必须不共面，但只有 front/top/right 三个标准面时，
    第二张轮廓没地方画。先在 front 前 offset 50 mm 建一张面，再 `sketch(on="基准面1")`。

    ── 角度模式（给 axis + angle_deg）──────────────────────────────
    绕一条基准轴把基准面转到任意方位——**"任意位置和角度新建草图"就靠它**。
    参数：on（基础基准面，默认 top）、axis（基准轴名，如 基准轴1）、
    angle_deg（绕轴角度，可为负）、flip（取反）。
    典型用法：`{"op":"plane","on":"top","axis":"基准轴1","angle_deg":30}`
    → 得到法向 (0.5,0.866,0) 的面，在其上画轴对齐矩形即可斜切 60° 键槽。
    回包带 `axes`（面内 u/v 与法向 n，从 RefPlane.Transform 实读）。

    ── 多参考模式（给 refs）────────────────────────────────────────
    对应 SW 对话框的第一/二/三参考，约束可选 parallel/perpendicular/coincident/
    distance/angle/tangent/project/**midplane**。**中点面就靠这条**：
    `{"refs":[{"on":"front","constraint":"midplane"},{"on":"基准面1","constraint":"coincident"}]}`
    （两个参考的 mark 自动按 0/1 错开；中点面要求两张参考面严格平行）。

    ── 垂直曲线模式（给 curve + point）──────────────────────────────
    过曲线上一点、垂直于该曲线——弹簧/螺纹的轮廓面。扫掠吃曲线时轮廓面不垂直，
    SW 会把轮廓投影到法平面，体积按 cosθ 缩水（实测 626.57 vs 理论 3997.53）；
    换成这张面后同一套轮廓 V=2248.45 / 理论 2248.61。
    参数：curve（曲线特征名，螺旋线这类）、point（曲线上一点，mm）；
    `flip` 在这条路上无效。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    # 中点面 / 平行过点 / 相切过点：三条都按几何算（x·n=c 求差值），只走最稳的 8=Distance。
    mid = args.get("mid")
    if isinstance(mid, list) and len(mid) == 2:
        return sw_com.ref_plane_midplane(doc, mid[0], mid[1])
    tangent_to = args.get("tangent_to")
    parallel_to = args.get("parallel_to")
    if tangent_to or parallel_to:
        base = tangent_to or parallel_to
        if not isinstance(base, dict):
            base = {"on": str(base)}
        pt = args.get("through_mm") or args.get("at_mm") or args.get("point")
        return sw_com.ref_plane_through(
            doc, base, pt, mode=("tangent" if tangent_to else "parallel"))
    refs = args.get("refs")
    if isinstance(refs, list) and len(refs) == 2:
        kinds = [str(r.get("constraint") or "").strip().lower() for r in refs if isinstance(r, dict)]
        if len(kinds) == 2 and all(k in ("midplane", "mid", "中点", "两侧对称") for k in kinds):
            return sw_com.ref_plane_midplane(doc, refs[0], refs[1])
        # 垂直：靠"绕轴转 90°"实现（SW 的 2=Perpendicular 约束槽在 SW2024 上实测总退化成
        # 与第一参考重合的面，详见 sw_com.ref_plane_multi 备注）。
        if (kinds and kinds[0] in ("perpendicular", "垂直")
                and isinstance(refs[1], dict) and refs[1].get("axis")):
            return sw_com.ref_plane_angle(
                doc,
                on=str(refs[0].get("on") or "top"),
                axis=str(refs[1]["axis"]),
                angle_deg=90.0,
                flip=bool(refs[1].get("flip", False)),
            )
    if isinstance(refs, list) and refs:
        return sw_com.ref_plane_multi(doc, refs, flip=bool(args.get("flip", False)))
    curve = str(args.get("curve") or "").strip()
    if curve:
        return sw_com.plane_on_curve(doc, curve=curve, point_mm=args.get("point"))
    axis = str(args.get("axis") or "").strip()
    angle_raw = args.get("angle_deg", args.get("angle"))
    if axis and angle_raw is not None:
        return sw_com.ref_plane_angle(
            doc,
            on=str(args.get("on") or "top"),
            axis=axis,
            angle_deg=float(angle_raw),
            flip=bool(args.get("flip", False)),
        )
    distance = args.get("distance_mm", args.get("distance", 50.0))
    return sw_com.ref_plane(
        doc,
        on=str(args.get("on") or "front"),
        distance_mm=float(distance),
        flip=bool(args.get("flip", False)),
    )


@op
def axis(args):
    """建基准轴：两个基准面求交（默认 上视 × 右视 → 沿 +Z 的 基准轴1）。

    配套 `plane` 的角度模式用：
      axis  →  `{"op":"plane","on":"top","axis":"基准轴1","angle_deg":169.4}`
    得到法向沿 ±Y 的竖直面（面内含半径方向与 Z 轴），在其上画楔形轮廓即可
    沿径向-轴向平面斜切。

    为什么不走"垂直于曲线的基准面"：那条路上桥建出来的是 **3D 草图**，
    而 `cut`/`extrude` 不接受 3D 草图当轮廓，表现为 `FeatureCut4` 四次全
    `COM_NULL`（不是轮廓画错，是草图类型不对）。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    return sw_com.insert_axis(doc, refs=args.get("refs"))


@op
def sketch_face(args):
    """在实体面上画草图（0.5.0 新增，对应补齐清单 2.1）。

    与 sw_forge_build 的 sketch 步骤不同：那个只能在 front/top/right 三个基准面上
    画，这个能在任意实体面上画——孔位、筋位、回转面都靠它。

    坐标转换用 ISketch.ModelToSketchTransform（16 double 行主序行向量），
    实测与 feature 包 _to_sketch_space 同款数学；SW 草图 API 只收草图局部坐标，
    不转换的话 top 面上 [x,0,z] 的点会全挤成一条线、草图被 SW 静默丢弃。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    point = args.get("face_point_mm")
    normal = args.get("face_normal")
    if point is not None:
        sw_com._point(point)  # 只校验格式（_point 会换成米，这里要的是 mm 原值）
    if normal is not None:
        sw_com._point(normal)
    return sw_com.sketch_on_face(
        doc,
        point_mm=point,
        normal=normal,
        entities=args.get("entities") or [],
        constraints=args.get("constraints") or None,
        dimensions=args.get("dimensions") or None,
    )


@op
def drawing(args):
    """出工程图：把磁盘上的零件/装配投影成标准视图，放进一张新图纸。

    args:
      model: 模型文件全路径。不给就取目标文档自己的磁盘路径（没存盘直接报 MODEL_NOT_SAVED）
      views: 视图列表，默认 ["front","top","right","iso"]；
             可选 front/back/left/right/top/bottom/iso/dimetric/trimetric/current
      paper: a4（默认）/a4p/a3/a2/a1/a0，或 .drwdot 全路径
      layout: {"front":[x_mm,y_mm], ...} 覆盖自动落位；也可以 {"spots":{...}} 形式。
              不传时默认自动布局（按真实轮廓对齐并避开右下标题栏）；显式传 layout 则
              按传入坐标落位，仍保留越界推回兜底。
      autoLayout: 默认 true（仅 layout 未传时）；传 false 可退回旧默认落位+越界推回。
      layoutMarginMm / gapMm: 自动布局安全边（默认 10 mm）/ 视图间距（默认 12 mm）
      autoAnnotate: 默认 false；true 出图后直接导入模型尺寸（模型项目）。
      annotateTypes: 自动标注类型位掩码，默认 32768=仅已标记尺寸；8=全部尺寸。
      markModel: autoAnnotate=true 时是否先补 MarkedForDrawing，默认 true。
      eliminateDuplicates: 自动标注去重，默认 true。
      save: 图纸另存路径（可选；不给我就只留在内存里，由调用方决定存或关）
      scale: 视图比例，默认 1.0（1:1）。模板默认会给 2:1，六十字的件直接顶到图框边
      name/title、code、material: 可选，出图时直接写标题栏（gb 模板真实字段名），
              并回读验证图面标题栏注释是否已从占位文字变成真实内容。

    视图名只认本地化名（中文 `*前视` 这类），英文名会静默返回 None —— 候选链在
    sw_com.DRAWING_VIEW_NAMES 里，`attempts` 会把每次尝试和耗时都吐出来，便于排查。
    出完图仍是**脏文档**：要么 save，要么 close({"doc":...,"save":false})。
    """
    sw = _sw(args)
    model = args.get("model")
    if model:
        model = _abs_path(model)
    else:
        doc = _target_doc(sw, args)
        model = str(sw_com._value(doc, "GetPathName") or "").strip()
        if not model:
            raise sw_com.SwError(
                "MODEL_NOT_SAVED：当前文档还没存盘，工程图要从磁盘读模型。"
                "先 save（给 path 另存）再出图。")
    views = args.get("views") or ["front", "top", "right", "iso"]
    if isinstance(views, str):
        views = [x.strip() for x in views.split(",") if x.strip()]
    paper = str(args.get("paper") or "a4")
    save_path = args.get("save")
    if save_path:
        save_path = _abs_path(save_path)
    auto_layout = args.get("autoLayout")
    if auto_layout is None:
        auto_layout = args.get("auto_layout")
    auto_annotate = bool(args.get("autoAnnotate", args.get("auto_annotate", False)))
    return sw_com.drawing_from_model(
        sw, model, views=views, paper=paper,
        layout=args.get("layout"), save_path=save_path,
        saver=_extension_save_as,
        # 不传 scale 时用 1:1（不是 None）——传 None 会让"压回 1:1"那段整段跳过，
        # 视图就会停在模板默认的 2:1 上（踩过一次：出图全是放大的）。
        scale=(1.0 if args.get("scale") is None else float(args.get("scale"))),
        title=(args.get("title") if args.get("title") not in (None, "")
               else args.get("name")),
        code=args.get("code"),
        material=args.get("material"),
        auto_layout=auto_layout,
        layout_margin_mm=float(args.get(
            "layoutMarginMm", args.get("layout_margin_mm", 10.0))),
        layout_gap_mm=float(args.get("gapMm", args.get("layout_gap_mm", 12.0))),
        auto_annotate=auto_annotate,
        annotate_types=int(args.get(
            "annotateTypes", args.get("annotate_types", 32768))),
        mark_model=bool(args.get("markModel", args.get("mark_model", True))),
        eliminate_duplicates=bool(args.get(
            "eliminateDuplicates", args.get("eliminate_duplicates", True))),
    )


# ---------------------------------------------------------------- 自定义属性读写
# 契约（2026-12-13 实测定案，探针见 work\probe_props_api*.py）：
#   读：get_props  → 每项 {name,type,value,resolvedValue,isLink}，isLink 用
#       value != resolved 或 value 以 "SW- 开头判定，不依赖不可靠的 wasResolved。
#   写：set_props  → 逐条回执 {name,action,ok,code,...}，Add3=0 / Delete2=0 才算成功。
#   公式：值以 SW- 开头且未包双引号时自动补引号，否则 SW 只存字符串、永不求值。

_PROP_TYPE_ALIASES = {
    "text": sw_com.PROP_TYPE_TEXT, "string": sw_com.PROP_TYPE_TEXT,
    "number": sw_com.PROP_TYPE_NUMBER, "int": sw_com.PROP_TYPE_NUMBER,
    "integer": sw_com.PROP_TYPE_NUMBER,
    "double": sw_com.PROP_TYPE_DOUBLE, "float": sw_com.PROP_TYPE_DOUBLE,
    "date": sw_com.PROP_TYPE_DATE,
    "yesno": sw_com.PROP_TYPE_YESNO, "yes/no": sw_com.PROP_TYPE_YESNO,
    "bool": sw_com.PROP_TYPE_YESNO, "boolean": sw_com.PROP_TYPE_YESNO,
}


def _prop_type_of(value):
    """按 Python 类型定 Add3 的 FieldType 与要传的值。

    bool 必须先判（它是 int 的子类）：是否型只认字符串 "Yes"/"No"，
    传 True/1 会被 SW 一律落成 "No"（2026-12-13 实测）。
    """
    if isinstance(value, bool):
        return sw_com.PROP_TYPE_YESNO, ("Yes" if value else "No"), None
    if isinstance(value, int):
        return sw_com.PROP_TYPE_NUMBER, value, None
    if isinstance(value, float):
        return sw_com.PROP_TYPE_DOUBLE, value, None
    payload, note = _prop_text(value)
    return sw_com.PROP_TYPE_TEXT, payload, note


def _prop_text(value):
    """字符串值：SW- 公式自动补双引号（不带引号 SW 不求值）。返回 (payload, note)。"""
    text = "" if value is None else str(value)
    body = text.strip()
    if len(body) >= 2 and body.startswith('"') and body.endswith('"'):
        return text, None
    if body[:3].upper() == "SW-" and "@" in body:
        return '"%s"' % body, "已自动补双引号（SW 公式不带引号不会求值）"
    return text, None


def _prop_type_from_arg(raw, default=sw_com.PROP_TYPE_TEXT):
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        return int(raw)
    key = str(raw).strip().lower()
    if key.isdigit():
        return int(key)
    if key not in _PROP_TYPE_ALIASES:
        raise sw_com.SwError(
            "BAD_REQUEST：不认识的属性类型 %r。可用：text / number / double / date / yesno，"
            "或直接给 30 / 3 / 5 / 64 / 11" % raw)
    return _PROP_TYPE_ALIASES[key]


def _prop_is_link(raw: str, resolved: str) -> bool:
    """判一条属性是不是"链接/公式"。

    契约口径是 value != resolved 或 value 以 `"SW-` 开头；但 double 型会被 SW 规范化
    （写 12.5 → 存 "12.500000"、求值 "12.5"），纯比字符串会把每个数值属性都误标成链接。
    所以两边都能解析成数时按数值比，其余情况仍按字符串比。
    """
    if raw.lstrip().startswith('"SW-'):
        return True
    if raw == resolved:
        return False
    try:
        a, b = float(raw), float(resolved)
    except (TypeError, ValueError):
        return True
    return abs(a - b) > 1e-9 * max(1.0, abs(a))


def _prop_target(sw, args):
    """取属性读写的目标文档。model=drawing 时穿透到视图的参考模型。"""
    doc = _target_doc(sw, args)
    mode = str(args.get("model") or "self").strip().lower()
    if mode == "self":
        return doc, "self", None
    if mode != "drawing":
        raise sw_com.SwError("BAD_REQUEST：model 只能是 self / drawing，收到 %r" % mode)
    hit = sw_com.drawing_referenced_model(doc)
    return hit["doc"], "drawing", hit


@op
def get_props(args):
    """读自定义属性（批量，可按名字过滤，可穿透到工程图的参考模型）。

    includeEmpty 默认 false：零件模板自带的 GB 标题栏预置键有 24 个，
    大半是空格子，不滤掉返回值就没法用。
    """
    sw = _sw(args)
    doc, via, hit = _prop_target(sw, args)
    config = str(args.get("config") or "")
    want_resolved = bool(args.get("resolved", True))
    include_empty = bool(args.get("includeEmpty", False))
    names = args.get("names") or []
    if isinstance(names, str):
        names = [names]
    wanted = [str(n) for n in names if str(n).strip()]

    cpm = sw_com.custom_props_manager(doc, config)
    rows = sw_com.custom_props_list(cpm)
    items = []
    for row in rows:
        if wanted and row["name"] not in wanted:
            continue
        raw_value = row["value"]
        entry = {
            "name": row["name"],
            "type": row["type"],
            "value": raw_value,
            "resolvedValue": raw_value,
            "isLink": False,
        }
        if want_resolved:
            got = sw_com.custom_prop_get(cpm, row["name"])
            if got["found"]:
                entry["resolvedValue"] = got["resolved"]
                entry["isLink"] = _prop_is_link(raw_value, got["resolved"])
        else:
            # 不求值时只能靠字面判链接：SW 存公式一定带引号包住 "SW-…
            entry["isLink"] = raw_value.lstrip().startswith('"SW-')
        items.append(entry)

    if not include_empty:
        items = [i for i in items
                 if i["value"].strip() != "" or i["isLink"]]

    missing = [n for n in wanted if n not in {i["name"] for i in items}]
    for name in missing:
        items.append({"name": name, "type": None, "value": None,
                      "resolvedValue": None, "isLink": False, "missing": True})

    return {
        "ok": True,
        "op": "get_props",
        "doc": sw_com.doc_title(doc),
        "path": sw_com.doc_path(doc),
        "via": via,
        "view": (hit or {}).get("view"),
        "config": config,
        "resolved": want_resolved,
        "includeEmpty": include_empty,
        "totalAll": len(rows),
        "count": len(items),
        "missing": missing,
        "props": items,
    }


@op
def set_props(args):
    """写 / 删自定义属性（批量）。逐条回执，Add3、Delete2 的码原样带回来。

    不按"整体 ok"报成功：Add3 静默失败是不抛异常的，批量写完不看逐条码等于没写。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    config = str(args.get("config") or "")
    overwrite = bool(args.get("overwrite", True))
    props = args.get("props") or {}
    typed = args.get("propsTyped") or []
    deletes = args.get("delete") or []
    if isinstance(props, str) or isinstance(typed, str) or isinstance(deletes, str):
        raise sw_com.SwError("BAD_REQUEST：props 要字典、propsTyped / delete 要数组")
    if not props and not typed and not deletes:
        raise sw_com.SwError("BAD_REQUEST：props / propsTyped / delete 至少要给一个")

    cpm = sw_com.custom_props_manager(doc, config)
    results = []

    def _record(name, action, code, ftype=None, value=None, note=None):
        item = {"name": str(name), "action": action, "ok": code == 0, "code": code}
        if ftype is not None:
            item["type"] = ftype
        if value is not None:
            item["value"] = value
        if note:
            item["note"] = note
        if code == 1:
            item["error"] = ("值型或类型不被接受（Add3=1）。数字只收整数，小数要用 double，"
                             "是否型要传 \"Yes\"/\"No\"" if action == "set"
                             else "属性不存在（Delete2=1）")
        elif code == 2:
            item["error"] = "属性已存在且 overwrite=false（Add3=2）"
        elif code != 0:
            item["error"] = "%s 返回 %s" % ("Add3" if action == "set" else "Delete2", code)
        results.append(item)

    for name, value in props.items():
        ftype, payload, note = _prop_type_of(value)
        code = sw_com.custom_prop_add(cpm, name, payload, ftype, overwrite)
        _record(name, "set", code, ftype, payload, note)

    for spec in typed:
        if not isinstance(spec, dict) or not str(spec.get("name") or "").strip():
            raise sw_com.SwError("BAD_REQUEST：propsTyped 每项必须是 {name, value, type}")
        ftype = _prop_type_from_arg(spec.get("type"))
        payload = spec.get("value")
        if ftype == sw_com.PROP_TYPE_YESNO and isinstance(payload, bool):
            payload = "Yes" if payload else "No"
        if ftype == sw_com.PROP_TYPE_TEXT:
            payload, pnote = _prop_text(payload)
        else:
            pnote = None
        code = sw_com.custom_prop_add(cpm, spec["name"], payload, ftype, overwrite)
        _record(spec["name"], "set", code, ftype, payload, pnote)

    for name in deletes:
        code = sw_com.custom_prop_delete(cpm, name)
        _record(name, "delete", code)

    done = sum(1 for r in results if r["ok"])
    return {
        "ok": done == len(results),
        "op": "set_props",
        "doc": sw_com.doc_title(doc),
        "path": sw_com.doc_path(doc),
        "config": config,
        "overwrite": overwrite,
        "summary": {"total": len(results), "done": done,
                    "failed": len(results) - done},
        "results": results,
    }


@op
def material(args):
    """指派零件材料（IPartDoc.SetMaterialPropertyName2）。

    name 为材料名（如 "45钢"）；database 可空，走默认 solidworks materials.sldmat。
    回包带 before/after/config/changed；质量属性密度由材料库决定。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    name = str(args.get("name") or args.get("material") or "").strip()
    if not name:
        raise sw_com.SwError("BAD_REQUEST：material/name 不能为空")
    database = str(args.get("database") or "").strip()
    load_info = None
    # SW2024 没有可直接加载外部材料库的 API（LoadMaterialDatabase 不存在）。
    # 这里先解析库内材料名：若目标名不在库里，失败时能直接给相近候选。
    if database and os.path.isfile(database):
        try:
            db_names = sw_com.parse_material_names(database)
            load_info = {
                "path": database,
                "materialCount": len(db_names),
                "nameInDb": name in db_names,
                "suggestions": sw_com.suggest_material_names(name, db_names),
            }
        except Exception as exc:  # noqa: BLE001
            load_info = {"path": database,
                         "parse_error": f"{type(exc).__name__}: {exc}"}
    result = sw_com.set_material(doc, name, database=database)
    # 全路径未命中时，用文件名（SW 已加载该库）再试一次
    if not result.get("changed") and database and os.path.isfile(database):
        base = os.path.basename(database)
        try:
            result2 = sw_com.set_material(doc, name, database=base)
            result2["retry_basename"] = base
            if result2.get("changed"):
                result = result2
        except Exception as exc:  # noqa: BLE001
            result["basename_error"] = f"{type(exc).__name__}: {exc}"
    result["op"] = "material"
    result["doc"] = sw_com.doc_title(doc)
    if load_info is not None:
        result["load"] = load_info
    return result


def _as_int(args, key, default):
    try:
        val = args.get(key)
        return int(default if val is None else val)
    except (TypeError, ValueError):
        return default


def _diag_color_gate(doc, args, phase):
    """出图/看板前的诊断着色门禁（建模规范条 13）：带色默认拒拍，需显式放行。"""
    import ops_diag
    return ops_diag.color_gate(
        doc,
        allow_diag_color=bool(args.get("allow_diag_color")),
        allow_color_override=bool(args.get("allow_color_override")),
        auto_clear=bool(args.get("auto_clear_diag")),
        phase=phase,
    )


def _merge_gate_fields(data, gate):
    """把门禁结果挂到回包里，便于审计和调用方确认是否带诊断色。"""
    if not isinstance(data, dict) or not isinstance(gate, dict):
        return data
    data["colorGate"] = gate.get("status")
    if gate.get("diagnosticColor"):
        data["diagnosticColor"] = True
    if gate.get("formalColors"):
        data["formalColors"] = True
    if gate.get("cleared"):
        data["diagCleared"] = gate["cleared"]
    warnings = gate.get("warnings") or []
    if warnings:
        data["colorGateWarning"] = "；".join(str(w) for w in warnings)
    return data


@op
def capture(args):
    """宽幅可控单视角截图（长件/工程图用）。

    view=iso/front/top/right；path 输出 .png（不给就自动落到 outDir，返回里带 autoPath）。
    width/height：SW 渲染像素（默认 2400x1000）；out_width/out_height：最终画布。
    zoom_out：ZoomToFit 后固定再退几档留边；margin_rounds：量到贴边时自动补退上限。
    zoom_features（或 zoom_feature）：特写抓拍模式，一个或多个特征名（列表或逗号分隔）。
    切完视角后选中这些特征 → ViewZoomToSelection 拉近取景 → 清选择集消除高亮 →
    再贴边退档/裁切；整剑图里护手只占约 530 px，特写可放大十倍以上。
    zoom_features 模式下 zoom_out 缺省为 3（整剑模式仍缺省 2），不走贴边自动退档；
    特写里周边零件伸出画面边缘属正常，目标特征由 ViewZoomToSelection 完整入镜。
    crop=true 按轮廓裁剪并等比居中；hide_refs=true 用全局开关临时隐藏
    基准面/草图/原点/轴并在结束后还原（比选择集+EditHide 稳，不依赖焦点）。
    bg（dark/mid/light/#RRGGBB）+ inspection=true：检查用临时显示——把背景切成
    纯色、把亮色实体（银/白）换成低 emission 中灰检查银，避免白底高光糊掉轮廓；
    拍完自动还原，不写入模型（inspection 未给 bg 时默认 dark）。
    scope=viewport（默认）走上面的视图渲染抓拍；scope=window 抓 SolidWorks 主窗
    整窗（含工具栏/图形区/底部状态栏）；scope=statusbar 只裁窗口底部状态栏，
    status_height 指定裁剪高度（像素，默认 140）。窗口/状态栏模式不会进入或退出
    草图编辑态，要验收“完全定义”请先在草图编辑态下调用。
    返回 clipped（退到上限仍贴边）、box、zoomRounds、zoomMode、zoomFeatures、
    bgApplied、inspection、inspectedBodies、notes（window/statusbar 返回 window 信息）。
    诊断着色门禁（条 13）：默认扫描诊断态与面/体材质覆盖，带色拒拍
    （DIAG_TINT_ACTIVE / DIAG_COLOR_RESIDUE）；内部校验图显式 allow_diag_color=true
    （回包 diagnosticColor=true，只能内部看），确认临时色传 auto_clear_diag=true 先清再拍，
    模型正式配色传 allow_color_override=true。回包附 colorGate 状态。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    scope = str(args.get("scope") or args.get("capture_scope") or "viewport").strip().lower()
    if scope in ("whole", "full", "screen"):
        scope = "window"
    if scope in ("status", "status_bar"):
        scope = "statusbar"
    if scope not in ("viewport", "window", "statusbar"):
        raise sw_com.SwError("BAD_REQUEST：scope 只支持 viewport/window/statusbar")
    # 诊断着色门禁（条 13）：默认拒拍带色模型；内部校验图显式 allow_diag_color=true，
    # 确认是临时色可 auto_clear_diag=true 先清再拍，模型正式配色传 allow_color_override=true。
    gate = None
    if scope != "statusbar":
        gate = _diag_color_gate(doc, args, "capture")
    view = str(args.get("view") or "front").strip()
    out = str(args.get("path") or "").strip()
    auto_path = not out
    if auto_path:
        # 2026-12-16：不给路径不再报 BAD_REQUEST（生产流水里光这一条就废了 5 次调用）。
        # 默认落到 outDir：<文档标题>-<视角/范围>-<时间戳>.png，返回里带 path，够复用了。
        stamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            stem = _safe_stem(sw_com.doc_title(doc)) or "capture"
        except Exception:  # noqa: BLE001
            stem = "capture"
        label = view if scope == "viewport" else scope
        out = os.path.join(_out_dir(args), "%s-%s-%s.png" % (stem, _safe_stem(label) or "view", stamp))
    out = _abs_path(out)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    if scope != "viewport":
        notes = []
        data = shot.capture_window(
            doc, out, app=sw, scope=scope,
            status_height=_as_int(args, "status_height", 140),
            settle_ms=_as_int(args, "settle_ms", 300),
            notes=notes,
        )
        data["op"] = "capture"
        data["doc"] = sw_com.doc_title(doc)
        data["scope"] = scope
        if auto_path:
            data["autoPath"] = True
            data["note"] = "没给 path，自动落到 %s（下次想固定位置就传 path）" % out
        return _merge_gate_fields(data, gate)

    width = _as_int(args, "width", 2400)
    height = _as_int(args, "height", 1000)
    # 2026-12-13 改默认：out_* 不传就跟 width/height 一致。
    # 原来写死 2200x760，只要传了 width/height 就会得到一张四周大留白的画布
    # （三通管那张 2200x760，主体只占 (639,273)-(1167,705)）。
    out_w = _as_int(args, "out_width", width)
    out_h = _as_int(args, "out_height", height)
    zoom_raw = args.get("zoom_features")
    if zoom_raw in (None, "", []):
        zoom_raw = args.get("zoom_feature")
    if isinstance(zoom_raw, str):
        zoom_features = [p.strip() for p in zoom_raw.replace("，", ",").split(",") if p.strip()]
    elif isinstance(zoom_raw, (list, tuple)):
        zoom_features = [str(p).strip() for p in zoom_raw if str(p).strip()]
    else:
        zoom_features = []
    if zoom_features:
        # 特写：ViewZoomToSelection 本身贴得很紧，缺省再退 3 档给出呼吸空间；
        # 不用轮廓贴边自动退档（周边零件延伸出画面是特写的正常现象，且每轮
        # 重新 SaveBMP 测量很慢）。
        zoom_out = _as_int(args, "zoom_out", 3)
        margin_rounds = _as_int(args, "margin_rounds", 0)
    else:
        zoom_out = _as_int(args, "zoom_out", 2)
        margin_rounds = _as_int(args, "margin_rounds", 4)
    crop = bool(args.get("crop", True))
    hide_refs = bool(args.get("hide_refs", True))
    bg = args.get("bg")
    if bg is not None:
        bg = str(bg).strip() or None
    inspection = bool(args.get("inspection", False))
    kinds_raw = str(args.get("ref_kinds") or "planes,sketches,origins,axes")
    ref_kinds = [k.strip() for k in kinds_raw.replace("，", ",").split(",") if k.strip()]

    notes = []
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass

    data = shot.capture_single(
        doc, view, out, app=sw,
        width=width, height=height, out_width=out_w, out_height=out_h,
        zoom_out=zoom_out, margin_rounds=margin_rounds, crop=crop,
        hide_refs=hide_refs, ref_kinds=ref_kinds, notes=notes,
        zoom_features=zoom_features, bg=bg, inspection=inspection,
    )
    if zoom_features:
        try:
            doc.ViewZoomtofit2()
        except Exception:  # noqa: BLE001
            pass
    data["op"] = "capture"
    data["doc"] = sw_com.doc_title(doc)
    if auto_path:
        data["autoPath"] = True
        data["note"] = "没给 path，自动落到 %s（下次想固定位置就传 path）" % out
    return _merge_gate_fields(data, gate)


@op
def ref_geometry(args):
    """读/写参考几何显示开关：planes/sketches/origins/axes/curves/temp_axes。

    action=status（默认）只回当前值；hide/show 按 kinds 批量设置；
    action=set 时可用 planes=true/false 这类显式键。capture 会临时隐藏并自动还原，
    本 op 用于手动查看或在异常中断后恢复显示。
    """
    sw = _sw(args)
    action = str(args.get("action") or "status").strip().lower()
    kinds = args.get("kinds")
    if isinstance(kinds, str):
        kinds = [k.strip() for k in kinds.replace("，", ",").split(",") if k.strip()]
    if not kinds:
        kinds = list(sw_com.VIEW_PREF_TOGGLES.keys())

    result = {"action": action, "toggles": {}}
    if action == "status":
        for key in kinds:
            if key in sw_com.VIEW_PREF_TOGGLES:
                result["toggles"][key] = sw_com.view_display_toggle(sw, key)
        return result

    if action in ("hide", "show", "set"):
        want = {}
        for key in kinds:
            if key not in sw_com.VIEW_PREF_TOGGLES:
                continue
            if action == "hide":
                want[key] = False
            elif action == "show":
                want[key] = True
            elif key in args:
                want[key] = bool(args[key])
        result["changed"] = sw_com.set_ref_geometry(sw, want)
        try:
            doc = _target_doc(sw, args)
            sw_com._value(doc, "GraphicsRedraw2")
        except Exception:  # noqa: BLE001
            pass
        return result

    raise sw_com.SwError("BAD_REQUEST：action 只支持 status/hide/show/set")


@op
def sketch_lengths(args):
    """枚举草图段长求和（mm），用于扫描路径展开长度自检。

    可传 name（或 sketch）只看某一个草图；不传则列出全部 2D/3D 草图。
    扫描件的展开长度≈路径草图各段之和（直线+圆弧），可与体积/截面积反推值核对。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    name = str(args.get("name") or args.get("sketch") or "").strip()
    items = sw_com.sketch_lengths(doc, name)
    total = sum(i["length_mm"] for i in items if i.get("length_mm") is not None)
    return {
        "op": "sketch_lengths",
        "doc": sw_com.doc_title(doc),
        "sketches": items,
        "total_mm": round(total, 4),
    }


@op
def materials(args):
    """材料诊断：当前材料 + 解析 .sldmat 库内材料名 + 按 requested 给相近建议。

    database 传库文件绝对路径时解析其全部材料名；requested 给目标牌号时回
    nameInDb 与 suggestions。注意 SW2024 没有"加载外部材料库"的 API：外部库需
    放入材料目录（工具>选项>文件位置>材料数据库）后重启 SW，或在 UI 中添加。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    database = str(args.get("database") or "").strip()
    requested = str(args.get("requested") or args.get("name") or "").strip()

    out = {
        "current": sw_com.read_material(doc),
        "database": database or sw_com.DEFAULT_MATERIAL_DB,
    }
    if database and os.path.isfile(database):
        try:
            names = sw_com.parse_material_names(database)
            out["materialCount"] = len(names)
            # 库可能有几百条，默认只回前 30；要全量传 list_all=true
            if bool(args.get("list_all")):
                out["names"] = names
            else:
                out["names"] = names[:30]
                out["namesTruncated"] = len(names) > 30
            if requested:
                out["requested"] = requested
                out["nameInDb"] = requested in names
                out["suggestions"] = sw_com.suggest_material_names(requested, names)
        except Exception as exc:  # noqa: BLE001
            out["parseError"] = f"{type(exc).__name__}: {exc}"
    elif database:
        out["databaseError"] = "文件不存在：%s" % database

    out["loadNote"] = (
        "SW2024 未暴露加载外部材料库的 API（ISldWorks.LoadMaterialDatabase 不存在）；"
        "要让自定义库可被 SetMaterialPropertyName2 使用，请把 .sldmat 放入材料目录"
        "（工具>选项>文件位置>材料数据库）后重启 SW。"
    )
    return out
