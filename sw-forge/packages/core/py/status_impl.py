# -*- coding: utf-8 -*-
"""status 编排实现（从 ops_document.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _doc_census, body_probe, capabilities, platform, sw_com,):
    """status 主体；依赖由 ops_document.py 入口注入以保持测试接缝。"""
    st = sw_com.get_status()
    data = {
        "bridge": "ok",
        "python": platform.python_version(),
        "sw": "运行中" if st.running else "未连接",
    }
    if st.document:
        data["document"] = st.document
    if st.extra:
        data["instance"] = st.extra
    if st.error:
        data["notes"] = st.error

    # SW 在跑就把文档账一起报上来；连不上时这一节不该让 status 整个失败
    if st.running:
        try:
            sw = sw_com.connect()
            # S5/G3：给 doctor --live / 健康诊断用的主机版本门禁快照；只读
            try:
                data["hostVersion"] = capabilities.evaluate(capabilities._read_revision(sw))
            except Exception as exc:  # noqa: BLE001
                data["hostVersionError"] = "%s: %s" % (type(exc).__name__, exc)
            census = _doc_census(sw, with_meta=True)
            data["documents"] = census["documents"]
            data["docCount"] = census["total"]
            data["mine"] = census["mine"]
            data["memoryMb"] = census["memoryMb"]
            # T60：status 顺带回活动文档的 Body 清单/重叠提示，只读且失败不阻断 status
            try:
                active_doc = sw_com.active_doc_or_none(sw)
                if active_doc is not None:
                    manifest = body_probe.body_manifest(active_doc)
                    data["activeDoc"] = sw_com.doc_title(active_doc)
                    data["bodies"] = manifest["bodies"]
                    data["bodyCount"] = manifest["bodyCount"]
                    data["overlapPairs"] = manifest["overlapPairs"]
                    data["bodySummaryHint"] = manifest["summaryHint"]
            except Exception as exc:  # noqa: BLE001
                data["bodyManifestError"] = "%s: %s" % (type(exc).__name__, exc)
        except Exception as exc:  # noqa: BLE001
            data["censusError"] = "%s: %s" % (type(exc).__name__, exc)
    return data
