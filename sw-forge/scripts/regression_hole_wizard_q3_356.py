# -*- coding: utf-8 -*-
"""Q3 回归（第 2 段）：普通孔 hole 的紧固件规格 356 / 357 / 355 与端条件。

用法（需要 SolidWorks 已打开、sw-forge 桥在线）：
    python.exe scripts\\regression_hole_wizard_q3_356.py

7 个 HoleWzd：356 M6 through/blind12/through_both；357 M6 through/blind12；
355 直径规格表（6.6 自动归一 Ø6.6）through、Ø6.60 blind10。单次 HoleWzd 约 50s。
"""

import traceback

from hole_wizard_q3_common import Fixture, check


def main():
    with Fixture("Q3_HoleWizard_356", "Q3 hole_wizard 普通孔 356/357/355 端条件回归", "356") as fx:
        print("[2] 普通孔 356/357/355（7 个）", flush=True)
        fx.hole("hole356_thru", {"type": "hole", "size": "M6", "end": "through"},
                expect_dv=-684.239, tol=30)
        fx.hole("hole356_blind", {"type": "hole", "size": "M6", "end": "blind", "depth_mm": 12},
                expect_dv=-433.156, tol=30)
        fx.hole("hole356_both", {"type": "hole", "size": "M6", "end": "through_both"},
                expect_dv=-684.239, tol=30)
        fx.hole("hole357_thru", {"type": "hole", "size": "M6", "fastener": 357, "end": "through"},
                expect_dv=-392.699, tol=25)
        fx.hole("hole357_blind", {"type": "hole", "size": "M6", "fastener": 357, "end": "blind",
                                  "depth_mm": 12}, expect_dv=-245.451, tol=25)
        d355t = fx.hole("hole355_thru", {"type": "hole", "size": "6.6", "fastener": 355,
                                        "end": "through"}, expect_dv=-684.239, tol=30)
        check(d355t.get("size") == "Ø6.6", "hole355 size 未归一 Ø6.6: %r" % d355t.get("size"))
        d355b = fx.hole("hole355_blind", {"type": "hole", "size": "Ø6.60", "fastener": 355,
                                         "end": "blind", "depth_mm": 10},
                        expect_dv=-364.732, tol=30)
        check(d355b.get("size") == "Ø6.6", "hole355 size 未归一 Ø6.6: %r" % d355b.get("size"))
        fx.finish(expect_holewzd=7)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        print("REGRESSION HOLE WIZARD Q3 356: FAIL")
        traceback.print_exc()
        raise SystemExit(1)
