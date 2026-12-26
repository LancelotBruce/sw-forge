# -*- coding: utf-8 -*-
"""最小 ASCII DXF 读取器（零第三方依赖，供本机缺少 ezdxf 时给离线审图兜底）。

只实现 `gb_vector_audit.audit_dxf()` 需要的实体表面：
LINE / TEXT / MTEXT / LWPOLYLINE / ELLIPSE / HATCH / DIMENSION / INSERT，
以及 BLOCKS 中块定义的非递归展开。二进制 DXF 或复杂动态块不在兜底范围，
如本机已安装 ezdxf，审图入口会优先使用 ezdxf。
"""

from __future__ import annotations

import math
import re
from pathlib import Path


class Point:
    __slots__ = ("x", "y", "z")

    def __init__(self, x=0.0, y=0.0, z=0.0):
        self.x = float(x)
        self.y = float(y)
        self.z = float(z)


class _Namespace:
    def __init__(self, values):
        for key, val in values.items():
            setattr(self, key, val)

    def __getattr__(self, name):
        raise AttributeError(name)


class _Entity:
    def __init__(self, etype, pairs, doc=None, vertices=None):
        self._etype = etype
        self._pairs = pairs
        self._doc = doc
        self._vertices = vertices or []
        self.dxf = _Namespace(self._build_attrs())

    def dxftype(self):
        return self._etype

    def _first(self, code, default=None):
        for c, v in self._pairs:
            if c == code:
                return v
        return default

    def _all(self, code):
        return [v for c, v in self._pairs if c == code]

    def _points_from_codes(self, cx, cy):
        """按 repeated x/y 组码收集点列表（SPLINE/SOLID 等）。"""
        pts = []
        cur = None
        for c, v in self._pairs:
            if c == cx:
                if cur is not None:
                    pts.append((cur[0], cur[1]))
                try:
                    cur = [float(v), 0.0]
                except (TypeError, ValueError):
                    cur = [0.0, 0.0]
            elif c == cy and cur is not None:
                try:
                    cur[1] = float(v)
                except (TypeError, ValueError):
                    pass
        if cur is not None:
            pts.append((cur[0], cur[1]))
        return pts

    def _num(self, code, default=0.0):
        raw = self._first(code)
        if raw in (None, ""):
            return default
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    def _build_attrs(self):
        code = self._etype
        layer = self._first(8, "0") or "0"
        attrs = {"layer": layer}
        if code == "LINE":
            attrs["start"] = Point(self._num(10), self._num(20), self._num(30))
            attrs["end"] = Point(self._num(11), self._num(21), self._num(31))
        elif code == "TEXT":
            attrs["text"] = str(self._first(1, "") or "")
            attrs["insert"] = Point(self._num(10), self._num(20), self._num(30))
            attrs["rotation"] = self._num(50, 0.0)
            attrs["height"] = self._num(40, 3.5) or 3.5
        elif code == "MTEXT":
            chunks = self._all(3)
            tail = self._first(1, "") or ""
            attrs["text"] = "".join(chunks) + str(tail)
            attrs["insert"] = Point(self._num(10), self._num(20), self._num(30))
            attrs["rotation"] = self._num(50, 0.0)
            attrs["char_height"] = self._num(40, 3.5) or 3.5
            attrs["height"] = attrs["char_height"]
        elif code == "CIRCLE":
            attrs["center"] = Point(self._num(10), self._num(20), self._num(30))
            attrs["radius"] = self._num(40, 0.0)
        elif code == "ARC":
            attrs["center"] = Point(self._num(10), self._num(20), self._num(30))
            attrs["radius"] = self._num(40, 0.0)
            attrs["start_angle"] = self._num(50, 0.0)
            attrs["end_angle"] = self._num(51, 360.0)
        elif code == "ELLIPSE":
            attrs["center"] = Point(self._num(10), self._num(20), self._num(30))
            attrs["major_axis"] = Point(self._num(11, 1.0), self._num(21, 0.0), self._num(31, 0.0))
            attrs["ratio"] = self._num(40, 1.0)
            attrs["start_param"] = self._num(41, 0.0)
            attrs["end_param"] = self._num(42, math.tau)
        elif code == "SPLINE":
            attrs["control_points"] = self._points_from_codes(10, 20)
            attrs["fit_points"] = self._points_from_codes(11, 21)
            attrs["degree"] = int(self._num(71, 3))
            attrs["knots"] = [float(x) for x in self._all(40)]
            attrs["closed"] = bool(int(self._num(70, 0)) & 1)
        elif code == "POLYLINE":
            pts = []
            for vpairs in self._vertices:
                vals = dict(vpairs)
                try:
                    pts.append((float(vals.get(10, 0.0)), float(vals.get(20, 0.0)),
                                float(vals.get(42, 0.0))))
                except (TypeError, ValueError):
                    pts.append((0.0, 0.0, 0.0))
            attrs["points"] = pts
            attrs["closed"] = bool(int(self._num(70, 0)) & 1)
        elif code == "SOLID":
            attrs["points"] = self._points_from_codes(10, 20)
        elif code == "LWPOLYLINE":
            attrs["points"] = self._parse_lwpolyline()
        elif code == "HATCH":
            attrs["pattern_angle"] = self._num(52, 45.0)
        elif code == "DIMENSION":
            attrs["text"] = str(self._first(1, "") or "")
            attrs["block_name"] = str(self._first(2, "") or "")
            attrs["insert"] = Point(self._num(10), self._num(20), self._num(30))
            tx, ty = self._first(11), self._first(21)
            if tx in (None, "") or ty in (None, ""):
                attrs["text_midpoint"] = attrs["insert"]
            else:
                attrs["text_midpoint"] = Point(self._num(11), self._num(21), self._num(31))
        elif code == "INSERT":
            attrs["name"] = str(self._first(2, "") or "")
            attrs["insert"] = Point(self._num(10), self._num(20), self._num(30))
            attrs["xscale"] = self._num(41, 1.0) or 1.0
            attrs["yscale"] = self._num(42, 1.0) or 1.0
            attrs["rotation"] = self._num(50, 0.0)
        return attrs

    def _parse_lwpolyline(self):
        pts = []
        cur_x = None
        cur_y = 0.0
        cur_b = 0.0
        for c, v in self._pairs:
            if c == 10:
                if cur_x is not None:
                    pts.append((cur_x, cur_y, cur_b))
                cur_x = float(v)
                cur_y = 0.0
                cur_b = 0.0
            elif c == 20 and cur_x is not None:
                cur_y = float(v)
            elif c == 42 and cur_x is not None:
                cur_b = float(v)
        if cur_x is not None:
            pts.append((cur_x, cur_y, cur_b))
        return pts

    def get_points(self, fmt="xyb"):
        return list(self.dxf.points) if self._etype == "LWPOLYLINE" else []

    def plain_text(self):
        raw = str(getattr(self.dxf, "text", ""))
        raw = raw.replace("\\P", "\n").replace("\\p", "\n")
        raw = re.sub(r"\\[A-Za-z][^;]*;", "", raw)
        raw = re.sub(r"\\[~]", " ", raw)
        raw = raw.replace("{", "").replace("}", "")
        return raw

    def virtual_entities(self):
        if self._etype != "INSERT" or self._doc is None:
            return []
        block = self._doc.blocks.get(self.dxf.name)
        if not block:
            return []
        bx, by, _ = block["base"]
        ix, iy, _ = (self.dxf.insert.x, self.dxf.insert.y, self.dxf.insert.z)
        sx = float(getattr(self.dxf, "xscale", 1.0) or 1.0)
        sy = float(getattr(self.dxf, "yscale", 1.0) or 1.0)
        rot = math.radians(float(getattr(self.dxf, "rotation", 0.0) or 0.0))
        cr, sr = math.cos(rot), math.sin(rot)

        def xf(x, y):
            lx, ly = (float(x) - bx) * sx, (float(y) - by) * sy
            return (ix + lx * cr - ly * sr, iy + lx * sr + ly * cr)

        out = []
        insert_layer = self.dxf.layer
        for raw in block["entities"]:
            etype, pairs = raw
            new_pairs = []
            i = 0
            while i < len(pairs):
                c, v = pairs[i]
                if c in (8,) and v == "0":
                    new_pairs.append((c, insert_layer))
                    i += 1
                    continue
                if c in (10, 11, 12) and i + 1 < len(pairs) and pairs[i + 1][0] == c + 10:
                    # 成对坐标转换（10/20、11/21、12/22）
                    # ELLIPSE 的 11/21 是相对圆心的长轴向量，只做旋转/缩放不做平移
                    if etype == "ELLIPSE" and c == 11:
                        vx, vy = float(v) * sx, float(pairs[i + 1][1]) * sy
                        nx = vx * cr - vy * sr
                        ny = vx * sr + vy * cr
                    else:
                        nx, ny = xf(float(v), float(pairs[i + 1][1]))
                    new_pairs.append((c, format(nx, ".12g")))
                    new_pairs.append((c + 10, format(ny, ".12g")))
                    i += 2
                    continue
                if c == 50:
                    new_pairs.append((c, format(float(getattr(self.dxf, "rotation", 0.0) or 0.0) + float(v), ".12g")))
                    i += 1
                    continue
                if c == 40:
                    if etype in ("CIRCLE", "ARC"):
                        new_pairs.append((c, format(float(v) * abs(sy), ".12g")))
                    elif etype in ("TEXT", "MTEXT"):
                        new_pairs.append((c, format(float(v) * abs(sy), ".12g")))
                    else:
                        new_pairs.append((c, v))  # ELLIPSE ratio / SPLINE knots 不缩放
                    i += 1
                    continue
                if c in (41, 42):
                    new_pairs.append((c, format(float(v) * (sx if c == 41 else sy), ".12g")))
                    i += 1
                    continue
                new_pairs.append((c, v))
                i += 1
            ent = _Entity(etype, new_pairs, self._doc)
            out.append(ent)
        return out


class _Document:
    def __init__(self, blocks, entities):
        self.blocks = blocks
        self.entities = entities

    def modelspace(self):
        return list(self.entities)


def _read_pairs(path):
    data = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    pairs = []
    i = 0
    n = len(lines)
    while i + 1 < n:
        raw_code = lines[i].strip()
        raw_val = lines[i + 1].rstrip("\r\n")
        i += 2
        if raw_code == "":
            continue
        try:
            code = int(raw_code)
        except ValueError:
            continue
        pairs.append((code, raw_val.strip()))
    return pairs


def _split_sections(pairs):
    sections = []
    i = 0
    n = len(pairs)
    while i < n:
        if pairs[i] == (0, "SECTION"):
            i += 1
            name = ""
            if i < n and pairs[i][0] == 2:
                name = pairs[i][1].upper()
                i += 1
            body = []
            while i < n and pairs[i] != (0, "ENDSEC"):
                body.append(pairs[i])
                i += 1
            sections.append((name, body))
            i += 1
            continue
        i += 1
    return sections


def _chunk_entities(body):
    chunks = []
    cur = None
    for code, val in body:
        if code == 0:
            if cur is not None:
                chunks.append((cur[0], cur[1]))
            cur = (val, [])
        elif cur is not None:
            cur[1].append((code, val))
    if cur is not None:
        chunks.append((cur[0], cur[1]))
    return chunks


def readfile(path):
    """读取 ASCII DXF，返回带 modelspace()/blocks 的最小文档对象。"""
    sections = dict(_split_sections(_read_pairs(path)))
    blocks = {}
    if "BLOCKS" in sections:
        cur_name = None
        cur_base = (0.0, 0.0, 0.0)
        cur_entities = []
        for etype, pairs in _chunk_entities(sections["BLOCKS"]):
            if etype == "BLOCK":
                vals = dict(pairs)
                cur_name = str(vals.get(2, ""))
                cur_base = (float(vals.get(10, 0.0)), float(vals.get(20, 0.0)), float(vals.get(30, 0.0)))
                cur_entities = []
            elif etype == "ENDBLK":
                if cur_name:
                    blocks[cur_name] = {"base": cur_base, "entities": list(cur_entities)}
                cur_name = None
            elif cur_name is not None:
                cur_entities.append((etype, pairs))
    doc = _Document(blocks, [])
    if "ENTITIES" in sections:
        chunks = _chunk_entities(sections["ENTITIES"])
        i = 0
        while i < len(chunks):
            etype, pairs = chunks[i]
            i += 1
            if etype in ("ENDSEC", "EOF"):
                continue
            vertices = None
            if etype == "POLYLINE":
                vertices = []
                while i < len(chunks) and chunks[i][0] == "VERTEX":
                    vertices.append(chunks[i][1])
                    i += 1
                if i < len(chunks) and chunks[i][0] == "SEQEND":
                    i += 1
            doc.entities.append(_Entity(etype, pairs, doc, vertices=vertices))
    return doc