# -*- coding: utf-8 -*-
"""selftest 编排实现（从 ops_health.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _check_args, _version_details, capabilities, health_checks, json,
        list_sw_error_dialogs, os, paths, sw_com, time,):
    """selftest 主体；依赖由 ops_health.py 入口注入以保持测试接缝。"""
    _check_args(args, set(), "selftest")
    started = time.perf_counter()
    checks = []
    # 模态错误框先查：有错误框时避免继续 COM 读取被阻塞
    dialogs = list_sw_error_dialogs()
    if dialogs:
        checks.append(health_checks._mk(
            "modal_dialogs", "fail", "SW_MODAL_DIALOG",
            "检测到 %d 个 SW 模态错误框：%s" % (len(dialogs), "；".join(d["title"] for d in dialogs)),
            "调用 recover {dismiss_dialogs:true} 关闭错误框后重试。",
            dialogs=dialogs,
        ))
    else:
        checks.append(health_checks._mk("modal_dialogs", "ok", "", "未发现 SW 模态错误框", ""))

    offline = health_checks.run_offline_checks()
    checks.extend(offline)

    # API 索引（lookup_api 依赖；安装副本可能不含 docs/，缺失只 warn）
    index_path = os.path.join(paths.home_dir(), "docs", "api-index.json")
    if not os.path.isfile(index_path):
        checks.append(health_checks._mk(
            "api_index", "warn", "API_INDEX_MISSING",
            "未找到 API 索引：%s（lookup_api 可能只能走类型库兜底）" % index_path,
            "从仓库同步 docs/api-index.json 到安装副本，或直接使用仓库版。",
            path=index_path, exists=False,
        ))
    else:
        try:
            with open(index_path, "r", encoding="utf-8") as fh:
                index = json.load(fh)
            count = len(index) if hasattr(index, "__len__") else 0
            checks.append(health_checks._mk(
                "api_index", "ok", "", "API 索引可读：%d KB / %d 项" % (
                    max(1, os.path.getsize(index_path) // 1024), count),
                "", path=index_path, count=count, exists=True,
            ))
        except Exception as exc:  # noqa: BLE001
            checks.append(health_checks._mk(
                "api_index", "fail", "API_INDEX_INVALID",
                "API 索引解析失败：%s（%s: %s）" % (index_path, type(exc).__name__, exc),
                "从仓库重新同步 docs/api-index.json。",
                path=index_path, exists=True,
            ))

    live = {"docOpen": None, "docCount": None, "swPid": None, "version": None}
    if dialogs:
        checks.append(health_checks._mk(
            "sw_connect", "fail", "SW_MODAL_DIALOG",
            "存在 SW 模态错误框，跳过 COM 连接自检",
            "先调用 recover 关闭错误框，再重跑 selftest。",
        ))
    else:
        sw = None
        try:
            sw = sw_com.connect()
            live["swPid"] = sw_com.sw_process_id(sw)
            checks.append(health_checks._mk(
                "sw_connect", "ok", "",
                "sw_com.connect() 成功（SW PID %s）" % (live["swPid"] or "?"),
                "", swPid=live["swPid"],
            ))
        except Exception as exc:  # noqa: BLE001
            code = str(exc).partition("：")[0] if isinstance(exc, sw_com.SwError) else "SW_SELFTEST_FAILED"
            checks.append(health_checks._mk(
                "sw_connect", "fail", code or "SW_ERROR",
                "自检连接失败：%s: %s" % (type(exc).__name__, exc),
                "确认 SolidWorks 2024 正常运行后重试；查看桥日志。",
            ))
        if sw is not None:
            info = None
            try:
                info = capabilities.ensure(sw)
            except sw_com.SwError as exc:
                code, _, message = str(exc).partition("：")
                checks.append(health_checks._mk(
                    "sw_version", "fail", code or "SW_HOST_VERSION_UNVERIFIED",
                    message or str(exc),
                    "使用已验收的 SolidWorks 2024（major 32），或确认兼容后更新 capabilities.py 白名单。",
                ))
            if info is not None:
                live["version"] = info
                st = "ok" if info.get("verified") else "warn"
                checks.append(health_checks._mk(
                    "sw_version", st, "" if st == "ok" else "SW_VERSION_UNVERIFIED_BYPASS",
                    "SW 版本 %s（Revision %s，major %s）" % (
                        info.get("label"), info.get("rawRevision") or "?", info.get("major")),
                    "" if st == "ok" else
                    "当前仅由 SW_FORGE_ALLOW_UNVERIFIED_SW=1 放行；长期使用请切回已验收 SW2024 或更新白名单。",
                    **_version_details(info),
                ))
            try:
                doc = sw_com._value(sw, "ActiveDoc")
                docs = sw_com.open_documents(sw)
                live["docOpen"] = doc is not None
                live["docCount"] = len(docs)
                if doc is None:
                    checks.append(health_checks._mk(
                        "sw_read", "ok", "",
                        "SW 已连接；当前无打开文档（selftest 按设计不自建文档）",
                        "", docOpen=False, docCount=len(docs),
                    ))
                else:
                    title = sw_com.doc_title(doc) or ""
                    dtype = sw_com.DOC_TYPE_NAMES.get(sw_com._doc_type(doc), "未知")
                    fcount = -1
                    try:
                        raw = sw_com._value(doc, "GetFeatureCount")
                        fcount = int(raw() if callable(raw) else raw)
                    except Exception:  # noqa: BLE001
                        pass
                    checks.append(health_checks._mk(
                        "sw_read", "ok", "",
                        "只读读取成功：活动文档「%s」（%s，特征 %s 个，共打开 %d 个文档）"
                        % (title, dtype, fcount if fcount >= 0 else "?", len(docs)),
                        "", docOpen=True, docTitle=title, docType=dtype,
                        featureCount=fcount, docCount=len(docs),
                    ))
                # M4 标志可读性（只读，不修改）
                flag, readable = sw_com._read_command_flag(sw)
                if readable and flag:
                    checks.append(health_checks._mk(
                        "com_flag", "warn", "SW_COM_COMMAND_IN_PROGRESS",
                        "CommandInProgress=True（selftest 自身不修改标志）",
                        "若刚有 op 超时/中断，调用 recover 并重查；不要并发发写 op。",
                        commandInProgress=True,
                    ))
                elif readable:
                    checks.append(health_checks._mk(
                        "com_flag", "ok", "", "CommandInProgress=False（可读）", "",
                        commandInProgress=False,
                    ))
                else:
                    checks.append(health_checks._mk(
                        "com_flag", "warn", "SW_COM_FLAG_UNREADABLE",
                        "读不到 CommandInProgress 标志",
                        "确认 SW 未处于模态对话框/忙状态，必要时调用 recover。",
                    ))
            except Exception as exc:  # noqa: BLE001
                checks.append(health_checks._mk(
                    "sw_read", "fail", "SW_READ_FAILED",
                    "只读读取文档状态失败：%s: %s" % (type(exc).__name__, exc),
                    "检查 SW 是否卡在模态框/忙碌；必要时先调用 recover 再重试。",
                ))

    summary = health_checks.summary(checks)
    return {
        "ok": summary["ok"],
        "passed": summary["ok"],
        "checks": checks,
        "summary": summary,
        "live": live,
        "elapsedMs": int((time.perf_counter() - started) * 1000),
        "note": "selftest 只做环境与只读探测，不打开/关闭/保存任何文档",
    }
