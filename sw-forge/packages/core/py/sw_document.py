"""SolidWorks 文档生命周期、活动文档与状态读取（sw_com 拆分模块）。"""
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
    DOC_TYPE_NAMES,
    PREF_DEFAULT_TEMPLATE,
    PROGID,
    SW_DOC_DRAWING,
    SwError,
    SwStatus,
    TEMPLATE_NAMES,
    _byref_int,
    _doc_type,
    _require_win32com,
    _value,
    connect,
    sw_process_id,
)

def active_doc(sw):
    doc = sw.ActiveDoc
    if doc is None:
        raise SwError("SW 在运行，但当前没有打开的文档")
    return doc


def active_doc_or_none(sw):
    """`sw.ActiveDoc` 的空安全版：没有文档时给 None，不抛。

    用来做"激活成功了吗"的回读校验——这里要的是"有没有"，不是"必须有"。
    """
    try:
        return sw.ActiveDoc
    except Exception:  # noqa: BLE001
        return None


def doc_config(doc) -> str:
    """活动配置名；工程图没有模型配置，退回当前图纸名作稳定身份。

    工程图的 ConfigurationManager.ActiveConfiguration 在 SW2024 下为空，
    旧实现返回 ""，导致 doc_guard 的 M3 身份校验把 save 等写操作误拦成
    SW_DOCUMENT_STATE_UNAVAILABLE。工程图按当前图纸名 `图纸:<name>`
    作为 configuration 身份，换图纸会触发身份不一致，语义同样成立。
    """
    try:
        cfg = str(doc.ConfigurationManager.ActiveConfiguration.Name)
        if cfg:
            return cfg
    except Exception:  # noqa: BLE001
        pass
    try:
        if _doc_type(doc) == SW_DOC_DRAWING:
            sheet = _value(doc, "GetCurrentSheet")
            name = str(_value(sheet, "GetName") or "")
            if name:
                return "图纸:%s" % name
    except Exception:  # noqa: BLE001
        pass
    return ""


SW_SET_THIS_CONFIG = 1


SW_SET_ALL_CONFIGS = 2


SW_SET_SPECIFIC_CONFIG = 3


def doc_configs(doc) -> list[str]:
    """按模型里的顺序返回全部配置名；失败返回空列表。"""
    try:
        names = _value(doc, "GetConfigurationNames") or []
        return [str(n) for n in names]
    except Exception:  # noqa: BLE001
        return []


def config_variant(name: str):
    """构造 SetSystemValue3 / SetSuppression2 需要的单配置 BSTR 数组。"""
    if pythoncom is None or VARIANT is None:
        raise SwError("COM_ERROR：缺少 pywin32，无法构造配置数组")
    try:
        return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [str(name)])
    except Exception as exc:  # noqa: BLE001
        raise SwError("COM_ERROR：构造配置数组失败（%s）" % exc) from exc


def read_dim_config_si(dim, config_name: str = "", active_name: str = "") -> float:
    """读指定配置的尺寸系统值（米/弧度）。

    多配置下必须按配置名走 IDimension.GetSystemValue2；只读 SystemValue
    读到的是活动配置。SW2024 SP0.1 若 GetSystemValue2 对活动配置返回空，
    再退回 SystemValue（只在配置名确实是活动配置时退回，避免读错配置）。
    """
    if config_name:
        try:
            val = _value(dim, "GetSystemValue2", config_name)
            if val is not None:
                return float(val)
        except Exception:  # noqa: BLE001
            pass
        if active_name and config_name == active_name:
            return float(_value(dim, "SystemValue"))
        raise SwError(
            "READ_DIM_FAILED：读不到配置 %s 的尺寸值（GetSystemValue2 返回空）"
            % config_name
        )
    return float(_value(dim, "SystemValue"))


def write_dim_config_si(
    dim,
    value_si: float,
    config_name: str = "",
    which: int | None = None,
    config_names=None,
):
    """写尺寸系统值。给了 config_name 就按该配置 SET_SPECIFIC_CONFIG 写。

    SW2024 SP0.1 实测：SetSystemValue3(..., SET_ALL_CONFIGS=2, None) 对非活动
    配置会静默读回 0；逐配置 SET_SPECIFIC_CONFIG=3 写入/回读稳定（Q9/Q13）。
    """
    if config_name:
        return dim.SetSystemValue3(
            float(value_si), SW_SET_SPECIFIC_CONFIG, config_variant(config_name)
        )
    return dim.SetSystemValue3(
        float(value_si),
        SW_SET_THIS_CONFIG if which is None else which,
        config_names,
    )


def doc_update_stamp(doc) -> int | None:
    """文档更新戳（IModelDoc2.GetUpdateStamp）。每次模型更新会变，读不到返回 None。"""
    try:
        return int(_value(doc, "GetUpdateStamp"))
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- 文档单位与文件元数据
# swLengthUnit_e / swAngleUnit_e / swFractionDisplay_e（SW2025 swconst.tlb 实读）。
SW_LENGTH_UNIT_NAMES = {
    0: "mm", 1: "cm", 2: "m", 3: "in", 4: "ft", 5: "ft-in",
    6: "angstrom", 7: "nm", 8: "micron", 9: "mil", 10: "uin",
}
SW_ANGLE_UNIT_NAMES = {0: "deg", 1: "deg_min", 2: "deg_min_sec", 3: "rad"}
SW_UNIT_DISPLAY_NAMES = {0: "none", 1: "decimal", 2: "fraction"}

_SW_LENGTH_ALIASES = {
    "mm": "mm", "millimeter": "mm", "millimetre": "mm", "millimeters": "mm",
    "cm": "cm", "centimeter": "cm", "centimetre": "cm", "centimeters": "cm",
    "m": "m", "meter": "m", "metre": "m", "meters": "m", "metres": "m",
    "in": "in", "inch": "in", "inches": "in",
    "ft": "ft", "foot": "ft", "feet": "ft",
    "ft-in": "ft-in", "ft_in": "ft-in", "ftin": "ft-in", "feet-inches": "ft-in",
    "angstrom": "angstrom", "angstroms": "angstrom",
    "nm": "nm", "nanometer": "nm", "nanometre": "nm", "nanometers": "nm",
    "micron": "micron", "microns": "micron", "um": "micron", "µm": "micron", "μm": "micron",
    "micrometer": "micron", "micrometre": "micron",
    "mil": "mil", "mils": "mil",
    "uin": "uin", "microinch": "uin", "microinches": "uin", "µin": "uin", "μin": "uin",
    # SolidWorks 单位接口把 5 写作 in_micro；按语义归到微英寸（uin），不冒充 micron
    "in_micro": "uin",
}
_SW_ANGLE_ALIASES = {
    "deg": "deg", "degree": "deg", "degrees": "deg",
    "deg_min": "deg_min", "degmin": "deg_min", "deg-min": "deg_min",
    "deg_min_sec": "deg_min_sec", "degminsec": "deg_min_sec", "deg-min-sec": "deg_min_sec",
    "dms": "deg_min_sec",
    "rad": "rad", "radian": "rad", "radians": "rad",
}
_SW_DISPLAY_ALIASES = {
    "none": "none", "decimal": "decimal", "dec": "decimal",
    "fraction": "fraction", "frac": "fraction",
}
SW_LENGTH_UNIT_IDS = {v: k for k, v in SW_LENGTH_UNIT_NAMES.items()}
SW_ANGLE_UNIT_IDS = {v: k for k, v in SW_ANGLE_UNIT_NAMES.items()}
SW_UNIT_DISPLAY_IDS = {v: k for k, v in SW_UNIT_DISPLAY_NAMES.items()}


def _units_raw(doc) -> tuple[list[int], list[int]]:
    """读 IModelDoc2.GetUnits / GetAngularUnits 的原始 5 元组（转成 int 列表）。"""
    lin = _value(doc, "GetUnits")
    ang = _value(doc, "GetAngularUnits")
    if not isinstance(lin, (tuple, list)) or len(lin) < 4:
        raise SwError("UNITS_READ_FAILED：GetUnits 返回异常 %r" % (lin,))
    if not isinstance(ang, (tuple, list)) or len(ang) < 4:
        raise SwError("UNITS_READ_FAILED：GetAngularUnits 返回异常 %r" % (ang,))
    lin_out = [int(x) for x in lin[:5]]
    ang_out = [int(x) for x in ang[:5]]
    while len(lin_out) < 5:
        lin_out.append(0)
    while len(ang_out) < 5:
        ang_out.append(0)
    return lin_out, ang_out


def _parse_units_view(lin: list[int], ang: list[int]) -> dict[str, Any]:
    lin_type, lin_fmt, lin_denom, lin_digits, lin_round = lin[:5]
    ang_type, ang_fmt, ang_denom, ang_digits, ang_round = ang[:5]
    linear = SW_LENGTH_UNIT_NAMES.get(int(lin_type), "unknown(%s)" % lin_type)
    angular = SW_ANGLE_UNIT_NAMES.get(int(ang_type), "unknown(%s)" % ang_type)
    lin_fmt_name = SW_UNIT_DISPLAY_NAMES.get(int(lin_fmt), "unknown(%s)" % lin_fmt)
    ang_fmt_name = SW_UNIT_DISPLAY_NAMES.get(int(ang_fmt), "unknown(%s)" % ang_fmt)
    return {
        "linearUnit": linear,
        "linearUnitId": int(lin_type),
        "linearFormat": lin_fmt_name,
        "linearFormatId": int(lin_fmt),
        "linearDecimals": int(lin_digits),
        "fractionDenominator": int(lin_denom),
        "roundToFraction": bool(lin_round),
        "angularUnit": angular,
        "angularUnitId": int(ang_type),
        "angularFormat": ang_fmt_name,
        "angularFormatId": int(ang_fmt),
        "angularDecimals": int(ang_digits),
        "angularFractionDenominator": int(ang_denom),
        "angularRoundToFraction": bool(ang_round),
        "linearRaw": [int(x) for x in lin[:5]],
        "angularRaw": [int(x) for x in ang[:5]],
        "summary": "%s / %s" % (linear, angular),
        "detail": "线性 %s·%s %d 位；角度 %s·%s %d 位" % (
            linear, lin_fmt_name, int(lin_digits), angular, ang_fmt_name, int(ang_digits)),
    }


def read_units(doc) -> dict[str, Any]:
    """读文档单位（线性 + 角度），返回规范化名称、显示格式、小数位与原始数组。"""
    lin, ang = _units_raw(doc)
    return _parse_units_view(lin, ang)


def _units_pick(args, keys, label):
    for key in keys:
        if isinstance(args, dict) and key in args and args[key] is not None:
            val = args[key]
            if isinstance(val, str) and not val.strip():
                continue
            return val
    return None


def _units_bool(value, label: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise SwError("BAD_REQUEST：%s 必须是布尔值（true/false）" % label)


def _units_int(value, label: str, lo: int, hi: int) -> int:
    if isinstance(value, bool):
        raise SwError("BAD_REQUEST：%s 必须是 %d–%d 的整数" % (label, lo, hi))
    try:
        num = int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        raise SwError("BAD_REQUEST：%s 必须是 %d–%d 的整数" % (label, lo, hi))
    if num < lo or num > hi:
        raise SwError("BAD_REQUEST：%s 超出范围 %d–%d（收到 %s）" % (label, lo, hi, value))
    return num


def _units_choice(value, aliases, ids, label: str) -> int:
    if isinstance(value, bool):
        raise SwError("BAD_REQUEST：%s 不是合法取值 %r" % (label, value))
    if isinstance(value, int) or (isinstance(value, str) and value.strip().isdigit()):
        num = int(str(value).strip()) if isinstance(value, str) else int(value)
        if num in ids.values():
            return num
    key = str(value).strip().lower()
    if key in aliases:
        return ids[aliases[key]]
    raise SwError(
        "BAD_REQUEST：不认识的 %s %r。可用：%s"
        % (label, value, "、".join(sorted(set(aliases.values())))))


def parse_units_args(args) -> dict[str, Any] | None:
    """解析 units 的写入参数；没有任何写入字段返回 None（只读调用）。"""
    raw_linear = _units_pick(args, ("linear", "linearUnit", "linear_unit"), "linear")
    raw_angular = _units_pick(args, ("angular", "angularUnit", "angular_unit"), "angular")
    raw_dec = _units_pick(args, ("decimals", "decimalPlaces", "decimal_places"), "decimals")
    raw_ang_dec = _units_pick(args, ("angularDecimals", "angular_decimals"), "angularDecimals")
    raw_fmt = _units_pick(args, ("linearFormat", "linear_format", "linearDisplay", "linear_display"), "linearFormat")
    raw_denom = _units_pick(args, ("fractionDenominator", "fraction_denominator"), "fractionDenominator")
    raw_round = _units_pick(args, ("roundToFraction", "round_to_fraction"), "roundToFraction")
    if all(v is None for v in (raw_linear, raw_angular, raw_dec, raw_ang_dec, raw_fmt, raw_denom, raw_round)):
        return None
    spec: dict[str, Any] = {}
    if raw_linear is not None:
        spec["linearUnitId"] = _units_choice(raw_linear, _SW_LENGTH_ALIASES, SW_LENGTH_UNIT_IDS, "linearUnit")
    if raw_angular is not None:
        spec["angularUnitId"] = _units_choice(raw_angular, _SW_ANGLE_ALIASES, SW_ANGLE_UNIT_IDS, "angularUnit")
    if raw_dec is not None:
        spec["linearDecimals"] = _units_int(raw_dec, "decimals", 0, 8)
    if raw_ang_dec is not None:
        spec["angularDecimals"] = _units_int(raw_ang_dec, "angularDecimals", 0, 8)
    if raw_fmt is not None:
        spec["linearFormatId"] = _units_choice(raw_fmt, _SW_DISPLAY_ALIASES, SW_UNIT_DISPLAY_IDS, "linearFormat")
    if raw_denom is not None:
        spec["fractionDenominator"] = _units_int(raw_denom, "fractionDenominator", 1, 256)
    if raw_round is not None:
        spec["roundToFraction"] = _units_bool(raw_round, "roundToFraction")
    return spec


def set_units(doc, spec: dict[str, Any]) -> dict[str, Any]:
    """写文档单位；只提交 spec 中给出的字段，保留其余原始设置；失败回滚并抛错。"""
    before_lin, before_ang = _units_raw(doc)
    lin = list(before_lin)
    ang = list(before_ang)
    linear_changed = False
    angular_changed = False
    if "linearUnitId" in spec:
        lin[0] = int(spec["linearUnitId"]); linear_changed = True
    if "linearFormatId" in spec:
        lin[1] = int(spec["linearFormatId"]); linear_changed = True
    if "fractionDenominator" in spec:
        lin[2] = int(spec["fractionDenominator"]); linear_changed = True
    if "linearDecimals" in spec:
        lin[3] = int(spec["linearDecimals"]); linear_changed = True
    if "roundToFraction" in spec:
        lin[4] = 1 if spec["roundToFraction"] else 0; linear_changed = True
    if "angularUnitId" in spec:
        ang[0] = int(spec["angularUnitId"]); angular_changed = True
    if "angularDecimals" in spec:
        ang[3] = int(spec["angularDecimals"]); angular_changed = True
    linear_changed = linear_changed and (lin[:5] != before_lin[:5])
    angular_changed = angular_changed and (ang[:4] != before_ang[:4])

    def _rollback():
        try:
            if linear_changed:
                doc.SetUnits(int(before_lin[0]), int(before_lin[1]), int(before_lin[2]),
                             int(before_lin[3]), bool(before_lin[4]))
        except Exception:  # noqa: BLE001
            pass
        try:
            if angular_changed:
                doc.SetAngularUnits(int(before_ang[0]), int(before_ang[1]),
                                    int(before_ang[2]), int(before_ang[3]))
        except Exception:  # noqa: BLE001
            pass

    try:
        if linear_changed:
            doc.SetUnits(int(lin[0]), int(lin[1]), int(lin[2]), int(lin[3]), bool(lin[4]))
        if angular_changed:
            doc.SetAngularUnits(int(ang[0]), int(ang[1]), int(ang[2]), int(ang[3]))
        after_lin, after_ang = _units_raw(doc)
        # 回读核验：请求的字段必须真的生效（SW 对非法分母/格式可能静默归一）
        mismatches = []
        if "linearUnitId" in spec and after_lin[0] != lin[0]:
            mismatches.append("linearUnit")
        if "linearFormatId" in spec and after_lin[1] != lin[1]:
            mismatches.append("linearFormat")
        if "fractionDenominator" in spec and after_lin[2] != lin[2]:
            mismatches.append("fractionDenominator")
        if "linearDecimals" in spec and after_lin[3] != lin[3]:
            mismatches.append("linearDecimals")
        if "roundToFraction" in spec and bool(after_lin[4]) != bool(lin[4]):
            mismatches.append("roundToFraction")
        if "angularUnitId" in spec and after_ang[0] != ang[0]:
            mismatches.append("angularUnit")
        if "angularDecimals" in spec and after_ang[3] != ang[3]:
            mismatches.append("angularDecimals")
        if mismatches:
            raise SwError("UNITS_NOT_APPLIED：回读不一致的字段 %s" % ", ".join(mismatches))
    except Exception as exc:
        _rollback()
        if isinstance(exc, SwError):
            raise
        raise SwError("UNITS_WRITE_FAILED：%s: %s" % (type(exc).__name__, exc))

    changed = (before_lin[:5] != after_lin[:5]) or (before_ang[:5] != after_ang[:5])
    # SolidWorks 的单位设置不会把 GetSaveFlag 置脏；若不显式置脏，close(save=true)
    # 会因 dirty=false 跳过保存导致单位改动丢失。只在确有变化时置脏。
    dirty_after = is_dirty(doc)
    if changed:
        try:
            _value(doc, "SetSaveFlag")
            dirty_after = is_dirty(doc)
        except Exception:  # noqa: BLE001
            pass
    return {
        "changed": changed,
        "dirty": dirty_after,
        "before": _parse_units_view(before_lin, before_ang),
        "after": _parse_units_view(after_lin, after_ang),
    }


def doc_file_info(doc) -> dict[str, Any]:
    """已落盘文档的文件系统元数据：mtime（本地时间）与字节大小；未落盘返回空值。"""
    out: dict[str, Any] = {"fileMtime": "", "fileSize": None}
    path = doc_path(doc)
    if path and os.path.isfile(path):
        try:
            st = os.stat(path)
            out["fileMtime"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))
            out["fileSize"] = int(st.st_size)
        except OSError:
            pass
    return out


def get_status() -> SwStatus:
    try:
        sw = connect()
        pid = sw_process_id(sw)
        extra = {"processId": pid} if pid is not None else {}
        doc = sw.ActiveDoc
        if doc is None:
            return SwStatus(running=True, error="SW 在运行，但当前没有打开的文档", extra=extra)
        doc_type = int(_value(doc, "GetType"))
        info = {
            "title": str(_value(doc, "GetTitle")),
            "path": str(_value(doc, "GetPathName")),
            "type": DOC_TYPE_NAMES.get(doc_type, f"未知({doc_type})"),
            "typeId": doc_type,
            "configuration": doc_config(doc),
            "processId": pid,
            "updateStamp": doc_update_stamp(doc),
        }
        # 单位/材质/配置/路径/更新信息摘要；单项失败降级成 *Error，不拖垮 status
        try:
            from sw_read import doc_summary
            summary = doc_summary(doc)
            for key in ("configuration", "configurations", "updateStamp", "dirty",
                        "readOnly", "fileMtime", "fileSize", "units", "material"):
                if key in summary:
                    info[key] = summary[key]
            for key in ("unitsError", "materialError", "fileInfoError"):
                if key in summary:
                    info[key] = summary[key]
        except Exception as exc:  # noqa: BLE001
            info["metadataError"] = "%s: %s" % (type(exc).__name__, exc)
        return SwStatus(running=True, document=info, extra=extra)
    except SwError as exc:
        return SwStatus(running=False, error=str(exc))
    except Exception as exc:  # noqa: BLE001
        return SwStatus(running=True, error=f"读取活动文档失败：{type(exc).__name__}: {exc}")


def needs_rebuild(doc) -> Any:
    """文档是否需要重建（True/False）；读不到返回 None，调用方别把 None 当 False。"""
    try:
        return bool(_value(doc.Extension, "NeedsRebuild2"))
    except Exception:  # noqa: BLE001
        pass
    try:
        return bool(_value(doc, "GetRebuildFlag"))
    except Exception:  # noqa: BLE001
        return None


def open_documents(sw) -> list:
    """当前打开的所有文档（本机 GetDocuments 是属性，空时返回 None）。

    **2026-12-13 修正（B4）**：集合里会混进坏 dispatch —— 遍历时对某一项取
    `GetBodies2` 会抛 `AttributeError: GetDocuments.GetBodies2`（那项根本不是
    文档对象）。现在用"读得到标题"当健康判据：一旦发现坏项，整份列表换成
    `FirstDocument`/`GetNext` 链的结果（链上没有这种混合）。`focus_doc` 也
    吃这个函数，所以它顺带变稳。
    """
    try:
        raw = _value(sw, "GetDocuments")
    except Exception:  # noqa: BLE001
        return _open_documents_via_chain(sw)
    if raw is None:
        return []
    docs = [d for d in raw if d is not None] if isinstance(raw, (list, tuple)) else [raw]
    good = [d for d in docs if doc_title(d)]
    if len(good) == len(docs):
        return good
    chained = _open_documents_via_chain(sw)
    return chained or good


def _open_documents_via_chain(sw) -> list:
    """`FirstDocument` → `GetNext` 链式遍历（GetDocuments 不可靠时的兜底）。"""
    out: list = []
    try:
        doc = _value(sw, "GetFirstDocument")
    except Exception:  # noqa: BLE001
        return out
    guard = 0
    while doc is not None and guard < 500:
        guard += 1
        out.append(doc)
        try:
            doc = _value(doc, "GetNext")
        except Exception:  # noqa: BLE001
            break
    return out


def same_document(a, b) -> bool:
    """两个 COM 文档引用是否指向同一文档。

    wrapper 身份不可靠：OpenDoc6 对已打开的文件可能返回新 wrapper 包同一个
    IUnknown，`a is b` 会误判成两个文档。标题 + 路径比对最稳——open 只开
    磁盘文件，路径必非空，重复路径即同一文档。
    """
    try:
        return doc_title(a) == doc_title(b) and doc_path(a) == doc_path(b)
    except Exception:  # noqa: BLE001
        return a == b


def doc_title(doc) -> str:
    try:
        return str(_value(doc, "GetTitle"))
    except Exception:  # noqa: BLE001
        return ""


def doc_path(doc) -> str:
    try:
        return str(_value(doc, "GetPathName"))
    except Exception:  # noqa: BLE001
        return ""


def _activate_doc_by_name(sw, name: str) -> bool:
    """把指定文档切到活动位，两种 COM 绑定都兜。

    2026-12-13 实测（G24 卡点）：本机 gen_py 早期绑定下 ActivateDoc3/2 的 Errors 参数
    必须是普通 int，传 VARIANT 直接 TypeError；动态绑定那边反过来只认 VARIANT byref。
    旧实现只试 VARIANT，TypeError 又被裸 except 吞掉 —— 于是"需要真的切换时必然失败"，
    只有目标本来就在活动位时才看起来正常。这里 plain 先试、VARIANT 兜底。

    **2026-12-13 修正（B3）**：光"不抛异常"不等于切过去了。本机实测
    `ActivateDoc3("紧箍咒-整体.SLDPRT", False, 0, 0)` 返回 `(<COMObject>, 0)`
    看起来成功，`ActiveDoc` 却仍是空壳「零件78」——只给标题不生效，**传全路径
    才真的切**。现在每次调用后都回读活动文档比对，对不上继续换候选/换调用形式，
    全都不成才返回 False。调用方拿到 False 就应该停，别继续读 ActiveDoc。
    """
    target = str(name or "").strip()
    if not target:
        return False

    # 候选：原样、绝对路径、剥掉工程图「 - 图纸N」后缀的裸名
    cands: list[str] = []

    def _add(value: str) -> None:
        value = str(value or "").strip()
        if value and value not in cands:
            cands.append(value)

    _add(target)
    _add(target.split(" - 图纸")[0])
    try:
        _add(os.path.abspath(os.path.expanduser(target)))
    except Exception:  # noqa: BLE001
        pass

    # 只给标题时自己反查全路径：本机"传标题"切不过去，"传路径"才行。
    try:
        wanted = {os.path.basename(os.path.normcase(c.split(" - 图纸")[0])) for c in cands}
        doc = _value(sw, "GetFirstDocument")
        guard = 0
        while doc is not None and guard < 200:
            guard += 1
            title = os.path.normcase(doc_title(doc).split(" - 图纸")[0].strip())
            if title and os.path.basename(title) in wanted:
                _add(doc_path(doc))
            doc = _value(doc, "GetNext")
    except Exception:  # noqa: BLE001
        pass

    for cand in cands:
        if _active_matches(sw, cand):  # 本来就在活动位，省一次切换
            return True
        for call in (
            lambda c=cand: sw.ActivateDoc3(c, False, 0, 0),
            lambda c=cand: sw.ActivateDoc2(c, False, 0),
            lambda c=cand: sw.ActivateDoc3(c, False, 0, _byref_int(0)),
            lambda c=cand: sw.ActivateDoc2(c, False, _byref_int(0)),
        ):
            try:
                call()
            except Exception:  # noqa: BLE001
                continue
            if _active_matches(sw, cand):
                return True
    return False


def _active_matches(sw, wanted: str) -> bool:
    """活动文档是不是 `wanted`（标题 / 全路径 / 文件名尾，均剥「 - 图纸N」）。"""
    try:
        doc = sw.ActiveDoc
    except Exception:  # noqa: BLE001
        return False
    if doc is None:
        return False
    want = os.path.normcase(str(wanted or "").strip().split(" - 图纸")[0])
    if not want:
        return False
    want_base = os.path.basename(want)
    try:
        title = os.path.normcase(doc_title(doc).split(" - 图纸")[0].strip())
        path = os.path.normcase(doc_path(doc))
    except Exception:  # noqa: BLE001
        return False
    if not title:
        return False
    if want in (title, path):
        return True
    return want_base in (os.path.basename(title), os.path.basename(path)) and bool(want_base)


def open_document_by_path(sw, path: str, doc_type: int, options: int = 1):
    """按路径打开文档，两种 COM 绑定都兜。返回 (doc, errs, warns)。

    2026-12-13 实测（BOM 探针逼出来的，与 focus_doc 同根因）：本机 gen_py 早期绑定下
    `OpenDoc6` 的 Errors/Warnings 必须是普通 int，传 `_byref_int()` 的 VARIANT 直接
    `TypeError: int() argument ... not 'VARIANT'`，旧实现把整个 open op 打死。
    这里 plain (..., 0, 0) 先试、VARIANT byref 兜底。
    """
    attempts = (
        lambda: sw.OpenDoc6(path, doc_type, options, "", 0, 0),
        lambda: sw.OpenDoc6(path, doc_type, options, "",
                            _byref_int(0), _byref_int(0)),
    )
    last_error = None
    for call in attempts:
        try:
            got = call()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            continue
        if isinstance(got, tuple):
            doc, errs, warns = (list(got) + [0, 0])[:3]
            return doc, getattr(errs, "value", errs), getattr(warns, "value", warns)
        return got, 0, 0
    if last_error is not None:
        raise SwError("COM_ERROR：OpenDoc6 调用失败（%s: %s）"
                      % (type(last_error).__name__, str(last_error)[:160]))
    return None, 0, 0


# 外来 CAD 导入偏好（swconst.tlb 实读，2026-12-26）：可编辑导入必须关 3D Interconnect、
# 多实体作为零件数据导入，避免导入成不可编辑的链接/装配结构。
_IMPORT_PREF_3D_INTERCONNECT = 691   # swMultiCAD_Enable3DInterconnect (toggle)
_IMPORT_PREF_MULTIBODY_AS_PART = 220  # swImportMultBodyAsPartData (toggle)
_IMPORT_PREF_NEUTRAL_ASM_MAPPING = 579  # swImportNeutralAssemblyStructureMapping (int)
_IMPORT_PREF_NEUTRAL_ASM_MAPPING_VALUE = 2


def import_foreign_document(sw, path: str, editable: bool = False):
    """导入外来 CAD 文件（STEP/IGES 等）为临时 SolidWorks 文档。

    OpenDoc6 对 STEP/STP/IGS/IGES 返回 2097152；实测走
    `GetImportFileData(path)` 取默认导入选项，再 `LoadFile4(path, "r", importData, errors)`，
    errors 用 byref I4，返回 ``(doc, errors_value)``。载入后文档是无路径临时零件
    （标题 model.SLDPRT），调用方负责导出/关闭。

    ``editable=True`` 时按可编辑零件导入的最佳实践切换导入偏好
    （关 3D Interconnect、多实体作零件数据、中性装配结构映射=2，并设
    ``MapConfigurationData=False``），在 finally 中恢复原偏好；用于 STEP/IGES
    可编辑零件导入。
    """
    saved_prefs = None
    if editable:
        try:
            old_ic = _value(sw, "GetUserPreferenceToggle", _IMPORT_PREF_3D_INTERCONNECT)
            old_mb = _value(sw, "GetUserPreferenceToggle", _IMPORT_PREF_MULTIBODY_AS_PART)
            old_map = _value(sw, "GetUserPreferenceIntegerValue", _IMPORT_PREF_NEUTRAL_ASM_MAPPING)
            saved_prefs = (old_ic, old_mb, old_map)
            _value(sw, "SetUserPreferenceToggle", _IMPORT_PREF_3D_INTERCONNECT, False)
            _value(sw, "SetUserPreferenceToggle", _IMPORT_PREF_MULTIBODY_AS_PART, True)
            _value(sw, "SetUserPreferenceIntegerValue", _IMPORT_PREF_NEUTRAL_ASM_MAPPING,
                   _IMPORT_PREF_NEUTRAL_ASM_MAPPING_VALUE)
        except Exception as exc:  # noqa: BLE001
            if saved_prefs is not None:
                _restore_import_prefs(sw, saved_prefs)
            raise SwError("CAD_IMPORT_FAILED：设置可编辑导入偏好失败（%s: %s）"
                          % (type(exc).__name__, str(exc)[:160])) from exc
    try:
        if VARIANT is None:
            _require_win32com()
        try:
            import_data = _value(sw, "GetImportFileData", path)
        except Exception as exc:  # noqa: BLE001
            raise SwError("CAD_IMPORT_FAILED：GetImportFileData 失败（%s: %s）"
                          % (type(exc).__name__, str(exc)[:160])) from exc
        if import_data is None:
            raise SwError("CAD_IMPORT_FAILED：SolidWorks 未返回导入选项（GetImportFileData=None）：%s" % path)
        if editable:
            try:
                import_data.MapConfigurationData = False
            except Exception:  # noqa: BLE001
                pass
        errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)

        def _call(target):
            got = _value(target, "LoadFile4", path, "r", import_data, errors)
            return got

        last_error = None
        doc = None
        for attempt in ("bound", "dynamic"):
            try:
                if attempt == "bound":
                    doc = _call(sw)
                else:
                    ole = getattr(sw, "_oleobj_", None)
                    if ole is None:
                        raise SwError("CAD_IMPORT_FAILED：无法取得 SolidWorks 的 _oleobj_ 以重试 LoadFile4")
                    from win32com.client import dynamic as _win32_dynamic
                    dyn = _win32_dynamic.DumbDispatch(ole, PROGID)
                    doc = _call(dyn)
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt == "bound":
                    continue
                raise SwError("CAD_IMPORT_FAILED：LoadFile4 失败（%s: %s）"
                              % (type(exc).__name__, str(exc)[:200])) from exc
        if isinstance(doc, (tuple, list)):
            vals = list(doc)
            doc = vals[0] if vals else None
        err_val = getattr(errors, "value", 0)
        if doc is None:
            raise SwError("CAD_IMPORT_FAILED：LoadFile4 未返回文档（errors=%s）：%s" % (err_val, path))
        return doc, err_val
    finally:
        if saved_prefs is not None:
            _restore_import_prefs(sw, saved_prefs)


def _restore_import_prefs(sw, saved_prefs) -> None:
    """恢复外来 CAD 导入偏好；恢复失败不覆盖主流程结果，静默保留。"""
    old_ic, old_mb, old_map = saved_prefs
    for name, args in (
        ("SetUserPreferenceToggle", (_IMPORT_PREF_3D_INTERCONNECT, old_ic)),
        ("SetUserPreferenceToggle", (_IMPORT_PREF_MULTIBODY_AS_PART, old_mb)),
        ("SetUserPreferenceIntegerValue", (_IMPORT_PREF_NEUTRAL_ASM_MAPPING, old_map)),
    ):
        try:
            _value(sw, name, *args)
        except Exception:  # noqa: BLE001
            pass


def focus_doc(sw, name: str = ""):
    """按标题 / 全路径 / 文件名尾匹配定位文档，并把它激活（草图必须活动文档）。

    激活后必须回读 `sw.ActiveDoc` 校验：SW 在弹窗、模态保存或状态锁定时
    `ActivateDoc3` 会"调用成功但不真的切过去"，此时直接返回 ActiveDoc 等于
    把别的文档（常见是抢了活动位的空壳「零件1」）当成目标件读，读出来的数
    据全是错的还看不出来。校验不过就抛 ACTIVATE_FAILED，让调用方立刻停。
    """
    if not name:
        return active_doc(sw)
    target = name.strip()
    # 工程图的标题是「文件名 - 图纸N」，切过图纸就变。调用方常拿上一轮拿到的
    # 标题来调（尤其多图纸流程），所以第一轮没命中时，把" - 图纸N"剥掉再比一轮。
    # 注意必须两轮分开：图纸与同名装配体（xxx.SLDASM ↔ xxx - 图纸1）的裸名相同，
    # 混在一轮里会先撞上装配体（G26 踩过，焦点被拉回 asm）。
    bare = target.split(" - 图纸")[0].strip() if " - 图纸" in target else target
    lowered = target.lower()
    bare_lowered = bare.lower()
    bare_stem = os.path.splitext(bare)[0].lower()

    def _path_key(value):
        text = str(value or "").strip().strip('"')
        if not text:
            return ""
        # 多次转义/拼接可能留下重复分隔符（如 out\\文件 或正反斜杠混用），
        # 归一后再比路径，否则明明开着该文档也会误报 DOC_NOT_OPEN。
        text = re.sub(r"[\\/]+", lambda _m: os.sep, text)
        try:
            text = os.path.normpath(text)
        except Exception:  # noqa: BLE001
            pass
        return text.lower()

    target_key = _path_key(bare)

    def _match(doc, allow_bare):
        title = doc_title(doc)
        path = doc_path(doc)
        path_key = _path_key(path)
        stem = os.path.splitext(os.path.basename(path))[0].lower()
        if (
            lowered in (title.lower(), path.lower())
            or (target_key and path_key == target_key)
            or (target_key and path_key.endswith(os.sep + target_key))
            or os.path.basename(path_key) == os.path.basename(target_key)
            or stem == lowered
        ):
            return True
        if not allow_bare:
            return False
        title_bare = title.split(" - 图纸")[0].strip().lower()
        # 裸名兜底只认工程图（标题带「 - 图纸N」）或裸名本身完全等于目标，
        # 避免把同名的 .SLDASM/.SLDPRT 当成工程图。
        return (bare_lowered == title.lower()
                or (bare_lowered in (title_bare, path.lower()) and " - 图纸" in title)
                or (bare_stem and bare_stem == stem and " - 图纸" in title))

    for allow_bare in (False, True):
        for doc in open_documents(sw):
            if not _match(doc, allow_bare):
                continue
            title = doc_title(doc)
            path = doc_path(doc)
            cur = active_doc_or_none(sw)
            if cur is not None and same_document(cur, doc):
                return cur
            # 刚保存/刚建完的文档偶尔"当场切不过去"，隔一拍就正常，所以给三次
            # 机会（标题 → 全路径 → 文件名），每次回读 ActiveDoc；三次都不成
            # 才认定是真锁住。只认回读结果，不看 ActivateDoc3 的返回值——
            # 本机它返回的是 COMObject，不是错误码。
            candidates = []
            for cand in (title, title.split(" - 图纸")[0].strip(), path,
                         os.path.basename(path)):
                if cand and cand not in candidates:
                    candidates.append(cand)
            got = title
            for attempt in range(3):
                for cand in candidates:
                    _activate_doc_by_name(sw, cand)
                    cur = active_doc_or_none(sw)
                    if cur is not None and same_document(cur, doc):
                        return cur
                    got = doc_title(cur) if cur is not None else "None"
                if attempt < 2:
                    time.sleep(0.2)
            raise SwError(
                f"ACTIVATE_FAILED：未能将活动文档切换到 {title!r}"
                f"（当前活动文档是 {got!r}，可能有模态弹窗或文档被锁定）"
            )
    # R6：只说"没有打开名为 X 的文档"，调用方只能靠猜下一个 doc 该传什么。
    # 把当前打开的都列出来（最多 6 个），一次就能改对。
    titles = []
    try:
        for doc in open_documents(sw):
            t = doc_title(doc) or "（未命名）"
            if t not in titles:
                titles.append(t)
    except Exception:  # noqa: BLE001
        pass
    if titles:
        extra = "；当前打开 %d 个：%s" % (len(titles), "、".join(titles[:6]))
        if len(titles) > 6:
            extra += " …"
    else:
        extra = "；当前没有打开任何文档"
    raise SwError(f"DOC_NOT_OPEN：没有打开名为 {name!r} 的文档{extra}")


def is_read_only(doc) -> bool:
    """文档是不是只读打开的（`IModelDoc2.IsOpenedReadOnly`，它是属性不是方法）。"""
    try:
        return bool(_value(doc, "IsOpenedReadOnly"))
    except Exception:  # noqa: BLE001
        return False


def is_dirty(doc) -> bool:
    """文档有没有未保存的改动（`GetSaveFlag`）。

    本机 SW2024 SP0.1 实测的四种状态：
      新建空壳            → False
      有实体、从未保存    → True
      已保存、未再改      → False
      已保存之后又改过    → True
    所以它能当"有改动"的判据，但不能当"是空壳"的判据（空壳也是 False）。
    """
    try:
        return bool(_value(doc, "GetSaveFlag"))
    except Exception:  # noqa: BLE001
        return False


def _ensure_rebuilt_before_save(doc) -> str:
    """保存前无条件重建，返回错误文案（空串=可保存）。

    SW 在文档仍处于待重建状态时调用 Save2/SaveAs 会弹
    「您想在保存前重建文档吗？」模态框，把 COM 调用方挂死。
    **不能只看 NeedsRebuild2**：2026-12-22 实机复现失败薄壁切除后
    `NeedsRebuild2=False`、`GetSaveFlag=True`，但直接 Save2 仍弹该框挂住；
    同文档先调 `EditRebuild3` 再 Save2 即 281 ms 正常落盘。
    因此这里每次都先 EditRebuild3，重建后再查仍待重建才中止保存。
    """
    try:
        ok = bool(_value(doc, "EditRebuild3"))
    except Exception as exc:  # noqa: BLE001
        return f"REBUILD_FAILED：保存前重建失败（{type(exc).__name__}: {exc}）"
    if not ok:
        # 2026-12-29 实机：干净工程图/只改自定义属性的工程图调用 EditRebuild3
        # 会返回 False（本机语义=没有需要重建的内容），并不代表重建失败；
        # 只要 NeedsRebuild2/GetRebuildFlag 仍不是 True，就允许继续 Save2
        #（Save2 期间有 ComponentSaveWatch 兜底组件保存提示框）。
        still = needs_rebuild(doc)
        if still is not True:
            return ""
        return "REBUILD_FAILED：EditRebuild3 返回 False，已中止保存"
    still = needs_rebuild(doc)
    if still is True:
        return ("NEEDS_REBUILD：保存前重建后文档仍处于待重建状态（请先修正特征错误）；"
                "已中止保存，避免弹「保存前重建文档」模态框卡死")
    return ""


def _save_modal_watch():
    """保存 COM 调用期间监视「Component documents must be saved」框并点 Save All。

    2026-12-29 实机：保存总装工程图时若引用零部件内存中仍是脏的，Save2 会弹该框
    并阻塞 COM 调用（桥表现成 dispatched 卡住）。看门狗用纯 Win32 后台线程处理，
    不依赖 COM，不会被主线程的 COM 阻塞拖住。
    """
    try:
        import sw_modal_watch
        pid = None
        try:
            pid = sw_process_id(connect())
        except Exception:  # noqa: BLE001
            pid = None
        return sw_modal_watch.ComponentSaveWatch(pid=pid)
    except Exception:  # noqa: BLE001
        return contextlib.nullcontext()


def save_dirty_referenced(sw, doc) -> dict[str, Any]:
    """保存前先把“正在打开且有未保存改动”的引用文档静默保存。

    背景：工程图/装配保存时，若引用的零件或子装配在内存里仍是脏的，
    SW 会弹「Component documents must be saved」模态框并卡住 COM。
    先对每个脏引用文档用 Save2(1) 静默保存（与 Save All 同语义），
    可让后续 Save2(0) 不再弹框。返回 {"ok":..., "saved":[{title,path,bytes}], "errors":[...]}。
    """
    out: dict[str, Any] = {"ok": True, "saved": [], "errors": []}
    try:
        current_path = os.path.normcase(os.path.abspath(doc_path(doc) or "x"))
    except Exception:  # noqa: BLE001
        current_path = "x"
    deps_raw = []
    for call in (
        lambda: _value(doc, "GetDependencies2", True, True, False),
        lambda: _value(doc.Extension, "GetDependencies", True, True, False, False, False),
    ):
        try:
            raw = call() or []
            if isinstance(raw, str):
                raw = [raw]
            deps_raw.extend(str(x or "").strip().strip('"') for x in raw)
        except Exception:  # noqa: BLE001
            pass
    if not deps_raw:
        return out
    dep_paths = set()
    dep_names = set()
    for text in deps_raw:
        if not text:
            continue
        low = text.lower()
        if not (low.endswith(".sldprt") or low.endswith(".sldasm") or low.endswith(".slddrw")):
            continue
        try:
            full = os.path.normcase(os.path.abspath(text))
        except Exception:  # noqa: BLE001
            full = text.lower()
        dep_paths.add(full)
        dep_names.add(os.path.basename(full))
    try:
        open_docs = open_documents(sw)
    except Exception:  # noqa: BLE001
        open_docs = []
    for other in open_docs:
        try:
            if same_document(other, doc):
                continue
            opath = os.path.normcase(os.path.abspath(doc_path(other) or "x"))
            if opath == current_path:
                continue
            if opath not in dep_paths and os.path.basename(opath) not in dep_names:
                continue
            if not is_dirty(other) or is_read_only(other) or not doc_path(other):
                continue
            res = save_in_place_no_rebuild(other)
            if not res.get("ok"):
                # 需要重建的引用件退回正常保存（带模态框看门狗兜底）
                if not str(res.get("error") or "").startswith("NEEDS_REBUILD"):
                    out["errors"].append({"title": doc_title(other), "error": res.get("error")})
                    out["ok"] = False
                    continue
                res = save_in_place(other, rebuilt=False)
            if res.get("ok"):
                out["saved"].append({
                    "title": doc_title(other),
                    "path": doc_path(other),
                    "bytes": res.get("bytes"),
                })
            else:
                out["errors"].append({"title": doc_title(other), "error": res.get("error")})
                out["ok"] = False
        except Exception as exc:  # noqa: BLE001
            out["errors"].append({"title": doc_title(other),
                                  "error": "%s: %s" % (type(exc).__name__, exc)})
            out["ok"] = False
    return out


def save_in_place(doc, rebuilt: bool = False) -> dict[str, Any]:
    """静默原地保存（已命名的文档）。返回 {ok, dirty, error}。

    `IModelDoc2.Save2(Silent)` 的返回值是**错误码不是布尔**：0 = 成功。
    0.3.0 之前本仓用 `bool(Save2(...))` 判断，成功时 rc=0 被当成 False，
    于是每次原地保存都误报 SAVE_FAILED —— 这个 bug 在这里一并绕开：
    先看 rc，再用 `GetSaveFlag` 回读确认脏标记真的落了，两道都过才算成功。

    保存前先处理待重建状态（`EditRebuild3`），避免 SW 弹
    「您想在保存前重建文档吗？」模态框卡住调用方。

    实测（SW2024 SP0.1，90366 字节的件、有未保存改动）：
      Save2(0) → rc=0，耗时 297 ms，GetSaveFlag True→False，文件 mtime 变。
    不弹任何框。
    """
    out = {"ok": False, "dirty": True, "error": ""}
    # 只读文档上 Save2 会弹"另存为"模态框，把 SW 主线程和整条桥一起卡死
    # （2026-12-09 实测：120 s 超时，后续 status/census 全部 30 s 超时）。
    # 这里必须先挡，不能用超时去兜。
    if is_read_only(doc):
        out["error"] = "READ_ONLY_DOC：文档是只读打开的，存不回去；要落盘请先 close 再用 open(readOnly=false) 重开（或另存）"
        return out
    # 未命名文档同理，而且更常见：新建零件从未保存时 Save2 找不到路径，
    # SW 直接弹同一个「另存为」模态框（2026-12-13 实测：脚本挂在 Save2 上
    # 20+ 分钟，那个 #32770 窗口事后仍在；PostMessage WM_CLOSE / IDCANCEL
    # 都返回 True 但窗口不消失、EnumChildWindows 枚举到 0 个子控件）。
    # 必须前置挡：新建件一律走 save_as(doc, path)。
    if not doc_path(doc):
        out["error"] = ("SAVE_AS_REQUIRED：文档还没有文件名（从未保存），Save2 会弹「另存为」"
                        "模态框并卡死调用方；请改用 sw_com.save_as(doc, path)")
        return out
    try:
        out["dirty"] = is_dirty(doc)
    except Exception:  # noqa: BLE001
        pass
    # precheck 刚重建过时直接复用，避免同一次保存连跑两次 EditRebuild3。
    rebuild_error = "" if rebuilt else _ensure_rebuilt_before_save(doc)
    if rebuild_error:
        out["error"] = rebuild_error
        return out
    try:
        import time as _time
        _t0 = _time.perf_counter()
        with _save_modal_watch() as _mw:
            rc = _value(doc, "Save2", 0)
        out["ms"] = int((_time.perf_counter() - _t0) * 1000)
        _events = list(getattr(_mw, "events", []) or [])
        if _events:
            out["modalDialog"] = {
                "kind": "component_documents_must_be_saved",
                "handled": any(e.get("clicked") for e in _events),
                "events": _events[:6],
            }
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    try:
        rc_int = int(rc)
    except Exception:  # noqa: BLE001
        rc_int = -1
    if rc_int != 0:
        out["error"] = f"Save2 返回错误码 {rc_int}"
        return out
    # 回读：rc=0 也可能什么都没写（只读件等情况），脏标记要真的清掉。
    try:
        out["dirty"] = is_dirty(doc)
    except Exception:  # noqa: BLE001
        out["dirty"] = False
    if out["dirty"]:
        out["error"] = "Save2 报成功但文档仍有未保存改动"
        return out
    # 空文件判失败：Save2 报成功但磁盘文件 0 字节，不能当成功交付。
    try:
        size = int(os.path.getsize(doc_path(doc)))
    except OSError as exc:
        out["error"] = f"OUTPUT_SIZE_UNAVAILABLE：保存后读不到文件大小（{exc}）"
        return out
    if size <= 0:
        out["bytes"] = size
        out["error"] = f"EMPTY_OUTPUT：Save2 报成功但文件为 {size} 字节（{doc_path(doc)}）"
        return out
    out["bytes"] = size
    out["ok"] = True
    # 慢存盘提示：工程图首次存盘要整图重建（#4 手轮实测 212 706 ms，SW 界面
    # 全程无响应），调用方 120 s 前台超时后容易误判"还在跑"。把耗时说清楚，
    # 别让人以为是桥卡死。
    if int(out.get("ms") or 0) > 40000:
        out["slow"] = True
        out["hint"] = ("很慢但正常：工程图/大件首次存盘要整图重建，SW 主线程"
                       "在此期间不响应任何 op；已落盘并清掉脏标记。")
    return out


def save_in_place_no_rebuild(doc) -> dict[str, Any]:
    """受控免重建原地保存：跳过 EditRebuild3，直接 Save2(1)（静默）。

    用于保存前重建会把装配体解到另一条支路的场景（典型：齿轮配合/限位角度）。
    调用方必须先确认当前状态就是想要落盘的状态（save op 的 verify 会做前后对账）。
    这里保留只读/未命名文档的前置拦截，避免 Save2 弹模态框把桥挂住；
    `NeedsRebuild2=True` 时拒绝保存——此时跳过重建可能弹「保存前重建文档」框。
    返回结构与 save_in_place 相同：{ok, dirty, error, ms, bytes}。
    """
    out = {"ok": False, "dirty": True, "error": ""}
    if is_read_only(doc):
        out["error"] = "READ_ONLY_DOC：文档是只读打开的，存不回去；要落盘请先 close 再用 open(readOnly=false) 重开（或另存）"
        return out
    if not doc_path(doc):
        out["error"] = ("SAVE_AS_REQUIRED：文档还没有文件名（从未保存），Save2 会弹「另存为」"
                        "模态框并卡死调用方；请改用 sw_com.save_as(doc, path)")
        return out
    try:
        out["dirty"] = is_dirty(doc)
    except Exception:  # noqa: BLE001
        pass
    pending = needs_rebuild(doc)
    if pending is True:
        out["error"] = ("NEEDS_REBUILD：文档仍处于待重建状态，rebuild=false 受控免重建已拒绝保存"
                        "（先完成重建并校核，或改用 rebuild=true）")
        return out
    try:
        import time as _time
        _t0 = _time.perf_counter()
        with _save_modal_watch() as _mw:
            rc = _value(doc, "Save2", 1)
        out["ms"] = int((_time.perf_counter() - _t0) * 1000)
        _events = list(getattr(_mw, "events", []) or [])
        if _events:
            out["modalDialog"] = {
                "kind": "component_documents_must_be_saved",
                "handled": any(e.get("clicked") for e in _events),
                "events": _events[:6],
            }
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    try:
        rc_int = int(rc)
    except Exception:  # noqa: BLE001
        rc_int = -1
    if rc_int != 0:
        out["error"] = f"Save2(1) 返回错误码 {rc_int}"
        return out
    try:
        out["dirty"] = is_dirty(doc)
    except Exception:  # noqa: BLE001
        out["dirty"] = False
    if out["dirty"]:
        out["error"] = "Save2(1) 报成功但文档仍有未保存改动"
        return out
    try:
        size = int(os.path.getsize(doc_path(doc)))
    except OSError as exc:
        out["error"] = f"OUTPUT_SIZE_UNAVAILABLE：保存后读不到文件大小（{exc}）"
        return out
    if size <= 0:
        out["bytes"] = size
        out["error"] = f"EMPTY_OUTPUT：Save2(1) 报成功但文件为 {size} 字节（{doc_path(doc)}）"
        return out
    out["bytes"] = size
    out["ok"] = True
    if int(out.get("ms") or 0) > 40000:
        out["slow"] = True
        out["hint"] = ("很慢但正常：工程图/大件首次存盘要整图重建，SW 主线程"
                       "在此期间不响应任何 op；已落盘并清掉脏标记。")
    return out


def save_as(doc, path: str, backup: bool = True, rebuilt: bool = False,
            options: int = 1, export_data=None) -> dict[str, Any]:
    """另存到指定路径：`ModelDocExtension.SaveAs` + `Options=1`(Silent)。

    为什么必须有它（2026-12-13 实测定论）：
      · `doc.SaveAs3(path, 0, 2)` 在本机 SW2024 SP0.1 上**恒返回 0 且不写盘**
        —— 静默失败，最容易让人以为"存上了"；
      · `save_in_place` 在未命名文档上会弹「另存为」模态框，把调用方挂死
        （save_in_place 现在已前置拦掉，见那里的 SAVE_AS_REQUIRED）；
      · 唯一稳定的是 `Extension.SaveAs(Name, Version=0, Options=1,
        ExportData=空 DISPATCH, Errors, Warnings)`。Errors/Warnings 必须是
        **byref I4 的 VARIANT**，传普通 int 直接 DISP_E_TYPEMISMATCH。

    覆盖保护（沿用 0.3.1 口径）：目标已存在且不是本文档当前文件时，先在同
    目录做原子重命名备份再写；成功删备份，失败回滚。绝不先 os.remove ——
    删成功但 SaveAs 失败会永久丢件。

    返回 `{ok, path, bytes, errors, warnings, backup, error}`；失败不抛。
    `options` 默认 1（Silent，保持旧行为）；导出副本可传 3（Silent|SaveCopy）
    并给 `export_data`（如工程图 PDF 的 GetExportFileData(1)）。
    """
    out: dict[str, Any] = {"ok": False, "path": "", "bytes": 0, "errors": None,
                           "warnings": None, "backup": "", "error": ""}
    raw = str(path or "").strip()
    if not raw:
        out["error"] = "BAD_REQUEST：save_as 要给目标路径"
        return out
    target = os.path.abspath(os.path.expanduser(raw))
    out["path"] = target
    parent = os.path.dirname(target)
    if parent and not os.path.isdir(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            out["error"] = f"PATH_ERROR：目标目录建不出来（{exc}）"
            return out

    rebuild_error = "" if rebuilt else _ensure_rebuilt_before_save(doc)
    if rebuild_error:
        out["error"] = rebuild_error
        return out

    try:
        current = doc_path(doc)
    except Exception:  # noqa: BLE001
        current = ""
    same_file = bool(current) and os.path.normcase(os.path.abspath(current)) == os.path.normcase(target)

    bak = ""
    existed_before = os.path.exists(target)
    if backup and existed_before and not same_file:
        bak = target + ".saveas-backup-" + uuid.uuid4().hex[:12]
        try:
            os.rename(target, bak)
        except OSError as exc:
            out["error"] = f"FILE_LOCKED：目标文件不可替换 {target}（{exc}）"
            return out
        out["backup"] = bak

    def rollback() -> None:
        if bak and os.path.exists(bak):
            try:
                if os.path.exists(target):
                    os.remove(target)
                os.rename(bak, target)
            except OSError:
                pass  # 回滚失败就留着 .saveas-backup-* 供人工恢复，不静默删
        elif not existed_before and os.path.exists(target):
            # 目标原本不存在：失败后删掉本轮半成品，别把坏文件留下当成功产物。
            try:
                os.remove(target)
            except OSError:
                pass

    try:
        if pythoncom is None or VARIANT is None:
            _require_win32com()
    except Exception as exc:  # noqa: BLE001
        rollback()
        out["error"] = f"COM_ERROR：{exc}"
        return out

    errs = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)  # type: ignore[union-attr]
    warns = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)  # type: ignore[union-attr]
    null = VARIANT(pythoncom.VT_DISPATCH, None)  # type: ignore[union-attr]
    data = null if export_data is None else export_data
    try:
        with _save_modal_watch() as _mw:
            rc = doc.Extension.SaveAs(target, 0, int(options), data, errs, warns)
        out["errors"] = getattr(errs, "value", None)
        out["warnings"] = getattr(warns, "value", None)
        _events = list(getattr(_mw, "events", []) or [])
        if _events:
            out["modalDialog"] = {
                "kind": "component_documents_must_be_saved",
                "handled": any(e.get("clicked") for e in _events),
                "events": _events[:6],
            }
    except Exception as exc:  # noqa: BLE001
        rollback()
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    errors_val = out.get("errors")
    errors_nonzero = False
    if errors_val is not None:
        try:
            errors_nonzero = int(errors_val) != 0
        except (TypeError, ValueError):
            errors_nonzero = bool(errors_val)
    # SaveAs 的 Errors 是错误码，不是警告；rc 真且文件存在但 errors 非零，
    # 说明 SW 自己报了写盘失败/内容不完整，不能当成功交付。
    file_exists = os.path.exists(target)
    size = None
    size_error = ""
    if file_exists:
        try:
            size = int(os.path.getsize(target))
        except OSError as exc:
            size_error = f"{type(exc).__name__}: {exc}"
    out["ok"] = (bool(rc) and file_exists and not errors_nonzero
                 and not size_error and size is not None and size > 0)
    if out["ok"]:
        out["bytes"] = size
        if bak and os.path.exists(bak):
            try:
                os.remove(bak)
            except OSError:
                pass
    else:
        rollback()
        if not out["error"]:
            if errors_nonzero and bool(rc) and file_exists:
                out["error"] = (
                    f"SaveAs 报错（errors={out['errors']} / warnings={out['warnings']}），"
                    "已回滚目标文件，避免把半成品当成功")
            elif size_error:
                out["error"] = (
                    f"OUTPUT_SIZE_UNAVAILABLE：SaveAs 后读不到目标文件大小（{size_error}），"
                    "已回滚目标文件")
            elif size == 0:
                out["error"] = (
                    f"EMPTY_OUTPUT：SaveAs 报成功但目标文件为 0 字节"
                    f"（errors={out['errors']}, warnings={out['warnings']}），"
                    "已回滚目标文件，避免把空文件当成功")
            else:
                out["error"] = (
                    f"SaveAs 返回 {rc!r} 且目标不存在（errors={out['errors']}, warnings={out['warnings']}）")
    return out


def close_document(sw, doc, discard: bool = True) -> dict[str, Any]:
    """安静地关掉一个文档：`ISldWorks.CloseDoc(title)`。

    `discard=True`（默认）先 `SetSaveFlag()` 清脏标记再关——**等于放弃改动**。
    0.3.1 起这个默认值只给"守卫回收"这类明确不需要内容的场景用；
    正常调用方应该先存盘（`save_in_place` / Extension.SaveAs）再关，
    见 ops_document.close 的 `save` 参数。传 `discard=False` 时不清脏标记。

    **只能用 CloseDoc。** `IModelDoc2.Close()` 在本机 SW2024 上会把整个
    SLDWORKS 打死：实测 `(-2147023170, '远程过程调用失败。')`，紧接着
    `NewDocument` 报 `(-2147023174, 'RPC 服务器不可用。')`，进程消失。
    一次都不要试。

    `SetSaveFlag()` 只改内存里的脏标记，不写盘——它换来的是 CloseDoc 不弹
    保存确认框。四种状态实测都不弹、不挂：空壳 338ms、有实体未保存 292ms、
    已保存后又改 295ms、已保存未改 356ms。

    标题**必须在关闭那一刻现读**：SaveAs 之后标题会从「零件2」变成文件名，
    拿旧标题调 CloseDoc 是静默空操作（不报错、也不关）。
    """
    out = {"title": "", "path": "", "dirty": False, "closed": False, "error": ""}
    try:
        out["title"] = doc_title(doc)
        out["path"] = doc_path(doc)
        out["dirty"] = is_dirty(doc)
    except Exception:  # noqa: BLE001
        return out
    if not out["title"]:
        out["error"] = "拿不到标题"
        return out

    # 未显式 discard 时，脏文档不能直接 CloseDoc：SW 可能弹保存/重建确认框
    # 把自动化调用挂死。必须先 save_in_place/save_as 把脏标记清掉。
    if not discard and out["dirty"]:
        out["error"] = ("SAVE_BEFORE_CLOSE_REQUIRED：文档仍有未保存改动；请先调 "
                        "save_in_place/save_as 保存，或显式 discard=True 丢弃改动")
        return out

    if discard:
        try:
            _value(doc, "SetSaveFlag")
        except Exception:  # noqa: BLE001
            pass  # 标记失败也照关：CloseDoc 依旧不弹框（实测），顶多丢内存副本

    try:
        sw.CloseDoc(out["title"])
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    out["closed"] = True
    return out


def open_titles(sw) -> list[str]:
    """当前打开的文档标题。判定"关掉了没有"必须回读这个，不能只看没抛异常。"""
    return [doc_title(d) for d in open_documents(sw)]


SCRATCH_LIMIT_DEFAULT = 2


def _scratch_registry_path() -> str:
    return os.path.join(tempfile.gettempdir(), "sw-forge-scratch", "open.json")


def _scratch_load() -> list:
    try:
        with open(_scratch_registry_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def _scratch_save(items: list) -> None:
    p = _scratch_registry_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
    except Exception:  # noqa: BLE001
        pass


def _scratch_limit() -> int:
    raw = os.environ.get("SW_FORGE_SCRATCH_LIMIT", "")
    try:
        v = int(str(raw).strip())
        return v if v > 0 else SCRATCH_LIMIT_DEFAULT
    except Exception:  # noqa: BLE001
        return SCRATCH_LIMIT_DEFAULT


def _scratch_live(sw) -> dict:
    """还开着且尚未落盘的文档：title -> doc。已 SaveAs 的不算草稿。"""
    out = {}
    for d in open_documents(sw):
        t = doc_title(d)
        if t and not doc_path(d):
            out[t] = d
    return out


def _scratch_reconcile(sw) -> list:
    """拿现场校正账本：不在现场的/已落盘的条目划掉。返回校正后的条目。"""
    live = _scratch_live(sw)
    items = [it for it in _scratch_load() if it.get("title") in live]
    _scratch_save(items)
    return items


def sweep_scratch_docs(sw, pid=None) -> dict:
    """把账本里还挂着的草稿全关掉（丢改动）。硬杀后/收尾时用。

    pid 给定就只收该进程登记的（atexit 兜底只清自己的，别误关别的活进程的草稿）。
    """
    items = _scratch_reconcile(sw)
    if pid is not None:
        items = [it for it in items if it.get("pid") == pid]
    live = _scratch_live(sw)
    closed, failed = [], []
    for it in items:
        title = it.get("title", "")
        doc = live.get(title)
        if doc is None:
            continue
        try:
            res = close_document(sw, doc, discard=True)
        except Exception as exc:  # noqa: BLE001
            failed.append({"title": title, "error": str(exc)[:120]})
            continue
        if res.get("closed"):
            closed.append(title)
        else:
            failed.append({"title": title, "error": res.get("error") or "未关闭"})
    _scratch_save([it for it in _scratch_load() if it.get("title") not in closed])
    return {"closed": closed, "failed": failed}


def new_scratch_part(sw, kind: str = "part", template: str = ""):
    """新建一个**草稿**零件并纳入守卫（登记 + 超限自动关最老的）。返回文档对象。

    只用于探针/调试的临时测试件。写完一定要用 scratch_part() 的 with，
    或手动 close_scratch_part(sw, doc)。

    上限按**本进程**的草稿数计（桥的常驻进程和探针进程互不影响账）。
    """
    items = _scratch_reconcile(sw)
    live = _scratch_live(sw)
    mine_pid = os.getpid()
    mine = [it for it in items if it.get("pid") == mine_pid]
    limit = _scratch_limit()
    # 超限：先把本进程最老的关掉（丢改动），保证同时最多 limit 个草稿
    while len(mine) >= limit:
        old = mine.pop(0)
        items = [it for it in items if it is not old]
        doc = live.get(old.get("title"))
        if doc is not None:
            try:
                close_document(sw, doc, discard=True)
            except Exception:  # noqa: BLE001
                pass
        live.pop(old.get("title"), None)
    new_document(sw, kind=kind, template=template)
    doc = active_doc(sw)
    title = doc_title(doc)
    items.append({"title": title, "pid": mine_pid, "ts": time.time()})
    _scratch_save(items)
    return doc


def close_scratch_part(sw, doc) -> dict:
    """关掉一个草稿（丢改动）并从账本划掉。已在跑 with 的 finally 里调用。"""
    title = doc_title(doc)
    res = close_document(sw, doc, discard=True)
    gone = res.get("title") or title
    items = [it for it in _scratch_load() if it.get("title") not in (title, gone)]
    _scratch_save(items)
    return res


@contextlib.contextmanager
def scratch_part(sw, kind: str = "part", template: str = ""):
    """探针专用：with sw_com.scratch_part(sw) as doc: —— 退出即关，不留垃圾。"""
    doc = new_scratch_part(sw, kind=kind, template=template)
    try:
        yield doc
    finally:
        try:
            close_scratch_part(sw, doc)
        except Exception:  # noqa: BLE001
            pass


def _scratch_atexit() -> None:
    """进程退出兜底：把本进程登记过、还开着的草稿全部关掉。"""
    if not _scratch_load():
        return
    try:
        try:
            pythoncom.CoInitialize()
        except Exception:  # noqa: BLE001
            pass
        sw = connect()
        sweep_scratch_docs(sw, pid=os.getpid())
    except Exception:  # noqa: BLE001
        pass


atexit.register(_scratch_atexit)


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


_PROCESS_VM_READ = 0x0010


def _sldworks_pid() -> int | None:
    """按进程名找到 SLDWORKS.exe 的 pid（Toolhelp 快照，取第一个）。"""
    if pythoncom is None:
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:  # noqa: BLE001
        return None

    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_char * 260),
        ]

    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)
        if snap == -1:
            return None
        try:
            entry = PROCESSENTRY32()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
            ok = k32.Process32First(snap, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile.decode("mbcs", "ignore").lower()
                if name == "sldworks.exe":
                    return int(entry.th32ProcessID)
                ok = k32.Process32Next(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
    except Exception:  # noqa: BLE001
        return None
    return None


def system_available_mb() -> int | None:
    """系统可用物理内存（MB）。读不到返回 None，绝不因测内存影响打开文档。"""
    try:
        import ctypes
        from ctypes import wintypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx(
                ctypes.byref(status)):
            return None
        return int(status.ullAvailPhys // (1024 * 1024))
    except Exception:  # noqa: BLE001
        return None


def sw_memory_mb() -> int | None:
    """SLDWORKS 的私有内存（MB）。读不到返回 None，绝不因为测内存把主流程搞挂。"""
    pid = _sldworks_pid()
    if not pid:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            counters = PROCESS_MEMORY_COUNTERS_EX()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
            if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return None
            return int(counters.PrivateUsage // (1024 * 1024))
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return None


def _template_guess(kind: str) -> str:
    import glob

    names = TEMPLATE_NAMES.get(kind, ())
    roots = [
        r"C:\ProgramData\SOLIDWORKS",
        r"C:\Users\Public\Documents\SOLIDWORKS",
    ]
    hits: list[str] = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in names:
            hits.extend(sorted(glob.glob(os.path.join(root, "*", "**", name), recursive=True)))
    return hits[0] if hits else ""


def default_template(sw, kind: str) -> str:
    """先问 SW 自己的默认模板设置，再按安装目录里的模板文件名兜底。"""
    pref = PREF_DEFAULT_TEMPLATE.get(kind)
    if pref is not None:
        try:
            path = str(_value(sw, "GetUserPreferenceStringValue", pref) or "")
        except Exception:  # noqa: BLE001
            path = ""
        if path and os.path.isfile(path):
            return path
    return _template_guess(kind)


def new_document(sw, kind: str = "part", template: str = "") -> dict[str, Any]:
    """用 SW 模板新建一个空文档并激活它。不保存、不覆盖任何文件。"""
    kind = (kind or "part").strip().lower()
    if kind not in PREF_DEFAULT_TEMPLATE:
        raise SwError(f"BAD_REQUEST：type 只能是 part / assembly / drawing，收到 {kind!r}")
    given = (template or "").strip()
    if given:
        if not os.path.isfile(given):
            raise SwError(f"FILE_NOT_FOUND：模板不存在 {given}")
        tpl = given
    else:
        tpl = default_template(sw, kind)
        if not tpl:
            raise SwError(
                f"FILE_NOT_FOUND：找不到 {kind} 模板。请在 SW 里设置默认模板，"
                "或直接传 template（.prtdot/.asmdot 的全路径）"
            )
    doc = _value(sw, "NewDocument", tpl, 0, 0, 0)
    if doc is None:
        raise SwError(f"OPEN_FAILED：SW 没能用模板新建文档（{tpl}）")
    return {
        "ok": True,
        "kind": kind,
        "template": tpl,
        "title": doc_title(doc),
        "path": doc_path(doc),
        "type": DOC_TYPE_NAMES.get(_doc_type(doc), "未知"),
        "untitled": not doc_path(doc),
    }
