# -*- coding: utf-8 -*-
"""
D5 撤销 / 重做（SW2024 实机校准）。

实测（2026-12-21，SW2024 SP0.1，测试件 40×30×10 凸台 + Ø10 深 4 切除）：
- `IModelDoc2.EditUndo2(Int32 Steps) -> Void` / `EditRedo2(Int32 Steps) -> Void`
  都可经晚绑定直接调用，返回 None；
- 撤销栈按 SolidWorks 自己的事务步进：1 步撤掉切除（留草图），再 1 步撤掉
  凸台并连带撤掉依赖它的草图；重做对称恢复；
- 空栈/超出栈深时 **不抛异常、返回 None、文档不变**，只能靠前后快照判断
  `changed`。这里不做假的成功：返回 changed=false + warning，交由调用方判断。
"""

from __future__ import annotations

from sw_forge_runtime import _sw, _target_doc

OPS = {}
_MAX_STEPS = 50


def op(func):
    OPS[func.__name__] = func
    return func


def _parse_steps(value):
    if value is None or value == "":
        return 1
    if isinstance(value, bool):
        raise _bad("steps 要是 1..%d 的整数，不能是布尔值" % _MAX_STEPS)
    if isinstance(value, float) and not value.is_integer():
        raise _bad("steps 要是 1..%d 的整数，收到 %r" % (_MAX_STEPS, value))
    try:
        steps = int(value)
    except (TypeError, ValueError):
        raise _bad("steps 要是 1..%d 的整数，收到 %r" % (_MAX_STEPS, value))
    if steps < 1 or steps > _MAX_STEPS:
        raise _bad("steps 要在 1..%d 之间，收到 %d" % (_MAX_STEPS, steps))
    return steps


def _bad(message):
    import sw_com
    raise sw_com.SwError("BAD_REQUEST：" + message)


def _solid_count(doc):
    for call in (lambda: doc.GetBodies2(0, False),
                 lambda: doc.Extension.GetBodies2(0, False)):
        try:
            result = call()
            return 0 if result is None else len(list(result))
        except Exception:  # noqa: BLE001
            continue
    return None


def _snapshot(doc):
    """只读状态快照；拿不到的项给 None，不抛。"""
    import sw_com
    snap = {
        "title": "",
        "type": None,
        "featureCount": None,
        "solidCount": None,
        "volumeMm3": None,
        "surfaceAreaMm2": None,
        "centerMm": None,
        "bboxSizeMm": None,
        "recentFeatures": [],
    }
    try:
        snap["title"] = sw_com.doc_title(doc) or ""
    except Exception:  # noqa: BLE001
        pass
    try:
        snap["type"] = int(sw_com._value(doc, "GetType"))
    except Exception:  # noqa: BLE001
        pass
    try:
        snap["featureCount"] = int(sw_com._value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        pass
    snap["solidCount"] = _solid_count(doc)
    try:
        mass = sw_com.mass_properties(doc)
        snap["volumeMm3"] = mass.get("volume_mm3")
        snap["surfaceAreaMm2"] = mass.get("surface_area_mm2")
        snap["centerMm"] = mass.get("center_mm")
    except Exception:  # noqa: BLE001
        pass
    try:
        box = sw_com.part_box_mm(doc)
        if box:
            snap["bboxSizeMm"] = box.get("size_mm")
    except Exception:  # noqa: BLE001
        pass
    try:
        items = sw_com.tree_items(doc)
        snap["recentFeatures"] = [name for name, _kind, _feat in items[-4:]]
    except Exception:  # noqa: BLE001
        pass
    return snap


def _num_close(a, b, abs_tol=1e-6, rel_tol=1e-7):
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        a = float(a)
        b = float(b)
    except (TypeError, ValueError):
        return a == b
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


def _vec_close(a, b, abs_tol=1e-6):
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        if len(a) != len(b):
            return False
        return all(_num_close(x, y, abs_tol=abs_tol) for x, y in zip(a, b))
    except TypeError:
        return a == b


def _diff(before, after):
    changed = False
    reasons = []
    for key in ("featureCount", "solidCount", "recentFeatures"):
        if before.get(key) != after.get(key):
            changed = True
            reasons.append(key)
    if not _num_close(before.get("volumeMm3"), after.get("volumeMm3"), abs_tol=1e-3, rel_tol=1e-7):
        changed = True
        reasons.append("volumeMm3")
    if not _num_close(before.get("surfaceAreaMm2"), after.get("surfaceAreaMm2"), abs_tol=1e-3, rel_tol=1e-7):
        changed = True
        reasons.append("surfaceAreaMm2")
    if not _vec_close(before.get("centerMm"), after.get("centerMm")):
        changed = True
        reasons.append("centerMm")
    if not _vec_close(before.get("bboxSizeMm"), after.get("bboxSizeMm")):
        changed = True
        reasons.append("bboxSizeMm")
    return changed, reasons


def _delta(before, after):
    def sub(a, b):
        if a is None or b is None:
            return None
        try:
            return float(b) - float(a)
        except (TypeError, ValueError):
            return None
    out = {
        "featureCount": (after.get("featureCount") - before.get("featureCount"))
        if before.get("featureCount") is not None and after.get("featureCount") is not None else None,
        "solidCount": (after.get("solidCount") - before.get("solidCount"))
        if before.get("solidCount") is not None and after.get("solidCount") is not None else None,
        "volumeMm3": sub(before.get("volumeMm3"), after.get("volumeMm3")),
    }
    return out


def _history(kind, args):
    import sw_com
    args = args or {}
    steps = _parse_steps(sw_com.arg(args, "steps", sw_com.arg(args, "count")))
    sw = _sw(args)
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_DOC：拿不到目标文档，无法%s" % ("撤销" if kind == "undo" else "重做"))
    method = "EditUndo2" if kind == "undo" else "EditRedo2"
    before = _snapshot(doc)
    try:
        ret = sw_com._value(doc, method, steps)
    except Exception as exc:  # noqa: BLE001
        code = "UNDO_FAILED" if kind == "undo" else "REDO_FAILED"
        raise sw_com.SwError(
            "%s：%s(%d) 调用失败（%s: %s）" % (code, method, steps, type(exc).__name__, exc)
        ) from exc
    after = _snapshot(doc)
    changed, reasons = _diff(before, after)
    out = {
        "ok": True,
        "action": kind,
        "api": method,
        "steps": steps,
        "changed": changed,
        "changedFields": reasons,
        "doc": after.get("title") or before.get("title") or "",
        "returnValue": str(ret) if ret is not None else None,
        "before": before,
        "after": after,
        "delta": _delta(before, after),
    }
    if not changed:
        verb = "撤销" if kind == "undo" else "重做"
        out["warning"] = (
            "NO_CHANGE：%s栈为空、步数超过可%s深度，或撤销/重做的是视图/选择类非建模操作；"
            "文档几何与特征树未检测到变化。" % (verb, verb)
        )
    return out


@op
def undo(args):
    """D5 撤销：调用 IModelDoc2.EditUndo2(steps)，返回前后快照对比（changed 仅在检测到变化时为 true）。"""
    return _history("undo", args)


@op
def redo(args):
    """D5 重做：调用 IModelDoc2.EditRedo2(steps)，返回前后快照对比（changed 仅在检测到变化时为 true）。"""
    return _history("redo", args)