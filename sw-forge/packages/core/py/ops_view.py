# -*- coding: utf-8 -*-
"""看图与剖切 op：view / section / capture。

从 ops_doc.py 按职责拆出；对外 op 名与参数保持不变。
"""

import contextlib
import os
import time

import shot
import sw_com
from sw_forge_runtime import _sw, _target_doc, log
from doc_helpers import _abs_path, _out_dir, _safe_stem, make_op_registry

OPS, op = make_op_registry()


def _as_int(args, key, default):
    try:
        val = args.get(key)
        return int(default if val is None else val)
    except (TypeError, ValueError):
        return default

def _diag_color_gate(doc, args, phase):
    """出图/看板前的诊断着色门禁（建模规范条 13）：带色默认拒拍，需显式放行。"""
    import ops_diag
    return ops_diag.color_gate(
        doc,
        allow_diag_color=bool(args.get("allow_diag_color")),
        allow_color_override=bool(args.get("allow_color_override")),
        auto_clear=bool(args.get("auto_clear_diag")),
        phase=phase,
    )

def _section_spec(args):
    """解析 view/capture 的可选 section 参数。

    None/False/空串/"off" = 不启用；True/{} = 默认 front 剖面；
    字符串 = 基准面名（等价 {"on": 名称}）；dict = 原样传给 section op。
    """
    raw = args.get("section")
    if raw is None or raw is False:
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text.lower() in ("off", "none", "false", "0", "no"):
            return None
        return {"on": text}
    if raw is True:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    raise sw_com.SwError(
        "BAD_REQUEST：section 只支持 true / 基准面名 / 对象"
        "（如 {\"on\":\"right\",\"reverse\":true}）")

def _snapshot_view_state(doc):
    """记录当前视角/平移/缩放；取不到的字段跳过，后面恢复时如实报告。"""
    state = {}
    try:
        mv = sw_com._value(doc, "ActiveView")
    except Exception as exc:  # noqa: BLE001
        log("view 取 ActiveView 失败: %s" % exc)
        return state
    if mv is None:
        return state
    for key, attr in (("orientation", "Orientation3"),
                      ("translation", "Translation3"),
                      ("scale", "Scale2")):
        try:
            state[key] = sw_com._value(mv, attr)
        except Exception as exc:  # noqa: BLE001
            log("view 记录 %s 失败: %s" % (attr, exc))
    return state

def _restore_view_state(doc, state):
    """按调用前快照恢复视角/平移/缩放，返回可读结果，不静默失败。"""
    out = {"attempted": bool(state), "restored": False, "errors": []}
    if not state:
        out["errors"].append("调用前没有取到视角状态")
        return out
    try:
        mv = sw_com._value(doc, "ActiveView")
    except Exception as exc:  # noqa: BLE001
        out["errors"].append("取 ActiveView 失败: %s" % exc)
        return out
    if mv is None:
        out["errors"].append("ActiveView 为空")
        return out
    # 先方向，再平移，最后缩放；某一步失败不影响剩余项继续尝试。
    for key, attr in (("orientation", "Orientation3"),
                      ("translation", "Translation3"),
                      ("scale", "Scale2")):
        if key not in state:
            continue
        try:
            setattr(mv, attr, state[key])
        except Exception as exc:  # noqa: BLE001
            out["errors"].append("%s 恢复失败: %s" % (attr, exc))
    try:
        sw_com._value(doc, "GraphicsRedraw2")
    except Exception:  # noqa: BLE001
        pass
    out["restored"] = not out["errors"]
    return out

class _TransientSection:
    """view/capture 内临时开剖面：拍前开，拍完（含异常）必关并恢复原视角。"""

    def __init__(self, doc, spec, dirty_before=None):
        self.doc = doc
        self.spec = spec
        self.dirty_before = dirty_before
        self.applied = None
        self.cleanup = None
        self.cleanup_error = ""
        self.view_state = {}
        self.view_restore = None
        self.dirty_restored = None
        self.dirty_after = None

    def __enter__(self):
        self.view_state = _snapshot_view_state(self.doc)
        try:
            self.applied = sw_com.section_view(self.doc, self.spec)
        except Exception:
            # 开剖面中途失败也别把半残剖面留给下一次出图。
            try:
                self.cleanup = sw_com.section_view(self.doc, {"remove": True})
            except Exception:  # noqa: BLE001
                pass
            raise
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            self.cleanup = sw_com.section_view(self.doc, {"remove": True})
        except Exception as cleanup_exc:  # noqa: BLE001
            self.cleanup_error = str(cleanup_exc)
            log("view/capture 关闭临时剖面失败: %s" % cleanup_exc)
        self.view_restore = _restore_view_state(self.doc, self.view_state)
        if self.dirty_before is False:
            try:
                if bool(sw_com.is_dirty(self.doc)):
                    # 剖视是显示态；调用前干净就尝试把仅由显示态带来的脏标记清掉，
                    # 清不掉也不谎报，交给回包 dirty 字段提示。
                    try:
                        self.doc.SetSaveFlag()
                    except Exception as exc:  # noqa: BLE001
                        log("view/capture SetSaveFlag 失败: %s" % exc)
                self.dirty_after = bool(sw_com.is_dirty(self.doc))
                self.dirty_restored = not self.dirty_after
            except Exception as exc:  # noqa: BLE001
                log("view/capture 检查剖视脏标记失败: %s" % exc)
        return False

    def fields(self):
        out = {
            "applied": bool(self.applied and self.applied.get("created")),
            "cleaned": bool(self.cleanup and self.cleanup.get("removed")),
            "viewRestored": bool(self.view_restore and self.view_restore.get("restored")),
            "spec": self.spec,
        }
        if self.applied:
            for src, dst in (("plane", "plane"),
                             ("offsetMm", "offsetMm"),
                             ("rotXDeg", "rotXDeg"),
                             ("rotYDeg", "rotYDeg"),
                             ("reverse", "reverse"),
                             ("cap", "cap")):
                if src in self.applied:
                    out[dst] = self.applied[src]
        if self.cleanup_error:
            out["cleanupError"] = self.cleanup_error
        if self.view_restore and self.view_restore.get("errors"):
            out["viewRestoreErrors"] = self.view_restore["errors"]
        if self.cleanup is not None:
            out["cleanupNote"] = self.cleanup.get("note", "")
        if self.dirty_restored is not None:
            out["dirtyRestored"] = bool(self.dirty_restored)
        return out

def _append_note(data, text):
    if not text or not isinstance(data, dict):
        return
    notes = data.get("notes")
    if not isinstance(notes, list):
        notes = [] if notes in (None, "") else [str(notes)]
    if text not in notes:
        notes.append(text)
    data["notes"] = notes

def _merge_gate_fields(data, gate):
    """把门禁结果挂到回包里，便于审计和调用方确认是否带诊断色。"""
    if not isinstance(data, dict) or not isinstance(gate, dict):
        return data
    data["colorGate"] = gate.get("status")
    if gate.get("diagnosticColor"):
        data["diagnosticColor"] = True
    if gate.get("formalColors"):
        data["formalColors"] = True
    if gate.get("cleared"):
        data["diagCleared"] = gate["cleared"]
    warnings = gate.get("warnings") or []
    if warnings:
        data["colorGateWarning"] = "；".join(str(w) for w in warnings)
    return data

@op
def view(args):
    """看图。

    0.3.1 起不再是"随手截一张 BMP，方向看你屏幕当时停在哪"：
      · 四个标准视角（iso / front / top / right）各切一次再截，方向确定；
      · SaveBMP 出 BMP 后拼成一张 PNG/JPG —— 视觉模型只吃 png/jpeg/webp/gif，
        BMP 会被直接拒，这是旧版看不了图的根因；
      · 同一张图上写体积、表面积、包围盒，图里图外两套证据一起给。

    仍然不抓窗口：SW 图形区是 OpenGL，PrintWindow 抓出来是黑的；抓屏要抢前台
    而且会带进别人的窗口。特征树/工具栏那部分由 inspect 的 features 文本覆盖。
    诊断着色门禁（条 13）：默认拒拍带诊断色模型（DIAG_TINT_ACTIVE /
    DIAG_COLOR_RESIDUE）；非诊断调色板覆盖（如 Hole Wizard 白色孔壁、模型正式配色）
    按 formal 自动告警放行并回 colorGate="bypass_formal"。内部校验图传
    allow_diag_color=true（回包 diagnosticColor=true），临时色可 auto_clear_diag=true
    先清再拍，调色板同色但确属正式配色传 allow_color_override=true；回包附 colorGate。

    可选临时剖视：section=true（默认 front）、section="right"/"基准面N"，
    或 section={"on":"right","reverse":true,"offset_mm":10}（字段同 section op）。
    调用内自动开剖面→拍照→关闭剖面→恢复调用前视角/平移/缩放；任一阶段失败都保证
    尝试清理，回包 result["section"] 给出 applied/cleaned/viewRestored 与错误，不静默。
    """
    _t_start = time.perf_counter()
    timing: dict[str, Any] = {}

    def _mark(key, t0):
        timing[key] = round((time.perf_counter() - t0) * 1000.0, 1)

    _t = time.perf_counter()
    sw = _sw(args)
    doc = _target_doc(sw, args)
    dirty_before = None
    try:
        dirty_before = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty_before = None

    # SW 里挂着对话框（文件打开框之类）时，切视角和 Zoomtofit 会被静默吞掉，
    # SaveBMP 截出来是上一帧的残留——一张"看着像但其实不是当前模型"的图比没图
    # 更坏，所以这里直接拒，而不是硬截。
    try:
        if bool(sw_com._value(sw, "CommandInProgress")):
            raise sw_com.SwError(
                "SW_BUSY：SolidWorks 正在等一个对话框或命令（CommandInProgress=true），"
                "这时候视角和 Zoomtofit 都不生效。先让用户把手上的对话框关掉再看图。"
            )
    except sw_com.SwError:
        raise
    except Exception:  # noqa: BLE001
        pass
    _mark("resolveMs", _t)

    _t = time.perf_counter()
    facts = {}
    try:
        facts = sw_com.geometry_snapshot(doc)
    except Exception as exc:  # noqa: BLE001
        log("view 取几何数字失败: %s" % exc)
    _mark("geometryMs", _t)

    # 看板图同样属于交付预览：与 capture 共用诊断着色门禁（条 13），带色默认拒出图。
    _t = time.perf_counter()
    gate = _diag_color_gate(doc, args, "view")
    _mark("gateMs", _t)
    section_spec = _section_spec(args)

    _t = time.perf_counter()
    title = str(args.get("title") or "").strip()
    if not title:
        try:
            p = sw_com.doc_path(doc)
            title = "%s   %s" % (sw_com.doc_title(doc), p if p else "（未保存）")
        except Exception:  # noqa: BLE001
            title = ""

    # 2026-12-14 加：截图前清选择集 + 临时关参考几何，结束后原样还原。
    # 否则刚 `feat_pick` 选中的面会带高亮框、`基准面1/基准轴1` 也一起入镜，
    # 出图里凭空多出来的线与面得逐个解释（#4 手轮的等轴测就吃了这个）。
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass
    ref_before = {}
    ref_before_doc = {}
    try:
        ref_before = sw_com.set_ref_geometry(
            sw, {"planes": False, "sketches": False, "origins": False, "axes": False})
        # 文档级是另一套开关，全局关了文档里仍可能显示（见 set_ref_geometry_doc）
        ref_before_doc = sw_com.set_ref_geometry_doc(
            doc, {"planes": False, "sketches": False, "origins": False, "axes": False})
    except Exception as exc:  # noqa: BLE001
        log("view 隐藏参考几何失败: %s" % exc)
    _mark("prepMs", _t)

    _t = time.perf_counter()
    raw_path = str(args.get("path") or "").strip()
    auto_path = not raw_path
    section_session = None
    section_ctx = (_TransientSection(doc, section_spec, dirty_before)
                   if section_spec is not None else contextlib.nullcontext())
    try:
        with section_ctx as section_session:
            result = shot.look(
                doc,
                out_path=raw_path,
                views=args.get("views"),
                total_w=args.get("width") or 1400,
                cols=args.get("cols") or 2,
                app=sw,
                title=title,
                facts=facts,
                quality=args.get("quality") or 88,
                keep_bmp=bool(sw_com.arg(args, "keepBmp", False)),
                annotate=bool(args.get("annotate", True)),
            )
        _mark("shotMs", _t)
        look_timing = result.pop("timing", None)
        if section_session is not None:
            result["section"] = section_session.fields()
            if not result["section"].get("cleaned"):
                _append_note(result, "临时剖面已尝试关闭，但 remove 回包 removed=false")
            if section_session.cleanup_error:
                _append_note(result, "临时剖面关闭失败：%s" % section_session.cleanup_error)
            vre = result["section"].get("viewRestoreErrors") or []
            if vre:
                _append_note(result, "剖视后视角恢复不完整：%s" % "；".join(str(x) for x in vre))
    finally:
        _t_restore = time.perf_counter()
        if ref_before_doc:
            try:
                sw_com.restore_ref_geometry_doc(doc, ref_before_doc)
            except Exception as exc:  # noqa: BLE001
                log("view 还原文档级参考几何失败: %s" % exc)
        if ref_before:
            try:
                sw_com.restore_ref_geometry(sw, ref_before)
            except Exception as exc:  # noqa: BLE001
                log("view 还原参考几何失败: %s" % exc)
        _mark("restoreMs", _t_restore)
    _t = time.perf_counter()
    try:
        if sw_com._doc_type(doc) == sw_com.SW_DOC_PART:
            result["geometry_diag"] = sw_com.geometry_diag(
                doc, volume_mm3=facts.get("volume_mm3") if isinstance(facts, dict) else None)
    except Exception as exc:  # noqa: BLE001
        log("view geometry_diag 失败: %s" % exc)
        result["geometryDiagError"] = str(exc)
    _mark("geometryDiagMs", _t)
    _t = time.perf_counter()
    dirty_after = None
    try:
        dirty_after = bool(sw_com.is_dirty(doc))
    except Exception:  # noqa: BLE001
        dirty_after = None
    _mark("dirtyCheckMs", _t)
    dirty_fields = shot.dirty_state_fields(dirty_before, dirty_after, "view")
    result.update(dirty_fields)
    if dirty_fields.get("dirtyNotice"):
        notes = result.get("notes")
        if not isinstance(notes, list):
            notes = [] if notes in (None, "") else [str(notes)]
        if dirty_fields["dirtyNotice"] not in notes:
            notes.append(dirty_fields["dirtyNotice"])
        result["notes"] = notes
    timing["look"] = look_timing
    timing["totalMs"] = round((time.perf_counter() - _t_start) * 1000.0, 1)
    result["timing"] = timing
    return _merge_gate_fields(result, gate)

# ---------------------------------------------------------------------------
# 2026-12-09 收口：hole / pattern / fillet / chamfer / shell 不再注册成 op。
#   这五个在 feature 包有等价工具（sw_feat_hole_simple / sw_feat_pattern /
#   sw_feat_fillet / sw_feat_chamfer / sw_feat_shell，feature 0.4.0 已实机验收），
#   而 core 这份从未进过 DSH 会话，两份都挂着只会让 op 表重复、模型不知该调哪个。
#   实现仍留在 sw_com（hole/pattern/fillet/chamfer/shell），要复用把 @op 加回来即可。
#   dimension 是 feature 包没有的，保留对外（唯一真缺的那个）。
# ---------------------------------------------------------------------------

@op
def section(args):
    """剖面视图：任意基准面 / 任意实体平面 + 偏移 + 双轴旋转，看零件内部。

    对应 SW 的「视图 > 显示 > 剖面视图」面板，字段一一对得上：
      剖面方法 平面/分区       -> zonal
      显示剖面盖 / 保留顶盖色  -> cap / keep_cap_color
      仅限图形的剖面           -> graphics_only
      剖面1：基准面 + 偏移 + 旋转X + 旋转Y + 反向 + 颜色
                               -> on|face_point_mm / offset_mm / rot_x_deg
                                  / rot_y_deg / reverse / cap_color

    "任意角度、任意空间任意面"三条路：
      ① 正交面：`{"on":"top"}` 这种，最常用；
      ② 自己建的斜基准面：先 `plane`（角度/多参考/过点平行都行）拿到 `基准面N`，
         再 `{"on":"基准面N"}`；
      ③ 直接点实体上的平面：`{"face_point_mm":[x,y,z]}`——斜面、键槽底面这类
         模型里现成的面都能当剖切面（曲面会报 NOT_PLANAR）。
    再加 `offset_mm` + `rot_x_deg/rot_y_deg`（绕面内两轴转），任意姿态都够。

    两个坑写在前面：
      · **剖面是显示状态不是特征**：inspect 的体积/面数/包围盒一个都不变，
        别拿数字当"切对了"的证据——要证据就 `view` 出图（SaveBMP 带剖切）。
      · `reverse=false`（默认）切掉的是**基准面法向所指那一侧**。拿上视基准面
        剖 y∈[0,60] 的件，默认会把整件切光（看起来一片空白），要 `reverse:true`。
      · 只想出一张带剖面的图就走 `view`/`capture` 的 `section` 参数（自动开、
        拍、关并恢复视角）；单独调本 op 时记得自己 `remove:true`。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    return sw_com.section_view(doc, args)

@op
def capture(args):
    """宽幅可控单视角截图（长件/工程图用）。

    view=iso/front/top/right；path 输出 .png（不给就自动落到 outDir，返回里带 autoPath）。
    width/height：SW 渲染像素（默认 2400x1000）；out_width/out_height：最终画布。
    zoom_out：ZoomToFit 后固定再退几档留边；margin_rounds：量到贴边时自动补退上限。
    zoom_features（或 zoom_feature）：特写抓拍模式，一个或多个特征名（列表或逗号分隔）。
    切完视角后选中这些特征 → ViewZoomToSelection 拉近取景 → 清选择集消除高亮 →
    再贴边退档/裁切；整剑图里护手只占约 530 px，特写可放大十倍以上。
    zoom_features 模式下 zoom_out 缺省为 3（整剑模式仍缺省 2），不走贴边自动退档；
    特写里周边零件伸出画面边缘属正常，目标特征由 ViewZoomToSelection 完整入镜。
    crop=true 按轮廓裁剪并等比居中；hide_refs=true 用全局开关临时隐藏
    基准面/草图/原点/轴并在结束后还原（比选择集+EditHide 稳，不依赖焦点）。
    bg（dark/mid/light/#RRGGBB）+ inspection=true：检查用临时显示——把背景切成
    纯色、把亮色实体（银/白）换成低 emission 中灰检查银，避免白底高光糊掉轮廓；
    拍完自动还原，不写入模型（inspection 未给 bg 时默认 dark）。
    scope=viewport（默认）走上面的视图渲染抓拍；scope=window 抓 SolidWorks 主窗
    整窗（含工具栏/图形区/底部状态栏）；scope=statusbar 只裁窗口底部状态栏，
    status_height 指定裁剪高度（像素，默认 140）。窗口/状态栏模式不会进入或退出
    草图编辑态，要验收“完全定义”请先在草图编辑态下调用。
    返回 clipped（退到上限仍贴边）、box、zoomRounds、zoomMode、zoomFeatures、
    bgApplied、inspection、inspectedBodies、notes（window/statusbar 返回 window 信息）。
    诊断着色门禁（条 13）：默认扫描诊断态与面/体材质覆盖，诊断色拒拍
    （DIAG_TINT_ACTIVE / DIAG_COLOR_RESIDUE）；非诊断调色板正式外观（如 Hole Wizard
    白色孔壁）自动告警放行；内部校验图显式 allow_diag_color=true
    （回包 diagnosticColor=true，只能内部看），确认临时色传 auto_clear_diag=true 先清再拍，
    调色板同色但确属正式配色传 allow_color_override=true。回包附 colorGate 状态。
    可选临时剖视：section=true / "right" / 基准面名 / 对象（同 section op 参数）；
    自动开剖面、拍照、关闭剖面并恢复调用前视角/平移/缩放，回包 result["section"]
    给出 applied/cleaned/viewRestored。窗口/状态栏模式也可带 section。
    """
    sw = _sw(args)
    doc = _target_doc(sw, args)
    scope = str(args.get("scope") or args.get("capture_scope") or "viewport").strip().lower()
    if scope in ("whole", "full", "screen"):
        scope = "window"
    if scope in ("status", "status_bar"):
        scope = "statusbar"
    if scope not in ("viewport", "window", "statusbar"):
        raise sw_com.SwError("BAD_REQUEST：scope 只支持 viewport/window/statusbar")
    # 诊断着色门禁（条 13）：诊断色拒拍；非诊断调色板正式外观自动告警放行；
# 内部校验图显式 allow_diag_color=true，临时色可 auto_clear_diag=true 先清再拍，
# 调色板同色但确属正式配色传 allow_color_override=true。
    gate = None
    if scope != "statusbar":
        gate = _diag_color_gate(doc, args, "capture")
    section_spec = _section_spec(args)
    dirty_before_section = None
    if section_spec is not None:
        try:
            dirty_before_section = bool(sw_com.is_dirty(doc))
        except Exception:  # noqa: BLE001
            dirty_before_section = None
    view = str(args.get("view") or "front").strip()
    out = str(args.get("path") or "").strip()
    auto_path = not out
    if auto_path:
        # 2026-12-16：不给路径不再报 BAD_REQUEST（生产流水里光这一条就废了 5 次调用）。
        # 默认落到 outDir：<文档标题>-<视角/范围>-<时间戳>.png，返回里带 path，够复用了。
        stamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            stem = _safe_stem(sw_com.doc_title(doc)) or "capture"
        except Exception:  # noqa: BLE001
            stem = "capture"
        label = view if scope == "viewport" else scope
        out = os.path.join(_out_dir(args), "%s-%s-%s.png" % (stem, _safe_stem(label) or "view", stamp))
    out = _abs_path(out)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    if scope != "viewport":
        notes = []
        section_session = None
        section_ctx = (_TransientSection(doc, section_spec, dirty_before_section)
                       if section_spec is not None else contextlib.nullcontext())
        with section_ctx as section_session:
            data = shot.capture_window(
                doc, out, app=sw, scope=scope,
                status_height=_as_int(args, "status_height", 140),
                settle_ms=_as_int(args, "settle_ms", 300),
                notes=notes,
            )
        data["op"] = "capture"
        data["doc"] = sw_com.doc_title(doc)
        data["scope"] = scope
        if auto_path:
            data["autoPath"] = True
            data["note"] = "没给 path，自动落到 %s（下次想固定位置就传 path）" % out
        if section_session is not None:
            data["section"] = section_session.fields()
            if not data["section"].get("cleaned"):
                _append_note(data, "临时剖面已尝试关闭，但 remove 回包 removed=false")
            if section_session.cleanup_error:
                _append_note(data, "临时剖面关闭失败：%s" % section_session.cleanup_error)
            vre = data["section"].get("viewRestoreErrors") or []
            if vre:
                _append_note(data, "剖视后视角恢复不完整：%s" % "；".join(str(x) for x in vre))
            try:
                dirty_after = bool(sw_com.is_dirty(doc))
            except Exception:  # noqa: BLE001
                dirty_after = None
            dirty_fields = shot.dirty_state_fields(
                dirty_before_section, dirty_after, "capture")
            data.update(dirty_fields)
            if dirty_fields.get("dirtyNotice"):
                _append_note(data, dirty_fields["dirtyNotice"])
        return _merge_gate_fields(data, gate)

    width = _as_int(args, "width", 2400)
    height = _as_int(args, "height", 1000)
    # 2026-12-13 改默认：out_* 不传就跟 width/height 一致。
    # 原来写死 2200x760，只要传了 width/height 就会得到一张四周大留白的画布
    # （三通管那张 2200x760，主体只占 (639,273)-(1167,705)）。
    out_w = _as_int(args, "out_width", width)
    out_h = _as_int(args, "out_height", height)
    zoom_raw = args.get("zoom_features")
    if zoom_raw in (None, "", []):
        zoom_raw = args.get("zoom_feature")
    if isinstance(zoom_raw, str):
        zoom_features = [p.strip() for p in zoom_raw.replace("，", ",").split(",") if p.strip()]
    elif isinstance(zoom_raw, (list, tuple)):
        zoom_features = [str(p).strip() for p in zoom_raw if str(p).strip()]
    else:
        zoom_features = []
    if zoom_features:
        # 特写：ViewZoomToSelection 本身贴得很紧，缺省再退 3 档给出呼吸空间；
        # 不用轮廓贴边自动退档（周边零件延伸出画面是特写的正常现象，且每轮
        # 重新 SaveBMP 测量很慢）。
        zoom_out = _as_int(args, "zoom_out", 3)
        margin_rounds = _as_int(args, "margin_rounds", 0)
    else:
        zoom_out = _as_int(args, "zoom_out", 2)
        margin_rounds = _as_int(args, "margin_rounds", 4)
    crop = bool(args.get("crop", True))
    hide_refs = bool(args.get("hide_refs", True))
    bg = args.get("bg")
    if bg is not None:
        bg = str(bg).strip() or None
    inspection = bool(args.get("inspection", False))
    kinds_raw = str(args.get("ref_kinds") or "planes,sketches,origins,axes")
    ref_kinds = [k.strip() for k in kinds_raw.replace("，", ",").split(",") if k.strip()]

    notes = []
    try:
        doc.ClearSelection2(True)
    except Exception:  # noqa: BLE001
        pass

    section_session = None
    section_ctx = (_TransientSection(doc, section_spec, dirty_before_section)
                   if section_spec is not None else contextlib.nullcontext())
    with section_ctx as section_session:
        data = shot.capture_single(
            doc, view, out, app=sw,
            width=width, height=height, out_width=out_w, out_height=out_h,
            zoom_out=zoom_out, margin_rounds=margin_rounds, crop=crop,
            hide_refs=hide_refs, ref_kinds=ref_kinds, notes=notes,
            zoom_features=zoom_features, bg=bg, inspection=inspection,
        )
        if zoom_features:
            try:
                doc.ViewZoomtofit2()
            except Exception:  # noqa: BLE001
                pass
    data["op"] = "capture"
    data["doc"] = sw_com.doc_title(doc)
    if auto_path:
        data["autoPath"] = True
        data["note"] = "没给 path，自动落到 %s（下次想固定位置就传 path）" % out
    if section_session is not None:
        data["section"] = section_session.fields()
        if not data["section"].get("cleaned"):
            _append_note(data, "临时剖面已尝试关闭，但 remove 回包 removed=false")
        if section_session.cleanup_error:
            _append_note(data, "临时剖面关闭失败：%s" % section_session.cleanup_error)
        vre = data["section"].get("viewRestoreErrors") or []
        if vre:
            _append_note(data, "剖视后视角恢复不完整：%s" % "；".join(str(x) for x in vre))
        try:
            dirty_after = bool(sw_com.is_dirty(doc))
        except Exception:  # noqa: BLE001
            dirty_after = None
        dirty_fields = shot.dirty_state_fields(
            dirty_before_section, dirty_after, "capture")
        data.update(dirty_fields)
        if dirty_fields.get("dirtyNotice"):
            _append_note(data, dirty_fields["dirtyNotice"])
    return _merge_gate_fields(data, gate)
