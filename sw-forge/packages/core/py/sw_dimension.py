"""SolidWorks 草图/模型尺寸与自动标注（sw_com 拆分模块）。"""
from __future__ import annotations

import atexit
import contextlib
import difflib
import json
import math
import os
import paths
import re
import spatial
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

try:  # pywin32 缺失时留给 _require_win32com 报可读的错
    import pythoncom
    import win32com.client
    from win32com.client import VARIANT
except Exception:  # noqa: BLE001
    pythoncom = None  # type: ignore[assignment]
    VARIANT = None  # type: ignore[assignment]

from sw_core import (
    MM,
    SwError,
    _clear_selection,
    _require_part,
    _select,
    _value,
    connect,
)
from sw_document import (
    active_doc_or_none,
    doc_title,
    focus_doc,
    same_document,
)
from sw_read import (
    tree_items,
)
from sw_sketch import (
    _seg_endpoints_mm,
    _seg_is_horizontal,
)

def _watchdog_dialogs():
    """把 SW 弹出的模态错误框关掉（AddDimension2 的挂死伴随物）。

    2026-12-09 改：原来是 sw.GetUserWindowWindows() 遍历 + win.Close()，
    那是走 COM 的——SW 主线程被模态框卡住时，这条调用自己也会卡，
    直连脚本看不出来，桥子进程里就是它把看门狗一起拖死。
    现在改用 EnumWindows + PostMessage(WM_CLOSE)：纯 Win32，外部线程照样能关，
    不碰 COM、不依赖调用方的消息泵。
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        WM_CLOSE = 0x0010
        targets = []

        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            cls = ctypes.create_unicode_buffer(64)
            title = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 64)
            user32.GetWindowTextW(hwnd, title, 256)
            # 只碰标准对话框（类名 #32770），标题带"错误/Error"，别误关主窗口
            if cls.value == "#32770" and ("错误" in title.value or "Error" in title.value):
                targets.append(hwnd)
            return True

        user32.EnumWindows(EnumProc(_cb), 0)
        for hwnd in targets:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    except Exception:  # noqa: BLE001
        pass


def dimension(doc, seg_a, seg_b, expect_mm=None, annotate=True,
              sketch: str | None = None) -> dict[str, Any]:
    """尺寸：AutoDimension2 基准线法自动标注 + 回读已有尺寸 + 净间距核对。

    2026-12-09 修订（第二次结论，取代"API 不可用"那条）：社区 skill
    （refs/community-plugins/solidworks-automation-skill/scripts/sw_part.py
    auto_dimension_sketch）的写法在我们机器上**验证成立**——关键是先按 Mark
    选好基准线，再调 AutoDimension2：
        垂直线 Select3(append=False, Mark=2)   # swAutodimMark_e 2=水平基准
        水平线 Select3(append=True,  Mark=4)   # 4=垂直基准
        ISketch.AutoDimension2(1, 1, -1, 1, -1)   # 全实体/Baseline/Below/Left
    实测 rv=0（0.03 s），生成 D1@草图1=40 mm。反例：不带基准线直接
    AutoDimension / AddDimension2 → 锁死主线程。所以死锁根因是"缺基准线标记"，
    不是 API 本身不可用。
    已知限制：一次调用只产出 1 个基准尺寸；第二次调用 SW 判"已完成"不新增，
    要第二个方向的尺寸得手工或在界面补。

    seg_a / seg_b：草图上两条线段的端点 [[x,y,z],[x,y,z]]（模型空间 mm），
    用来指定基准线；会给 seg_a 的竖线配 mark=2、seg_b 的横线配 mark=4，
    方向不符时自动交换，缺一条时按方向自动挑。
    expect_mm：可选，与段长或净间隙之一相符（±0.05）即 pass。
    annotate：是否真的执行 AutoDimension2 标注（默认 True）。
    """
    _require_part(doc, "读尺寸")
    entry_title = doc_title(doc)
    entry_stem = os.path.splitext(entry_title)[0]
    _activate_doc(doc, entry_title)
    for label, seg in (("seg_a", seg_a), ("seg_b", seg_b)):
        if not (isinstance(seg, (list, tuple)) and len(seg) == 2
                and all(isinstance(p, (list, tuple)) and len(p) >= 3 for p in seg)):
            raise SwError(f"BAD_REQUEST：{label} 要 [[x,y,z],[x,y,z]] 端点数组")

    sketch_name = ""
    profiles = [name for name, kind, _feat in tree_items(doc) if kind == "ProfileFeature"]
    if sketch:
        # 2026-12-10：一个零件常常有多张草图（底壳就是 草图1 主体 + 草图2 法兰），
        # 以前一律取第一张，第二张永远标不上。按名字（允许子串）挑。
        hit = [n for n in profiles if sketch == n] or [n for n in profiles if sketch in n]
        if not hit:
            raise SwError("NOT_FOUND：找不到草图「%s」，这个零件有 %s"
                          % (sketch, "、".join(profiles) or "（没有草图）"))
        sketch_name = hit[0]
    elif profiles:
        sketch_name = profiles[0]
    if not sketch_name:
        raise SwError("NO_ACTIVE_DOC：这个零件里没有草图（尺寸只能作用在草图上）")

    dims_before = _own_dims(doc, _display_dims(doc), entry_stem)

    mark = {"attempted": False, "ok": False, "return_code": None, "code": None,
            "baseline": None}
    if annotate:
        mark = _autodimension_baseline(doc, seg_a, seg_b, sketch=sketch_name)

    _activate_doc(doc, entry_title)  # 进草图/出草图会把活动文档切走，读之前拉回来
    dims = _own_dims(doc, _display_dims(doc), entry_stem)
    # 草绘尺寸不一定进显示尺寸链（2026-12-09 实测：D2@草图1 就漏在链外），
    # 补一轮 D1..D4@{草图} 探测，created 才不会少报。
    for idx in range(1, 5):
        base = "D%d@%s" % (idx, sketch_name)
        if any(str(d["name"]).rsplit("@", 1)[0] == base for d in dims):
            continue
        try:
            one = doc.Parameter(base)
        except Exception:  # noqa: BLE001
            one = None
        if one is None:
            continue
        try:
            dims.append({"name": str(one.FullName),
                         "value_mm": round(float(one.SystemValue) * 1000.0, 3)})
        except Exception:  # noqa: BLE001
            pass
    before_names = {d["name"] for d in dims_before}
    created = [d for d in dims if d["name"] not in before_names]

    # 几何量：段长 + 两条线段的净间隙（取非零的那个方向，正好就是"尺寸"的含义）
    def _pair(seg):
        p1, p2 = seg[0], seg[1]
        return (float(p1[0]), float(p1[1])), (float(p2[0]), float(p2[1]))

    a1, a2 = _pair(seg_a)
    b1, b2 = _pair(seg_b)
    a_len = round(((a2[0] - a1[0]) ** 2 + (a2[1] - a1[1]) ** 2) ** 0.5, 3)
    b_len = round(((b2[0] - b1[0]) ** 2 + (b2[1] - b1[1]) ** 2) ** 0.5, 3)

    ax_min, ax_max = sorted((a1[0], a2[0]))
    bx_min, bx_max = sorted((b1[0], b2[0]))
    ay_min, ay_max = sorted((a1[1], a2[1]))
    by_min, by_max = sorted((b1[1], b2[1]))
    x_gap = round(max(0.0, max(bx_min - ax_max, ax_min - bx_max)), 3)
    y_gap = round(max(0.0, max(by_min - ay_max, ay_min - by_max)), 3)

    measured = {
        "a_len_mm": a_len,
        "b_len_mm": b_len,
        "x_gap_mm": x_gap,
        "y_gap_mm": y_gap,
    }

    passed = None
    hit = None
    if expect_mm is not None:
        target = float(expect_mm)
        for key, val in measured.items():
            if abs(val - target) <= 0.05:
                passed, hit = True, key
                break
        if passed is None:
            passed = False

    return {
        "op": "dimension",
        "sketch": sketch_name,
        "created": created,
        "dims": dims,
        "measured": measured,
        "expect_mm": None if expect_mm is None else float(expect_mm),
        "pass": passed,
        "matched": hit,
        "mark": mark,
        "note": ("AutoDimension2 基准线法：垂直线 mark=2（水平基准）+ 水平线 mark=4"
                 "（垂直基准）→ rv=0 生成基准尺寸。一次只出 1 个尺寸；第二个方向的"
                 "尺寸需界面手工补。不要用 AddDimension2 / AddAlongX（会锁死）。"),
    }


def _doc_stem(doc) -> str:
    """零件名（不带扩展名）。FullName 的后缀是 @<零件名>.Part，用来认领尺寸。"""
    try:
        return os.path.splitext(doc_title(doc))[0]
    except Exception:  # noqa: BLE001
        return ""


def _own_dims(doc, dims: list[dict[str, Any]], stem: str | None = None) -> list[dict[str, Any]]:
    """只留属于本文档的尺寸。

    2026-12-09 实测：标注期间 SW 把活动文档切到另一个零件后，
    `GetFirstDisplayDimension` 会吐**别的零件**的尺寸（FullName 后缀写着人家名字），
    拿来算 created 就会虚报一堆"新尺寸"。后缀对不上的一律丢。
    """
    stem = stem or _doc_stem(doc)
    if not stem:
        return dims
    out = []
    for item in dims:
        name = str(item.get("name") or "")
        owner = name.rsplit("@", 1)[-1] if "@" in name else ""
        if owner.endswith(".Part") or owner.endswith(".SLDPRT"):
            if owner.split(".")[0] != stem:
                continue
        out.append(item)
    return out


def _activate_doc(doc, title: str | None = None) -> bool:
    """把目标文档推到前台：显示尺寸链只保证认活动文档。

    2026-12-09 实测坑：`ActivateDoc3` 是 (String Name, Boolean, Int32, Int32&)，
    早先按 `(doc, 0)` 传参一直是失败的（静默 False），所以"打开后激活文档"从没生效过；
    多文档并存时，进/出草图一回车，活动文档就跳回别的零件，尺寸清单跟着串味。
    这里按标题激活并回读校验，成功返回 True。
    """
    try:
        sw = connect()
        want = title or doc_title(doc)
        if not want:
            return False
        cur = _value(sw, "ActiveDoc")
        if cur is not None and doc_title(cur) == want:
            return True
        # 2026-12-13：两处老坑一次修完
        #   ① 原实现直接传 VARIANT 的 errs，gen_py 早期绑定下必抛 TypeError 被吞成 False；
        #   ② 只按标题试一次，工程图标题是「xxx - 图纸1」，ActivateDoc3 未必认。
        # 改走 focus_doc：它按"标题 → 全路径 → 文件名"三个候选各试一轮并回读校验。
        try:
            focus_doc(sw, want)
        except SwError:
            return False
        cur = active_doc_or_none(sw)
        return bool(cur is not None and (same_document(cur, doc) or doc_title(cur) == want))
    except Exception:  # noqa: BLE001
        return False


def iter_display_dimensions(feat, limit: int = 512):
    """只读遍历一个特征挂的显示尺寸（DisplayDimension）。

    2026-12-24 修：原先 `_display_dims` 按 `dd.GetNext3()` 往下走，但本机 SW2024
    的 DisplayDimension.GetNext3 是 None（属性式访问拿到空），链子在第一个尺寸后
    就断了，整份零件只回读到 1 个尺寸。遍历下一条必须用
    `IFeature.GetNextDisplayDimension(当前 DisplayDimension)`；实机在钩形草图
    上验证能完整拿到 D1..D9 共 9 个尺寸。
    """
    try:
        dd = _value(feat, "GetFirstDisplayDimension")
    except Exception:  # noqa: BLE001
        return
    guard = 0
    while dd is not None and guard < limit:
        guard += 1
        yield dd
        nxt = None
        try:
            nxt = _value(feat, "GetNextDisplayDimension", dd)
        except Exception:  # noqa: BLE001
            nxt = None
        if nxt is None:
            # 老路径兜底（部分版本/接口可能仍只暴露 GetNext3）
            try:
                nxt = _value(dd, "GetNext3")
            except Exception:  # noqa: BLE001
                nxt = None
        if nxt is None:
            break
        dd = nxt


def _display_dims(doc, limit: int = 512) -> list[dict[str, Any]]:
    """遍历特征树收集显示尺寸（名 + 值 mm）。

    2026-12-09 修：原来 limit=12，仪表盒底壳那种零件光特征尺寸就 12 个，
    新标出来的 D1@草图1 会被截在窗口外，created 判空 → 工具谎报"没有新增尺寸"。
    同时按 FullName 去重，避免同一尺寸挂多处时重复计数。
    """
    dims: list[dict[str, Any]] = []
    seen: set[str] = set()
    f = _value(doc, "FirstFeature")
    while f is not None and len(dims) < limit:
        for dd in iter_display_dimensions(f, limit=max(1, limit - len(dims))):
            if len(dims) >= limit:
                break
            try:
                dim = _value(dd, "GetDimension2", 0)
                if dim is not None:
                    name = str(dim.FullName)
                    if name and name not in seen:
                        seen.add(name)
                        dims.append({
                            "name": name,
                            "value_mm": round(float(dim.SystemValue) * 1000.0, 3),
                        })
            except Exception:  # noqa: BLE001
                pass
        try:
            f = _value(f, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return dims


def _empty_callout():
    """Select3 的 Callout 参数要 VT_DISPATCH 空值，直接传 None 会类型不匹配。"""
    try:
        import pythoncom
        from win32com.client import VARIANT

        return VARIANT(pythoncom.VT_DISPATCH, None)
    except Exception:  # noqa: BLE001
        return None


def _match_segment(segs, want_endpoints, tol=1e-2):
    """按端点（mm，容差 0.01）匹配草图段：两端点都要对上，端点顺序可反。"""
    want = [(float(p[0]), float(p[1])) for p in want_endpoints]
    if len(want) != 2:
        return None
    w1, w2 = want
    for seg in segs:
        try:
            s, e = _seg_endpoints_mm(seg)
        except Exception:  # noqa: BLE001
            continue

        def near(p, w):
            return abs(p[0] - w[0]) < tol and abs(p[1] - w[1]) < tol

        if (near(s, w1) and near(e, w2)) or (near(s, w2) and near(e, w1)):
            return seg
    return None


def _autodimension_baseline(doc, seg_a, seg_b, sketch: str | None = None) -> dict[str, Any]:
    """社区方案落地：选基准线（竖 mark=2 / 横 mark=4）→ ISketch.AutoDimension2。

    出处：refs/community-plugins/solidworks-automation-skill/scripts/sw_part.py
    的 auto_dimension_sketch。2026-12-09 实测 rv=0、0.03 s 生成 D1@草图1。
    不抛异常，失败用 code 说明（调用方据此回落到只读核对）。
    """
    info: dict[str, Any] = {
        "attempted": True, "ok": False, "return_code": None,
        "code": None, "baseline": None,
    }
    sm = _value(doc, "SketchManager")
    sk = _value(sm, "ActiveSketch")
    entered = sk is None
    if entered:
        # 退出态下 InsertSketch(True) 只有在"选中草图特征"时才进入编辑，
        # 否则会新建一张空草图。所以先选中已有草图特征。
        feat = None
        for _n, kind, f in tree_items(doc):
            if kind == "ProfileFeature":
                if sketch and not (sketch == _n or sketch in _n):
                    continue
                feat = f
                break
        if feat is None:
            info["code"] = "NO_PROFILE_FEATURE"
            return info
        try:
            feat.Select2(False, 0)
        except Exception:  # noqa: BLE001
            pass
        try:
            _value(sm, "InsertSketch", True)  # 进入草图编辑
        except Exception as exc:  # noqa: BLE001
            info["code"] = "ENTER_SKETCH_FAILED:%s" % exc
            return info
        sk = _value(sm, "ActiveSketch")
    if sk is None:
        info["code"] = "SKETCH_NOT_ACTIVE"
        return info

    segs = []
    try:
        segs = list(_value(sk, "GetSketchSegments"))
    except Exception as exc:  # noqa: BLE001
        info["code"] = "SEGMENTS_FAILED:%s" % exc

    vseg = _match_segment(segs, seg_a)
    hseg = _match_segment(segs, seg_b)
    if vseg is not None and _seg_is_horizontal(vseg) is True:
        vseg, hseg = hseg, vseg
    if vseg is None or hseg is None:
        auto_v = auto_h = None
        for seg in segs:
            hor = _seg_is_horizontal(seg)
            if hor is False and auto_v is None:
                auto_v = seg
            elif hor is True and auto_h is None:
                auto_h = seg
        vseg = vseg or auto_v
        hseg = hseg or auto_h
    if vseg is None or hseg is None:
        info["code"] = "NO_BASELINE_PAIR"
        if entered:
            try:
                _value(sm, "InsertSketch", True)
            except Exception:  # noqa: BLE001
                pass
        return info

    clear = _empty_callout()
    _clear_selection(doc)
    ok1 = ok2 = False
    try:
        ok1 = bool(_value(vseg, "Select3", False, 2, clear))
        ok2 = bool(_value(hseg, "Select3", True, 4, clear))
    except Exception as exc:  # noqa: BLE001
        info["code"] = "SELECT3_FAILED:%s" % exc
    try:
        v_pts = _seg_endpoints_mm(vseg)
        h_pts = _seg_endpoints_mm(hseg)
        info["baseline"] = {
            "vertical_mm": [[round(v_pts[0][0], 3), round(v_pts[0][1], 3)],
                            [round(v_pts[1][0], 3), round(v_pts[1][1], 3)]],
            "horizontal_mm": [[round(h_pts[0][0], 3), round(h_pts[0][1], 3)],
                              [round(h_pts[1][0], 3), round(h_pts[1][1], 3)]],
            "selected": [ok1, ok2],
        }
    except Exception:  # noqa: BLE001
        pass

    rv = None
    try:
        rv = int(_value(sk, "AutoDimension2", 1, 1, -1, 1, -1))
    except Exception as exc:  # noqa: BLE001
        info["code"] = "AUTODIM_FAILED:%s" % exc
    info["return_code"] = rv
    try:
        _value(doc, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    _clear_selection(doc)
    if entered:
        try:
            _value(sm, "InsertSketch", True)  # 退出草图
        except Exception:  # noqa: BLE001
            pass
    info["ok"] = rv == 0
    if rv is not None and rv != 0 and info["code"] is None:
        info["code"] = "AUTODIM_RETURN_%s" % rv
    return info


def _select_sketch_segments(doc, endpoints_a, endpoints_b):
    """退出草图后按端点匹配选中两段（Select2：首段非累加、次段累加，v16 路径）。

    返回 (segs_a, segs_b)。
    """
    sm = doc.SketchManager
    try:
        _value(sm, "InsertSketch", True)  # 退出草图（AddDimension2 只认退出态）
    except Exception:  # noqa: BLE001
        pass
    try:
        segs = list(_value(sm.ActiveSketch, "GetSketchSegments"))
    except Exception:  # noqa: BLE001
        segs = []
    want_a = [(float(p[0]), float(p[1])) for p in endpoints_a]
    want_b = [(float(p[0]), float(p[1])) for p in endpoints_b]

    def match(seg, want):
        try:
            sp = _value(seg, "GetStartPoint")
            ep = _value(seg, "GetEndPoint")
            if isinstance(sp, (tuple, list)):
                start = (float(sp[0]) / MM, float(sp[1]) / MM)
            else:
                start = (float(sp.X) / MM, float(sp.Y) / MM)
            if isinstance(ep, (tuple, list)):
                end = (float(ep[0]) / MM, float(ep[1]) / MM)
            else:
                end = (float(ep.X) / MM, float(ep.Y) / MM)
        except Exception:  # noqa: BLE001
            return False
        for w in want:
            if ((abs(start[0] - w[0]) < 1e-2 and abs(start[1] - w[1]) < 1e-2)
                    or (abs(end[0] - w[0]) < 1e-2 and abs(end[1] - w[1]) < 1e-2)):
                return True
        return False

    segs_a = [s for s in segs if match(s, want_a)]
    segs_b = [s for s in segs if match(s, want_b)]
    if segs_a:
        _clear_selection(doc)
        if not _select(segs_a[0]):
            return [], []
    for s in segs_b:
        try:
            if not bool(_value(s, "Select2", True, 0)):
                break
        except Exception:  # noqa: BLE001
            break
    return segs_a, segs_b


def sketch_health(doc) -> dict[str, Any]:
    """逐张顶层草图回读草图门禁三判据的原始事实（只读，T19 切片 A 采集层）。

    2026-12-29 新增，判据见 `sketch_gate`（完全定义 / 无 Fix 关系 / 有驱动尺寸）。
    与 `sw_read.sketch_bounds` 同口径认草图类型与消费关系（子特征链 + HoleWzd 前置
    草图），额外读 GetConstrainedStatus、关系类型号、DrivenState。
    **任一项读不到就置 None**：门禁按 unknown 处理，绝不冒充通过；
    本函数不改模型、不改选择集、不关文档。
    """
    import sw_read  # 延迟导入：sw_read 不反向依赖本模块，放函数内避免导入顺序耦合

    sketch_types = getattr(sw_read, "_SKETCH_TYPES", ("ProfileFeature", "3DProfileFeature"))
    out: dict[str, Any] = {"readable": False, "count": 0, "sketches": []}
    try:
        fm = _value(doc, "FeatureManager")
        feats = list(_value(fm, "GetFeatures", True) or [])
    except Exception as exc:  # noqa: BLE001
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
        return out

    rows = []
    for feat in feats:
        try:
            name = str(_value(feat, "Name"))
        except Exception:  # noqa: BLE001
            continue
        try:
            ftype = str(_value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            ftype = "?"
        rows.append({"name": name, "type": ftype, "feat": feat})

    # 草图 → 消费它的特征名（子特征链）；HoleWzd 的孔位草图紧挨其前一格
    consumers: dict[str, list[str]] = {}
    for idx, row in enumerate(rows):
        try:
            sub = _value(row["feat"], "GetFirstSubFeature")
        except Exception:  # noqa: BLE001
            sub = None
        guard = 0
        while sub is not None and guard < 60:
            guard += 1
            try:
                sub_name = str(_value(sub, "Name"))
                sub_type = str(_value(sub, "GetTypeName2"))
            except Exception:  # noqa: BLE001
                break
            if sub_type in sketch_types:
                consumers.setdefault(sub_name, []).append(row["name"])
            try:
                sub = _value(sub, "GetNextSubFeature")
            except Exception:  # noqa: BLE001
                break
        if row["type"] == "HoleWzd":
            for j in range(idx - 1, -1, -1):
                if rows[j]["type"] in sketch_types:
                    consumers.setdefault(rows[j]["name"], []).append(row["name"])
                    break
                if rows[j]["type"] != "HoleWzd":
                    break

    out["readable"] = True
    for row in rows:
        if row["type"] not in sketch_types:
            continue
        item: dict[str, Any] = {
            "name": row["name"],
            "type": row["type"],
            "consumedBy": consumers.get(row["name"]) or [],
            "orphan": row["name"] not in consumers,
            "constrainedStatus": None,
            "relationCount": None,
            "fixRelationCount": None,
            "dimensionCount": None,
            "drivingDimensionCount": None,
            "referenceDimensionCount": None,
            "readErrors": [],
        }
        try:
            sk = _value(row["feat"], "GetSpecificFeature2")
            raw_status = _value(sk, "GetConstrainedStatus")
            item["constrainedStatus"] = int(raw_status) if raw_status is not None else None
        except Exception as exc:  # noqa: BLE001
            item["readErrors"].append("status: %s: %s" % (type(exc).__name__, exc))
        try:
            sk = _value(row["feat"], "GetSpecificFeature2")
            rm = _value(sk, "RelationManager")
            rels = list(_value(rm, "GetRelations", 0) or [])
            codes: list[int] = []
            for rel in rels:
                raw = _value(rel, "GetRelationType")
                v = raw() if callable(raw) else raw
                if v is None:
                    continue
                try:
                    codes.append(int(v))
                except Exception:  # noqa: BLE001
                    continue
            item["relationCount"] = len(codes)
            import sketch_gate as _sg  # 固定关系码表只维护在 sketch_gate 一处
            item["fixRelationCount"] = sum(1 for c in codes if c in _sg.FIX_RELATION_TYPE_CODES)
        except Exception as exc:  # noqa: BLE001
            item["readErrors"].append("relations: %s: %s" % (type(exc).__name__, exc))
        try:
            dim_count = 0
            driving = 0
            reference = 0
            for dd in iter_display_dimensions(row["feat"]):
                dim = _value(dd, "GetDimension2", 0)
                if dim is None:
                    continue
                dim_count += 1
                try:
                    raw = _value(dim, "DrivenState")
                    if raw is not None and int(raw) == 2:
                        driving += 1
                except Exception:  # noqa: BLE001
                    pass
                try:
                    if bool(_value(dim, "IsReference")):
                        reference += 1
                except Exception:  # noqa: BLE001
                    pass
            item["dimensionCount"] = dim_count
            item["drivingDimensionCount"] = driving
            item["referenceDimensionCount"] = reference
        except Exception as exc:  # noqa: BLE001
            item["readErrors"].append("dimensions: %s: %s" % (type(exc).__name__, exc))
        out["sketches"].append(item)
    out["count"] = len(out["sketches"])
    return out
