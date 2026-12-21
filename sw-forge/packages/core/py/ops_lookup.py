# -*- coding: utf-8 -*-
"""
lookup_api —— SolidWorks API 离线查证（D7 / M5）。

只读两类本机资料，不启动 SolidWorks、不发网络请求、不自动安装依赖：
  1. 仓库随附的 docs/api-index.json（SW2024 接口 1012 个 / 方法 16319 个）
  2. 本机 SolidWorks 安装目录下的 *.tlb 类型库（含 swmotionstudy.tlb、swconst.tlb 枚举常量）

用法：
  - interface + member：按接口/成员精确查签名或枚举常量值
  - interface：列该接口的成员（按 limit 截断，并给出总数）
  - member：跨接口查同名成员（多个命中时标 ambiguous，不猜）
  - query：按英文关键词或中文任务描述搜候选（返回 top N，多候选时明确提示）

口径：类型库里"有定义"不等于"本机运行已验证"；签名偏差见 docs/SW2024-API-MAP.md。
"""

from __future__ import annotations

import difflib
import json
import os
import re
from pathlib import Path

import paths

OPS = {}

_MAX_LIMIT = 20
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ASCII_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z]+|[0-9]+")

_INDEX_CACHE = {"path": "", "mtime": None, "data": None}
_TLB_DIR_CACHE = {"dir": None, "checked": False}

_TLB_FILES = (
    "sldworks.tlb",
    "swmotionstudy.tlb",
    "swconst.tlb",
    "swpublished.tlb",
    "SWRoutingLib.tlb",
    "swdimxpert.tlb",
    "swcommands.tlb",
)

_SKIP_TLB_METHODS = {
    "queryinterface", "addref", "release",
    "gettypeinfocount", "gettypeinfo", "getidsofnames", "invoke",
}

_VT_PRIMITIVES = {
    0: "Empty", 1: "Null", 2: "Int16", 3: "Int32", 4: "Single", 5: "Double",
    6: "Currency", 7: "Date", 8: "String", 9: "Object", 10: "Int32", 11: "Boolean",
    12: "Variant", 13: "Object", 14: "Decimal", 16: "Byte", 17: "Byte",
    18: "UInt16", 19: "UInt32", 20: "Int64", 21: "UInt64", 22: "Int32",
    23: "UInt32", 24: "Void", 25: "Int32",
}

_STOPWORDS = {"the", "a", "an", "of", "to", "for", "and", "or", "in", "on", "with",
              "api", "solidworks", "sw", "how", "do", "i", "howto"}

# 中文任务词 → 英文 API 关键词（覆盖常用建模/装配/出图动作）。
_GENERIC_TOKENS = {
    "create", "new", "get", "set", "add", "insert", "delete", "remove",
    "update", "query", "list", "select", "run", "calculate", "modify", "validate", "check",
}

_ZH_ALIASES = {
    # 高频整句优先（避免泛词把无关方法顶上来）
    "合并实体": "insertcombinefeature combine",
    "旋转马达": "createdefinition constantspeedmotor motor",
    "线性马达": "createdefinition distancemotor motor",
    "马达定义": "createdefinition createfeature motor",
    "测量间隙": "measure gap clearance distance",
    "测量角度": "measure angle",
    "质量属性": "massproperties mass properties",
    "另存为": "saveas",
    "爆炸视图": "explode",
    "合并": "combine", "布尔": "combine boolean", "并集": "add combine", "差集": "subtract combine",
    "交集": "common intersect combine", "插入": "insert add", "添加": "add insert",
    "创建": "create new", "新建": "new create", "获取": "get", "读取": "get",
    "设置": "set", "修改": "set modify", "删除": "delete remove", "移除": "remove delete",
    "列出": "get list", "查询": "get query", "校验": "validate check", "验证": "validate check",
    "运行": "run calculate", "拉伸切除": "featurecut cutextrude",
    "拉伸": "featureextrusion extrude", "凸台": "featureextrusion extrude",
    "切除": "featurecut cutextrude", "旋转": "revolve rotate", "扫描": "sweep", "放样": "loft",
    "圆角": "featurefillet fillet", "倒角": "featurechamfer chamfer", "抽壳": "featureshell shell",
    "拔模": "draft",
    "镜像": "mirror", "阵列": "pattern", "孔": "hole", "异型孔": "hole wizard holewizard",
    "螺纹": "thread", "草图": "sketch", "尺寸": "dimension", "工程图": "drawing",
    "图纸": "drawing", "视图": "view", "标注": "annotation dimension", "明细表": "bom",
    "装配": "assembly", "组件": "component", "配合": "mate", "移动": "move",
    "爆炸": "explode", "替换": "replace", "干涉": "interference", "质量": "mass massproperty",
    "测量": "measure", "材料": "material", "属性": "customproperty customproperties",
    "配置": "configuration", "方程式": "equation", "参数": "parameter", "保存": "save",
    "另存": "saveas save", "打开": "open", "关闭": "close", "新建": "new",
    "新建文档": "newdocument", "导出": "export saveas", "导入": "import loadfile",
    "马达": "motor", "电机": "motor", "运动算例": "motionstudy motion", "运动": "motion motionstudy",
    "结果": "result results", "计算": "calculate", "自检": "validate", "特征": "feature",
    "实体": "body", "面": "face", "边": "edge", "选择": "select selection",
    "间隙": "gap clearance distance", "角度": "angle", "定义": "definition",
    "模型": "model", "文档": "document", "钣金": "sheetmetal", "法兰": "flange",
    "展开": "flatten unfold", "曲面": "surface", "加厚": "thicken", "缝合": "knit sew",
    "填充": "fill", "基准面": "refplane plane", "轴": "axis", "坐标": "transform point",
    "重建": "rebuild", "刷新": "rebuild", "配置属性": "configuration",
    "关系": "relation", "父子": "parent child", "依赖": "dependency", "压缩": "suppress",
    "解除压缩": "unsuppress", "改名": "rename", "删除": "delete remove", "自增": "increment",
}


def op(func):
    OPS[func.__name__] = func
    return func


def _bad(message):
    import sw_com
    raise sw_com.SwError("BAD_REQUEST：" + message)


def _limit(args):
    raw = args.get("limit")
    if raw in (None, ""):
        return 10
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 10
    return max(1, min(_MAX_LIMIT, value))


def _clean_ident(value, label):
    text = str(value or "").strip()
    if not text:
        return ""
    if not _IDENT_RE.fullmatch(text):
        _bad("%s 必须是不含空格的 ASCII 接口/成员名（收到 %r）" % (label, text[:60]))
    return text


# ---------------------------------------------------------------- 离线索引

def _index_candidates():
    raw = os.environ.get("SW_FORGE_API_INDEX", "").strip()
    if raw:
        yield Path(raw).expanduser()
    try:
        yield Path(paths.home_dir()) / "docs" / "api-index.json"
    except Exception:  # noqa: BLE001
        pass
    yield Path(__file__).resolve().parent / "api-index.json"
    try:
        yield Path(paths.work_dir()) / "api-index.json"
    except Exception:  # noqa: BLE001
        pass


def _load_index():
    for path in _index_candidates():
        try:
            if not path.is_file():
                continue
            mtime = path.stat().st_mtime
            if (_INDEX_CACHE["path"] == str(path) and _INDEX_CACHE["mtime"] == mtime
                    and _INDEX_CACHE["data"] is not None):
                return _INDEX_CACHE["data"]
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, list):
                continue
            ifaces = {}
            records = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                iname = str(item.get("interface") or "").strip()
                if not iname:
                    continue
                methods = []
                for m in item.get("methods") or []:
                    if not isinstance(m, dict):
                        continue
                    name = str(m.get("name") or "").strip()
                    if not name:
                        continue
                    returns = str(m.get("returns") or "")
                    params = [str(p) for p in (m.get("params") or [])]
                    row = {"name": name, "returns": returns, "params": params, "kind": "method"}
                    methods.append(row)
                    records.append((iname, name, returns, params, iname.casefold(),
                                    name.casefold(), " ".join(params).casefold()))
                ifaces[iname.casefold()] = {"interface": iname, "methods": methods}
            data = {"path": str(path), "source": "docs/api-index.json",
                    "version": "SW2024", "interfaces": ifaces, "records": records}
            _INDEX_CACHE.update({"path": str(path), "mtime": mtime, "data": data})
            return data
        except Exception:  # noqa: BLE001
            continue
    return None


# ---------------------------------------------------------------- 本机类型库

def _tlb_dir():
    if _TLB_DIR_CACHE["checked"]:
        return _TLB_DIR_CACHE["dir"]
    _TLB_DIR_CACHE["checked"] = True
    found = None
    raw = os.environ.get("SW_TLB_DIR", "").strip()
    candidates = []
    if raw:
        candidates.append(Path(raw).expanduser())
    sw_exe = os.environ.get("SW_EXE", "").strip()
    if not sw_exe:
        try:
            sw_exe = paths.sw_exe()
        except Exception:  # noqa: BLE001
            sw_exe = ""
    if sw_exe:
        candidates.append(Path(sw_exe).expanduser().parent)
    try:
        import sw_com
        detected = sw_com._find_sw_exe()
        if detected:
            candidates.append(Path(detected).parent)
    except Exception:  # noqa: BLE001
        pass
    for directory in candidates:
        try:
            if (directory / "sldworks.tlb").is_file() or (directory / "swconst.tlb").is_file():
                found = directory
                break
        except OSError:
            continue
    _TLB_DIR_CACHE["dir"] = found
    return found


def _tlb_paths():
    directory = _tlb_dir()
    if not directory:
        return []
    out = []
    for name in _TLB_FILES:
        path = directory / name
        if path.is_file() and str(path) not in out:
            out.append(path)
    return out


def _tdesc_type(info, tdesc, depth=0):
    if depth > 6:
        return "Object"
    try:
        import pythoncom  # type: ignore
    except Exception:  # noqa: BLE001
        return "Object"
    if isinstance(tdesc, tuple):
        if not tdesc:
            return "Object"
        vt = tdesc[0]
        rest = tdesc[1] if len(tdesc) > 1 else None
    else:
        vt = tdesc
        rest = None
    if isinstance(vt, tuple):
        return _tdesc_type(info, vt, depth + 1)
    if vt == getattr(pythoncom, "VT_PTR", 26):
        if isinstance(rest, tuple):
            return _tdesc_type(info, rest, depth + 1)
        if isinstance(rest, int):
            return _VT_PRIMITIVES.get(rest, "Pointer")
        return "Pointer"
    if vt == getattr(pythoncom, "VT_USERDEFINED", 29):
        idx = rest[1] if isinstance(rest, (tuple, list)) and len(rest) > 1 else rest
        try:
            return str(info.GetRefTypeInfo(idx).GetDocumentation(-1)[0] or "Object")
        except Exception:  # noqa: BLE001
            return "Object"
    if vt == getattr(pythoncom, "VT_SAFEARRAY", 27):
        inner = _tdesc_type(info, rest, depth + 1) if rest is not None else "Variant"
        return "SafeArray<%s>" % inner
    if vt == getattr(pythoncom, "VT_CARRAY", 28):
        return "Array"
    return _VT_PRIMITIVES.get(vt, "VT_%s" % vt)


def _tlb_read(interface, member=None):
    """在类型库里找 interface（及 member）。返回 (result, notes)。"""
    paths_ = _tlb_paths()
    if not paths_:
        return None, ["未找到本机 SolidWorks 类型库（可用 SW_TLB_DIR 指定目录）"]
    try:
        import pythoncom  # type: ignore
    except Exception:  # noqa: BLE001
        return None, ["pywin32 未安装，无法读取本机 .tlb 类型库"]
    want_iface = interface.casefold()
    want_member = member.casefold() if member else None
    notes = []
    pythoncom.CoInitialize()
    try:
        for path in paths_:
            try:
                lib = pythoncom.LoadTypeLib(str(path))
            except Exception:  # noqa: BLE001
                continue
            for index in range(lib.GetTypeInfoCount()):
                try:
                    name = str(lib.GetDocumentation(index)[0] or "")
                except Exception:  # noqa: BLE001
                    continue
                if name.casefold() != want_iface:
                    continue
                info = lib.GetTypeInfo(index)
                attr = info.GetTypeAttr()
                decls = []
                for i in range(attr.cFuncs):
                    try:
                        desc = info.GetFuncDesc(i)
                        names = info.GetNames(desc.memid)
                    except Exception:  # noqa: BLE001
                        continue
                    if not names:
                        continue
                    mname = str(names[0] or "")
                    if mname.casefold() in _SKIP_TLB_METHODS:
                        continue
                    if want_member is not None and mname.casefold() != want_member:
                        continue
                    params = []
                    for pos, arg in enumerate(desc.args):
                        flags = int(arg[1]) if len(arg) > 1 and arg[1] is not None else 0
                        pname = str(names[pos + 1]) if len(names) > pos + 1 else "arg%d" % pos
                        ptype = _tdesc_type(info, arg[0])
                        params.append("%s %s" % (ptype, pname))
                    decls.append({
                        "name": mname,
                        "returns": _tdesc_type(info, desc.rettype),
                        "params": params,
                        "kind": "method",
                        "optional": int(getattr(desc, "cParamsOpt", 0) or 0),
                        "source": path.name,
                    })
                for i in range(attr.cVars):
                    try:
                        desc = info.GetVarDesc(i)
                        names = info.GetNames(desc.memid)
                    except Exception:  # noqa: BLE001
                        continue
                    if not names:
                        continue
                    mname = str(names[0] or "")
                    if want_member is not None and mname.casefold() != want_member:
                        continue
                    decls.append({
                        "name": mname,
                        "kind": "constant",
                        "value": desc.value,
                        "source": path.name,
                    })
                # 接口名唯一：一旦命中就按这个库给结论（成员没命中也不再去别的库碰运气）。
                return {
                    "interface": name,
                    "interface_found": True,
                    "member_found": bool(decls) if want_member is not None else True,
                    "declarations": decls,
                    "source": path.name,
                    "version": "local_tlb",
                }, notes
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:  # noqa: BLE001
            pass
    return {"interface": interface, "interface_found": False, "member_found": False,
            "declarations": [], "source": "", "version": "local_tlb"}, notes


def _tlb_extra_records(index):
    """类型库里有、api-index 里没有的接口（例如 swmotionstudy.tlb）补成搜索记录。"""
    paths_ = _tlb_paths()
    if not paths_:
        return []
    try:
        import pythoncom  # type: ignore
    except Exception:  # noqa: BLE001
        return []
    seen = set(index["interfaces"].keys()) if index else set()
    out = []
    pythoncom.CoInitialize()
    try:
        for path in paths_:
            # api-index 已覆盖 sldworks.tlb 的全部接口；swconst.tlb 只有枚举，不参与方法搜索。
            if index is not None and path.name.lower() in ("sldworks.tlb", "swconst.tlb"):
                continue
            try:
                lib = pythoncom.LoadTypeLib(str(path))
            except Exception:  # noqa: BLE001
                continue
            for idx in range(lib.GetTypeInfoCount()):
                try:
                    iname = str(lib.GetDocumentation(idx)[0] or "")
                except Exception:  # noqa: BLE001
                    continue
                low = iname.casefold()
                if not iname or low in seen:
                    continue
                try:
                    info = lib.GetTypeInfo(idx)
                    attr = info.GetTypeAttr()
                except Exception:  # noqa: BLE001
                    continue
                if not attr.cFuncs:
                    continue
                seen.add(low)
                for i in range(attr.cFuncs):
                    try:
                        desc = info.GetFuncDesc(i)
                        names = info.GetNames(desc.memid)
                    except Exception:  # noqa: BLE001
                        continue
                    if not names:
                        continue
                    mname = str(names[0] or "")
                    if mname.casefold() in _SKIP_TLB_METHODS:
                        continue
                    params = []
                    for pos, arg in enumerate(desc.args):
                        pname = str(names[pos + 1]) if len(names) > pos + 1 else "arg%d" % pos
                        params.append("%s %s" % (_tdesc_type(info, arg[0]), pname))
                    returns = _tdesc_type(info, desc.rettype)
                    out.append((iname, mname, returns, params, low, mname.casefold(),
                                " ".join(params).casefold(), path.name))
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:  # noqa: BLE001
            pass
    return out


# ---------------------------------------------------------------- 搜索

def _query_tokens(query):
    tokens = []

    def add(value):
        value = str(value or "").strip().lower()
        if value and value not in tokens:
            tokens.append(value)

    raw_words = _ASCII_WORD_RE.findall(query)
    for word in raw_words:
        add(word)
        parts = _CAMEL_RE.findall(word)
        if len(parts) > 1:
            for part in parts:
                add(part)
    for zh, aliases in _ZH_ALIASES.items():
        if zh in query:
            for word in aliases.split():
                add(word)
    # 去掉纯停用词（若全部都是停用词则保留原文词）
    useful = [t for t in tokens if t not in _STOPWORDS]
    return useful or tokens


def _search(query, limit, index, interface_filter=""):
    tokens = _query_tokens(query)
    q_lower = query.strip().casefold()
    iface_filter_l = interface_filter.casefold() if interface_filter else ""
    records = []
    if index:
        for iname, name, returns, params, il, ml, pl in index["records"]:
            records.append((iname, name, returns, params, il, ml, pl, index["source"]))
    records.extend(_tlb_extra_records(index))

    scored = []
    for iname, name, returns, params, il, ml, pl, source in records:
        if iface_filter_l and il != iface_filter_l:
            continue
        score = 0
        if q_lower and (q_lower == ml or q_lower == il or q_lower == (il + "." + ml)):
            score += 1000
        matched = 0
        for idx, tok in enumerate(tokens):
            # 泛动词（create/get/set…）降权；靠前的词（整句/核心名词）略加权，
            # 让「拉伸切除」优先命中 FeatureCut 而不是所有含 extrude 的方法。
            member_weight = 18 if tok in _GENERIC_TOKENS else 35
            if idx == 0:
                member_weight += 12
            if tok in ml:
                score += member_weight
                matched += 1
            elif tok in il:
                score += 8
                matched += 1
            elif tok in pl:
                score += 3
                matched += 1
        if matched == 0:
            continue
        score += (matched - 1) * 6
        if name.casefold() in ("queryinterface", "addref", "release"):
            continue
        if "Events" in iname or iname.startswith("D"):
            score -= 20
        if score < 4:
            continue
        scored.append((score, iname, name, returns, params, source))
    scored.sort(key=lambda row: (-row[0], row[1], row[2]))
    top = scored[:limit]
    candidates = [{
        "interface": r[1], "member": r[2], "returns": r[3], "params": r[4],
        "score": r[0], "source": r[5], "kind": "method",
    } for r in top]
    ambiguous = len(candidates) > 1 and (candidates[0]["score"] - candidates[1]["score"]) <= 5
    return {
        "tokens": tokens, "candidates": candidates, "total": len(scored),
        "ambiguous": ambiguous,
    }


def _interface_suggestions(index, name, limit=5):
    if not index:
        return []
    names = [item["interface"] for item in index["interfaces"].values()]
    low = name.casefold()
    contains = [n for n in names if low in n.casefold()]
    fuzzy = difflib.get_close_matches(name, names, n=limit, cutoff=0.55)
    out = []
    for n in contains + fuzzy:
        if n not in out:
            out.append(n)
    return out[:limit]


# ---------------------------------------------------------------- op

@op
def lookup_api(args):
    """离线查证 SolidWorks API 签名/常量：interface+member 精确查，或 query 任务关键词搜索。"""
    args = args or {}
    interface = _clean_ident(args.get("interface"), "interface")
    member = _clean_ident(args.get("member"), "member")
    query = str(args.get("query") or "").strip()
    if len(query) > 200:
        _bad("query 过长（最多 200 字符）")
    limit = _limit(args)
    if not interface and not member and not query:
        _bad("至少提供 query，或 interface / member 之一")

    index = _load_index()
    notes = []
    if index is None:
        notes.append("未找到可读的 docs/api-index.json，仅使用本机类型库")
    else:
        notes.append("仅离线查证签名/常量，不代表本机运行已验证；本机实测偏差见 docs/SW2024-API-MAP.md")

    # 1) interface + member / interface+query
    if interface:
        idx_item = index["interfaces"].get(interface.casefold()) if index else None
        if query and not member:
            if not idx_item:
                tlb_res, tlb_notes = _tlb_read(interface, None)
                notes.extend(tlb_notes)
                if not tlb_res or not tlb_res.get("interface_found"):
                    return {"ok": True, "mode": "search", "query": query, "interface": interface,
                            "found": False, "candidates": [], "total": 0, "ambiguous": False,
                            "source": "", "offline": True,
                            "suggestions": _interface_suggestions(index, interface),
                            "interface_found": False, "notes": notes}
            res = _search(query, limit, index, interface_filter=interface)
            return {"ok": True, "mode": "search", "query": query, "interface": interface,
                    "found": bool(res["candidates"]), "candidates": res["candidates"],
                    "total": res["total"], "ambiguous": res["ambiguous"], "tokens": res["tokens"],
                    "source": index["source"] if index and idx_item else "local_tlb",
                    "interface_found": True, "offline": True, "notes": notes}

        if member:
            decls = []
            source = ""
            version = ""
            interface_found = False
            member_found = False
            if idx_item:
                interface_found = True
                for m in idx_item["methods"]:
                    if m["name"].casefold() == member.casefold():
                        decls.append({"name": m["name"], "returns": m["returns"],
                                      "params": m["params"], "kind": "method"})
                if decls:
                    source = index["source"]
                    version = index["version"]
                    member_found = True
            if not member_found:
                tlb_res, tlb_notes = _tlb_read(interface, member)
                notes.extend(tlb_notes)
                if tlb_res and tlb_res.get("interface_found"):
                    interface_found = True
                    if tlb_res.get("member_found"):
                        decls = tlb_res["declarations"]
                        source = "local_tlb"
                        version = tlb_res.get("version", "local_tlb")
                        member_found = True
            if member_found:
                for d in decls:
                    d.setdefault("kind", "method")
                return {"ok": True, "mode": "exact", "interface": idx_item["interface"] if idx_item else interface,
                        "member": member, "found": True, "interface_found": True,
                        "member_found": True, "declarations": decls, "source": source,
                        "version": version, "runtime_verified": False, "offline": True, "notes": notes}
            suggestions = []
            if idx_item:
                names = [m["name"] for m in idx_item["methods"]]
                low = member.casefold()
                suggestions = [n for n in names if low in n.casefold()][:5]
                if not suggestions:
                    suggestions = difflib.get_close_matches(member, names, n=5, cutoff=0.55)
            if not interface_found:
                iface_suggestions = _interface_suggestions(index, interface)
            else:
                iface_suggestions = []
            return {"ok": True, "mode": "exact",
                    "interface": idx_item["interface"] if idx_item else interface,
                    "member": member, "found": False, "interface_found": interface_found,
                    "member_found": False, "declarations": [], "source": source or "",
                    "version": version or "", "runtime_verified": False, "offline": True,
                    "member_suggestions": suggestions,
                    "interface_suggestions": iface_suggestions, "notes": notes}

        # interface only
        decls = []
        total = 0
        source = ""
        version = ""
        if idx_item:
            total = len(idx_item["methods"])
            decls = [dict(m, kind="method") for m in idx_item["methods"][:limit]]
            source = index["source"]
            version = index["version"]
        else:
            tlb_res, tlb_notes = _tlb_read(interface, None)
            notes.extend(tlb_notes)
            if not tlb_res or not tlb_res.get("interface_found"):
                return {"ok": True, "mode": "interface", "interface": interface, "found": False,
                        "interface_found": False, "declarations": [], "total": 0,
                        "source": "", "offline": True,
                        "interface_suggestions": _interface_suggestions(index, interface),
                        "notes": notes}
            all_decls = tlb_res["declarations"]
            total = len(all_decls)
            decls = all_decls[:limit]
            source = "local_tlb"
            version = tlb_res.get("version", "local_tlb")
        return {"ok": True, "mode": "interface", "interface": idx_item["interface"] if idx_item else interface,
                "found": True, "interface_found": True, "declarations": decls, "total": total,
                "truncated": total > len(decls), "source": source, "version": version,
                "runtime_verified": False, "offline": True, "notes": notes}

    # 2) member only
    if member and not query:
        exact = []
        fuzzy = []
        if index:
            want = member.casefold()
            for iname, name, returns, params, il, ml, pl in index["records"]:
                if ml == want:
                    exact.append({"interface": iname, "member": name, "returns": returns,
                                  "params": params, "kind": "method", "source": index["source"]})
                elif want in ml:
                    fuzzy.append({"interface": iname, "member": name, "returns": returns,
                                  "params": params, "kind": "method", "source": index["source"]})
        rows = exact or fuzzy
        candidates = rows[:limit]
        return {"ok": True, "mode": "member", "member": member, "found": bool(candidates),
                "candidates": candidates, "total": len(rows),
                "ambiguous": len(candidates) > 1 or (bool(candidates) and not exact),
                "source": index["source"] if index and candidates else "",
                "runtime_verified": False, "offline": True, "notes": notes}

    # 3) query search
    res = _search(query, limit, index)
    return {"ok": True, "mode": "search", "query": query, "found": bool(res["candidates"]),
            "candidates": res["candidates"], "total": res["total"],
            "ambiguous": res["ambiguous"], "tokens": res["tokens"],
            "source": index["source"] if index else "local_tlb",
            "runtime_verified": False, "offline": True, "notes": notes}