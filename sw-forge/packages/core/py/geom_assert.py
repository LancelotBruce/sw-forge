"""每 op 后的几何断言（K6 最小版）：特征数 + 实体数。

为什么不做体积：`inspect` 的质量属性在千面件上要 100+ s，日常每一步都跑
承担不起。特征数和实体数都是 <10 ms 的读，足够回答「这一步到底改了什么」：

- 本该建特征却一个没涨 → 假成功（`feat_shell` 回 ok 恒真、`feat_dome`
  恒返回 Void，这类 op 只能靠特征树前后差自证）；
- 镜像后实体数没翻倍 → 空镜像（`MIRROR_EMPTY` 已有自己的回滚，这里是第二道）。

第一版**只报告不抛错**：结果写进回包的 `data.geom`，附 `warning` 字段。
理由和 `progress_stalled` 一样——断言误杀会把能跑的路堵死，先攒数据再收紧。

挂载点与 `doc_guard` 一致：只在 `run_op` 这一处，写 op 前后各取一次快照。
开关：`SW_FORGE_GEOM_ASSERT=off`。
"""

import os
import time

import sw_com


_DISABLED = {"0", "off", "false", "no"}

# 这些 op 的成功判据就是「特征树多了东西」。build 不在内（可能只跑草图步），
# 草图三个 op 也不在内（加的是草图实体，不是特征）；feat_pick 只选面、
# feat_edit 只改参数，都不增特征。
_ADD_PREFIX = ("feat_", "hole_", "thread", "surf_")
_ADD_EXACT = {"plane", "axis", "combine"}
_ADD_EXEMPT = {"feat_pick", "feat_edit", "surf_stitch",
               # 2026-12-21：删特征/删草图是**减少**特征，用"必须多一个"判据必然误杀
               # （实测 feat_delete 删成功也回 geom.ok=false + "特征数没增"）。
               "feat_delete",
               # 2026-12-21：改名只动 Feature.Name、不动几何，特征数/体积前后恒等
               # （前端盖 V2 每组 rename 都回 geom.ok=false + "特征数没增" 误报）。
               "feat_rename",
               # 2026-12-21：压缩/解除压缩只切换特征开关，不新增节点；
               # 用"必须多一个"判据会误报 geom.ok=false。
               "feat_suppress", "feat_unsuppress"}


def enabled() -> bool:
    raw = str(os.environ.get("SW_FORGE_GEOM_ASSERT", "")).strip().lower()
    return raw not in _DISABLED


def expects_new_feature(op: str) -> bool:
    if op in _ADD_EXEMPT:
        return False
    return op in _ADD_EXACT or op.startswith(_ADD_PREFIX)


def _snapshot(doc) -> dict:
    """两个便宜的读数。取不到的记 -1，不猜、不抛。"""
    feats = -1
    solids = -1
    try:
        feats = int(sw_com._value(doc, "GetFeatureCount"))
    except Exception:  # noqa: BLE001
        feats = -1
    for call in (lambda: doc.GetBodies2(0, False),
                 lambda: doc.Extension.GetBodies2(0, False)):
        try:
            r = call()
            solids = 0 if r is None else len(list(r))
            break
        except Exception:  # noqa: BLE001
            continue
    return {"features": feats, "solids": solids}


def begin(sw, op, args, doc=None):
    """写 op 执行前取快照。拿不到文档就返回 None（断言跳过，不影响主流程）。"""
    if not enabled():
        return None
    if doc is None:
        name = str(args.get("doc") or "").strip()
        if not name:
            return None
        try:
            doc = sw_com.focus_doc(sw, name)
        except Exception:  # noqa: BLE001
            return None
    t0 = time.perf_counter()
    before = _snapshot(doc)
    probe_ms = (time.perf_counter() - t0) * 1000.0
    return {"op": op, "doc": doc, "before": before,
            "t0": t0, "probe_ms": probe_ms}


def end(ctx, reply) -> None:
    """写 op 结束后取快照、比对，把结果塞进回包。只报告。"""
    if not ctx or not isinstance(reply, dict):
        return
    data = reply.get("data")
    if not isinstance(data, dict):
        return
    t1 = time.perf_counter()
    after = _snapshot(ctx["doc"])
    probe_ms = ctx.get("probe_ms", 0.0) + (time.perf_counter() - t1) * 1000.0
    before = ctx["before"]
    ms = int((time.perf_counter() - ctx["t0"]) * 1000)
    notes = []
    ok = True

    d_feat = -1
    if before["features"] >= 0 and after["features"] >= 0:
        d_feat = after["features"] - before["features"]
    d_solid = -1
    if before["solids"] >= 0 and after["solids"] >= 0:
        d_solid = after["solids"] - before["solids"]

    if reply.get("ok") and expects_new_feature(ctx["op"]) and d_feat == 0:
        ok = False
        notes.append("特征数没增（%d→%d），这一步可能没真建出特征"
                     % (before["features"], after["features"]))
    if reply.get("ok") and ctx["op"] == "feat_mirror" and d_solid == 0 and d_feat <= 0:
        ok = False
        notes.append("镜像后实体数/特征数都没变（实体 %d→%d）"
                     % (before["solids"], after["solids"]))

    block = {
        "features": [before["features"], after["features"]],
        "solids": [before["solids"], after["solids"]],
        "delta": {"features": d_feat, "solids": d_solid},
        "ok": ok,
        "ms": ms,
        "probe_ms": int(probe_ms),
    }
    if notes:
        block["notes"] = notes
        # 不覆盖 op 自己的 warning（如 SWEEP_CUT_EMPTY 之类的已有提示）
        existing = data.get("warning")
        data["warning"] = "；".join([x for x in (existing, "；".join(notes)) if x])
    data["geom"] = block
