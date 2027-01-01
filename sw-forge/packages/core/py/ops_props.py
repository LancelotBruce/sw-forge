# -*- coding: utf-8 -*-
"""自定义属性与材料 op：get_props / set_props / material / materials。

从 ops_doc.py 按职责拆出；对外 op 名与参数保持不变。
"""

import os

import sw_com
from sw_forge_runtime import _sw, _target_doc
from doc_helpers import make_op_registry
import material_impl

OPS, op = make_op_registry()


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

def _prop_names(value):
    """把 names 参数归一化为非空字符串列表（兼容只传单个名字）。"""
    names = value or []
    if isinstance(names, str):
        names = [names]
    return [str(n) for n in names if str(n).strip()]


def _prop_entry(cpm, row, want_resolved):
    """构造一条属性回执；求值模式下补 resolvedValue / isLink。"""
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
    return entry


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
    wanted = _prop_names(args.get("names"))

    cpm = sw_com.custom_props_manager(doc, config)
    rows = sw_com.custom_props_list(cpm)
    wanted_set = set(wanted)
    items = [
        _prop_entry(cpm, row, want_resolved)
        for row in rows
        if not wanted_set or row["name"] in wanted_set
    ]
    if not include_empty:
        items = [i for i in items if i["value"].strip() != "" or i["isLink"]]

    seen = {i["name"] for i in items}
    missing = [n for n in wanted if n not in seen]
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
    # 2027-01-01 已进行优化 fp=e3aa947e


def _prop_batches(args):
    """校验并取出三批写操作参数；三类至少给一个。"""
    props = args.get("props") or {}
    typed = args.get("propsTyped") or []
    deletes = args.get("delete") or []
    if isinstance(props, str) or isinstance(typed, str) or isinstance(deletes, str):
        raise sw_com.SwError("BAD_REQUEST：props 要字典、propsTyped / delete 要数组")
    if not props and not typed and not deletes:
        raise sw_com.SwError("BAD_REQUEST：props / propsTyped / delete 至少要给一个")
    return props, typed, deletes


def _prop_result_item(name, action, code, ftype=None, value=None, note=None):
    """单条 Add3/Delete2 的逐项回执与错误说明。"""
    item = {"name": str(name), "action": action, "ok": code == 0, "code": code}
    if ftype is not None:
        item["type"] = ftype
    if value is not None:
        item["value"] = value
    if note:
        item["note"] = note
    if code == 1:
        if action == "set":
            item["error"] = ("值型或类型不被接受（Add3=1）。数字只收整数，小数要用 double，"
                             "是否型要传 \"Yes\"/\"No\"")
        else:
            item["error"] = "属性不存在（Delete2=1）"
    elif code == 2:
        item["error"] = "属性已存在且 overwrite=false（Add3=2）"
    elif code != 0:
        item["error"] = "%s 返回 %s" % ("Add3" if action == "set" else "Delete2", code)
    return item


def _prepare_typed_prop(spec):
    """把 propsTyped 的一项归一化成 (name, ftype, payload, note)。"""
    if not isinstance(spec, dict) or not str(spec.get("name") or "").strip():
        raise sw_com.SwError("BAD_REQUEST：propsTyped 每项必须是 {name, value, type}")
    ftype = _prop_type_from_arg(spec.get("type"))
    payload = spec.get("value")
    if ftype == sw_com.PROP_TYPE_YESNO and isinstance(payload, bool):
        payload = "Yes" if payload else "No"
    pnote = None
    if ftype == sw_com.PROP_TYPE_TEXT:
        payload, pnote = _prop_text(payload)
    return spec["name"], ftype, payload, pnote


@op
def set_props(args):
    """写 / 删自定义属性（批量）。逐条回执，Add3、Delete2 的码原样带回来。

    不按"整体 ok"报成功：Add3 静默失败是不抛异常的，批量写完不看逐条码等于没写。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    config = str(args.get("config") or "")
    overwrite = bool(args.get("overwrite", True))
    props, typed, deletes = _prop_batches(args)

    cpm = sw_com.custom_props_manager(doc, config)
    results = []
    for name, value in props.items():
        ftype, payload, note = _prop_type_of(value)
        code = sw_com.custom_prop_add(cpm, name, payload, ftype, overwrite)
        results.append(_prop_result_item(name, "set", code, ftype, payload, note))

    for spec in typed:
        name, ftype, payload, pnote = _prepare_typed_prop(spec)
        code = sw_com.custom_prop_add(cpm, name, payload, ftype, overwrite)
        results.append(_prop_result_item(name, "set", code, ftype, payload, pnote))

    for name in deletes:
        code = sw_com.custom_prop_delete(cpm, name)
        results.append(_prop_result_item(name, "delete", code))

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
    # 2027-01-01 已进行优化 fp=d761ffa2


_MATERIAL_ALIAS_CLI_KEYS = ("database", "list_all")

_ASH_STEEL_TARGET = "AISI 1045 Steel, cold drawn"
_HT150_TARGET = "0.6015 (EN-GJL-150)"
_HT150_DATABASE = "SolidWorks DIN Materials"

_MATERIAL_ALIAS_SPECS = (
    {
        "target": _ASH_STEEL_TARGET,
        "database": "",
        "databaseLabel": sw_com.DEFAULT_MATERIAL_DB,
        "reason": "中文牌号映射（45钢→AISI 1045）",
        "keys": {
            "45钢", "45#", "45#钢", "45号钢", "45",
        },
    },
    {
        "target": _HT150_TARGET,
        "database": _HT150_DATABASE,
        "databaseLabel": _HT150_DATABASE,
        "reason": "灰铸铁牌号映射（HT150→EN-GJL-150 / DIN 0.6015）",
        "keys": {
            "ht150", "gbht150", "ht150灰铸铁", "灰铸铁ht150", "ht150(灰铸铁)",
            "engjl150", "0.6015", "0.6015(engjl150)", "engjl150/0.6015",
        },
    },
)


def _material_key(name):
    s = str(name or "").strip().lower().replace("　", " ")
    for ch in (" ", "-", "_"):
        s = s.replace(ch, "")
    return s.replace("（", "(").replace("）", ")")


def _material_db_stem(value):
    base = os.path.basename(str(value or "").strip().replace("/", os.sep)).lower()
    if base.endswith(".sldmat"):
        base = base[:-7]
    return base


def _material_alias_spec(name, database=""):
    """查内置材料牌号别名；显式 database 只在同库时命中，避免改写用户指定的库。"""
    key = _material_key(name)
    for spec in _MATERIAL_ALIAS_SPECS:
        if key not in spec["keys"]:
            continue
        if database:
            want = _material_db_stem(spec["database"] or sw_com.DEFAULT_MATERIAL_DB)
            if _material_db_stem(database) != want:
                return None
        return spec
    return None


def _resolve_material_alias(name, database=""):
    """把别名解析成实际库内名称；本机库未找到/未包含目标时不命中。"""
    spec = _material_alias_spec(name, database)
    if spec is None:
        return None
    call_db = database or spec["database"]
    try:
        db_path = sw_com.resolve_material_db_path(call_db)
        if not db_path:
            return None
        names = sw_com.parse_material_names(db_path)
    except Exception:  # noqa: BLE001
        return None
    target = spec["target"]
    real = None
    if target in names:
        real = target
    else:
        for n in names or []:
            if str(n).strip().lower() == target.strip().lower():
                real = n
                break
    if not real:
        return None
    return {
        "requested": str(name),
        "mappedTo": real,
        "database": spec["databaseLabel"],
        "databaseCall": call_db,
        "databasePath": db_path,
        "reason": spec["reason"],
        "aliasKey": _material_key(name),
    }


@op
def material(args):
    """指派零件材料（IPartDoc.SetMaterialPropertyName2），未生效时显式报错。

    name 为材料名（如 "45钢"）；database 可空，走默认 solidworks materials.sldmat；
    database 也可传库名或绝对路径，工具会自动在安装目录里解析真实 .sldmat。
    回包带 before/after/config/changed/applied/alreadySet；静默失败时不再返回
    ok:true，而是抛 MATERIAL_NOT_IN_DB / MATERIAL_NOT_APPLIED 并在错误 data
    里带 nameInDb / suggestions / databasePath。质量属性密度由材料库决定。
    内置别名：45钢→AISI 1045（默认库）；HT150→0.6015 (EN-GJL-150)（DIN 库），
    命中且库内存在时自动切换库并回 aliasApplied。
    """
    return material_impl.run(
        args,
        _resolve_material_alias=_resolve_material_alias,
        _sw=_sw,
        _target_doc=_target_doc,
        os=os,
        sw_com=sw_com,
    )
    # 2027-01-01 已进行优化 fp=0caf26e1 impl=packages/core/py/material_impl.py=89dd3cb5 deps=c14c5e47

def _material_alias_info(requested):
    """材料牌号别名提示；未命中别名时返回 None。"""
    hint = _material_alias_spec(requested)
    if hint is None:
        return None
    return {
        "requested": requested,
        "mappedTo": hint["target"],
        "database": hint["databaseLabel"],
        "reason": hint["reason"],
        "autoApply": "material {name:\"%s\"} 在本机材料库存在该别名目标时会自动切换库并指派" % requested,
    }


def _fill_material_catalog(out, db_path, requested, list_all):
    """解析已定位的材料库并填充名称/建议；解析异常写进 parseError。"""
    try:
        names = sw_com.parse_material_names(db_path)
        out["materialCount"] = len(names)
        # 库可能有几百条，默认只回前 30；要全量传 list_all=true
        if list_all:
            out["names"] = names
        else:
            out["names"] = names[:30]
            out["namesTruncated"] = len(names) > 30
        if not requested:
            return
        out["requested"] = requested
        out["nameInDb"] = requested in names
        out["suggestions"] = sw_com.suggest_material_names(requested, names)
        alias = _material_alias_info(requested)
        if alias is not None:
            out["alias"] = alias
        if requested not in names:
            others = sw_com.find_material_across_databases(requested, exclude_path=db_path)
            if others:
                out["otherDatabaseSuggestions"] = others
    except Exception as exc:  # noqa: BLE001
        out["parseError"] = f"{type(exc).__name__}: {exc}"


@op
def materials(args):
    """材料诊断：当前材料 + 解析 .sldmat 库内材料名 + 按 requested 给相近建议。

    database 为空时自动解析默认 solidworks materials.sldmat 的真实路径；也可传
    库名或绝对路径。requested 给目标牌号时回 nameInDb 与 suggestions，回包还列
    availableDatabases（本机发现的 .sldmat）。注意 SW2024 没有"加载外部材料库"
    的 API：外部库需放入材料目录（工具>选项>文件位置>材料数据库）后重启 SW，
    或在 UI 中添加。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    database = str(args.get("database") or "").strip()
    requested = str(args.get("requested") or args.get("name") or "").strip()
    db_path = sw_com.resolve_material_db_path(database)

    out = {
        "current": sw_com.read_material(doc),
        "database": database or sw_com.DEFAULT_MATERIAL_DB,
        "databasePath": db_path or None,
        "availableDatabases": [
            {"name": os.path.basename(p), "path": p}
            for p in sw_com.find_material_databases()
        ],
    }
    if db_path:
        _fill_material_catalog(out, db_path, requested, bool(args.get("list_all")))
    elif database:
        out["databaseError"] = "文件不存在且未在已安装材料库中找到同名文件：%s" % database
    else:
        out["databaseError"] = (
            "未在 SolidWorks 安装目录或用户材料目录找到默认材料库：%s"
            % sw_com.DEFAULT_MATERIAL_DB
        )

    out["loadNote"] = (
        "SW2024 未暴露加载外部材料库的 API（ISldWorks.LoadMaterialDatabase 不存在）；"
        "要让自定义库可被 SetMaterialPropertyName2 使用，请把 .sldmat 放入材料目录"
        "（工具>选项>文件位置>材料数据库）后重启 SW。"
    )
    return out
    # 2027-01-01 已进行优化 fp=c309baf8

