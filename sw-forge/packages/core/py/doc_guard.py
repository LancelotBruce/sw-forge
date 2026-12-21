"""写操作的文档守卫：把 SKILL 铁律 2 从「约定」变成代码强制。

背景（2026-12-20）：一刀凸台 + 一张草图建到了用户正在改的
`阐释者-v8.SLDPRT` 上，靠体积 1050367.1 → 1050367.125 事后对账才发现。
根因是写 op 不带 doc 时静默落到「当前活动文档」，而活动文档会被面板/
别的会话的一次 status 或 capture 切走。铁律 2 写了「一律显式带 doc」，
但代码层从来没有强制过——只有文档在喊，桥自己不做主。

三道闸，全部在 `run_op` 派发前执行（一处生效，不散进 91 个 op）：

1. DOC_REQUIRED —— 写 op 没带 doc 直接拒，不再落活动文档。
2. DOC_AMBIGUOUS —— doc 裸名同时匹配多个已打开文档时拒绝猜测，要全路径。
3. USER_DOC_UNCONFIRMED —— 目标是数据目录（out/tests）之外的件，且盘上
   指纹（size + mtime_ns）与上次确认时不同时，要求 `own_user_doc: true`。
   这是「绑定校验」：确认过就把指纹记下来，之后没变就不打扰；我们自己的
   save 成功后会刷新指纹，所以不会自己拦自己。

关掉：环境变量 `SW_FORGE_DOC_GUARD=off`（排查期用）。

口径说明：
- 「写 op」按名字判定，`feat_` / `hole_` / `thread` / `surf_` 走前缀，
  其余列在 `_WRITE_EXACT`。出图类 `drawing_*` 暂不列——它们改的是工程图
  文档，误伤成本高、收益低，先不放进第一版。
- 未命名的内存件（没存过盘）没有盘上身份，指纹层跳过，只受前两道闸约束。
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
    "combine", "param_set", "param_equation", "param_config", "cosmetic_thread",
}
_WRITE_PREFIX = ("feat_", "hole_", "thread", "surf_")

_ACKS = {"data": None}
_PENDING = {"path": "", "doc": None}


def enabled() -> bool:
    raw = str(os.environ.get("SW_FORGE_DOC_GUARD", "")).strip().lower()
    return raw not in _DISABLED


def last_doc():
    """本次校验解析出来的文档对象，给 `geom_assert` 复用，避免重复激活。"""
    return _PENDING.get("doc")


def is_write(op: str) -> bool:
    return op in _WRITE_EXACT or op.startswith(_WRITE_PREFIX)


def needed(op, args) -> bool:
    return enabled() and is_write(str(op or ""))


# ---------------------------------------------------------------- 三道闸

def check(sw, op, args) -> str:
    """派发前的校验。通过返回 ''（或 user-doc-confirmed），被拦抛 SwError。"""
    _PENDING["path"] = ""
    _PENDING["doc"] = None
    name = str(args.get("doc") or "").strip()
    if not name:
        raise sw_com.SwError(
            "DOC_REQUIRED：%s 是写操作，必须显式给 doc（文档标题或全路径）。"
            "不带 doc 会落到「当前活动文档」，而活动文档会被面板或别的会话的"
            "一次 status/capture 切走——2026-12-20 就是这样把特征建到了用户"
            "正式件上。先用 status 看有哪些文档，再把 doc 写明。" % op
        )
    _reject_ambiguous(sw, name)
    doc = sw_com.focus_doc(sw, name)
    _PENDING["doc"] = doc
    path = sw_com.doc_path(doc) or ""
    if not path:
        return ""  # 未命名的内存件没有盘上身份，指纹层无从校验
    _PENDING["path"] = path
    if _inside_work(path):
        return ""
    cur = _fingerprint(path)
    ack = _acks().get(_key(path))
    if cur and isinstance(ack, dict) \
            and ack.get("size") == cur[0] and ack.get("mtime_ns") == cur[1]:
        return ""
    if bool(args.get("own_user_doc", False)):
        _ack_set(path, cur)
        return "user-doc-confirmed"
    raise sw_com.SwError(
        "USER_DOC_UNCONFIRMED：%s 要改的是数据目录之外的件「%s」，"
        "它和上次确认时的盘上指纹不一致（可能是第一次动它，也可能被外部"
        "改过）。确认就是这一件，再加 own_user_doc:true 重发。" % (op, path)
    )


def after_op(op, args) -> None:
    """写成功后刷新指纹：我们自己存盘，不该让自己下次被拦。"""
    if not enabled() or op != "save":
        return
    candidates = []
    for raw in (_PENDING["path"], str(args.get("path") or "").strip()):
        if raw:
            p = os.path.abspath(raw)
            if p not in candidates:
                candidates.append(p)
    for path in candidates:
        if not _inside_work(path):
            _ack_set(path, _fingerprint(path))
    _PENDING["path"] = ""


# ---------------------------------------------------------------- 内部

def _reject_ambiguous(sw, name: str) -> None:
    """裸名匹配到多个已打开文档就拒——focus_doc 会静默取第一个，正是隐患。"""
    if os.sep in name or "/" in name:
        return
    lowered = name.lower()
    stem = os.path.splitext(lowered)[0]
    hits = []
    for doc in sw_com.open_documents(sw):
        path = sw_com.doc_path(doc) or ""
        title = (sw_com.doc_title(doc) or "").lower()
        base = os.path.basename(path).lower()
        bstem = os.path.splitext(base)[0]
        if lowered in (title, base) or (stem and stem == bstem):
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


def _ack_file() -> str:
    raw = str(os.environ.get("SW_FORGE_DOC_ACKS", "")).strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    try:
        base = paths.work_dir()
    except Exception:  # noqa: BLE001
        base = os.getcwd()
    return os.path.join(base, "doc-acks.json")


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
