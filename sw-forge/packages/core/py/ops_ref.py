# -*- coding: utf-8 -*-
"""
纯图像参考工具（不碰 SolidWorks，不调用 COM）：

  ref_trace    参考图 → 阈值/背景分割 → 连通域 → Moore 边界追踪 → 平滑/抽稀 → 模型 mm 轮廓点
  ref_overlay  渲染图 vs 参考图 → 轮廓提取 → 包围盒对齐 → 叠图 PNG + IoU/Dice/精度/比例差

依赖：Pillow（与 shot.py 相同，缺失时报 PIL_MISSING）。
为什么单独一个文件：与 ops_gb.py 一样是离线可跑的纯计算 op，不拖 SW 连接；
实测路径见 packages/core/CHANGELOG.md 的 2026-12-19 条目。
"""

import hashlib
import json
import math
import os
import sys

OPS = {}


def op(func):
    """注册装饰器（与 ops_gb / 文档类 op 同款）。"""
    OPS[func.__name__] = func
    return func


def _fail(code, message):
    """抛 SwError（run_op 会拆成顶层 code/message）；离线导入 sw_com 失败时退化为带前缀异常。"""
    text = "%s：%s" % (code, message)
    try:
        from sw_com import SwError
        raise SwError(text)
    except ImportError:
        raise RuntimeError(text)


def _pil():
    try:
        from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps
        return Image, ImageChops, ImageDraw, ImageFont, ImageOps
    except Exception as exc:  # noqa: BLE001
        _fail("PIL_MISSING",
              "参考图工具需要 Pillow，这台机器的 Python 还没装（%s）。"
              "装一下：<python.exe> -m pip install pillow" % type(exc).__name__)


def _as_path(value, key, must_exist=True):
    raw = str(value or "").strip()
    if not raw:
        _fail("BAD_REQUEST", "缺少参数 %s（图片路径）" % key)
    path = os.path.abspath(os.path.expanduser(raw))
    if must_exist and not os.path.isfile(path):
        _fail("FILE_NOT_FOUND", "%s 不存在：%s" % (key, path))
    parent = os.path.dirname(path)
    if not must_exist and parent and not os.path.isdir(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            _fail("OUT_DIR_FAILED", "无法创建输出目录 %s：%s" % (parent, exc))
    return path


def _num(value, default, name):
    if value in (None, ""):
        return float(default)
    try:
        return float(value)
    except (TypeError, ValueError):
        _fail("BAD_REQUEST", "%s 必须是数字，收到 %r" % (name, value))


def _int(value, default, name):
    return int(round(_num(value, default, name)))


def _pair(value, default, name):
    if value in (None, ""):
        return list(default)
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        _fail("BAD_REQUEST", "%s 必须是两个数字的数组，如 [x, y]" % name)
    return [_num(value[0], 0, name + "[0]"), _num(value[1], 0, name + "[1]")]


def _crop_box(value):
    if value in (None, ""):
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        _fail("BAD_REQUEST", "crop 必须是 [x0,y0,x1,y1] 四个像素坐标")
    x0, y0, x1, y1 = [int(round(_num(v, 0, "crop"))) for v in value]
    if x1 <= x0 or y1 <= y0:
        _fail("BAD_REQUEST", "crop 必须满足 x1>x0 且 y1>y0，收到 %r" % (list(value),))
    return [x0, y0, x1, y1]


def _flip_name(value):
    name = str(value or "none").strip().lower()
    if name in ("", "none", "no", "false", "0"):
        return ""
    if name in ("x", "horizontal", "mirror", "h"):
        return "x"
    if name in ("y", "vertical", "flip", "v"):
        return "y"
    if name in ("xy", "yx", "both"):
        return "xy"
    _fail("BAD_REQUEST", "flip 只能是 none/x/y/xy，收到 %r" % (value,))


def _load_rgb(path, crop=None, rotate_deg=0, flip="none"):
    """裁切（原图像素坐标）→ 逆时针旋转（90 的倍数）→ 翻转，返回 RGB 图和裁切框。"""
    Image, _, _, _, ImageOps = _pil()
    try:
        im = Image.open(path)
        im.load()
        im = im.convert("RGB")
    except Exception as exc:  # noqa: BLE001
        _fail("IMAGE_READ_FAILED", "图片打不开：%s（%s）" % (path, exc))
    source_size = list(im.size)
    x0 = y0 = 0
    if crop:
        cx0, cy0, cx1, cy1 = crop
        if cx0 < 0 or cy0 < 0 or cx1 > im.width or cy1 > im.height:
            _fail("BAD_REQUEST",
                  "crop %r 超出原图尺寸 %dx%d" % (crop, im.width, im.height))
        im = im.crop((cx0, cy0, cx1, cy1))
        x0, y0 = cx0, cy0
    try:
        angle = int(round(float(rotate_deg or 0))) % 360
    except (TypeError, ValueError):
        _fail("BAD_REQUEST", "rotate_deg 必须是数字")
    if angle % 90 != 0:
        _fail("BAD_REQUEST", "rotate_deg 只支持 90 的倍数（当前 %r）" % (rotate_deg,))
    if angle:
        im = im.rotate(angle, expand=True)
    f = _flip_name(flip)
    if f == "x":
        im = ImageOps.mirror(im)
    elif f == "y":
        im = ImageOps.flip(im)
    elif f == "xy":
        im = ImageOps.flip(ImageOps.mirror(im))
    return im, source_size, [x0, y0]


def _fit_down(im, max_side):
    Image, _, _, _, _ = _pil()
    if not max_side or max_side <= 0:
        return im
    longest = max(im.size)
    if longest <= max_side:
        return im
    ratio = float(max_side) / float(longest)
    new_size = (max(1, int(round(im.width * ratio))),
                max(1, int(round(im.height * ratio))))
    return im.resize(new_size, Image.Resampling.LANCZOS)


def _bg_foreground(im, tol=14, bg_color=None):
    """与背景色差异 > tol 的像素当轮廓；背景默认取四角+四边中点的逐通道中位数。"""
    Image, ImageChops, _, _, _ = _pil()
    if bg_color:
        bg = tuple(int(round(_num(v, 0, "bg_color"))) for v in bg_color[:3])
    else:
        w, h = im.size
        pts = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1),
               (w // 2, 0), (w // 2, h - 1), (0, h // 2), (w - 1, h // 2)]
        vals = [im.getpixel(p) for p in pts]
        bg = tuple(sorted(v[c] for v in vals)[len(vals) // 2] for c in range(3))
    diff = ImageChops.difference(im, Image.new("RGB", im.size, bg))
    r, g, b = diff.split()
    md = ImageChops.lighter(ImageChops.lighter(r, g), b)
    return md.point(lambda v: 255 if v > tol else 0)


def _threshold_mask(im, threshold, polarity):
    Image, _, _, _, _ = _pil()
    gray = im.convert("L")
    thr = max(0, min(255, int(round(threshold))))
    if str(polarity or "bright").strip().lower() in ("dark", "low", "black"):
        return gray.point(lambda v: 255 if v <= thr else 0)
    if str(polarity or "bright").strip().lower() not in ("bright", "light", "high", "white"):
        _fail("BAD_REQUEST", "polarity 只能是 bright 或 dark，收到 %r" % (polarity,))
    return gray.point(lambda v: 255 if v >= thr else 0)


def _build_mask(im, mode="threshold", threshold=180, polarity="bright",
                bg_tol=14, bg_color=None):
    m = str(mode or "threshold").strip().lower()
    if m in ("bg", "background", "bg_flood"):
        return _bg_foreground(im, _num(bg_tol, 14, "bg_tol"), bg_color)
    if m in ("threshold", "thr", "lum"):
        return _threshold_mask(im, _num(threshold, 180, "threshold"), polarity)
    _fail("BAD_REQUEST", "mode 只能是 threshold 或 bg，收到 %r" % (mode,))


def _components(mask, min_area=1, connectivity=4):
    """4/8 连通域标记。返回 [{area,bbox:[x0,y0,x1,y1],pixels:[idx...]}]（含于 bbox，x1/y1 开区间）。"""
    w, h = mask.size
    data = mask.tobytes()
    total = w * h
    seen = bytearray(total)
    comps = []
    conn8 = int(connectivity) == 8
    for start in range(total):
        if not data[start] or seen[start]:
            continue
        seen[start] = 1
        stack = [start]
        pixels = []
        minx, miny, maxx, maxy = w, h, -1, -1
        while stack:
            j = stack.pop()
            pixels.append(j)
            x = j % w
            y = j // w
            if x < minx:
                minx = x
            if x > maxx:
                maxx = x
            if y < miny:
                miny = y
            if y > maxy:
                maxy = y
            if x > 0:
                k = j - 1
                if data[k] and not seen[k]:
                    seen[k] = 1
                    stack.append(k)
            if x + 1 < w:
                k = j + 1
                if data[k] and not seen[k]:
                    seen[k] = 1
                    stack.append(k)
            if y > 0:
                k = j - w
                if data[k] and not seen[k]:
                    seen[k] = 1
                    stack.append(k)
            if y + 1 < h:
                k = j + w
                if data[k] and not seen[k]:
                    seen[k] = 1
                    stack.append(k)
            if conn8:
                if x > 0 and y > 0:
                    k = j - w - 1
                    if data[k] and not seen[k]:
                        seen[k] = 1
                        stack.append(k)
                if x + 1 < w and y > 0:
                    k = j - w + 1
                    if data[k] and not seen[k]:
                        seen[k] = 1
                        stack.append(k)
                if x > 0 and y + 1 < h:
                    k = j + w - 1
                    if data[k] and not seen[k]:
                        seen[k] = 1
                        stack.append(k)
                if x + 1 < w and y + 1 < h:
                    k = j + w + 1
                    if data[k] and not seen[k]:
                        seen[k] = 1
                        stack.append(k)
        if len(pixels) >= min_area:
            comps.append({
                "area": len(pixels),
                "bbox": [minx, miny, maxx + 1, maxy + 1],
                "pixels": pixels,
            })
    comps.sort(key=lambda c: (-c["area"], c["bbox"][1], c["bbox"][0]))
    return comps


def _select_components(mask, keep="largest", seed_px=None, min_area=32, connectivity=4,
                       seed_label=None):
    w, h = mask.size
    comps = _components(mask, min_area, connectivity)
    if not comps:
        _fail("NO_FOREGROUND", "没有找到面积 ≥ %d 的前景连通域；检查阈值/极性/背景容忍度"
              % int(min_area))
    keep = str(keep or "largest").strip().lower()
    if keep in ("all", "*"):
        return comps
    if keep in ("seed", "point"):
        if seed_px is None:
            _fail("BAD_REQUEST", "component=seed 时必须给 seed_px:[x,y]")
        sx = int(round(_num(seed_px[0], 0, "seed_px[0]")))
        sy = int(round(_num(seed_px[1], 0, "seed_px[1]")))
        if sx < 0 or sy < 0 or sx >= w or sy >= h:
            _fail("BAD_REQUEST", "seed_px %r 超出工作图尺寸 %dx%d" % (seed_px, w, h))
        idx = sy * w + sx
        for comp in comps:
            if idx in comp["pixels"]:
                return [comp]
        label = list(seed_label) if seed_label is not None else [sx, sy]
        _fail("SEED_NOT_FOREGROUND",
              "seed_px %r 不在任何前景连通域里（工作图坐标 [%d,%d]；检查阈值/缩放）"
              % (label, sx, sy))
    return [comps[0]]


def _comp_mask(comp, size):
    Image, _, _, _, _ = _pil()
    buf = bytearray(size[0] * size[1])
    for idx in comp["pixels"]:
        buf[idx] = 255
    return Image.frombytes("L", size, bytes(buf))


def _moore_boundary(mask):
    """Moore 邻域边界追踪，返回像素坐标 [(x,y),...]（闭合，不含重复起点）。"""
    w, h = mask.size
    bbox = mask.getbbox()
    if not bbox:
        _fail("NO_FOREGROUND", "掩膜为空，无法描边")
    x0, y0, x1, y1 = bbox
    data = mask.tobytes()
    start = None
    for yy in range(y0, y1):
        row = data[yy * w + x0: yy * w + x1]
        pos = row.find(255)
        if pos >= 0:
            start = (x0 + pos, yy)
            break
    if start is None:
        _fail("NO_FOREGROUND", "掩膜为空，无法描边")
    dirs = [(0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1)]
    cur = start
    back = (start[0] - 1, start[1])
    boundary = [cur]
    steps = 0
    limit = 4 * w * h + 16
    while True:
        br = back[0] - cur[0]
        bc = back[1] - cur[1]
        try:
            idx = dirs.index((br, bc))
        except ValueError:
            idx = 6  # 默认从西侧回看
        found = None
        for k in range(1, 9):
            dx, dy = dirs[(idx + k) % 8]
            nx, ny = cur[0] + dx, cur[1] + dy
            if 0 <= nx < w and 0 <= ny < h and data[ny * w + nx]:
                prev = dirs[(idx + k - 1) % 8]
                back = (cur[0] + prev[0], cur[1] + prev[1])
                found = (nx, ny)
                break
        if found is None:
            break
        cur = found
        steps += 1
        if cur == start:
            break
        boundary.append(cur)
        if steps > limit:
            _fail("TRACE_TOO_LONG", "边界追踪超过 %d 步仍未闭合" % limit)
    if len(boundary) < 3:
        _fail("DEGENERATE_CONTOUR", "边界点数 %d < 3，无法成面" % len(boundary))
    return boundary


def _smooth_circular(pts, window=7, passes=3):
    if window < 3 or passes <= 0:
        return pts
    if window % 2 == 0:
        window += 1
    half = window // 2
    current = list(pts)
    for _ in range(passes):
        n = len(current)
        out = []
        for i in range(n):
            sx = 0.0
            sy = 0.0
            for k in range(-half, half + 1):
                p = current[(i + k) % n]
                sx += p[0]
                sy += p[1]
            out.append([sx / window, sy / window])
        current = out
    return current


def _present(value):
    return value is not None and value != ""


def _flag(value, default=False):
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off")
    return bool(value)


def _parse_scale_details(args):
    """解析 scale / span 标定，返回 {mm_per_px, mode, anchor_mm, note}。

    scale 可为数字 / {mm_per_px} / {p1_px,p2_px,length_mm}；span 是两点标定别名，
    也接受 [x1,y1,x2,y2,length_mm] 五元数组。scale 与 span 互斥。
    """
    has_span = _present(args.get("span"))
    has_scale = _present(args.get("scale")) or _present(args.get("scale_mm_per_px"))
    if has_span and has_scale:
        _fail("BAD_REQUEST", "scale 与 span 只能提供一个")
    raw = args.get("span") if has_span else args.get("scale")
    if not _present(raw):
        raw = args.get("scale_mm_per_px")
    if not _present(raw):
        return {"mm_per_px": 1.0, "mode": "none", "anchor_mm": None,
                "note": "未提供 scale/span/quad，默认 1 mm/px"}

    def span_result(p1, p2, length, label):
        vals = [p1[0], p1[1], p2[0], p2[1], length]
        if not all(math.isfinite(float(v)) for v in vals):
            _fail("BAD_REQUEST", "%s 标定数值必须有限" % label)
        dist = math.hypot(float(p1[0]) - float(p2[0]), float(p1[1]) - float(p2[1]))
        if dist <= 1e-9 or length <= 0:
            _fail("BAD_REQUEST", "%s 标定失败：两点重合或 length_mm<=0" % label)
        return {"mm_per_px": float(length) / dist, "mode": "span",
                "anchor_mm": float(length), "note": "同平面两点实际间距"}

    if isinstance(raw, (list, tuple)):
        if len(raw) != 5:
            _fail("BAD_REQUEST", "span 五元数组应为 [x1,y1,x2,y2,length_mm]，收到 %r" % (raw,))
        vals = [_num(v, 0, "span") for v in raw]
        return span_result((vals[0], vals[1]), (vals[2], vals[3]), vals[4], "span")
    if isinstance(raw, dict):
        if raw.get("mm_per_px") not in (None, ""):
            val = _num(raw.get("mm_per_px"), 1.0, "scale.mm_per_px")
            if not math.isfinite(val) or val <= 0:
                _fail("BAD_REQUEST", "scale.mm_per_px 必须 > 0 且有限")
            return {"mm_per_px": val, "mode": "scale", "anchor_mm": None,
                    "note": "显式 mm/px 比例"}
        if all(k in raw for k in ("p1_px", "p2_px", "length_mm")):
            p1 = _pair(raw.get("p1_px"), [0, 0], "scale.p1_px")
            p2 = _pair(raw.get("p2_px"), [0, 0], "scale.p2_px")
            length = _num(raw.get("length_mm"), 0, "scale.length_mm")
            return span_result(p1, p2, length, "scale")
    if isinstance(raw, (int, float, str)):
        val = _num(raw, 1.0, "scale")
        if not math.isfinite(val) or val <= 0:
            _fail("BAD_REQUEST", "scale 必须 > 0 且有限")
        return {"mm_per_px": val, "mode": "scale", "anchor_mm": None,
                "note": "显式 mm/px 比例"}
    _fail("BAD_REQUEST", "scale 只能是数字、{mm_per_px}、{p1_px,p2_px,length_mm}；span 可为同结构或五元数组")


def _parse_scale(args):
    """兼容旧调用：只返回 mm_per_px。"""
    return _parse_scale_details(args)["mm_per_px"]


def _parse_quad(value, source_size):
    """校验 quad=[x1,y1,x2,y2,x3,y3,x4,y4]（左上/右上/右下/左下）并返回四点。"""
    if not isinstance(value, (list, tuple)) or len(value) != 8:
        _fail("BAD_REQUEST", "quad 必须是 [x1,y1,x2,y2,x3,y3,x4,y4] 八元数组")
    vals = []
    for i, v in enumerate(value):
        num = _num(v, 0, "quad[%d]" % i)
        if not math.isfinite(num):
            _fail("BAD_REQUEST", "quad[%d] 必须是有限数字" % i)
        vals.append(num)
    pts = [(vals[0], vals[1]), (vals[2], vals[3]),
           (vals[4], vals[5]), (vals[6], vals[7])]
    w, h = source_size
    for i, (x, y) in enumerate(pts):
        if not (0 <= x < w and 0 <= y < h):
            _fail("BAD_REQUEST", "quad 第 %d 个角点 (%.3f,%.3f) 超出原图范围 %dx%d"
                  % (i + 1, x, y, w, h))
    crosses = []
    for i in range(4):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % 4]
        cx, cy = pts[(i + 2) % 4]
        crosses.append((bx - ax) * (cy - by) - (by - ay) * (cx - bx))
    if any(c <= 1e-6 for c in crosses):
        _fail("BAD_REQUEST", "quad 四角须按左上、右上、右下、左下顺序围成凸四边形")
    area = 0.5 * abs(sum(pts[i][0] * pts[(i + 1) % 4][1]
                         - pts[(i + 1) % 4][0] * pts[i][1] for i in range(4)))
    if area <= 400.0:
        _fail("BAD_REQUEST", "quad 四角围成面积过小（%.1f px²，需 >400）" % area)
    return pts


def _parse_face_size(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        _fail("BAD_REQUEST", "face_size_mm 必须是 [宽,高] 两个数字（mm）")
    w = _num(value[0], 0, "face_size_mm[0]")
    h = _num(value[1], 0, "face_size_mm[1]")
    if not (math.isfinite(w) and math.isfinite(h)) or w <= 0 or h <= 0:
        _fail("BAD_REQUEST", "face_size_mm 宽高必须为正且有限")
    if max(w, h) / min(w, h) >= 60.0:
        _fail("BAD_REQUEST", "face_size_mm 宽高比过大（需 <60）")
    return w, h


def _solve_linear(a, b):
    n = len(b)
    m = [list(a[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        if pivot != col:
            m[col], m[pivot] = m[pivot], m[col]
        pv = m[col][col]
        for j in range(col, n + 1):
            m[col][j] /= pv
        for r in range(n):
            if r == col:
                continue
            fac = m[r][col]
            if abs(fac) <= 1e-15:
                continue
            for j in range(col, n + 1):
                m[r][j] -= fac * m[col][j]
    return [m[i][n] for i in range(n)]


def _perspective_coeffs(dst_pts, src_pts):
    """求 Pillow PERSPECTIVE 系数：输出/校正坐标 → 输入原图坐标。"""
    a, b = [], []
    for (u, v), (x, y) in zip(dst_pts, src_pts):
        a.append([u, v, 1.0, 0.0, 0.0, 0.0, -u * x, -v * x])
        b.append(x)
        a.append([0.0, 0.0, 0.0, u, v, 1.0, -u * y, -v * y])
        b.append(y)
    sol = _solve_linear(a, b)
    if sol is None or not all(math.isfinite(v) for v in sol):
        _fail("BAD_REQUEST", "quad 四点无法求出有效透视变换")
    return tuple(sol)


def _border_bg_color(im):
    w, h = im.size
    pts = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1),
           (w // 2, 0), (w // 2, h - 1), (0, h // 2), (w - 1, h // 2)]
    vals = [im.getpixel(p) for p in pts]
    return tuple(sorted(v[c] for v in vals)[len(vals) // 2] for c in range(3))


def _rectify_image(im, quad_pts, face_w, face_h):
    """quad + face_size_mm → 正视图；返回 (校正图, rectified_size_px, mm_per_px)。"""
    Image, _, _, _, _ = _pil()
    mm_per_px = max(face_w, face_h) / 1800.0
    face_w_px = face_w / mm_per_px
    face_h_px = face_h / mm_per_px
    margin = 100.0
    dst_pts = [(margin, margin), (margin + face_w_px, margin),
               (margin + face_w_px, margin + face_h_px),
               (margin, margin + face_h_px)]
    coeffs = _perspective_coeffs(dst_pts, quad_pts)
    canvas_w = int(201 + round(face_w_px))
    canvas_h = int(201 + round(face_h_px))
    bg = _border_bg_color(im)
    try:
        out = im.transform((canvas_w, canvas_h), Image.Transform.PERSPECTIVE, coeffs,
                           resample=Image.Resampling.BICUBIC, fillcolor=bg)
    except TypeError:
        out = im.transform((canvas_w, canvas_h), Image.Transform.PERSPECTIVE, coeffs,
                           resample=Image.Resampling.BICUBIC)
    return out, [canvas_w, canvas_h], mm_per_px


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _pattern_match_error(points, expected, tol):
    """实际孔位与预期孔位的唯一匹配；匹配失败返回 None，否则返回最大偏差 mm。"""
    n = len(points)
    if n != len(expected) or n == 0:
        return None
    match = [-1] * n

    def augment(i, seen):
        px, py = points[i]
        for j, (ex, ey) in enumerate(expected):
            if j in seen:
                continue
            if math.hypot(px - ex, py - ey) <= tol + 1e-9:
                seen.add(j)
                if match[j] == -1 or augment(match[j], seen):
                    match[j] = i
                    return True
        return False

    for i in range(n):
        if not augment(i, set()):
            return None
    worst = 0.0
    for j, i in enumerate(match):
        ex, ey = expected[j]
        px, py = points[i]
        worst = max(worst, math.hypot(px - ex, py - ey))
    return worst


def _grid_pattern(points, tol):
    """4 个同径孔 → 2×2 四角矩形孔组（支持轴对齐或旋转矩形）。"""
    if len(points) != 4:
        return None
    cx = sum(p[0] for p in points) / 4.0
    cy = sum(p[1] for p in points) / 4.0
    xs = sorted(p[0] for p in points)
    ys = sorted(p[1] for p in points)
    xl = (xs[0] + xs[1]) / 2.0
    xr = (xs[2] + xs[3]) / 2.0
    yb = (ys[0] + ys[1]) / 2.0
    yt = (ys[2] + ys[3]) / 2.0
    dx = xr - xl
    dy = yt - yb
    if dx > tol and dy > tol:
        expected = [(xl, yb), (xr, yb), (xr, yt), (xl, yt)]
        err = _pattern_match_error(points, expected, tol)
        if err is not None:
            return {"nx": 2, "ny": 2, "dx": dx, "dy": dy,
                    "angle": 0.0, "max_error_mm": err}

    # 旋转矩形：按极角排序后检查平行四边形 + 直角，再与中心矩形预期点匹配。
    order = sorted(points, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))
    p0, p1, p2, p3 = order
    e1 = (p1[0] - p0[0], p1[1] - p0[1])
    e2 = (p3[0] - p0[0], p3[1] - p0[1])
    l1 = math.hypot(*e1)
    l2 = math.hypot(*e2)
    if l1 <= 2.0 * tol or l2 <= 2.0 * tol:
        return None
    dot = e1[0] * e2[0] + e1[1] * e2[1]
    if abs(dot) / min(l1, l2) > tol:
        return None
    exp = [(cx - e1[0] / 2.0 - e2[0] / 2.0, cy - e1[1] / 2.0 - e2[1] / 2.0),
           (cx + e1[0] / 2.0 - e2[0] / 2.0, cy + e1[1] / 2.0 - e2[1] / 2.0),
           (cx + e1[0] / 2.0 + e2[0] / 2.0, cy + e1[1] / 2.0 + e2[1] / 2.0),
           (cx - e1[0] / 2.0 + e2[0] / 2.0, cy - e1[1] / 2.0 + e2[1] / 2.0)]
    err = _pattern_match_error(points, exp, tol)
    if err is None:
        return None
    dx, dy = l1, l2
    angle = math.degrees(math.atan2(e1[1], e1[0]))
    while angle > 45.0:
        angle -= 90.0
        dx, dy = dy, dx
    while angle <= -45.0:
        angle += 90.0
        dx, dy = dy, dx
    if abs(angle) < 1e-9:
        angle = 0.0
    return {"nx": 2, "ny": 2, "dx": dx, "dy": dy,
            "angle": angle, "max_error_mm": err}


def _polar_pattern(points, tol):
    """同径孔 → 圆周均布孔组；返回 count/radius/start（度，归一化到首个扇区）。"""
    n = len(points)
    if n < 3:
        return None
    cx = sum(p[0] for p in points) / n
    cy = sum(p[1] for p in points) / n
    rel = [(p[0] - cx, p[1] - cy) for p in points]
    radii = [math.hypot(x, y) for x, y in rel]
    mean_r = sum(radii) / n
    if mean_r <= tol:
        return None
    angles = [math.atan2(y, x) for x, y in rel]
    s = sum(math.sin(n * a) for a in angles)
    c = sum(math.cos(n * a) for a in angles)
    if abs(s) < 1e-12 and abs(c) < 1e-12:
        return None
    phi = math.atan2(s, c) / n
    step = 2.0 * math.pi / n
    expected = [(cx + mean_r * math.cos(phi + k * step),
                 cy + mean_r * math.sin(phi + k * step)) for k in range(n)]
    err = _pattern_match_error(points, expected, tol)
    if err is None:
        return None
    period = 360.0 / n
    start = math.degrees(phi) % period
    if start > period - 1e-6 or abs(start) < 1e-6:
        start = 0.0
    return {"count": n, "radius": mean_r, "start": start,
            "max_error_mm": err, "center_mm": [cx, cy]}


def _detect_hole_patterns(features, round_dp, px_mm, pattern_tol_mm=None):
    """T7：对同父轮廓、同径的 circle 孔做 opt-in 孔组推断；绝不删除或吸收原孔。"""
    by_parent = {}
    for f in features:
        if f.get("role") != "hole" or f.get("type") != "circle":
            continue
        if f.get("d") is None or f.get("x") is None or f.get("y") is None:
            continue
        by_parent.setdefault(f.get("parent_id"), []).append(f)
    outer_by_id = {f.get("id"): f for f in features if f.get("role") == "outer"}

    patterns = []
    for parent_id, holes in by_parent.items():
        hs = sorted(holes, key=lambda h: (h["d"], h["id"]))
        clusters = []
        cur = []
        for h in hs:
            if cur:
                mean_d = sum(x["d"] for x in cur) / len(cur)
                d_tol = max(4.0 * px_mm, 0.03 * mean_d)
                if abs(h["d"] - mean_d) > d_tol:
                    clusters.append(cur)
                    cur = []
            cur.append(h)
        if cur:
            clusters.append(cur)

        for cl in clusters:
            if len(cl) < 3:
                continue
            mean_d = sum(x["d"] for x in cl) / len(cl)
            tol = (pattern_tol_mm if pattern_tol_mm is not None
                   else max(2.5 * px_mm, 0.2))
            ring = cl
            outer = outer_by_id.get(parent_id)
            if (len(cl) >= 4 and outer is not None
                    and outer.get("x") is not None and outer.get("y") is not None):
                ocx, ocy = float(outer["x"]), float(outer["y"])
                kept = [x for x in cl
                        if math.hypot(float(x["x"]) - ocx, float(x["y"]) - ocy) > tol]
                if len(kept) >= 3 and len(kept) < len(cl):
                    ring = kept
            if len(ring) < 3:
                continue
            pts = [(float(x["x"]), float(x["y"])) for x in ring]
            grid = _grid_pattern(pts, tol) if len(ring) == 4 else None
            if grid is not None:
                rec = {"kind": "grid"}
                rec.update(grid)
            else:
                polar = _polar_pattern(pts, tol)
                if polar is None:
                    continue
                rec = {"kind": "polar"}
                rec.update(polar)
            rec["d"] = sum(x["d"] for x in ring) / len(ring)
            rec["hole_ids"] = sorted(x["id"] for x in ring)
            if rec.get("kind") == "polar":
                rec["start_deg"] = rec.get("start")
            for key in ("dx", "dy", "d", "radius", "start", "start_deg", "max_error_mm"):
                if rec.get(key) is not None:
                    rec[key] = round(float(rec[key]), 3)
            if "angle" in rec and rec["angle"] is not None:
                rec["angle"] = round(float(rec["angle"]), round_dp)
            if "center_mm" in rec:
                rec["center_mm"] = [round(float(v), round_dp) for v in rec["center_mm"]]
            patterns.append(rec)
    return patterns


def _rdp_polyline(points, eps):
    """开放折线 Ramer-Douglas-Peucker 抽稀（mm）。"""
    n = len(points)
    if n <= 2:
        return list(points)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        ax, ay = points[a]
        bx, by = points[b]
        vx, vy = bx - ax, by - ay
        den = vx * vx + vy * vy
        best = -1.0
        idx = -1
        for i in range(a + 1, b):
            px, py = points[i]
            if den <= 1e-18:
                d = math.hypot(px - ax, py - ay)
            else:
                t = ((px - ax) * vx + (py - ay) * vy) / den
                if t < 0.0:
                    t = 0.0
                elif t > 1.0:
                    t = 1.0
                d = math.hypot(px - (ax + t * vx), py - (ay + t * vy))
            if d > best:
                best = d
                idx = i
        if best > eps and idx > a:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    return [p for p, k in zip(points, keep) if k]


def _build_turn_section(mask, comp, min_area, connectivity, px_mm, bore_mm, round_dp):
    """T8：由单个水平对称实心侧影逐列求外半径，生成回转截面 section_mm。"""
    w_img, _ = mask.size
    x0, y0, x1, y1 = comp["bbox"]
    w = x1 - x0
    h = y1 - y0
    if w <= 0 or h <= 0:
        _fail("BAD_REQUEST", "回转侧影包围盒为空")
    holes = _find_holes(mask, comp, min_area, connectivity)
    if holes:
        _fail("BAD_REQUEST",
              "mode=turn 只接受单个实心侧影：检测到 %d 个内孔/空洞；请改用平面模式或手工处理"
              % len(holes))

    counts = [0] * w
    mins = [h] * w
    maxs = [-1] * w
    for idx in comp["pixels"]:
        gx = idx % w_img
        gy = idx // w_img
        ix = gx - x0
        iy = gy - y0
        counts[ix] += 1
        if iy < mins[ix]:
            mins[ix] = iy
        if iy > maxs[ix]:
            maxs[ix] = iy

    top = []
    bottom = []
    for i in range(w):
        if counts[i] <= 0:
            _fail("BAD_REQUEST", "回转侧影第 %d 列没有前景（断裂/空列），无法逐列求外半径" % (x0 + i))
        ti = mins[i]
        bi = h - 1 - maxs[i]
        if counts[i] != h - ti - bi:
            _fail("BAD_REQUEST",
                  "回转侧影第 %d 列存在遮挡/凹入或竖向不连续，无法逐列求外半径" % (x0 + i))
        top.append(ti)
        bottom.append(bi)

    syms = [abs(top[i] - bottom[i]) for i in range(w)]
    max_sym = max(syms)
    mean_sym = sum(syms) / len(syms)
    limit_max = max(3.0, h * 0.02)
    limit_mean = max(1.0, h * 0.005)
    if max_sym > limit_max + 1e-9 or mean_sym > limit_mean + 1e-9:
        _fail("BAD_REQUEST",
              "上下轮廓不关于水平轴对称（max=%.2fpx mean=%.2fpx，阈值 max<=%.2f mean<=%.2f）；请确认视图和轴线，或改用平面模式"
              % (max_sym, mean_sym, limit_max, limit_mean))

    radius_px = [(h - top[i] - bottom[i]) / 2.0 for i in range(w)]
    samples = []
    for i, r in enumerate(radius_px):
        if i == 0 or abs(r - radius_px[i - 1]) > 1e-9:
            samples.append((i - w / 2.0, r))
        if i + 1 == w or abs(r - radius_px[i + 1]) > 1e-9:
            samples.append((i + 1 - w / 2.0, r))
    pts_mm = [(u * px_mm, r * px_mm) for u, r in samples]
    pts_mm = _rdp_polyline(pts_mm, max(0.02, 0.5 * px_mm))
    min_r_mm = min(radius_px) * px_mm
    max_r_mm = max(radius_px) * px_mm
    if bore_mm is not None:
        if not math.isfinite(bore_mm) or bore_mm < 0:
            _fail("BAD_REQUEST", "bore_mm 必须是 >= 0 的有限数字")
        if bore_mm >= 2.0 * min_r_mm:
            _fail("BAD_REQUEST", "bore_mm=%.3f 必须小于最小外径 %.3f" % (bore_mm, 2.0 * min_r_mm))

    pts = [[round(float(u), round_dp), round(float(v), round_dp)] for u, v in pts_mm]
    if bore_mm is not None:
        half_bore = round(bore_mm / 2.0, round_dp)
        pts = [[pts[0][0], half_bore]] + pts + [[pts[-1][0], half_bore]]
    if len(pts) < 2 or len(pts) > 200:
        _fail("BAD_REQUEST", "回转截面点数 %d 不合理（需 2~200），请先简化侧影或检查遮挡" % len(pts))

    length_mm = w * px_mm
    turning = {
        "axis": "x",
        "symmetry_max_px": round(float(max_sym), 3),
        "symmetry_mean_px": round(float(mean_sym), 3),
        "bore_mm": None if bore_mm is None else round(float(bore_mm), round_dp),
        "length_mm": round(float(length_mm), round_dp),
        "max_radius_mm": round(float(max_r_mm), round_dp),
        "min_radius_mm": round(float(min_r_mm), round_dp),
        "columns": int(w),
        "axis_center_px": [round(x0 + w / 2.0, 2), round(y0 + h / 2.0, 2)],
    }
    return pts, turning


def _ledger_row(item_id, measure, value, unit, classification, source,
                evidence="", note="", feature_id=None, feature_type=None,
                role=None, details=None):
    row = {
        "id": item_id,
        "measure": measure,
        "value": value,
        "unit": unit,
        "classification": classification,
        "source": source,
        "evidence": evidence,
        "note": note,
    }
    if feature_id is not None:
        row["feature_id"] = feature_id
    if feature_type is not None:
        row["feature_type"] = feature_type
    if role is not None:
        row["role"] = role
    if details is not None:
        row["details"] = details
    return row


def _feature_ledger_rows(features):
    """把逐特征拟合量转成 inferred 账本行（不是图纸真值，依赖标定）。"""
    rows = []
    for feat in features or []:
        if not isinstance(feat, dict):
            continue
        fid = feat.get("id")
        ftype = str(feat.get("type") or "unknown")
        role = feat.get("role")
        fit = feat.get("fit") or {}
        evidence = "像素拟合 rms=%spx max=%spx" % (
            fit.get("rms_px", "?"), fit.get("max_px", "?"))
        note = "由参考图轮廓拟合得出；绝对尺寸依赖 Scale 标定，需结合尺寸表/原图复核"

        def add(measure, value, unit="mm"):
            try:
                num = float(value)
            except (TypeError, ValueError):
                return
            if not math.isfinite(num):
                return
            rows.append(_ledger_row(
                "feature:%s:%s" % (fid, measure), measure, round(num, 6), unit,
                "inferred", "pixel_fit", evidence=evidence, note=note,
                feature_id=fid, feature_type=ftype, role=role))

        if ftype == "circle":
            add("diameter", feat.get("d"))
        elif ftype == "slot":
            add("length", feat.get("length"))
            add("width", feat.get("width"))
            add("end_radius", feat.get("r"))
        elif ftype == "rect":
            add("width", feat.get("w"))
            add("height", feat.get("h"))
            if feat.get("r") not in (None, 0, 0.0):
                add("corner_radius", feat.get("r"))
        elif ftype == "poly":
            add("bbox_width", feat.get("w"))
            add("bbox_height", feat.get("h"))
        elif ftype == "revolve_section":
            add("length", feat.get("length", feat.get("w")))
            if feat.get("width") is not None:
                add("max_diameter", feat.get("width"))
            elif feat.get("h") is not None:
                add("max_diameter", 2.0 * feat["h"])
    return rows


def _build_dimension_ledger(params, features, patterns, unknowns):
    """T14：尺寸账本（exact / inferred / designer-choice / unsupported）+ marker-only 清单。"""
    rows = []
    for name, param in (params or {}).items():
        if not isinstance(param, dict):
            continue
        given = str(param.get("source") or "") == "given"
        rows.append(_ledger_row(
            "param:%s" % name, str(name), param.get("value"), param.get("unit"),
            "exact" if given else "inferred",
            "given" if given else "assumed",
            evidence=str(param.get("note") or ""),
            note=("图纸/调用方显式给定" if given else
                  "未标定按假定比例推算；须实测或补充标定后才能当精确尺寸")))
    rows.extend(_feature_ledger_rows(features))
    for index, pat in enumerate(patterns or []):
        kind = str((pat or {}).get("kind") if isinstance(pat, dict) else "pattern")
        rows.append(_ledger_row(
            "pattern:%d" % index, "%s_hole_pattern" % kind, None, "mm",
            "designer-choice", "patterns_opt_in",
            evidence="patterns=true 推断出 %s 孔组（opt-in，非唯一解）" % kind,
            note="孔组布局是可选推断；采用即视为设计选择，须结合原图复核",
            details=pat))
    for index, text in enumerate(unknowns or [], start=1):
        rows.append(_ledger_row(
            "unsupported:%d" % index, "unresolved_%d" % index, None, None,
            "unsupported", "not_recognized",
            evidence=str(text),
            note="参考图不能确定；须尺寸表/图纸/实测或人工决策，不得猜值"))
    summary = {"exact": 0, "inferred": 0, "designer-choice": 0, "unsupported": 0}
    for row in rows:
        summary[row["classification"]] = summary.get(row["classification"], 0) + 1
    markers = []
    for row in rows:
        if row["classification"] != "unsupported":
            continue
        markers.append({
            "id": "marker:%s" % row["id"],
            "item": row["evidence"] or row["measure"],
            "classification": row["classification"],
            "status": "marker_only",
            "executed": False,
            "note": "仅登记，未执行；不得在特征树/验收报告里写成已完成",
        })
    return rows, summary, markers


def _build_ref_plan(image_path, source_size, crop, calibration, scale_info,
                    mm_per_px, features, args, smooth, smooth_passes,
                    max_points, tolerance_px, patterns=None, turn=None):
    """组装 T6 识图计划中间层（数值 + 来源标签，不执行公式）。"""
    cal_mode = calibration["mode"]
    given = cal_mode != "none"
    params = {
        "Scale": {
            "value": float(mm_per_px),
            "unit": "mm/px",
            "source": "given" if given else "assumed",
            "note": (scale_info.get("note") if given else
                     "未提供 scale/span/quad，按 1 mm/px 假定（估算值）"),
        }
    }
    if scale_info.get("anchor_mm") is not None:
        params["Ref"] = {
            "value": float(scale_info["anchor_mm"]),
            "unit": "mm",
            "source": "given",
            "note": "校正矩形宽度" if cal_mode == "quad" else "同平面两点实际间距",
        }
    turn_bore = None
    if turn is not None and turn.get("bore_mm") is not None:
        turn_bore = float(turn["bore_mm"])
        params["Bore"] = {
            "value": turn_bore,
            "unit": "mm",
            "source": "given",
            "note": "轴向通孔直径",
        }
    assumptions = []
    if patterns is not None:
        if patterns:
            assumptions.append("patterns=true：推断出 %d 组同径孔组（opt-in 推断，非唯一解，需结合原图复核）" % len(patterns))
        else:
            assumptions.append("patterns=true：未找到满足容差的同径孔组，全部保留为独立孔")
    if turn is not None:
        assumptions.append("回转侧影：水平轴回转对称，半径按逐列上下边界均值拟合，截面为折线近似")
        assumptions.append("逐列连续性校验通过；对称判定 symmetry_max_px=%s / symmetry_mean_px=%s" %
                           (turn.get("symmetry_max_px"), turn.get("symmetry_mean_px")))
        if turn_bore is not None:
            assumptions.append("bore_mm=%.3f 为显式给定轴向通孔，section 两端补至 bore/2" % turn_bore)
        else:
            assumptions.append("未提供 bore_mm，按实心回转体处理（侧影不可见轴向孔）")
    if not given:
        assumptions.append("未提供 scale/span/quad，按 1 mm/px 假定比例；绝对尺寸为估算值，需实测或补充标定")
    if turn is None:
        mode_name = str(args.get("mode", "threshold") or "threshold")
        if mode_name.strip().lower() in ("bg", "background", "bg_flood"):
            assumptions.append("分割：mode=%s, bg_tol=%s；背景色差影响边界位置" %
                               (args.get("mode", "threshold"), args.get("bg_tol", 14)))
        else:
            assumptions.append("分割：mode=%s, threshold=%s, polarity=%s；阈值与极性影响边界位置" %
                               (args.get("mode", "threshold"), args.get("threshold", 180),
                                args.get("polarity", "bright")))
        assumptions.append("轮廓处理：smooth=%d, smooth_passes=%d, max_points=%d, tolerance_px=%s" %
                           (smooth, smooth_passes, max_points, tolerance_px))
        if cal_mode == "quad":
            assumptions.append("quad 透视校正后 pixel_space=rectified，points_px 为校正画布像素")
        unknowns = [
            "厚度 Thickness 未在 ref_trace 中推断",
            "背面结构与隐藏边未显示",
            "孔深/槽深/台阶深度未推断",
            "材料与表面处理未指定",
        ]
    else:
        unknowns = [
            "侧面不可见的内部结构未推断",
            "未提供 bore_mm 时轴向孔按实心处理",
            "键槽/螺纹/局部凹槽等非回转特征未推断",
            "材料与表面处理未指定",
        ]
    dimension_ledger, ledger_summary, marker_only = _build_dimension_ledger(
        params, features, patterns, unknowns)
    plan = {
        "schema": "sw-forge.ref-plan.v1",
        "version": 1,
        "units": "mm",
        "mode": "dimensioned" if given else "reference",
        "source": {
            "image": image_path,
            "sha256": _sha256_file(image_path),
            "size_px": list(source_size),
            "crop_px": crop,
        },
        "calibration": calibration,
        "params": params,
        "assumptions": assumptions,
        "unknowns": unknowns,
        "features": features,
        "dimension_ledger": dimension_ledger,
        "dimension_ledger_summary": ledger_summary,
        "marker_only": marker_only,
    }
    if patterns is not None:
        plan["patterns"] = patterns
    if turn is not None:
        plan["turning"] = turn
    return plan


def _font(size, bold=False):
    Image, _, ImageDraw, ImageFont, _ = _pil()
    names = [r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
             r"C:\Windows\Fonts\simhei.ttf"]
    for name in names:
        if os.path.isfile(name):
            try:
                return ImageFont.truetype(name, size)
            except Exception:  # noqa: BLE001
                continue
    try:
        return ImageFont.load_default()
    except Exception:  # noqa: BLE001
        return None


def _work_to_model(lx, ly, scale_ratio, crop_origin, origin, offset,
                   mm_per_px, flip_y, mirror_x):
    """工作图像素坐标 → 模型 mm 坐标（与 ref_trace 旧逻辑一致）。"""
    gx = lx / scale_ratio + crop_origin[0]
    gy = ly / scale_ratio + crop_origin[1]
    mx = (gx - origin[0]) * mm_per_px + offset[0]
    my = ((origin[1] - gy) if flip_y else (gy - origin[1])) * mm_per_px + offset[1]
    if mirror_x:
        mx = -mx
    return mx, my


def _convex_hull(pts):
    """单调链凸包（点集去重，返回逆时针顶点）。"""
    uniq = sorted(set((round(float(p[0]), 9), round(float(p[1]), 9)) for p in pts))
    if len(uniq) <= 1:
        return uniq

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in uniq:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 1e-12:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(uniq):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 1e-12:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _min_area_rect(pts):
    """最小面积外接矩形；返回中心、长边 w/短边 h、长轴方向与角度（度）。"""
    hull = _convex_hull(pts)
    if len(hull) < 2:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return {"cx": (min(xs) + max(xs)) / 2.0, "cy": (min(ys) + max(ys)) / 2.0,
                "w": max(xs) - min(xs), "h": max(ys) - min(ys), "angle": 0.0,
                "ux": 1.0, "uy": 0.0, "vx": 0.0, "vy": 1.0}
    best = None
    n = len(hull)
    for i in range(n):
        ax, ay = hull[i]
        bx, by = hull[(i + 1) % n]
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        if length <= 1e-12:
            continue
        ux, uy = dx / length, dy / length
        vx, vy = -uy, ux
        minu = maxu = hull[0][0] * ux + hull[0][1] * uy
        minv = maxv = hull[0][0] * vx + hull[0][1] * vy
        for px, py in hull[1:]:
            pu = px * ux + py * uy
            pv = px * vx + py * vy
            if pu < minu:
                minu = pu
            elif pu > maxu:
                maxu = pu
            if pv < minv:
                minv = pv
            elif pv > maxv:
                maxv = pv
        area = (maxu - minu) * (maxv - minv)
        if best is None or area < best["area"] - 1e-12:
            best = {"area": area, "minu": minu, "maxu": maxu,
                    "minv": minv, "maxv": maxv, "ux": ux, "uy": uy,
                    "vx": vx, "vy": vy}
    if best is None:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return {"cx": (min(xs) + max(xs)) / 2.0, "cy": (min(ys) + max(ys)) / 2.0,
                "w": max(xs) - min(xs), "h": max(ys) - min(ys), "angle": 0.0,
                "ux": 1.0, "uy": 0.0, "vx": 0.0, "vy": 1.0}
    w = best["maxu"] - best["minu"]
    h = best["maxv"] - best["minv"]
    cu = (best["maxu"] + best["minu"]) / 2.0
    cv = (best["maxv"] + best["minv"]) / 2.0
    ux, uy = best["ux"], best["uy"]
    vx, vy = best["vx"], best["vy"]
    cx = cu * ux + cv * vx
    cy = cu * uy + cv * vy
    if w < h:
        w, h = h, w
        ux, uy = vx, vy
        vx, vy = -uy, ux
    angle = math.degrees(math.atan2(uy, ux))
    if angle <= -90.0:
        angle += 180.0
    elif angle > 90.0:
        angle -= 180.0
    if abs(angle) < 1e-9:
        angle = 0.0
    return {"cx": cx, "cy": cy, "w": w, "h": h, "angle": angle,
            "ux": ux, "uy": uy, "vx": vx, "vy": vy}


def _fit_stats_mm(residuals, px_mm):
    n = float(len(residuals)) or 1.0
    rms = math.sqrt(sum(r * r for r in residuals) / n) / px_mm
    mx = max(abs(r) for r in residuals) / px_mm
    return rms, mx


def _accepts_fit(rms_px, max_px, short_side_px, tol_px):
    return (rms_px <= min(tol_px * 0.65, max(0.65, short_side_px * 0.014))
            and max_px <= max(tol_px, 1.3))


def _round_rect_residual(local_abs, w, h, radius):
    """圆角矩形 SDF 残差；radius=w/h 特例即长圆槽。"""
    hw = w / 2.0
    hh = h / 2.0
    out = []
    for au, av in local_abs:
        qx = au - hw + radius
        qy = av - hh + radius
        sd = math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - radius
        out.append(sd)
    return out


def _fit_polyline_error(raw_mm, poly_mm, px_mm):
    """原始轮廓点到闭多段线最近距离（mm→px）。"""
    m = len(poly_mm)
    if m < 2:
        return 0.0, 0.0
    far = []
    for px, py in raw_mm:
        best = None
        for i in range(m):
            ax, ay = poly_mm[i]
            bx, by = poly_mm[(i + 1) % m]
            vx, vy = bx - ax, by - ay
            den = vx * vx + vy * vy
            if den <= 1e-18:
                d2 = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = ((px - ax) * vx + (py - ay) * vy) / den
                if t < 0.0:
                    t = 0.0
                elif t > 1.0:
                    t = 1.0
                qx, qy = ax + t * vx, ay + t * vy
                d2 = (px - qx) ** 2 + (py - qy) ** 2
            if best is None or d2 < best:
                best = d2
        far.append(math.sqrt(best))
    return _fit_stats_mm(far, px_mm)


def _fit_primitive(raw_mm, poly_mm, px_mm, tol_px):
    """圆 → 长圆槽 → 矩形（含圆角 r 搜索）→ 多边形；返回几何 + px 误差。"""
    rect = _min_area_rect(raw_mm)
    w, h, angle = rect["w"], rect["h"], rect["angle"]
    ux, uy = rect["ux"], rect["uy"]
    vx, vy = rect["vx"], rect["vy"]
    cx, cy = rect["cx"], rect["cy"]
    local_abs = []
    for px, py in raw_mm:
        du, dv = px - cx, py - cy
        local_abs.append((abs(du * ux + dv * uy), abs(du * vx + dv * vy)))

    # 1) 圆
    if abs(w - h) < max(1.5 * px_mm, 0.015 * max(w, h)):
        radii = [math.hypot(px - cx, py - cy) for px, py in raw_mm]
        mean_r = sum(radii) / len(radii)
        resid = [r - mean_r for r in radii]
        err = _fit_stats_mm(resid, px_mm)
        if _accepts_fit(err[0], err[1], h / px_mm, tol_px):
            return {"type": "circle", "x": cx, "y": cy,
                    "d": 2.0 * mean_r, "r": mean_r,
                    "fit": {"rms_px": err[0], "max_px": err[1]}}

    # 2) 长圆槽（两端半圆 + 直边）
    if w > h + px_mm:
        resid = _round_rect_residual(local_abs, w, h, h / 2.0)
        err = _fit_stats_mm(resid, px_mm)
        if _accepts_fit(err[0], err[1], h / px_mm, tol_px):
            return {"type": "slot", "x": cx, "y": cy,
                    "length": w, "width": h, "r": h / 2.0,
                    "angle": angle, "w": w, "h": h,
                    "fit": {"rms_px": err[0], "max_px": err[1]}}

    # 3) 矩形 / 圆角矩形
    sharp_resid = _round_rect_residual(local_abs, w, h, 0.0)
    err = _fit_stats_mm(sharp_resid, px_mm)
    r = 0.0
    if not _accepts_fit(err[0], err[1], h / px_mm, tol_px):
        max_diag = max(au + av for au, av in local_abs) if local_abs else 0.0
        setback = (w + h) / 2.0 - max_diag
        seed = min(h / 2.0, max(0.0, setback / (2.0 - math.sqrt(2.0))))
        lo = max(0.0, seed - 4.0 * px_mm)
        hi = min(h / 2.0, seed + 4.0 * px_mm)
        best_r, best_err = 0.0, err
        for i in range(33):
            cand = lo + (hi - lo) * (i / 32.0) if hi > lo else lo
            ce = _fit_stats_mm(_round_rect_residual(local_abs, w, h, cand), px_mm)
            if ce[0] < best_err[0]:
                best_r, best_err = cand, ce
        r, err = best_r, best_err
    if _accepts_fit(err[0], err[1], h / px_mm, tol_px) and r < h / 2.0 - 0.5 * px_mm:
        out_w, out_h, out_angle = w, h, angle
        if out_angle > 45.0:
            out_w, out_h = out_h, out_w
            out_angle -= 90.0
        elif out_angle <= -45.0:
            out_w, out_h = out_h, out_w
            out_angle += 90.0
        if abs(out_angle) < 1e-9:
            out_angle = 0.0
        return {"type": "rect", "x": cx, "y": cy, "w": out_w, "h": out_h,
                "r": 0.0 if abs(r) < 0.05 * px_mm else r, "angle": out_angle,
                "fit": {"rms_px": err[0], "max_px": err[1]}}

    # 4) 多边形兜底：沿用现有平滑/抽稀点列
    poly = poly_mm if poly_mm else list(raw_mm)
    rms, mx = _fit_polyline_error(raw_mm, poly, px_mm)
    xs = [p[0] for p in raw_mm]
    ys = [p[1] for p in raw_mm]
    return {"type": "poly", "x": (min(xs) + max(xs)) / 2.0,
            "y": (min(ys) + max(ys)) / 2.0,
            "w": max(xs) - min(xs), "h": max(ys) - min(ys),
            "points": list(poly), "fit": {"rms_px": rms, "max_px": mx}}


def _find_holes(mask, comp, min_area, connectivity):
    """在单个前景连通域的 bbox 内取反，返回不触 bbox 边界的内部孔洞连通域。"""
    x0, y0, x1, y1 = comp["bbox"]
    w, h = x1 - x0, y1 - y0
    if w <= 2 or h <= 2:
        return []
    buf = bytearray(w * h)
    mask_w = mask.width
    for idx in comp["pixels"]:
        gx = idx % mask_w
        gy = idx // mask_w
        buf[(gy - y0) * w + (gx - x0)] = 255
    inv_bytes = bytes(0 if v else 255 for v in buf)
    Image, _, _, _, _ = _pil()
    inv = Image.frombytes("L", (w, h), inv_bytes)
    holes = []
    for hc in _components(inv, min_area, connectivity):
        hx0, hy0, hx1, hy1 = hc["bbox"]
        if hx0 <= 0 or hy0 <= 0 or hx1 >= w or hy1 >= h:
            continue
        pixels = []
        for idx in hc["pixels"]:
            px = idx % w
            py = idx // w
            pixels.append((py + y0) * mask_w + (px + x0))
        holes.append({
            "area": hc["area"],
            "bbox": [hx0 + x0, hy0 + y0, hx1 + x0, hy1 + y0],
            "pixels": pixels,
        })
    return holes


def _feature_record(fid, role, parent_id, contour_id, res, round_dp):
    rec = {
        "id": fid,
        "role": role,
        "parent_id": parent_id,
        "contour_id": contour_id,
        "type": res["type"],
        "x": None, "y": None, "w": None, "h": None, "d": None, "r": None,
        "angle": None, "length": None, "width": None, "points": None,
    }
    for key in ("x", "y", "w", "h", "d", "r", "angle", "length", "width"):
        if res.get(key) is not None:
            rec[key] = round(float(res[key]), round_dp)
    if res.get("points") is not None:
        rec["points"] = [[round(float(p[0]), round_dp), round(float(p[1]), round_dp)]
                         for p in res["points"]]
    fit = res.get("fit") or {}
    rec["fit"] = {
        "rms_px": round(float(fit.get("rms_px", 0.0)), 3),
        "max_px": round(float(fit.get("max_px", 0.0)), 3),
    }
    return rec


def _model_to_preview_px(mx, my, scale_ratio, crop_origin, origin, offset,
                         mm_per_px, flip_y, mirror_x):
    """模型 mm → 裁切/缩放后的工作图（预览画布）像素坐标。"""
    if mirror_x:
        mx = -mx
    gx = (mx - offset[0]) / mm_per_px + origin[0]
    my0 = (my - offset[1]) / mm_per_px
    gy = (origin[1] - my0) if flip_y else (origin[1] + my0)
    return ((gx - crop_origin[0]) * scale_ratio,
            (gy - crop_origin[1]) * scale_ratio)


def _primitive_outline_mm(feat):
    """按拟合结果生成基元轮廓（模型 mm 点列，闭合前不重复起点）。"""
    t = feat.get("type")
    cx = feat.get("x")
    cy = feat.get("y")
    if cx is None or cy is None:
        pts = feat.get("points")
        return [[float(p[0]), float(p[1])] for p in pts] if pts else []
    cx = float(cx)
    cy = float(cy)
    if t == "circle":
        r = feat.get("r")
        if r is None and feat.get("d") is not None:
            r = float(feat["d"]) / 2.0
        if r is None or float(r) <= 0:
            return []
        r = float(r)
        return [[cx + r * math.cos(2.0 * math.pi * k / 48.0),
                 cy + r * math.sin(2.0 * math.pi * k / 48.0)] for k in range(48)]
    if t == "rect":
        w = float(feat.get("w") or 0.0)
        h = float(feat.get("h") or 0.0)
        if w <= 0 or h <= 0:
            return []
        ang = math.radians(float(feat.get("angle") or 0.0))
        ux, uy = math.cos(ang), math.sin(ang)
        vx, vy = -uy, ux
        rr = min(max(float(feat.get("r") or 0.0), 0.0), w / 2.0, h / 2.0)
        locals_ = []
        if rr > 1e-9:
            corners = [(w / 2.0 - rr, h / 2.0 - rr, 0.0),
                       (-w / 2.0 + rr, h / 2.0 - rr, 90.0),
                       (-w / 2.0 + rr, -h / 2.0 + rr, 180.0),
                       (w / 2.0 - rr, -h / 2.0 + rr, 270.0)]
            for ccx, ccy, start in corners:
                for k in range(7):
                    th = math.radians(start + 90.0 * k / 6.0)
                    locals_.append((ccx + rr * math.cos(th), ccy + rr * math.sin(th)))
        else:
            locals_ = [(w / 2.0, h / 2.0), (-w / 2.0, h / 2.0),
                       (-w / 2.0, -h / 2.0), (w / 2.0, -h / 2.0)]
        return [[cx + lu * ux + lv * vx, cy + lu * uy + lv * vy]
                for lu, lv in locals_]
    if t == "slot":
        length = float(feat.get("length") or 0.0)
        width = float(feat.get("width") or feat.get("h") or 0.0)
        if length <= 0 or width <= 0:
            return []
        hr = width / 2.0
        straight = max(0.0, (length - width) / 2.0)
        ang = math.radians(float(feat.get("angle") or 0.0))
        ux, uy = math.cos(ang), math.sin(ang)
        vx, vy = -uy, ux
        locals_ = []
        for k in range(13):
            th = -math.pi / 2.0 + math.pi * k / 12.0
            locals_.append((straight + hr * math.cos(th), hr * math.sin(th)))
        for k in range(13):
            th = math.pi / 2.0 + math.pi * k / 12.0
            locals_.append((-straight + hr * math.cos(th), hr * math.sin(th)))
        return [[cx + lu * ux + lv * vx, cy + lu * uy + lv * vy]
                for lu, lv in locals_]
    if t == "poly":
        pts = feat.get("points") or []
        return [[float(p[0]), float(p[1])] for p in pts]
    pts = feat.get("points")
    return [[float(p[0]), float(p[1])] for p in pts] if pts else []


@op
def ref_trace(args):
    """参考图轮廓提取 → 模型 mm 轮廓点（纯图像，不碰 SolidWorks）。

    args:
      image          必填，参考图路径
      crop           [x0,y0,x1,y1] 原图像素裁切
      mode           threshold（默认）| bg；bg 按背景色差取前景；turn/turning/revolve 走 T8 回转侧影分支
      turn           可选，默认 false；true 等价于 mode:"turn"
      bore_mm        可选，mode=turn 的轴向通孔直径 mm；不给按实心
      threshold      阈值 0..255（mode=threshold，默认 180）
      polarity       bright（默认，>=阈值）| dark（<=阈值）
      bg_tol         背景色差容忍度（mode=bg，默认 14）
      bg_color       [r,g,b] 指定背景色（缺省取四角+边中点中位数）
      component      largest（默认）| seed | all
      seed_px        [x,y] 原图像素坐标，component=seed 时必填
      min_area       最小连通域面积 px（默认 32）
      connectivity   4（默认）| 8
      scale          mm/px；或 {mm_per_px}；或 {p1_px,p2_px,length_mm} 用已知长度标定
      span           两点标定别名：{p1_px,p2_px,length_mm} 或 [x1,y1,x2,y2,length_mm]；与 scale 互斥
      quad           [x1,y1,x2,y2,x3,y3,x4,y4] 原图四角（左上/右上/右下/左下），透视校正到正视图
      face_size_mm   [宽,高] 校正平面的真实尺寸 mm；与 quad 必须同时提供，且与 crop/scale/span 互斥
      origin_px      [ox,oy] 模型原点（普通/span 模式为原图坐标；quad 模式为校正画布像素；默认 [0,0]）
      flip_y         默认 true（图片 y 向下 → 模型 y 向上）
      offset_mm      [dx,dy] 额外平移（默认 [0,0]）
      mirror_x       默认 false；true 时 x → -x（镜像对称件取右翼用）
      smooth         圆滑窗口（奇数，默认 7）；<3 关闭
      smooth_passes  圆滑遍数（默认 3）
      max_points     抽稀后的最大点数（默认 120；<=0 不抽稀）
      tolerance_px   基元拟合误差门槛，工作图像素（默认 1.8；poly 兜底不拒绝）
      patterns        可选，默认 false；true 时对同父轮廓同径圆孔做 2×2 矩形孔组 /
                      圆周均布孔组推断（opt-in，不删除/不吸收原孔，仅在 patterns
                      和匹配孔的 pattern/pattern_id/pattern_index/pattern_of 中记录）
      pattern_tol_mm 可选，孔组容差 mm（默认自适应 max(0.2, 2.5px_mm)）
      round_dp       小数位（默认 2）
      out            可选，写 JSON：单轮廓写 [[x,y],...]，all 时写 [[[x,y],...],...]
      plan_out       可选，写完整识图计划 JSON（T6 plan）
      report_out     可选，写诊断报告 JSON：{source_sha256, calibration, plan,
                     features, assumptions, warnings}（T9）
      preview_out    可选，写诊断叠图 PNG：外轮廓/孔按 role 着色、叠加拟合基元、
                     每个特征中心标 id 与 rms/max 误差、标题栏列轮廓数/特征数/点数
      max_side       可选，先把原图（或校正图）等比缩到最长边 <= max_side（默认 0 不缩）

    返回兼容旧字段；新增：
      features[]     轮廓基元（outer 在前、随后其内部孔 hole）：
                     {id, role, parent_id, contour_id, type, x, y, w, h, d, r,
                      angle, length, width, points, fit:{rms_px,max_px}}
                     type=circle|slot|rect|poly；几何量为模型 mm；角度为模型坐标长轴角（度）
      contour_roles  与 features 一一对应的 ["outer"|"hole", ...]
      calibration    {mode:"quad"|"span"|"scale"|"none", quad_px, face_size_mm,
                      mm_per_px, rectified_size_px, pixel_space:"rectified"|"original"}
      pixel_space    同 calibration.pixel_space；quad 模式 points_px 为校正画布像素
      plan           T6 识图计划中间层：schema/version/units/mode/source/calibration/
                     params/assumptions/unknowns/features；T14 增
                     dimension_ledger / dimension_ledger_summary（exact、inferred、
                     designer-choice、unsupported）与 marker_only（未执行项仅登记，
                     executed=false）
      patterns       仅 patterns=true 时返回：推断出的 grid/polar 孔组列表
                     （grid: kind/nx/ny/dx/dy；polar: kind/count/radius/start；
                      均带 d/hole_ids/max_error_mm）
      section_mm     仅 mode=turn 时返回：回转截面 [[x_mm, r_mm], ...]，x 轴向居中、
                     半径以中心轴 y=0 为正；有 bore_mm 时两端补至 bore/2
      turning        仅 mode=turn 时返回：{axis:"x", symmetry_max_px, symmetry_mean_px,
                     bore_mm, length_mm, max_radius_mm, min_radius_mm, columns,
                     axis_center_px}
      features       mode=turn 时为 [{id, role:"outer", type:"revolve_section", points:section_mm, ...}]
      report_out     T9 诊断报告路径（若传入）；文件含 source_sha256/calibration/plan/
                     features/assumptions/warnings，绑定源图哈希
    """
    Image, _, ImageDraw, _, _ = _pil()
    image_path = _as_path(args.get("image"), "image")
    patterns_on = _flag(args.get("patterns", False))
    pattern_tol = None
    if _present(args.get("pattern_tol_mm")):
        pattern_tol = _num(args.get("pattern_tol_mm"), 0.2, "pattern_tol_mm")
        if not math.isfinite(pattern_tol) or pattern_tol <= 0:
            _fail("BAD_REQUEST", "pattern_tol_mm 必须 > 0 且有限")
    raw_quad = args.get("quad")
    raw_face = args.get("face_size_mm")
    has_quad = _present(raw_quad)
    has_face = _present(raw_face)
    if has_quad != has_face:
        _fail("BAD_REQUEST", "quad 与 face_size_mm 必须同时提供")
    quad_pts = None
    quad_flat = None
    face_size = None
    rectified_size = None
    if has_quad:
        if _present(args.get("crop")):
            _fail("BAD_REQUEST", "quad 透视校正已限定平面，不能与 crop 同时使用")
        if (_present(args.get("scale")) or _present(args.get("span"))
                or _present(args.get("scale_mm_per_px"))):
            _fail("BAD_REQUEST", "quad/face_size_mm 不能与 scale/span 同时使用")
        if _present(args.get("seed_px")):
            _fail("BAD_REQUEST", "quad 校正模式不支持 seed_px，请用 component=largest 或 all")
        im, source_size, crop_origin = _load_rgb(image_path, crop=None)
        quad_pts = _parse_quad(raw_quad, source_size)
        face_w, face_h = _parse_face_size(raw_face)
        face_size = [face_w, face_h]
        quad_flat = [float(v) for p in quad_pts for v in p]
        im, rectified_size, mm_per_px_quad = _rectify_image(im, quad_pts, face_w, face_h)
        crop = None
        crop_origin = [0, 0]
        scale_info = {"mm_per_px": mm_per_px_quad, "mode": "quad",
                      "anchor_mm": float(face_w), "note": "quad/face_size_mm 透视校正"}
        mm_per_px = mm_per_px_quad
    else:
        crop = _crop_box(args.get("crop"))
        im, source_size, crop_origin = _load_rgb(image_path, crop=crop)
        scale_info = _parse_scale_details(args)
        mm_per_px = scale_info["mm_per_px"]
    max_side = _int(args.get("max_side", 0), 0, "max_side")
    scaled = False
    scale_ratio = 1.0
    if max_side > 0 and max(im.size) > max_side:
        scale_ratio = float(max_side) / float(max(im.size))
        im = _fit_down(im, max_side)
        scaled = True
    raw_mode = args.get("mode", "threshold")
    mode_key = str(raw_mode or "threshold").strip().lower()
    mode_is_turn = mode_key in ("turn", "turning", "revolve")
    turn_on = _flag(args.get("turn", False)) or mode_is_turn
    if turn_on and patterns_on:
        _fail("BAD_REQUEST", "mode=turn/turn 与 patterns 互斥，不能同时使用")
    seg_mode = "threshold" if mode_is_turn else raw_mode
    mode = seg_mode
    mask = _build_mask(
        im, mode=seg_mode,
        threshold=args.get("threshold", 180),
        polarity=args.get("polarity", "bright"),
        bg_tol=args.get("bg_tol", 14),
        bg_color=args.get("bg_color"),
    )
    min_area = max(1, _int(args.get("min_area", 32), 32, "min_area"))
    connectivity = _int(args.get("connectivity", 4), 4, "connectivity")
    keep = args.get("component", args.get("keep", "largest"))
    seed = args.get("seed_px")
    seed_label = None
    if seed not in (None, ""):
        seed = _pair(seed, [0, 0], "seed_px")
        seed_label = list(seed)
        # 输入 seed 用原图坐标；换算到裁切/缩放后的工作图坐标。
        sx = (seed[0] - crop_origin[0]) * scale_ratio
        sy = (seed[1] - crop_origin[1]) * scale_ratio
        seed = [int(round(sx)), int(round(sy))]
    selected = _select_components(mask, keep=keep, seed_px=seed,
                                  min_area=min_area, connectivity=connectivity,
                                  seed_label=seed_label)
    calibration = {
        "mode": scale_info["mode"],
        "quad_px": quad_flat,
        "face_size_mm": face_size,
        "mm_per_px": mm_per_px,
        "rectified_size_px": rectified_size,
        "pixel_space": "rectified" if has_quad else "original",
    }
    pixel_space = calibration["pixel_space"]
    origin = _pair(args.get("origin_px"), [0, 0], "origin_px")
    offset = _pair(args.get("offset_mm", args.get("offset")), [0, 0], "offset_mm")
    flip_y = args.get("flip_y", True)
    if isinstance(flip_y, str):
        flip_y = flip_y.strip().lower() not in ("false", "0", "no", "off")
    mirror_x = bool(args.get("mirror_x", False))
    smooth = _int(args.get("smooth", 7), 7, "smooth")
    smooth_passes = _int(args.get("smooth_passes", 3), 3, "smooth_passes")
    max_points = _int(args.get("max_points", 120), 120, "max_points")
    tolerance_px = _num(args.get("tolerance_px", args.get("tolerance")), 1.8,
                        "tolerance_px")
    if tolerance_px <= 0:
        _fail("BAD_REQUEST", "tolerance_px 必须 > 0")
    round_dp = _int(args.get("round_dp", 2), 2, "round_dp")
    px_mm = mm_per_px / scale_ratio

    if turn_on:
        bore_mm = None
        if _present(args.get("bore_mm")):
            bore_mm = _num(args.get("bore_mm"), 0.0, "bore_mm")
            if not math.isfinite(bore_mm) or bore_mm < 0:
                _fail("BAD_REQUEST", "bore_mm 必须是 >= 0 的有限数字")
        comps_turn = _select_components(mask, keep="largest", min_area=min_area,
                                        connectivity=connectivity)
        comp_t = comps_turn[0]
        section_mm, turning = _build_turn_section(
            mask, comp_t, min_area, connectivity, px_mm, bore_mm, round_dp)
        features = [{
            "id": 0, "role": "outer", "parent_id": None, "contour_id": 0,
            "type": "revolve_section",
            "x": 0.0, "y": 0.0,
            "w": turning["length_mm"],
            "h": round(2.0 * turning["max_radius_mm"], round_dp),
            "d": None, "r": None, "angle": None,
            "length": turning["length_mm"],
            "width": round(2.0 * turning["max_radius_mm"], round_dp),
            "points": section_mm,
            "fit": {"rms_px": turning["symmetry_mean_px"],
                    "max_px": turning["symmetry_max_px"]},
        }]
        contour_roles = ["outer"]
        plan = _build_ref_plan(
            image_path, source_size, crop, calibration, scale_info, mm_per_px,
            features, args, smooth, smooth_passes, max_points, tolerance_px,
            patterns=None, turn=turning)
        out_path = None
        if args.get("out") not in (None, ""):
            out_path = _as_path(args.get("out"), "out", must_exist=False)
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(section_mm, fh, ensure_ascii=False)
        plan_path = None
        if args.get("plan_out") not in (None, ""):
            plan_path = _as_path(args.get("plan_out"), "plan_out", must_exist=False)
            with open(plan_path, "w", encoding="utf-8") as fh:
                json.dump(plan, fh, ensure_ascii=False, indent=2)
        report_path = None
        if args.get("report_out") not in (None, ""):
            report_path = _as_path(args.get("report_out"), "report_out", must_exist=False)
            report = {
                "source_sha256": plan["source"]["sha256"],
                "calibration": calibration,
                "plan": plan,
                "features": features,
                "assumptions": plan["assumptions"],
                "warnings": [],
            }
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
        preview_path = None
        if args.get("preview_out") not in (None, ""):
            preview_path = _as_path(args.get("preview_out"), "preview_out", must_exist=False)
            base = im.copy()
            draw = ImageDraw.Draw(base)
            tx0, ty0, tx1, ty1 = comp_t["bbox"]
            cy_px = ty0 + (ty1 - ty0) / 2.0
            cx_px = tx0 + (tx1 - tx0) / 2.0
            draw.line([(tx0, cy_px), (tx1, cy_px)], fill=(255, 210, 64), width=2)
            for sign in (-1.0, 1.0):
                poly = [(cx_px + p[0] / px_mm, cy_px + sign * p[1] / px_mm) for p in section_mm]
                if len(poly) >= 2:
                    draw.line(poly, fill=(80, 170, 255), width=2)
            base.save(preview_path, "PNG")
        data = {
            "out": out_path,
            "plan_out": plan_path,
            "report_out": report_path,
            "preview": preview_path,
            "contour_count": 1,
            "point_count": len(section_mm),
            "points": section_mm,
            "contours": [],
            "features": features,
            "contour_roles": contour_roles,
            "feature_count": 1,
            "hole_count": 0,
            "tolerance_px": tolerance_px,
            "source_size": source_size,
            "crop_px": crop,
            "scale_mm_per_px": mm_per_px,
            "origin_px": origin,
            "flip_y": flip_y,
            "mirror_x": mirror_x,
            "mode": "turn",
            "calibration": calibration,
            "pixel_space": pixel_space,
            "plan": plan,
            "section_mm": section_mm,
            "turning": turning,
        }
        return data

    contours = []
    features = []
    contour_roles = []
    feature_id = 0
    for cid, comp in enumerate(selected):
        cmask = _comp_mask(comp, mask.size)
        boundary = _moore_boundary(cmask)
        raw_work = [[float(x), float(y)] for x, y in boundary]
        raw_mm = [_work_to_model(lx, ly, scale_ratio, crop_origin, origin, offset,
                                 mm_per_px, flip_y, mirror_x) for lx, ly in raw_work]
        pts = _smooth_circular(list(raw_work), smooth, smooth_passes)
        if max_points > 0 and len(pts) > max_points:
            step = max(1, len(pts) // max_points)
            pts = pts[::step]
        px_global = []
        mm_pts = []
        poly_mm = []
        for lx, ly in pts:
            # 工作图坐标 → 原图坐标（/scale_ratio 抵消 max_side 缩放）。
            gx = lx / scale_ratio + crop_origin[0]
            gy = ly / scale_ratio + crop_origin[1]
            px_global.append([round(gx, 2), round(gy, 2)])
            mx, my = _work_to_model(lx, ly, scale_ratio, crop_origin, origin, offset,
                                    mm_per_px, flip_y, mirror_x)
            mm_pts.append([round(mx, round_dp), round(my, round_dp)])
            poly_mm.append([mx, my])
        bx = [p[0] for p in mm_pts]
        by = [p[1] for p in mm_pts]
        bbox_local = comp["bbox"]
        contours.append({
            "id": cid,
            "area_px": comp["area"],
            "bbox_px": [round(bbox_local[0] / scale_ratio + crop_origin[0], 2),
                        round(bbox_local[1] / scale_ratio + crop_origin[1], 2),
                        round(bbox_local[2] / scale_ratio + crop_origin[0], 2),
                        round(bbox_local[3] / scale_ratio + crop_origin[1], 2)],
            "point_count": len(mm_pts),
            "points_mm": mm_pts,
            "points_px": px_global,
            "bbox_mm": [round(min(bx), round_dp), round(min(by), round_dp),
                        round(max(bx), round_dp), round(max(by), round_dp)],
        })
        outer_res = _fit_primitive(raw_mm, poly_mm, px_mm, tolerance_px)
        features.append(_feature_record(feature_id, "outer", None, cid,
                                        outer_res, round_dp))
        contour_roles.append("outer")
        outer_feature_id = feature_id
        feature_id += 1

        # 同一连通域 bbox 内取反 → 不触边的内部孔洞，逐个拟合并挂在 outer 下。
        for hcomp in _find_holes(mask, comp, min_area, connectivity):
            hcmask = _comp_mask(hcomp, mask.size)
            hboundary = _moore_boundary(hcmask)
            hraw_work = [[float(x), float(y)] for x, y in hboundary]
            hraw_mm = [_work_to_model(lx, ly, scale_ratio, crop_origin, origin, offset,
                                      mm_per_px, flip_y, mirror_x)
                       for lx, ly in hraw_work]
            hpts = _smooth_circular(list(hraw_work), smooth, smooth_passes)
            if max_points > 0 and len(hpts) > max_points:
                hstep = max(1, len(hpts) // max_points)
                hpts = hpts[::hstep]
            hpoly_mm = [_work_to_model(lx, ly, scale_ratio, crop_origin, origin,
                                       offset, mm_per_px, flip_y, mirror_x)
                        for lx, ly in hpts]
            hole_res = _fit_primitive(hraw_mm, hpoly_mm, px_mm, tolerance_px)
            features.append(_feature_record(feature_id, "hole", outer_feature_id,
                                            cid, hole_res, round_dp))
            contour_roles.append("hole")
            feature_id += 1

    patterns = None
    if patterns_on:
        patterns = _detect_hole_patterns(features, round_dp, px_mm,
                                         pattern_tol_mm=pattern_tol)
        for pidx, pat in enumerate(patterns):
            for f in features:
                if f["id"] in pat["hole_ids"]:
                    f["pattern_id"] = pidx
                    f["pattern_index"] = pidx
                    f["pattern_of"] = pat["kind"]
                    f["pattern"] = dict(pat)

    single = len(contours) == 1
    out_path = None
    if args.get("out") not in (None, ""):
        out_path = _as_path(args.get("out"), "out", must_exist=False)
        payload = contours[0]["points_mm"] if single else [c["points_mm"] for c in contours]
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
    preview_path = None
    if args.get("preview_out") not in (None, ""):
        preview_path = _as_path(args.get("preview_out"), "preview_out", must_exist=False)
        # 预览画在裁切/缩放后的工作图上；轮廓与拟合基元统一经模型坐标反算回工作图像素。
        base = im.copy()
        draw = ImageDraw.Draw(base)
        palette = [(255, 64, 64), (64, 220, 120), (255, 210, 64), (80, 170, 255)]
        for ci, c in enumerate(contours):
            pts = []
            for lx, ly in c["points_px"]:
                gx = lx - crop_origin[0]
                gy = ly - crop_origin[1]
                pts.append((gx * scale_ratio, gy * scale_ratio))
            if len(pts) < 2:
                continue
            pts.append(pts[0])
            color = palette[ci % len(palette)]
            try:
                draw.line(pts, fill=color, width=2)
            except Exception:  # noqa: BLE001
                pass
            if len(pts) <= 220:
                for px, py in pts:
                    draw.ellipse([px - 2, py - 2, px + 2, py + 2], fill=color)
        # T9：外轮廓与孔分色画拟合基元 + 中心标 id/残差
        label_font = _font(12)
        for f in features:
            is_hole = f.get("role") == "hole"
            color = (255, 170, 64) if is_hole else (64, 220, 120)
            outline = _primitive_outline_mm(f)
            if len(outline) >= 2:
                pts = []
                for pmx, pmy in outline:
                    wx, wy = _model_to_preview_px(
                        pmx, pmy, scale_ratio, crop_origin, origin, offset,
                        mm_per_px, flip_y, mirror_x)
                    pts.append((wx, wy))
                try:
                    draw.line(pts + [pts[0]], fill=color, width=2)
                except Exception:  # noqa: BLE001
                    pass
            cx, cy = f.get("x"), f.get("y")
            if cx is None or cy is None:
                continue
            px, py = _model_to_preview_px(
                float(cx), float(cy), scale_ratio, crop_origin, origin, offset,
                mm_per_px, flip_y, mirror_x)
            try:
                draw.ellipse([px - 3, py - 3, px + 3, py + 3], fill=color)
            except Exception:  # noqa: BLE001
                pass
            if label_font is None:
                continue
            fit = f.get("fit") or {}
            label = "#%d %s e=%.2f/%.2f" % (
                int(f.get("id", 0)), str(f.get("type", "?")),
                float(fit.get("rms_px", 0.0)), float(fit.get("max_px", 0.0)))
            try:
                tx, ty = int(px + 4), int(py - 16)
                tb = draw.textbbox((tx, ty), label, font=label_font)
                if tb[2] > base.width - 2:
                    tx = max(2, base.width - (tb[2] - tb[0]) - 4)
                if tb[3] > base.height - 2:
                    ty = max(2, base.height - (tb[3] - tb[1]) - 4)
                tb = draw.textbbox((tx, ty), label, font=label_font)
                draw.rectangle([tb[0] - 2, tb[1] - 1, tb[2] + 2, tb[3] + 1],
                               fill=(16, 18, 24))
                draw.text((tx, ty), label, font=label_font, fill=color)
            except Exception:  # noqa: BLE001
                pass
        total_pts = sum(c["point_count"] for c in contours)
        caption = "ref_trace: %d contour(s), %d feature(s), %d pts" % (
            len(contours), len(features), total_pts)
        try:
            bar_h = 28
            draw.rectangle([0, 0, base.width, bar_h], fill=(16, 18, 24))
            font = _font(15, bold=True)
            if font:
                draw.text((8, 4), caption, font=font, fill=(240, 244, 250))
        except Exception:  # noqa: BLE001
            pass
        if max(base.size) > 1200:
            base = _fit_down(base, 1200)
        base.save(preview_path, "PNG")

    plan = _build_ref_plan(
        image_path, source_size, crop, calibration, scale_info, mm_per_px,
        features, args, smooth, smooth_passes, max_points, tolerance_px,
        patterns=patterns)
    plan_path = None
    if args.get("plan_out") not in (None, ""):
        plan_path = _as_path(args.get("plan_out"), "plan_out", must_exist=False)
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, ensure_ascii=False, indent=2)
    report_path = None
    if args.get("report_out") not in (None, ""):
        report_path = _as_path(args.get("report_out"), "report_out", must_exist=False)
        warnings = []
        if patterns_on and not patterns:
            warnings.append("patterns=true 未识别到满足容差的同径孔组，全部保留为独立孔")
        for f in features:
            fit = f.get("fit") or {}
            if (f.get("type") == "poly"
                    and float(fit.get("max_px", 0.0)) > float(tolerance_px)):
                warnings.append(
                    "feature #%d poly 拟合 max=%.3fpx 超过 tolerance_px=%.2f，已回落为 poly 兜底"
                    % (int(f.get("id", 0)), float(fit.get("max_px", 0.0)), float(tolerance_px)))
        report = {
            "source_sha256": plan["source"]["sha256"],
            "calibration": calibration,
            "plan": plan,
            "features": features,
            "assumptions": plan["assumptions"],
            "warnings": warnings,
        }
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)

    data = {
        "out": out_path,
        "plan_out": plan_path,
        "report_out": report_path,
        "preview": preview_path,
        "contour_count": len(contours),
        "point_count": contours[0]["point_count"] if single else sum(c["point_count"] for c in contours),
        "points": contours[0]["points_mm"] if single else None,
        "contours": contours,
        "features": features,
        "contour_roles": contour_roles,
        "feature_count": len(features),
        "hole_count": sum(1 for r in contour_roles if r == "hole"),
        "tolerance_px": tolerance_px,
        "source_size": source_size,
        "crop_px": crop,
        "scale_mm_per_px": mm_per_px,
        "origin_px": origin,
        "flip_y": flip_y,
        "mirror_x": mirror_x,
        "mode": mode,
        "calibration": calibration,
        "pixel_space": pixel_space,
        "plan": plan,
    }
    if patterns is not None:
        data["patterns"] = patterns
    return data
    # 2027-01-01 已进行优化 fp=f1ab148d


def _clip_iou(a, b):
    """两幅二值 L 掩膜的 area/交集并集指标（仅 0/255 像素）。"""
    _, ImageChops, _, _, _ = _pil()
    hist = ImageChops.multiply(a, b).histogram()
    inter = hist[255] if len(hist) > 255 else 0
    aa = a.histogram()[255]
    bb = b.histogram()[255]
    union = aa + bb - inter
    return {
        "area_ref": aa,
        "area_model": bb,
        "inter": inter,
        "union": union,
        "iou": (float(inter) / union) if union > 0 else None,
        "dice": (2.0 * inter / (aa + bb)) if (aa + bb) > 0 else None,
        "precision": (float(inter) / bb) if bb > 0 else None,
        "recall": (float(inter) / aa) if aa > 0 else None,
        "area_ratio": (float(bb) / aa) if aa > 0 else None,
    }


def _round4(v):
    return None if v is None else round(float(v), 4)


@op
def ref_overlay(args):
    """渲染图 vs 参考图轮廓叠图 + IoU/Dice/比例差（纯图像，不碰 SolidWorks）。

    args:
      model / ref    必填，两张图片路径（model 通常为 SolidWorks capture 正视图）
      out            必填，三栏对照 PNG 输出路径
      report_out     可选，指标 JSON 输出路径
      model_crop / ref_crop     各自 [x0,y0,x1,y1] 原图像素裁切
      model_flip / ref_flip     none（默认）| x | y | xy
      model_rotate / ref_rotate 逆时针旋转，90 的倍数（默认 0）
      model_mode / ref_mode     threshold（默认，暗色轮廓）| bg（亮物体/白底用）
      threshold      共用阈值（mode=threshold，默认 180）；model_threshold / ref_threshold 可单独覆盖
      polarity       共用极性 dark（默认，<=阈值）| bright（>=阈值）；model_polarity / ref_polarity 可单独覆盖
      bg_tol         背景容忍度共用默认 10；model_bg_tol / ref_bg_tol 可单独覆盖
      model_bg_color / ref_bg_color 可选 [r,g,b]
      model_keep / ref_keep     largest（默认）| all
      min_area       最小连通域面积 px（默认 64）
      connectivity   4（默认）| 8
      fit            对齐方式：stretch（默认，各自拉满参考包围盒）| contain | cover
      model_max_side / ref_max_side 各自最长边上限（默认 900；0 不缩）
      title          可选，对照板标题后缀
    """
    Image, ImageChops, ImageDraw, _, _ = _pil()
    model_path = _as_path(args.get("model"), "model")
    ref_path = _as_path(args.get("ref"), "ref")
    out_path = _as_path(args.get("out"), "out", must_exist=False)
    report_path = None
    if args.get("report_out") not in (None, ""):
        report_path = _as_path(args.get("report_out"), "report_out", must_exist=False)

    model_im, model_src, _ = _load_rgb(
        model_path, _crop_box(args.get("model_crop")),
        args.get("model_rotate", 0), args.get("model_flip", "none"))
    ref_im, ref_src, _ = _load_rgb(
        ref_path, _crop_box(args.get("ref_crop")),
        args.get("ref_rotate", 0), args.get("ref_flip", "none"))
    model_im = _fit_down(model_im, _int(args.get("model_max_side", 900), 900, "model_max_side"))
    ref_im = _fit_down(ref_im, _int(args.get("ref_max_side", 900), 900, "ref_max_side"))

    bg_tol_default = args.get("bg_tol", 10)
    thr_default = args.get("threshold", 180)
    pol_default = args.get("polarity", "dark")
    model_mask = _build_mask(
        model_im,
        mode=args.get("model_mode", "threshold"),
        threshold=args.get("model_threshold", thr_default),
        polarity=args.get("model_polarity", pol_default),
        bg_tol=args.get("model_bg_tol", bg_tol_default),
        bg_color=args.get("model_bg_color"))
    ref_mask = _build_mask(
        ref_im,
        mode=args.get("ref_mode", "threshold"),
        threshold=args.get("ref_threshold", thr_default),
        polarity=args.get("ref_polarity", pol_default),
        bg_tol=args.get("ref_bg_tol", bg_tol_default),
        bg_color=args.get("ref_bg_color"))
    min_area = max(1, _int(args.get("min_area", 64), 64, "min_area"))
    conn = _int(args.get("connectivity", 4), 4, "connectivity")
    model_keep = args.get("model_keep", args.get("keep", "largest"))
    ref_keep = args.get("ref_keep", args.get("keep", "largest"))

    model_comps = _select_components(model_mask, keep=model_keep, min_area=min_area,
                                     connectivity=conn)
    ref_comps = _select_components(ref_mask, keep=ref_keep, min_area=min_area,
                                   connectivity=conn)

    def union_mask(comps, size):
        m = _comp_mask(comps[0], size)
        for extra in comps[1:]:
            m = ImageChops.lighter(m, _comp_mask(extra, size))
        return m

    model_obj = union_mask(model_comps, model_mask.size)
    ref_obj = union_mask(ref_comps, ref_mask.size)
    mb = model_obj.getbbox()
    rb = ref_obj.getbbox()
    if not mb or not rb:
        _fail("NO_FOREGROUND", "模型或参考图没有可用轮廓，检查阈值/背景容忍度")
    mx0, my0, mx1, my1 = mb
    rx0, ry0, rx1, ry1 = rb
    mw, mh = mx1 - mx0, my1 - my0
    rw, rh = rx1 - rx0, ry1 - ry0
    model_crop_mask = model_obj.crop((mx0, my0, mx1, my1))
    fit = str(args.get("fit", "stretch")).strip().lower()
    aligned = Image.new("L", ref_obj.size, 0)
    if fit in ("stretch", "bbox"):
        resized = model_crop_mask.resize((rw, rh), Image.Resampling.NEAREST)
        aligned.paste(resized, (rx0, ry0))
        scale_x, scale_y = float(rw) / mw, float(rh) / mh
    elif fit in ("contain", "cover"):
        sx, sy = float(rw) / mw, float(rh) / mh
        s = min(sx, sy) if fit == "contain" else max(sx, sy)
        nw, nh = max(1, int(round(mw * s))), max(1, int(round(mh * s)))
        resized = model_crop_mask.resize((nw, nh), Image.Resampling.NEAREST)
        px = rx0 + (rw - nw) // 2
        py = ry0 + (rh - nh) // 2
        aligned.paste(resized, (px, py))
        scale_x = scale_y = s
    else:
        _fail("BAD_REQUEST", "fit 只能是 stretch / contain / cover，收到 %r" % (fit,))

    metrics = _clip_iou(ref_obj, aligned)
    aspect_ref = float(rw) / float(rh)
    aspect_model = float(mw) / float(mh)
    aspect_diff_pct = abs(aspect_model - aspect_ref) / aspect_ref * 100.0 if aspect_ref > 0 else None

    # ---- 三栏对照板 ----
    size = ref_obj.size
    bg = (18, 20, 26)
    white = Image.new("L", size, 255)
    ref_only = ImageChops.multiply(ref_obj, ImageChops.invert(aligned)).point(
        lambda v: 255 if v > 127 else 0)
    model_only = ImageChops.multiply(aligned, ImageChops.invert(ref_obj)).point(
        lambda v: 255 if v > 127 else 0)
    both = ImageChops.multiply(ref_obj, aligned).point(lambda v: 255 if v > 127 else 0)

    panel_ref = Image.merge("RGB", (ref_obj, ref_obj, ref_obj))
    panel_model = Image.merge("RGB", (aligned, aligned, aligned))

    def chan(mask, val):
        return mask.point(lambda v: val if v > 127 else 0)

    def base_color(extra=18):
        return Image.new("L", size, extra)

    r_ch = ImageChops.add(base_color(18), chan(both, 240))
    r_ch = ImageChops.lighter(r_ch, chan(ref_only, 225))
    r_ch = ImageChops.lighter(r_ch, chan(model_only, 55))
    g_ch = ImageChops.add(base_color(18), chan(both, 220))
    g_ch = ImageChops.lighter(g_ch, chan(ref_only, 60))
    g_ch = ImageChops.lighter(g_ch, chan(model_only, 200))
    b_ch = ImageChops.add(base_color(22), chan(both, 60))
    b_ch = ImageChops.lighter(b_ch, chan(ref_only, 60))
    b_ch = ImageChops.lighter(b_ch, chan(model_only, 110))
    panel_overlay = Image.merge("RGB", (r_ch, g_ch, b_ch))
    panels = [
        (panel_ref, "参考轮廓 ref"),
        (panel_model, "模型对齐 model（fit=%s）" % fit),
        (panel_overlay, "叠图：黄=重合  红=仅参考  绿=仅模型"),
    ]
    cell_w, cell_h, gap = 520, 540, 18
    top, bottom, margin = 56, 44, 18
    W = margin * 2 + cell_w * 3 + gap * 2
    H = top + cell_h + bottom
    board = Image.new("RGB", (W, H), (13, 15, 20))
    draw = ImageDraw.Draw(board)
    f_title = _font(22, bold=True)
    f_sub = _font(15)
    f_small = _font(13)
    iou_txt = "%.4f" % metrics["iou"] if metrics["iou"] is not None else "n/a"
    dice_txt = "%.4f" % metrics["dice"] if metrics["dice"] is not None else "n/a"
    prefix = str(args.get("title") or "").strip()
    title = "%sref_overlay · IoU %s · Dice %s · 比例差 %.2f%%" % (
        (prefix + " · ") if prefix else "", iou_txt, dice_txt,
        aspect_diff_pct if aspect_diff_pct is not None else 0.0)
    if f_title:
        draw.text((margin, 14), title, font=f_title, fill=(240, 244, 250))
    for i, (im, label) in enumerate(panels):
        x = margin + i * (cell_w + gap)
        y = top
        draw.rectangle([x, y, x + cell_w, y + cell_h],
                       fill=(24, 27, 34), outline=(56, 62, 74), width=1)
        if f_sub:
            draw.text((x + 10, y + 8), label, font=f_sub, fill=(185, 194, 210))
        thumb = im.copy()
        thumb.thumbnail((cell_w - 16, cell_h - 54), Image.Resampling.LANCZOS)
        px = x + (cell_w - thumb.width) // 2
        py = y + 38 + (cell_h - 46 - thumb.height) // 2
        board.paste(thumb, (px, py))
        draw.rectangle([px, py, px + thumb.width, py + thumb.height],
                       outline=(70, 78, 92), width=1)
    foot = ("model bbox %dx%d  aspect %.3f  |  ref bbox %dx%d  aspect %.3f  |  "
            "precision %s  recall %s  |  scale %.3fx/%.3fy") % (
        mw, mh, aspect_model, rw, rh, aspect_ref,
        ("%.4f" % metrics["precision"]) if metrics["precision"] is not None else "n/a",
        ("%.4f" % metrics["recall"]) if metrics["recall"] is not None else "n/a",
        scale_x, scale_y)
    if f_small:
        draw.text((margin, top + cell_h + 14), foot, font=f_small, fill=(135, 145, 162))
    board.save(out_path, "PNG")

    report = {
        "out": out_path,
        "iou": _round4(metrics["iou"]),
        "dice": _round4(metrics["dice"]),
        "precision": _round4(metrics["precision"]),
        "recall": _round4(metrics["recall"]),
        "area_ref_px": metrics["area_ref"],
        "area_model_px": metrics["area_model"],
        "intersection_px": metrics["inter"],
        "union_px": metrics["union"],
        "area_ratio": _round4(metrics["area_ratio"]),
        "model_bbox_px": [int(v) for v in mb],
        "ref_bbox_px": [int(v) for v in rb],
        "model_bbox_size_px": [int(mw), int(mh)],
        "ref_bbox_size_px": [int(rw), int(rh)],
        "aspect_model": round(aspect_model, 4),
        "aspect_ref": round(aspect_ref, 4),
        "aspect_diff_pct": _round4(aspect_diff_pct),
        "scale_x": round(scale_x, 4),
        "scale_y": round(scale_y, 4),
        "scale_aniso_pct": round(abs(scale_x / scale_y - 1.0) * 100.0, 3) if scale_y else None,
        "fit": fit,
        "model_size": list(model_im.size),
        "ref_size": list(ref_im.size),
        "model_source_size": model_src,
        "ref_source_size": ref_src,
    }
    if report_path:
        import json
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        report["report_out"] = report_path
    return report
    # 2027-01-01 已进行优化 fp=7cce25fa
