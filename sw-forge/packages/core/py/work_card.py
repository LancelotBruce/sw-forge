"""开工卡闸门：把「开工前先写判据」从约定变成代码可检查的前置条件。

背景：规范条 1 要求动手前写验收判据（特征树、实体数、体积、包围盒），
条 8 要求每步四项回读，条 9 要求单实体零件出现多实体立即回滚。条文光写在
文档里，只有模型主动读才生效；一旦跳过，事后只能靠人工对账发现。

三档，开关 `SW_FORGE_CARD_GATE`：

  off   完全不介入
  warn  默认。只报告不拦：回包里带 `data.card`（缺卡、缺项、实体数不符），
        模型每一步都被提醒一次，而不会把正在做的活卡死。
  on    强制。几何写 op 缺卡/卡不合规 → `NO_WORK_CARD` 直接拒；
        save/export 前实体数与卡不符 → `MULTI_SOLID_VIOLATION` 直接拒（存盘之前拒，
        不会先写盘再报错）。

卡文件：`$SW_FORGE_WORK\\cards\\<文档名>.json`（文档标题或路径主名都认）。

  {
    "version": 1,
    "part": "滚花螺母_v5",
    "solidCount": 1,
    "features": ["凸台-拉伸1", "草图2"],
    "volumeMm3": 1234.5,
    "volumeTolPct": 2,
    "bboxMm": [40, 40, 20],
    "note": "本轮只改一端过渡圆角"
  }

必填：part / solidCount / features（非空数组）。体积与包围盒缺了只提醒，
不拦——它们常要等第一次回读才有数。

可选（T14）：`capabilities`（vision / sw_bridge / shell / reviewer）与
`references`（图片/PDF 参考路径）。图片任务卡声明 `capabilities.vision="no"` 时，
写操作会在视觉预检处被 `NEEDS_VISION` 拦住；缺省不阻塞老卡。

可选（T46/T11，2027-01-01）：
  · `drawingNominalMm`（`[x,y,z]` 或 `{x,y,z}` / `{length,width,height}`）：
    图纸名义尺寸；回包带模型 bbox 时做独立核对，不允许用模型 bbox 反写名义尺寸。
    可配 `drawingBboxToleranceMm`（默认 0.5 mm）。
  · `unbuiltItems` / `pendingReview`：未建项单列待复核（不混进已完成特征清单）。

口径：闸门只认卡，不猜意图；内部异常一律放行，只在回包里留一行备注——闸门
自己不许把桥搞挂。
"""

import json
import os

import paths
import sw_com
import vision_gate


_MODES = {"off": "off", "0": "off", "false": "off", "no": "off",
          "on": "on", "1": "on", "true": "on", "yes": "on", "enforce": "on"}

# 会改几何的 op：缺卡要报（on 档要拦）。save/export 不在此列，它们只核实体数。
_GEOM_EXACT = {
    "build", "sketch", "sketch_face", "sketch_convert", "sketch_offset",
    "sketch_mirror", "dimension", "plane", "axis", "sheet_metal",
    "assembly", "motion", "combine", "param_set", "param_equation", "cosmetic_thread",
    "mesh_import",
}
_GEOM_PREFIX = ("feat_", "hole_", "thread", "surf_")

_REQUIRED = ("part", "solidCount", "features")
_SOFT = ("volumeMm3", "bboxMm")

_TEMPLATE = (
    '{"version":1,"part":"<零件名>","solidCount":1,'
    '"features":["<特征名1>","<特征名2>"],"volumeMm3":0,"volumeTolPct":2,'
    '"bboxMm":[0,0,0],"note":"<本轮只改什么>"}'
)


def _triple(value):
    """把 [x,y,z] 或 {x,y,z}/{length,width,height} 归一成三个 float；不合法返回 None。"""
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            return [float(x) for x in value]
        except (TypeError, ValueError):
            return None
    if isinstance(value, dict):
        for keys in (("x", "y", "z"), ("xMm", "yMm", "zMm"),
                     ("length", "width", "height"),
                     ("lengthMm", "widthMm", "heightMm")):
            if all(k in value for k in keys):
                try:
                    return [float(value[k]) for k in keys]
                except (TypeError, ValueError):
                    return None
        size = value.get("size_mm") or value.get("sizeMm")
        if isinstance(size, (list, tuple)) and len(size) == 3:
            return _triple(size)
    return None


def _card_nominal_raw(card):
    if not isinstance(card, dict):
        return None, None
    for key in ("drawingNominalMm", "drawingNominal", "drawingNominalSizeMm",
                "drawingSizeMm"):
        if key in card and card.get(key) is not None:
            return key, card.get(key)
    return None, None


def _card_nominal(card):
    _key, raw = _card_nominal_raw(card)
    return _triple(raw)


def _card_pending_items(card):
    if not isinstance(card, dict):
        return []
    raw_items = []
    for key in ("unbuiltItems", "pendingReview", "pendingItems", "notBuiltItems"):
        val = card.get(key)
        if val is None:
            continue
        if isinstance(val, (list, tuple)):
            raw_items.extend(list(val))
        else:
            raw_items.append(val)
    out = []
    for raw in raw_items:
        if isinstance(raw, str):
            item, reason = raw.strip(), ""
        elif isinstance(raw, dict):
            item = str(raw.get("item") or raw.get("feature") or raw.get("name")
                       or raw.get("title") or "").strip()
            reason = str(raw.get("reason") or raw.get("note") or raw.get("issue") or "").strip()
        else:
            continue
        if not item:
            continue
        out.append({"item": item, "reason": reason, "status": "pending_review"})
    return out


def _bbox_size_from_data(data):
    """从回包 data 里取模型 bbox 尺寸 [x,y,z]；取不到返回 None（不猜）。"""
    if not isinstance(data, dict):
        return None
    candidates = [data.get("bbox"), data.get("tightBboxMm"),
                  data.get("bboxMm"), data.get("bbox_mm")]
    for cand in candidates:
        if isinstance(cand, dict):
            size = _triple(cand.get("size_mm") or cand.get("sizeMm")
                           or cand.get("size"))
            if size is not None:
                return size
        if isinstance(cand, (list, tuple)) and len(cand) == 3:
            size = _triple(cand)
            if size is not None:
                return size
    return None


_CARD_BBOX_TOL_MM = 0.5


def mode() -> str:
    raw = str(os.environ.get("SW_FORGE_CARD_GATE", "")).strip().lower()
    return _MODES.get(raw, "warn")


def is_geom(op) -> bool:
    op = str(op or "")
    return op in _GEOM_EXACT or op.startswith(_GEOM_PREFIX)


def card_dir() -> str:
    try:
        base = paths.work_dir()
    except Exception:  # noqa: BLE001
        base = os.getcwd()
    return os.path.join(base, "cards")


def doc_label(doc) -> str:
    try:
        return str(sw_com.doc_title(doc) or "").strip() or "未命名件"
    except Exception:  # noqa: BLE001
        return "未命名件"


def card_path_for(doc) -> str:
    """按文档标题/路径主名找卡；找不到返回空串（调用方按缺卡处理）。"""
    names = []
    try:
        title = str(sw_com.doc_title(doc) or "").strip()
        if title:
            names.append(title)
    except Exception:  # noqa: BLE001
        pass
    try:
        path = str(sw_com.doc_path(doc) or "").strip()
        if path:
            names.append(os.path.splitext(os.path.basename(path))[0])
    except Exception:  # noqa: BLE001
        pass
    folder = card_dir()
    for name in dict.fromkeys(names):
        candidate = os.path.join(folder, name + ".json")
        if os.path.isfile(candidate):
            return candidate
    return ""


def load(path: str):
    """读卡，返回 (card, problems)。problems 非空即不合规。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            card = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        return None, ["卡读不出来：%s" % exc]
    if not isinstance(card, dict):
        return None, ["卡不是 JSON 对象"]
    problems = ["缺 %s" % key for key in _REQUIRED if key not in card]
    feats = card.get("features")
    if "features" in card:
        if not isinstance(feats, list):
            problems.append("features 要是数组")
        elif not feats:
            problems.append("features 是空数组")
    if "solidCount" in card:
        try:
            count = int(card.get("solidCount"))
        except (TypeError, ValueError):
            problems.append("solidCount 要是整数")
        else:
            if count < 1:
                problems.append("solidCount 至少为 1")
    if "capabilities" in card:
        try:
            vision_gate.normalize_capabilities(card.get("capabilities"))
        except vision_gate.VisionError as exc:
            problems.append("capabilities 不合规：%s" % exc)
    if "references" in card and card.get("references") is not None:
        if not isinstance(card.get("references"), (str, list, tuple)):
            problems.append("references 要是路径字符串或路径数组")
    nominal_key, nominal_raw = _card_nominal_raw(card)
    if nominal_key is not None and _triple(nominal_raw) is None:
        problems.append("%s 要是 [x,y,z] 或 {x,y,z}/{length,width,height} 三个数" % nominal_key)
    if "drawingBboxToleranceMm" in card and card.get("drawingBboxToleranceMm") is not None:
        try:
            if float(card.get("drawingBboxToleranceMm")) < 0:
                problems.append("drawingBboxToleranceMm 不能为负数")
        except (TypeError, ValueError):
            problems.append("drawingBboxToleranceMm 要是数字")
    for key in ("unbuiltItems", "pendingReview", "pendingItems", "notBuiltItems"):
        if key in card and card.get(key) is not None:
            val = card.get(key)
            if not isinstance(val, (list, tuple, str, dict)):
                problems.append("%s 要是数组/字符串/对象" % key)
    return card, problems


def _solids(doc):
    """数实体。取不到返回 None，不猜、不抛（与 geom_assert 同口径）。"""
    for call in (lambda: doc.GetBodies2(0, False),
                 lambda: doc.Extension.GetBodies2(0, False)):
        try:
            result = call()
            return 0 if result is None else len(list(result))
        except Exception:  # noqa: BLE001
            continue
    return None


# ---------------------------------------------------------------- 派发前

def begin(op, args, doc):
    """派发前校验，返回上下文 dict 给 end 用；内部异常一律放行。"""
    level = mode()
    if level == "off":
        return None
    op = str(op or "")
    if not (is_geom(op) or op in ("save", "export")):
        return None
    try:
        if doc is None:
            # 拿不到已解析的文档对象（doc_guard 关着或本 op 未被其覆盖）：
            # 只提醒不拦——没有可靠身份就不能凭空扣一顶"缺卡"的帽子。
            return {"level": level, "op": op, "path": "",
                    "note": "未解析到文档对象，开工卡未校验"}

        path = card_path_for(doc)
        if not path:
            label = doc_label(doc)
            fix = "先建 %s\\%s.json，模板 %s" % (card_dir(), label, _TEMPLATE)
            if level == "on" and is_geom(op):
                raise sw_com.SwError(
                    "NO_WORK_CARD：%s 要改几何，但「%s」名下没有开工卡。规范条 1 "
                    "要求动手前先写验收判据（特征树、实体数、体积、包围盒）。%s"
                    % (op, label, fix))
            return {"level": level, "op": op, "path": "",
                    "note": {"ok": False,
                             "problems": ["「%s」没有开工卡" % label], "fix": fix}}

        card, problems = load(path)
        if problems:
            fix = "修 %s 后重发；模板 %s" % (path, _TEMPLATE)
            if level == "on" and is_geom(op):
                raise sw_com.SwError(
                    "NO_WORK_CARD：开工卡不合规（%s）：%s。按规范条 1 先把卡填完整"
                    "（必填 part / solidCount / features 非空）。%s"
                    % (path, "、".join(problems), fix))
            return {"level": level, "op": op, "path": path, "card": card,
                    "note": {"ok": False, "problems": problems, "fix": fix}}

        ctx = {"level": level, "op": op, "path": path, "card": card,
               "soft": [key for key in _SOFT if not card.get(key)]}

        # 存盘/导出前核实体数：拒在写盘之前，语义才站得住。
        if op in ("save", "export"):
            try:
                expect = int(card.get("solidCount"))
            except (TypeError, ValueError):
                expect = None
            actual = _solids(doc)
            if expect is not None and actual is not None and actual != expect:
                # 仅草图阶段（0 实体）的中间 save：常见于 build 先把草图落盘、
                # 下一步拉伸才出实体。卡是按最终件写的 solidCount=1，这里不能
                # 一刀切把中间保存也拒了；放行但明确标注，最终交付仍要实体数达标。
                if op == "save" and actual == 0 and expect >= 1:
                    ctx["note"] = {
                        "ok": True,
                        "expectSolids": expect,
                        "actualSolids": 0,
                        "intermediate": True,
                        "detail": "当前为仅草图阶段（0 实体），允许中间保存；出实体后仍需匹配 solidCount=%d" % expect,
                    }
                    return ctx
                fix = ("规范条 9：单实体零件出现多实体立即回滚该步；若确实要多实体，"
                       "先改 %s 的 solidCount 再存。" % path)
                if level == "on":
                    raise sw_com.SwError(
                        "MULTI_SOLID_VIOLATION：开工卡写的是 %d 个实体，当前 %d 个，"
                        "拒绝 %s。%s" % (expect, actual, op, fix))
                ctx["note"] = {"ok": False, "expectSolids": expect,
                               "actualSolids": actual, "fix": fix}
        return ctx
    except sw_com.SwError:
        raise
    except Exception as exc:  # noqa: BLE001
        return {"level": level, "op": op, "path": "",
                "note": "开工卡校验异常已放行：%s" % exc}


# ---------------------------------------------------------------- 派发后

def end(ctx, reply) -> None:
    """派发后：把卡状态挂进回包。只报告，不改变 op 结果。"""
    if not ctx or not isinstance(reply, dict):
        return
    data = reply.get("data")
    if not isinstance(data, dict):
        return
    report = {"mode": ctx.get("level", "warn"), "card": ctx.get("path", "")}
    note = ctx.get("note")
    if isinstance(note, dict):
        report.update(note)
    elif note:
        report["note"] = note
    if ctx.get("soft"):
        report["softMissing"] = ctx["soft"]

    card = ctx.get("card")
    if isinstance(card, dict):
        report.setdefault("ok", True)
        report["part"] = card.get("part")
        try:
            expect = int(card.get("solidCount"))
        except (TypeError, ValueError):
            expect = None
        geom = data.get("geom")
        solids = geom.get("solids") if isinstance(geom, dict) else None
        actual = solids[1] if isinstance(solids, (list, tuple)) \
            and len(solids) >= 2 else None
        if expect is not None:
            report["expectSolids"] = expect
        # solids 取不到时 geom_assert 给 -1（装配体等没有 Part 的实体口径）——按未知处理，不判违规。
        if actual is not None and actual >= 0 and expect is not None and actual != expect:
            if isinstance(note, dict) and note.get("intermediate") and actual == 0:
                report["ok"] = True
                report.pop("fix", None)
            else:
                report["ok"] = False
                report["actualSolids"] = actual
                report["fix"] = ("规范条 9：单实体零件出现多实体立即回滚该步；若确实要"
                                 "多实体，先改 %s 的 solidCount 再继续。" % report["card"])
    data["card"] = report
    # T46/T11：未建项单列待复核；图纸名义尺寸 vs 模型 bbox 独立核对。
    pending = _card_pending_items(card)
    if pending:
        report["pendingReview"] = pending
        report["manualReviewRequired"] = True
    nominal = _card_nominal(card)
    if nominal is not None:
        try:
            tol = float(card.get("drawingBboxToleranceMm", _CARD_BBOX_TOL_MM))
        except (TypeError, ValueError):
            tol = _CARD_BBOX_TOL_MM
        card_bbox = _triple(card.get("bboxMm"))
        actual_bbox = _bbox_size_from_data(data)
        check = {
            "independentCheck": True,
            "drawingNominalMm": nominal,
            "modelBboxMm": actual_bbox,
            "toleranceMm": tol,
            "status": "pending",
        }
        if card_bbox is not None:
            diffs = [round(card_bbox[i] - nominal[i], 3) for i in range(3)]
            card_ok = max(abs(x) for x in diffs) <= tol
            check["cardBboxMm"] = card_bbox
            check["cardVsNominalDiffMm"] = diffs
            check["cardMatchesNominal"] = card_ok
            if not card_ok:
                check["note"] = ("开工卡 bboxMm 与图纸名义尺寸不一致；以图纸标注为准，"
                                 "不要用模型 bbox 反写图纸名义尺寸")
        if actual_bbox is not None:
            diffs = [round(actual_bbox[i] - nominal[i], 3) for i in range(3)]
            max_diff = max(abs(x) for x in diffs)
            ok = max_diff <= tol
            check["modelVsNominalDiffMm"] = diffs
            check["maxAbsDiffMm"] = round(max_diff, 3)
            check["ok"] = ok
            check["status"] = "ok" if ok else "mismatch"
            if not ok:
                msg = ("模型 bbox %s 与图纸名义尺寸 %s 不一致（最大差 %.2f mm > 容差 %.2f mm）；"
                       "按独立核对口径单列复核，勿用模型 bbox 反写图纸名义尺寸"
                       % (actual_bbox, nominal, max_diff, tol))
                check["note"] = msg
                report["ok"] = False
                report.setdefault("warnings", []).append(msg)
        elif check["status"] == "pending":
            check["note"] = "本回包未携带模型 bbox（需 build/inspect 回读后再核对）"
        report["drawingBboxCheck"] = check
