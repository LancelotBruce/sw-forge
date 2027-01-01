# -*- coding: utf-8 -*-
"""
网格与逆向：STL 导入、网格统计、偏差核对。

────────────────────────────────────────────────────────────
必须先认的事实（2026-12-06 实机验收后修订）
────────────────────────────────────────────────────────────

1. SW2024 把 STL 导入表示成 **MacroFeature**，GetBodies2 拿不到 body
   （实测：graphics/solid 两种导入偏好、EditRebuild3、SelectByID2、Select2
   全试过，导入文档里枚举不到任何网格体）。所以凡是"导入后再从 SW 里
   取网格体"的路径，在本机都不可用。
2. `SurfaceFromMesh` 在本机 SW2024 所有参数组合返回 -1（导入体、
   ConvertToMeshBody 造出的网格体、球体网格均实测）。这条路径需要
   SW2022 及以下版本——**mesh_to_surface 属于版本不适配**，保留入口不删。
3. 网格本来就是文件格式：STL 的面数、包围盒、法向纯 Python 就能解
   （二进制 84+50*N 字节，ASCII 逐行 token）。所以 `mesh_info` /
   `mesh_compare` 改成**直接解析 STL 文件**：依赖从"SW 版本行为"
   换成"文件格式"，2023/2024/以后任何版本都不会变。
   SW 那边只负责给目标实体的包围盒，两边一比就完事。

状态：0.2.0，23 个 op 实机验收 21 通过（mesh 两工具走文件解析复活，
mesh_to_surface 版本不适配）。
"""

import os
import sys

# 桥运行态只把 packages/core/py 放上 sys.path；本包拆出的 impl 模块需显式补本目录。
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)
import struct

import body_probe
import sw_com
from sw_forge_runtime import _sw, _target_doc, _need, _abs_path, log


# 用户偏好 ID（swUserPreferenceIntegerValue_e）
PREF_STL_MODEL_TYPE = 208      # swImportStlVrmlModelType：0 图形 / 1 曲面 / 2 实体
PREF_STL_UNITS = 210           # swImportStlVrmlUnits：0 mm / 1 cm / 2 m / 3 inch

MODEL_TYPES = {"graphics": 0, "surface": 1, "solid": 2}
UNITS = {"mm": 0, "cm": 1, "m": 2, "inch": 3}

# swSurfaceTypes_e。auto 用 -1，交给 SW 逐块判断。
SURFACE_TYPES = {
    "auto": -1,
    "plane": 4001,
    "cylinder": 4002,
    "cone": 4003,
    "sphere": 4004,
    "torus": 4005,
    "bsurf": 4006,
}


# ------------------------------------------------------------ 辅助

def _set_pref_int(sw, pref_id, value):
    """设一个整数偏好。设不上不致命，但记日志——单位设不上会导致尺寸差 1000 倍。"""
    try:
        sw.SetUserPreferenceIntegerValue(int(pref_id), int(value))
        return True
    except Exception as exc:  # noqa: BLE001
        log("设置偏好 %s=%s 失败: %s" % (pref_id, value, exc))
        return False


def _all_bodies(doc):
    try:
        got = doc.GetBodies2(-1, False)  # swAllBodies = -1
    except Exception as exc:  # noqa: BLE001
        log("GetBodies2 失败: %s" % exc)
        return []
    return list(got) if got else []


def _body_name(body):
    try:
        return str(body.Name or "")
    except Exception:  # noqa: BLE001
        return ""


def _box(body):
    """GetBodyBox 返回 [xmin,ymin,zmin,xmax,ymax,zmax]（米）。这里换成 mm。

    注意：本机 COM 上 GetBodyBox 是**属性**，直接 body.GetBodyBox() 会炸，
    必须走 sw_com._value（属性/方法兼容访问）。
    """
    try:
        raw = sw_com._value(body, "GetBodyBox")
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    try:
        vals = [float(v) * 1000.0 for v in raw]
    except Exception:  # noqa: BLE001
        return None
    if len(vals) < 6:
        return None
    return vals[:6]


def _is_mesh(body):
    # IsMeshBody 在本机是属性，不是方法——直接调用会 TypeError。
    try:
        return bool(sw_com._value(body, "IsMeshBody"))
    except Exception:  # noqa: BLE001
        return False


def _mesh_body(body):
    try:
        return sw_com._value(body, "GetMeshBody")
    except Exception:  # noqa: BLE001
        return None


def _facet_count(body):
    mb = _mesh_body(body)
    if mb is None:
        return 0
    try:
        return int(sw_com._value(mb, "GetFacetCount"))
    except Exception:  # noqa: BLE001
        return 0


def _mesh_list(doc):
    """[(body, name, facets, box)]"""
    out = []
    for body in _all_bodies(doc):
        if not _is_mesh(body):
            continue
        out.append({
            "body": body,
            "name": _body_name(body),
            "facets": _facet_count(body),
            "box": _box(body),
        })
    return out


def _solid_list(doc):
    out = []
    for body in _all_bodies(doc):
        try:
            body_type = int(body.GetType())
        except Exception:  # noqa: BLE001
            continue
        if body_type == 0:  # swSolidBody
            out.append({"body": body, "name": _body_name(body), "box": _box(body)})
    return out


def _union_box(boxes):
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [
        min(b[0] for b in boxes), min(b[1] for b in boxes), min(b[2] for b in boxes),
        max(b[3] for b in boxes), max(b[4] for b in boxes), max(b[5] for b in boxes),
    ]


# ------------------------------------------------------------ STL 文件解析（纯 Python）

def _parse_stl(path):
    """解 STL 文件（二进制 + ASCII），返回 {format, facets, vertices, box}。

    为什么不靠 SW：SW2024 把 STL 导入表示成 MacroFeature，GetBodies2 拿不到
    body（实测）。网格本来就是文件格式——面数、包围盒纯 Python 就能解，
    依赖从"SW 版本行为"换成"文件格式"，以后任何 SW 版本都不会变。
    """
    with open(path, "rb") as fh:
        raw = fh.read()

    facets = []
    fmt = "ascii"
    # 二进制判定：文件总长 == 84 + 50×面数（80 头 + 4 计数 + 每面 50 字节）
    if len(raw) >= 84:
        try:
            count = struct.unpack("<I", raw[80:84])[0]
        except struct.error:
            count = 0
        if count > 0 and len(raw) == 84 + 50 * count:
            fmt = "binary"
            off = 84
            for _ in range(count):
                rec = raw[off:off + 50]
                off += 50
                # 法线 3 floats + 顶点 3×3 floats + uint16 attr
                vals = struct.unpack("<12fH", rec)
                facets.append([vals[3:6], vals[6:9], vals[9:12]])
            return _stl_stats(facets, fmt)

    # ASCII：逐行捡 vertex x y z
    vertices = []
    for line in raw.decode("utf-8", "ignore").splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0].lower() == "vertex":
            try:
                vertices.append([float(parts[1]), float(parts[2]), float(parts[3])])
            except ValueError:
                continue
    facets = [vertices[i:i + 3] for i in range(0, len(vertices) - len(vertices) % 3, 3)]
    return _stl_stats(facets, fmt)


def _stl_stats(facets, fmt):
    xs = [v[0] for f in facets for v in f]
    ys = [v[1] for f in facets for v in f]
    zs = [v[2] for f in facets for v in f]
    box = None
    if xs:
        box = [min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)]
    return {
        "format": fmt,
        "facets": len(facets),
        "vertices": len(facets) * 3,
        "box": box,
    }


# ------------------------------------------------------------ 四个操作

def mesh_import(args):
    """导入 STL。先设偏好再 LoadFile4，偏好决定它变成哪种体、按什么单位。"""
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
    # 2027-01-01 已进行优化 fp=3895f7e4


def mesh_info(args):
    """解 STL 文件：面数、顶点数、包围盒，顺带报活动文档的实体包围盒。

    依赖的是文件格式，不依赖 SW 导入行为——SW2024 导入的 MacroFeature 拿不到
    body，但 STL 文件本身什么版本都能解。

    SW 连接是可选的：没开 SW 或没活动文档时，只返回 STL 自身的统计，solidBodies/solidBox 缺失。
    """
    path = _abs_path(_need(args, "path"))
    if not os.path.isfile(path):
        raise sw_com.SwError("FILE_NOT_FOUND：文件不存在 %s" % path)
    if os.path.splitext(path)[1].lower() != ".stl":
        raise sw_com.SwError("BAD_REQUEST：这个工具只接 .stl，收到 %s" % os.path.splitext(path)[1])

    stl = _parse_stl(path)

    data = {
        "ok": True,
        "path": path,
        "format": stl["format"],
        "facets": stl["facets"],
        "vertices": stl["vertices"],
        "box": stl["box"],
    }

    # SW 部分是可选的：mesh_info 主要是拿 STL 基准，不该因为 SW 没开就整个失败
    try:
        sw = _sw(args)
        doc = _target_doc(sw, args)
        solids = _solid_list(doc)
        data["doc"] = sw_com.doc_title(doc)
        data["solidBodies"] = len(solids)
        data["solidBox"] = _union_box([s["box"] for s in solids])
    except Exception as exc:  # noqa: BLE001
        log("mesh_info SW 部分跳过: %s" % exc)

    return data


def mesh_to_surface(args):
    """网格拟合成曲面——**版本不适配，入口保留**。

    SurfaceFromMesh 是唯一能把网格变成可加工几何的口子，但本机 SW2024
    实测所有参数组合（导入体 / ConvertToMeshBody 造出的网格体 / 球体网格，
    auto 与具体 surfaceType，tol 0.2~0.05，extend 0~1）全部返回 -1。
    这条路径需要 SW2022 及以下版本。本工具不再尝试调用，如实报版本限制。
    """
    raise sw_com.SwError(
        "SURFACE_SEALED：版本不适配——SurfaceFromMesh 在本机 SW2024 所有参数组合返回 -1"
        "（导入体、ConvertToMeshBody 造出的网格体、球体网格均实测）。"
        "这条路径需要 SW2022 及以下版本，本机不可用；入口保留，不建议再试"
    )


def mesh_compare(args):
    """STL 包围盒 vs 活动文档实体包围盒，用于逆向验收。

    网格盒直接解 STL 文件（纯 Python，不依赖 SW 导入行为）；
    实体盒从活动文档的实体体取。两边一比就完事。
    """
    path = _abs_path(_need(args, "path"))
    if not os.path.isfile(path):
        raise sw_com.SwError("FILE_NOT_FOUND：文件不存在 %s" % path)
    if os.path.splitext(path)[1].lower() != ".stl":
        raise sw_com.SwError("BAD_REQUEST：这个工具只接 .stl，收到 %s" % os.path.splitext(path)[1])
    tolerance = float(args.get("tolerance") or 0.5)

    stl = _parse_stl(path)
    mesh_box = stl["box"]
    if not mesh_box:
        raise sw_com.SwError("BOX_FAILED：STL 里解不出顶点")

    sw = _sw(args)
    doc = _target_doc(sw, args)
    solids = _solid_list(doc)
    if not solids:
        raise sw_com.SwError(
            "NO_SOLID_BODY：活动文档里没有实体可比。先照 STL 建出实体再来验收"
        )
    solid_box = _union_box([s["box"] for s in solids])
    if not solid_box:
        raise sw_com.SwError("BOX_FAILED：实体包围盒读不出来")

    delta = [
        abs((solid_box[3] - solid_box[0]) - (mesh_box[3] - mesh_box[0])),
        abs((solid_box[4] - solid_box[1]) - (mesh_box[4] - mesh_box[1])),
        abs((solid_box[5] - solid_box[2]) - (mesh_box[5] - mesh_box[2])),
    ]
    return {
        "ok": True,
        "meshBox": mesh_box,
        "solidBox": solid_box,
        "delta": delta,
        "tolerance": tolerance,
        "withinTolerance": all(abs(d) <= tolerance for d in delta),
    }


OPS = {
    "mesh_import": mesh_import,
    "mesh_info": mesh_info,
    "mesh_to_surface": mesh_to_surface,
    "mesh_compare": mesh_compare,
}
