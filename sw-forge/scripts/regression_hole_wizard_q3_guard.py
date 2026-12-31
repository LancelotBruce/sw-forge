# -*- coding: utf-8 -*-
"""Q3 回归（第 4 段）：非法组合守卫 + 旧 force_geometry 回落。

用法（需要 SolidWorks 已打开、sw-forge 桥在线）：
    python.exe scripts\\regression_hole_wizard_q3_guard.py

两件事，都不产生 HoleWzd：
  1. hole M6 fastener=355 → BAD_REQUEST，文案要点出默认 356，且几何体积不变；
  2. size="" force_geometry=true through_dia_mm=5.5 → engine=geometry-forced（ICE 直切）。
"""

import traceback

from hole_wizard_q3_common import Fixture, check, close_enough, require_err


def main():
    with Fixture("Q3_HoleWizard_Guard", "Q3 hole_wizard 非法入参与几何回落守卫回归", "GUARD") as fx:
        print("[2] 非法组合：hole M6 fastener=355", flush=True)
        ins_pre = fx.inspect("inspect pre bad")
        r_bad = require_err("hole_wizard", {
            "doc": fx.doc, "type": "hole", "size": "M6", "fastener": 355, "end": "through",
            "positions": fx.next_pos(), "face_point_mm": fx.face, "face_normal": fx.normal,
        }, "BAD_REQUEST", "hole M6 fastener=355")
        check("356" in str(r_bad.get("message")),
              "非法 355+M6 文案缺默认 356 提示: %s" % r_bad.get("message"))
        ins_post = fx.inspect("inspect post bad")
        close_enough(ins_post.get("volume_mm3"), float(ins_pre.get("volume_mm3")), 1e-4,
                     "bad request volume unchanged")

        print("[3] 旧回落：size=\"\" force_geometry=true", flush=True)
        fx.hole("force_geometry", {"type": "hole", "size": "", "end": "through",
                                  "through_dia_mm": 5.5, "force_geometry": True},
                expect_engine="geometry-forced", expect_dv=-475.166, tol=30)
        fx.finish(expect_holewzd=0)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        print("REGRESSION HOLE WIZARD Q3 GUARD: FAIL")
        traceback.print_exc()
        raise SystemExit(1)
