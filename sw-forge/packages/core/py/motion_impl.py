# -*- coding: utf-8 -*-
"""motion 编排实现（从 ops_motion.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        ASSEMBLY, _action_build_profiles, _action_calculate, _action_capture_frames,
        _action_create, _action_export_avi, _action_export_video,
        _action_linear_motor, _action_list, _action_play, _action_results,
        _action_rotary_motor, _action_set_config, _action_set_motor, _action_set_study_type,
        _action_stop, _action_validate, _ensure_motion_typelib, _safe_int, _target_doc, sw_com,):
    """motion 主体；依赖由 ops_motion.py 入口注入以保持测试接缝。"""
    args = args or {}
    action = str(args.get("action") or "list").strip().lower().replace("-", "_")
    if action in ("build_profiles", "profiles", "dual_motor_profiles", "profile_curves"):
        return _action_build_profiles(args)
    if not (args.get("doc") or args.get("path") or args.get("title")):
        raise sw_com.SwError("DOC_REQUIRED：motion 必须显式带 doc（文档标题或路径），不要依赖活动文档")
    sw = sw_com.connect()
    doc = _target_doc(sw, args)
    if doc is None:
        raise sw_com.SwError("NO_ACTIVE_DOC：没有目标文档；先打开或新建装配体")
    kind = _safe_int(sw_com._doc_type(doc), 0)
    if kind != ASSEMBLY:
        raise sw_com.SwError(
            "WRONG_DOC_TYPE：motion 只作用于装配体，当前文档类型是 %s（1=零件 2=装配 3=工程图）"
            % (kind or "未知")
        )
    _ensure_motion_typelib()
    if action in ("list", "inspect", "status"):
        return _action_list(doc, args)
    if action in ("create", "new", "new_study", "create_study"):
        return _action_create(doc, args)
    if action in ("set_study_type", "study_type", "convert_study"):
        return _action_set_study_type(doc, args)
    if action in ("set_config", "config", "configure", "set_properties"):
        return _action_set_config(doc, args)
    if action in ("rotary_motor", "rotary", "rotational_motor", "motor_rotary", "add_rotary_motor"):
        return _action_rotary_motor(doc, args)
    if action in ("set_motor", "update_motor", "modify_motor", "motor_set", "motor_update"):
        return _action_set_motor(doc, args)
    if action in ("linear_motor", "linear", "motor_linear", "add_linear_motor"):
        return _action_linear_motor(doc, args)
    if action in ("calculate", "calc", "compute"):
        return _action_calculate(doc, args)
    if action in ("results", "result", "summary"):
        return _action_results(doc, args)
    if action in ("validate", "check", "verify"):
        return _action_validate(doc, args)
    if action == "play":
        return _action_play(doc, args)
    if action == "stop":
        return _action_stop(doc, args)
    if action in ("export_avi", "save_avi", "avi"):
        return _action_export_avi(doc, args)
    if action in ("capture_frames", "render_frames", "replay_frames", "frames"):
        return _action_capture_frames(doc, args)
    if action in ("export_video", "save_video", "render_video", "mp4"):
        return _action_export_video(doc, args)
    raise sw_com.SwError(
        "BAD_REQUEST：motion action=%s 不支持（可用：list/create/set_study_type/set_config/rotary_motor/linear_motor/set_motor/calculate/results/validate/play/stop/export_avi/capture_frames/export_video/build_profiles）"
        % action
    )
