# -*- coding: utf-8 -*-
"""保存前后装配状态对账（P0 / T57 / T11）。

背景：齿轮系装配体里，标准 save 在写盘前会无条件 EditRebuild3；重建可能把
限位角度/齿轮配合解到另一条支路（实测 LimitAngle1 0° → 75.83°、行星架偏移
240 mm），而 Save2 仍返回成功，坏状态被静默落盘。

本模块只做三件事：
  1. capture：在装配体上抓一份可比对的状态（配合数/名称/类型/引用、角度配合
     D1 驱动值、顶层组件位姿；可选干涉基线）。
  2. compare：比较前后两份状态，给出结构化差异；相位/角度/配合任一变化都判失败。
  3. restore/rollback：恢复内存位姿，以及保存前文件备份的回滚/提交。

不依赖 ops_document，避免反向 import；只在函数内延迟 import ops_assembly，
这样单测/零件路径不会拉起整套装配依赖。
"""

import math
import os
import shutil
import uuid

import sw_com

# 相位/角度容差：远小于“跳支路”量级（实测 75° / 240 mm），又足够容纳
# SolidWorks 求解器回读的浮点噪声。
POSE_TRANSLATION_TOL_MM = 0.01
POSE_ROTATION_TOL_DEG = 0.01
ANGLE_TOL_DEG = 0.01
INTERFERENCE_TOL_MM3 = 0.01
MM = 1000.0


def _asm():
    import ops_assembly
    return ops_assembly


def is_assembly(doc):
    try:
        return int(sw_com._doc_type(doc)) == int(sw_com.SW_DOC_ASSEMBLY)
    except Exception:  # noqa: BLE001
        return False


def _angles_from_rows(doc, mate_rows, notes):
    """收集角度类配合的 D1 驱动值（度），兼容 LimitAngle/角度/限位角度等命名。"""
    asm = _asm()
    params = []
    seen = {}
    for name, param in asm._limit_angle_dimensions(doc):
        if name not in seen:
            seen[name] = param
    for row in mate_rows:
        mtype = str(row.get("type") or "").lower()
        feature_type = str(row.get("featureType") or "").lower()
        is_angle = (mtype in ("angle", "limit_angle")
                    or "angle" in feature_type or "角度" in feature_type)
        if not is_angle:
            continue
        name = str(row.get("name") or "").strip()
        if not name or name == "(未命名)" or name in seen:
            continue
        try:
            param = doc.Parameter("D1@" + name)
        except Exception:  # noqa: BLE001
            param = None
        if param is not None:
            seen[name] = param
    angles = {}
    for name in sorted(seen):
        param = seen[name]
        try:
            rad = float(sw_com._value(param, "SystemValue"))
        except Exception as exc:  # noqa: BLE001
            notes.append("角度参数 %s 读取失败（%s: %s）" % (name, type(exc).__name__, exc))
            continue
        if not math.isfinite(rad):
            notes.append("角度参数 %s 不是有限数值" % name)
            continue
        params.append({"name": name, "param": param, "rad": rad})
        angles[name] = round(math.degrees(rad), 4)
    return angles, params


def capture(doc, with_interference=False):
    """抓取装配体状态快照。非装配体返回 active=False（不参与对账）。"""
    out = {
        "active": False,
        "reason": "非装配体，跳过保存状态对账",
        "mateCount": None,
        "mates": [],
        "angles": {},
        "components": [],
        "interferenceWanted": bool(with_interference),
        "interference": None,
        "notes": [],
        "_pose": {"components": [], "params": []},
    }
    if not is_assembly(doc):
        return out
    out["active"] = True
    notes = out["notes"]
    asm = _asm()
    try:
        comps = asm._components(doc, top_only=True)
    except Exception as exc:  # noqa: BLE001
        out["degraded"] = True
        out["error"] = "读取顶层组件失败（%s: %s）" % (type(exc).__name__, exc)
        return out

    comp_entries = []
    comp_public = []
    for comp in comps:
        try:
            name = asm._comp_name(comp)
            values = asm._raw_transform(comp)
        except Exception as exc:  # noqa: BLE001
            notes.append("组件位姿读取失败（%s: %s）" % (type(exc).__name__, exc))
            continue
        comp_entries.append({"comp": comp, "name": name, "values": values})
        try:
            fixed = asm._comp_is_fixed(comp)
        except Exception:  # noqa: BLE001
            fixed = None
        comp_public.append({
            "name": name,
            "positionMm": [round(float(values[9 + i]) * MM, 4) for i in range(3)],
            "fixed": fixed,
            "values": [float(v) for v in values],
        })
    comp_public.sort(key=lambda row: row["name"])
    out["components"] = comp_public

    mates_rows = []
    try:
        mates_rows, mate_errors = asm._list_mates(doc, comps)
        for err in mate_errors or []:
            notes.append("配合读取失败：%s" % err)
    except Exception as exc:  # noqa: BLE001
        notes.append("配合列表读取失败（%s: %s）" % (type(exc).__name__, exc))
    mates_public = []
    for row in mates_rows:
        entities = sorted(str(e.get("component") or "")
                          for e in (row.get("entities") or []))
        mates_public.append({
            "name": str(row.get("name") or ""),
            "type": str(row.get("type") or ""),
            "suppressed": row.get("suppressed"),
            "entities": entities,
        })
    mates_public.sort(key=lambda row: row["name"])
    out["mates"] = mates_public
    try:
        count = asm._mate_count(doc)
    except Exception:  # noqa: BLE001
        count = None
    out["mateCount"] = len(mates_public) if count is None else int(count)

    angles, params = _angles_from_rows(doc, mates_rows, notes)
    out["angles"] = angles
    out["_pose"] = {"components": comp_entries, "params": params}

    # 先读完位姿/角度再做干涉：干涉检查内部会临时求解并恢复位姿，不应污染基线。
    if with_interference:
        try:
            res = asm._interference_on_doc(doc, {"limit": 200})
            out["interference"] = {
                "count": res.get("count"),
                "totalVolumeMm3": res.get("totalVolumeMm3"),
                "seconds": res.get("seconds"),
                "warning": res.get("warning") or "",
                "poseRestoreOk": bool((res.get("poseRestore") or {}).get("ok", True)),
            }
            if res.get("warning"):
                notes.append("干涉检查警告：%s" % res.get("warning"))
        except Exception as exc:  # noqa: BLE001
            out["interference"] = {
                "error": "%s: %s" % (type(exc).__name__, exc),
            }
            notes.append("干涉基线检查失败：%s" % out["interference"]["error"])
    return out


def public_state(state):
    """去掉 COM 引用后的可序列化状态，用于回包/错误明细。"""
    if not isinstance(state, dict):
        return {}
    comps = [{"name": c.get("name"), "positionMm": c.get("positionMm"),
              "fixed": c.get("fixed")} for c in (state.get("components") or [])]
    return {
        "active": bool(state.get("active")),
        "mateCount": state.get("mateCount"),
        "mates": state.get("mates") or [],
        "angles": state.get("angles") or {},
        "components": comps,
        "interference": state.get("interference"),
        "notes": state.get("notes") or [],
    }


def summary(state):
    """保存成功时回包的简版对账摘要（不带 27 条配合明细）。"""
    if not isinstance(state, dict) or not state.get("active"):
        return None
    out = {
        "checked": True,
        "mateCount": state.get("mateCount"),
        "angleParams": state.get("angles") or {},
        "componentCount": len(state.get("components") or []),
    }
    if state.get("interferenceWanted"):
        inter = state.get("interference") or {}
        out["interference"] = {
            "count": inter.get("count"),
            "totalVolumeMm3": inter.get("totalVolumeMm3"),
        }
    return out


def _rotation_delta_deg(old_values, new_values):
    """两个 Transform2（前 9 个数行主序 3×3）之间的无符号夹角（度）。"""
    def mat(v):
        return [[float(v[0]), float(v[1]), float(v[2])],
                [float(v[3]), float(v[4]), float(v[5])],
                [float(v[6]), float(v[7]), float(v[8])]]
    a, b = mat(old_values), mat(new_values)
    # delta = b * a^T
    trace = 0.0
    for i in range(3):
        for j in range(3):
            trace += b[i][j] * a[i][j]
    cos_v = max(-1.0, min(1.0, (trace - 1.0) / 2.0))
    return round(math.degrees(math.acos(cos_v)), 4)


def _angle_diff_deg(a, b):
    d = abs(float(a) - float(b)) % 360.0
    return min(d, 360.0 - d)


def compare(before, after, interference_tol_mm3=INTERFERENCE_TOL_MM3,
            check_interference=True):
    """比对前后状态；返回 {ok, changes, summary, active}。

    check_interference=False 用于“恢复后复核位姿/角度”阶段，避免因为没再跑一次
    干涉检查而把干涉项误报成不一致。
    """
    changes = {}
    if not isinstance(before, dict) or not before.get("active") \
            or not isinstance(after, dict) or not after.get("active"):
        return {"ok": True, "active": False, "changes": {}, "summary": ""}

    if before.get("mateCount") != after.get("mateCount"):
        changes["mateCount"] = {"before": before.get("mateCount"),
                                "after": after.get("mateCount")}

    old_mates = {m["name"]: m for m in (before.get("mates") or [])}
    new_mates = {m["name"]: m for m in (after.get("mates") or [])}
    added = sorted(set(new_mates) - set(old_mates))
    removed = sorted(set(old_mates) - set(new_mates))
    changed_mates = []
    for name in sorted(set(old_mates) & set(new_mates)):
        old, new = old_mates[name], new_mates[name]
        fields = {}
        for key in ("type", "suppressed", "entities"):
            if old.get(key) != new.get(key):
                fields[key] = {"before": old.get(key), "after": new.get(key)}
        if fields:
            changed_mates.append({"name": name, "fields": fields})
    if added:
        changes["matesAdded"] = added
    if removed:
        changes["matesRemoved"] = removed
    if changed_mates:
        changes["matesChanged"] = changed_mates

    old_angles = before.get("angles") or {}
    new_angles = after.get("angles") or {}
    angle_changed = []
    for name in sorted(set(old_angles) | set(new_angles)):
        if name not in old_angles or name not in new_angles:
            angle_changed.append({"name": name,
                                  "beforeDeg": old_angles.get(name),
                                  "afterDeg": new_angles.get(name),
                                  "deltaDeg": None})
            continue
        if _angle_diff_deg(old_angles[name], new_angles[name]) > ANGLE_TOL_DEG:
            angle_changed.append({
                "name": name,
                "beforeDeg": old_angles[name],
                "afterDeg": new_angles[name],
                "deltaDeg": round(float(new_angles[name]) - float(old_angles[name]), 4),
            })
    if angle_changed:
        changes["anglesChanged"] = angle_changed

    old_comps = {c["name"]: c for c in (before.get("components") or [])}
    new_comps = {c["name"]: c for c in (after.get("components") or [])}
    comps_moved = []
    fixed_changed = []
    for name in sorted(set(old_comps) & set(new_comps)):
        old, new = old_comps[name], new_comps[name]
        ov, nv = old.get("values") or [], new.get("values") or []
        if len(ov) < 12 or len(nv) < 12:
            continue
        dxyz = [(float(nv[9 + i]) - float(ov[9 + i])) * MM for i in range(3)]
        trans = math.sqrt(sum(v * v for v in dxyz))
        try:
            rot = _rotation_delta_deg(ov, nv)
        except Exception:  # noqa: BLE001
            rot = None
        if trans > POSE_TRANSLATION_TOL_MM or (rot is not None and rot > POSE_ROTATION_TOL_DEG):
            comps_moved.append({
                "name": name,
                "translationMm": round(trans, 4),
                "deltaMm": [round(v, 4) for v in dxyz],
                "rotationDeg": rot,
                "fromMm": [round(float(ov[9 + i]) * MM, 3) for i in range(3)],
                "toMm": [round(float(nv[9 + i]) * MM, 3) for i in range(3)],
            })
        if old.get("fixed") != new.get("fixed"):
            fixed_changed.append({"name": name, "before": old.get("fixed"),
                                  "after": new.get("fixed")})
    if comps_moved:
        changes["componentsMoved"] = comps_moved
    if fixed_changed:
        changes["componentsFixedChanged"] = fixed_changed
    comps_added = sorted(set(new_comps) - set(old_comps))
    comps_removed = sorted(set(old_comps) - set(new_comps))
    if comps_added:
        changes["componentsAdded"] = comps_added
    if comps_removed:
        changes["componentsRemoved"] = comps_removed

    if check_interference and before.get("interferenceWanted"):
        base = before.get("interference") or {}
        now = after.get("interference") or {}
        if now.get("error") or now.get("count") is None:
            changes["interference"] = {
                "error": now.get("error") or "保存后干涉复测没有结果",
                "before": base,
                "after": now,
            }
        else:
            try:
                base_count = int(base.get("count") or 0)
                now_count = int(now.get("count") or 0)
                base_total = float(base.get("totalVolumeMm3") or 0.0)
                now_total = float(now.get("totalVolumeMm3") or 0.0)
            except (TypeError, ValueError) as exc:
                changes["interference"] = {"error": "干涉基线数值非法：%s" % exc}
            else:
                if now_count != base_count or now_total > base_total + float(interference_tol_mm3):
                    changes["interference"] = {
                        "before": {"count": base_count, "totalVolumeMm3": round(base_total, 3)},
                        "after": {"count": now_count, "totalVolumeMm3": round(now_total, 3)},
                        "toleranceMm3": float(interference_tol_mm3),
                    }

    parts = []
    if "mateCount" in changes:
        parts.append("配合数 %s→%s" % (changes["mateCount"]["before"], changes["mateCount"]["after"]))
    if added:
        parts.append("新增配合 %s" % "、".join(added[:4]))
    if removed:
        parts.append("丢失配合 %s" % "、".join(removed[:4]))
    if changed_mates:
        parts.append("配合定义变化 %s" % "、".join(m["name"] for m in changed_mates[:4]))
    if angle_changed:
        parts.append("角度变化 %s" % "、".join(
            "%s %s→%s°" % (a["name"], a["beforeDeg"], a["afterDeg"]) for a in angle_changed[:4]))
    if comps_moved:
        parts.append("组件位姿变化 %s（最大 %.3f mm / %.3f°）" % (
            "、".join(c["name"] for c in comps_moved[:3]),
            max(c["translationMm"] for c in comps_moved),
            max((c["rotationDeg"] or 0.0) for c in comps_moved)))
    if fixed_changed:
        parts.append("固定状态变化 %s" % "、".join(c["name"] for c in fixed_changed[:4]))
    if comps_added:
        parts.append("新增组件 %s" % "、".join(comps_added[:4]))
    if comps_removed:
        parts.append("缺失组件 %s" % "、".join(comps_removed[:4]))
    if "interference" in changes:
        inter = changes["interference"]
        if inter.get("error"):
            parts.append("干涉复测失败：%s" % inter["error"])
        else:
            parts.append("干涉基线变化 %s处/%.3fmm³ → %s处/%.3fmm³" % (
                inter["before"]["count"], inter["before"]["totalVolumeMm3"],
                inter["after"]["count"], inter["after"]["totalVolumeMm3"]))
    return {"ok": not changes, "active": True, "changes": changes,
            "summary": "；".join(parts)}


def restore(doc, state):
    """按快照恢复组件位姿与角度驱动值。返回 _restore_pose_state 的结果。"""
    pose = state.get("_pose") if isinstance(state, dict) else None
    if not pose:
        return {"ok": False, "failed": [{"kind": "state", "name": "", "error": "没有可恢复的位姿快照"}]}
    try:
        return _asm()._restore_pose_state(doc, pose)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "failed": [{"kind": "state", "name": "",
                                         "error": "%s: %s" % (type(exc).__name__, exc)}]}


# ------------------------------------------------------------ 文件级回滚

def backup_target(path):
    """保存前在同目录复制一份目标文件，用于保存后校验失败时回滚。"""
    info = {"path": os.path.abspath(path) if path else "", "existed": False,
            "backup": "", "ok": True, "error": ""}
    if not path:
        return info
    info["existed"] = os.path.exists(info["path"])
    if not info["existed"]:
        return info
    bak = info["path"] + ".__save_guard_%s.bak" % uuid.uuid4().hex[:10]
    try:
        shutil.copy2(info["path"], bak)
        info["backup"] = bak
    except OSError as exc:
        info["ok"] = False
        info["error"] = "备份原文件失败（%s: %s）" % (type(exc).__name__, exc)
    return info


def commit_target(info):
    """保存与校验都成功后删除备份；返回清理结果。"""
    if not info or not info.get("backup"):
        return {"ok": True, "removed": ""}
    bak = info["backup"]
    if os.path.exists(bak):
        try:
            os.remove(bak)
            return {"ok": True, "removed": bak}
        except OSError as exc:
            return {"ok": False, "removed": "", "backup": bak,
                    "error": "%s: %s" % (type(exc).__name__, exc)}
    return {"ok": True, "removed": ""}


def rollback_target(info):
    """用备份恢复目标；原本不存在则删掉本轮新文件。"""
    if not info or not info.get("path"):
        return {"ok": True, "action": "none"}
    path = info["path"]
    bak = info.get("backup") or ""
    if info.get("existed"):
        if not bak or not os.path.exists(bak):
            return {"ok": False, "action": "restore_failed",
                    "error": "原文件备份不存在，无法自动回滚"}
        try:
            os.replace(bak, path)
            return {"ok": True, "action": "restored_backup"}
        except OSError as exc:
            # 目标被 SW 句柄短时间占住时，退回复制覆盖再删备份。
            try:
                shutil.copy2(bak, path)
                os.remove(bak)
                return {"ok": True, "action": "restored_backup_copy"}
            except OSError as exc2:
                return {"ok": False, "action": "restore_failed", "backup": bak,
                        "error": "回滚失败（%s: %s；%s: %s），备份保留在 %s"
                                 % (type(exc).__name__, exc, type(exc2).__name__, exc2, bak)}
    else:
        if os.path.exists(path):
            try:
                os.remove(path)
                return {"ok": True, "action": "removed_new_file"}
            except OSError as exc:
                return {"ok": False, "action": "remove_failed",
                        "error": "删除本轮新文件失败（%s: %s）" % (type(exc).__name__, exc)}
        return {"ok": True, "action": "nothing_created"}