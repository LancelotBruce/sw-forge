# -*- coding: utf-8 -*-
"""material 编排实现（从 ops_props.py 拆出，保持入口与行为不变）。"""


def _material_name_and_alias(name, database, _resolve_material_alias):
    """解析中文牌号别名；命中时返回映射后的名称、库和追溯信息。"""
    requested_name = name
    alias_applied = None
    alias = _resolve_material_alias(requested_name, database)
    if alias is not None:
        name = alias["mappedTo"]
        if not database:
            database = alias["databaseCall"]
        alias_applied = {
            "requested": requested_name,
            "mappedTo": alias["mappedTo"],
            "database": alias["database"],
            "databasePath": alias["databasePath"],
            "reason": alias["reason"],
        }
    return name, database, requested_name, alias_applied


def _material_load_info(db_path, name, sw_com):
    """读取材料库的候选信息；解析失败写 parse_error，不影响指派。"""
    if not db_path:
        return None
    try:
        db_names = sw_com.parse_material_names(db_path)
        return {
            "path": db_path,
            "materialCount": len(db_names),
            "nameInDb": name in db_names,
            "suggestions": sw_com.suggest_material_names(name, db_names),
        }
    except Exception as exc:  # noqa: BLE001
        return {"path": db_path, "parse_error": f"{type(exc).__name__}: {exc}"}


def _retry_material_basename(doc, name, database, result, os, sw_com):
    """全路径未命中时用库文件名再试一次；异常写 basename_error。"""
    if result.get("changed") or not database or not os.path.isfile(database):
        return result
    base = os.path.basename(database)
    try:
        result2 = sw_com.set_material(doc, name, database=base)
        result2["retry_basename"] = base
        if result2.get("changed"):
            result = result2
    except Exception as exc:  # noqa: BLE001
        result["basename_error"] = f"{type(exc).__name__}: {exc}"
    return result


def _material_failure(result, name, db_path, database, load_info, sw_com):
    """材料未应用时整理候选线索并抛出带 data 的诊断错误。"""
    in_db = result.get("nameInDb")
    if in_db is None and load_info is not None:
        in_db = load_info.get("nameInDb")
    suggestions = result.get("suggestions")
    if suggestions is None and load_info is not None:
        suggestions = load_info.get("suggestions")
    clues = []
    db_label = result.get("databasePath") or db_path or database or sw_com.DEFAULT_MATERIAL_DB
    clues.append(f"库={db_label}")
    if result.get("dbMaterialCount") is not None:
        clues.append(f"库内 {result.get('dbMaterialCount')} 项")
    if in_db is False:
        code, msg = "MATERIAL_NOT_IN_DB", f"材料 {name!r} 不在材料库中"
    elif in_db is True:
        code = "MATERIAL_NOT_APPLIED"
        msg = f"材料 {name!r} 在库内但 SolidWorks 未应用（库可能尚未加载到当前环境）"
    else:
        code = "MATERIAL_NOT_APPLIED"
        msg = f"材料 {name!r} 未应用，且未能解析材料库内容"
    if suggestions:
        clues.append("相近候选：" + "、".join(str(s.get("name", "")) for s in suggestions[:4]))
    other = result.get("otherDatabaseSuggestions") or []
    if other:
        clues.append("其他库候选：" + "；".join(
            "%s → %s" % (o.get("database"), o.get("name")) for o in other[:4]))
    avail = result.get("availableDatabases")
    if avail:
        clues.append("可用库：" + "、".join(str(a.get("name", "")) for a in avail[:5]))
    err = sw_com.SwError(
        f"{code}：{msg}（{'；'.join(clues)}）；SetMaterialPropertyName2 "
        f"apiReturn={result.get('apiReturn')!r}，before={result.get('before')!r}，"
        f"after={result.get('after')!r}；失败诊断已放在 data，未生效不视为成功"
    )
    err.data = result
    raise err


def run(args, *,
        _resolve_material_alias, _sw, _target_doc, os, sw_com,
    ):
    """material 主体；依赖由 ops_props.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    name = str(args.get("name") or args.get("material") or "").strip()
    if not name:
        raise sw_com.SwError("BAD_REQUEST：material/name 不能为空")
    database = str(args.get("database") or "").strip()
    # 中文常用牌号 → SolidWorks 自带材料库里的英文/ISO 名（45钢→AISI 1045，
    # HT150→DIN 0.6015 (EN-GJL-150)）。命中后按别名库直接指派，回包保留
    # requested/aliasApplied/databasePath 便于追溯。
    name, database, requested_name, alias_applied = _material_name_and_alias(
        name, database, _resolve_material_alias)
    # SW2024 没有可直接加载外部材料库的 API（LoadMaterialDatabase 不存在）。
    # 库名是相对名时反查真实 .sldmat，失败时才能给出 nameInDb 与库内候选。
    db_path = sw_com.resolve_material_db_path(database)
    load_info = _material_load_info(db_path, name, sw_com)
    result = sw_com.set_material(doc, name, database=database)
    result = _retry_material_basename(doc, name, database, result, os, sw_com)
    result["op"] = "material"
    result["doc"] = sw_com.doc_title(doc)
    if alias_applied is not None:
        result["requested"] = requested_name
        result["aliasApplied"] = alias_applied
    if load_info is not None:
        result["load"] = load_info
    applied = bool(result.get("applied") or result.get("changed"))
    already_set = bool(result.get("alreadySet"))
    if not applied and not already_set:
        _material_failure(result, name, db_path, database, load_info, sw_com)
    return result
