# -*- coding: utf-8 -*-
"""Q3 回归：hole_wizard 五类孔所有端条件走真 HoleWzd（普通孔/柱锥沉盲孔/两侧贯通）。

用法（需要 SolidWorks 已打开、sw-forge 桥在线）：
    D:\\Python\\python.exe scripts\\regression_hole_wizard_q3.py

流程（临时件走 dev_new/dev_close，结束删件并删开工卡）：
  1. 120x80x20 方块（192000 mm^3），在顶面打 13 个孔：
     counterbore/countersink M8 x (through/blind15/through_both)；
     hole 默认 356 M6 x (through/blind12/through_both)；
     hole 357 M6 x (through/blind12)；
     hole 355（6.6 自动归一 Ø6.6）through；hole 355（Ø6.60）blind10。
     全部必须 engine=toolbox-wizard 且自校验 ratio 在 0.5–2.0。
  2. 覆盖/配合用例：柱沉显式 cb_dia_mm/cb_depth_mm/fit=close；
     锥沉显式 cb_dia_mm/cs_angle_deg/fit=loose；
     hole M6 through fit=medium→throughDiaMm=6.6 / fit=loose→7.0。
  3. 非法组合 hole M6 fastener=355 → BAD_REQUEST 且不改几何。
  4. 旧回落用法 size="" force_geometry=true through_dia_mm=5.5 → engine=geometry-forced。
  5. 最终单实体、HoleWzd=17（13 基础 + 4 覆盖/配合；force_geometry 走 ICE 不计）、体积 = 192000 + 各次 dV 之和。
"""

import json
import os
import time
import traceback
import urllib.request

BASE = "http://127.0.0.1:47901"
WORK = os.environ.get("SW_FORGE_WORK", r"D:\DSH-MODELING\work")


def call(op, args, timeout=300):
    body = json.dumps({"op": op, "args": args}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + "/op", data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resp = json.loads(r.read().decode("utf-8"))
    if isinstance(resp, dict) and resp.get("pending"):
        jid = resp.get("jobId")
        t0 = time.time()
        while time.time() - t0 < timeout:
            with urllib.request.urlopen(BASE + "/job?jobId=%s&wait=120" % jid,
                                        timeout=timeout + 60) as r:
                j = json.loads(r.read().decode("utf-8"))
            d = j.get("data") if isinstance(j, dict) else None
            if not isinstance(d, dict):
                d = {}
            if d.get("result") is not None:
                return d["result"]
            state = d.get("state") or d.get("status")
            if state in ("done", "error", "failed") or (isinstance(j, dict) and j.get("ok") is False):
                return d.get("result") or j
        return {"ok": False, "code": "TIMEOUT", "message": "job poll timeout"}
    return resp


def data_of(reply):
    return (reply or {}).get("data") if isinstance(reply, dict) else None


def require_ok(op, args, label, timeout=900):
    r = call(op, args, timeout=timeout)
    if not isinstance(r, dict) or r.get("ok") is not True:
        raise AssertionError("%s: op FAILED code=%s message=%s" % (
            label, (r or {}).get("code"), (r or {}).get("message")))
    d = data_of(r)
    if not isinstance(d, dict):
        raise AssertionError("%s: 回包没有 data: %r" % (label, r))
    return d


def require_err(op, args, code, label):
    r = call(op, args)
    if not isinstance(r, dict) or r.get("ok") is not False:
        raise AssertionError("%s: 期望失败 %s，实际 %r" % (label, code, (r or {}).get("ok")))
    if r.get("code") != code:
        raise AssertionError("%s: 期望 code=%s，实际 %s（%s）" % (
            label, code, r.get("code"), r.get("message")))
    return r


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def close_enough(actual, expected, tol, label):
    check(isinstance(actual, (int, float)), "%s: 非数值 %r" % (label, actual))
    check(abs(float(actual) - expected) <= tol,
          "%s: 实际 %.6f 与期望 %.6f 差超过 %.6f" % (label, actual, expected, tol))


def main():
    st = require_ok("status", {}, "status")
    check(str(st.get("sw") or "") not in ("", "未连接"), "status: SolidWorks 未连接")
    print("[0] bridge/SW status OK", flush=True)

    doc = None
    card_path = None
    try:
        made = require_ok("dev_new", {"name": "Q3_HoleWizard_Reg",
                                      "purpose": "Q3 hole_wizard 五类孔端条件回归"}, "dev_new")
        doc = str(made.get("title") or made.get("path") or made.get("doc") or "")
        check(bool(doc), "dev_new: 没拿到文档名: %s" % json.dumps(made, ensure_ascii=False)[:400])
        card_path = os.path.join(WORK, "cards", doc + ".json")
        os.makedirs(os.path.dirname(card_path), exist_ok=True)
        card = {"version": 1, "part": doc, "solidCount": 1, "features": ["基体", "HoleWzd"],
                "volumeMm3": 0, "volumeTolPct": 5, "bboxMm": [120, 80, 20],
                "note": "Q3 hole_wizard all-end-conditions regression"}
        with open(card_path, "w", encoding="utf-8") as f:
            json.dump(card, f, ensure_ascii=False, indent=2)
        print("[1] temp doc = %s" % doc, flush=True)

        b = require_ok("build", {"doc": doc, "atomic": True, "steps": [
            {"op": "sketch", "on": "front",
             "entities": [{"type": "rectangle", "corner": [-60, -40, 0],
                           "opposite": [60, 40, 0]}]},
            {"op": "extrude", "sketch": "草图1", "depth": 20},
        ]}, "build block")
        close_enough(b.get("volume_mm3"), 192000.0, 1.0, "block volume")
        z = 20.0
        face = [0, 0, z]
        normal = [0, 0, 1]
        dvs = []

        def hole(label, args, expect_engine="toolbox-wizard", expect_dv=None, tol=None):
            a = {"doc": doc, "positions": args.pop("pos"), "face_point_mm": face,
                 "face_normal": normal, "fallback": False}
            a.update(args)
            d = require_ok("hole_wizard", a, label, timeout=900)
            check(d.get("engine") == expect_engine,
                  "%s: engine=%s（期望 %s）" % (label, d.get("engine"), expect_engine))
            dV = d.get("volumeDeltaMm3")
            check(isinstance(dV, (int, float)) and dV < 0, "%s: volumeDeltaMm3=%r" % (label, dV))
            if expect_dv is not None:
                close_enough(dV, expect_dv, tol or 80.0, label + " dV")
            if expect_engine == "toolbox-wizard":
                v = d.get("verify") or {}
                check(v.get("ok") is True, "%s: 自校验未通过: %s" % (label, v))
                ratio = v.get("ratio")
                check(isinstance(ratio, (int, float)) and 0.5 <= ratio <= 2.0,
                      "%s: ratio=%r 超出 0.5–2.0" % (label, ratio))
                check(bool(d.get("feature")) and bool(d.get("sketch")),
                      "%s: 缺 feature/sketch 名" % label)
            dvs.append(float(dV))
            print("  %-18s engine=%s dV=%.3f throughDiaMm=%s" % (
                label, d.get("engine"), dV, d.get("throughDiaMm")), flush=True)
            return d

        print("[2] 13 个 type x end 组合", flush=True)
        x, y, i = -48.0, -30.0, 0

        def pos():
            nonlocal x, y, i
            if i and i % 5 == 0:
                x, y = -48.0, y + 20.0
            p = [x, y, z]
            x += 24.0
            i += 1
            return [p]

        hole("cb_thru", {"pos": pos(), "type": "counterbore", "size": "M8", "end": "through"},
             expect_dv=-2290.221, tol=60)
        hole("cb_blind", {"pos": pos(), "type": "counterbore", "size": "M8", "end": "blind",
                          "depth_mm": 15}, expect_dv=-2029.472, tol=60)
        hole("cb_both", {"pos": pos(), "type": "counterbore", "size": "M8", "end": "through_both"},
             expect_dv=-2290.221, tol=60)
        hole("cs_thru", {"pos": pos(), "type": "countersink", "size": "M8", "end": "through"},
             expect_dv=-1617.001, tol=50)
        hole("cs_blind", {"pos": pos(), "type": "countersink", "size": "M8", "end": "blind",
                          "depth_mm": 15}, expect_dv=-1356.252, tol=50)
        hole("cs_both", {"pos": pos(), "type": "countersink", "size": "M8", "end": "through_both"},
             expect_dv=-1617.001, tol=50)
        hole("hole356_thru", {"pos": pos(), "type": "hole", "size": "M6", "end": "through"},
             expect_dv=-684.239, tol=30)
        hole("hole356_blind", {"pos": pos(), "type": "hole", "size": "M6", "end": "blind",
                               "depth_mm": 12}, expect_dv=-433.156, tol=30)
        hole("hole356_both", {"pos": pos(), "type": "hole", "size": "M6", "end": "through_both"},
             expect_dv=-684.239, tol=30)
        hole("hole357_thru", {"pos": pos(), "type": "hole", "size": "M6", "fastener": 357,
                              "end": "through"}, expect_dv=-392.699, tol=25)
        hole("hole357_blind", {"pos": pos(), "type": "hole", "size": "M6", "fastener": 357,
                               "end": "blind", "depth_mm": 12}, expect_dv=-245.451, tol=25)
        d355t = hole("hole355_thru", {"pos": pos(), "type": "hole", "size": "6.6",
                                      "fastener": 355, "end": "through"},
                     expect_dv=-684.239, tol=30)
        check(d355t.get("size") == "Ø6.6", "hole355 size 未归一 Ø6.6: %r" % d355t.get("size"))
        d355b = hole("hole355_blind", {"pos": pos(), "type": "hole", "size": "Ø6.60",
                                       "fastener": 355, "end": "blind", "depth_mm": 10},
                     expect_dv=-364.732, tol=30)
        check(d355b.get("size") == "Ø6.6", "hole355 size 未归一 Ø6.6: %r" % d355b.get("size"))

        print("[3] 覆盖 / 配合用例", flush=True)
        hole("cb_override", {"pos": pos(), "type": "counterbore", "size": "M8", "end": "blind",
                             "depth_mm": 15, "cb_dia_mm": 13, "cb_depth_mm": 7, "fit": "close"},
             expect_dv=-1419.085, tol=60)
        hole("cs_override", {"pos": pos(), "type": "countersink", "size": "M8", "end": "blind",
                             "depth_mm": 15, "cb_dia_mm": 18, "cs_angle_deg": 82, "fit": "loose"},
             expect_dv=-1622.967, tol=80)
        dm = hole("hole_fit_medium", {"pos": pos(), "type": "hole", "size": "M6",
                                      "end": "through", "fit": "medium"},
                  expect_dv=-684.239, tol=30)
        close_enough(dm.get("throughDiaMm"), 6.6, 0.05, "hole fit=medium throughDiaMm")
        dl = hole("hole_fit_loose", {"pos": pos(), "type": "hole", "size": "M6",
                                     "end": "through", "fit": "loose"},
                  expect_dv=-769.690, tol=35)
        close_enough(dl.get("throughDiaMm"), 7.0, 0.05, "hole fit=loose throughDiaMm")

        print("[4] 非法组合 / 旧回落", flush=True)
        ins_pre = require_ok("inspect", {"doc": doc, "features": True, "diag": "off"},
                             "inspect pre bad")
        r_bad = require_err("hole_wizard", {
            "doc": doc, "type": "hole", "size": "M6", "fastener": 355, "end": "through",
            "positions": [[0, 0, z]], "face_point_mm": face, "face_normal": normal,
        }, "BAD_REQUEST", "hole M6 fastener=355")
        check("356" in str(r_bad.get("message")), "非法 355+M6 文案缺默认 356 提示: %s" % r_bad.get("message"))
        ins_post = require_ok("inspect", {"doc": doc, "features": True, "diag": "off"},
                              "inspect post bad")
        close_enough(ins_post.get("volume_mm3"), float(ins_pre.get("volume_mm3")), 1e-4,
                     "bad request volume unchanged")
        hole("force_geometry", {"pos": pos(), "type": "hole", "size": "", "end": "through",
                                "through_dia_mm": 5.5, "force_geometry": True},
             expect_engine="geometry-forced", expect_dv=-475.166, tol=30)

        print("[5] 最终几何校验", flush=True)
        ins = require_ok("inspect", {"doc": doc, "features": True, "diag": "off"}, "final inspect")
        check(ins.get("solidCount") == 1, "final solidCount=%s" % ins.get("solidCount"))
        feats = ins.get("features") or []
        hw_count = sum(1 for f in feats if isinstance(f, dict) and f.get("type") == "HoleWzd")
        # 13 个基础组合 + 4 个覆盖/配合用例 = 17 个 HoleWzd；force_geometry 走 ICE 不计
        check(hw_count == 17, "HoleWzd 数量=%s（期望 17）" % hw_count)
        expected_vol = 192000.0 + sum(dvs)
        close_enough(ins.get("volume_mm3"), expected_vol, 2.0, "final volume")
        print("REGRESSION HOLE WIZARD Q3: PASS (vol=%.3f HoleWzd=%d)" % (
            ins.get("volume_mm3"), hw_count), flush=True)
    finally:
        if doc:
            try:
                r = call("dev_close", {"doc": doc, "delete": True})
                print("[cleanup] dev_close ok=%s code=%s" % (r.get("ok"), r.get("code")), flush=True)
            except Exception:  # noqa: BLE001
                print("[cleanup] dev_close failed:\n" + traceback.format_exc(), flush=True)
        if card_path and os.path.exists(card_path):
            try:
                os.remove(card_path)
                print("[cleanup] card removed", flush=True)
            except Exception:  # noqa: BLE001
                print("[cleanup] card remove failed:\n" + traceback.format_exc(), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        print("REGRESSION HOLE WIZARD Q3: FAIL")
        traceback.print_exc()
        raise SystemExit(1)