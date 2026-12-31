# -*- coding: utf-8 -*-
"""Q3 回归（第 3 段）：显式覆盖值 + 配合等级（fit）对孔几何的影响。

用法（需要 SolidWorks 已打开、sw-forge 桥在线）：
    python.exe scripts\\regression_hole_wizard_q3_override.py

4 个 HoleWzd：
  柱沉 M8 blind15 + cb_dia_mm=13 / cb_depth_mm=7 / fit=close；
  锥沉 M8 blind15 + cb_dia_mm=18 / cs_angle_deg=82 / fit=loose；
  hole M6 through fit=medium → throughDiaMm=6.6；fit=loose → 7.0。
"""

import traceback

from hole_wizard_q3_common import Fixture, close_enough


def main():
    with Fixture("Q3_HoleWizard_Override", "Q3 hole_wizard 显式覆盖与配合等级回归", "OVERRIDE") as fx:
        print("[2] 覆盖 / 配合用例（4 个）", flush=True)
        fx.hole("cb_override", {"type": "counterbore", "size": "M8", "end": "blind",
                                "depth_mm": 15, "cb_dia_mm": 13, "cb_depth_mm": 7,
                                "fit": "close"}, expect_dv=-1419.085, tol=60)
        fx.hole("cs_override", {"type": "countersink", "size": "M8", "end": "blind",
                                "depth_mm": 15, "cb_dia_mm": 18, "cs_angle_deg": 82,
                                "fit": "loose"}, expect_dv=-1622.967, tol=80)
        dm = fx.hole("hole_fit_medium", {"type": "hole", "size": "M6", "end": "through",
                                        "fit": "medium"}, expect_dv=-684.239, tol=30)
        close_enough(dm.get("throughDiaMm"), 6.6, 0.05, "hole fit=medium throughDiaMm")
        dl = fx.hole("hole_fit_loose", {"type": "hole", "size": "M6", "end": "through",
                                       "fit": "loose"}, expect_dv=-769.690, tol=35)
        close_enough(dl.get("throughDiaMm"), 7.0, 0.05, "hole fit=loose throughDiaMm")
        fx.finish(expect_holewzd=4)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        print("REGRESSION HOLE WIZARD Q3 OVERRIDE: FAIL")
        traceback.print_exc()
        raise SystemExit(1)
