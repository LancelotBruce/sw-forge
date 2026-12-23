# -*- coding: utf-8 -*-
"""离线回归：ref_analysis + mesh 逆向 ops + reference_check（不需要 SolidWorks）。

运行：
  python scripts/regression_ref_tools.py

覆盖：
  - STL/水箱/空心体切片面积、闭环数、体积、水密
  - 3MF production 扩展多文件 + component 矩阵变换 + 对象名元数据
  - 三视图轮廓 IoU、高度场差值、包围盒差
  - mesh_components / mesh_slice / mesh_views / mesh_shape_compare 四个 op
  - reference_check 通用参考集合（mesh/image/document/cad）与软阈值/不阻断语义
"""

import importlib.util
import json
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


def _load(name, rel):
    path = os.path.join(ROOT, rel)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rev = _load("reg_ops_reverse", r"packages\mesh\py\ops_reverse.py")
refop = _load("reg_ops_reference", r"packages\analysis\py\ops_reference.py")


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
        from PIL import Image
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
        print("PASS: regression_ref_tools 全部通过（几何/3MF/切片/投影/四 op/通用参考核验）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()