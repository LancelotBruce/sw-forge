# -*- coding: utf-8 -*-
"""2027-01-01 统一推进：竞赛模1_v2 实机暴露的 9 项 SW Forge 缺口离线回归。

覆盖（不连 SolidWorks）：
  1. 写 op 后紧跟 save 的 updateStamp 二次跳号：同 PID/配置/同文档时自动重绑放行；
  2. cosmetic_thread 失败诊断：默认 GB、选中圆边 closed=false、最近候选与 data；
  3. 新增圆孔与既有圆孔边碰撞写前预检 CUT_HOLE_COLLISION（含 allow_hole_collision 开关）；
  4. feat_chamfer 回包补 featureName/体积前后/面数变化（圆角共用）；
  5. 失败回滚后 singleEdgeRetryPlan 给出 persistent_ref 单边重试 args；
  6. sw_call.py CLI --out 保存不截断 JSONL，stdout 仍按 --max-chars 截断；
  7. coords=model 在内置前/上/右视基准面接受 2 元面内坐标；
  8. #E5EAED 浅灰孔壁归 formal 特征外观，memory/after_reopen 两阶段只留一条告警行；
  9. feat_delete 回包 cascaded 列出未点名但被级联带走的对象。

运行：
  python scripts/regression_unified_push_20270101.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "packages/core/py", ROOT / "packages/feature/py", ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

if "sw_forge_runtime" not in sys.modules:
    rt = types.ModuleType("sw_forge_runtime")
    rt._sw = lambda *a, **k: object()
    rt._target_doc = lambda sw, args: (args or {}).get("doc") if isinstance(args, dict) else None
    rt._need = lambda args, key: (args or {}).get(key)
    rt._abs_path = lambda p: p
    rt._extension_save_as = lambda *a, **k: None
    rt.log = lambda *a, **k: None
    sys.modules["sw_forge_runtime"] = rt

import build_spec  # noqa: E402
import doc_guard  # noqa: E402
import forge_fakes as fakes  # noqa: E402
import ops_cosmetic  # noqa: E402
import ops_delivery  # noqa: E402
import ops_diag  # noqa: E402
import ops_feature  # noqa: E402
import regression_binding_rebind_hint as rb  # noqa: E402
import regression_feat_delete_batch_p1 as fd  # noqa: E402
import regression_v51_edge_index_stability as v51  # noqa: E402
import sw_call  # noqa: E402
import sw_com  # noqa: E402
import sw_feature  # noqa: E402
import sw_sketch  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_01_save_auto_rebind_after_recent_write_stamp_jump():
    guard_on = os.environ.get("SW_FORGE_DOC_GUARD")
    os.environ.pop("SW_FORGE_DOC_GUARD", None)
    saved = {}
    fake_sw, fake_doc = object(), object()
    ident_holder = {"v": {"processId": 4321, "configuration": "默认", "updateStamp": 20}}
    bind_calls = []
    try:
        for n in ("_reject_ambiguous", "_capture_identity", "_identity_state", "_bind_set"):
            saved[n] = getattr(doc_guard, n)
        saved["focus"] = doc_guard.sw_com.focus_doc
        saved["title"] = doc_guard.sw_com.doc_title
        saved["path"] = doc_guard.sw_com.doc_path
        doc_guard._reject_ambiguous = lambda sw, name: None
        doc_guard.sw_com.focus_doc = lambda sw, name: fake_doc
        doc_guard.sw_com.doc_title = lambda doc: "StampJump.Part"
        doc_guard.sw_com.doc_path = lambda doc: ""
        doc_guard._capture_identity = lambda sw, doc: dict(ident_holder["v"])
        doc_guard._identity_state = lambda path, title, ident: (
            False, [("updateStamp", 20, 22)])
        doc_guard._bind_set = lambda path, title, ident: bind_calls.append(dict(ident))
        doc_guard._RECENT_WRITE["data"] = None

        # 模拟写 op 成功后的 after_op：记录最近写档身份（绑定还是旧值由 _bind_set 接住）
        doc_guard._PENDING.update(path="", doc=fake_doc, sw=fake_sw,
                                  identity=dict(ident_holder["v"]),
                                  title="StampJump.Part")
        doc_guard.after_op("feat_chamfer", {})
        ident_holder["v"] = {"processId": 4321, "configuration": "默认", "updateStamp": 22}
        ret = doc_guard.check(fake_sw, "save", {"doc": "StampJump.Part"}, rebind=False)
        expect(ret == "", "紧随写 op 的 save 仅 updateStamp 跳号应自动重绑放行：%r" % ret)
        expect(bind_calls and bind_calls[-1]["updateStamp"] == 22, bind_calls)

        # 非 save 写 op 仍必须拦截，不能放宽安全边界
        err = None
        try:
            doc_guard.check(fake_sw, "feat_chamfer", {"doc": "StampJump.Part"}, rebind=False)
        except Exception as exc:  # noqa: BLE001
            err = exc
        expect(err is not None and "SW_INSTANCE_MISMATCH" in str(err), "写 op 仍应拦截：%r" % err)
    finally:
        for n in ("_reject_ambiguous", "_capture_identity", "_identity_state", "_bind_set"):
            setattr(doc_guard, n, saved[n])
        doc_guard.sw_com.focus_doc = saved["focus"]
        doc_guard.sw_com.doc_title = saved["title"]
        doc_guard.sw_com.doc_path = saved["path"]
        doc_guard._RECENT_WRITE["data"] = None
        doc_guard.clear_pending()
        if guard_on is not None:
            os.environ["SW_FORGE_DOC_GUARD"] = guard_on


def test_02_cosmetic_thread_failure_diagnostic():
    class Ext:
        @staticmethod
        def SelectByID2(*a, **k):
            return True

    class FM:
        @staticmethod
        def InsertCosmeticThread3(*a, **k):
            return None

    class Doc:
        Extension = Ext()
        FeatureManager = FM()

        @staticmethod
        def ClearSelection2(flag):
            return True

    geom = {"centerMm": [62.0, 62.0, 0.0], "radiusMm": 2.5, "closed": False}
    probe = {"via": "nearest_edge", "geom": geom, "distMm": 0.1,
             "pointMm": [64.5, 62.0, 0.0]}
    err = None
    saved = {n: getattr(ops_cosmetic, n) for n in (
        "_sw", "_target_doc", "_all_circular_edges", "_match_thread_edge", "log")}
    try:
        ops_cosmetic._sw = lambda a: object()
        ops_cosmetic._target_doc = lambda sw, a: a.get("doc")
        ops_cosmetic._all_circular_edges = lambda d: []
        ops_cosmetic._match_thread_edge = lambda *a, **k: probe
        ops_cosmetic.log = lambda *a, **k: None
        try:
            ops_cosmetic.cosmetic_thread(
                {"doc": Doc(), "edge_point_mm": [60.0, 60.0, 0.0], "size": "M10x1.5"})
        except sw_com.SwError as exc:
            err = exc
    finally:
        for n, value in saved.items():
            setattr(ops_cosmetic, n, value)
    expect(err is not None, "应抛 COSMETIC_THREAD_FAILED")
    text = str(err)
    expect("COSMETIC_THREAD_FAILED" in text and "GB(默认)" in text, text)
    expect("closed=False" in text and "不是完整整圆" in text, text)
    data = getattr(err, "data", None) or {}
    expect(data.get("standardType") == "机械螺纹" and data.get("size") == "M10x1.5", data)
    expect((data.get("selectedEdgeProbe") or {}).get("closed") is False, data)


def test_03_hole_collision_precheck_and_override():
    class Seg:
        ConstructionGeometry = False
        IsCircle = True

        class _Pt:
            X = 58.0 * sw_com.MM
            Y = 60.0 * sw_com.MM

        GetCenterPoint2 = _Pt()
        GetRadius = 5.0 * sw_com.MM

    class Sketch:
        def GetSketchSegments(self):
            return [Seg()]

    class Profile:
        Name = "草图1"

        def GetSpecificFeature2(self):
            return Sketch()

    frame = {"origin_mm": [0, 0, 0], "u": [1, 0, 0], "v": [0, 1, 0], "n": [0, 0, 1]}
    class Body:
        def GetEdges(self):
            return [object()]

    saved_bodies = sw_feature._solid_bodies
    saved_geom = sw_feature._edge_circle_geom_mm
    try:
        sw_feature._solid_bodies = lambda doc: [Body()]
        sw_feature._edge_circle_geom_mm = lambda edge: ([62.0, 62.0, 0.0], 2.5, [0, 0, 1])
        rep = sw_feature._cut_hole_collision_precheck(
            object(), Profile(), frame, 10.0, "blind", False, False)
    finally:
        sw_feature._solid_bodies = saved_bodies
        sw_feature._edge_circle_geom_mm = saved_geom
    expect(rep.get("checked") and rep.get("available"), rep)
    cols = rep.get("collisions") or []
    expect(len(cols) == 1 and cols[0].get("intersects") is True, cols)
    expect(abs(cols[0]["wallGapMm"] - (4.4721 - 7.5)) < 0.01, cols[0])
    # build_spec 接受 allow_hole_collision 布尔开关
    build_spec.validate_build_steps([
        {"op": "sketch", "on": "front",
         "entities": [{"type": "circle", "center": [0, 0], "radius": 5}]},
        {"op": "cut", "sketch": "草图1", "depth": 5, "allow_hole_collision": True},
    ])
    expect(True, "allow_hole_collision 应被 build_spec 接受")


def test_04_05_modifier_receipt_and_retry_plan():
    doc = v51._doc_with_modifiers()
    out = ops_feature.feat_chamfer(
        {"doc": doc, "width_mm": 1.0, "edge_indices": [0, 1]})
    expect(out.get("featureName") in ("倒角2", "倒角1"), out)
    expect(out.get("featureType") == "Chamfer", out)
    expect(isinstance(out.get("volumeBeforeMm3"), (int, float))
           and isinstance(out.get("volumeAfterMm3"), (int, float)), out)
    expect("faceCountBefore" in out and "faceCountAfter" in out, out)
    expect("featureCountBefore" in out and "featureCountAfter" in out, out)

    # 命名计数器跳号：已有 倒角1，新特征实际叫 倒角3 → 改回顺序名 倒角2
    class _Feat:
        Name = "倒角3"

    renamed, old = ops_feature._rename_new_modifier_feature(_Feat(), "倒角3", "倒角", ["倒角1"])
    expect(renamed == "倒角2" and old == "倒角3", (renamed, old))

    # 失败重试计划已由 regression_v51 覆盖；这里再确认 persistent_ref 形态
    doc2 = v51._doc_with_modifiers()
    doc2.FeatureManager.InsertFeatureChamfer = lambda *a, **k: None
    err = None
    try:
        ops_feature.feat_chamfer({"doc": doc2, "width_mm": 1.0, "edge_indices": [0, 1]})
    except sw_com.SwError as exc:
        err = exc
    plan = (getattr(err, "data", None) or {}).get("singleEdgeRetryPlan") or []
    expect(plan and all(((p.get("suggestedArgs") or {}).get("edges") or [{}])[0].get(
        "persistent_ref") for p in plan), plan)


def test_06_sw_call_out_file():
    tmpdir = Path(tempfile.mkdtemp(dir=str(ROOT.parent / "work" / "tmp")
                                 if (ROOT.parent / "work" / "tmp").is_dir() else None))
    out_path = tmpdir / "full.jsonl"
    saved_call = sw_call.call_op
    big = {"ok": True, "data": {"blob": "X" * 500}, "code": None}
    try:
        sw_call.call_op = lambda *a, **k: big
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = sw_call.main(["--op", "status", "--out", str(out_path),
                               "--max-chars", "60", "--quiet"])
        expect(rc == 0, rc)
        text = buf.getvalue()
        expect("truncated" in text and len(text.strip()) < 150, text)
        lines = out_path.read_text(encoding="utf-8").splitlines()
        expect(len(lines) == 1, lines)
        obj = json.loads(lines[0])
        expect(obj["result"]["data"]["blob"] == "X" * 500 and obj["op"] == "status", obj)
    finally:
        sw_call.call_op = saved_call
        try:
            out_path.unlink()
            tmpdir.rmdir()
        except OSError:
            pass


def test_07_model_2d_on_builtin_planes():
    for plane, pt, want in (
        ("front", [10.0, 20.0], [10.0, 20.0, 0.0]),
        ("top", [10.0, 20.0], [10.0, 0.0, 20.0]),
        ("right", [10.0, 20.0], [0.0, 10.0, 20.0]),
    ):
        ents = [{"type": "line", "from": pt, "to": [p + 5.0 for p in pt]}]
        lifted = sw_sketch._lift_model_2d_entities(ents, plane)
        sw_sketch._validate_coords_entities(lifted, "model", plane_label=plane)
        expect(lifted[0]["from"] == want, (plane, lifted))
    # 自定义面仍不接受 model 2 元
    err = None
    try:
        sw_sketch._validate_coords_entities(
            [{"type": "line", "from": [1, 2], "to": [3, 4]}], "model",
            plane_label="基准面2", frame={"origin": [0, 0, 0], "u": [1, 0, 0],
                                        "v": [0, 1, 0], "n": [0, 0, 1]})
    except Exception as exc:  # noqa: BLE001
        err = exc
    expect(err is not None and "2 元" in str(err), "自定义面 model 2 元仍应报错：%r" % err)


def test_08_formal_light_gray_and_diag_dedupe():
    row = ops_diag._classify_override_detail(
        {"rgbRaw": [0.898, 0.918, 0.929], "body": 1, "faceIndex": 3}, False)
    expect(row.get("source") == "formal", row)
    expect(row.get("likelyFeatureAppearance") is True, row)
    expect(row.get("color", "").upper().startswith("#E5"), row)

    old_state = ops_diag.color_state
    try:
        ops_diag.color_state = lambda doc: {
            "clean": False, "overrideCount": 2, "diagnosticCount": 0, "formalCount": 2,
            "tintActive": False, "skipped": False, "overrideDetails": [
                {"body": 1, "faceIndex": 1, "color": "#E5EAED", "source": "formal"},
            ],
            "faceOverrides": [1, 2], "bodyOverrides": [],
            "faceOverrideDetails": [], "bodyOverrideDetails": [],
        }
        receipt, checks = {"checks": [], "verdict": "pass"}, []
        ops_delivery._check_diag_color(object(), receipt, checks, "memory", False)
        ops_delivery._check_diag_color(object(), receipt, checks, "after_reopen", False)
        rows = [c for c in checks if c.get("id") == "diag_color_clean"]
        expect(len(rows) == 1, "两阶段应只留一条 diag_color_clean 行：%s" % rows)
        expect(rows[0].get("status") == "warn" and rows[0].get("phases") == ["memory", "after_reopen"],
               rows[0])
    finally:
        ops_diag.color_state = old_state


def test_09_feat_delete_cascaded_receipt():
    child = fd._FeatRow("装饰螺纹线1", "CosmeticThread")
    parent = fd._FeatRow("切除-拉伸1", "Cut", subs=[child])
    doc = fd._Doc({"切除-拉伸1": parent, "装饰螺纹线1": child})
    saved_tree_names = ops_feature._feature_tree_names
    ops_feature._feature_tree_names = lambda d: list(d.tree.keys())
    try:
        out = fd._run_feat_delete(doc, {"names": ["切除-拉伸1"]})
    finally:
        ops_feature._feature_tree_names = saved_tree_names
    expect(out.get("removed") == ["切除-拉伸1"], out)
    expect(out.get("cascaded") == ["装饰螺纹线1"] and out.get("cascadedCount") == 1, out)
    expect("级联带走" in (out.get("message") or ""), out)


def main():
    tests = [
        test_01_save_auto_rebind_after_recent_write_stamp_jump,
        test_02_cosmetic_thread_failure_diagnostic,
        test_03_hole_collision_precheck_and_override,
        test_04_05_modifier_receipt_and_retry_plan,
        test_06_sw_call_out_file,
        test_07_model_2d_on_builtin_planes,
        test_08_formal_light_gray_and_diag_dedupe,
        test_09_feat_delete_cascaded_receipt,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("ALL PASS regression_unified_push_20270101 (%d)" % len(tests))


if __name__ == "__main__":
    main()
