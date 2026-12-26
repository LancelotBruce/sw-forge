# -*- coding: utf-8 -*-
"""P7 离线回归：STEP/IGES 可编辑导入（开关偏好与校验） + mesh_repair（去重/法线/补洞/减面/报告）。

运行：
  python scripts/regression_mesh_p7.py
"""

import json
import math
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
MESH = os.path.join(ROOT, "packages", "mesh", "py")
for path in (CORE, MESH):
    if path not in sys.path:
        sys.path.insert(0, path)

import forge_server  # noqa: E402,F401
import mesh_repair as mrp  # noqa: E402
import mesh_geom as mg  # noqa: E402
import ops_reverse  # noqa: E402
import sw_com  # noqa: E402
import sw_document  # noqa: E402


def write_binary_stl(path, tris):
    with open(path, "wb") as fh:
        fh.write(b"sw-forge-p7-test".ljust(80, b"\0"))
        fh.write(struct.pack("<I", len(tris)))
        for tri in tris:
            fh.write(struct.pack("<3f", 0.0, 0.0, 0.0))
            for p in tri:
                fh.write(struct.pack("<3f", float(p[0]), float(p[1]), float(p[2])))
            fh.write(struct.pack("<H", 0))


def box_tris(x0, y0, z0, x1, y1, z1):
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    faces = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6),
        (1, 2, 6), (1, 6, 5), (3, 0, 4), (3, 4, 7),
    ]
    return [[v[i] for i in f] for f in faces]


def uv_sphere(nu=24, nv=12, r=10.0):
    verts = []
    for iv in range(nv + 1):
        th = math.pi * iv / nv
        for iu in range(nu):
            ph = 2 * math.pi * iu / nu
            verts.append((r * math.sin(th) * math.cos(ph),
                          r * math.sin(th) * math.sin(ph),
                          r * math.cos(th)))

    def idx(iv, iu):
        return iv * nu + (iu % nu)

    tris = []
    for iv in range(nv):
        for iu in range(nu):
            a = idx(iv, iu)
            b = idx(iv, iu + 1)
            c = idx(iv + 1, iu)
            d = idx(iv + 1, iu + 1)
            if iv == 0:
                tris.append([verts[a], verts[c], verts[d]])
            elif iv == nv - 1:
                tris.append([verts[a], verts[c], verts[b]])
            else:
                tris.append([verts[a], verts[c], verts[d]])
                tris.append([verts[a], verts[d], verts[b]])
    return tris


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_repair_cube():
    cube = box_tris(0, 0, 0, 20, 20, 10)
    # 移去顶面两片形成 4 边黑洞，翻转底面，再塞入一片重复面
    dirty = [cube[i] for i in range(len(cube)) if i not in (2, 3)]
    dirty[0] = [dirty[0][0], dirty[0][2], dirty[0][1]]
    dirty.append(cube[4])
    before = mrp.summarize_mesh(dirty)
    _assert(not before["watertight"], "脏网格应非水密")
    _assert(before["boundaryEdges"] == 4, "应识别 4 条边界边，得到 %s" % before)

    rep = mrp.repair_triangles(dirty, dedupe=True, fix_normals=True, fill_holes=4)
    after = mrp.summarize_mesh(rep["triangles"])
    ch = rep["changes"]
    _assert(ch["duplicateFacetsRemoved"] == 1, "应删除 1 片重复面: %s" % ch)
    _assert(ch["normalsFlipped"] >= 1, "应翻转被反向的面: %s" % ch)
    _assert(ch["holesFilled"] == 1 and ch["trianglesAddedByFill"] == 4, "4 边洞应补成中心扇形: %s" % ch)
    _assert(after["watertight"] and after["boundaryEdges"] == 0, "修复后应水密: %s" % after)
    _assert(abs(after["volumeMm3"] - 4000.0) < 1e-6, "体积应为 4000，实际 %s" % after["volumeMm3"])
    _assert(after["facets"] == 14, "应为 10+4=14 面，实际 %s" % after["facets"])
    print("PASS cube repair: 10 -> 14 面，水密，体积 4000")


def test_repair_all_flipped():
    cube = box_tris(0, 0, 0, 20, 20, 10)
    flipped = [[t[0], t[2], t[1]] for t in cube]
    before = mrp.summarize_mesh(flipped)
    _assert(abs(before["signedVolumeMm3"] + 4000.0) < 1e-6, "初始应全反向（有向体积 -4000）")
    rep = mrp.repair_triangles(flipped, dedupe=False, fix_normals=True)
    after = mrp.summarize_mesh(rep["triangles"])
    _assert(rep["changes"]["normalsFlipped"] == 12, "12 面都应翻转: %s" % rep["changes"])
    _assert(abs(after["signedVolumeMm3"] - 4000.0) < 1e-6, "修复后朝向应朝外: %s" % after)
    print("PASS all-flipped normals: 12 面翻转，有向体积 +4000")


def test_repair_hollow_cavity():
    # 外壳与内腔壳都给外侧法线（内腔方向错误），修复后应识别嵌套并翻成内腔反向
    outer = box_tris(0, 0, 0, 20, 20, 20)
    inner = box_tris(5, 5, 5, 15, 15, 15)
    hollow = outer + inner
    before = mrp.summarize_mesh(hollow)
    _assert(before["watertight"] and before["shells"] == 2, "输入应为 2 壳水密")
    _assert(abs(before["volumeMm3"] - 9000.0) < 1e-6, "两壳同向时体积 9000，实际 %s" % before["volumeMm3"])
    rep = mrp.repair_triangles(hollow, dedupe=False, fix_normals=True)
    after = mrp.summarize_mesh(rep["triangles"])
    _assert(rep["changes"]["nestedShellsReversed"] == 12, "应翻转嵌套内腔壳 12 面: %s" % rep["changes"])
    _assert(after["watertight"] and after["shells"] == 2, "修复后应仍 2 壳水密: %s" % after)
    _assert(abs(after["volumeMm3"] - 7000.0) < 1e-6, "应恢复外壳减内腔 7000，实际 %s" % after["volumeMm3"])
    print("PASS hollow cavity: 两壳同向 9000 -> 修复后 7000（内腔壳反向）")


def test_fill_limit_and_skip():
    cube = box_tris(0, 0, 0, 20, 20, 10)
    hole = [cube[i] for i in range(len(cube)) if i not in (2, 3)]
    rep = mrp.repair_triangles(hole, fill_holes=3)
    after = mrp.summarize_mesh(rep["triangles"])
    _assert(rep["changes"]["holesSkipped"] == 1 and rep["changes"]["holesFilled"] == 0, "3 边上限应跳过 4 边洞: %s" % rep["changes"])
    _assert(not after["watertight"] and after["boundaryEdges"] == 4, "跳过补洞后仍非水密")
    _assert(any("超过 fillHoles" in w for w in rep["warnings"]), "应给出超限提示: %s" % rep["warnings"])
    print("PASS fillHoles limit: 超过最大边数跳过并告警")


def test_decimate_sphere():
    sphere = uv_sphere()
    before = mrp.summarize_mesh(sphere)
    _assert(before["facets"] == 528 and before["watertight"], "测试球应为 528 水密面: %s" % before)
    rep = mrp.repair_triangles(sphere, target_facets=100)
    after = mrp.summarize_mesh(rep["triangles"])
    ch = rep["changes"]
    _assert(ch["decimateTargetReached"], "应达到目标面数: %s" % ch)
    _assert(after["facets"] == 100, "减面后应恰好 100 面，实际 %s" % after["facets"])
    _assert(after["watertight"] and after["shells"] == 1 and after["genus"] == 0, "减面后应保持水密球: %s" % after)
    _assert(after["volumeMm3"] > 2500.0 and after["volumeMm3"] < 4500.0, "体积不应离谱: %s" % after["volumeMm3"])
    _assert(ch["collapsedEdges"] > 0 and ch["facetsRemovedByDecimate"] > 0, "应记录折叠边/减面变更: %s" % ch)
    print("PASS decimate sphere: 528 -> 100 面，水密，体积 %.1f mm³" % after["volumeMm3"])


def test_op_mesh_repair_e2e():
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "dirty.stl")
        out = os.path.join(td, "repaired.stl")
        out3mf = os.path.join(td, "repaired.3mf")
        cube = box_tris(0, 0, 0, 20, 20, 10)
        dirty = [cube[i] for i in range(len(cube)) if i not in (2, 3)]
        dirty[0] = [dirty[0][0], dirty[0][2], dirty[0][1]]
        dirty.append(cube[4])
        write_binary_stl(src, dirty)
        res = ops_reverse.mesh_repair({"path": src, "out": out, "fillHoles": 4})
        _assert(res["ok"] and res["readback"]["ok"], "op 回读应通过: %s" % res.get("readback"))
        _assert(res["before"]["facets"] == 11 and res["after"]["facets"] == 14, "前后 facets 口径: %s -> %s" % (res["before"]["facets"], res["after"]["facets"]))
        _assert(res["before"]["points"] == 8 and res["after"]["points"] == 9, "补洞中心新增 1 点: %s -> %s" % (res["before"]["points"], res["after"]["points"]))
        _assert(res["after"]["watertight"] and abs(res["after"]["volumeMm3"] - 4000.0) < 1e-3, "op after 应水密 4000: %s" % res["after"])
        _assert(res["receipt"]["bytes"] > 0 and len(res["receipt"]["sha256"]) == 64, "回执应有字节与 sha256")
        _assert(res["options"]["fillHoles"] == 4 and res["components"] and len(res["components"]) == 1, "应回显选项与组件报告")
        res3 = ops_reverse.mesh_repair({"path": out, "out": out3mf, "fixNormals": False, "dedupe": False})
        _assert(res3["ok"] and res3["readback"]["ok"] and res3["outFormat"] == "3mf", "3MF 写出回读应通过: %s" % res3.get("readback"))
        # 目标已存在未 overwrite -> FILE_EXISTS
        try:
            ops_reverse.mesh_repair({"path": src, "out": out, "fillHoles": 4})
            raise AssertionError("应报 FILE_EXISTS")
        except sw_com.SwError as exc:
            _assert("FILE_EXISTS" in str(exc), "应报 FILE_EXISTS，得到 %s" % exc)
        # 不支持的输出扩展名
        try:
            ops_reverse.mesh_repair({"path": src, "out": os.path.join(td, "x.obj"), "fillHoles": 4})
            raise AssertionError("应报 BAD_REQUEST")
        except sw_com.SwError as exc:
            _assert("BAD_REQUEST" in str(exc), "应报 BAD_REQUEST，得到 %s" % exc)
        # 减面 + STL 写出回读
        out_dec = os.path.join(td, "sphere_dec.stl")
        src_sphere = os.path.join(td, "sphere.stl")
        write_binary_stl(src_sphere, uv_sphere())
        resd = ops_reverse.mesh_repair({"path": src_sphere, "out": out_dec, "targetFacets": 100})
        _assert(resd["readback"]["ok"] and resd["after"]["facets"] == 100 and resd["after"]["watertight"], "减面 op 应回读通过: %s" % resd.get("after"))
        _assert(resd["changes"]["decimateTargetReached"], "应报告减面达标: %s" % resd["changes"])
        print("PASS op mesh_repair e2e: STL/3MF 写后回读、FILE_EXISTS/BAD_REQUEST、减面 100 面")


class FakeImportData:
    def __init__(self):
        self.MapConfigurationData = True


class FakeErrors:
    value = 0


class FakeBody:
    def __init__(self, name, typ=0):
        self._name = name
        self._typ = typ

    def GetType(self):
        return self._typ

    def Name(self):
        return self._name


class FakeDoc:
    def __init__(self, bodies):
        self._bodies = bodies

    def GetType(self):
        return 1

    def GetBodies2(self, types, visible_only):
        return self._bodies


class FakeSw:
    def __init__(self, bodies):
        self.prefs = {691: True, 220: False, 579: 0}
        self.bodies = bodies
        self.events = []
        self.load_error = 0
        self.import_data = None

    def GetUserPreferenceToggle(self, key):
        return bool(self.prefs[key])

    def SetUserPreferenceToggle(self, key, value):
        self.prefs[key] = bool(value)

    def GetUserPreferenceIntegerValue(self, key):
        return int(self.prefs[key])

    def SetUserPreferenceIntegerValue(self, key, value):
        self.prefs[key] = int(value)

    def GetImportFileData(self, path):
        self.events.append(("GetImportFileData", path))
        self.import_data = FakeImportData()
        return self.import_data

    def LoadFile4(self, path, mode, data, errors):
        self.events.append(("LoadFile4", path, mode, data.MapConfigurationData, dict(self.prefs)))
        errors.value = self.load_error
        return FakeDoc(self.bodies)


def test_import_foreign_editable_prefs():
    with tempfile.TemporaryDirectory() as td:
        step = os.path.join(td, "part.step")
        with open(step, "w", encoding="utf-8") as fh:
            fh.write("ISO-10303-21;\nEND-ISO-10303-21;\n")
        fake = FakeSw([FakeBody("Solid1", 0)])
        doc, err = sw_document.import_foreign_document(fake, step, editable=True)
        _assert(err == 0 and doc is not None, "导入应成功")
        _assert(fake.prefs == {691: True, 220: False, 579: 0}, "导入后应恢复原偏好: %s" % fake.prefs)
        load = [e for e in fake.events if e[0] == "LoadFile4"][0]
        _assert(load[3] is False, "MapConfigurationData 应设 False: %s" % (load,))
        _assert(load[4] == {691: False, 220: True, 579: 2}, "导入瞬时偏好应为 关3D互联/多实体作零件/映射2 : %s" % (load[4],))

        # 非 editable 调用（cad_to_mesh 旧路径）不改偏好、不碰 MapConfigurationData
        fake2 = FakeSw([FakeBody("Solid1", 0)])
        doc2, err2 = sw_document.import_foreign_document(fake2, step)
        _assert(err2 == 0 and doc2 is not None, "默认导入应成功")
        load2 = [e for e in fake2.events if e[0] == "LoadFile4"][0]
        _assert(load2[3] is True and load2[4] == {691: True, 220: False, 579: 0}, "默认路径不应改偏好: %s" % (load2,))
        # 失败路径也恢复偏好
        fake3 = FakeSw([FakeBody("Solid1", 0)])
        fake3.load_error = 7
        try:
            sw_document.import_foreign_document(fake3, step, editable=True)
            raise AssertionError("LoadFile4 返回文档但错误码非零时由 op 处理，此处应返回")
        except Exception:
            pass
        _assert(fake3.prefs == {691: True, 220: False, 579: 0}, "错误返回后也应恢复偏好: %s" % fake3.prefs)
        print("PASS import_foreign_document editable prefs: 关3D互联/多实体作零件/映射2，MapConfigurationData=False，finally 恢复偏好")


def test_op_import_step_mock():
    with tempfile.TemporaryDirectory() as td:
        step = os.path.join(td, "part.step")
        iges = os.path.join(td, "part.igs")
        with open(step, "w", encoding="utf-8") as fh:
            fh.write("ISO-10303-21;\nEND-ISO-10303-21;\n")
        with open(iges, "w", encoding="utf-8") as fh:
            fh.write("IGES FAKE\n")
        out = os.path.join(td, "part.sldprt")

        fake_sw = FakeSw([FakeBody("Solid1", 0), FakeBody("Solid2", 0), FakeBody("Surf1", 1)])
        fake_doc = FakeDoc(fake_sw.bodies)
        saved = {"calls": [], "closed": [], "path": out}

        orig = {
            "_sw": ops_reverse._sw,
            "import_foreign_document": sw_com.import_foreign_document,
            "geometry_snapshot": sw_com.geometry_snapshot,
            "list_features": sw_com.list_features,
            "doc_title": sw_com.doc_title,
            "doc_path": sw_com.doc_path,
            "save_as": sw_com.save_as,
            "close_document": sw_com.close_document,
        }
        try:
            ops_reverse._sw = lambda args: fake_sw
            sw_com.import_foreign_document = lambda sw, src, editable=False: (fake_doc, 0)
            sw_com.geometry_snapshot = lambda doc: {"volume_mm3": 1234.5, "surface_area_mm2": 678.9,
                                                   "bbox": [0, 0, 0, 10, 20, 30], "mass_kg": 0.1}
            sw_com.list_features = lambda doc: [{"name": "Imported1", "type": "Import"}]
            sw_com.doc_title = lambda doc: "model.SLDPRT"

            def fake_save_as(doc, dst, **kwargs):
                saved["calls"].append((doc, dst))
                saved["path"] = dst
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, "wb") as fh:
                    fh.write(b"fake-sldprt")
                return {"ok": True}

            sw_com.save_as = fake_save_as
            sw_com.doc_path = lambda doc: saved["path"]
            sw_com.close_document = lambda sw, doc, discard=False: (saved["closed"].append(discard) or {"closed": True})

            res = ops_reverse.import_step({"path": step, "out": out, "expectSolids": 2})
            _assert(res["ok"] and res["editable"] and res["outputFormat"] == "sldprt", "可编辑导入应成功: %s" % res)
            _assert(res["solidBodies"] == 2 and res["surfaceBodies"] == 1 and res["bodyCount"] == 3, "实体/曲面体统计: %s" % res)
            _assert(res["expectedSolids"] == 2 and res["solidCountMatched"] is True, "实体数应匹配")
            _assert(res["featureCount"] == 1 and res["features"][0]["name"] == "Imported1", "特征树摘要: %s" % res)
            _assert(res["snapshot"]["volume_mm3"] == 1234.5, "几何快照: %s" % res)
            _assert(res["documentClosed"] is True and saved["closed"] == [False], "保存后应正常关闭（discard=False）: %s" % saved)
            _assert(res["receipt"]["bytes"] == len(b"fake-sldprt") and len(res["receipt"]["sha256"]) == 64, "回执应含文件大小/sha")
            _assert(len(saved["calls"]) == 1 and saved["calls"][0][1] == out, "应保存到 out")

            # 期望实体数不符：不保存且按 discard 关闭临时文档
            out2 = os.path.join(td, "part2.sldprt")
            saved["calls"].clear()
            saved["closed"].clear()
            try:
                ops_reverse.import_step({"path": step, "out": out2, "expectSolids": 3})
                raise AssertionError("应报 CAD_IMPORT_COUNT_MISMATCH")
            except sw_com.SwError as exc:
                _assert("CAD_IMPORT_COUNT_MISMATCH" in str(exc), "错误码应为 CAD_IMPORT_COUNT_MISMATCH: %s" % exc)
            _assert(not os.path.exists(out2) and not saved["calls"] and saved["closed"] == [True], "不符时不应保存，且 discard=True 关闭: %s" % saved)

            # keepOpen=true 不关闭
            out3 = os.path.join(td, "part3.sldprt")
            saved["closed"].clear()
            res3 = ops_reverse.import_step({"path": iges, "out": out3, "keepOpen": True})
            _assert(res3["keepOpen"] and res3["documentClosed"] is False and not saved["closed"], "keepOpen 应保留文档: %s" % res3)
            _assert(res3["format"] == "igs", "IGES 扩展名应识别: %s" % res3)

            # 非法/已存在/参数校验
            for args, code in (
                ({"path": os.path.join(td, "x.obj"), "out": os.path.join(td, "x.sldprt")}, "BAD_REQUEST"),
                ({"path": step, "out": os.path.join(td, "x.step")}, "BAD_REQUEST"),
                ({"path": step, "out": out}, "FILE_EXISTS"),
                ({"path": step}, "BAD_REQUEST"),
            ):
                try:
                    ops_reverse.import_step(args)
                    raise AssertionError("应报 %s: %s" % (code, args))
                except sw_com.SwError as exc:
                    _assert(code in str(exc), "应报 %s，得到 %s" % (code, exc))
            print("PASS op import_step mock: 实体/曲面体校验、expectSolids 不符中止、keepOpen、错误码")
        finally:
            ops_reverse._sw = orig["_sw"]
            sw_com.import_foreign_document = orig["import_foreign_document"]
            sw_com.geometry_snapshot = orig["geometry_snapshot"]
            sw_com.list_features = orig["list_features"]
            sw_com.doc_title = orig["doc_title"]
            sw_com.doc_path = orig["doc_path"]
            sw_com.save_as = orig["save_as"]
            sw_com.close_document = orig["close_document"]


def main():
    tests = [
        test_repair_cube,
        test_repair_all_flipped,
        test_repair_hollow_cavity,
        test_fill_limit_and_skip,
        test_decimate_sphere,
        test_op_mesh_repair_e2e,
        test_import_foreign_editable_prefs,
        test_op_import_step_mock,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("FAIL %s: %s" % (fn.__name__, exc))
    print("%d/%d PASS" % (len(tests) - failed, len(tests)))
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()