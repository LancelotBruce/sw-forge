"""写操作的文档守卫：把 SKILL 铁律 2 从「约定」变成代码强制。

背景（2026-12-20）：一刀凸台 + 一张草图建到了用户正在改的
`阐释者-v8.SLDPRT` 上，靠体积 1050367.1 → 1050367.125 事后对账才发现。
根因是写 op 不带 doc 时静默落到「当前活动文档」，而活动文档会被面板/
别的会话的一次 status 或 capture 切走。铁律 2 写了「一律显式带 doc」，
但代码层从来没有强制过——只有文档在喊，桥自己不做主。

四道闸，全部在 `run_op` 派发前执行（一处生效，不散进 91 个 op）：

1. DOC_REQUIRED —— 写 op 没带 doc 直接拒，不再落活动文档。
2. DOC_AMBIGUOUS —— doc 裸名同时匹配多个已打开文档时拒绝猜测，要全路径。
3. USER_DOC_UNCONFIRMED —— 目标是数据目录（out/tests）之外的件，且盘上
   指纹（size + mtime_ns）与上次确认时不同时，要求 `own_user_doc: true`。
   这是「绑定校验」：确认过就把指纹记下来，之后没变就不打扰；我们自己的
   save 成功后会刷新指纹，所以不会自己拦自己。
4. SW_INSTANCE_MISMATCH（M3，2026-12-21）—— 目标身份绑定：
   `{PID, configuration, update_stamp}`。第一次写某文档时记录当前身份到
   `doc-bindings.json`；之后每次写前核对 COM 当前连的 SW 实例 PID
   （ISldWorks.GetProcessID）、文档活动配置、`IModelDoc2.GetUpdateStamp`。
   三者任一变化即结构化拒绝，不自动改连前台/别的实例。独立进程执行
   `sw_com.rollback`/`sw_com.save` 改了同一件也会让 update_stamp 变化。确认
   目标无误后加 `rebind_doc:true` 重发；写前校验通过后，写成功会刷新绑定，
    写操作在 handler 中失败时也会吸收本次调用自身造成的 update_stamp 变化
    （例如 FeatureFillet3 返回空仍会让 GetUpdateStamp 加 2），避免下一次
    save 被误判成外部改档。PID / configuration 变化仍不吸收。

关掉：环境变量 `SW_FORGE_DOC_GUARD=off`（排查期用）。

口径说明：
- 「写 op」按名字判定，`feat_` / `hole_` / `thread` / `surf_` 走前缀，
  其余列在 `_WRITE_EXACT`。出图类 `drawing_*` 暂不列——它们改的是工程图
  文档，误伤成本高、收益低，先不放进第一版。
- 未命名的内存件（没存过盘）没有盘上身份，K1 指纹层跳过，但 M3 身份仍以
  标题为键保存在进程内存里（桥 reload 后重绑）。
- 读不到 PID / configuration / update_stamp 时按 `SW_DOCUMENT_STATE_UNAVAILABLE`
  拒绝，不带着无法验证的状态继续写。
"""

import json
import os
import time

import paths
import sw_com


_DISABLED = {"0", "off", "false", "no"}

_WRITE_EXACT = {
    "build", "sketch", "sketch_face", "sketch_convert", "sketch_offset",
    "sketch_mirror", "dimension", "plane", "axis", "section", "save",
    "material", "set_props", "sheet_metal", "assembly", "motion",
    "combine", "undo", "redo", "param_set", "param_equation", "param_config",
    "cosmetic_thread", "verify_delivery", "sketch_cleanup",
}
_WRITE_PREFIX = ("feat_", "hole_", "thread", "surf_")
# 不归文档身份守卫（不绑定当前活动文档）但会写文件 / 改工程图 / 建文档的 op。
# discovery 的风险分类不能用 is_write 的窄集合，否则这些 op 会被当成只读。
_ARTIFACT_WRITE_OPS = {
    "export", "bom",
    "drawing", "drawing_annotate", "drawing_dimension", "drawing_dimensions",
    "drawing_export", "drawing_section", "drawing_title", "drawing_tolerance",
    "drawing_roughness", "drawing_datum", "drawing_gtol",
    "dwg_bom", "dwg_detail_view", "dwg_sheet",
    "view", "capture",
}
_UNITS_WRITE_KEYS = (
    "linear", "linearUnit", "linear_unit", "angular", "angularUnit", "angular_unit",
    "decimals", "decimalPlaces", "decimal_places", "angularDecimals", "angular_decimals",
    "linearFormat", "linear_format", "linearDisplay", "linear_display",
    "fractionDenominator", "fraction_denominator", "roundToFraction", "round_to_fraction",
)
_READ_DISPLAY_OPS = {"capture", "view"}

_IDENTITY_FIELDS = ("processId", "configuration", "updateStamp")
_BOOL_TRUE = {"1", "true", "yes", "on", "y"}
_BOOL_FALSE = {"0", "false", "no", "off", "n", ""}

_ACKS = {"data": None}
_BINDS = {"data": None}
_UNTITLED_BINDS = {}
_PENDING = {"path": "", "doc": None, "sw": None, "identity": None, "title": ""}
# 记录本桥最近一次成功写 op 的文档身份。SolidWorks 的 updateStamp 有时在写 API
# 返回后还会再跳一次（实测 254→256），紧跟着的 save 会被误判成外部改档；只对
# 同 PID/同配置/同文档且仅 updateStamp 变化、短时间内的 save 放行并自动重绑。
_RECENT_WRITE = {"data": None}
_RECENT_WRITE_TTL_S = 600.0


def enabled() -> bool:
    raw = str(os.environ.get("SW_FORGE_DOC_GUARD", "")).strip().lower()
    return raw not in _DISABLED


def read_only() -> bool:
    """服务端只读总闸：SW_FORGE_READ_ONLY=1 时禁止所有 risk=write 的 op。"""
    raw = str(os.environ.get("SW_FORGE_READ_ONLY", "")).strip().lower()
    return raw in ("1", "true", "yes", "on")


def last_doc():
    """本次校验解析出来的文档对象，给 `geom_assert` 复用，避免重复激活。"""
    return _PENDING.get("doc")


def last_identity():
    """本次校验读到的目标身份（PID / configuration / update_stamp），给计划摘要复用。"""
    ident = _PENDING.get("identity")
    return dict(ident) if isinstance(ident, dict) else None


def is_write(op: str, args=None) -> bool:
    """是否写 op；带 args 时识别按 action/dry_run 区分只读的混合 op。

    不带 args 时仍按操作名保守判定（给风险展示用，assembly/sketch_cleanup
    都算写）。run_op 传真实 args，所以：
      - assembly 的 list/status/gear_check 是只读，不触发文档身份守卫；
      - sketch_cleanup 只有 dry_run=true 才是只读，默认会删草图，算写。
    """
    name = str(op or "")
    if isinstance(args, dict):
        if name == "assembly":
            action = str(args.get("action") or "list").strip().lower()
            if action in ("list", "status", "gear_check"):
                return False
        if name == "motion":
            action = str(args.get("action") or "list").strip().lower().replace("-", "_")
            if action in ("build_profiles", "profiles", "dual_motor_profiles", "profile_curves"):
                return False
        if name == "sketch_cleanup" and bool(args.get("dry_run", False)):
            return False
    if name == "units":
        if not isinstance(args, dict):
            return True
        return any(args.get(k) not in (None, "") for k in _UNITS_WRITE_KEYS)
    return name in _WRITE_EXACT or name.startswith(_WRITE_PREFIX)


def risk(op: str, args=None) -> str:
    """discovery / 目录展示用的统一风险分类：read 或 write。

    不能直接复用 is_write：is_write 只管需要文档身份守卫的窄集合，刻意不含
    工程图 / 文件输出 / 截图类 op，直接拿它当风险会把 export、drawing_*、bom
    等标成只读。这里先沿用 is_write，再补独立产物写入集合。
    """
    name = str(op or "")
    if is_write(name, args):
        return "write"
    if name in _ARTIFACT_WRITE_OPS:
        return "write"
    return "read"


def needed(op, args) -> bool:
    return enabled() and is_write(str(op or ""), args)


def split_args(args):
    """拆出 M3 控制字段 `rebind_doc`，返回 (clean_args, rebind_flag)。"""
    clean = dict(args or {})
    raw = clean.pop("rebind_doc", False)
    if isinstance(raw, bool):
        return clean, raw
    if isinstance(raw, (int, float)):
        return clean, bool(raw)
    text = str(raw).strip().lower()
    if text in _BOOL_TRUE:
        return clean, True
    if text in _BOOL_FALSE:
        return clean, False
    raise sw_com.SwError("BAD_REQUEST：rebind_doc 必须是布尔值（true/false）")


# ---------------------------------------------------------------- 四道闸

def check(sw, op, args, rebind=False) -> str:
    """派发前的校验。通过返回 ''（或 user-doc-confirmed），被拦抛 SwError。"""
    _PENDING.update(path="", doc=None, sw=None, identity=None, title="")
    name = str(args.get("doc") or "").strip()
    if not name:
        # 2026-12-24：只给“用 status 看”还不够，多会话/排队时调用方要反复试。
        # 异常路径上顺手列出当前打开的标题（枚举失败不影响原拦截）。
        doc_hint = ""
        try:
            opened = [str(sw_com.doc_title(d) or "").strip()
                      for d in sw_com.open_documents(sw)]
            opened = [t for t in opened if t][:10]
            if opened:
                doc_hint = ("\n当前打开的文档：%s。把其中一个标题作为 doc 传入；"
                            "若列表为空，先 open/dev_new 建目标件。"
                            % "、".join(opened))
        except Exception:  # noqa: BLE001
            doc_hint = ""
        raise sw_com.SwError(
            "DOC_REQUIRED：%s 是写操作，必须显式给 doc（文档标题或全路径）。"
            "不带 doc 会落到「当前活动文档」，而活动文档会被面板或别的会话的"
            "一次 status/capture 切走——2026-12-20 就是这样把特征建到了用户"
            "正式件上。先用 status 看有哪些文档，再把 doc 写明。" % op + doc_hint
        )
    _reject_ambiguous(sw, name)
    doc = sw_com.focus_doc(sw, name)
    title = sw_com.doc_title(doc) or ""
    _PENDING["doc"] = doc
    _PENDING["sw"] = sw
    _PENDING["title"] = title
    path = sw_com.doc_path(doc) or ""
    _PENDING["path"] = path
    identity = _capture_identity(sw, doc)
    _PENDING["identity"] = identity

    need_bind, mismatch = _identity_state(path, title, identity)
    if mismatch and not rebind and op == "save" \
            and _only_update_stamp_mismatch(mismatch) \
            and _recent_write_matches(path, title, identity):
        # 写 op 刚成功、紧跟的 save 只差 updateStamp：同一 PID/配置/文档，属写 API
        # 落地后的二次跳号（after_op 抓到的还是中间值）。保存同一文档不改变目标，
        # 自动刷新绑定放行；PID/配置/路径不匹配或超时仍走下面的人工确认拦截。
        rebind = True
    if mismatch:
        if not rebind:
            pid_changed = any(field == "processId" for field, _, _ in mismatch)
            restart_hint = (
                "检测到 SolidWorks 进程 PID 已变化（常见于强杀/重启 SW 后重开目标）；"
                "确认这正是重启后重开的那张图/零件，再加 rebind_doc:true 重发即可。"
                if pid_changed else
                "常见原因：目标被切了实例/配置，或外部独立进程（如 sw_com.rollback、"
                "sw_com.save）改过文档使 update_stamp 变化；"
            )
            raise sw_com.SwError(
                "SW_INSTANCE_MISMATCH：%s 的目标身份与上次绑定不一致，本次未执行。%s"
                "%s本桥不会自动改连前台或别的实例。"
                "确认目标无误后加 rebind_doc:true 重发（写成功会自动刷新绑定）。"
                % (op, _mismatch_text(mismatch), restart_hint)
            )

    if not path:
        # 未命名内存件没有盘上身份：K1 不适用，但 M3 身份仍按标题在内存里绑定。
        if need_bind or rebind:
            _bind_set("", title, identity)
        return ""

    if _inside_work(path):
        if need_bind or rebind:
            _bind_set(path, title, identity)
        return ""

    cur = _fingerprint(path)
    ack = _acks().get(_key(path))
    if cur and isinstance(ack, dict) \
            and ack.get("size") == cur[0] and ack.get("mtime_ns") == cur[1]:
        if need_bind or rebind:
            _bind_set(path, title, identity)
        return ""
    if bool(args.get("own_user_doc", False)):
        _ack_set(path, cur)
        _bind_set(path, title, identity)
        return "user-doc-confirmed"
    raise sw_com.SwError(
        "USER_DOC_UNCONFIRMED：%s 要改的是数据目录之外的件「%s」，"
        "它和上次确认时的盘上指纹不一致（可能是第一次动它，也可能被外部"
        "改过）。确认就是这一件，再加 own_user_doc:true 重发。" % (op, path)
    )


def after_op(op, args) -> None:
    """写成功后刷新身份绑定与盘上指纹：我们自己写入/存盘，不该让自己下次被拦。"""
    if not enabled():
        return
    try:
        doc = _PENDING.get("doc")
        sw = _PENDING.get("sw")
        if doc is not None and sw is not None:
            try:
                identity = _capture_identity(sw, doc)
                path = sw_com.doc_path(doc) or _PENDING.get("path") or ""
                if op == "save" and not path:
                    raw = str((args or {}).get("path") or "").strip()
                    if raw:
                        path = os.path.abspath(raw)
                title = sw_com.doc_title(doc) or _PENDING.get("title") or ""
                _bind_set(path, title, identity)
                if path:
                    _UNTITLED_BINDS.pop(_untitled_key(title), None)
            except Exception:  # noqa: BLE001
                pass
        if op == "save":
            candidates = []
            for raw in (_PENDING.get("path"), str((args or {}).get("path") or "").strip()):
                if raw:
                    p = os.path.abspath(raw)
                    if p not in candidates:
                        candidates.append(p)
            for path in candidates:
                if not _inside_work(path):
                    _ack_set(path, _fingerprint(path))
            _clear_recent_write(_PENDING.get("path") or "", _PENDING.get("title") or "")
        elif doc is not None and sw is not None and op not in ("verify_delivery",):
            try:
                ident = _capture_identity(sw, doc)
                _RECENT_WRITE["data"] = {
                    "path": os.path.normcase(os.path.abspath(_PENDING.get("path") or ""))
                            if _PENDING.get("path") else "",
                    "title": str(_PENDING.get("title") or "").strip().lower(),
                    "processId": ident.get("processId"),
                    "configuration": ident.get("configuration"),
                    "op": op,
                    "at": time.time(),
                }
            except Exception:  # noqa: BLE001
                pass
    finally:
        _PENDING.update(path="", doc=None, sw=None, identity=None, title="")


def clear_pending() -> None:
    """清掉本次写前校验留下的上下文，避免失败调用把旧身份留给下一个 op。"""
    _PENDING.update(path="", doc=None, sw=None, identity=None, title="")


def after_failed_op(op, args) -> None:
    """写 op 失败后吸收本次调用自身造成的 update_stamp 变化。

    SolidWorks 某些写 API 即使失败（如 FeatureFillet3 返回空）也会让
    IModelDoc2.GetUpdateStamp 加 2，但几何并没有成功改变。只在「写前绑定 ==
    本次校验身份」且 PID / configuration 未变时刷新 updateStamp；外部改档、
    换实例或切配置仍保留拦截。
    """
    try:
        if not enabled():
            return
        doc = _PENDING.get("doc")
        sw = _PENDING.get("sw")
        pre = _PENDING.get("identity")
        if doc is None or sw is None or not isinstance(pre, dict):
            return
        path = sw_com.doc_path(doc) or _PENDING.get("path") or ""
        title = sw_com.doc_title(doc) or _PENDING.get("title") or ""
        prev = _bind_get(path, title)
        if not isinstance(prev, dict):
            return
        for field in _IDENTITY_FIELDS:
            if prev.get(field) != pre.get(field):
                return
        now = _capture_identity(sw, doc)
        if now.get("processId") != pre.get("processId"):
            return
        if now.get("configuration") != pre.get("configuration"):
            return
        if now.get("updateStamp") == pre.get("updateStamp"):
            return
        _bind_set(path, title, now)
    except Exception:  # noqa: BLE001
        pass
    finally:
        clear_pending()


def begin_read_display(op, args):
    """记录只读显示 op（capture/view）前的文档身份。

    SW 的视角/缩放/显示状态变化也会把 IModelDoc2.GetUpdateStamp 加 2，
    几何却没变。若不记录这段前后变化，截完图后的下一次写操作会被误判成
    SW_INSTANCE_MISMATCH。只在 op 前身份与已有绑定完全一致时，才在 op 后
    把 updateStamp 刷成新值；外部改动造成的失配仍然保留。
    """
    if not enabled() or str(op) not in _READ_DISPLAY_OPS:
        return None
    try:
        sw = sw_com.connect()
        raw = str((args or {}).get("doc") or "").strip()
        doc = sw_com.focus_doc(sw, raw) if raw else sw_com.active_doc_or_none(sw)
        if doc is None:
            return None
        return {
            "path": sw_com.doc_path(doc) or "",
            "title": sw_com.doc_title(doc) or "",
            "stamp": sw_com.doc_update_stamp(doc),
            "pid": sw_com.sw_process_id(sw),
            "cfg": sw_com.doc_config(doc),
        }
    except Exception:  # noqa: BLE001
        return None


def after_read_display(ctx) -> None:
    if not ctx or not enabled():
        return
    try:
        sw = sw_com.connect()
        name = ctx.get("path") or ctx.get("title") or ""
        if not name:
            return
        doc = sw_com.focus_doc(sw, name)
        path = sw_com.doc_path(doc) or ""
        title = sw_com.doc_title(doc) or ""
        stamp = sw_com.doc_update_stamp(doc)
        pid = sw_com.sw_process_id(sw)
        cfg = sw_com.doc_config(doc)
        prev = _bind_get(path, title)
        if not isinstance(prev, dict):
            return
        if prev.get("updateStamp") != ctx.get("stamp"):
            return
        if prev.get("processId") != ctx.get("pid") or prev.get("processId") != pid:
            return
        if prev.get("configuration") != ctx.get("cfg") or prev.get("configuration") != cfg:
            return
        if stamp is None or stamp == prev.get("updateStamp"):
            return
        _bind_set(path, title, {
            "processId": int(pid),
            "configuration": str(cfg),
            "updateStamp": int(stamp),
        })
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- 内部

def _capture_identity(sw, doc):
    pid = sw_com.sw_process_id(sw)
    cfg = sw_com.doc_config(doc)
    stamp = sw_com.doc_update_stamp(doc)
    missing = []
    if pid is None:
        missing.append("PID")
    if cfg == "":
        missing.append("configuration")
    if stamp is None:
        missing.append("update_stamp")
    if missing:
        raise sw_com.SwError(
            "SW_DOCUMENT_STATE_UNAVAILABLE：读取不到当前文档的目标身份字段（%s），"
            "无法验证写操作目标，本次未执行。" % "、".join(missing)
        )
    return {"processId": int(pid), "configuration": str(cfg), "updateStamp": int(stamp)}


def _identity_state(path, title, identity):
    """返回 (need_bind, mismatch_list)。"""
    prev = _bind_get(path, title)
    if not isinstance(prev, dict):
        return True, []
    diffs = []
    for field in _IDENTITY_FIELDS:
        if prev.get(field) != identity.get(field):
            diffs.append((field, prev.get(field), identity.get(field)))
    return False, diffs


def _only_update_stamp_mismatch(mismatch) -> bool:
    return bool(mismatch) and all(field == "updateStamp" for field, _, _ in mismatch)


def _recent_write_matches(path: str, title: str, identity: dict) -> bool:
    rec = _RECENT_WRITE.get("data")
    if not isinstance(rec, dict):
        return False
    try:
        age = time.time() - float(rec.get("at") or 0.0)
    except (TypeError, ValueError):
        return False
    if age < 0 or age > _RECENT_WRITE_TTL_S:
        return False
    if rec.get("processId") != (identity or {}).get("processId"):
        return False
    if rec.get("configuration") != (identity or {}).get("configuration"):
        return False
    rec_path = str(rec.get("path") or "")
    cur_path = os.path.normcase(os.path.abspath(path)) if path else ""
    if rec_path and cur_path:
        return rec_path == cur_path
    return bool(rec.get("title")) and rec.get("title") == str(title or "").strip().lower()


def _clear_recent_write(path: str, title: str) -> None:
    rec = _RECENT_WRITE.get("data")
    if not isinstance(rec, dict):
        return
    rec_path = str(rec.get("path") or "")
    cur_path = os.path.normcase(os.path.abspath(path)) if path else ""
    same = (rec_path and cur_path and rec_path == cur_path) or (
        not rec_path and not cur_path and rec.get("title") == str(title or "").strip().lower())
    if same:
        _RECENT_WRITE["data"] = None


def _mismatch_text(mismatch):
    labels = {
        "processId": "PID",
        "configuration": "configuration",
        "updateStamp": "update_stamp",
    }
    parts = []
    for field, before, now in mismatch:
        parts.append("%s 绑定=%s 当前=%s" % (labels.get(field, field), before, now))
    return "（" + "；".join(parts) + "）"


def _reject_ambiguous(sw, name: str) -> None:
    """裸名匹配到多个已打开文档就拒——focus_doc 会静默取第一个，正是隐患。"""
    if os.sep in name or "/" in name:
        return
    lowered = name.lower()
    stem, ext = os.path.splitext(lowered)
    # 带扩展名时只认精确标题/文件名：油泵盖_v3.SLDDRW 不能因为去掉扩展名后
    # 和 油泵盖_v3.SLDPRT 同 stem，就被误报成 DOC_AMBIGUOUS。裸名（无扩展名）
    # 才允许退回到 stem 匹配。
    allow_stem_match = not ext
    hits = []
    for doc in sw_com.open_documents(sw):
        path = sw_com.doc_path(doc) or ""
        title = (sw_com.doc_title(doc) or "").lower()
        base = os.path.basename(path).lower()
        bstem = os.path.splitext(base)[0]
        if lowered in (title, base) or (allow_stem_match and stem and stem == bstem):
            tag = path or title
            if tag and tag not in hits:
                hits.append(tag)
    if len(hits) > 1:
        raise sw_com.SwError(
            "DOC_AMBIGUOUS：%s 同时匹配 %d 个已打开文档（%s），不猜，请传全路径。"
            % (name, len(hits), "；".join(hits[:5]))
        )


def _inside_work(path: str) -> bool:
    """数据目录（SW_FORGE_WORK）之内的件算我们自己的，不打扰。"""
    try:
        root = os.path.normcase(os.path.abspath(paths.work_dir()))
    except Exception:  # noqa: BLE001
        return True  # 拿不到数据根就别拦，守卫不该把桥卡死
    p = os.path.normcase(os.path.abspath(path))
    return p == root or p.startswith(root + os.sep)


def _fingerprint(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    mtime_ns = getattr(st, "st_mtime_ns", None)
    if mtime_ns is None:
        mtime_ns = int(st.st_mtime * 1e9)
    return (int(st.st_size), int(mtime_ns))


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _untitled_key(title: str) -> str:
    return "untitled:" + str(title or "").strip().lower()


def _ack_file() -> str:
    raw = str(os.environ.get("SW_FORGE_DOC_ACKS", "")).strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    try:
        base = paths.work_dir()
    except Exception:  # noqa: BLE001
        base = os.getcwd()
    return os.path.join(base, "doc-acks.json")


def _bind_file() -> str:
    raw = str(os.environ.get("SW_FORGE_DOC_BINDINGS", "")).strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    try:
        base = paths.work_dir()
    except Exception:  # noqa: BLE001
        base = os.getcwd()
    return os.path.join(base, "doc-bindings.json")


def _acks() -> dict:
    if _ACKS["data"] is not None:
        return _ACKS["data"]
    data = {}
    try:
        with open(_ack_file(), "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            inner = raw.get("docs")
            data = inner if isinstance(inner, dict) else raw
    except Exception:  # noqa: BLE001
        data = {}
    _ACKS["data"] = data if isinstance(data, dict) else {}
    return _ACKS["data"]


def _ack_set(path: str, fp) -> None:
    """记一次确认。写盘失败静默——账本写不上不该把 op 搞挂。"""
    if not path:
        return
    entry = {"path": os.path.abspath(path), "at": int(time.time())}
    if fp:
        entry["size"], entry["mtime_ns"] = fp
    _acks()[_key(path)] = entry
    target = _ack_file()
    tmp = target + ".tmp"
    try:
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "docs": _acks()}, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, target)
    except Exception:  # noqa: BLE001
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:  # noqa: BLE001
            pass


def _binds() -> dict:
    if _BINDS["data"] is not None:
        return _BINDS["data"]
    data = {}
    try:
        with open(_bind_file(), "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            inner = raw.get("docs")
            data = inner if isinstance(inner, dict) else raw
    except Exception:  # noqa: BLE001
        data = {}
    _BINDS["data"] = data if isinstance(data, dict) else {}
    return _BINDS["data"]


def _bind_get(path: str, title: str):
    if path:
        return _binds().get(_key(path))
    return _UNTITLED_BINDS.get(_untitled_key(title))


def _bind_set(path: str, title: str, identity: dict) -> None:
    """记录/刷新目标身份绑定。写盘失败静默，进程内缓存仍生效。"""
    entry = {
        "path": os.path.abspath(path) if path else "",
        "title": str(title or ""),
        "processId": identity.get("processId"),
        "configuration": identity.get("configuration"),
        "updateStamp": identity.get("updateStamp"),
        "at": int(time.time()),
    }
    if not path:
        if title:
            _UNTITLED_BINDS[_untitled_key(title)] = entry
        return
    _binds()[_key(path)] = entry
    _write_binds()


def forget(path: str) -> None:
    """忘掉一个路径的身份绑定（测试件关闭/删除后调用，避免同名新件被旧账误拦）。"""
    if not path:
        return
    key = _key(path)
    data = _binds()
    if key in data:
        del data[key]
        _write_binds()


def _write_binds() -> None:
    target = _bind_file()
    tmp = target + ".tmp"
    try:
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "docs": _binds()}, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, target)
    except Exception:  # noqa: BLE001
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:  # noqa: BLE001
            pass