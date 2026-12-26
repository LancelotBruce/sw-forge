# -*- coding: utf-8 -*-
"""离线 ASCII DXF → SVG 转换（零第三方依赖，P9 工程图 SVG 导出用）。

输入是 SolidWorks 导出的二维工程图 DXF（或测试用最小 DXF），输出独立 SVG：
保留 LINE / CIRCLE / ARC / LWPOLYLINE / POLYLINE / SPLINE / ELLIPSE /
SOLID / TEXT / MTEXT / HATCH，以及 INSERT / DIMENSION 引用的块几何。
不做 HATCH 图案填充，不解析二进制 DXF；按 1 DXF 单位 = 1 mm 输出，
自动按图形包围盒裁切并保留 5 mm 白边。
"""

from __future__ import annotations

import math
from pathlib import Path
from xml.sax.saxutils import escape

import gb_dxf_reader


def _fmt(v, digits: int = 3) -> str:
    try:
        s = format(float(v), ".%df" % digits)
    except (TypeError, ValueError):
        return "0"
    s = s.rstrip("0").rstrip(".")
    return s or "0"


def _plain_text(raw: str) -> str:
    txt = str(raw or "")
    txt = txt.replace("\\P", "\n").replace("\\p", "\n")
    # MTEXT 常见格式码：\A1; \H3.5; \fArial|b0; \C1; 等
    import re
    txt = re.sub(r"\\[A-Za-z][^;]*;", "", txt)
    txt = txt.replace("\\~", " ").replace("\\{", "{").replace("\\}", "}")
    txt = txt.replace("{", "").replace("}", "")
    return txt.strip()


def _bulge_points(p1, p2, bulge: float, segments: int = 12):
    """展开多段线单段 bulge（DXF 凸度：tan(包角/4)，正值为逆时针）。"""
    x1, y1 = float(p1[0]), float(p1[1])
    x2, y2 = float(p2[0]), float(p2[1])
    if abs(bulge) < 1e-12:
        return [(x2, y2)]
    dx, dy = x2 - x1, y2 - y1
    chord = math.hypot(dx, dy)
    if chord < 1e-12:
        return [(x2, y2)]
    theta = 4.0 * math.atan(float(bulge))
    half = theta / 2.0
    sin_half = math.sin(half)
    if abs(sin_half) < 1e-12:
        return [(x2, y2)]
    r = chord / (2.0 * abs(sin_half))
    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    nx, ny = -dy / chord, dx / chord
    h = (chord / 2.0) / math.tan(half)
    cx, cy = mx + nx * h, my + ny * h
    a1 = math.atan2(y1 - cy, x1 - cx)
    n = max(2, int(segments * max(1.0, abs(theta) / math.pi)))
    pts = []
    for i in range(1, n + 1):
        a = a1 + theta * i / n
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _expand_bulges(points, closed: bool):
    """[(x,y,bulge)] → 折线点列（补齐弧段）。"""
    if not points:
        return []
    pts = [(float(p[0]), float(p[1])) for p in points]
    bulges = [float(p[2]) if len(p) > 2 else 0.0 for p in points]
    out = [pts[0]]
    count = len(pts)
    edge_count = count if closed else count - 1
    for i in range(edge_count):
        p1 = pts[i]
        p2 = pts[(i + 1) % count]
        out.extend(_bulge_points(p1, p2, bulges[i]))
    if closed and out and out[0] != out[-1]:
        out.append(out[0])
    return out


def _sample_arc(cx, cy, r, a0_deg, a1_deg, segments: int = 36):
    if r <= 0:
        return []
    a0 = float(a0_deg)
    a1 = float(a1_deg)
    while a1 <= a0:
        a1 += 360.0
    sweep = max(1e-6, a1 - a0)
    n = max(4, int(segments * max(1.0, sweep / 360.0)))
    pts = []
    for i in range(n + 1):
        a = math.radians(a0 + sweep * i / n)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _sample_ellipse(cx, cy, mx, my, ratio, start_param, end_param, segments: int = 48):
    """DXF ELLIPSE：major_axis 是相对中心向量，minor = ratio * rot90(major)。"""
    r = float(ratio or 1.0)
    a = float(start_param or 0.0)
    b = float(end_param if end_param is not None else math.tau)
    if b <= a:
        b += math.tau
    sweep = b - a
    n = max(8, int(segments * max(1.0, abs(sweep) / math.tau)))
    nx, ny = -float(my) * r, float(mx) * r
    pts = []
    for i in range(n + 1):
        t = a + sweep * i / n
        ct, st = math.cos(t), math.sin(t)
        pts.append((cx + float(mx) * ct + nx * st, cy + float(my) * ct + ny * st))
    return pts


def _catmull(points, closed: bool, steps: int = 8):
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) < 3:
        return pts
    out = []
    n = len(pts)
    if closed:
        seq = [pts[-1]] + pts + [pts[0], pts[1]]
        spans = range(1, n + 1)
    else:
        seq = [pts[0]] + pts + [pts[-1]]
        spans = range(1, n)
    for i in spans:
        p0, p1, p2, p3 = seq[i - 1], seq[i], seq[i + 1], seq[i + 2]
        for j in range(steps):
            t = j / steps
            t2, t3 = t * t, t * t * t
            x = 0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t
                       + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                       + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3)
            y = 0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t
                       + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                       + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3)
            out.append((x, y))
    out.append(pts[0] if closed else pts[-1])
    return out


def _sample_spline(ent):
    """B 样条按 de Boor 采样；knots 不足时退回 fit/control 点的 Catmull 平滑。"""
    ctrl = list(getattr(ent.dxf, "control_points", []) or [])
    fit = list(getattr(ent.dxf, "fit_points", []) or [])
    knots = [float(k) for k in (getattr(ent.dxf, "knots", []) or [])]
    degree = int(getattr(ent.dxf, "degree", 3) or 3)
    closed = bool(getattr(ent.dxf, "closed", False))
    pts = fit if len(fit) >= 2 else ctrl
    if len(pts) < 2:
        return []
    if len(ctrl) >= 2 and len(knots) >= len(ctrl) + degree + 1:
        n = len(ctrl)
        p = max(1, min(degree, n - 1))
        if len(knots) == n + p + 1:
            u0, u1 = knots[p], knots[n]
            samples = max(16, min(240, n * 12))
            out = []
            if u1 <= u0:
                return ctrl
            for j in range(samples + 1):
                u = u0 + (u1 - u0) * j / samples
                k = p
                while k < n - 1 and u >= knots[k + 1]:
                    k += 1
                d = [ctrl[k - p + i] for i in range(p + 1)]
                for r in range(1, p + 1):
                    for i in range(p, r - 1, -1):
                        den = knots[k + 1 + i - r] - knots[k - p + i]
                        alpha = 0.0 if abs(den) < 1e-12 else (u - knots[k - p + i]) / den
                        d[i] = (
                            (1.0 - alpha) * d[i - 1][0] + alpha * d[i][0],
                            (1.0 - alpha) * d[i - 1][1] + alpha * d[i][1],
                        )
                out.append(d[p])
            return out
    return _catmull(pts, closed)


def _block_entity_virtual(ent):
    try:
        return list(ent.virtual_entities())
    except Exception:  # noqa: BLE001
        return []


def _dimension_block_entities(ent, doc):
    name = str(getattr(ent.dxf, "block_name", "") or "")
    if not name or doc is None:
        return []
    block = doc.blocks.get(name)
    if not block:
        return []
    out = []
    for etype, pairs in block.get("entities", []):
        try:
            out.append(gb_dxf_reader._Entity(etype, pairs, doc))
        except Exception:  # noqa: BLE001
            continue
    return out


class _Collector:
    def __init__(self):
        self.shapes = []       # {points, closed, fill}
        self.texts = []        # {x, y, h, rot, text}
        self.skipped = {}
        self.source_total = 0

    def skip(self, kind: str) -> None:
        self.skipped[kind] = self.skipped.get(kind, 0) + 1

    def add_path(self, points, closed=False, fill=False) -> None:
        pts = [(float(x), float(y)) for x, y in (points or []) if x is not None]
        if len(pts) < 2:
            return
        self.shapes.append({"points": pts, "closed": bool(closed), "fill": bool(fill)})

    def add_text(self, x, y, height, rotation, text) -> None:
        txt = _plain_text(text)
        if not txt:
            return
        self.texts.append({
            "x": float(x), "y": float(y),
            "h": float(height or 3.5), "rot": float(rotation or 0.0),
            "text": txt,
        })

    def visit(self, ent, doc=None, depth: int = 0) -> None:
        if ent is None or depth > 8:
            return
        try:
            etype = ent.dxftype()
        except Exception:  # noqa: BLE001
            return
        self.source_total += 1
        dxf = ent.dxf
        if etype == "LINE":
            self.add_path([
                (dxf.start.x, dxf.start.y),
                (dxf.end.x, dxf.end.y),
            ])
        elif etype == "CIRCLE":
            c, r = dxf.center, float(dxf.radius or 0.0)
            self.add_path(_sample_arc(c.x, c.y, r, 0.0, 360.0, segments=48), closed=True)
        elif etype == "ARC":
            c, r = dxf.center, float(dxf.radius or 0.0)
            self.add_path(_sample_arc(c.x, c.y, r, dxf.start_angle, dxf.end_angle, segments=36))
        elif etype == "ELLIPSE":
            c = dxf.center
            mx, my = dxf.major_axis.x, dxf.major_axis.y
            self.add_path(_sample_ellipse(c.x, c.y, mx, my, dxf.ratio,
                                          dxf.start_param, dxf.end_param), closed=False)
        elif etype in ("LWPOLYLINE", "POLYLINE"):
            pts = list(getattr(dxf, "points", []) or [])
            flags = ent._first(70, 0) if hasattr(ent, "_first") else 0
            try:
                closed = bool(getattr(dxf, "closed", False) or (int(flags or 0) & 1))
            except (TypeError, ValueError):
                closed = False
            self.add_path(_expand_bulges(pts, closed), closed=closed)
        elif etype == "SPLINE":
            pts = _sample_spline(ent)
            self.add_path(pts, closed=bool(getattr(dxf, "closed", False)))
        elif etype == "SOLID":
            pts = list(getattr(dxf, "points", []) or [])
            if len(pts) >= 3:
                self.add_path(pts, closed=True, fill=True)
        elif etype == "TEXT":
            self.add_text(dxf.insert.x, dxf.insert.y, dxf.height,
                          dxf.rotation, getattr(dxf, "text", ""))
        elif etype == "MTEXT":
            self.add_text(dxf.insert.x, dxf.insert.y, dxf.height,
                          dxf.rotation, getattr(dxf, "text", ""))
        elif etype == "HATCH":
            pts = [(float(v), 0.0) for v in ent._all(10)] if hasattr(ent, "_all") else []
            ys = [float(v) for v in ent._all(20)] if hasattr(ent, "_all") else []
            if len(pts) >= 3 and len(ys) >= 3:
                boundary = [(pts[i][0], ys[i]) for i in range(min(len(pts), len(ys)))]
                self.add_path(boundary, closed=True)
            else:
                self.skip("HATCH")
        elif etype == "INSERT":
            virtual = _block_entity_virtual(ent)
            if not virtual:
                self.skip("INSERT")
            for child in virtual:
                self.visit(child, doc=doc or ent._doc, depth=depth + 1)
        elif etype == "DIMENSION":
            children = _dimension_block_entities(ent, doc or getattr(ent, "_doc", None))
            if children:
                for child in children:
                    self.visit(child, doc=doc or ent._doc, depth=depth + 1)
            else:
                txt = getattr(dxf, "text", "")
                if txt and txt not in ("<>", " "):
                    mp = getattr(dxf, "text_midpoint", None) or dxf.insert
                    self.add_text(mp.x, mp.y, 2.5, 0.0, txt)
                else:
                    self.skip("DIMENSION")
        else:
            self.skip(etype)

    def bbox(self):
        xs, ys = [], []
        for s in self.shapes:
            for x, y in s["points"]:
                xs.append(x)
                ys.append(y)
        for t in self.texts:
            xs.extend([t["x"], t["x"] + max(t["h"], len(t["text"].split("\n")[0]) * t["h"] * 0.6)])
            ys.extend([t["y"], t["y"] + t["h"]])
        if not xs or not ys:
            return None
        return min(xs), min(ys), max(xs), max(ys)


def dxf_to_svg(dxf_path: str, svg_path: str, margin: float = 5.0) -> dict:
    """把 ASCII DXF 转成独立 SVG；返回统计字典，不抛异常。"""
    src = Path(dxf_path)
    dst = Path(svg_path)
    out = {
        "ok": False, "source": str(src), "path": str(dst),
        "bytes": 0, "primitives": 0, "texts": 0,
        "sourceTotal": 0, "skipped": {}, "bbox": None, "error": "",
    }
    try:
        if not src.is_file():
            out["error"] = f"DXF_NOT_FOUND：找不到源 DXF {src}"
            return out
        doc = gb_dxf_reader.readfile(str(src))
        col = _Collector()
        for ent in doc.modelspace():
            col.visit(ent, doc=doc)
        out["sourceTotal"] = col.source_total
        out["skipped"] = dict(col.skipped)
        bbox = col.bbox()
        if not bbox:
            out["error"] = "EMPTY_DXF：DXF 里没有可渲染的几何或文字"
            return out
        minx, miny, maxx, maxy = bbox
        margin = max(0.0, float(margin or 0.0))
        width = max(1.0, maxx - minx) + margin * 2.0
        height = max(1.0, maxy - miny) + margin * 2.0
        stroke = 0.25

        def sx(x):
            return margin + (float(x) - minx)

        def sy(y):
            return margin + (maxy - float(y))

        lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<svg xmlns="http://www.w3.org/2000/svg" '
            f'width="{_fmt(width, 2)}mm" height="{_fmt(height, 2)}mm" '
            f'viewBox="0 0 {_fmt(width, 3)} {_fmt(height, 3)}">',
            f'<rect x="0" y="0" width="{_fmt(width, 2)}" height="{_fmt(height, 2)}" fill="#ffffff"/>',
            f'<g fill="none" stroke="#000000" stroke-width="{_fmt(stroke)}" '
            'stroke-linecap="round" stroke-linejoin="round">',
        ]
        primitives = 0
        for shape in col.shapes:
            pts = shape["points"]
            if shape["closed"]:
                pts = list(pts)
                if pts and pts[0] != pts[-1]:
                    pts.append(pts[0])
            if len(pts) < 2:
                continue
            if shape["fill"]:
                if len(pts) < 3:
                    continue
                coord = " ".join(f"{_fmt(sx(x))},{_fmt(sy(y))}" for x, y in pts[:-1])
                lines.append(f'<polygon points="{coord}" fill="#000000" stroke="none"/>')
            else:
                coord = " ".join(f"{_fmt(sx(x))},{_fmt(sy(y))}" for x, y in pts)
                lines.append(f'<polyline points="{coord}"/>')
            primitives += 1
        lines.append("</g>")
        if col.texts:
            lines.append('<g fill="#000000" stroke="none" font-family="sans-serif">')
            for t in col.texts:
                size = max(0.5, t["h"] * 1.2)
                x, y = sx(t["x"]), sy(t["y"])
                tf = f' transform="rotate({_fmt(-t["rot"], 2)} {_fmt(x)} {_fmt(y)})"' \
                    if abs(t["rot"]) > 1e-6 else ""
                chunks = t["text"].split("\n") or [""]
                for idx, chunk in enumerate(chunks):
                    if not chunk:
                        continue
                    dy = idx * size * 1.25
                    lines.append(
                        f'<text x="{_fmt(x)}" y="{_fmt(y + dy)}" '
                        f'font-size="{_fmt(size)}"{tf}>{escape(chunk)}</text>')
                    primitives += 1
            lines.append("</g>")
        lines.append("</svg>")
        svg_text = "\n".join(lines) + "\n"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(svg_text, encoding="utf-8")
        out.update({
            "ok": True,
            "bytes": dst.stat().st_size,
            "primitives": primitives,
            "texts": len(col.texts),
            "bbox": [round(minx, 4), round(miny, 4), round(maxx, 4), round(maxy, 4)],
            "sizeMm": [round(width, 3), round(height, 3)],
        })
        return out
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"DXF_SVG_ERROR：{type(exc).__name__}: {exc}"
        return out