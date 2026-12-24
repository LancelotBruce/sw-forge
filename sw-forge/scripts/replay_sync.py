# -*- coding: utf-8 -*-
"""T17 逐特征重放的重建同步与轻量检查点助手（测试/工作区侧工具）。

定位：先作为独立脚本/夹具使用，不接入默认 op，不改现有 build 白名单。
适用场景：逐特征重放里每一步只做「ForceRebuild3 -> 等新特征出现并稳定 ->
四项回读 -> 记检查点」，避免到处写死 time.sleep + 全树扫描。

主要入口：
    rebuild_sync(doc, before_tree, expect_type, step_id="", ...)
    probe_doc_facts(doc, app=None, name="", source_path=None, l2=None, ...)
    ReplayCheckpoint(root_dir, run_name="anchor_t16_t18")
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

_THIS = Path(__file__).resolve()
_ROOT = _THIS.parents[1]
for _rel in ("packages/core/py",):
    _p = str(_ROOT / _rel)
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:  # 允许离线 fake-doc 测试在不启动 SW 时导入本模块
    import sw_com  # noqa: E402
except Exception:  # pragma: no cover - 仅在缺运行时时触发
    sw_com = None


class ReplaySyncError(RuntimeError):
    """单步同步/回读失败；带 step_id、耗时和最近检查点提示。"""

    def __init__(self, step_id, message, *, expected_type=None, elapsed_ms=0,
                 new_features=None, checkpoint_hint=None):
        self.step_id = str(step_id or "")
        self.expected_type = expected_type
        self.elapsed_ms = int(elapsed_ms)
        self.new_features = list(new_features or [])
        self.checkpoint_hint = checkpoint_hint or ""
        detail = "REPLAY_SYNC_FAILED[%s]：%s（耗时 %d ms，期望类型=%s，新特征=%s）" % (
            self.step_id or "?", message, self.elapsed_ms, expected_type,
            self.new_features or "无")
        if self.checkpoint_hint:
            detail += "；最近检查点：%s" % self.checkpoint_hint
        super().__init__(detail)


def _key_items(items):
    out = []
    for item in items or []:
        try:
            name, kind = str(item[0]), str(item[1])
        except Exception:  # noqa: BLE001
            continue
        out.append((name, kind))
    return out


def _match_type(kind, expect_type):
    if not expect_type:
        return True
    if isinstance(expect_type, (tuple, list, set)):
        return any(_match_type(kind, one) for one in expect_type)
    exp = str(expect_type)
    return kind == exp or exp.lower() in kind.lower()


def _default_last_feature(doc):
    """廉价读取最后特征（约 40ms），用于确认树稳定；不可用时返回 None。"""
    if sw_com is None:
        return None
    try:
        feat = sw_com._value(doc.Extension, "GetLastFeatureAdded")
        if feat is None:
            return None
        return (str(sw_com._value(feat, "Name")),
                str(sw_com._value(feat, "GetTypeName2")))
    except Exception:  # noqa: BLE001
        return None


def _default_feature_lookup(doc, name):
    """按名字直查特征（FeatureByName 实测约 20-35ms），避免全树扫描。"""
    if sw_com is None:
        return None
    try:
        feat = sw_com._value(doc, "FeatureByName", str(name))
        if feat is None:
            return None
        return (str(sw_com._value(feat, "Name")),
                str(sw_com._value(feat, "GetTypeName2")))
    except Exception:  # noqa: BLE001
        return None


def rebuild_sync(doc, before_tree=None, expect_type=None, step_id="",
                 timeout_s=3.0, poll_s=0.04, tree_fn=None, sleep_fn=None,
                 clock_fn=None, checkpoint_hint="", settle_s=0.0,
                 last_feature_fn=None, expect_name=None, feature_lookup_fn=None):
    """ForceRebuild 后轮询到「新特征出现且树稳定」，返回耗时与结果。

    - 快速路径：有 expect_name 用 FeatureByName（约 20-35ms）确认；没有则看
      GetLastFeatureAdded（约 40ms）是否已是期望类型的新特征，避免扫整棵树。
    - 回退路径：最后特征是派生草图等情况才扫一次 tree_items（实测 20+ 节点约 2.7s）。
    - settle_s：稳定后再等一小段让 SW 选择集/草图事务落定（默认 0）。
    - 超时只针对「还没出现匹配特征」的等待；重建耗时不计入超时预算。
    - 不修改用户文档内容；只做重建和读取。
    - 超时抛 ReplaySyncError，错误信息包含步骤、期望类型、耗时、新特征和检查点提示。
    """
    tree_fn = tree_fn or (lambda d: (sw_com.tree_items(d) if sw_com is not None else []))
    sleep_fn = sleep_fn or time.sleep
    clock_fn = clock_fn or time.monotonic
    if last_feature_fn is None:
        last_feature_fn = _default_last_feature
    if feature_lookup_fn is None:
        feature_lookup_fn = _default_feature_lookup
    t0 = clock_fn()
    before_items = _key_items(tree_fn(doc) if before_tree is None else before_tree)
    before_set = set(before_items)
    before_names = {n for n, _k in before_items}
    rebuild_returned = None
    try:
        rebuild_returned = doc.ForceRebuild3(False)
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = int((clock_fn() - t0) * 1000)
        raise ReplaySyncError(step_id, "ForceRebuild3 异常: %r" % (exc,),
                              expected_type=expect_type, elapsed_ms=elapsed_ms,
                              checkpoint_hint=checkpoint_hint) from exc
    # 超时预算从 ForceRebuild3 返回后开始算：SW 重建本身可能耗时数秒，
    # 特征已经出现时不应因为重建耗时长而被误判超时。
    wait_t0 = clock_fn()
    polls = 0
    while True:
        polls += 1
        # ---------- 快速路径：不扫树 ----------
        fast = None
        if expect_name:
            looked = feature_lookup_fn(doc, str(expect_name))
            if looked and looked[0] not in before_names:
                fast = looked
        else:
            last = last_feature_fn(doc)
            if last and last[0] not in before_names and _match_type(last[1], expect_type):
                fast = last
        if fast is not None:
            if settle_s and float(settle_s) > 0:
                sleep_fn(float(settle_s))
            if expect_name:
                fast2 = feature_lookup_fn(doc, str(expect_name))
                stable = fast2 is not None and fast2 == fast
            else:
                fast2 = last_feature_fn(doc)
                stable = fast2 is None or fast2 == fast
            if stable:
                elapsed_ms = int((clock_fn() - t0) * 1000)
                wait_ms = int((clock_fn() - wait_t0) * 1000)
                feats = [{"name": fast[0], "kind": fast[1]}]
                return {
                    "ok": True,
                    "step_id": str(step_id or ""),
                    "expected_type": expect_type,
                    "elapsed_ms": elapsed_ms,
                    "wait_ms": wait_ms,
                    "polls": polls,
                    "new_features": feats,
                    "matched_features": feats,
                    "tree_count_before": len(before_items),
                    "tree_count_after": None,
                    "tree_scanned": False,
                    "rebuild_returned": rebuild_returned,
                    "stable": True,
                }
            continue
        # include expected_name in timeout diagnostics
        if expect_name and not fast:
            elapsed = clock_fn() - wait_t0
            if elapsed >= float(timeout_s):
                elapsed_ms = int((clock_fn() - t0) * 1000)
                raise ReplaySyncError(
                    step_id, "等待特征 %s 超时 %.2fs（poll=%d）" % (expect_name, timeout_s, polls),
                    expected_type=expect_type, elapsed_ms=elapsed_ms,
                    new_features=[], checkpoint_hint=checkpoint_hint)
            sleep_fn(float(poll_s))
            continue
        # ---------- 回退路径：扫一次树（仅当最后特征不是目标，例如派生草图） ----------
        items = _key_items(tree_fn(doc))
        new = [(n, k) for n, k in items if (n, k) not in before_set]
        matched = [(n, k) for n, k in new if _match_type(k, expect_type)]
        if matched:
            sig1 = last_feature_fn(doc)
            if settle_s and float(settle_s) > 0:
                sleep_fn(float(settle_s))
            sig2 = last_feature_fn(doc)
            if sig1 is None or sig2 is None or sig1 == sig2:
                elapsed_ms = int((clock_fn() - t0) * 1000)
                wait_ms = int((clock_fn() - wait_t0) * 1000)
                return {
                    "ok": True,
                    "step_id": str(step_id or ""),
                    "expected_type": expect_type,
                    "elapsed_ms": elapsed_ms,
                    "wait_ms": wait_ms,
                    "polls": polls,
                    "new_features": [{"name": n, "kind": k} for n, k in new],
                    "matched_features": [{"name": n, "kind": k} for n, k in matched],
                    "tree_count_before": len(before_items),
                    "tree_count_after": len(items),
                    "tree_scanned": True,
                    "rebuild_returned": rebuild_returned,
                    "stable": True,
                }
            continue
        elapsed = clock_fn() - wait_t0
        # 保存最近一次扫到的未匹配新特征，超时时一并报出
        last_new = [{"name": n, "kind": k} for n, k in new]
        if elapsed >= float(timeout_s):
            elapsed_ms = int((clock_fn() - t0) * 1000)
            raise ReplaySyncError(
                step_id, "等待新特征超时 %.2fs（poll=%d）" % (timeout_s, polls),
                expected_type=expect_type, elapsed_ms=elapsed_ms,
                new_features=last_new, checkpoint_hint=checkpoint_hint)
        sleep_fn(float(poll_s))


def hash_file(path):
    h = hashlib.sha256()
    with open(str(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _body_list(doc, typ):
    if sw_com is None:
        return []
    try:
        return list(sw_com._value(doc, "GetBodies2", int(typ), True) or [])
    except Exception:  # noqa: BLE001
        return []


def _body_box_mm(body):
    try:
        box = sw_com._value(body, "GetBodyBox")
        if box is None:
            return None
        vals = [float(x) / sw_com.MM for x in box[:6]]
        return [min(vals[0], vals[3]), min(vals[1], vals[4]), min(vals[2], vals[5]),
                max(vals[0], vals[3]), max(vals[1], vals[4]), max(vals[2], vals[5])]
    except Exception:  # noqa: BLE001
        return None


def _union_box(boxes):
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), min(b[2] for b in boxes),
            max(b[3] for b in boxes), max(b[4] for b in boxes), max(b[5] for b in boxes)]


def _mass_props(doc):
    if sw_com is None:
        return {}
    try:
        return sw_com.mass_properties(doc) or {}
    except Exception:  # noqa: BLE001
        return {}


def _open_docs(app):
    if sw_com is None or app is None:
        return None
    try:
        docs = sw_com._value(app, "GetDocuments") or []
    except Exception:  # noqa: BLE001
        return None
    out = []
    for d in docs:
        try:
            out.append({"title": str(sw_com.doc_title(d) or ""),
                        "path": str(sw_com._value(d, "GetPathName") or "")})
        except Exception:  # noqa: BLE001
            pass
    return out


def probe_doc_facts(doc, app=None, name="", source_path=None, l2=None,
                    template_source_sha256=None, rebuild_ok=None):
    """从当前 SolidWorks 文档读取 T15 对比所需的稳定事实（只读，不保存）。"""
    if sw_com is None:
        raise RuntimeError("sw_com 不可用，无法读取 SolidWorks 文档")
    items = sw_com.tree_items(doc)
    names_kinds = [(str(n), str(k)) for n, k, _f in items]
    solids = _body_list(doc, 0)
    surfaces = _body_list(doc, 1)
    boxes = [_body_box_mm(b) for b in solids + surfaces]
    box = _union_box(boxes)
    faces = sum(len(list(sw_com._value(b, "GetFaces") or [])) for b in solids)
    edges = sum(len(list(sw_com._value(b, "GetEdges") or [])) for b in solids)
    mp = _mass_props(doc)
    if rebuild_ok is None:
        try:
            rebuild_ok = bool(doc.ForceRebuild3(False))
        except Exception:  # noqa: BLE001
            rebuild_ok = False
    skip_kinds = {"ProfileFeature", "RefPlane", "OriginProfileFeature",
                  "NotesAreaFtrFolder", "AmbientLight", "NativeConfigurationTableFeature"}
    major = [k for _n, k in names_kinds if k not in skip_kinds]
    bad = [n for n, _k in names_kinds
           if ("文件夹" in n) or ("BrokenDerivedPart" in n) or ("DerivedPartFolder" in n)]
    title = str(sw_com.doc_title(doc) or "")
    path = str(sw_com._value(doc, "GetPathName") or "")
    if source_path is None and path:
        source_path = path
    out = {
        "schema_version": 1,
        "name": str(name or title),
        "source": {
            "path": str(source_path or ""),
            "sha256": (hash_file(source_path) if source_path and os.path.isfile(str(source_path)) else None),
        },
        "doc": {
            "title": title,
            "solids": len(solids),
            "surface_bodies": len(surfaces),
            "faces": faces,
            "edges": edges,
            "bbox_mm": {
                "min": box[:3] if box else None,
                "max": box[3:] if box else None,
                "size": [box[3] - box[0], box[4] - box[1], box[5] - box[2]] if box else None,
            },
            "volume_mm3": round(float(mp.get("volume_mm3") or 0.0), 3),
            "area_mm2": round(float(mp.get("surface_area_mm2") or 0.0), 3),
            "rebuild_ok": bool(rebuild_ok),
            "bad_folders": bad,
        },
        "structure": {
            "tree_count": len(names_kinds),
            "sketch_count": sum(1 for _n, k in names_kinds if k == "ProfileFeature"),
            "major_feature_types": major,
            "features": [{"name": n, "kind": k} for n, k in names_kinds],
        },
        "l2": {
            "constraint_count": None,
            "driven_dimension_count": None,
            "max_face_deviation_mm": None,
            "intermediate_overshoot_mm": None,
            "key_dimensions": {},
        },
    }
    if l2:
        out["l2"].update(l2)
    docs = _open_docs(app)
    if docs is not None:
        out["doc"]["open_doc_titles"] = [d["title"] for d in docs]
        out["doc"]["extra_docs"] = [d for d in docs
                                    if not (d["title"] == title or (path and d["path"] == path))]
    if template_source_sha256 is not None:
        out["template_source_sha256"] = str(template_source_sha256)
    return out


def _atomic_write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))


class ReplayCheckpoint:
    """轻量检查点：每步成功后拷一份 SLDPRT + 记录四项回读，可定位/续跑。"""

    def __init__(self, root_dir, run_name="replay"):
        self.root = Path(root_dir)
        self.run_name = str(run_name or "replay")
        self.dir = self.root / self.run_name
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.dir / "index.json"
        if self.index_path.exists():
            try:
                self.state = json.loads(self.index_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                self.state = self._empty_state()
        else:
            self.state = self._empty_state()
            self._save()

    def _empty_state(self):
        return {"schema_version": 1, "run_name": self.run_name,
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "checkpoints": [], "failed": None}

    def _save(self):
        _atomic_write_json(self.index_path, self.state)

    def reset(self):
        self.state = self._empty_state()
        for p in self.dir.glob("[0-9][0-9]_*.SLDPRT"):
            try:
                p.unlink()
            except Exception:  # noqa: BLE001
                pass
        self._save()

    def record(self, step_id, feature_name, feature_type, snapshot,
               saved_doc_path=None, sync_result=None, extra=None):
        """记录一个已验证步骤；若给出 saved_doc_path 则复制为检查点文件。"""
        idx = len(self.state["checkpoints"]) + 1
        safe_step = "".join(ch if (ch.isalnum() or ch in "_-") else "_"
                            for ch in str(step_id or ("step%d" % idx)))
        cp_file = None
        if saved_doc_path and os.path.isfile(str(saved_doc_path)):
            cp_name = "%02d_%s.SLDPRT" % (idx, safe_step)
            dst = self.dir / cp_name
            shutil.copy2(str(saved_doc_path), str(dst))
            cp_file = str(dst)
        entry = {
            "index": idx,
            "step_id": str(step_id or ""),
            "feature_name": str(feature_name or ""),
            "feature_type": str(feature_type or ""),
            "snapshot": snapshot or {},
            "checkpoint_file": cp_file,
            "sync": sync_result or {},
            "extra": extra or {},
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.state["checkpoints"].append(entry)
        self.state["failed"] = None
        self._save()
        return entry

    def fail(self, step_id, error, elapsed_ms=None):
        """记录失败步骤和最近可用检查点提示，不删除已有检查点。"""
        last = self.latest_checkpoint()
        entry = {
            "step_id": str(step_id or ""),
            "error": str(error),
            "elapsed_ms": elapsed_ms,
            "last_checkpoint": last,
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.state["failed"] = entry
        self._save()
        return entry

    def latest_checkpoint(self):
        for entry in reversed(self.state.get("checkpoints") or []):
            f = entry.get("checkpoint_file")
            if f and os.path.isfile(f):
                return {"index": entry.get("index"),
                        "step_id": entry.get("step_id"),
                        "feature_name": entry.get("feature_name"),
                        "checkpoint_file": f,
                        "snapshot": entry.get("snapshot") or {}}
        return None

    def resume_info(self):
        """返回最近检查点与下一步索引；无可用检查点返回 next_step_index=1。"""
        last = self.latest_checkpoint()
        done = len(self.state.get("checkpoints") or [])
        return {"run_name": self.run_name,
                "next_step_index": (int(last.get("index") or 0) + 1) if last else 1,
                "completed_steps": [e.get("step_id") for e in self.state.get("checkpoints") or []],
                "latest": last,
                "last_failure": self.state.get("failed")}