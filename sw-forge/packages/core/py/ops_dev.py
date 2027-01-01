# -*- coding: utf-8 -*-
"""
开发期草稿 / 测试件工具：写探针 / 调试脚本时建测试件的口子。

   dev_new    建**当场命名并落盘**的测试件：work\\tests\\测试_<方向>_<NN>.SLDPRT
              （必须带 purpose，受「试验预算闸」约束——见下）
   dev_list   现状：测试件有哪些、草稿账本里还挂着什么、有没有没名字的空壳
   dev_close  关掉指定测试件（delete=true 连文件一起删，只删测试目录）；
              stale=true 一次删掉测试目录里「当前没开着」的全部 测试_*.SLDPRT
   dev_gate   试验预算闸：看本窗口用了几个 / 还剩几个 / 卡在哪；reset=true 开新窗口

为什么要有「试验预算闸」（2026-12-17，用户点名「遏制无休止的浪费」）：
  原来的文档预算守卫（forge_server.run_op）只拦 new / open / mesh_import，
  而调试脚本全走 dev_new —— 完全不经过它；而且它数的是「此刻打开着的文档数」，
  「建一件 → 测完关掉 → 再建一件」的循环永远不触发。
  实撞（8 字形莫比乌斯环调参）：一晚上 dev_new 连开 26 个测试件
  （twist 86/88/90/92 各一件、LIFT 0/0.9/2.0 又各一件…），SW 里堆到 27 个文档、
  work\\tests 里留下 27 个文件。浪费的不是「同时开着的文档数」，是**累计新建次数**。

  现在 dev_new 进门就走闸：
    1. purpose 必填——一句话说清这一件验什么（写不清就不给建）
    2. 窗口预算（默认 4 件 / 窗口）：超了拒绝，回包列本窗口已建清单
    3. force=true 可越过窗口预算，但要写 why；每个窗口 force 最多 2 次
    4. 还开着的测试件 ≥ openLimit(4) → 拒绝：先 dev_close 收掉
    5. tests 目录里遗留的测试件文件 ≥ pile(12) → 拒绝：先 dev_close stale:true / delete:true
    6. 窗口 30 分钟无动作自动开新窗口；dev_gate {reset:true, note:"…"} 手动开新窗
  账本：work\\tests\\_ledger.json（当前窗口 + 全部建件记录）。
  阈值走环境变量：SW_FORGE_TEST_BUDGET / _FORCE / _IDLE_MIN / _OPEN_LIMIT / _PILE。
"""

import json
import os
import time

import doc_helpers
import sw_com
from sw_forge_runtime import _sw, _own_add, _doc_census, log

OPS = {}

LEDGER_NAME = "_ledger.json"

_GATE_ENV = {
    #  key       环境变量                      默认值
    "budget":    ("SW_FORGE_TEST_BUDGET",      4),    # 每窗口最多新建几个测试件
    "force":     ("SW_FORGE_TEST_FORCE",       2),    # 每窗口 force 豁免上限
    "idleMin":   ("SW_FORGE_TEST_IDLE_MIN",   30),    # 窗口闲置多少分钟自动开新窗
    "openLimit": ("SW_FORGE_TEST_OPEN_LIMIT",  4),    # 同时开着的测试件上限
    "pile":      ("SW_FORGE_TEST_PILE",       12),    # tests 目录遗留文件上限
}


def op(func):
    """注册装饰器（与文档类 op 同款：函数名原样做 op 名）。"""
    OPS[func.__name__] = func
    return func


def _forget_binding(path):
    """测试件关掉/删掉后清掉 M3 身份绑定，避免同名新件被旧账误拦。"""
    try:
        import doc_guard
        doc_guard.forget(path)
    except Exception:  # noqa: BLE001
        pass


def _ledger_view(sw):
    items = sw_com._scratch_reconcile(sw)
    live = sw_com._scratch_live(sw)
    out = []
    for it in items:
        title = it.get("title", "")
        doc = live.get(title)
        row = {"title": title, "pid": it.get("pid")}
        if doc is not None:
            try:
                row["dirty"] = bool(sw_com.is_dirty(doc))
            except Exception:  # noqa: BLE001
                pass
        out.append(row)
    return out


# ------------------------------------------------------------ 试验预算闸

def _gate_cfg():
    out = {}
    for key, (env, dft) in _GATE_ENV.items():
        raw = os.environ.get(env, "")
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            val = dft
        out[key] = val if val > 0 else dft
    return out


def _ledger_path(folder):
    return os.path.join(folder, LEDGER_NAME)


def _ledger_load(folder):
    path = _ledger_path(folder)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("账本不是对象")
    except Exception:  # noqa: BLE001
        data = {}
    if not isinstance(data.get("window"), dict):
        data["window"] = None
    if not isinstance(data.get("parts"), list):
        data["parts"] = []
    return data


def _ledger_save(folder, data):
    os.makedirs(folder, exist_ok=True)
    path = _ledger_path(folder)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _new_window(now, note=""):
    return {"id": time.strftime("%Y%m%d-%H%M%S", time.localtime(now)),
            "started": now, "last": now, "used": 0, "forced": 0, "note": note}


def _window_read(data, cfg):
    """当前窗口的只读视图：不存在或已闲置过期，就当作一个全新的空窗口（不落盘）。"""
    now = time.time()
    win = data.get("window")
    idle = cfg["idleMin"] * 60
    if isinstance(win, dict) and (now - float(win.get("last") or 0)) <= idle:
        return win
    return _new_window(now)


def _window_for_write(data, cfg):
    """取（必要时新建并写入 data 的）当前窗口。"""
    now = time.time()
    win = data.get("window")
    idle = cfg["idleMin"] * 60
    if not (isinstance(win, dict) and (now - float(win.get("last") or 0)) <= idle):
        win = _new_window(now)
        data["window"] = win
    return win


def _tests_on_disk(folder):
    """tests 目录里的测试件文件名（测试_*.SLDPRT），按名排序。"""
    if not os.path.isdir(folder):
        return []
    out = []
    for fn in sorted(os.listdir(folder)):
        low = fn.lower()
        if low.startswith("测试_") and low.endswith(".sldprt"):
            out.append(fn)
    return out


def _open_test_docs(sw, folder):
    """SW 里当前开着的测试件（路径落在 tests 目录里的）。返回 [(title, basename)]。"""
    low_folder = folder.lower()
    out = []
    for doc in sw_com.open_documents(sw):
        path = (sw_com.doc_path(doc) or "")
        if not path:
            continue
        if os.path.dirname(path).lower() == low_folder.rstrip("\\") or path.lower().startswith(low_folder):
            out.append((sw_com.doc_title(doc), os.path.basename(path)))
    return out


def _window_parts(data, win):
    wid = win.get("id") if win else None
    return [p for p in data.get("parts", []) if p.get("window") == wid]


def _gate_blockers(sw, folder, data, cfg, win, force=False, why=""):
    """dev_new 前置的闸门判定（纯函数，不改 state）。返回拦截理由列表（空 = 放行）。"""
    blocks = []
    open_tests = _open_test_docs(sw, folder)
    if len(open_tests) >= cfg["openLimit"]:
        names = "、".join(t for t, _ in open_tests)
        blocks.append(
            "TEST_OPEN_PILE：还开着 %d 个测试件（上限 %d）：%s。"
            "先 dev_close {doc:<标题>, delete:true} 收掉不用的（或 dev_close {all:true} 关全部测试件）"
            % (len(open_tests), cfg["openLimit"], names))
    disk = _tests_on_disk(folder)
    if len(disk) >= cfg["pile"]:
        blocks.append(
            "TEST_PILE：tests 目录里还堆着 %d 个测试件文件（上限 %d）：%s。"
            "先清理：dev_close {stale:true} 删掉未打开的，或逐件 dev_close {doc:…, delete:true}"
            % (len(disk), cfg["pile"], "、".join(disk[:12]) + ("…" if len(disk) > 12 else "")))
    used = int(win.get("used") or 0)
    if used >= cfg["budget"]:
        listed = "；".join("%s（%s）" % (p.get("stem") or p.get("title") or "?",
                                        p.get("purpose") or "") for p in _window_parts(data, win))
        if not force:
            blocks.append(
                "TEST_BUDGET：本试验窗口（%s）已新建 %d 个测试件，预算 %d 已用完。已建：%s。"
                "先想三条路再动手：①在同一件上退特征/改参数复验，别再开新件；"
                "②能用数值量出来/推导出来的参数先量先算（端面 z 范围、体积差…），别靠建件试错；"
                "③确实必须开新窗：dev_gate {reset:true, note:\"新窗口要验什么\"}，"
                "或 dev_new 带 force:true + why（本窗口 force 还剩 %d 次）。"
                % (win.get("id"), used, cfg["budget"], listed, cfg["force"] - int(win.get("forced") or 0)))
        else:
            if not str(why or "").strip():
                blocks.append("TEST_FORCE_WHY：force:true 必须同时给 why（为什么旧件不能复用、非新建不可）")
            if int(win.get("forced") or 0) >= cfg["force"]:
                blocks.append(
                    "TEST_FORCE_CAP：本窗口 force 已用 %d 次（上限 %d），不能再靠 force 越过预算。"
                    "把结论写清楚后 dev_gate {reset:true, note:\"…\"} 开新窗口。"
                    % (int(win.get("forced") or 0), cfg["force"]))
    return blocks


@op
def dev_new(args):
    """开发/调试用：建一个**当场命名并落盘**的测试件（受试验预算闸约束）。

    测试件一律：work\\tests\\测试_<方向>_<NN>.SLDPRT
    必须带：
      name     方向（如 "圆周阵列"）
      purpose  一句话：这一件验什么（如 "验证 LIFT=2.0 时 B1 端面漂移角"）
    可选：index 指定编号；force:true + why 越过窗口预算（每窗口有上限）。
    """
    doc_helpers._check_args(args, {"name", "title", "index", "type", "template",
                               "dir", "launch", "purpose", "force", "why"}, "dev_new")
    sw = _sw(args)
    direction = doc_helpers._doc_name(args)
    if not direction:
        raise sw_com.SwError(
            'BAD_REQUEST：dev_new 必须带名字 name="测试方向"（如 name:"圆周阵列"），'
            "会建成 测试_圆周阵列_03.SLDPRT")
    purpose = str(args.get("purpose") or "").strip()
    if not purpose:
        raise sw_com.SwError(
            'BAD_REQUEST：dev_new 必须带 purpose（一句话：这一件验什么），'
            '如 purpose:"验证 LIFT=2.0、twist=86 时 B1 节点端面是否平放"')
    if len(purpose) > 160:
        raise sw_com.SwError("BAD_REQUEST：purpose 太长（%d 字，上限 160）——一句话说清验什么即可" % len(purpose))
    why = str(args.get("why") or "").strip()
    force = bool(args.get("force", False))

    folder = doc_helpers._tests_dir(args)
    cfg = _gate_cfg()
    data = _ledger_load(folder)
    win = _window_for_write(data, cfg)
    fresh_window = int(win.get("used") or 0) == 0 and not _window_parts(data, win)
    blocks = _gate_blockers(sw, folder, data, cfg, win, force=force, why=why)
    if blocks:
        raise sw_com.SwError("；".join(blocks))

    stem = doc_helpers._test_stem(folder, direction, args.get("index"))
    kind = str(args.get("type") or "part").strip().lower()
    res = sw_com.new_document(sw, kind=kind, template=str(args.get("template") or ""))
    out = doc_helpers._attach_name(sw, res, stem, folder, kind=kind)

    # 记账：通过闸才记；失败了不计预算
    now = time.time()
    win["used"] = int(win.get("used") or 0) + 1
    if force and int(win.get("used") or 0) - 1 >= cfg["budget"]:
        win["forced"] = int(win.get("forced") or 0) + 1
    win["last"] = now
    if fresh_window and not win.get("note"):
        win["note"] = purpose
    data["parts"].append({
        "stem": stem, "title": out.get("title"), "purpose": purpose,
        "why": why or "", "window": win.get("id"), "created": now,
        "forced": force, "deleted": False, "closed": False,
    })
    _ledger_save(folder, data)

    out["testDir"] = folder
    out["purpose"] = purpose
    out["gate"] = {
        "window": win.get("id"), "used": win.get("used"), "budget": cfg["budget"],
        "remain": max(0, cfg["budget"] - int(win.get("used") or 0)),
        "forceLeft": max(0, cfg["force"] - int(win.get("forced") or 0)),
    }
    out["note"] = ("测试件已命名落盘；本窗口已用 %d/%d 个名额。收尾 dev_close {doc:<标题>, delete:true} 连文件一起清"
                   % (win.get("used"), cfg["budget"]))
    return out
    # 2027-01-01 已进行优化 fp=ea8d7e24


@op
def dev_gate(args):
    """试验预算闸：看本窗口余量 / 卡在哪；reset=true（必带 note）手动开新窗口。"""
    doc_helpers._check_args(args, {"reset", "note", "dir", "launch"}, "dev_gate")
    sw = _sw(args)
    folder = doc_helpers._tests_dir(args)
    cfg = _gate_cfg()
    data = _ledger_load(folder)
    if bool(args.get("reset", False)):
        note = str(args.get("note") or "").strip()
        if not note:
            raise sw_com.SwError("BAD_REQUEST：dev_gate reset 必须带 note（新窗口要验什么，一句话）")
        now = time.time()
        data["window"] = _new_window(now, note)
        data["window"]["last"] = now
        _ledger_save(folder, data)
    win = _window_read(data, cfg)
    open_tests = _open_test_docs(sw, folder)
    disk = _tests_on_disk(folder)
    blocks = _gate_blockers(sw, folder, data, cfg, win)
    parts = _window_parts(data, win)
    return {
        "ok": True,
        "allowNext": not blocks,
        "blockers": blocks,
        "window": {
            "id": win.get("id"), "used": int(win.get("used") or 0), "budget": cfg["budget"],
            "remain": max(0, cfg["budget"] - int(win.get("used") or 0)),
            "forced": int(win.get("forced") or 0), "forceLeft": max(0, cfg["force"] - int(win.get("forced") or 0)),
            "note": win.get("note") or "",
            "idleMin": cfg["idleMin"],
        },
        "windowParts": [{"stem": p.get("stem"), "purpose": p.get("purpose"),
                         "deleted": bool(p.get("deleted"))} for p in parts],
        "openTests": [t for t, _ in open_tests],
        "openLimit": cfg["openLimit"],
        "diskCount": len(disk), "pileLimit": cfg["pile"],
        "diskFiles": disk,
        "ledger": _ledger_path(folder),
    }


@op
def dev_list(args):
    """开发/调试用：列出测试件与还挂着的草稿，附带本窗口的预算余量。"""
    sw = _sw(args)
    rows = _ledger_view(sw)
    try:
        census = _doc_census(sw)
        docs = census.get("documents", [])
    except Exception:  # noqa: BLE001
        docs = []
    untitled = [d.get("title") for d in docs if not d.get("path")]
    folder = doc_helpers._tests_dir(args).lower()
    tests = [{"title": d.get("title"), "path": d.get("path"), "dirty": d.get("dirty")}
             for d in docs if str(d.get("path") or "").lower().startswith(folder)]
    cfg = _gate_cfg()
    win = _window_read(_ledger_load(doc_helpers._tests_dir(args)), cfg)
    return {
        "ok": True,
        "scratch": rows,
        "scratchCount": len(rows),
        "scratchLimit": sw_com._scratch_limit(),
        "tests": tests,
        "testCount": len(tests),
        "testDir": doc_helpers._tests_dir(args),
        "untitledOpen": untitled,
        "gate": {"used": int(win.get("used") or 0), "budget": cfg["budget"],
                 "remain": max(0, cfg["budget"] - int(win.get("used") or 0))},
    }


def _mark_ledger_closed(folder, title="", stem="", deleted=False):
    """关/删之后更新账本里对应条目的状态（改不到就算了，不影响关件）。"""
    try:
        data = _ledger_load(folder)
        changed = False
        for p in data.get("parts", []):
            if (title and p.get("title") == title) or (stem and p.get("stem") == stem):
                p["closed"] = True
                if deleted:
                    p["deleted"] = True
                changed = True
        if changed:
            _ledger_save(folder, data)
    except Exception as exc:  # noqa: BLE001
        log("dev_close 回写试验账本失败: %s" % exc)


@op
def dev_close(args):
    """开发/调试用：关掉测试件/草稿。

    给 doc 关指定那个；all=true 才清空草稿账本里的全部（没点名不再默认全关）。
    delete=true 连落盘文件一起删——只删测试目录里的，别处一律不碰。
    stale=true（不配 doc）：一次删掉测试目录里当前没开着的 测试_*.SLDPRT。
    """
    # 2026-12-24：dev_close 是测试件的丢弃式清理（close_document(discard=True)，
    # delete=true 还会删测试目录文件），没有 save 参数。明确引导到 close，避免
    # 调用方传 save:false 时只得到一句“不认识 save”而不知道该怎么关。
    _target_hint = str(args.get("doc") or args.get("title") or "标题").strip() or "标题"
    if "save" in args:
        raise sw_com.SwError(
            "BAD_REQUEST：dev_close 是测试件的丢弃式清理，关闭时固定丢弃未保存改动，"
            "因此没有 save 参数（收到 save=%r）。它只认本桥测试目录里的测试件/草稿。"
            "要保存后关闭请用 close {doc:\"%s\", save:true}；"
            "要丢弃未保存改动直接关闭正式件请用 close {doc:\"%s\", save:false}"
            "（非本桥创建的文档再加 force:true）；仅删除测试件才用 dev_close {doc:\"%s\", delete:true}。"
            % (args.get("save"), _target_hint, _target_hint, _target_hint))
    if any(k in args for k in ("force", "outDir", "saveAs")):
        _bad = next(k for k in ("force", "outDir", "saveAs") if k in args)
        raise sw_com.SwError(
            "BAD_REQUEST：dev_close 只做测试目录内测试件的丢弃式清理，不接受 %s（%s 是 close 的参数）。"
            "正式件关闭请用 close {doc:\"%s\", save:true|false, force:true}（要保留改动传 save:true）；"
            "仅删除测试件用 dev_close {doc:\"%s\", delete:true}。"
            % (_bad, _bad, _target_hint, _target_hint))
    doc_helpers._check_args(args, {"doc", "title", "all", "delete", "stale", "launch"}, "dev_close")
    sw = _sw(args)
    title = str(args.get("doc") or args.get("title") or "").strip()
    close_all = bool(args.get("all", False)) or not title
    want_delete = bool(args.get("delete", False))
    folder = doc_helpers._tests_dir(args)

    if bool(args.get("stale", False)) and not title:
        live = {base.lower() for _, base in _open_test_docs(sw, folder)}
        removed, failed = [], []
        for fn in _tests_on_disk(folder):
            if fn.lower() in live:
                continue
            try:
                fp = os.path.join(folder, fn)
                os.remove(fp)
                _forget_binding(fp)
                removed.append(fn)
                _mark_ledger_closed(folder, stem=os.path.splitext(fn)[0], deleted=True)
            except OSError as exc:  # noqa: PERF203
                failed.append({"title": fn, "error": str(exc)})
        return {"ok": True, "closed": [], "failed": failed, "deleted": removed,
                "note": "删掉 %d 个未打开的测试件文件；还开着的 %d 个没动" % (len(removed), len(live))}

    if close_all:
        res = sw_com.sweep_scratch_docs(sw)
        return {"ok": True, "closed": res.get("closed", []), "failed": res.get("failed", [])}

    items = sw_com._scratch_reconcile(sw)
    live = sw_com._scratch_live(sw)
    doc = live.get(title)
    if doc is None and not any(it.get("title") == title for it in items):
        # 命名测试件不在草稿账本里（已落盘就不算草稿）：按标题/路径找现场文档
        low = title.lower()
        for cand in sw_com.open_documents(sw):
            cand_title = sw_com.doc_title(cand)
            cand_path = sw_com.doc_path(cand) or ""
            if low in (cand_title.lower(), cand_path.lower()) or \
                    os.path.basename(cand_path).lower() == low:
                doc = cand
                title = cand_title
                break
        if doc is None:
            return {"ok": True, "closed": [], "failed": [],
                    "note": "%s 既不在草稿账本里也没开着" % title}
    if doc is None:
        return {"ok": True, "closed": [], "failed": [], "note": "%s 已不在打开列表里" % title}

    path = ""
    try:
        path = sw_com.doc_path(doc) or ""
    except Exception:  # noqa: BLE001
        path = ""
    in_tests = bool(path) and path.lower().startswith(folder.lower())
    if want_delete and path and not in_tests:
        raise sw_com.SwError(
            "NOT_TEST：%s 不在测试目录（%s）里，dev_close 不删它" % (path, folder))

    res = sw_com.close_document(sw, doc, discard=True)
    closed = [title] if res.get("closed") else []
    failed = [] if res.get("closed") else [{"title": title, "error": res.get("error") or "未关闭"}]
    deleted = ""
    if closed and want_delete and in_tests and os.path.isfile(path):
        try:
            os.remove(path)
            deleted = path
        except OSError as exc:  # noqa: PERF203
            failed.append({"title": title, "error": "关了但删文件失败：%s" % exc})
    if closed and in_tests:
        _forget_binding(path)
        _mark_ledger_closed(folder, title=title, stem=os.path.splitext(os.path.basename(path))[0],
                            deleted=bool(deleted))
    return {"ok": True, "closed": closed, "failed": failed, "deleted": deleted}
    # 2027-01-01 已进行优化 fp=32d56d3a
