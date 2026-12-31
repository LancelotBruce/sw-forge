# -*- coding: utf-8 -*-
"""build 编排实现（从 ops_document.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _sw, _target_doc, sw_com,):
    """build 主体；依赖由 ops_document.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    steps = args.get("steps") or []
    result = sw_com.build(doc, steps, atomic=bool(args.get("atomic", True)))
    # sw_feature.build 用 {ok:false, error, failedStep, rolled_back, ...} 报告失败；
    # 不能把它当成功 data 交回桥层包装成外层 ok:true——调用方/日志/几何断言
    # 会误判建模成功，真实失败原因也被吞。转成 SwError 让外层透传 code/message，
    # 同时把完整失败报告留在 data 里供排查与回滚核对。
    if isinstance(result, dict) and result.get("ok") is False:
        text = str(result.get("error") or "BUILD_FAILED：建模步骤失败").strip()
        code, sep, message = text.partition("：")
        if not sep or not code.strip():
            text = "BUILD_FAILED：%s" % (message or text)
        err = sw_com.SwError(text)
        err.data = result
        raise err
    return result
