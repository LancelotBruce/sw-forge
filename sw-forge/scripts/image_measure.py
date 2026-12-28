# -*- coding: utf-8 -*-
"""T46 视觉辅助：参考图量测与标定（纯离线，不连 SolidWorks，不新增 op）。

看图建模时最常见的卡点是"图上这段到底多少 mm"：标注给了尺寸、像素要自己换算。
本脚本把这一步固定下来——两点标定出 px/mm，再按像素坐标量距离/直径/PCD/夹角，
或在一条扫描线上找边缘（量外径/壁厚），输出 JSON 与标注图，供约束账本填
`source=像素换算` 的实测值。

用法：
  python scripts/image_measure.py --image refs/壳体_主视图.png \
      --span 412,88,412,632 --span-mm 210 \
      --dist 120,300,480,300 --diameter 300,300,300,404 --pcd 300,300,410,300 \
      --angle 480,300,300,300,300,120 \
      --scan V:300,80,300,640 --scan H:120,300,600,300 --ink black \
      --preview out/量测标注.png --json out/量测.json

口径：
- 标定与量测都是像素坐标，原点在左上，x 向右、y 向下；小数坐标允许。
- 像素距离按欧氏距离取，`--angle` 以顶点为原点算两条边的夹角（0–180°）。
- `--scan` 在一条线上按阈值找暗像素段，报每段起止与长度（mm），用于量外径、壁厚、槽宽。
- 没有标定时像素值照报，mm 为 null 并给 `NO_CALIBRATION` 告警，不猜数。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys

SCHEMA = "sw-forge.image-measure.v1"

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    Image = None


def _pt(text, field):
    if text is None:
        raise ValueError("%s 需要 \"x1,y1,x2,y2\" 形式的四个数" % field)
    parts = [p.strip() for p in str(text).split(",")]
    if len(parts) != 4:
        raise ValueError("%s 需要 4 个数，实际 %d" % (field, len(parts)))
    try:
        return [float(p) for p in parts]
    except ValueError:
        raise ValueError("%s 含非数字：%s" % (field, text))


def _pt6(text, field):
    parts = [p.strip() for p in str(text).split(",")]
    if len(parts) != 6:
        raise ValueError("%s 需要 \"x1,y1,cx,cy,x2,y2\" 六个数字" % field)
    return [float(p) for p in parts]


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _angle_deg(p1, vertex, p2):
    v1 = (p1[0] - vertex[0], p1[1] - vertex[1])
    v2 = (p2[0] - vertex[0], p2[1] - vertex[1])
    n1 = math.hypot(*v1)
    n2 = math.hypot(*v2)
    if not n1 or not n2:
        return None
    cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)
    return math.degrees(math.acos(max(-1.0, min(1.0, cos))))


def _scan_edges(img, spec, threshold, ink="any"):
    """在一条线上找暗像素段。

    spec 形如 "V:x,y0,y1"（竖线：定 x，扫 y0→y1）或 "H:x0,y,x1"（横线：定 y，扫 x0→x1）。
    ink="black" 时只认黑线，把彩色叠加层（红网格、标注）排除掉。
    """
    if ":" not in spec:
        raise ValueError("--scan 需要 \"V:x,y0,y1\" 或 \"H:x0,y,x1\"")
    axis, rest = spec.split(":", 1)
    axis = axis.strip().upper()
    nums = [float(p) for p in rest.split(",")]
    if len(nums) != 3:
        raise ValueError("--scan 需要 3 个数：%s" % spec)
    gray = img.convert("L")
    w, h = gray.size
    px = gray.load()
    rgb = img.convert("RGB").load() if ink == "black" else None

    def dark_at(cx, cy):
        """返回 1=暗线，-1=白，0=忽略（ink=black 时的彩色叠加层，不打断暗段）。"""
        if rgb is not None:
            r, g, b = rgb[cx, cy]
            if max(r, g, b) - min(r, g, b) >= 40:
                return 0
        return 1 if px[cx, cy] <= threshold else -1
    if axis == "V":
        x = int(round(nums[0]))
        y0, y1 = int(round(min(nums[1], nums[2]))), int(round(max(nums[1], nums[2])))
        coords = [(x, y) for y in range(max(0, y0), min(h - 1, y1) + 1)]
    elif axis == "H":
        x0, x1 = int(round(min(nums[0], nums[2]))), int(round(max(nums[0], nums[2])))
        y = int(round(nums[1]))
        coords = [(x, y) for x in range(max(0, x0), min(w - 1, x1) + 1)]
    else:
        raise ValueError("--scan 轴向只能是 V 或 H，实际 %s" % axis)

    runs = []
    start = None
    for i, (cx, cy) in enumerate(coords):
        state = dark_at(cx, cy)
        if state == 0:  # 彩色叠加层：忽略，且不打断当前暗段
            continue
        if state == 1 and start is None:
            start = i
        elif state == -1 and start is not None:
            runs.append((coords[start], coords[i - 1]))
            start = None
    if start is not None:
        runs.append((coords[start], coords[-1]))
    return {"axis": axis, "sampleCount": len(coords), "threshold": threshold, "ink": ink,
            "runs": [{"from": list(map(float, a)), "to": list(map(float, b)),
                      "px": round(_dist(a, b), 3)} for a, b in runs]}


def run(args):
    warnings = []
    scale = None  # px per mm
    span = None
    if args.span:
        s = _pt(args.span, "--span")
        px_len = _dist((s[0], s[1]), (s[2], s[3]))
        if px_len <= 0:
            raise ValueError("--span 两点重合，无法标定")
        if not args.span_mm or args.span_mm <= 0:
            raise ValueError("给了 --span 就必须给正的 --span-mm")
        scale = px_len / float(args.span_mm)
        span = {"from": s[:2], "to": s[2:], "px": round(px_len, 3),
                "mm": float(args.span_mm), "pxPerMm": round(scale, 6)}
    else:
        warnings.append({"code": "NO_CALIBRATION",
                         "detail": "没给 --span/--span-mm，只报像素值，不折算毫米"})

    def mm(px):
        return None if scale is None else round(px / scale, 3)

    img = None
    if Image is None:
        warnings.append({"code": "PIL_MISSING", "detail": "没装 Pillow，跳过读图与扫描"})
    elif not args.image or not os.path.isfile(args.image):
        raise ValueError("--image 不存在：%s" % args.image)
    else:
        img = Image.open(args.image)

    measurements = []
    for text in args.dist or []:
        c = _pt(text, "--dist")
        px = _dist((c[0], c[1]), (c[2], c[3]))
        measurements.append({"kind": "distance", "coords": c, "px": round(px, 3),
                             "mm": mm(px)})
    for text in args.diameter or []:
        c = _pt(text, "--diameter")
        r_px = _dist((c[0], c[1]), (c[2], c[3]))
        measurements.append({"kind": "diameter", "coords": c, "radiusPx": round(r_px, 3),
                             "px": round(2 * r_px, 3), "mm": mm(2 * r_px)})
    for text in args.pcd or []:
        c = _pt(text, "--pcd")
        r_px = _dist((c[0], c[1]), (c[2], c[3]))
        measurements.append({"kind": "pcd", "coords": c, "radiusPx": round(r_px, 3),
                             "px": round(2 * r_px, 3), "mm": mm(2 * r_px)})
    for text in args.angle or []:
        c = _pt6(text, "--angle")
        deg = _angle_deg((c[0], c[1]), (c[2], c[3]), (c[4], c[5]))
        measurements.append({"kind": "angle", "coords": c,
                             "valueDeg": None if deg is None else round(deg, 3)})

    scans = []
    if args.scan and img is not None:
        for spec in args.scan:
            sc = _scan_edges(img, spec, args.threshold, args.ink)
            for r in sc["runs"]:
                r["mm"] = mm(r["px"])
            sc["note"] = "暗像素段；外径看首末段外沿，壁厚看相邻两段"
            scans.append(sc)

    preview = None
    if args.preview and img is not None:
        canvas = img.convert("RGB").copy()
        draw = ImageDraw.Draw(canvas)
        if span:
            draw.line([tuple(span["from"]), tuple(span["to"])], fill=(0, 128, 255), width=2)
            draw.text((span["from"][0] + 4, span["from"][1]), "cal %dmm" % span["mm"],
                      fill=(0, 128, 255))
        for m in measurements:
            c = m["coords"]
            color = {"distance": (255, 0, 0), "diameter": (0, 160, 0),
                     "pcd": (160, 0, 160), "angle": (200, 120, 0)}[m["kind"]]
            if m["kind"] == "angle":
                draw.line([(c[0], c[1]), (c[2], c[3])], fill=color, width=1)
                draw.line([(c[4], c[5]), (c[2], c[3])], fill=color, width=1)
                label = "%.1f deg" % (m["valueDeg"] or 0)
            else:
                draw.line([(c[0], c[1]), (c[2], c[3])], fill=color, width=2)
                label = ("%s mm" % m["mm"]) if m["mm"] is not None else ("%s px" % m["px"])
                if m["kind"] == "diameter":
                    label = "Ø" + label
                elif m["kind"] == "pcd":
                    label = "PCD " + label
            draw.text((c[0] + 3, c[1] - 11), label, fill=color)
        os.makedirs(os.path.dirname(os.path.abspath(args.preview)) or ".", exist_ok=True)
        canvas.save(args.preview)
        preview = args.preview

    return {
        "schema_version": SCHEMA,
        "generatedAt": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "image": os.path.abspath(args.image) if args.image else None,
        "imageSize": list(img.size) if img is not None else None,
        "calibration": span,
        "measurements": measurements,
        "scans": scans,
        "preview": preview,
        "warnings": warnings,
    }


def render_summary(rep):
    out = []
    cal = rep["calibration"]
    if cal:
        out.append("标定：%.3f px = %.3f mm → %.4f px/mm" % (cal["px"], cal["mm"], cal["pxPerMm"]))
    else:
        out.append("标定：无（只报像素）")
    if rep["measurements"]:
        out.append("")
        out.append("| 类型 | 像素 | 毫米 |")
        out.append("|---|---|---|")
        for m in rep["measurements"]:
            if m["kind"] == "angle":
                out.append("| angle | — | %s° |" % m["valueDeg"])
            else:
                out.append("| %s | %s | %s |" % (
                    m["kind"], m["px"], "—" if m["mm"] is None else m["mm"]))
    for sc in rep["scans"]:
        out.append("")
        out.append("扫描 %s（阈值 %s）：%d 段" % (sc["axis"], sc["threshold"], len(sc["runs"])))
        for r in sc["runs"]:
            out.append("  - %s → %s  %s px  %s mm" % (
                r["from"], r["to"], r["px"], "—" if r["mm"] is None else r["mm"]))
    if rep["warnings"]:
        out.append("")
        for w in rep["warnings"]:
            out.append("! %s：%s" % (w["code"], w["detail"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="T46 参考图量测与标定（离线）")
    ap.add_argument("--image", required=False)
    ap.add_argument("--span", default=None, help="标定两点 x1,y1,x2,y2")
    ap.add_argument("--span-mm", dest="span_mm", type=float, default=None, help="标定两点的实际长度 mm")
    ap.add_argument("--dist", action="append", help="量距离 x1,y1,x2,y2（可重复）")
    ap.add_argument("--diameter", action="append", help="量直径 cx,cy,edge_x,edge_y（可重复）")
    ap.add_argument("--pcd", action="append", help="量分布圆直径 cx,cy,hole_x,hole_y（可重复）")
    ap.add_argument("--angle", action="append", help="量夹角 x1,y1,cx,cy,x2,y2（可重复）")
    ap.add_argument("--scan", action="append", help="扫描线找暗像素段 V:x,y0,y1 或 H:x0,y,x1（可重复）")
    ap.add_argument("--threshold", type=int, default=128, help="扫描灰度阈值，默认 128")
    ap.add_argument("--ink", choices=["any", "black"], default="any",
                    help="扫描认什么线：any=任何暗像素，black=只认黑线（排除红网格等彩色叠加层）")
    ap.add_argument("--preview", default=None, help="标注图输出路径 PNG")
    ap.add_argument("--json", dest="json_out", default=None, help="结果 JSON 输出路径")
    args = ap.parse_args(argv)
    try:
        rep = run(args)
    except ValueError as exc:
        print("BAD_REQUEST：%s" % exc)
        return 2
    print(render_summary(rep))
    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)) or ".", exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(rep, fh, ensure_ascii=False, indent=2)
        print("\n结果已写入：%s" % args.json_out)
    if rep["preview"]:
        print("标注图已写入：%s" % rep["preview"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
