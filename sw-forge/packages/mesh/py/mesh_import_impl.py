# -*- coding: utf-8 -*-
"""mesh_import 编排实现（从 ops_mesh.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        MODEL_TYPES, PREF_STL_MODEL_TYPE, PREF_STL_UNITS, UNITS, _abs_path, _mesh_list,
        _need, _set_pref_int, _sw, _union_box, body_probe, os, sw_com,
    ):
    """mesh_import 主体；依赖由 ops_mesh.py 入口注入以保持测试接缝。"""
    path = _abs_path(_need(args, "path"))
    if not os.path.isfile(path):
        raise sw_com.SwError("FILE_NOT_FOUND：文件不存在 %s" % path)
    if os.path.splitext(path)[1].lower() != ".stl":
        raise sw_com.SwError("BAD_REQUEST：这个工具只接 .stl，收到 %s" % os.path.splitext(path)[1])

    model_type = MODEL_TYPES.get(str(sw_com.arg(args, "modelType") or "solid"), 2)
    unit = UNITS.get(str(args.get("unit") or "mm"), 0)

    sw = _sw(args)
    ok_type = _set_pref_int(sw, PREF_STL_MODEL_TYPE, model_type)
    ok_unit = _set_pref_int(sw, PREF_STL_UNITS, unit)

    # SW2024 + pywin32 早期绑定下 LoadFile4(FileName, ArgString, ImportData, Errors)
    # 的 ImportData 在生成类型库里是 IDispatch 入参、Errors 是 byref long；实测
    # `None, 0` 才成功并返回 `(doc, errors)`——传 VARIANT(VT_DISPATCH, None) 会报
    # “Python instance can not be converted to a COM object”，传 _byref_int 给
    # Errors 会报 “int() argument ... not 'VARIANT'”。不要再改回 VARIANT 配方。
    # SW2025 SP5 下 LoadFile4 同一配方会报 DISP_E_TYPEMISMATCH（-2147352571），
    # 兜底改调 LoadFile2(path, "r")：成功回 True，导入文档成为 ActiveDoc。
    import_api = "LoadFile4"
    doc = None
    error_code = 0
    try:
        ret = sw.LoadFile4(path, "r", None, 0)
        if isinstance(ret, tuple):
            doc, error_code = ret[0], ret[1]
        else:
            doc, error_code = ret, 0
    except Exception as exc:  # noqa: BLE001
        import_api = "LoadFile2（LoadFile4 不可用：%s）" % exc
    if doc is None:
        try:
            ok = sw.LoadFile2(path, "r")
        except Exception as exc:  # noqa: BLE001
            raise sw_com.SwError("IMPORT_FAILED：SW 打不开这张 STL（LoadFile4/LoadFile2 均失败：%s）" % exc) from exc
        if ok is True or (isinstance(ok, tuple) and ok and ok[0]):
            doc = getattr(sw, "ActiveDoc", None)
        if doc is None:
            raise sw_com.SwError("IMPORT_FAILED：SW 打不开这张 STL（LoadFile2 返回 %r，未得到活动文档）" % (ok,))
        error_code = 0
    if doc is None:
        hint = ""
        try:
            if int(error_code) == 1:
                hint = "（错误码 1 常见于同一 STL 已在 SW 里打开：先关掉原导入文档再重试）"
        except Exception:  # noqa: BLE001
            pass
        raise sw_com.SwError(
            "IMPORT_FAILED：SW 打不开这张 STL（错误码 %s）%s" % (error_code, hint)
        )

    meshes = _mesh_list(doc)
    manifest = body_probe.body_manifest(doc)
    data = {
        "ok": True,
        "path": path,
        "title": sw_com.doc_title(doc),
        "importApi": import_api,
        "meshBodies": len(meshes),
        "facets": sum(m["facets"] for m in meshes),
        "box": _union_box([m["box"] for m in meshes]),
        # SW2024 导入产物是 MacroFeature 时 GetBodies2 拿不到 body，
        # 用显式字段告诉调用方别再往下调 mesh 后处理。
        "meshPostProcessAvailable": bool(meshes),
        # T60：即使没有 MeshBody，也要把可测量的实体 Body 清单和重叠对带回去，
        # 防止只看到 solids=3 就把“已插合/一体成型”的多实体当并列零件。
        "bodyCount": manifest["bodyCount"],
        "bodies": manifest["bodies"],
        "overlapPairs": manifest["overlapPairs"],
        "bodySummaryHint": manifest["summaryHint"],
        "bodyManifestSource": manifest["source"],
    }
    notes = []
    if not ok_type or not ok_unit:
        notes.append("有偏好没设上，导入单位或模型类型可能不是你要的")
    if not meshes:
        data["importForm"] = "MacroFeature"
        if manifest["bodyCount"]:
            notes.append(
                "导入产物是 MacroFeature 图形参考体，但已枚举到 %d 个实体 Body（可测量）；"
                "不是 MeshBody。先看 bodies/overlapPairs，再决定是否需 body_isolate 隔离测量"
                % manifest["bodyCount"]
            )
        else:
            notes.append(
                "导入成功但枚举不到网格体：本机 SW2024 把 STL 导入表示成 MacroFeature，"
                "GetBodies2 拿不到 body。要网格体得先用 ConvertToMeshBody 把实体转成网格体"
            )
    else:
        data["importForm"] = "MeshBody"
        notes.append("网格体没有 Face/Edge 拓扑，圆角打孔抽壳对它无效；要动形状先 sw_mesh_to_surface")
    data["note"] = "；".join(notes)
    return data
