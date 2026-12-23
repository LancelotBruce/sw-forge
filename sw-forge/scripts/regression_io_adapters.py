# -*- coding: utf-8 -*-
"""外部格式适配器回归（可选依赖：本机 Blender / 运行中的 SolidWorks）。

覆盖：
- blender_convert：OBJ → FBX / BLEND → GLB，验证回执与离线回读；
- cad_to_mesh：STEP → STL（仅当本机 SW 运行且有 STEP 样本时），验证回读与临时文档关闭。
无对应依赖时打印 SKIP，不影响其它离线回归。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(REPO, "packages", "core", "py")
MESH = os.path.join(REPO, "packages", "mesh", "py")
for p in (CORE, MESH):
    if p not in sys.path:
        sys.path.insert(0, p)

import forge_server  # noqa: F401,E402  提供 sw_forge_runtime
import ops_reverse  # noqa: E402
import sw_com  # noqa: E402
import blender_mesh_io as bmio  # noqa: E402


def _write_sample_obj(path):
    text = """# tetra + quad pair sample
o tetra
v 0 0 0
v 10 0 0
v 0 10 0
v 0 0 10
f 1 3 2
f 1 4 3
f 1 2 4
f 2 3 4
o quad
v 20 0 0
v 30 0 0
v 30 10 0
v 20 10 0
f 5 6 7 8
"""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def test_blender(tmp):
    exe = bmio.find_blender()
    if not exe:
        print("SKIP blender_convert：本机未找到 Blender")
        return
    src = _write_sample_obj(os.path.join(tmp, "sample.obj"))
    fbx = os.path.join(tmp, "sample.fbx")
    r1 = ops_reverse.blender_convert({"path": src, "out": fbx})
    assert r1["ok"] and r1["receipt"]["bytes"] > 0 and r1["receipt"]["sha256"]
    assert r1["readback"] is None and r1["note"]
    assert os.path.isfile(fbx)
    glb = os.path.join(tmp, "from_fbx.glb")
    r2 = ops_reverse.blender_convert({"path": fbx, "out": glb})
    assert r2["ok"] and r2["readback"] and r2["readback"]["ok"]
    assert r2["readback"]["triangles"] > 0 and len(r2["readback"]["sizeMm"]) == 3
    # BLEND 导出/回导
    blend = os.path.join(tmp, "sample.blend")
    r3 = ops_reverse.blender_convert({"path": src, "out": blend})
    assert r3["ok"] and r3["receipt"]["bytes"] > 0
    glb2 = os.path.join(tmp, "from_blend.glb")
    r4 = ops_reverse.blender_convert({"path": blend, "out": glb2})
    assert r4["ok"] and r4["readback"]["ok"] and r4["readback"]["triangles"] > 0
    # unitScale：导出前整体缩放，回读尺寸应按比例变化
    glb_big = os.path.join(tmp, "scale_1.glb")
    glb_small = os.path.join(tmp, "scale_0001.glb")
    rb_big = ops_reverse.blender_convert({"path": src, "out": glb_big})
    rb_small = ops_reverse.blender_convert({"path": src, "out": glb_small, "unitScale": 0.001})
    ratio = rb_big["readback"]["sizeMm"][0] / rb_small["readback"]["sizeMm"][0]
    assert abs(ratio - 1000.0) < 2.0, ratio
    # 目标覆盖保护
    try:
        ops_reverse.blender_convert({"path": src, "out": fbx})
    except sw_com.SwError as exc:
        assert "FILE_EXISTS" in str(exc)
    else:
        raise AssertionError("应拒绝覆盖已存在目标")
    print("PASS blender_convert：OBJ→FBX / FBX→GLB / OBJ→BLEND / BLEND→GLB + 覆盖保护")


def test_cad_to_mesh(tmp):
    samples = [
        r"D:\DSH-MODELING\archive\community-plugins-old-20261221\dsh-cad-harness\library\parts\din127.M3\fit\model.step",
    ]
    sample = next((p for p in samples if os.path.isfile(p)), None)
    if not sample:
        print("SKIP cad_to_mesh：本机无 STEP 样本")
        return
    try:
        sw = sw_com.connect(launch=False)
    except Exception as exc:  # noqa: BLE001
        print("SKIP cad_to_mesh：SolidWorks 未运行或不可连接（%s）" % str(exc)[:80])
        return
    before = [sw_com.doc_title(d) for d in sw_com.open_documents(sw)]
    out = os.path.join(tmp, "din127_m3.stl")
    res = ops_reverse.cad_to_mesh({"path": sample, "out": out})
    assert res["ok"] and res["readback"]["ok"] and res["triangleTotal"] > 0
    assert res["receipt"]["bytes"] == os.path.getsize(out) and res["receipt"]["sha256"]
    after = [sw_com.doc_title(d) for d in sw_com.open_documents(sw)]
    assert after == before, (before, after)
    try:
        ops_reverse.cad_to_mesh({"path": sample, "out": out})
    except sw_com.SwError as exc:
        assert "FILE_EXISTS" in str(exc)
    else:
        raise AssertionError("应拒绝覆盖已存在目标")
    print("PASS cad_to_mesh：STEP→STL 回读通过，临时文档已关闭（%d 面，%.3f×%.3f×%.3f mm）" %
          (res["triangleTotal"], *res["sizeMm"]))


def main():
    tmp = tempfile.mkdtemp(prefix="sw_forge_io_adapters_")
    try:
        test_blender(tmp)
        test_cad_to_mesh(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("ALL DONE")


if __name__ == "__main__":
    main()