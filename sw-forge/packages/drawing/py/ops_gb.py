# -*- coding: utf-8 -*-
"""
国标查表与标注文本核查：两个**不碰 SolidWorks** 的纯计算 op。

  gb_lookup      查 GB/T 1800.2-2020 极限偏差、GB/T 1095-2003 键槽剖面
  drawing_check  对一批标注文本做国标核查，返回 ERROR/WARN/INFO 清单

为什么单独一个文件：其余 ops_*.py 都要 `import sw_com`（连带 pywin32 与 COM），
这两个 op 只吃字符串和数字，放在一起会被 SW 依赖拖住——离线就能跑、坏了也不拖桥。

规则实现与表的说明见同目录 gb_check.py 的头注释。
"""

import os
import sys

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import gb_check  # noqa: E402  （必须在 sys.path 补齐之后）

OPS = {}


def op(func):
    """注册装饰器（与 ops_drawing / 文档类 op 同款）。"""
    OPS[func.__name__] = func
    return func


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _as_keyway_list(value):
    """keyway 允许传单个 dict 或 dict 列表；字段名兼容 d/dMm、t1/t1Mm。"""
    items = _as_list(value)
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        row = {}
        for key in ("d", "b", "t1", "h"):
            raw = item.get(key, item.get(key + "Mm"))
            if raw not in (None, ""):
                try:
                    row[key] = float(raw)
                except (TypeError, ValueError):
                    pass
        if "d" in row:
            out.append(row)
    return out


@op
def gb_lookup(args):
    """查国标表（纯查表，零第三方依赖，不碰 SolidWorks）。

    args:
      zone + d      查公差带极限偏差，如 zone="H11"、d=18  -> Φ18H11
      keywayD       查平键键槽剖面，如 keywayD=25        -> b/t1/t2/h
      两个都给就都查。查不到的组合返回 ok=false + 说明，不猜。
    """
    zone = str(args.get("zone") or "").strip()
    keyway_d = args.get("keywayD", args.get("keyway_d"))
    result = {}

    if zone:
        if args.get("d") in (None, ""):
            return {"ok": False, "code": "BAD_REQUEST",
                    "message": "查公差带必须同时给 d（公称尺寸 mm）"}
        try:
            result["iso_tol"] = gb_check.lookup_iso_tol(zone, float(args["d"]))
        except ValueError as exc:
            return {"ok": False, "code": "NOT_IN_TABLE", "message": str(exc)}

    if keyway_d not in (None, ""):
        try:
            result["keyway"] = gb_check.lookup_keyway(float(keyway_d))
        except ValueError as exc:
            return {"ok": False, "code": "NOT_IN_TABLE", "message": str(exc)}

    if not result:
        return {"ok": False, "code": "BAD_REQUEST",
                "message": "至少给 zone+d 或 keywayD 之一"}
    result["ok"] = True
    return result


def _drawing_error(code, message):
    return {"ok": False, "code": code, "message": message}


def _audit_drawing_file(file_path, args):
    """离线图纸文件审图：校验路径、分发格式并把可选依赖异常映射为稳定错误码。"""
    abs_path = os.path.abspath(file_path)
    if not os.path.isfile(abs_path):
        return _drawing_error("FILE_NOT_FOUND", f"图纸文件不存在：{abs_path}")
    try:
        import gb_vector_audit  # 延迟导入：保持纯文本入口零额外依赖
        report = gb_vector_audit.audit_file(
            abs_path,
            tiles_dir=args.get("tilesDir", args.get("tiles_dir")),
        )
    except ValueError as exc:
        return _drawing_error("UNSUPPORTED_FORMAT", str(exc))
    except (ImportError, RuntimeError) as exc:
        message = f"缺少离线审图可选依赖：{exc}" if isinstance(exc, ImportError) else str(exc)
        return _drawing_error("DEPENDENCY_MISSING", message)
    except Exception as exc:
        return _drawing_error("AUDIT_FAILED", f"离线审图失败：{type(exc).__name__}: {exc}")
    report["ok"] = True
    report["checked"] = {"file": abs_path, "file_type": report.get("file_type")}
    return report


def _text_check_args(args):
    """归一化文本核查参数；keyway 只解析一次，供校验与回执复用。"""
    section_views = args.get("sectionViews", args.get("section_views"))
    if section_views is not None:
        section_views = _as_list(section_views)
    raw_datums = args.get("datums")
    gdt_refs = args.get("gdtRefs", args.get("gdt_refs"))
    if gdt_refs is not None:
        gdt_refs = [str(x) for x in _as_list(gdt_refs) if str(x).strip()]
    return {
        "material": args.get("material"),
        "keyways": _as_keyway_list(args.get("keyway", args.get("keyways"))),
        "sections": _as_list(args.get("sections")),
        "datums": None if raw_datums is None else _as_list(raw_datums),
        "section_views": section_views,
        "gdt_refs": gdt_refs,
    }


@op
def drawing_check(args):
    """国标标注文本核查（纯文本，不碰 SolidWorks）。

    args:
      file      可选，离线图纸文件路径（.pdf/.dxf/.png/.jpg/.jpeg/.bmp/.tif/.tiff/.webp）；
                传入后按文件整体审图，与 texts/keyway 文本模式二选一。
      tilesDir  可选，位图/扫描件审图切片输出目录。
      texts     标注文本数组，一条一个标注（如 "Φ18H11(+0.110/0)"、"M10-6H"）。
      material  标题栏材料牌号（如 "45钢" / "HT200"），用于查材料与工艺矛盾。
      keyway    键槽实测/标注值：[{d,b,t1,h}]，与 GB/T 1095-2003 对照。
      sections  剖切符号字母（["A","B"]；兼容 ["A—A"]）。
      datums    图面基准字母（["A","B"]），与剖切/剖视字母重名则报；配合 gdtRefs 校验未声明基准。
      gdtRefs   形位公差框格内的基准引用（["A"] / ["A-B"]）；与 datums 同时给时校验引用是否已声明。
      sectionViews 剖视图标题（["A—A"]）；明确传入时与 sections 双向配对。

    文本模式只判"不看几何也能判死"的国标错误；文件模式覆盖 64 类国标审图规则
    （矢量 PDF/DXF、扫描件与位图）；可选依赖 PyMuPDF/Pillow/ezdxf 缺失时明确报错。
    """
    texts = [str(t) for t in _as_list(args.get("texts", args.get("text"))) if str(t).strip()]
    file_path = str(args.get("file", args.get("filePath", args.get("file_path"))) or "").strip()
    if file_path:
        if texts or args.get("keyway") is not None:
            return _drawing_error("BAD_REQUEST", "file 离线审图与 texts/keyway 文本核查二选一，不要同时传")
        return _audit_drawing_file(file_path, args)

    if not texts and args.get("keyway") is None:
        return _drawing_error("BAD_REQUEST", "至少要给 texts（标注文本数组）、keyway 或 file（图纸文件路径）")

    options = _text_check_args(args)
    report = gb_check.check_texts(
        texts=texts,
        material=options["material"],
        keyways=options["keyways"],
        sections=options["sections"],
        datums=options["datums"],
        section_views=options["section_views"],
        gdt_refs=options["gdt_refs"],
    )
    report["ok"] = True
    report["checked"] = {
        "texts": len(texts),
        "material": options["material"] or None,
        "keyway": len(options["keyways"]),
    }
    return report
    # 2027-01-01 已进行优化 fp=a1b745ef
