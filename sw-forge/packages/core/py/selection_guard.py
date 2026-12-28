# -*- coding: utf-8 -*-
"""读取/恢复 SolidWorks 当前选择集的小工具。

interference 与 capture 会清空/改动选择集；如果结束后只清空不恢复，调用方
后续的 Select2/SelectByID2 就会被污染。这里按 GetSelectedObject6(-1) 的顺序
记录对象引用，结束后先 ClearSelection2(True)，再逐个用 Select4/Select2/Select
重新选上；恢复失败的条目在回包中逐项列出，不冒充成功。
"""

import sw_com


def snapshot(doc):
    """记录当前选择集。返回 {objects, count, error}。"""
    try:
        sm = sw_com._value(doc, "SelectionManager")
        count = int(sw_com._value(sm, "GetSelectedObjectCount2", -1) or 0)
    except Exception as exc:  # noqa: BLE001
        return {"objects": [], "count": 0, "error": "%s: %s" % (type(exc).__name__, exc)}
    objects = []
    for index in range(1, count + 1):
        try:
            obj = sw_com._value(sm, "GetSelectedObject6", index, -1)
        except Exception:  # noqa: BLE001
            obj = None
        if obj is not None:
            objects.append(obj)
    return {"objects": objects, "count": len(objects), "error": None}


def _current_count(doc):
    try:
        sm = sw_com._value(doc, "SelectionManager")
        return int(sw_com._value(sm, "GetSelectedObjectCount2", -1) or 0)
    except Exception:  # noqa: BLE001
        return None


def _try_select(obj, append):
    """按常见 COM 入口尝试选中对象；返回命中的方法名或空串。"""
    empty = sw_com.empty_dispatch()
    attempts = []
    for name, argsets in (
        ("Select4", ((append, empty, False), (append, empty))),
        ("Select2", ((append, 0), (append,))),
        ("Select", ((append,), ())),
    ):
        for args in argsets:
            attempts.append((name, args))
    for name, args in attempts:
        try:
            fn = getattr(obj, name, None)
            if fn is None:
                continue
            if callable(fn):
                ok = fn(*args)
            else:
                continue
            if ok:
                return name
        except Exception:  # noqa: BLE001
            continue
    return ""


def restore(doc, snap):
    """把选择集恢复到 snap。返回结构化结果，ok=False 时附 failed 明细。"""
    if not isinstance(snap, dict):
        snap = {"objects": [], "count": 0, "error": "invalid snapshot"}
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    objects = list(snap.get("objects") or [])
    restored = 0
    failed = []
    for index, obj in enumerate(objects):
        method = _try_select(obj, index > 0)
        if method:
            restored += 1
        else:
            failed.append({"index": index, "error": "Select4/Select2/Select 均返回失败"})
    actual = _current_count(doc)
    expected = len(objects)
    if failed:
        # 恢复失败的残局先清干净，避免留下半套选择集继续污染后续 Select2。
        try:
            doc.ClearSelection2(True)
        except Exception:  # noqa: BLE001
            pass
        actual = _current_count(doc)
    return {
        "ok": not failed,
        "expectedCount": expected,
        "restoredCount": restored,
        "actualCount": actual,
        "snapshotError": snap.get("error"),
        "failed": failed,
    }


class SelectionGuard:
    """在块内记录选择集，restore() 时恢复并缓存结果（可重复调用）。"""

    def __init__(self, doc):
        self.doc = doc
        self.snapshot = snapshot(doc)
        self.result = None

    def restore(self):
        if self.result is None:
            self.result = restore(self.doc, self.snapshot)
        return self.result

    @property
    def ok(self):
        return bool((self.result or {}).get("ok"))