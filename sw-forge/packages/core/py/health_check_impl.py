# -*- coding: utf-8 -*-
"""health_check 编排实现（从 ops_health.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _active_sw_direct, _check_args, _read_marker, _runtime_snapshot, _version_details,
        health_checks, list_sw_error_dialogs, time,):
    """health_check 主体；依赖由 ops_health.py 入口注入以保持测试接缝。"""
    _check_args(args, set(), "health_check")
    started = time.perf_counter()
    checks = []
    diagnostics = {
        "model": health_checks.run_offline_checks(),
        "swRunning": False,
        "modalDialogs": [],
        "marker": None,
        "runtime": None,
        "graphicsPausedDocs": [],
    }
    dialogs = list_sw_error_dialogs()
    diagnostics["modalDialogs"] = dialogs
    if dialogs:
        checks.append(health_checks._mk(
            "modal_dialogs", "fail", "SW_MODAL_DIALOG",
            "检测到 %d 个 SW 模态错误框：%s" % (len(dialogs), "；".join(d["title"] for d in dialogs)),
            "调用 recover {dismiss_dialogs:true} 关闭 SW 错误框；若错误框反复出现需检查 SW 具体报错。",
            dialogs=dialogs,
        ))
    else:
        checks.append(health_checks._mk("modal_dialogs", "ok", "", "未发现 SW 模态错误框", ""))

    marker = _read_marker()
    diagnostics["marker"] = marker
    if not marker["exists"]:
        checks.append(health_checks._mk("batch_marker", "ok", "", "无 M4 遗留标记", "",
                                        path=marker["path"]))
    elif marker["stale"]:
        checks.append(health_checks._mk(
            "batch_marker", "warn", "STALE_BATCH_MARKER",
            "发现遗留 M4 标记（owner pid=%s 已退出%s）：%s"
            % (marker["ownerPid"], "，JSON 解析失败：%s" % marker["parseError"] if marker["parseError"] else "",
               marker["path"]),
            "调用 recover 安全恢复遗留 CommandInProgress/图形刷新并清理标记（先 dry_run 可预演）。",
            path=marker["path"], ownerPid=marker["ownerPid"], op=marker["data"].get("op"),
        ))
    else:
        checks.append(health_checks._mk(
            "batch_marker", "warn", "BATCH_MARKER_OWNER_ALIVE",
            "M4 标记存在且 owner pid=%s 仍存活（op=%s）；可能正有写 op 在执行"
            % (marker["ownerPid"], marker["data"].get("op")),
            "等当前 op 结束后复查；recover 不会碰仍存活 owner 的批量标志。",
            path=marker["path"], ownerPid=marker["ownerPid"], op=marker["data"].get("op"),
        ))

    if dialogs:
        checks.append(health_checks._mk(
            "sw_runtime", "fail", "SW_MODAL_DIALOG",
            "存在模态错误框，为避免 COM 阻塞未探测 SW 运行状态",
            "先调用 recover {dismiss_dialogs:true} 关闭错误框后再体检。",
        ))
    else:
        sw, err = _active_sw_direct()
        if sw is None:
            checks.append(health_checks._mk(
                "sw_runtime", "fail", "SW_NOT_RUNNING",
                "未连接到正在运行的 SolidWorks（%s）" % (err or "GetActiveObject 失败"),
                "手动打开 SolidWorks 2024 后重试；health_check 不会自动启动/关闭 SW。",
            ))
        else:
            diagnostics["swRunning"] = True
            try:
                snap = _runtime_snapshot(sw)
            except Exception as exc:  # noqa: BLE001
                snap = None
                checks.append(health_checks._mk(
                    "sw_runtime", "fail", "SW_HEALTH_READ_FAILED",
                    "读取 SW 状态失败：%s: %s" % (type(exc).__name__, exc),
                    "检查 SW 是否有模态框或忙碌；必要时调用 recover 后再查。",
                ))
            if snap is not None:
                diagnostics["runtime"] = snap
                diagnostics["graphicsPausedDocs"] = snap["graphicsPaused"]
                ver = snap.get("version") or {}
                if not ver:
                    checks.append(health_checks._mk(
                        "sw_version", "fail", "SW_HOST_VERSION_UNVERIFIED",
                        "读不到 SW RevisionNumber，无法判定版本门禁",
                        "确认 SolidWorks 已完全启动并响应 COM，再重试体检。",
                    ))
                elif ver.get("allowed"):
                    st = "ok" if ver.get("verified") else "warn"
                    checks.append(health_checks._mk(
                        "sw_version", st, "" if st == "ok" else "SW_VERSION_UNVERIFIED_BYPASS",
                        "SW 版本 %s（Revision %s，major %s）" % (
                            ver.get("label"), ver.get("rawRevision") or "?", ver.get("major")),
                        "" if st == "ok" else
                        "当前仅由 SW_FORGE_ALLOW_UNVERIFIED_SW=1 放行；长期使用请切回已验收 SW2024 或更新白名单。",
                        **_version_details(ver),
                    ))
                else:
                    checks.append(health_checks._mk(
                        "sw_version", "fail", ver.get("code") or "SW_HOST_VERSION_UNVERIFIED",
                        ver.get("message") or "SolidWorks 主机版本未验证",
                        "使用已验收的 SolidWorks 2024（major 32），或确认兼容后更新 capabilities.py 白名单。",
                        **_version_details(ver),
                    ))
                if not snap["commandReadable"]:
                    checks.append(health_checks._mk(
                        "com_state", "warn", "SW_COM_FLAG_UNREADABLE",
                        "读不到 CommandInProgress（SW PID %s，文档 %d 个）" % (snap["swPid"], snap["docCount"]),
                        "确认 SW 未卡在模态状态；可尝试 recover 后再查。",
                        **{k: snap.get(k) for k in ("swPid", "docCount", "activeDoc")},
                    ))
                elif snap["commandInProgress"]:
                    checks.append(health_checks._mk(
                        "com_state", "fail", "SW_COM_COMMAND_IN_PROGRESS",
                        "CommandInProgress=True（SW PID %s，文档 %d 个）"
                        % (snap["swPid"], snap["docCount"]),
                        "若没有其他 op 正在跑，调用 recover（owner 存活时需确认无并发后再用 force）；"
                        "recover 会复位标志并回读。",
                        **{k: snap.get(k) for k in ("swPid", "docCount", "activeDoc")},
                    ))
                else:
                    checks.append(health_checks._mk(
                        "com_state", "ok", "",
                        "CommandInProgress=False（SW PID %s，文档 %d 个）"
                        % (snap["swPid"], snap["docCount"]),
                        "", **{k: snap.get(k) for k in ("swPid", "docCount", "activeDoc")},
                    ))
                if snap["graphicsPaused"]:
                    checks.append(health_checks._mk(
                        "graphics_state", "warn", "SW_GRAPHICS_PAUSED",
                        "有 %d 个文档的活动视图 EnableGraphicsUpdate=False：%s"
                        % (len(snap["graphicsPaused"]), "；".join(snap["graphicsPaused"])),
                        "通常是上次 M4 写 op 中断遗留；调用 recover 恢复刷新并重绘。",
                        docs=snap["graphicsPaused"],
                    ))
                elif snap["graphicsUnreadable"]:
                    checks.append(health_checks._mk(
                        "graphics_state", "warn", "SW_GRAPHICS_UNREADABLE",
                        "有 %d 个文档读不到 ActiveView.EnableGraphicsUpdate：%s"
                        % (len(snap["graphicsUnreadable"]), "；".join(snap["graphicsUnreadable"])),
                        "确认这些文档未处于压缩/隐藏状态；必要时 recover 后再查。",
                        docs=snap["graphicsUnreadable"],
                    ))
                else:
                    checks.append(health_checks._mk(
                        "graphics_state", "ok", "",
                        "打开文档的活动视图刷新标志正常（文档 %d 个）" % snap["docCount"],
                        "",
                    ))

    summary = health_checks.summary(checks)
    return {
        "ok": summary["ok"],
        "passed": summary["ok"],
        "checks": checks,
        "summary": summary,
        "diagnostics": diagnostics,
        "elapsedMs": int((time.perf_counter() - started) * 1000),
        "note": "health_check 只读，不修改任何 SW 标志或文档；修复请调用 recover",
    }
