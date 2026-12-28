# -*- coding: utf-8 -*-
"""T46 参考图量测脚本的离线回归：用合成图验证标定、量距、直径、PCD、夹角、扫描线与告警。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import image_measure as M  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print("%s %s%s" % ("PASS" if cond else "FAIL", name, (" :: " + detail) if detail else ""))


def make_image(path):
    """400x300 白底：横向 200px 黑线（x=100..300,y=150）、圆（中心 300,90 半径 40）。"""
    img = Image.new("RGB", (400, 300), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([100, 146, 300, 154], fill=(0, 0, 0))
    d.ellipse([260, 50, 340, 130], outline=(0, 0, 0), width=3)
    img.save(path)


def make_red_overlay_image(path):
    """同上，另外在 x=200 画一条纯红竖线（模拟工程图上的红色网格/标注叠加层）。"""
    img = Image.new("RGB", (400, 300), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([100, 146, 300, 154], fill=(0, 0, 0))
    d.rectangle([199, 100, 201, 200], fill=(230, 30, 30))
    img.save(path)


def run_args(**kw):
    argv = []
    for k, v in kw.items():
        flag = "--" + k.replace("__", "-")
        if isinstance(v, list):
            for item in v:
                argv += [flag, str(item)]
        elif v is True:
            argv += [flag]
        elif v is not None:
            argv += [flag, str(v)]
    return M.main(argv)


def main():
    tmp = tempfile.mkdtemp(prefix="t46m_")
    img = os.path.join(tmp, "synthetic.png")
    make_image(img)
    out_json = os.path.join(tmp, "out.json")
    prev = os.path.join(tmp, "prev.png")

    rc = run_args(image=img, span="100,150,300,150", span__mm=50,
                  dist="100,150,300,150",
                  diameter="300,90,340,90",
                  pcd="200,150,260,150",
                  angle="240,150,200,150,200,110",
                  scan="H:50,150,350",
                  preview=prev, json=out_json)
    rep = json.load(open(out_json, encoding="utf-8"))
    check("退出码 0", rc == 0, "rc=%s" % rc)
    check("标定 px/mm", rep["calibration"]["pxPerMm"] == 4.0,
          "pxPerMm=%s" % rep["calibration"]["pxPerMm"])

    by = {m["kind"]: m for m in rep["measurements"]}
    check("距离 200px=50mm", by["distance"]["px"] == 200.0 and by["distance"]["mm"] == 50.0,
          "%s/%s" % (by["distance"]["px"], by["distance"]["mm"]))
    check("直径 80px=20mm", by["diameter"]["px"] == 80.0 and by["diameter"]["mm"] == 20.0,
          "%s/%s" % (by["diameter"]["px"], by["diameter"]["mm"]))
    check("PCD 120px=30mm", by["pcd"]["px"] == 120.0 and by["pcd"]["mm"] == 30.0,
          "%s/%s" % (by["pcd"]["px"], by["pcd"]["mm"]))
    check("夹角 90°", by["angle"]["valueDeg"] == 90.0, "deg=%s" % by["angle"]["valueDeg"])

    sc = rep["scans"][0]
    check("扫描线一段", len(sc["runs"]) == 1, "runs=%s" % len(sc["runs"]))
    check("扫描段长度 200px=50mm",
          sc["runs"][0]["px"] == 200.0 and sc["runs"][0]["mm"] == 50.0,
          "%s/%s" % (sc["runs"][0]["px"], sc["runs"][0]["mm"]))
    check("标注图落盘", os.path.isfile(prev) and os.path.getsize(prev) > 0)

    # 无标定：只报像素 + NO_CALIBRATION
    rc2 = run_args(image=img, dist="100,150,300,150", json=out_json)
    rep2 = json.load(open(out_json, encoding="utf-8"))
    check("无标定不折算毫米", rc2 == 0 and rep2["measurements"][0]["mm"] is None)
    check("无标定给 NO_CALIBRATION",
          any(w["code"] == "NO_CALIBRATION" for w in rep2["warnings"]))

    # 给了标定点却不给长度 → BAD_REQUEST
    rc3 = run_args(image=img, span="100,150,300,150")
    check("缺 --span-mm 报 BAD_REQUEST", rc3 == 2, "rc=%s" % rc3)
    # 标定坐标个数不对 → BAD_REQUEST
    rc4 = run_args(image=img, span="1,2,3", span__mm=10)
    check("标定坐标不足 4 个报 BAD_REQUEST", rc4 == 2, "rc=%s" % rc4)
    # 标定两点重合 → BAD_REQUEST
    rc5 = run_args(image=img, span="100,150,100,150", span__mm=10)
    check("标定两点重合报 BAD_REQUEST", rc5 == 2, "rc=%s" % rc5)
    # 扫描轴向非法 → BAD_REQUEST
    rc6 = run_args(image=img, scan="D:1,2,3")
    check("扫描轴向非法报 BAD_REQUEST", rc6 == 2, "rc=%s" % rc6)

    # 彩色叠加层：红线落在黑线上不该打断暗段；只有红线时 ink=black 应当看不见
    red_img = os.path.join(tmp, "red_overlay.png")
    make_red_overlay_image(red_img)
    rc7 = run_args(image=red_img, scan="H:50,120,350", json=out_json)
    rep7 = json.load(open(out_json, encoding="utf-8"))
    runs7 = rep7["scans"][0]["runs"]
    check("默认 ink=any 把红线当暗段（y=120 只有红线一段 3px）",
          rc7 == 0 and len(runs7) == 1 and runs7[0]["px"] == 2.0,
          "runs=%s px=%s" % (len(runs7), runs7[0]["px"] if runs7 else None))
    rc8 = run_args(image=red_img, scan="H:50,120,350", ink="black", json=out_json)
    rep8 = json.load(open(out_json, encoding="utf-8"))
    check("ink=black 看不见红线（0 段）",
          rc8 == 0 and len(rep8["scans"][0]["runs"]) == 0,
          "runs=%s" % len(rep8["scans"][0]["runs"]))
    rc9 = run_args(image=red_img, scan="H:50,150,350", ink="black", json=out_json)
    rep9 = json.load(open(out_json, encoding="utf-8"))
    runs9 = rep9["scans"][0]["runs"]
    check("ink=black 红线压过黑线时不打断暗段（仍 1 段 200px）",
          rc9 == 0 and len(runs9) == 1 and runs9[0]["px"] == 200.0,
          "runs=%s px=%s" % (len(runs9), runs9[0]["px"] if runs9 else None))
    check("扫描结果回写 ink 字段", rep9["scans"][0].get("ink") == "black",
          "ink=%s" % rep9["scans"][0].get("ink"))

    fails = [r for r in RESULTS if not r[1]]
    print("ALL PASS regression_image_measure (%d 项)" % len(RESULTS)
          if not fails else "FAILED %d/%d" % (len(fails), len(RESULTS)))
    shutil.rmtree(tmp, ignore_errors=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
