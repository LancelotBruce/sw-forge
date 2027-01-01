# -*- coding: utf-8 -*-
"""T29 实机回归：InsertNote 写入技术要求文本块，保存重开后回读并闭环比对。

只做一次真实 SolidWorks 探针，不新增生产 op：
  1) 用 ops_drawing_tech.render_technical_requirements 渲染可编辑技术要求模板；
  2) 在测试工程图副本上用 IModelDoc2.InsertNote 写入多行文本块并设置字高/位置；
  3) 保存前扫描视图注释回读，调 check_note_readback 与期望逐行比对；
  4) Save2 -> CloseDoc -> OpenDoc6 重开 -> 再次回读比对；
  5) 输出 JSON 回执，供主清单/实操记录回填。

运行（建议持桥 /lease 独占窗口后直连 COM）：
  python scripts/regression_drawing_tech_template_t29_live.py
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _sub in ("packages/core/py", "packages/drawing/py"):
    _path = os.path.join(ROOT, _sub)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import ops_drawing_tech as dtt  # noqa: E402
import sw_core as sc  # noqa: E402
import sw_document as sd  # noqa: E402

_WORK_ROOT = Path(os.environ.get("SW_FORGE_WORK") or (Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "sw-forge" / "work"))
_TESTS_DIR = _WORK_ROOT / "tests"
DEFAULT_SRC = str(_TESTS_DIR / "T28_verify_A2.SLDDRW")
DEFAULT_DEST = str(_TESTS_DIR / "T29_note_probe_01.SLDDRW")
SPEC = {
    "template": "machining",
    "generalTolerance": "GB/T 1804-m",
    "roughness": "Ra 12.5",
    "chamfer": "C1",
    "fillet": "R2~R3",
    "custom": ["去除毛刺、锐边"],
}
NOTE_POSITION_M = (0.030, 0.090, 0.0)
NOTE_CHAR_HEIGHT_M = 0.003


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _get(obj, name, default=None):
    try:
        return sc._value(obj, name)
    except Exception:  # noqa: BLE001
        return default


def _views(doc):
    out = []
    view = _get(doc, "GetFirstView")
    guard = 0
    while view is not None and guard < 200:
        guard += 1
        out.append(view)
        view = _get(view, "GetNextView")
        if view is None:
            break
    return out


def _notes_of(view):
    raw = _get(view, "GetNotes")
    if raw is None:
        return []
    try:
        return [n for n in raw if n is not None]
    except TypeError:
        return [raw]


def _collect_notes(doc):
    rows = []
    seen = set()
    for view in _views(doc):
        vname = str(_get(view, "GetName2", "") or "")
        for note in _notes_of(view):
            name = str(_get(note, "GetName", "") or "")
            text = str(_get(note, "GetText", "") or "")
            key = (vname, name, text)
            if key in seen:
                continue
            seen.add(key)
            rows.append({"view": vname, "name": name, "text": text})
    return rows


def _find_note(rows, note_name, marker):
    if note_name:
        for row in rows:
            if row["name"] == note_name:
                return row
    for row in rows:
        if marker and marker in row["text"]:
            return row
    return None


def _main_view_name(doc):
    names = []
    for view in _views(doc):
        nm = str(_get(view, "GetName2", "") or "")
        if nm:
            names.append(nm)
    for nm in names:
        if nm == "工程图视图1":
            return nm
    for nm in names:
        if nm and "图纸" not in nm:
            return nm
    return names[0] if names else ""


def _log(msg):
    print("[T29-LIVE] " + msg, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=DEFAULT_SRC)
    ap.add_argument("--dest", default=DEFAULT_DEST)
    ap.add_argument("--json-out", default="")
    ap.add_argument("--keep-open", action="store_true")
    args = ap.parse_args()

    import win32com.client  # noqa: PLC0415

    src = os.path.abspath(args.src)
    dest = os.path.abspath(args.dest)
    if not os.path.isfile(src):
        raise FileNotFoundError(src)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    import shutil  # noqa: PLC0415

    _log("attach SolidWorks")
    sw = win32com.client.GetActiveObject("SldWorks.Application")
    # 上一轮若残留同名测试文档，先丢弃关闭，避免重复插入或写到旧内存文档。
    try:
        _log("check stale dest doc")
        stale = sd.focus_doc(sw, dest)
        if stale is not None:
            _log("close stale dest doc")
            sd.close_document(sw, stale, discard=True)
    except Exception as exc:  # noqa: BLE001
        _log("stale cleanup skipped: %s" % exc)
    _log("copy source -> dest")
    shutil.copy2(src, dest)

    tpl = dtt.render_technical_requirements(SPEC)
    if tpl.get("status") != "pass":
        raise RuntimeError("技术要求模板渲染未通过：%s" % json.dumps(tpl, ensure_ascii=False))
    expected_lines = [tpl["blockTitle"]] + list(tpl["numberedLines"])
    block_text = "\r\n".join(expected_lines)

    doc = None
    doc2 = None
    try:
        _log("open dest")
        doc, errs, warns = sd.open_document_by_path(sw, dest, 3, 1)
        if doc is None:
            raise RuntimeError("OpenDoc6 失败 errors=%s warnings=%s" % (errs, warns))
        doc = sd.focus_doc(sw, dest)
        _log("focus dest done")

        view_name = _main_view_name(doc)
        _log("main view=%s" % view_name)
        try:
            doc.ActivateView(view_name)
        except Exception:  # noqa: BLE001
            pass
        doc.ClearSelection2(True)
        _log("InsertNote start")
        note = doc.InsertNote(block_text)
        _log("InsertNote returned %r" % (note is not None))
        if note is None:
            raise RuntimeError("InsertNote 返回 None")
        note_name = str(_get(note, "GetName", "") or "")
        tf = _get(note, "GetTextFormat")
        if tf is not None:
            tf.CharHeight = NOTE_CHAR_HEIGHT_M
            note.SetTextFormat(0, tf)
        ann = _get(note, "GetAnnotation")
        if ann is not None:
            ann.SetPosition(*NOTE_POSITION_M)
        doc.ClearSelection2(True)
        try:
            rebuilt = bool(doc.EditRebuild3)
        except Exception as exc:  # noqa: BLE001
            rebuilt = "ERR:%s" % exc
        try:
            doc.GraphicsRedraw2()
        except Exception:  # noqa: BLE001
            pass

        rows_before = _collect_notes(doc)
        _log("collect notes before: %d" % len(rows_before))
        row_before = _find_note(rows_before, note_name, expected_lines[0])
        if row_before is None:
            raise RuntimeError("InsertNote 后未在视图注释里找到新注释 %r" % note_name)
        check_before = dtt.check_note_readback(expected_lines, row_before["text"])
        _log("check before: matched=%s" % check_before.get("matched"))

        _log("save in place")
        save_res = sd.save_in_place(doc, rebuilt=isinstance(rebuilt, bool) and rebuilt)
        _log("save returned ok=%s" % save_res.get("ok"))
        save_ok = bool(save_res.get("ok"))
        dirty_after_save = sd.is_dirty(doc)
        if not save_ok:
            raise RuntimeError("保存失败：%s" % json.dumps(save_res, ensure_ascii=False))
        size = os.path.getsize(dest)
        sha = _sha256(dest)
        _log("close after save")
        close_res = sd.close_document(sw, doc, discard=True)
        doc = None
        _log("close after save done")

        _log("reopen dest")
        doc2, errs2, warns2 = sd.open_document_by_path(sw, dest, 3, 1)
        if doc2 is None:
            raise RuntimeError("重开 OpenDoc6 失败 errors=%s warnings=%s" % (errs2, warns2))
        doc2 = sd.focus_doc(sw, dest)
        _log("focus reopened done")
        rows_after = _collect_notes(doc2)
        _log("collect notes after: %d" % len(rows_after))
        row_after = _find_note(rows_after, note_name, expected_lines[0])
        if row_after is None:
            raise RuntimeError("重开后未找到注释 %r" % note_name)
        check_after = dtt.check_note_readback(expected_lines, row_after["text"])
        _log("check after: matched=%s" % check_after.get("matched"))
        if not args.keep_open:
            close_after = sd.close_document(sw, doc2, discard=True)
            doc2 = None
            _log("closed reopened doc")
        else:
            close_after = {"closed": False, "keptOpen": True}
    finally:
        for leftover in (doc, doc2):
            if leftover is not None:
                try:
                    sd.close_document(sw, leftover, discard=True)
                except Exception:  # noqa: BLE001
                    pass

    ok = bool(check_before.get("matched") and check_after.get("matched") and save_ok)
    report = {
        "schemaVersion": "sw-forge.t29-insertnote-live.v1",
        "ok": ok,
        "source": src,
        "dest": dest,
        "viewName": view_name,
        "noteName": note_name,
        "positionMm": [round(x * 1000.0, 3) for x in NOTE_POSITION_M],
        "charHeightMm": round(NOTE_CHAR_HEIGHT_M * 1000.0, 3),
        "template": {
            "status": tpl.get("status"),
            "blockTitle": tpl.get("blockTitle"),
            "lines": tpl.get("lines"),
            "numberedLines": tpl.get("numberedLines"),
        },
        "expectedLines": expected_lines,
        "insert": {
            "rebuilt": rebuilt,
            "readback": row_before,
            "check": check_before,
        },
        "persistence": {
            "saveResult": save_res,
            "saveOk": save_ok,
            "dirtyAfterSave": dirty_after_save,
            "size": size,
            "sha256": sha,
            "close": close_res,
            "reopen": {"errors": errs2, "warnings": warns2},
            "readback": row_after,
            "check": check_after,
            "closeAfter": close_after,
        },
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        out = os.path.abspath(args.json_out)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
