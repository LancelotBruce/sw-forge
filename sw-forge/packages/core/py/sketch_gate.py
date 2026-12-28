# -*- coding: utf-8 -*-
"""草图门禁三判据（T19 切片 A，2026-12-29，纯规则零 COM）。

来源：`solidworks-automation-skill` main `d7ea6a5`(#115) + `scripts/sw_sketch_quality.py`。
它建完 CNC 安装座后按特征逐张核草图，**完全定义 + 有特征消费 + 有驱动尺寸**
三条同时成立才算过；`fix_count == 0` 也是它 `inspect_sketch` 的 pass 条件之一。

这里只吸收读得准的部分，并把「用固定关系冒充完全定义」单独拆成一码：

  1. 完全定义   GetConstrainedStatus == 3（swConstrainedStatusFullyConstrained）
  2. 无 Fix     GetRelationType 不属于 {17 fixed, 70 blockFixedLock, 74 fixedSlot}
  3. 有驱动尺寸 至少 1 个 Dimension.DrivenState == 2（只有参考尺寸的轮廓不算）

判据 1+2 缺一就是「假完全定义」，判据 3 缺就是「尺寸带不动模型」——两类都是
2026-12 装配/图纸改动时真实踩过的坑（改一个尺寸轮廓不动，或 Fix 锁死后重建报错）。

三条口径：
- **只读**。不做 `FullyDefineSketch` 自动补全（写操作，SW 会悄悄加几十条尺寸/关系，
  风险高于收益，参考项目也只在自己生成的模板里用）。
- **读不到不冒充通过**：字段为 None 时判 unknown；`fail` 模式下 unknown 也阻断。
- **孤儿草图只告警**：孤儿由 treeHygiene 门禁负责阻断，这里不重复计分。

输入行字段（由 `sw_dimension.sketch_health` 产出，也可手工构造）：
    name / constrainedStatus / fixRelationCount / drivingDimensionCount / orphan
"""

from __future__ import annotations

from typing import Any

# swConstraintType_e：17 fixed / 70 blockFixedLock / 74 fixedSlot
FIX_RELATION_TYPE_CODES = frozenset({17, 70, 74})

FULLY_CONSTRAINED_CODE = 3       # swConstrainedStatusFullyConstrained
DRIVING_DRIVEN_STATE_CODE = 2    # swDimensionDrivenState_e.swDimensionDriven

CODE_STATUS_UNREADABLE = "SKETCH_STATUS_UNREADABLE"
CODE_NOT_FULLY_DEFINED = "SKETCH_NOT_FULLY_DEFINED"
CODE_RELATIONS_UNREADABLE = "SKETCH_RELATIONS_UNREADABLE"
CODE_FAKE_DEFINED_BY_FIX = "SKETCH_FAKE_DEFINED_BY_FIX"
CODE_DIMENSIONS_UNREADABLE = "SKETCH_DIMENSIONS_UNREADABLE"
CODE_NO_DRIVING_DIM = "SKETCH_NO_DRIVING_DIM"
CODE_ORPHAN = "SKETCH_ORPHAN"

FAIL_CODES = frozenset({CODE_NOT_FULLY_DEFINED, CODE_FAKE_DEFINED_BY_FIX,
                        CODE_NO_DRIVING_DIM})
UNREADABLE_CODES = frozenset({CODE_STATUS_UNREADABLE, CODE_RELATIONS_UNREADABLE,
                              CODE_DIMENSIONS_UNREADABLE})
KNOWN_CODES = FAIL_CODES | UNREADABLE_CODES | {CODE_ORPHAN}

_CODE_LABELS = {
    CODE_NOT_FULLY_DEFINED: "欠定义/过定义（应完全定义）",
    CODE_FAKE_DEFINED_BY_FIX: "有固定关系（Fix 冒充完全定义）",
    CODE_NO_DRIVING_DIM: "无驱动尺寸（只有参考尺寸或没标尺寸）",
    CODE_STATUS_UNREADABLE: "约束状态读不到",
    CODE_RELATIONS_UNREADABLE: "关系表读不到",
    CODE_DIMENSIONS_UNREADABLE: "尺寸表读不到",
    CODE_ORPHAN: "孤儿草图（无特征消费）",
}

_ALIASES = {
    "warning": "warn",
    "strict": "fail",
    "error": "fail",
    "false": "off",
    "0": "off",
    "skip": "off",
    "disabled": "off",
    "true": "warn",
    "1": "warn",
}


def normalize_mode(raw: Any, default: str = "warn") -> str:
    """把 sketchGateMode 归一成 off / warn / fail。

    兼容词：warning→warn、strict/error→fail、false/0/skip/disabled→off、true/1→warn、
    auto→default（调用方给 default="warn"）。非法值抛 ValueError，由 op 层转 BAD_REQUEST。
    """
    if raw is None:
        return default
    mode = str(raw).strip().lower()
    if mode in ("", "auto", "default"):
        return default
    mode = _ALIASES.get(mode, mode)
    if mode not in ("off", "warn", "fail"):
        raise ValueError("sketchGateMode 只接受 off/warn/fail（auto 视为 %s），收到 %r"
                         % (default, raw))
    return mode


def _int_or_none(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except Exception:  # noqa: BLE001
        return None


def check_sketch(row: dict) -> dict:
    """判一张草图：三判据逐条给码，结论 pass / warn / fail / unknown。"""
    row = row or {}
    codes: list[str] = []
    warnings: list[str] = []

    status = _int_or_none(row.get("constrainedStatus"))
    if status is None:
        codes.append(CODE_STATUS_UNREADABLE)
    elif status != FULLY_CONSTRAINED_CODE:
        codes.append(CODE_NOT_FULLY_DEFINED)

    fix = _int_or_none(row.get("fixRelationCount"))
    if fix is None:
        codes.append(CODE_RELATIONS_UNREADABLE)
    elif fix > 0:
        codes.append(CODE_FAKE_DEFINED_BY_FIX)

    driving = _int_or_none(row.get("drivingDimensionCount"))
    if driving is None:
        codes.append(CODE_DIMENSIONS_UNREADABLE)
    elif driving < 1:
        codes.append(CODE_NO_DRIVING_DIM)

    if row.get("orphan") is True:
        warnings.append(CODE_ORPHAN)

    if any(c in FAIL_CODES for c in codes):
        state = "fail"
    elif any(c in UNREADABLE_CODES for c in codes):
        state = "unknown"
    elif warnings:
        state = "warn"
    else:
        state = "pass"

    return {
        "name": str(row.get("name") or ""),
        "status": state,
        "codes": codes,
        "warnings": warnings,
        "constrainedStatus": status,
        "fixRelationCount": fix,
        "drivingDimensionCount": driving,
        "dimensionCount": _int_or_none(row.get("dimensionCount")),
        "relationCount": _int_or_none(row.get("relationCount")),
        "consumedBy": row.get("consumedBy"),
        "detail": "；".join(_CODE_LABELS.get(c, c) for c in codes + warnings) or "三条判据均满足",
    }


def evaluate(rows, mode: str = "warn") -> dict:
    """把逐草图判定折成一条门禁结论（纯函数，op 层只负责采集与接线）。

    mode=off  不判、不改回包；
    mode=warn 有缺陷只告警放行（默认，存量件）；
    mode=fail 有缺陷或读不到就阻断（新件严格门禁）。
    """
    mode = normalize_mode(mode)
    if mode == "off":
        return {"mode": "off", "status": "off", "fail": False, "counts": {},
                "detail": "已按 sketchGateMode=off 跳过草图门禁"}

    items = [check_sketch(r) for r in (rows or [])]
    counts = {
        "total": len(items),
        "pass": sum(1 for i in items if i["status"] == "pass"),
        "warn": sum(1 for i in items if i["status"] == "warn"),
        "fail": sum(1 for i in items if i["status"] == "fail"),
        "unknown": sum(1 for i in items if i["status"] == "unknown"),
        "fullyConstrained": sum(1 for i in items
                                if i["constrainedStatus"] == FULLY_CONSTRAINED_CODE),
        "withFix": sum(1 for i in items if (i["fixRelationCount"] or 0) > 0),
        "withoutDrivingDim": sum(1 for i in items if i["drivingDimensionCount"] == 0),
        "orphan": sum(1 for i in items if CODE_ORPHAN in i["warnings"]),
    }
    failed = [i for i in items if i["status"] == "fail"]
    unknown = [i for i in items if i["status"] == "unknown"]
    warned = [i for i in items if i["status"] == "warn"]

    if mode == "fail":
        status = "fail" if (failed or unknown) else ("warn" if warned else "pass")
    else:
        status = "warn" if (failed or unknown or warned) else "pass"

    detail = ("草图门禁：共 %d 张，三条全满足 %d，缺陷 %d，读不到 %d，孤儿 %d（mode=%s）"
              % (counts["total"], counts["pass"], counts["fail"], counts["unknown"],
                 counts["orphan"], mode))
    for bucket, label in ((failed, "缺陷"), (unknown, "读不到"), (warned, "告警")):
        if not bucket:
            continue
        shown = bucket[:5]
        detail += "；%s：%s%s" % (label, "、".join(
            "%s(%s)" % (i["name"] or "?", i["detail"]) for i in shown),
            "" if len(bucket) <= len(shown) else " 等 %d 张" % len(bucket))

    return {
        "mode": mode,
        "status": status,
        "fail": bool(mode == "fail" and status == "fail"),
        "counts": counts,
        "failed": [{"name": i["name"], "codes": i["codes"]} for i in failed[:30]],
        "unknown": [{"name": i["name"], "codes": i["codes"]} for i in unknown[:30]],
        "warned": [{"name": i["name"], "warnings": i["warnings"]} for i in warned[:30]],
        "sketches": items[:30],
        "detail": detail,
        "advice": ("补贯穿基准或尺寸使其完全定义、把固定关系换成尺寸/配合、"
                   "给轮廓至少一个驱动尺寸；存量件可显式 sketchGateMode='warn'"),
    }
