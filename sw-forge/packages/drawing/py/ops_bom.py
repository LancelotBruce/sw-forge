# -*- coding: utf-8 -*-
"""BOM 明细表：在工程图上插表（dwg_bom）与读表（dwg_read_bom）。

全部口径来自 2026-12-13 实机探针（work\\probe_bom_api.py + probe_bom_fix*.py），
不是查文档抄的：

  · `IView.InsertBomTable4` 是 10 参，少一个就 `-2147352561 非选择性的参数`；
    返回 BomTableAnnotation（CDispatch），失败返回 None。
  · BomType：PartsOnly=1 / TopLevelOnly=2 / Indented=3。**2 在本机产出空表**
    （RowCount=1、GetComponentsCount=0，两张图纸各复现一次），故默认 1，
    显式传 top 直接拒绝而不是插一张空表。
  · GB 模板 `gb-bom-material.sldbomtbt` 共 8 列：序号/代号/名称/数量/材料/单重/总重/备注，
    其中「材料」列绑定的是**英文** `Material`，「序号/数量/单重/总重」是内置列（customProp 为空）。
  · **表头在最后一行**：数据自下而上，序号 1 紧贴表头上方往上递增，RowCount 含表头。
  · 锚点：gb_a2 图纸格式自带 BOM 锚点，落在 (584.0, 66.0) mm（A2=594×420），
    即右下角标题栏正上方；UseAnchorPoint=True 时 X/Y 被忽略，AnchorType 1/2/3/4 落点相同
    （该格式只定义了一个锚点）。显式坐标时 X/Y 是表格**右边界**与**底边**（2026-12-29 实测；表格向左上方展开）。
  · 读取只能走特征树：`View.GetBomTable()` 恒 None，`Sheet.GetBomTable()` 拿不到行列；
    `BomFeat → GetSpecificFeature2 → GetTableAnnotations → Text2(r,c,True)` 重开工程图后仍稳定。
  · 自动球标：`view.Select2` 在本机不可用，要 `SelectByID2(视图名,"DRAWINGVIEW",...)`；
    且**该图纸必须只有一张 BOM**，否则只生成一个文本为 `*` 的球标。
"""

import os
import sys

# 桥运行态只把 packages/core/py 放上 sys.path；本包拆出的 impl 模块需显式补本目录。
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.append(_HERE)

import sw_com
from sw_forge_runtime import _sw, _target_doc, _need, _abs_path

OPS = {}


def op(cls=None):
    def wrap(func):
        OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
        return func
    if callable(cls):
        return wrap(cls)
    return wrap


def _bom_template_dir():
    """GB 明细表模板目录（不写死盘符）：
    SW_FORGE_BOM_TEMPLATE_DIR > SolidWorks 安装目录\\lang\\chinese-simplified > ProgramData 下各版本。"""
    env = os.environ.get("SW_FORGE_BOM_TEMPLATE_DIR", "").strip()
    if env:
        return os.path.expanduser(os.path.expandvars(env))
    cands = []
    try:
        exe = sw_com._find_sw_exe()
    except Exception:  # noqa: BLE001
        exe = ""
    if exe:
        sw_dir = os.path.dirname(exe)
        cands.append(os.path.join(sw_dir, "lang", "chinese-simplified"))
        cands.append(os.path.join(sw_dir, "lang", "english"))
    root = os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "SOLIDWORKS")
    if os.path.isdir(root):
        for ent in sorted(os.listdir(root), reverse=True):
            d = os.path.join(root, ent, "lang", "chinese-simplified")
            if os.path.isdir(d):
                cands.append(d)
    for d in cands:
        if os.path.isdir(d) and os.path.isfile(os.path.join(d, "gb-bom-material.sldbomtbt")):
            return d
    return cands[0] if cands else ""


def _bom_template_default():
    d = _bom_template_dir()
    return os.path.join(d, "gb-bom-material.sldbomtbt") if d else ""

BOM_TYPES = {
    "parts": 1, "partsonly": 1, "parts_only": 1, "1": 1,
    "top": 2, "toplevelonly": 2, "top_level_only": 2, "2": 2,
    "indented": 3, "3": 3,
}
BOM_TYPE_CN = {1: "仅零件（PartsOnly）", 2: "仅顶层（TopLevelOnly）", 3: "缩进（Indented）"}
ANCHORS = {
    "top_left": 1, "top_left_corner": 1, "1": 1,
    "top_right": 2, "2": 2,
    "bottom_left": 3, "3": 3,
    "bottom_right": 4, "4": 4,
}


def _drawing_doc(sw, args):
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有活动文档；先 sw_forge_open 一张 .SLDDRW")
    if sw_com._doc_type(doc) != sw_com.SW_DOC_DRAWING:
        raise sw_com.SwError(
            "BAD_REQUEST：BOM 表只能插在工程图上（当前是 %s）"
            % sw_com.DOC_TYPE_NAMES.get(sw_com._doc_type(doc), "未知"))
    return doc


def _model_views(drw):
    """图纸里的模型视图（跳过「图纸N」本身）。"""
    out = []
    try:
        v = sw_com._value(drw, "GetFirstView")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while v is not None and guard < 100:
        guard += 1
        try:
            name = str(sw_com._value(v, "Name"))
        except Exception:  # noqa: BLE001
            name = ""
        if name and not name.startswith("图纸"):
            item = {"obj": v, "name": name}
            try:
                item["referenced"] = str(sw_com._value(v, "GetReferencedModelName") or "")
            except Exception:  # noqa: BLE001
                item["referenced"] = ""
            out.append(item)
        try:
            v = sw_com._value(v, "GetNextView")
        except Exception:  # noqa: BLE001
            break
    return out


def _pick_view(drw, wanted):
    views = _model_views(drw)
    if not views:
        raise sw_com.SwError("NO_VIEW：这张图纸没有模型视图，BOM 表必须挂在一个装配体视图上")
    key = str(wanted or "").strip()
    if not key:
        return views[0], views
    for v in views:
        if v["name"] == key:
            return v, views
    for v in views:
        if key.lower() in v["name"].lower():
            return v, views
    raise sw_com.SwError(
        "BAD_REQUEST：找不到视图 %r（当前：%s）"
        % (key, "、".join(v["name"] for v in views)))


def _bom_template(raw):
    given = str(raw or "").strip()
    directory = _bom_template_dir()
    path = _abs_path(given) if given else _bom_template_default()
    if not path or not os.path.isfile(path):
        raise sw_com.SwError(
            "NO_TEMPLATE：BOM 模板不存在 %s（GB 明细表模板在 %s 下叫 gb-bom-material.sldbomtbt；"
            "可传 template 或设 SW_FORGE_BOM_TEMPLATE_DIR 指定）"
            % (path or "（未指定）", directory or r"SolidWorks 安装目录\lang\chinese-simplified"))
    return path


def _bom_type(raw):
    key = str(raw if raw is not None else "parts").strip().lower()
    if key not in BOM_TYPES:
        raise sw_com.SwError(
            "BAD_REQUEST：不认识的 bomType %r。可用：parts / top / indented（或 1 / 2 / 3）" % raw)
    code = BOM_TYPES[key]
    if code == 2:
        raise sw_com.SwError(
            "BOM_TYPE_EMPTY：本机 SolidWorks 2024 的 TopLevelOnly(2) 只会插出一张空表"
            "（只有表头、GetComponentsCount=0，两张图纸各复现一次）。"
            "装配体出 GB 明细表请用 parts（仅零件）；子装配要缩进层级用 indented。")
    return code


def _anchor_code(raw):
    key = str(raw if raw is not None else "bottom_right").strip().lower()
    if key not in ANCHORS:
        raise sw_com.SwError(
            "BAD_REQUEST：不认识的 anchor %r。可用：top_left / top_right / bottom_left / bottom_right" % raw)
    return ANCHORS[key]


def _table_dims(tbl):
    rows = int(sw_com._value(tbl, "RowCount"))
    cols = int(sw_com._value(tbl, "ColumnCount"))
    return rows, cols


def _cell(tbl, r, c):
    for call in (lambda: tbl.Text2(r, c, True),
                 lambda: tbl.DisplayedText2(r, c, True)):
        try:
            got = call()
            return "" if got is None else str(got)
        except Exception:  # noqa: BLE001
            continue
    return ""


def _column_props(tbl, cols):
    out = []
    for c in range(cols):
        item = {"col": c}
        try:
            item["customProp"] = str(tbl.GetColumnCustomProperty(c))
        except Exception:  # noqa: BLE001
            item["customProp"] = None
        out.append(item)
    return out


def _table_position(tbl):
    try:
        ann = sw_com._value(tbl, "GetAnnotation")
        pos = sw_com._value(ann, "GetPosition")
        return [round(float(x) * 1000.0, 2) for x in pos]
    except Exception:  # noqa: BLE001
        return None


def _table_width_mm(tbl, cols):
    """表格总宽（mm）：逐列 GetColumnWidth 求和（库返回值单位 m）。"""
    total = 0.0
    for c in range(int(cols or 0)):
        try:
            w = float(sw_com._value(tbl, "GetColumnWidth", c))
            total += abs(w) * 1000.0
        except Exception:  # noqa: BLE001
            return None
    return round(total, 3)


def _sheet_names(drw):
    try:
        return [str(x) for x in (sw_com._value(drw, "GetSheetNames") or [])]
    except Exception:  # noqa: BLE001
        return []


def _current_sheet(drw):
    """当前图纸名。两种绑定都兜（GetCurrentSheet 时而属性时而方法）。"""
    for getter in (lambda: sw_com._value(drw, "GetCurrentSheet"),
                   lambda: drw.GetCurrentSheet()):
        try:
            sh = getter()
        except Exception:  # noqa: BLE001
            continue
        if sh is None:
            continue
        for attr in ("GetName", "Name"):
            try:
                return str(sw_com._value(sh, attr))
            except Exception:  # noqa: BLE001
                continue
    return None


def _table_sheet(tbl):
    """BOM 表属于哪张图纸。

    探针结论（2026-12-13）：DrSheet 子树里没有 BomFeat、ISheet.GetBomTable 是死对象、
    IView.GetTableAnnotations 也不含 BOM —— 唯一可靠的归属是
    `ITableAnnotation.GetAnnotation().Owner`，OwnerType=1 时它就是 ISheet。
    """
    try:
        ann = sw_com._value(tbl, "GetAnnotation")
        owner = sw_com._value(ann, "Owner")
        if owner is None:
            return None
        return str(sw_com._value(owner, "GetName"))
    except Exception:  # noqa: BLE001
        return None


def _activate_sheet(drw, wanted):
    names = _sheet_names(drw)
    if wanted not in names:
        raise sw_com.SwError(
            "NO_SHEET：没有图纸 %r（现有：%s）。先用 sw_dwg_sheet(action=\"list\") 看图纸名。"
            % (wanted, "、".join(names) or "（读不到）"))
    drw.ActivateSheet(wanted)
    return names


def _is_index_like(text):
    t = str(text or "").strip()
    if not t:
        return False
    try:
        float(t)
        return True
    except ValueError:
        return False


def _read_table(tbl, include_hidden_rows=True):
    """把一张表读成 headers / rows / items，并判定表头在顶行还是底行。"""
    rows, cols = _table_dims(tbl)
    if rows < 1 or cols < 1:
        return {"rowCount": rows, "columnCount": cols, "headers": [], "rows": [],
                "items": [], "headerRow": None, "columns": []}

    first_cell = _cell(tbl, 0, 0)
    last_cell = _cell(tbl, rows - 1, 0)
    first_index_like = _is_index_like(first_cell)
    last_index_like = _is_index_like(last_cell)
    if rows == 1:
        # 只有一行：GB 空表那一行就是表头
        header_at = "bottom" if not first_index_like else "top"
    elif first_index_like and not last_index_like:
        header_at = "bottom"   # 首行是序号、末行是「序号」两个字 → GB 底行表头
    elif (not first_index_like) and last_index_like:
        header_at = "top"
    else:
        header_at = "bottom"
    header_index = rows - 1 if header_at == "bottom" else 0

    headers = [_cell(tbl, header_index, c) for c in range(cols)]
    data = []
    for r in range(rows):
        if r == header_index:
            continue
        data.append([_cell(tbl, r, c) for c in range(cols)])

    index_col = 0
    for i, head in enumerate(headers):
        if str(head).strip() in ("序号", "Item", "ITEM", "ITEM NO.", "项次"):
            index_col = i
            break

    def _key(row):
        try:
            return float(str(row[index_col]).strip())
        except (TypeError, ValueError):
            return float("inf")

    if header_at == "bottom":
        # 底行表头：显示顺序是倒的（序号越大越靠上），按序号升序正过来
        data.sort(key=_key)

    columns = _column_props(tbl, cols)
    for i in range(min(len(headers), len(columns))):
        columns[i]["header"] = headers[i]

    items = []
    for row in data:
        item = {}
        for i, head in enumerate(headers):
            name = str(head).strip() or ("列%d" % i)
            item[name] = row[i] if i < len(row) else ""
            if name == "材料":
                # GB 模板该列底层绑的是英文 Material，给个同名别名方便下游按英文取
                item["material"] = row[i] if i < len(row) else ""
        items.append(item)

    return {
        "rowCount": rows,
        "columnCount": cols,
        "headerRow": header_at,
        "headerIndex": header_index,
        "headers": headers,
        "rows": data,
        "items": items,
        "columns": columns,
    }


def _bom_features(drw):
    """特征树里的全部 BomFeat，带上它们的表注解。"""
    out = []
    try:
        feat = sw_com._value(drw, "FirstFeature")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while feat is not None and guard < 400:
        guard += 1
        try:
            type_name = str(sw_com._value(feat, "GetTypeName2"))
        except Exception:  # noqa: BLE001
            type_name = ""
        if type_name == "BomFeat":
            item = {"name": str(sw_com._value(feat, "Name")), "type": type_name,
                    "annotations": []}
            try:
                spec = sw_com._value(feat, "GetSpecificFeature2")
                anns = sw_com._value(spec, "GetTableAnnotations") or []
                item["annotations"] = list(anns)
            except Exception as exc:  # noqa: BLE001
                item["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
            out.append(item)
        try:
            feat = sw_com._value(feat, "GetNextFeature")
        except Exception:  # noqa: BLE001
            break
    return out


def _insert_bom(view_obj, use_anchor, x_mm, y_mm, anchor_type, bom_type, template,
                hidden=False, indented_numbering=1, detailed_cut_list=False):
    args = (bool(use_anchor), float(x_mm) * sw_com.MM, float(y_mm) * sw_com.MM,
            int(anchor_type), int(bom_type), "", str(template),
            bool(hidden), int(indented_numbering), bool(detailed_cut_list))
    return view_obj.InsertBomTable4(*args)


def _delete_feature(drw, name):
    """删掉刚插的表（空表回滚用）。两条路都试：特征对象 Select2 / SelectByID2。"""
    for feat in _bom_features(drw):
        if feat["name"] != name:
            continue
        try:
            obj = sw_com.find_feature(drw, name) if hasattr(sw_com, "find_feature") else None
        except Exception:  # noqa: BLE001
            obj = None
        selected = False
        if obj is not None:
            try:
                selected = bool(obj.Select2(False, 0))
            except Exception:  # noqa: BLE001
                selected = False
        if not selected:
            selected = sw_com.select_by_id2(drw, name, "BOMFEAT")
        if not selected:
            return False
        try:
            drw.EditDelete()
            return True
        except Exception:  # noqa: BLE001
            return False
    return False


def _auto_balloon(drw, view_name, layout=1):
    """自动球标。前提：该图纸只有一张 BOM（多张时 SW 只给一个 `*` 球标）。"""
    feats = _bom_features(drw)
    if len(feats) > 1:
        raise sw_com.SwError(
            "AUTO_BALLOON_AMBIGUOUS：该图纸有 %d 张 BOM 表，自动球标只会生成一个 `*` 号球标。"
            "先删到只剩一张再开 autoBalloon。" % len(feats))
    sw_com._clear_selection(drw)
    if not sw_com.select_by_id2(drw, view_name, "DRAWINGVIEW"):
        raise sw_com.SwError(
            "SELECT_FAILED：选不中视图 %r。本机 `View.Select2` 不可用，"
            "要靠 SelectByID2(名字, DRAWINGVIEW)；名字对不上就先 sw_dwg_view 看真实视图名。" % view_name)
    opts = sw_com._value(drw, "CreateAutoBalloonOptions")
    if opts is None:
        raise sw_com.SwError("COM_ERROR：CreateAutoBalloonOptions 返回空")
    for attr, val in (("Layout", int(layout)), ("Style", 1), ("Size", 1),
                      ("UpperTextContent", 1), ("LowerTextContent", 0)):
        try:
            setattr(opts, attr, val)
        except Exception:  # noqa: BLE001
            pass
    ret = sw_com._value(drw, "AutoBalloon5", opts)
    balloons = list(ret) if ret is not None else []
    texts = []
    for one in balloons:
        try:
            texts.append(str(sw_com._value(one, "GetText")))
        except Exception:  # noqa: BLE001
            texts.append(None)
    sw_com._clear_selection(drw)
    return {"count": len(balloons), "texts": texts}


@op
def dwg_bom(args):
    """在工程图视图上插 BOM 明细表（默认 GB 模板、右下角锚点、仅零件）。

    坐标口径（2026-12-29 实机实测 A3/gb-bom-material）：`useAnchorPoint=false` 时
    `xMm` 是表格**右边界**、`yMm` 是表格**底边**，表格向左上方展开；不是左下角。
    想让整张表落在 x∈[left, right] 内，应传 `xMm=right` 并按表宽自行反推左边界。
    """
    sw = _sw(args)
    drw = _drawing_doc(sw, args)
    sheet_wanted = str(args.get("sheet") or "").strip()
    if sheet_wanted:
        _activate_sheet(drw, sheet_wanted)
    sheet_now = _current_sheet(drw)
    view, views = _pick_view(drw, args.get("view"))
    bom_type = _bom_type(args.get("bomType"))
    template = _bom_template(args.get("template"))
    use_anchor = bool(args.get("useAnchorPoint", True))
    anchor_type = _anchor_code(args.get("anchor"))
    x_mm = float(args.get("xMm") or 0.0)
    y_mm = float(args.get("yMm") or 0.0)
    corner_raw = str(args.get("anchorCorner") or args.get("anchor_corner")
                     or args.get("xAnchor") or "rightBottom").strip().lower()
    left_bottom = corner_raw in ("leftbottom", "left_bottom", "left", "bottomleft", "bottom_left")
    corner_norm = "leftBottom" if left_bottom else "rightBottom"
    if not use_anchor and (x_mm == 0.0 and y_mm == 0.0):
        raise sw_com.SwError(
            "BAD_REQUEST：useAnchorPoint=false 时要给 xMm / yMm（xMm=表格右边界、yMm=底边，单位 mm）")

    before_names = {f["name"] for f in _bom_features(drw)}
    table = _insert_bom(view["obj"], use_anchor, x_mm, y_mm, anchor_type, bom_type, template)
    if table is None:
        raise sw_com.SwError(
            "BOM_FAILED：InsertBomTable4 返回 None（视图 %s，模板 %s）。"
            "常见原因：视图不是装配体视图、模板不可读、或文档正处在编辑状态。"
            % (view["name"], os.path.basename(template)))

    rows, cols = _table_dims(table)
    table_width_mm = _table_width_mm(table, cols)
    if not use_anchor and left_bottom:
        # xMm 语义是右边界；要按左边界摆放就先量出表宽，删掉临时表再按
        # 右边界 = 左边界 + 表宽 重插，避免让调用方自己猜表宽。
        if table_width_mm is None:
            raise sw_com.SwError("BOM_WIDTH_UNKNOWN：无法读取列宽，不能按左边界自动反推右边界")
        new_names = [f["name"] for f in _bom_features(drw) if f["name"] not in before_names]
        if not new_names or not _delete_feature(drw, new_names[-1]):
            raise sw_com.SwError("BOM_REPLACE_FAILED：按左边界重摆时删不掉临时表 %r"
                                 % (new_names[-1] if new_names else ""))
        x_mm = x_mm + table_width_mm
        table = _insert_bom(view["obj"], use_anchor, x_mm, y_mm, anchor_type, bom_type, template)
        if table is None:
            raise sw_com.SwError("BOM_FAILED：按左边界重摆时 InsertBomTable4 返回 None")
        rows, cols = _table_dims(table)
    info = {
        "ok": True,
        "op": "dwg_bom",
        "drawing": sw_com.doc_title(drw),
        # 表格自己的 Owner 才是最准的（GetCurrentSheet 偶尔读不到）
        "sheet": _table_sheet(table) or sheet_now,
        "sheets": _sheet_names(drw),
        "view": view["name"],
        "views": [v["name"] for v in views],
        "bomType": bom_type,
        "bomTypeName": BOM_TYPE_CN.get(bom_type),
        "template": template,
        "useAnchorPoint": use_anchor,
        "anchor": (str(args.get("anchor") or "bottom_right") if use_anchor else None),
        "atMm": None if use_anchor else [x_mm, y_mm],
        "anchorCorner": None if use_anchor else corner_norm,
        "anchorCornerRequested": None if use_anchor else corner_raw,
        "tableWidthMm": table_width_mm,
        "xLeftMm": round(x_mm - table_width_mm, 3) if (not use_anchor and table_width_mm is not None) else None,
        "rowCount": rows,
        "columnCount": cols,
        "positionMm": _table_position(table),
    }
    try:
        info["components"] = int(table.GetComponentsCount(0))
    except Exception:  # noqa: BLE001
        info["components"] = None
    if use_anchor and info["positionMm"]:
        # 每张图纸格式自带几个 BOM 定位点不一定；新建图纸常常只有一个（还在左上角），
        # 这时 AnchorType 会被忽略。落点明显不是 gb_a2 那套 (584,66) 就给一句提示。
        px, py = info["positionMm"][0], info["positionMm"][1]
        if abs(px - 584.0) > 2.0 or abs(py - 66.0) > 2.0:
            info["anchorNote"] = ("这张图纸的 BOM 锚点在 (%.1f, %.1f) mm，"
                                  "AnchorType=%s 被忽略（该图纸格式只定义了一个定位点）。"
                                  "要固定位置就 useAnchorPoint=false 给 xMm/yMm。"
                                  % (px, py, anchor_type))
    info["headers"] = [_cell(table, rows - 1 if rows > 1 else 0, c) for c in range(cols)]
    info["columns"] = _column_props(table, cols)
    for i in range(min(len(info["headers"]), len(info["columns"]))):
        info["columns"][i]["header"] = info["headers"][i]

    if rows <= 1:
        name = None
        feats = _bom_features(drw)
        if feats:
            name = feats[-1]["name"]
        removed = _delete_feature(drw, name) if name else False
        raise sw_com.SwError(
            "BOM_EMPTY：插出来的表没有任何数据行（rowCount=1，只含表头）。"
            "多半是 BomType 或视图选错；已%s那张空表 %s。"
            % ("尝试删除" if removed else "未能删除", name or "（未拿到特征名）"))

    balloons = None
    if bool(args.get("autoBalloon", False)):
        balloons = _auto_balloon(drw, view["name"], int(args.get("balloonLayout", 1) or 1))
        info["balloons"] = balloons
    return info
    # 2027-01-01 已进行优化 fp=a738ef75


@op
def dwg_balloon(args):
    """手工补一个 BOM 零件序号球标（AutoBalloon5 漏项时用）。

    参数：
      doc/view：目标工程图与视图名（省略 view = 第一个模型视图）
      target：`drawing_pick` 风格的实体选择器（{"index":n} / {"entityId":i} /
              {"pointMm":[x,y],"radiusMm":r} / {"type":"EDGE","index":n}）；
              也可把 index/pointMm/radiusMm/entityId/type 直接放在顶层 args
      posMm：可选球标落点 [x,y]（图纸 mm）；不给由 SolidWorks 自动靠近选中实体
      style/size：球标样式与大小，默认 1/1；upperTextContent 默认 1（BOM 序号）
    返回 {created,text,positionMm,view,entity:{...}}；失败不抛假成功。
    """
    sw = _sw(args)
    drw = _drawing_doc(sw, args)
    view, views = _pick_view(drw, args.get("view"))
    spec = args.get("target") or args.get("selector")
    if spec is None:
        spec = {}
        for k in ("index", "entityId", "pointMm", "radiusMm", "type", "tolMm"):
            if k in args:
                spec[k] = args.get(k)
    if not spec:
        raise sw_com.SwError("BAD_REQUEST：dwg_balloon 需要 target 选择器（index/entityId/pointMm+radiusMm）")
    from sw_drawing_anno import _dwg_target, _activate_view, _select_entity
    _activate_view(drw, view["name"])
    ent, geo = _dwg_target(view["obj"], spec, drw=drw)
    try:
        drw.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    if not _select_entity(ent, False, view["obj"]):
        raise sw_com.SwError("SELECT_FAILED：选不中所给实体，无法补球标")
    if bool(args.get("dryRun")):
        sw_com._clear_selection(drw)
        return {"ok": True, "op": "dwg_balloon", "dryRun": True, "drawing": sw_com.doc_title(drw),
                "view": view["name"], "created": False, "entity": {
                    "type": spec.get("type") or "EDGE", "circle": bool(geo.get("circle")),
                    "radiusMm": geo.get("radiusMm"), "centerMm": geo.get("centerMm"),
                    "ptsMm": geo.get("ptsMm")}}
    ext = sw_com._value(drw, "Extension")
    if ext is None:
        raise sw_com.SwError("COM_ERROR：取不到 ModelDocExtension")
    opts = sw_com._value(ext, "CreateBalloonOptions")
    if opts is None:
        raise sw_com.SwError("COM_ERROR：CreateBalloonOptions 返回空")
    for attr, val in (("Style", int(args.get("style", 1) or 1)),
                      ("Size", int(args.get("size", 1) or 1)),
                      ("UpperTextContent", int(args.get("upperTextContent", 1) or 1)),
                      ("LowerTextContent", 0)):
        try:
            setattr(opts, attr, val)
        except Exception:  # noqa: BLE001
            pass
    ret = sw_com._value(ext, "InsertBOMBalloon2", opts)
    note = None
    if ret is not None and not isinstance(ret, (bool, int, float, str)):
        note = ret
    elif isinstance(ret, (list, tuple)) and ret:
        note = ret[0]
    sw_com._clear_selection(drw)
    if note is None:
        raise sw_com.SwError("BALLOON_FAILED：InsertBOMBalloon2 未返回球标（选中实体可能不属于 BOM 组件）")
    text = None
    for getter in ("GetText", "GetBomBalloonText"):
        try:
            v = sw_com._value(note, getter)
            if v is not None and not isinstance(v, (bool, int, float)):
                text = str(v)
                break
        except Exception:  # noqa: BLE001
            pass
    pos_mm = None
    pos_arg = args.get("posMm") or args.get("positionMm")
    if pos_arg:
        try:
            ann = sw_com._value(note, "GetAnnotation")
            sw_com._value(ann, "SetPosition", float(pos_arg[0]) * 0.001,
                          float(pos_arg[1]) * 0.001, 0.0)
            pos_mm = [float(pos_arg[0]), float(pos_arg[1])]
        except Exception:  # noqa: BLE001
            pos_mm = None
    if pos_mm is None:
        try:
            ann = sw_com._value(note, "GetAnnotation")
            p = sw_com._value(ann, "GetPosition")
            pos_mm = [round(float(x) * 1000.0, 3) for x in p[:2]]
        except Exception:  # noqa: BLE001
            pos_mm = None
    return {"ok": True, "op": "dwg_balloon", "drawing": sw_com.doc_title(drw),
            "view": view["name"], "created": True, "text": text, "positionMm": pos_mm,
            "entity": {"type": spec.get("type") or "EDGE", "circle": bool(geo.get("circle")),
                       "radiusMm": geo.get("radiusMm"), "centerMm": geo.get("centerMm"),
                       "ptsMm": geo.get("ptsMm")}}
    # 2027-01-01 已进行优化 fp=1becc1da


@op
def dwg_read_bom(args):
    """读工程图里的 BOM 表（特征树枚举，不依赖插入时的返回对象）。"""
    sw = _sw(args)
    drw = _drawing_doc(sw, args)
    wanted = str(args.get("feature") or "").strip()
    sheet_wanted = str(args.get("sheet") or "").strip()
    sheets = _sheet_names(drw)
    if sheet_wanted and sheet_wanted not in sheets:
        raise sw_com.SwError(
            "NO_SHEET：没有图纸 %r（现有：%s）" % (sheet_wanted, "、".join(sheets) or "（读不到）"))
    feats = _bom_features(drw)
    if wanted:
        feats = [f for f in feats if f["name"] == wanted or wanted.lower() in f["name"].lower()]
        if not feats:
            raise sw_com.SwError("NO_BOM：这张图纸里没有匹配 %r 的 BOM 表" % wanted)

    tables = []
    skipped = []
    for feat in feats:
        for ann in feat.get("annotations") or []:
            owner = _table_sheet(ann)
            if sheet_wanted and owner != sheet_wanted:
                skipped.append({"featureName": feat["name"], "sheet": owner})
                continue
            data = _read_table(ann)
            data["featureName"] = feat["name"]
            data["sheet"] = owner
            data["positionMm"] = _table_position(ann)
            try:
                data["components"] = int(ann.GetComponentsCount(0))
            except Exception:  # noqa: BLE001
                data["components"] = None
            tables.append(data)

    if not tables:
        if sheet_wanted:
            raise sw_com.SwError(
                "NO_BOM：图纸 %r 上没有 BOM 表（跳过 %d 张属于别的图纸：%s）。"
                "先用 sw_dwg_bom(sheet=%r) 在这张图纸上插一张。"
                % (sheet_wanted, len(skipped),
                   "、".join("%s@%s" % (s["featureName"], s["sheet"]) for s in skipped) or "无",
                   sheet_wanted))
        raise sw_com.SwError(
            "NO_BOM：这张图纸里没有 BOM 表（BomFeat 特征 0 个）。先用 sw_dwg_bom 插一张。")

    return {
        "ok": True,
        "op": "dwg_read_bom",
        "drawing": sw_com.doc_title(drw),
        "sheet": _current_sheet(drw),
        "sheetFilter": sheet_wanted or None,
        "count": len(tables),
        "tables": tables,
        "skipped": skipped,
        "sheets": sheets,
        "views": [v["name"] for v in _model_views(drw)],
    }
