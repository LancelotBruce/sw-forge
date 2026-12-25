# -*- coding: utf-8 -*-
"""离线回归：ref_analysis + mesh 逆向 ops + reference_check（不需要 SolidWorks）。

运行：
  python scripts/regression_ref_tools.py

覆盖：
  - STL/水箱/空心体切片面积、闭环数、体积、水密
  - 3MF production 扩展多文件 + component 矩阵变换 + 对象名元数据
  - 三视图轮廓 IoU、高度场差值、包围盒差
  - mesh_components / mesh_slice / mesh_views / mesh_shape_compare 四个 op
  - ref_trace 参数化轮廓拟合：圆/矩形/圆角矩形/长圆槽/多边形 + 内孔 outer/hole 层级
  - ref_trace T5/T6：quad 透视校正、span 标定、calibration 与 plan/plan_out 中间层
  - ref_trace T7：patterns 孔组推断（2×2 grid / polar，超差退化且不吸收原孔）
  - ref_trace T8：mode=turn 回转侧影（阶梯轴 section_mm/turning/bore_mm，异常图拒绝）
  - ref_trace T9：拟合诊断叠图（role 分色/拟合基元/特征 id 与残差）与 report_out 哈希绑定报告
  - reference_check 通用参考集合（mesh/image/document/cad）与软阈值/不阻断语义
  - T14：视觉能力预检（vision=yes/no/delegated）、纯文本看图阻断、T6 plan 尺寸账本与 marker-only
"""

import importlib.util
import json
import math
import os
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
for p in (CORE, os.path.join(ROOT, "packages", "mesh", "py"), os.path.join(ROOT, "packages", "analysis", "py")):
    if p not in sys.path:
        sys.path.insert(0, p)

import forge_server  # noqa: F401,E402  提供 sw_forge_runtime
import numpy as np  # noqa: E402
import ref_analysis as ra  # noqa: E402
import vision_gate as vg  # noqa: E402
import work_card  # noqa: E402


def _load(name, rel):
    path = os.path.join(ROOT, rel)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rev = _load("reg_ops_reverse", r"packages\mesh\py\ops_reverse.py")
refop = _load("reg_ops_reference", r"packages\analysis\py\ops_reference.py")
opsref = _load("reg_ops_ref", r"packages\core\py\ops_ref.py")


def box_tris(sx, sy, sz):
    v = np.array([[0, 0, 0], [sx, 0, 0], [sx, sy, 0], [0, sy, 0],
                  [0, 0, sz], [sx, 0, sz], [sx, sy, sz], [0, sy, sz]], dtype=float)
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return v[np.array(faces)]


def write_binary_stl(path, tris):
    tris = np.asarray(tris, dtype=np.float32).reshape(-1, 3, 3)
    header = b"regression_ref_tools".ljust(80, b" ")
    with open(path, "wb") as fh:
        fh.write(header)
        fh.write(len(tris).to_bytes(4, "little"))
        for tri in tris:
            n = np.cross(tri[1] - tri[0], tri[2] - tri[0])
            ln = float(np.linalg.norm(n))
            if ln > 0:
                n = n / ln
            fh.write(np.asarray(n, dtype="<f4").tobytes())
            fh.write(tri.astype("<f4").tobytes())
            fh.write(b"\x00\x00")


def hollow_tube_tris(outer=10.0, inner=4.0, h=5.0):
    """外方内方通孔管：切片应得到 2 个闭环且面积为 outer²-inner²。"""
    o = [(0, 0), (outer, 0), (outer, outer), (0, outer)]
    m = (outer - inner) / 2.0
    i = [(m, m), (m + inner, m), (m + inner, m + inner), (m, m + inner)]
    tris = []

    def quad(a, b, c, d):
        tris.append((a, b, c))
        tris.append((a, c, d))

    z0, z1 = 0.0, h
    for k in range(4):
        k2 = (k + 1) % 4
        ox0, oy0 = o[k]
        ox1, oy1 = o[k2]
        ix0, iy0 = i[k]
        ix1, iy1 = i[k2]
        # 外面（朝外）/ 内面（朝内）/ 顶底环形面
        quad((ox0, oy0, z0), (ox1, oy1, z0), (ox1, oy1, z1), (ox0, oy0, z1))
        quad((ix1, iy1, z0), (ix0, iy0, z0), (ix0, iy0, z1), (ix1, iy1, z1))
        quad((ox0, oy0, z0), (ix0, iy0, z0), (ix1, iy1, z0), (ox1, oy1, z0))
        quad((ox0, oy0, z1), (ox1, oy1, z1), (ix1, iy1, z1), (ix0, iy0, z1))
    return np.asarray(tris, dtype=float)


def make_3mf(path, tris_box_small_name="bbox_part"):
    """最简 3MF：根模型 components 引用外部 model（production 扩展），build 带平移。"""
    # 小盒 2x3x4，经 component 平移 (10,0,0) + build 平移 (0,20,0) → bbox [10,20,0]..[12,23,4]
    v = [(0, 0, 0), (2, 0, 0), (2, 3, 0), (0, 3, 0), (0, 0, 4), (2, 0, 4), (2, 3, 4), (0, 3, 4)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    vxml = "".join('<vertex x="%s" y="%s" z="%s"/>' % t for t in v)
    txml = "".join('<triangle v1="%d" v2="%d" v3="%d"/>' % f for f in faces)
    sub = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
           'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">'
           '<resources><object id="1" type="model"><mesh><vertices>%s</vertices><triangles>%s</triangles>'
           '</mesh></object></resources></model>') % (vxml, txml)
    root = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
            'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">'
            '<resources><object id="2" type="model"><components>'
            '<component p:path="/3D/Objects/object_1.model" objectid="1" transform="1 0 0 0 1 0 0 0 1 10 0 0"/>'
            '</components></object></resources>'
            '<build><item objectid="2" transform="1 0 0 0 1 0 0 0 1 0 20 0"/></build></model>')
    settings = ('<?xml version="1.0" encoding="UTF-8"?><config><object id="2">'
                '<metadata key="name" value="%s"/></object></config>') % tris_box_small_name
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        z.writestr("3D/3dmodel.model", root)
        z.writestr("3D/Objects/object_1.model", sub)
        z.writestr("Metadata/model_settings.config", settings)


def main():
    tmp = tempfile.mkdtemp(prefix="sw_forge_ref_reg_")
    try:
        # 1. 基础几何
        solid = box_tris(10, 20, 30)
        st = ra.mesh_stats(solid)
        assert abs(st["volumeMm3"] - 6000.0) < 1e-4, st
        assert abs(st["areaMm2"] - 2200.0) < 1e-4, st
        assert st["watertight"] is True
        assert abs(ra.slice_triangles(solid, "z", 15.0)["areaMm2"] - 200.0) < 1e-3
        assert abs(ra.slice_triangles(solid, "x", 5.0)["areaMm2"] - 600.0) < 1e-3
        tube = hollow_tube_tris(10.0, 4.0, 5.0)
        sl = ra.slice_triangles(tube, "z", 2.5)
        assert abs(sl["areaMm2"] - 84.0) < 1e-3, sl["areaMm2"]
        assert sl["closedLoopCount"] == 2, sl["closedLoopCount"]

        # 2. 投影/高度/对比
        c = ra.compare_meshes(solid, solid, step_mm=1.0)
        assert c["metrics"]["silhouette_top"]["iou"] == 1.0
        lower = box_tris(10, 20, 20)
        c2 = ra.compare_meshes(solid, lower, views=["top", "front"], step_mm=1.0)
        assert abs(c2["metrics"]["silhouette_front"]["iou"] - 2.0 / 3.0) < 0.03
        hm = c2["metrics"]["height_top"]
        assert abs(hm["p95AbsDzMm"] - 10.0) < 1e-3, hm
        assert c2["metrics"]["bbox"]["maxDeltaSizeMm"] == 10.0

        # 3. 3MF production 扩展 + 元数据名称
        p3 = os.path.join(tmp, "part.3mf")
        make_3mf(p3, "demo_part.stl")
        loaded = ra.load_mesh_components(p3)
        assert len(loaded["components"]) == 1
        comp = loaded["components"][0]
        s3 = ra.mesh_stats(comp["triangles"])
        assert s3["bboxMin"] == [10.0, 20.0, 0.0], s3["bboxMin"]
        assert s3["bboxMax"] == [12.0, 23.0, 4.0], s3["bboxMax"]
        assert "demo_part" in comp["name"], comp["name"]

        # 4. mesh_* ops
        stl_solid = os.path.join(tmp, "solid.stl")
        stl_lower = os.path.join(tmp, "lower.stl")
        write_binary_stl(stl_solid, solid)
        write_binary_stl(stl_lower, lower)
        r = rev.mesh_components({"path": stl_solid})
        assert r["ok"] and r["components"][0]["triangles"] == 12
        r2 = rev.mesh_slice({"path": stl_solid, "axis": "z", "values": [10, 20],
                             "outPng": os.path.join(tmp, "slices.png")})
        assert len(r2["slices"]) == 2 and os.path.isfile(r2["artifacts"][0])
        r3 = rev.mesh_views({"path": stl_solid, "outDir": os.path.join(tmp, "views")})
        assert len(r3["artifacts"]) == 3
        r4 = rev.mesh_shape_compare({"targetPath": stl_solid, "referencePath": stl_lower,
                                     "stepMm": 1.0, "outPng": os.path.join(tmp, "diff.png")})
        assert r4["result"]["metrics"]["silhouette_top"]["iou"] == 1.0
        assert os.path.isfile(r4["result"]["artifacts"][0])

        # 5. reference_check 通用参考集 + 软策略
        img = os.path.join(tmp, "ref.png")
        from PIL import Image, ImageDraw
        Image.new("RGB", (32, 24), "white").save(img)
        doc = os.path.join(tmp, "requirements.txt")
        with open(doc, "w", encoding="utf-8") as fh:
            fh.write("reference requirement demo\n")
        cad = os.path.join(tmp, "drawing.step")
        with open(cad, "w", encoding="utf-8") as fh:
            fh.write("ISO-10303-21;\nEND-ISO-10303-21;\n")
        out_dir = os.path.join(tmp, "report_soft")
        r5 = refop.reference_check({
            "target": stl_solid,
            "references": [
                {"id": "mesh_ref", "path": stl_lower},
                {"id": "img_ref", "path": img},
                {"id": "doc_ref", "path": doc},
                {"id": "cad_ref", "path": cad},
            ],
            "options": {"stepMm": 1.0},
            "outDir": out_dir,
        })
        rep = r5["report"]
        assert r5["ok"]
        assert r5["reportPath"] and os.path.isfile(r5["reportPath"])
        kinds = {x["id"]: x for x in rep["references"]}
        assert kinds["mesh_ref"]["status"] == "info"  # 未给阈值：只出量化证据
        assert kinds["img_ref"]["status"] == "unverified"
        assert kinds["doc_ref"]["status"] == "unverified"
        assert kinds["cad_ref"]["status"] == "unverified"
        assert kinds["mesh_ref"]["artifacts"] and os.path.isfile(kinds["mesh_ref"]["artifacts"][0])
        assert rep["overallStatus"] == "info" and rep["blocked"] is False
        with open(r5["reportPath"], "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        assert saved["overallStatus"] == "info"

        # 阈值软配置：显式设阈值才判 fail；blocking 只做报告字段，不抛异常
        r6 = refop.reference_check({
            "target": stl_solid,
            "references": [{"path": stl_lower}, {"path": img}],
            "options": {"stepMm": 1.0},
            "policy": {"thresholds": {"iouMin": 0.99, "heightP95MaxMm": 1.0, "bboxDeltaMaxMm": 1.0},
                       "blocking": True},
            "outDir": os.path.join(tmp, "report_strict"),
        })
        assert r6["ok"] and r6["overallStatus"] == "fail"
        assert r6["blocked"] is True  # 仅报告字段，仍返回完整 evidence
        assert r6["report"]["references"][0]["status"] == "fail"

        # 6. ref_trace 参数化轮廓拟合（T4）：基元 + 孔洞层级 + 旧字段兼容
        trace_dir = os.path.join(tmp, "trace")
        os.makedirs(trace_dir, exist_ok=True)

        def trace_case(name, draw, size=(360, 260), **extra):
            im = Image.new("L", size, 0)
            draw(ImageDraw.Draw(im))
            path = os.path.join(trace_dir, name + ".png")
            im.save(path)
            args = {"image": path, "mode": "threshold", "threshold": 128,
                    "polarity": "bright", "scale": {"mm_per_px": 1.0}}
            args.update(extra)
            return opsref.ref_trace(args)

        # 圆 + 旧字段/out/preview 兼容
        out_json = os.path.join(trace_dir, "circle.json")
        prev_png = os.path.join(trace_dir, "circle_preview.png")
        rc = trace_case("circle", lambda d: d.ellipse([80, 60, 180, 160], fill=255),
                        out=out_json, preview_out=prev_png)
        assert rc["contour_count"] == 1 and rc["contour_roles"] == ["outer"]
        assert rc["points"] and rc["contours"][0]["points_mm"]
        assert rc["contours"][0]["point_count"] > 0
        assert os.path.isfile(out_json) and os.path.isfile(prev_png)
        with open(out_json, "r", encoding="utf-8") as fh:
            saved_pts = json.load(fh)
        assert isinstance(saved_pts, list) and len(saved_pts) == rc["contours"][0]["point_count"]
        fc = rc["features"][0]
        assert fc["role"] == "outer" and fc["type"] == "circle", fc
        assert abs(fc["d"] - 100.0) <= 1.0 and abs(fc["r"] - 50.0) <= 0.5, fc
        assert fc["fit"]["rms_px"] <= 1.0 and fc["fit"]["max_px"] > 0, fc

        # 矩形
        rr = trace_case("rect", lambda d: d.rectangle([60, 70, 260, 170], fill=255))
        fr = rr["features"][0]
        assert fr["type"] == "rect" and fr["r"] == 0.0, fr
        assert abs(fr["w"] - 200.0) <= 1.0 and abs(fr["h"] - 100.0) <= 1.0, fr
        assert abs(fr["angle"]) <= 0.5, fr

        # 圆角矩形
        rg = trace_case("roundrect", lambda d: d.rounded_rectangle(
            [70, 80, 270, 180], radius=15, fill=255))
        fg = rg["features"][0]
        assert fg["type"] == "rect", fg
        assert abs(fg["w"] - 200.0) <= 1.0 and abs(fg["h"] - 100.0) <= 1.0, fg
        assert abs(fg["r"] - 15.0) <= 1.0, fg

        # 长圆槽
        rs = trace_case("slot", lambda d: d.rounded_rectangle(
            [60, 90, 260, 150], radius=30, fill=255))
        fs = rs["features"][0]
        assert fs["type"] == "slot", fs
        assert abs(fs["length"] - 200.0) <= 1.0 and abs(fs["width"] - 60.0) <= 1.0, fs
        assert abs(fs["r"] - 30.0) <= 1.0 and abs(fs["angle"]) <= 0.5, fs

        # 多边形（L 形凹多边形兜底）
        rp = trace_case("poly", lambda d: d.polygon(
            [(60, 60), (200, 60), (200, 110), (130, 110), (130, 200), (60, 200)], fill=255))
        fp = rp["features"][0]
        assert fp["type"] == "poly" and len(fp["points"]) >= 3, fp
        assert fp["fit"]["rms_px"] >= 0 and fp["fit"]["max_px"] >= 0

        # 带两个内孔的板件：outer + 2 holes，孔径/孔位尺寸与父子关系
        def draw_plate(d):
            d.rectangle([60, 60, 340, 240], fill=255)
            d.ellipse([110, 100, 160, 150], fill=0)
            d.rectangle([240, 140, 290, 190], fill=0)

        rpl = trace_case("plate", draw_plate)
        assert rpl["contour_count"] == 1
        assert rpl["contour_roles"] == ["outer", "hole", "hole"], rpl["contour_roles"]
        f_out = rpl["features"][0]
        holes = [f for f in rpl["features"] if f["role"] == "hole"]
        assert f_out["type"] == "rect" and len(holes) == 2
        assert all(h["parent_id"] == f_out["id"] for h in holes)
        by_type = {h["type"]: h for h in holes}
        assert set(by_type) == {"circle", "rect"}, holes
        assert abs(by_type["circle"]["d"] - 50.0) <= 1.0, by_type["circle"]
        assert abs(by_type["rect"]["w"] - 50.0) <= 1.0 and \
            abs(by_type["rect"]["h"] - 50.0) <= 1.0, by_type["rect"]
        assert all(h["contour_id"] == 0 for h in rpl["features"])

        # 7. T5/T6：quad 透视校正 + span 标定 + plan/plan_out 中间层
        import hashlib
        plan_out = os.path.join(trace_dir, "quad_plan.json")
        quad_img = Image.new("L", (1200, 900), 0)
        ImageDraw.Draw(quad_img).polygon(
            [(200, 150), (1000, 120), (1050, 700), (120, 760)], fill=255)
        quad_path = os.path.join(trace_dir, "quad.png")
        quad_img.save(quad_path)
        rq = opsref.ref_trace({
            "image": quad_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright",
            "quad": [200, 150, 1000, 120, 1050, 700, 120, 760],
            "face_size_mm": [100, 60], "plan_out": plan_out,
        })
        cal = rq["calibration"]
        assert cal["mode"] == "quad" and cal["pixel_space"] == "rectified", cal
        assert cal["quad_px"] == [200.0, 150.0, 1000.0, 120.0,
                                  1050.0, 700.0, 120.0, 760.0], cal
        assert cal["face_size_mm"] == [100.0, 60.0], cal
        assert rq["pixel_space"] == "rectified"
        assert cal["rectified_size_px"] and max(cal["rectified_size_px"]) >= 1200, cal
        qbb = rq["contours"][0]["bbox_mm"]
        assert abs((qbb[2] - qbb[0]) - 100.0) <= 0.5, qbb
        assert abs((qbb[3] - qbb[1]) - 60.0) <= 0.5, qbb
        qf = rq["features"][0]
        assert abs(qf["w"] - 100.0) <= 0.5 and abs(qf["h"] - 60.0) <= 0.5, qf

        plan = rq["plan"]
        for key in ("schema", "version", "units", "mode", "source", "calibration",
                    "params", "assumptions", "unknowns", "features"):
            assert key in plan, key
        assert plan["schema"] == "sw-forge.ref-plan.v1" and plan["units"] == "mm"
        assert plan["mode"] == "dimensioned"
        assert plan["source"]["size_px"] == [1200, 900]
        with open(quad_path, "rb") as fh:
            expect_sha = hashlib.sha256(fh.read()).hexdigest()
        assert plan["source"]["sha256"] == expect_sha
        assert plan["calibration"] == cal
        assert plan["params"]["Scale"]["source"] == "given", plan["params"]
        assert abs(plan["params"]["Scale"]["value"] - 100.0 / 1800.0) < 1e-9
        assert plan["params"]["Ref"]["value"] == 100.0 and \
            plan["params"]["Ref"]["source"] == "given", plan["params"]
        assert not any("未提供 scale/span/quad" in s for s in plan["assumptions"])
        assert any("厚度" in s for s in plan["unknowns"])
        assert len(plan["features"]) == len(rq["features"])
        assert os.path.isfile(plan_out)
        with open(plan_out, "r", encoding="utf-8") as fh:
            saved_plan = json.load(fh)
        assert saved_plan["schema"] == "sw-forge.ref-plan.v1"
        assert saved_plan["source"]["sha256"] == expect_sha
        # T14：尺寸账本（四类）与 marker-only 并入 T6 plan，不另起 schema
        assert "dimension_ledger" in plan and "marker_only" in plan, plan.keys()
        ls = plan["dimension_ledger_summary"]
        assert set(ls) == {"exact", "inferred", "designer-choice", "unsupported"}, ls
        assert ls["exact"] >= 1 and ls["inferred"] >= 1 and ls["unsupported"] >= 1, ls
        assert any(r["classification"] == "exact" and r["measure"] == "Scale"
                   for r in plan["dimension_ledger"]), plan["dimension_ledger"][:3]
        assert any(r["classification"] == "inferred" and r.get("feature_id") == 0
                   for r in plan["dimension_ledger"]), plan["dimension_ledger"]
        assert plan["marker_only"] and all(
            m["status"] == "marker_only" and m["executed"] is False
            for m in plan["marker_only"]), plan["marker_only"]
        assert saved_plan["dimension_ledger"] == plan["dimension_ledger"]

        # span 标定别名（五元数组） + plan 来源标签
        span_im = Image.new("L", (400, 300), 0)
        ImageDraw.Draw(span_im).rectangle([80, 80, 280, 180], fill=255)
        span_path = os.path.join(trace_dir, "span.png")
        span_im.save(span_path)
        rspan = opsref.ref_trace({
            "image": span_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright", "span": [0, 0, 100, 0, 50],
        })
        assert rspan["calibration"]["mode"] == "span"
        assert rspan["calibration"]["pixel_space"] == "original"
        sf = rspan["features"][0]
        assert abs(sf["w"] - 100.0) <= 1.0 and abs(sf["h"] - 50.0) <= 1.0, sf
        assert rspan["plan"]["mode"] == "dimensioned"
        assert rspan["plan"]["params"]["Scale"]["source"] == "given"
        assert rspan["plan"]["params"]["Ref"]["value"] == 50.0
        assert rspan["plan"]["params"]["Ref"]["source"] == "given"

        # 无标定（默认）→ reference 模式，Scale assumed + 假设 + 厚度未知
        rnone = opsref.ref_trace({
            "image": span_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright",
        })
        pnone = rnone["plan"]
        assert rnone["calibration"]["mode"] == "none"
        assert rnone["calibration"]["pixel_space"] == "original"
        assert pnone["mode"] == "reference"
        assert pnone["params"]["Scale"]["source"] == "assumed"
        assert abs(pnone["params"]["Scale"]["value"] - 1.0) < 1e-12
        assert any("未提供 scale/span/quad" in s for s in pnone["assumptions"])
        assert any("厚度" in s for s in pnone["unknowns"])
        assert pnone["features"][0]["type"] == "rect"

        # 8. T7 patterns：4 孔板 grid / 6 孔法兰 polar / 扰动超差退化为独立孔
        grid_im = Image.new("L", (500, 400), 0)
        gd = ImageDraw.Draw(grid_im)
        gd.rectangle([40, 40, 460, 360], fill=255)
        for cx, cy in [(140, 120), (360, 120), (140, 280), (360, 280)]:
            gd.ellipse([cx - 12, cy - 12, cx + 12, cy + 12], fill=0)
        grid_path = os.path.join(trace_dir, "patterns_grid.png")
        grid_im.save(grid_path)
        rgrid = opsref.ref_trace({
            "image": grid_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.5},
            "patterns": True,
        })
        gp = rgrid["patterns"]
        assert len(gp) == 1 and gp[0]["kind"] == "grid", gp
        assert gp[0]["nx"] == 2 and gp[0]["ny"] == 2, gp[0]
        assert abs(gp[0]["dx"] - 110.0) <= 1.0 and abs(gp[0]["dy"] - 80.0) <= 1.0, gp[0]
        assert abs(gp[0]["d"] - 12.0) <= 1.0, gp[0]
        gholes = [h for h in rgrid["features"] if h["role"] == "hole"]
        assert len(gholes) == 4 and all(h.get("pattern", {}).get("kind") == "grid" for h in gholes)
        # T14：孔组作为 designer-choice 账本行；四类账本在带 pattern 的 plan 中齐全
        lgs = rgrid["plan"]["dimension_ledger_summary"]
        assert all(lgs[k] > 0 for k in ("exact", "inferred", "designer-choice", "unsupported")), lgs
        assert any(r["classification"] == "designer-choice"
                   and r["measure"] == "grid_hole_pattern"
                   for r in rgrid["plan"]["dimension_ledger"]), rgrid["plan"]["dimension_ledger"]
        assert set(gp[0]["hole_ids"]) == {h["id"] for h in gholes}
        assert any("patterns=true" in s for s in rgrid["plan"]["assumptions"])
        assert rgrid["plan"]["patterns"] == gp

        # 不传 patterns：不出现 patterns/pattern 字段，旧调用行为不变
        rgrid_plain = opsref.ref_trace({
            "image": grid_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.5},
        })
        assert "patterns" not in rgrid_plain and "patterns" not in rgrid_plain["plan"]
        assert all("pattern" not in h for h in rgrid_plain["features"])

        # 6 孔圆周均布 → polar
        flange_im = Image.new("L", (400, 400), 0)
        fd = ImageDraw.Draw(flange_im)
        fd.ellipse([40, 40, 360, 360], fill=255)
        for k in range(6):
            ang = k * math.pi / 3.0
            cx = 200 + 110 * math.cos(ang)
            cy = 200 + 110 * math.sin(ang)
            fd.ellipse([cx - 15, cy - 15, cx + 15, cy + 15], fill=0)
        flange_path = os.path.join(trace_dir, "patterns_flange.png")
        flange_im.save(flange_path)
        rfl = opsref.ref_trace({
            "image": flange_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.5},
            "patterns": True,
        })
        fp = rfl["patterns"]
        assert len(fp) == 1 and fp[0]["kind"] == "polar", fp
        assert fp[0]["count"] == 6 and abs(fp[0]["radius"] - 55.0) <= 1.5, fp[0]
        assert abs(fp[0]["start"]) <= 1.0, fp[0]
        assert len([h for h in rfl["features"] if h["role"] == "hole"]) == 6
        assert set(fp[0]["hole_ids"]) == {h["id"] for h in rfl["features"] if h["role"] == "hole"}

        # 扰动一孔超过容差 → 放弃推断，保留全部独立孔
        bad_im = Image.new("L", (500, 400), 0)
        bd = ImageDraw.Draw(bad_im)
        bd.rectangle([40, 40, 460, 360], fill=255)
        for cx, cy in [(140, 120), (360, 120), (140, 280), (360, 300)]:
            bd.ellipse([cx - 12, cy - 12, cx + 12, cy + 12], fill=0)
        bad_path = os.path.join(trace_dir, "patterns_bad.png")
        bad_im.save(bad_path)
        rbad = opsref.ref_trace({
            "image": bad_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.5},
            "patterns": True,
        })
        assert rbad["patterns"] == [], rbad["patterns"]
        bholes = [h for h in rbad["features"] if h["role"] == "hole"]
        assert len(bholes) == 4 and all("pattern" not in h for h in bholes)

        # 9. T8 mode=turn：阶梯轴侧影 → 回转截面 section_mm + turning + bore_mm
        shaft_im = Image.new("L", (480, 280), 0)
        sd = ImageDraw.Draw(shaft_im)
        sd.rectangle([40, 70, 159, 190], fill=255)   # 半径 60 px ≈ 6.0 mm
        sd.rectangle([160, 85, 279, 175], fill=255)  # 半径 45 px ≈ 4.5 mm
        sd.rectangle([280, 100, 399, 160], fill=255)  # 半径 30 px ≈ 3.0 mm
        shaft_path = os.path.join(trace_dir, "turn_shaft.png")
        shaft_im.save(shaft_path)
        turn_out = os.path.join(trace_dir, "turn_section.json")
        turn_plan_out = os.path.join(trace_dir, "turn_plan.json")
        turn_report_out = os.path.join(trace_dir, "turn_report.json")
        rshaft = opsref.ref_trace({
            "image": shaft_path, "mode": "turn", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.1},
            "out": turn_out, "plan_out": turn_plan_out, "report_out": turn_report_out,
        })
        sec = rshaft["section_mm"]
        assert rshaft["mode"] == "turn"
        assert len(sec) == 6 and abs(sec[0][0] + 18.0) <= 0.2 and abs(sec[-1][0] - 18.0) <= 0.2, sec
        assert abs(sec[0][1] - 6.0) <= 0.2 and abs(sec[1][1] - 6.0) <= 0.2, sec
        assert any(abs(p[0] + 6.0) <= 0.2 and abs(p[1] - 4.5) <= 0.2 for p in sec), sec
        assert any(abs(p[0] - 6.0) <= 0.2 and abs(p[1] - 3.0) <= 0.2 for p in sec), sec
        assert all(abs(p[0]) <= 18.2 for p in sec) and all(p[1] > 0 for p in sec)
        assert [p[0] for p in sec] == sorted(p[0] for p in sec)
        tinfo = rshaft["turning"]
        assert tinfo["axis"] == "x" and tinfo["bore_mm"] is None, tinfo
        assert abs(tinfo["length_mm"] - 36.0) <= 0.2, tinfo
        assert abs(tinfo["max_radius_mm"] - 6.0) <= 0.2 and abs(tinfo["min_radius_mm"] - 3.0) <= 0.2, tinfo
        assert tinfo["symmetry_max_px"] <= 3.0 and tinfo["symmetry_mean_px"] <= 1.0, tinfo
        ft = rshaft["features"][0]
        assert ft["type"] == "revolve_section" and ft["points"] == sec, ft
        assert rshaft["contour_count"] == 1 and rshaft["point_count"] == len(sec)
        tplan = rshaft["plan"]
        assert tplan["mode"] == "dimensioned" and tplan["params"]["Scale"]["source"] == "given"
        assert "Bore" not in tplan["params"]
        assert tplan["features"][0]["type"] == "revolve_section" and tplan["features"][0]["points"] == sec
        assert any("实心" in s for s in tplan["assumptions"])
        assert os.path.isfile(turn_out) and os.path.isfile(turn_plan_out)
        with open(turn_out, "r", encoding="utf-8") as fh:
            assert json.load(fh) == sec
        with open(turn_plan_out, "r", encoding="utf-8") as fh:
            assert json.load(fh)["features"][0]["type"] == "revolve_section"
        assert rshaft["report_out"] == turn_report_out and os.path.isfile(turn_report_out)
        with open(shaft_path, "rb") as fh:
            shaft_sha = hashlib.sha256(fh.read()).hexdigest()
        with open(turn_report_out, "r", encoding="utf-8") as fh:
            tr = json.load(fh)
        assert set(tr.keys()) == {"source_sha256", "calibration", "plan",
                                  "features", "assumptions", "warnings"}, tr.keys()
        assert tr["source_sha256"] == shaft_sha and tr["plan"]["source"]["sha256"] == shaft_sha
        assert tr["calibration"] == rshaft["calibration"] and tr["features"] == rshaft["features"]
        assert tr["assumptions"] == rshaft["plan"]["assumptions"]
        assert isinstance(tr["warnings"], list)

        # turn:true 等价于 mode=turn
        rshaft2 = opsref.ref_trace({
            "image": shaft_path, "turn": True, "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.1},
        })
        assert rshaft2["mode"] == "turn" and rshaft2["section_mm"] == sec

        # bore_mm：写入 plan.params.Bore(given)，section 两端补到 bore/2
        rbore = opsref.ref_trace({
            "image": shaft_path, "mode": "turn", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.1}, "bore_mm": 4.0,
        })
        bsec = rbore["section_mm"]
        assert bsec[0] == [-18.0, 2.0] and bsec[-1] == [18.0, 2.0], bsec
        assert rbore["turning"]["bore_mm"] == 4.0
        borep = rbore["plan"]["params"]["Bore"]
        assert borep["value"] == 4.0 and borep["source"] == "given", borep
        assert any("bore_mm=4.000" in s for s in rbore["plan"]["assumptions"])

        def expect_turn_bad(im, extra, why):
            path = os.path.join(trace_dir, "turn_bad_%s.png" % why)
            im.save(path)
            args = {"image": path, "mode": "turn", "threshold": 128,
                    "polarity": "bright", "scale": {"mm_per_px": 0.1}}
            args.update(extra)
            try:
                opsref.ref_trace(args)
            except Exception as exc:  # noqa: BLE001
                assert "BAD_REQUEST" in str(exc), (why, str(exc))
                return
            raise AssertionError("应拒绝：" + why)

        # 不对称：第二段整体下移
        asym_im = Image.new("L", (480, 280), 0)
        ad = ImageDraw.Draw(asym_im)
        ad.rectangle([40, 70, 159, 190], fill=255)
        ad.rectangle([160, 95, 279, 185], fill=255)
        ad.rectangle([280, 100, 399, 160], fill=255)
        expect_turn_bad(asym_im, {}, "asymmetric")

        # 内孔/空洞
        hole_im = shaft_im.copy()
        ImageDraw.Draw(hole_im).rectangle([200, 120, 220, 140], fill=0)
        expect_turn_bad(hole_im, {}, "hole")

        # 通孔大于最小外径
        expect_turn_bad(shaft_im, {"bore_mm": 7.0}, "bore_big")

        # turn 与 patterns 互斥
        expect_turn_bad(shaft_im, {"patterns": True}, "patterns_conflict")

        # 10. T9 拟合诊断叠图 + report_out（平面：rect + 槽 + 2 圆孔）
        t9_im = Image.new("L", (520, 380), 0)
        td = ImageDraw.Draw(t9_im)
        td.rectangle([50, 50, 470, 330], fill=255)
        td.ellipse([110, 110, 160, 160], fill=0)
        td.ellipse([360, 110, 410, 160], fill=0)
        td.rounded_rectangle([170, 200, 350, 260], radius=30, fill=0)
        t9_path = os.path.join(trace_dir, "diag_plate.png")
        t9_im.save(t9_path)
        t9_out = os.path.join(trace_dir, "diag_out.json")
        t9_plan_out = os.path.join(trace_dir, "diag_plan.json")
        t9_preview = os.path.join(trace_dir, "diag_preview.png")
        t9_report = os.path.join(trace_dir, "diag_report.json")
        r9 = opsref.ref_trace({
            "image": t9_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.5},
            "out": t9_out, "plan_out": t9_plan_out,
            "preview_out": t9_preview, "report_out": t9_report,
        })
        assert r9["report_out"] == t9_report and os.path.isfile(t9_report)
        assert r9["preview"] == t9_preview and os.path.isfile(t9_preview)
        assert {f["type"] for f in r9["features"]} >= {"rect", "slot", "circle"}, r9["features"]
        assert all("fit" in f and "rms_px" in f["fit"] and "max_px" in f["fit"]
                   for f in r9["features"])
        # out 仍只写点列，不承载 report
        with open(t9_out, "r", encoding="utf-8") as fh:
            t9_points = json.load(fh)
        assert isinstance(t9_points, list) and t9_points and isinstance(t9_points[0], list)
        # report 绑定源图哈希，字段齐全且与回包一致
        with open(t9_path, "rb") as fh:
            t9_sha = hashlib.sha256(fh.read()).hexdigest()
        with open(t9_report, "r", encoding="utf-8") as fh:
            t9_rep = json.load(fh)
        assert list(t9_rep.keys()) == ["source_sha256", "calibration", "plan",
                                       "features", "assumptions", "warnings"]
        assert t9_rep["source_sha256"] == t9_sha
        assert t9_rep["plan"]["source"]["sha256"] == t9_sha
        assert t9_rep["calibration"] == r9["calibration"]
        assert t9_rep["plan"] == r9["plan"]
        assert t9_rep["features"] == r9["features"]
        assert t9_rep["assumptions"] == r9["plan"]["assumptions"]
        assert isinstance(t9_rep["warnings"], list)
        # 预览 PNG 可读且保留分色（非灰度）
        from PIL import Image as _Img
        with _Img.open(t9_preview) as pv:
            assert pv.format == "PNG" and pv.size[0] > 100 and pv.size[1] > 100, pv.size
            rgb = pv.convert("RGB")
            arr9 = np.asarray(rgb)
            colored = int(np.count_nonzero(
                (arr9[..., 0] != arr9[..., 1]) | (arr9[..., 1] != arr9[..., 2])))
        assert colored > 200, colored
        # 旧 preview_out 调用（不传 report_out）不破
        t9_legacy = os.path.join(trace_dir, "diag_legacy_preview.png")
        r9l = opsref.ref_trace({
            "image": t9_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.5},
            "preview_out": t9_legacy,
        })
        assert r9l["preview"] == t9_legacy and os.path.isfile(t9_legacy)
        assert r9l["report_out"] is None
        # patterns=true 但无孔组 → warnings 记录退化
        t9_bad = os.path.join(trace_dir, "diag_patterns_warn.json")
        r9w = opsref.ref_trace({
            "image": bad_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.5},
            "patterns": True, "report_out": t9_bad,
        })
        assert r9w["patterns"] == []
        with open(t9_bad, "r", encoding="utf-8") as fh:
            t9_warn = json.load(fh)
        assert any("patterns" in w for w in t9_warn["warnings"]), t9_warn["warnings"]

        # 非法 quad：倒序、非凸、缺 face_size、与 crop/scale 并用均拒绝
        base_bad = {"image": quad_path, "mode": "threshold", "threshold": 128,
                    "polarity": "bright"}

        def expect_bad(extra, why):
            args = dict(base_bad)
            args.update(extra)
            try:
                opsref.ref_trace(args)
            except Exception as exc:  # noqa: BLE001
                assert "BAD_REQUEST" in str(exc), (why, str(exc))
                return
            raise AssertionError("应报 BAD_REQUEST：" + why)

        expect_bad({"quad": [120, 760, 1050, 700, 1000, 120, 200, 150],
                    "face_size_mm": [100, 60]}, "四角倒序")
        expect_bad({"quad": [200, 150, 1000, 120, 1050, 700, 750, 323],
                    "face_size_mm": [100, 60]}, "非凸四边形")
        expect_bad({"quad": [200, 150, 1000, 120, 1050, 700, 120, 760]},
                   "缺 face_size_mm")
        expect_bad({"quad": [200, 150, 1000, 120, 1050, 700, 120, 760],
                    "face_size_mm": [100, 60], "crop": [0, 0, 300, 300]},
                   "quad+crop")
        expect_bad({"quad": [200, 150, 1000, 120, 1050, 700, 120, 760],
                    "face_size_mm": [100, 60], "scale": 0.1}, "quad+scale")

        # 10. T14：能力预检 / 纯文本诚实降级 / 开工卡可选 capabilities
        caps = vg.normalize_capabilities({
            "vision": "no", "sw_bridge": True, "shell": "false",
            "reviewer": "vision-reviewer",
        })
        assert caps["vision"] == "no" and caps["shell"] is False, caps
        assert vg.normalize_capabilities({"vision": "yes"})["vision"] == "yes"
        assert vg.normalize_capabilities({"vision": "delegated"})["vision"] == "delegated"
        clean, split_caps = vg.split_capabilities({
            "image": "plate.png", "capabilities": {"vision": "no"},
        })
        assert "capabilities" not in clean and split_caps["vision"] == "no"
        try:
            vg.split_capabilities({"capabilities": {"vision": "maybe"}})
            raise AssertionError("vision=maybe 应报 BAD_REQUEST")
        except vg.VisionError as exc:
            assert exc.code == "BAD_REQUEST" and "vision" in str(exc), str(exc)

        # 纯文本声明 vision=no + 看图任务 → 明确阻断并给出索要尺寸表/委托话术
        vp_no = vg.evaluate(
            "build", {"doc": "Part1", "steps": [{"op": "extrude", "sketch": "Sketch1"}]},
            {"vision": "no"}, {"references": ["plate.png"]})
        assert vp_no["status"] == "needs_vision" and vp_no["blocked"] is True
        assert vp_no["allowed"] is False and "尺寸表" in vp_no["message"], vp_no
        assert vg.evaluate(
            "build", {"doc": "Part1", "reference_image": "plate.pdf"}, {"vision": "no"}
        )["blocked"] is True
        # 多模态 / 显式委托 reviewer 可正常进入建模
        vp_yes = vg.evaluate(
            "build", {"doc": "Part1"}, {"vision": "yes"}, {"references": ["plate.png"]})
        assert vp_yes["status"] == "ready" and vp_yes["allowed"] is True
        vp_del = vg.evaluate(
            "build", {"doc": "Part1"},
            {"vision": "delegated", "reviewer": "vision-reviewer"},
            {"references": ["plate.png"]})
        assert vp_del["status"] == "delegated" and vp_del["allowed"] is True
        assert "warning" not in vp_del, vp_del
        vp_del_warn = vg.evaluate(
            "build", {"doc": "Part1"}, {"vision": "delegated"},
            {"references": ["plate.png"]})
        assert vp_del_warn["allowed"] is True and "reviewer" in vp_del_warn["warning"]
        # 缺省不阻塞老任务：无图 → not_applicable；有图但未声明 → allowed + warning
        assert vg.evaluate("build", {"doc": "Part1", "steps": []}, None)["status"] == "not_applicable"
        vp_unknown = vg.evaluate("build", {"doc": "Part1"}, None, {"references": ["plate.png"]})
        assert vp_unknown["status"] == "unknown" and vp_unknown["allowed"] is True
        assert "warning" in vp_unknown
        # 开工卡内嵌 capabilities 同样生效
        assert vg.evaluate(
            "build", {"doc": "Part1"}, None,
            {"references": ["plate.png"], "capabilities": {"vision": "no"}}
        )["blocked"] is True
        # ref_trace 等离线视觉工具允许纯文本模型委托使用（不要求模型直接看图）
        assert vg.evaluate("ref_trace", {"image": "plate.png"}, {"vision": "no"})["status"] == "delegated"
        # 真实 run_op 入口：capabilities 被剥离不进 handler，回包挂 visionPreflight
        e2e = forge_server.run_op({"ref_trace": opsref.ref_trace}, "ref_trace", {
            "image": span_path, "mode": "threshold", "threshold": 128,
            "polarity": "bright", "scale": {"mm_per_px": 0.5},
            "capabilities": {"vision": "no", "sw_bridge": False, "shell": True},
        })
        assert e2e.get("ok") is True, e2e
        evp = e2e["data"].get("visionPreflight") or {}
        assert evp.get("status") == "delegated" and evp.get("vision") == "no", evp
        assert evp.get("imageRefs") == [span_path], evp
        assert e2e["data"]["plan"]["dimension_ledger_summary"]["exact"] >= 1
        # 写 op 的预检阻断：NEEDS_VISION + 结构化 data.visionPreflight
        try:
            forge_server._vision_preflight(
                "build", {"doc": "Part1", "steps": [{"op": "extrude", "sketch": "Sketch1"}]},
                {"vision": "no"}, {"references": ["plate.png"]})
            raise AssertionError("应报 NEEDS_VISION")
        except Exception as exc:  # noqa: BLE001
            assert "NEEDS_VISION" in str(exc), str(exc)
            assert exc.data["visionPreflight"]["status"] == "needs_vision", exc.data
        # 开工卡可选 capabilities 校验（非法值写问题，不破坏老卡）
        bad_card = os.path.join(trace_dir, "bad_caps_card.json")
        with open(bad_card, "w", encoding="utf-8") as fh:
            json.dump({"part": "p", "solidCount": 1, "features": ["F1"],
                       "capabilities": {"vision": "maybe"}}, fh)
        _, card_probs = work_card.load(bad_card)
        assert any("capabilities" in p for p in card_probs), card_probs
        good_card = os.path.join(trace_dir, "good_caps_card.json")
        with open(good_card, "w", encoding="utf-8") as fh:
            json.dump({"part": "p", "solidCount": 1, "features": ["F1"],
                       "capabilities": {"vision": "no"},
                       "references": ["plate.png"]}, fh)
        _, good_probs = work_card.load(good_card)
        assert good_probs == [], good_probs

        print("PASS: regression_ref_tools 全部通过（几何/3MF/切片/投影/四 op/"
              "ref_trace 基元拟合/T5 透视与标定/T6 plan/T7 孔组 patterns/"
              "T8 turn 回转截面/T9 诊断叠图与 report/通用参考核验/"
              "T14 视觉预检与尺寸账本）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()