# -*- coding: utf-8 -*-
"""sketch_face 编排实现（从 ops_sketch_datum.py 拆出，保持入口与行为不变）。"""


def run(args, *,
        _sw, _target_doc, sw_com,):
    """sketch_face 主体；依赖由 ops_sketch_datum.py 入口注入以保持测试接缝。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)
    point = args.get("face_point_mm")
    normal = args.get("face_normal")
    if point is not None:
        sw_com._point(point)  # 只校验格式（_point 会换成米，这里要的是 mm 原值）
    if normal is not None:
        sw_com._point(normal)
    return sw_com.sketch_on_face(
        doc,
        point_mm=point,
        normal=normal,
        entities=args.get("entities") or [],
        constraints=args.get("constraints") or None,
        dimensions=args.get("dimensions") or None,
        coords=args.get("coords"),
    )
