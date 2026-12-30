"""离线回归：2026-12-31 统一推进（FloW 实战工具缺口）的纯逻辑部分。

覆盖：
1. SW_INSTANCE_MISMATCH 失败回包结构化给出 retryArgs/rebind_doc（不改变 recovery 决策）；
2. 视图/标准基准面坐标约定元数据（front=XY/+Z、top=XZ/+Y、right=YZ/+X）；
3. 装配按组件导出 STL 成功时不再用同名 swResult.ok=False 自相矛盾；
4. 装配体 bbox：IComponent2.GetBox 并集换算 mm；
5. ops_view 大网格面数快速统计（GetFaceCount，不逐面扫描）；
6. 草图坐标系返回 u/v 轴（供 loft 截面扭转预检）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "packages" / "core" / "py"
FEATURE = ROOT / "packages" / "feature" / "py"
for p in (str(CORE), str(FEATURE)):
    if p not in sys.path:
        sys.path.insert(0, p)


def expect(cond, msg=""):
    if not cond:
        raise AssertionError(msg or "expect failed")


def main():
    import forge_server
    import export_pack
    import sw_read
    import ops_view
    import sw_feature

    # 1 rebind structured hint
    reply = {"ok": False, "code": "SW_INSTANCE_MISMATCH", "message": "x",
             "retryable": False, "blocked": False}
    out = forge_server._attach_recovery(reply, "save")
    expect(out.get("retryArgs") == {"rebind_doc": True}, out)
    expect(out.get("rebind_doc") is True, out)
    expect((out.get("recovery") or {}).get("retry_args") == {"rebind_doc": True}, out)
    expect((out.get("recovery") or {}).get("error_kind") == "invalid_argument", out)

    # 2 view / plane conventions
    import shot
    conv = shot.view_convention("front")
    expect(conv["views"]["front"]["plane"] == "XY", conv)
    expect(conv["views"]["front"]["normal"] == [0.0, 0.0, 1.0], conv)
    conv2 = shot.view_convention("top")
    expect(conv2["views"]["top"]["plane"] == "XZ", conv2)
    expect(conv2["standardPlanes"]["right"]["normal"] == [1.0, 0.0, 0.0], conv2)
    import ops_sketch_datum
    expect(ops_sketch_datum.STANDARD_PLANE_AXES["front"]["plane"] == "XY", "plane axes")
    expect(ops_sketch_datum.STANDARD_PLANE_AXES["top"]["normal"] == [0.0, 1.0, 0.0], "plane axes")

    # 3 export single doc perComponent without swResult contradiction
    orig = export_pack._save_export_file

    def fake_save(*a, **kw):
        return {
            "ok": True, "bytes": 123, "receipt": {"kind": "per_component"},
            "perComponent": True, "requestedPath": "a.stl", "pathGenerated": False,
            "files": [{"path": "a-1.stl"}], "receipts": [{"r": 1}],
            "rawSwResult": {"ok": False, "errors": 1, "warnings": 0, "error": "x"},
            "saveModeNote": "note",
        }

    try:
        export_pack._save_export_file = fake_save
        res = export_pack.export_single_doc(None, None, "a.stl", ".stl")
        expect(res["ok"] is True and res["perComponent"] is True, res)
        expect("swResult" not in res, res)
        expect(res["rawSwResult"]["ok"] is False and res.get("saveModeNote") == "note", res)
    finally:
        export_pack._save_export_file = orig

    # 4 assembly bbox from IComponent2.GetBox (meters -> mm)
    class FakeComp:
        def __init__(self, name, box):
            self.Name2 = name
            self._box = box

        def GetBox(self, a, b):
            return self._box

        def IsSuppressed(self):
            return False

    class FakeAsm:
        def __init__(self, comps):
            self._comps = comps

        def GetComponents(self, top):
            return self._comps

    asm = FakeAsm([FakeComp("c1", (0.001, 0.002, 0.003, 0.011, 0.012, 0.013)),
                   FakeComp("c2", (0.0, 0.0, 0.0, 0.005, 0.005, 0.005))])
    box = sw_read.assembly_box_mm(asm, include_components=True)
    expect(box and box["min_mm"] == [0.0, 0.0, 0.0], box)
    expect(box["max_mm"] == [11.0, 12.0, 13.0], box)
    expect(box["componentCount"] == 2 and len(box["components"]) == 2, box)

    # 5 solid face total quick count
    class FakeBody:
        def __init__(self, n):
            self._n = n

        def GetFaceCount(self):
            return self._n

    class FakePart:
        def GetBodies2(self, t, visible):
            return [FakeBody(1000), FakeBody(2000)] if visible else []

    expect(ops_view._solid_face_total(FakePart()) == 3000, "face total")

    # 6 sketch frame returns u/v axes
    class FakeSketch:
        # 行向量：u=(1,0,0), v=(0,0,-1), n=(0,1,0) -> top=XZ/+Y（列主序 16 个数）
        ModelToSketchTransform = type("M", (), {
            "ArrayData": (1, 0, 0, 0, 0, 1, 0, -1, 0, 0, 0, 0, 0, 0, 0, 1)})()

    class FakeFeat:
        def GetSpecificFeature2(self):
            return FakeSketch()

    frames = sw_feature._sketch_frames(FakeFeat())
    expect(frames and frames[0]["n"] == [0.0, 1.0, 0.0], frames)
    expect(frames[0]["u"] == [1.0, 0.0, 0.0] and frames[0]["v"] == [0.0, 0.0, -1.0], frames)

    print("PASS regression_unified_push_20261231")


if __name__ == "__main__":
    main()
