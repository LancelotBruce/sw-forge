# -*- coding: utf-8 -*-
"""dev_new 编排实现（从 ops_dev.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _gate_blockers, _gate_cfg, _ledger_load, _ledger_save, _sw, _window_for_write,
        _window_parts, doc_helpers, sw_com, time,):
    """dev_new 主体；依赖由 ops_dev.py 入口注入以保持测试接缝。"""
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
