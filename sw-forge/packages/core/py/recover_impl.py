# -*- coding: utf-8 -*-
"""recover 编排实现（从 ops_health.py 拆出，保持入口与行为不变）。"""


def _handle_error_dialogs(dialogs_before, dismiss_dialogs, dry_run, actions,
                          warnings, _post_close_dialog, list_sw_error_dialogs,
                          time):
    dialogs_after = list(dialogs_before)
    dismissed = []
    if not dialogs_before:
        return dialogs_after, dismissed
    if dismiss_dialogs and not dry_run:
        for d in dialogs_before:
            if _post_close_dialog(d.get("hwnd")):
                actions.append("已请求关闭 SW 模态错误框：%s（hwnd=%s）"
                               % (d.get("title"), d.get("hwnd")))
        time.sleep(0.3)
        dialogs_after = list_sw_error_dialogs()
        after_hwnds = {d.get("hwnd") for d in dialogs_after}
        dismissed = [d for d in dialogs_before if d.get("hwnd") not in after_hwnds]
        if dialogs_after:
            warnings.append("仍有 %d 个 SW 模态错误框未关闭：%s"
                            % (len(dialogs_after), "；".join(d["title"] for d in dialogs_after)))
    elif dry_run:
        actions.append("将关闭 %d 个 SW 模态错误框：%s"
                       % (len(dialogs_before), "；".join(d["title"] for d in dialogs_before)))
    else:
        warnings.append("检测到 %d 个 SW 模态错误框但 dismiss_dialogs=false，未处理"
                        % len(dialogs_before))
    return dialogs_after, dismissed


def _build_recover_result(marker, dialogs_before, dialogs_after, dismissed,
                          dry_run, dismiss_dialogs, force, actions, warnings, errors):
    before = {"marker": marker, "swRunning": False, "commandInProgress": None,
              "docs": [], "graphicsPausedDocs": [], "modalDialogs": dialogs_before}
    after = {"marker": marker, "swRunning": False, "commandInProgress": None,
             "docs": [], "graphicsPausedDocs": [], "modalDialogs": dialogs_after}
    result = {
        "ok": True,
        "dryRun": dry_run,
        "dismissDialogs": dismiss_dialogs,
        "force": force,
        "changed": False,
        "actions": actions,
        "warnings": warnings,
        "errors": errors,
        "dialogs": {"before": dialogs_before, "after": dialogs_after, "dismissed": dismissed},
        "before": before,
        "after": after,
        "elapsedMs": 0,
    }
    return result, before, after


def _early_modal_result(result, marker, started, time):
    result["ok"] = True
    result["marker"] = {"exists": marker["exists"], "stale": marker["stale"],
                        "ownerAlive": marker["ownerAlive"], "cleared": False,
                        "path": marker["path"]}
    result["elapsedMs"] = int((time.perf_counter() - started) * 1000)
    return result


def _recover_without_sw(marker, stale, dry_run, dialogs_after, err,
                        actions, warnings, _clear_marker_if_possible):
    """SW 未连接分支：按条件清理遗留 M4 标记。返回 marker_cleared。"""
    if dialogs_after:
        return False
    if marker["exists"] and stale and not dry_run:
        if _clear_marker_if_possible():
            actions.append("SW 未运行，遗留 M4 标记已清理：%s" % marker["path"])
            return True
        warnings.append("SW 未运行；清理遗留 M4 标记失败：%s" % marker["path"])
        return False
    if marker["exists"] and stale and dry_run:
        actions.append("将清理遗留 M4 标记（SW 未运行）：%s" % marker["path"])
    elif not marker["exists"]:
        warnings.append("未连接到正在运行的 SolidWorks（%s）" % (err or "GetActiveObject 失败"))
    return False


def _recover_command_flag(sw, marker, owner_alive, can_flags, dry_run,
                          snap_before, actions, warnings, errors, sw_com):
    # 1) 关闭模态框成功后再碰 COM；这里已经无 dialogs_after
    if owner_alive:
        warnings.append("M4 标记 owner pid=%s 仍存活（op=%s），不重置 CommandInProgress/图形刷新"
                        % (marker["ownerPid"], marker["data"].get("op")))
        return
    if snap_before["commandInProgress"] is None:
        warnings.append("读不到 CommandInProgress，未改动")
        return
    if snap_before["commandInProgress"] is not True:
        return
    if not can_flags:
        warnings.append("CommandInProgress=True，但无遗留 M4 标记（owner 存活或缺失）；"
                        "确认没有并发 op 后可传 force=true 复位")
        return
    if dry_run:
        actions.append("将复位 CommandInProgress=True → False 并回读")
        return
    try:
        cur, ok = sw_com._set_command_flag(sw, False)
        if not ok or cur is not False:
            raise RuntimeError("CommandInProgress 回读为 %r（期望 False）" % (cur,))
        actions.append("已复位 CommandInProgress=True → False（回读确认）")
    except Exception as exc:  # noqa: BLE001
        errors.append("CommandInProgress 复位失败：%s: %s" % (type(exc).__name__, exc))
        warnings.append("CommandInProgress 恢复失败，保留 M4 标记以便重试")


def _restore_one_doc_graphics(d, title, paused, readable, owner_alive, can_flags,
                              dry_run, actions, warnings, errors, sw_com, _doc_graphics):
    if not readable:
        if _doc_graphics(d)[2] is None:
            # 区分：没有 ActiveView / 读不到，只记录不硬改
            warnings.append("文档「%s」读不到 ActiveView.EnableGraphicsUpdate，跳过恢复" % title)
        return
    if not paused:
        return
    if owner_alive or not can_flags:
        if not owner_alive:
            warnings.append("文档「%s」图形刷新已暂停，但无遗留 M4 标记；"
                            "确认无并发后可用 force=true 恢复" % title)
        return
    if dry_run:
        actions.append("将恢复文档「%s」的 EnableGraphicsUpdate=True 并重绘" % title)
        return
    try:
        view = sw_com._value(d, "ActiveView")
        if view is None:
            warnings.append("文档「%s」没有 ActiveView，跳过图形刷新恢复" % title)
            return
        view.EnableGraphicsUpdate = True
        after_flag = bool(sw_com._value(view, "EnableGraphicsUpdate"))
        if not after_flag:
            raise RuntimeError("EnableGraphicsUpdate 回读仍为 False")
        redraw_ok = True
        try:
            rd = sw_com._value(d, "GraphicsRedraw2")
            if callable(rd):
                rd()
        except Exception as exc:  # noqa: BLE001
            redraw_ok = False
            warnings.append("文档「%s」置回 EnableGraphicsUpdate=True，但 GraphicsRedraw2 失败：%s"
                            % (title, exc))
        actions.append("已恢复文档「%s」的 EnableGraphicsUpdate=True（回读确认%s）"
                       % (title, "，已重绘" if redraw_ok else "，重绘失败"))
    except Exception as exc:  # noqa: BLE001
        errors.append("文档「%s」图形刷新恢复失败：%s: %s"
                      % (title, type(exc).__name__, exc))


def _recover_doc_graphics(sw, owner_alive, can_flags, dry_run, actions,
                          warnings, errors, sw_com, _doc_graphics):
    # 2) 恢复活动视图刷新
    for d in sw_com.open_documents(sw):
        title, dtype, paused, readable = _doc_graphics(d)
        _restore_one_doc_graphics(
            d, title, paused, readable, owner_alive, can_flags, dry_run,
            actions, warnings, errors, sw_com, _doc_graphics)


def _readback_recovery_state(sw, dry_run, after, errors, warnings, can_flags,
                             _runtime_snapshot):
    # 3) 回读恢复后状态（dry_run 不改任何状态，不做“恢复后”失败判定）
    if dry_run:
        return
    snap_after = _runtime_snapshot(sw)
    after["commandInProgress"] = snap_after["commandInProgress"]
    after["docs"] = snap_after["docs"]
    after["graphicsPausedDocs"] = snap_after["graphicsPaused"]
    if snap_after["commandInProgress"] is True and can_flags:
        errors.append("恢复后 CommandInProgress 仍为 True")
    still_paused = snap_after["graphicsPaused"]
    if still_paused and can_flags:
        errors.append("恢复后仍有文档图形刷新暂停：%s" % "；".join(still_paused))
    elif still_paused and not can_flags:
        warnings.append("恢复后仍有文档图形刷新暂停（未满足恢复条件，未改动）：%s"
                        % "；".join(still_paused))


def _clear_stale_marker_after_recover(marker, stale, dry_run, errors, actions,
                                      warnings, _clear_marker_if_possible):
    # 4) 仅在无错误且无遗留暂停时清理遗留 M4 标记
    if not (marker["exists"] and stale):
        return False
    if dry_run:
        actions.append("将清理遗留 M4 标记：%s" % marker["path"])
        return False
    if errors:
        warnings.append("恢复存在失败项，保留 M4 标记：%s" % marker["path"])
        return False
    if _clear_marker_if_possible():
        actions.append("已清理遗留 M4 标记：%s" % marker["path"])
        return True
    warnings.append("清理遗留 M4 标记失败：%s" % marker["path"])
    return False


def _recover_with_sw(sw, marker, stale, owner_alive, can_flags, dry_run, force,
                     before, after, actions, warnings, errors, started, time,
                     sw_com, _runtime_snapshot, _doc_graphics,
                     _clear_marker_if_possible):
    before["swRunning"] = after["swRunning"] = True
    snap_before = _runtime_snapshot(sw)
    before["commandInProgress"] = snap_before["commandInProgress"]
    before["docs"] = snap_before["docs"]
    before["graphicsPausedDocs"] = snap_before["graphicsPaused"]

    _recover_command_flag(
        sw, marker, owner_alive, can_flags, dry_run, snap_before,
        actions, warnings, errors, sw_com)
    if owner_alive and force:
        warnings.append("force=true 也不覆盖仍存活 owner 的批量标志；等当前 op 结束后再恢复")
    _recover_doc_graphics(
        sw, owner_alive, can_flags, dry_run, actions, warnings, errors,
        sw_com, _doc_graphics)
    _readback_recovery_state(
        sw, dry_run, after, errors, warnings, can_flags, _runtime_snapshot)
    return _clear_stale_marker_after_recover(
        marker, stale, dry_run, errors, actions, warnings, _clear_marker_if_possible)


def _finalize_recover_result(result, after, marker, dry_run, dismissed,
                             marker_cleared, actions, errors, started, time,
                             _read_marker):
    # 最终 marker 状态
    final_marker = _read_marker() if not dry_run else marker
    after["marker"] = final_marker
    result["marker"] = {
        "exists": final_marker["exists"],
        "stale": final_marker["stale"],
        "ownerAlive": final_marker["ownerAlive"],
        "cleared": bool(marker_cleared),
        "path": final_marker["path"],
        "op": final_marker["data"].get("op"),
    }
    result["changed"] = (not dry_run) and (
        bool(dismissed) or marker_cleared or any(
            a.startswith("已") for a in actions
        )
    )
    result["ok"] = len(errors) == 0
    result["passed"] = result["ok"]
    result["elapsedMs"] = int((time.perf_counter() - started) * 1000)
    result["note"] = "recover 只关闭错误框/复位遗留标志/恢复刷新；不保存、不关闭、不删除文档，不改几何"
    return result


def run(args, *,
        _active_sw_direct, _bool_arg, _check_args, _clear_marker_if_possible, _doc_graphics,
        _post_close_dialog, _read_marker, _runtime_snapshot, list_sw_error_dialogs, sw_com,
        time,):
    """recover 主体；依赖由 ops_health.py 入口注入以保持测试接缝。"""
    _check_args(args, {"dry_run", "dismiss_dialogs", "force"}, "recover")
    started = time.perf_counter()
    dry_run = _bool_arg(args, "dry_run", False)
    dismiss_dialogs = _bool_arg(args, "dismiss_dialogs", True)
    force = _bool_arg(args, "force", False)

    actions = []
    warnings = []
    errors = []

    dialogs_before = list_sw_error_dialogs()
    dialogs_after, dismissed = _handle_error_dialogs(
        dialogs_before, dismiss_dialogs, dry_run, actions, warnings,
        _post_close_dialog, list_sw_error_dialogs, time)

    marker = _read_marker()
    result, before, after = _build_recover_result(
        marker, dialogs_before, dialogs_after, dismissed,
        dry_run, dismiss_dialogs, force, actions, warnings, errors)

    owner_alive = bool(marker["exists"] and marker["ownerAlive"])
    stale = bool(marker["exists"] and marker["stale"])
    can_flags = (not owner_alive) and (stale or force)
    marker_cleared = False

    if dialogs_after and not dry_run:
        # 仍有模态框：不做 COM 读取/恢复，避免挂起；保留现状
        warnings.append("存在未关闭的 SW 模态错误框，跳过 COM 标志检查/恢复（避免阻塞）")
        return _early_modal_result(result, marker, started, time)

    sw, err = (None, "已存在未关闭的 SW 模态错误框") if dialogs_after else _active_sw_direct()
    if sw is None:
        before["swRunning"] = after["swRunning"] = False
        marker_cleared = _recover_without_sw(
            marker, stale, dry_run, dialogs_after, err,
            actions, warnings, _clear_marker_if_possible)
    else:
        marker_cleared = _recover_with_sw(
            sw, marker, stale, owner_alive, can_flags, dry_run, force,
            before, after, actions, warnings, errors, started, time,
            sw_com, _runtime_snapshot, _doc_graphics, _clear_marker_if_possible)

    return _finalize_recover_result(
        result, after, marker, dry_run, dismissed, marker_cleared,
        actions, errors, started, time, _read_marker)
