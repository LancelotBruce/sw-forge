# -*- coding: utf-8 -*-
"""
工艺自检：把当前零件组装成 NeutralCadDocument，交给 dfm_review 复核。

  dfm_review   声明式 DFM 复核（3D 打印 / CNC / 钣金 / 激光 / 注塑 / EDM / 车削）
  dfm_profiles 列出内置工艺档位，不用盲猜名字

为什么是"声明式"而不是"几何测量"：dfm_review 的设计边界就写在做它的那套
脚本里——它只接受你声明的材料、壁厚、悬垂角去对档位阈值，不沿射线量壁厚、
不识别真实拔模。所以这个 op 的职责是把 SolidWorks 实测出来的包络、实体数、
文件指纹，和用户声明的工艺参数拼成一份结构正确的文档，不假装自己量了壁厚。

包络优先走 B-Rep 证据（GetPartBox + 文件 SHA-256 绑定），文档没落盘时退回
参数估算，并在报告 limitations 里标明——这条是引擎自己写的，不靠我们粉饰。
"""

import hashlib
import json
import os
import re
import sys
import tempfile
import time

import sw_com

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from dfm import dfm_review as _engine  # noqa: E402
from dfm import dfm_rules as _rules  # noqa: E402
from dfm.dfm_profiles import validate_profile as _validate_profile  # noqa: E402
from sw_forge_runtime import _sw, _target_doc, _need, log

OPS = {}


def op(func):
    OPS[func.__name__[3:] if func.__name__.startswith("op_") else func.__name__] = func
    return func


PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dfm", "profiles")

# 档位别名：模型不用记全名，说 x1c / sla / cnc 都能命中。
BUILTIN_ALIASES = {
    "fdm": "fdm-generic",
    "fdm-generic": "fdm-generic",
    "generic": "fdm-generic",
    "default": "fdm-generic",
    "x1c": "fdm-bambu-x1c",
    "bambu": "fdm-bambu-x1c",
    "bambulab": "fdm-bambu-x1c",
    "bambu-x1c": "fdm-bambu-x1c",
    "sla": "sla-generic",
    "resin": "sla-generic",
    "cnc": "cnc-3axis",
    "machining": "cnc-3axis",
    "mill": "cnc-3axis",
    "edm": "edm-generic",
    "wire-edm": "edm-generic",
    "turning": "turning-generic",
    "lathe": "turning-generic",
    "sheet": "sheet-metal-generic",
    "sheet-metal": "sheet-metal-generic",
    "laser": "laser-cutting-generic",
    "laser-cutting": "laser-cutting-generic",
    "injection": "injection-molding-generic",
    "injection-molding": "injection-molding-generic",
}

# 特征名里出现 Φ10 / φ8.5 / D6 这类写法时当作孔径证据。
_DIA_IN_NAME = re.compile(r"[Φφ∅]?\s*[Dd]?\s*(\d+(?:\.\d+)?)")


def _sha256_file(path, chunk=1024 * 1024):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for piece in iter(lambda: handle.read(chunk), b""):
            digest.update(piece)
    return digest.hexdigest()


def _resolve_profiles(values):
    """把档位别名/路径展开成引擎能吃的值列表。"""
    out = []
    for item in values or []:
        text = str(item or "").strip()
        if not text:
            continue
        key = text.lower()
        if key in BUILTIN_ALIASES:
            out.append(os.path.join(PROFILE_DIR, BUILTIN_ALIASES[key] + ".json"))
        elif os.path.isfile(text):
            out.append(text)
        elif os.path.isfile(os.path.join(PROFILE_DIR, key + ".json")):
            out.append(os.path.join(PROFILE_DIR, key + ".json"))
        else:
            raise sw_com.SwError(
                "BAD_REQUEST：不认识的工艺档 %r（内置：%s；也可直接给 .json 绝对路径）"
                % (text, "、".join(sorted(set(BUILTIN_ALIASES.values()))))
            )
    return out


def _number(value):
    """参数里的数：空、布尔、非数一律当没给。"""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _auto_holes(doc):
    """从顶层特征数组里捞孔径证据：只认 Hole 类特征 + 名字里带 Φ 的。

    为什么不用 sw_com.tree_items：它为了递归子特征，每个节点要三次 COM 后期
    绑定调用，2026-12-10 实测 11 个特征花 156 s（DFM 整体被拖到 227 s）。
    FeatureManager.GetFeatures(True) 读同一棵树只要 0.28 s，代价是拿不到实体
    文件夹里的子特征——但切除/异型孔本来就是顶层特征，够用。
    """
    holes = []
    try:
        feats = doc.FeatureManager.GetFeatures(True) or ()
    except Exception as exc:  # noqa: BLE001
        log("dfm_review 读顶层特征失败：%s" % exc)
        return holes
    for feat in feats:
        try:
            name = str(feat.Name)
            kind = str(feat.GetTypeName2)
        except Exception:  # noqa: BLE001
            continue
        label = "%s %s" % (name, kind)
        low = label.lower()
        is_hole = ("hole" in low) or ("孔" in label) or ("wizard" in low)
        has_dia = ("Φ" in label) or ("φ" in label) or ("∅" in label)
        if not (is_hole and has_dia):
            continue
        match = _DIA_IN_NAME.search(label)
        if not match:
            continue
        diameter = _number(match.group(1))
        if diameter:
            holes.append({"id": str(name), "diameter": diameter, "x": 0.0, "y": 0.0, "source": "feature_name"})
    return holes


def _declared_holes(raw):
    """用户显式声明的孔（({diameter, depth, x, y}) 数组）。"""
    holes = []
    for index, item in enumerate(raw or []):
        if not isinstance(item, dict):
            continue
        diameter = _number(item.get("diameter") or item.get("d"))
        if not diameter:
            continue
        holes.append({
            "id": str(item.get("id") or ("declared_%d" % (index + 1))),
            "diameter": diameter,
            "depth": _number(item.get("depth")),
            "x": _number(item.get("x")) or 0.0,
            "y": _number(item.get("y")) or 0.0,
            "source": "declared",
        })
    return holes


def _brep_evidence(doc):
    """文档已落盘就给出可校验的 B-Rep 证据；否则返回 (None, 原因)。"""
    path = ""
    try:
        path = str(sw_com.doc_path(doc) or "")
    except Exception:  # noqa: BLE001
        path = ""
    if not path or not os.path.isfile(path) or not path.lower().endswith(".sldprt"):
        return None, "文档未落盘或不是 .SLDPRT，包络退回参数估算"
    box = sw_com.part_box_mm(doc)
    if not box:
        return None, "读不到包围盒"
    size = box.get("size_mm") or []
    if len(size) < 3 or min(size) <= 0:
        return None, "包围盒退化"
    topology = {}
    try:
        bodies = doc.GetBodies2(0, True) or ()
        topology["solids"] = len(bodies)
        if bodies:
            topology["faces"] = int(bodies[0].GetFaceCount())
            topology["edges"] = int(bodies[0].GetEdgeCount())
    except Exception as exc:  # noqa: BLE001
        topology["note"] = "拓扑读取失败：%s" % exc
    return {
        "backend": "solidworks_brep",
        "producedThisRun": True,
        "sourceArtifact": path,
        "sourceSha256": _sha256_file(path),
        "measurements": {
            "units": "mm",
            "measurement_source": "SolidWorks API B-Rep / GetPartBox + GetMassProperties2",
            "envelope_mm": {"length": size[0], "width": size[1], "height": size[2]},
            "topology": topology,
        },
    }, ""


def _manufacturing(args, process_hint):
    """用户声明的工艺参数 -> metadata.manufacturing。只收给了的字段。"""
    material = str(args.get("material") or "").strip()
    out = {}
    if material:
        out["material"] = material
    if process_hint:
        out["process"] = process_hint
    pairs = {
        "wallThickness": "wallThickness",
        "buildVolume": "buildVolume",
        "maxUnsupportedOverhangDeg": "maxUnsupportedOverhangDeg",
        "subProcess": "subProcess",
        "minimumWallThickness": "minimumWallThickness",
        "minimumDrillDiameter": "minimumDrillDiameter",
        "internalCornerRadius": "internalCornerRadius",
        "bendRadius": "bendRadius",
        "kFactor": "kFactor",
        "kerf": "kerf",
        "draftAngleDeg": "draftAngleDeg",
        "ribThickness": "ribThickness",
        "maxWallThickness": "maxWallThickness",
        "undercutCount": "undercutCount",
    }
    for source_key, target_key in pairs.items():
        raw = args.get(source_key)
        if source_key == "buildVolume":
            if isinstance(raw, (list, tuple)) and len(raw) == 3:
                values = [_number(item) for item in raw]
                if all(values):
                    out[target_key] = values
            continue
        if source_key == "subProcess":
            text = str(raw or "").strip().lower()
            if text:
                out[target_key] = text
            continue
        number = _number(raw)
        if number is not None:
            out[target_key] = number
    if "process" not in out:
        out.pop("process", None)
    return out


def _neutral_document(doc, args, info):
    """组装 NeutralCadDocument。字段缺失全部有兜底，绝不因为少一个键就崩。"""
    box = sw_com.part_box_mm(doc)
    features = []
    if box:
        size = [float(v) for v in box.get("size_mm") or []]
        if len(size) == 3 and min(size) > 0:
            center = [(float(box["min_mm"][i]) + float(box["max_mm"][i])) / 2.0 for i in range(3)]
            features.append({
                "id": "envelope",
                "type": "box",
                "parameters": {
                    "length": size[0], "width": size[1], "height": size[2],
                    "x": center[0], "y": center[1], "z": center[2],
                },
            })
            info["envelopeSource"] = "GetPartBox"
        else:
            info["envelopeSource"] = "bbox 退化，未写入包络特征"
    else:
        info["envelopeSource"] = "读不到包围盒（part_box_mm 返回 None）"

    holes = _declared_holes(args.get("holes"))
    info["holesDeclared"] = len(holes)
    if bool(args.get("autoHoles", True)):
        auto = _auto_holes(doc)
        info["holesAuto"] = len(auto)
        known = {round(item["diameter"], 4) for item in holes}
        for item in auto:
            if round(item["diameter"], 4) not in known:
                holes.append(item)
    else:
        info["holesAuto"] = 0
    for item in holes:
        params = {"diameter": item["diameter"], "x": item.get("x") or 0.0, "y": item.get("y") or 0.0}
        if item.get("depth"):
            params["depth"] = item["depth"]
        features.append({"id": item["id"], "type": "hole", "parameters": params})
    info["holesUsed"] = len(holes)

    document = {
        "documentId": "sw:%s" % _doc_key(doc),
        "units": "mm",
        "features": features,
        "metadata": {"manufacturing": _manufacturing(args, info.get("process") or "")},
    }
    mass = {}
    try:
        mass = sw_com.mass_properties(doc)
    except Exception as exc:  # noqa: BLE001
        info["massError"] = str(exc)
    if mass:
        info["volumeMm3"] = round(float(mass.get("volume_mm3") or 0), 4)
        info["surfaceAreaMm2"] = round(float(mass.get("surface_area_mm2") or 0), 4)
        # 质量属性不当 DFM 判据，只留在回包里给人对照，绝不写进中性文档冒充几何。
    return document


def _doc_key(doc):
    try:
        title = sw_com.doc_title(doc)
    except Exception:  # noqa: BLE001
        title = ""
    path = ""
    try:
        path = sw_com.doc_path(doc) or ""
    except Exception:  # noqa: BLE001
        path = ""
    return os.path.basename(path) if path else (title or "untitled")


def _out_dir():
    root = os.environ.get("SW_FORGE_DFM_DIR") or os.path.join(tempfile.gettempdir(), "sw-forge-dfm")
    os.makedirs(root, exist_ok=True)
    return root


@op
def dfm_review(args):
    """对当前零件做 DFM 复核。参数是"声明"，几何由 SolidWorks 实测补。"""
    started = time.perf_counter()
    sw = _sw(args)
    doc = _target_doc(sw, args)

    process_raw = str(args.get("process") or "").strip()
    info = {
        "processHint": process_raw,
        "process": _engine._normalize_process(process_raw) if process_raw else "",
    }
    if not info["process"]:
        info.pop("process")

    document = _neutral_document(doc, args, info)
    t_collect = time.perf_counter()
    brep, brep_note = _brep_evidence(doc)
    t_brep = time.perf_counter()
    if brep_note:
        info["brepNote"] = brep_note
    info["brepEvidence"] = bool(brep)

    out_dir = _out_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    doc_path = os.path.join(out_dir, "neutral-%s-%s.json" % (_doc_key(doc).replace(".SLDPRT", ""), stamp))
    with open(doc_path, "w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, indent=2)

    profiles = _resolve_profiles(args.get("profiles") or args.get("profile") or [])
    rule_packs = args.get("rule_packs") or args.get("rulePacks") or args.get("rules") or None
    if isinstance(rule_packs, (str, dict)):
        rule_packs = [rule_packs]
    report_path = os.path.join(out_dir, "dfm-%s-%s.json" % (_doc_key(doc).replace(".SLDPRT", ""), stamp))

    report = _engine.write_dfm_report(
        doc_path,
        report_path,
        process=info.get("process") or process_raw or None,
        profiles=profiles,
        brep_evidence=brep,
        rule_packs=rule_packs,
    )
    info["neutralDocument"] = doc_path
    info["elapsedMs"] = int((time.perf_counter() - started) * 1000)
    info["timingMs"] = {
        "collect": int((t_collect - started) * 1000),
        "brep": int((t_brep - t_collect) * 1000),
        "engine": int((time.perf_counter() - t_brep) * 1000),
    }
    info["documentId"] = document["documentId"]
    info["featureCount"] = len(document["features"])
    return {"ok": True, "data": {"collect": info, "report": report}}


@op
def dfm_profiles(_args):
    """列出内置工艺档位（只读，不碰 SolidWorks）。"""
    items = []
    for filename in sorted(os.listdir(PROFILE_DIR)):
        if not filename.endswith(".json"):
            continue
        path = os.path.join(PROFILE_DIR, filename)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            profile = _validate_profile(payload)
        except Exception as exc:  # noqa: BLE001
            items.append({"file": filename, "error": "%s: %s" % (type(exc).__name__, exc)})
            continue
        items.append({
            "id": profile["id"],
            "file": filename,
            "processes": profile["processes"],
            "description": profile.get("description", ""),
            "limits": profile["limits"],
            "sha256": profile["sha256"],
        })
    return {
        "ok": True,
        "profiles": items,
        "dir": PROFILE_DIR,
        "rulePacks": _rules.list_builtin_rule_packs(),
        "rulesDir": str(_rules.RULE_DIR),
    }
