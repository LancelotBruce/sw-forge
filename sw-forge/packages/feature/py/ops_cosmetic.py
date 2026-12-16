# -*- coding: utf-8 -*-
"""装饰螺纹线（CosmeticThread）：给已有的圆孔口/轴边加"牙线"标注，不生成实体牙型。

对应 SW 界面：插入 → 注解 → 装饰螺纹线（异形孔向导里勾「装饰螺纹线」得到的也是它）。
入口 `cosmetic_thread`，走 IFeatureManager::InsertCosmeticThread3（SW2024 实测，2026-12-16）。

────────────────────────────────────────────────────────────
本机实测事实（2026-12-16 滚花螺母 M12 孔）
────────────────────────────────────────────────────────────
1. 先选中一条**圆边**（内孔口/外圆），再调
   `InsertCosmeticThread3(Standard, StandardType, Size, Diameter, EndType, Depth, Note)`。
   Standard 取 swCosmeticStandardType_e（GB=13、ISO=8、ANSI Metric=1 …，见 STANDARD_ENUM）；
   EndType 取 swCosmeticEndConditions_e（Blind=0 / BlindUptoNext=1 / Through=2 / Blind2Dia=3）。
   实测调用：InsertCosmeticThread3(13, "机械螺纹", "M12x1.75", 0.012, 2, 0.0, "M12x1.75")
   → 返回 Feature「装饰螺纹线1」，GetTypeName2 == "CosmeticThread"。
2. **SelectByID2 的 Callout 必须空 VT_DISPATCH**（sw_com.empty_dispatch），
   传 None 直接抛「类型不匹配 -2147352571」，与选什么无关。
3. 它是**注解**不是实体特征：挂在特征树「注解」文件夹下，
   顶层 `doc.FirstFeature → GetNextFeature` 链看不到，要用 `doc.FeatureByName("装饰螺纹线1")`。
4. 参数**回读不了**：Feature.GetDefinition() 对 CosmeticThread 抛「找不到成员」；
   判成功只认：返回的 Feature 名字非空 + 类型 CosmeticThread + 截图见孔口牙线。
5. 纯注释特征：体积/表面积一点不变（实测 9665.950 / 4398.1 加前加后相同），不是失败。
6. 直径/深度单位：Diameter、Depth 传**米**（0.012 = 12 mm）；端点/盲孔深度 Depth=0 即可。
"""
import re

import sw_com
from sw_forge_runtime import _sw, _target_doc, log

MM = 0.001  # 米→毫米换算（SW 内部用米）

# swCosmeticStandardType_e（swconst.tlb 实读）
STANDARD_ENUM = {
    "ansi inch": 0, "ansi_inch": 0, "ansii": 0,
    "ansi metric": 1, "ansi_metric": 1, "ansim": 1,
    "bsi": 2, "dme": 3, "din": 4,
    "hasco metric": 5, "hasco_metric": 5, "helicoil inch": 6, "helicoil_inch": 6,
    "helicoil metric": 7, "helicoil_metric": 7,
    "iso": 8, "jis": 9, "pcs": 10, "progressive": 11, "superior": 12,
    "gb": 13, "ks": 14, "is": 15, "as": 16, "none": -2,
}

# swCosmeticEndConditions_e（swconst.tlb 实读）
END_ENUM = {
    "blind": 0, "盲孔": 0,
    "blind_up_to_next": 1, "uptonext": 1, "到下一面": 1,
    "through": 2, "通孔": 2, "贯穿": 2,
    "blind_2dia": 3, "blind2dia": 3, "2dia": 3,
}


def _parse_standard(v):
    if isinstance(v, bool):
        raise sw_com.SwError("BAD_REQUEST：standard 传字符串（GB/ISO/ANSI Metric…）或枚举整数")
    if isinstance(v, int):
        return v
    key = str(v if v not in (None, "") else "GB").strip().lower()
    if key in STANDARD_ENUM:
        return STANDARD_ENUM[key]
    if key.lstrip("-").isdigit():
        return int(key)
    raise sw_com.SwError(
        "BAD_REQUEST：不认识的螺纹标准 %r，可用：GB / ISO / ANSI Metric / ANSI Inch / "
        "BSI / DIN / JIS / KS / AS / None 或枚举整数" % (v,))


def _parse_end(v):
    if isinstance(v, bool):
        raise sw_com.SwError("BAD_REQUEST：end_type 传 through/blind/blind_up_to_next/blind_2dia 或 0..3")
    if isinstance(v, int):
        return v
    key = str(v if v not in (None, "") else "through").strip().lower()
    if key in END_ENUM:
        return END_ENUM[key]
    if key.isdigit():
        return int(key)
    raise sw_com.SwError(
        "BAD_REQUEST：不认识的终止条件 %r，可用：through / blind / blind_up_to_next / blind_2dia" % (v,))


def _diameter_from_size(size):
    """从 "M12x1.75" / "M12" 里抠出公称直径（mm）；抠不到返回 None。"""
    m = re.match(r"^\s*[Mm]\s*(\d+(?:\.\d+)?)", str(size or ""))
    return float(m.group(1)) if m else None


def cosmetic_thread(args):
    """给圆边加装饰螺纹线（牙线标注）。

    args:
      edge_point_mm: [x,y,z] 圆边上任一点（模型坐标 mm；圆边给圆周上的点，别给圆心）
      standard:      GB（默认）/ ISO / ANSI Metric / ANSI Inch / BSI / DIN / JIS … 或枚举整数
      standard_type: 标准类型文字，默认 "机械螺纹"
      size:          尺寸标注，默认 "M12x1.75"（同时用来解析直径）
      diameter_mm:   螺纹大径（mm），缺省从 size 解析（M12x1.75 → 12）
      end_type:      through（默认）/ blind / blind_up_to_next / blind_2dia 或 0..3
      depth_mm:      blind 时的深度 mm，默认 0
      note:          标注文本，缺省同 size

    例：`{"op":"cosmetic_thread","edge_point_mm":[6.1,20,0],"size":"M12x1.75"}`
    回包带 name（装饰螺纹线N）、featureType（CosmeticThread）、实际传入的七元组。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)

    pt = args.get("edge_point_mm")
    if not (isinstance(pt, (list, tuple)) and len(pt) == 3):
        raise sw_com.SwError(
            "BAD_REQUEST：给 edge_point_mm:[x,y,z]（mm，圆边上一点的模型坐标）")
    px, py, pz = (float(pt[0]) * MM, float(pt[1]) * MM, float(pt[2]) * MM)

    size = str(args.get("size") or "M12x1.75").strip()
    standard = _parse_standard(args.get("standard"))
    std_type = str(args.get("standard_type") or "机械螺纹")
    end_type = _parse_end(args.get("end_type"))
    depth_mm = float(args.get("depth_mm", 0.0) or 0.0)
    note = str(args.get("note") or size)

    dia_mm = args.get("diameter_mm")
    if dia_mm in (None, ""):
        dia_mm = _diameter_from_size(size)
    if dia_mm is None or float(dia_mm) <= 0:
        raise sw_com.SwError(
            "BAD_REQUEST：从 size=%r 解析不出螺纹大径，请直接给 diameter_mm（mm）" % size)
    dia_m = float(dia_mm) * MM

    doc.ClearSelection2(True)
    selected = False
    try:
        selected = bool(doc.Extension.SelectByID2(
            "", "EDGE", px, py, pz, False, 0, sw_com.empty_dispatch(), 0))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("SELECT_FAILED：选边时 COM 报错（%s）" % str(exc)[:160]) from exc
    if not selected:
        raise sw_com.SwError(
            "NO_EDGE：在 (%.2f, %.2f, %.2f) mm 没选中任何边。圆边取**圆周上**的点"
            "（如孔口倒角圆边 r=6.1、y=20 → [6.1, 20, 0]），别给圆心或轴上的点。"
            % (float(pt[0]), float(pt[1]), float(pt[2])))

    feat = None
    try:
        feat = doc.FeatureManager.InsertCosmeticThread3(
            int(standard), std_type, size, dia_m, int(end_type), depth_mm * MM, note)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "COSMETIC_THREAD_FAILED：InsertCosmeticThread3 抛错（%s）；"
            "检查标准枚举/尺寸字符串/直径是否合法" % str(exc)[:160]) from exc
    if feat is None:
        raise sw_com.SwError(
            "COSMETIC_THREAD_FAILED：InsertCosmeticThread3 返回空。"
            "选中的边必须是圆边（孔口/外圆），标准/尺寸字符串要合法（如 GB + \"M12x1.75\"）。")

    name = ""
    kind = ""
    try:
        name = str(sw_com._value(feat, "Name") or "")
    except Exception as exc:  # noqa: BLE001
        log("装饰螺纹线读名字失败：%s" % exc)
    try:
        kind = str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception as exc:  # noqa: BLE001
        log("装饰螺纹线读类型失败：%s" % exc)

    return {
        "ok": True,
        "name": name,
        "featureType": kind,
        "standard": int(standard),
        "standardType": std_type,
        "size": size,
        "diameterMm": round(float(dia_mm), 3),
        "endType": int(end_type),
        "depthMm": depth_mm,
        "note": note,
        "edgePointMm": [float(pt[0]), float(pt[1]), float(pt[2])],
        "message": "已加装饰螺纹线 %s（%s %s，大径 Ø%g mm）；注解特征，体积/表面积不变；"
                   "在特征树「注解」文件夹下（顶层 Feature 链看不到，用 FeatureByName 找）"
                   % (name, std_type, size, float(dia_mm)),
    }


OPS = {
    "cosmetic_thread": cosmetic_thread,
}