# -*- coding: utf-8 -*-
"""T14 模型能力预检与纯文本诚实降级（纯逻辑，不碰 SolidWorks/COM）。

解决的问题：纯文本模型拿到“参考图/PDF → 建模”的任务时，容易跳过识图直接
猜尺寸。这里把“运行时能不能看图”变成调用方能显式声明的可选控制字段，并在
真正需要看图的建模请求上明确停住；纯文本模型仍可走 `ref_trace` 等离线视觉
工具，把图片转成 plan / 尺寸账本后再建模——那属于 `vision=delegated`。

可选 `capabilities` 字段（缺省完全兼容老调用，缺失不阻塞）：

  capabilities: {
    "vision": "yes" | "no" | "delegated",   # 运行时能否直接看图
    "sw_bridge": true/false,                # 可选：本机 SW 桥是否可用
    "shell": true/false,                    # 可选：是否能跑本地脚本
    "reviewer": "<看图的 reviewer / 工具名>"  # delegated 时建议显式给出
  }

纯文本模型收到图片任务且声明 `vision=no` 时：
- 建模写操作（参考图任务）直接回 `NEEDS_VISION`，不进入 handler；
- `ref_trace` / `ref_overlay` / `reference_check` 属于离线视觉工具，允许作为
  视觉委托运行，调用方消费其文本结果（plan / 尺寸账本）继续建模。

预检只认声明，不猜运行时真实能力；缺省不阻塞老任务，但带图片输入时会回
`visionPreflight.warning` 提示补声明。
"""

import os


VISION_STATES = ("yes", "no", "delegated")
LEDGER_CLASSES = ("exact", "inferred", "designer-choice", "unsupported")
_CAP_KEYS = ("vision", "sw_bridge", "shell", "reviewer")
_IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif", ".pdf",
}
_DELEGATED_VISION_OPS = {"ref_trace", "ref_overlay", "reference_check"}
_REF_KEYS = {
    "image", "image_path", "reference_image", "reference_images", "images",
    "source_image", "sourceImage", "ref_image", "sketch_image",
    "drawing", "drawing_path", "references", "ref",
}

NEEDS_VISION_MESSAGE = (
    "当前运行时声明 vision=no，不能直接看图。请停在识图步骤："
    "① 向用户索要尺寸表/关键尺寸/特征清单；"
    "② 由能看图的 reviewer 先给出结构化识图结果（或显式委托后传 capabilities.vision=delegated + reviewer）；"
    "③ 调用 ref_trace 生成 plan/尺寸账本，再把文本结果交给建模。"
    "不要按文件名、图注或猜测输出几何。"
)


class VisionError(ValueError):
    """预检参数错误或 NEEDS_VISION 阻断（调用方转成 SwError）。"""

    def __init__(self, message, code="BAD_REQUEST"):
        super().__init__(str(message))
        self.code = str(code or "BAD_REQUEST")


def _parse_yes_no(value, name):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n", ""):
        return False
    raise VisionError("%s 必须是布尔值（true/false）" % name)


def normalize_capabilities(raw):
    """校验并规范化 capabilities；None 表示未声明（兼容老调用）。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise VisionError("capabilities 必须是对象，只认 vision / sw_bridge / shell / reviewer")
    unknown = [key for key in raw if key not in _CAP_KEYS]
    if unknown:
        raise VisionError("capabilities 不支持字段：%s（只认 vision / sw_bridge / shell / reviewer）"
                          % "、".join(sorted(str(k) for k in unknown)))
    out = {}
    if "vision" in raw:
        value = raw.get("vision")
        if isinstance(value, bool):
            value = "yes" if value else "no"
        else:
            value = str(value or "").strip().lower()
            if value in ("true", "1", "on", "y"):
                value = "yes"
            elif value in ("false", "0", "off", "n"):
                value = "no"
        if value not in VISION_STATES:
            raise VisionError("capabilities.vision 必须是 yes / no / delegated，收到 %r"
                              % (raw.get("vision"),))
        out["vision"] = value
    else:
        out["vision"] = "unknown"
    for key in ("sw_bridge", "shell"):
        if key in raw:
            out[key] = _parse_yes_no(raw.get(key), "capabilities." + key)
    if raw.get("reviewer") not in (None, ""):
        reviewer = str(raw.get("reviewer")).strip()
        if not reviewer:
            raise VisionError("capabilities.reviewer 不能为空字符串")
        out["reviewer"] = reviewer
    return out


def split_capabilities(args):
    """剥离可选控制字段 capabilities，返回 (clean_args, capabilities)。"""
    raw = args or {}
    if not isinstance(raw, dict):
        return raw, None
    if "capabilities" not in raw:
        return raw, None
    clean = dict(raw)
    return clean, normalize_capabilities(clean.pop("capabilities"))


def _looks_like_image_ref(value):
    if not isinstance(value, str):
        return False
    text = value.strip().strip('"').strip("'")
    if not text or len(text) > 1024:
        return False
    path = text.split("?", 1)[0].split("#", 1)[0]
    return os.path.splitext(path)[1].lower() in _IMAGE_EXTS


def _collect_refs(value, out):
    if isinstance(value, str):
        if _looks_like_image_ref(value):
            out.append(value.strip())
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            _collect_refs(item, out)
    elif isinstance(value, dict):
        for key in ("path", "file", "image", "src", "ref", "name"):
            if key in value:
                _collect_refs(value[key], out)


def _walk_ref_keys(value, out):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _REF_KEYS:
                _collect_refs(item, out)
            elif isinstance(item, (dict, list, tuple)):
                _walk_ref_keys(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _walk_ref_keys(item, out)


def image_refs(op, args, card=None):
    """收集输入侧的图片/PDF 参考（只认输入键，不把 preview_out 等输出当参考）。"""
    refs = []
    _walk_ref_keys(args or {}, refs)
    if isinstance(card, dict):
        card_view = {}
        for key, item in card.items():
            # 开工卡的可选参考字段；features/note 等业务字段不猜。
            if key in _REF_KEYS or key in ("source_image", "sourceImage", "drawing_path"):
                card_view[key] = item
        _walk_ref_keys(card_view, refs)
    unique = []
    seen = set()
    for ref in refs:
        if ref not in seen:
            seen.add(ref)
            unique.append(ref)
    return unique


def evaluate(op, args, capabilities=None, card=None):
    """生成 visionPreflight 结果；不抛业务阻断，由调用方按 blocked 处理。"""
    cap = capabilities
    if cap is None and isinstance(card, dict) and card.get("capabilities") is not None:
        cap = normalize_capabilities(card.get("capabilities"))
    vision = (cap or {}).get("vision") or "unknown"
    reviewer = (cap or {}).get("reviewer")
    declared = capabilities is not None or (
        isinstance(card, dict) and card.get("capabilities") is not None)
    refs = image_refs(op, args, card)
    result = {
        "declared": bool(declared),
        "vision": vision,
        "imageRefs": refs,
    }
    if reviewer:
        result["reviewer"] = reviewer
    if not refs:
        result.update({"status": "not_applicable", "allowed": True})
        return result
    if str(op) in _DELEGATED_VISION_OPS:
        result.update({
            "status": "delegated",
            "allowed": True,
            "delegatedBy": str(op),
            "message": "%s 是离线视觉工具，可代看图片/PDF；纯文本模型消费其 plan/尺寸账本继续建模，不需要直接看图。" % op,
        })
        return result
    if vision == "no":
        result.update({
            "status": "needs_vision",
            "allowed": False,
            "blocked": True,
            "code": "NEEDS_VISION",
            "message": NEEDS_VISION_MESSAGE,
        })
        return result
    if vision == "yes":
        result.update({"status": "ready", "allowed": True})
        return result
    if vision == "delegated":
        result.update({"status": "delegated", "allowed": True})
        if not reviewer:
            result["warning"] = ("vision=delegated 但未提供 reviewer；"
                                 "建议显式给 capabilities.reviewer，或改用 ref_trace 结果作为视觉委托。")
        return result
    result.update({
        "status": "unknown",
        "allowed": True,
        "warning": ("输入含图片/PDF 但未声明 capabilities.vision；纯文本模型应先声明 "
                    "vision=no 并索要尺寸表，或走 ref_trace / 显式委托 reviewer。不要猜图。"),
    })
    return result


def is_active(vision_preflight):
    """是否值得把预检结果挂进回包（有声明或带图片输入时挂）。"""
    return bool(vision_preflight and (
        vision_preflight.get("declared") or vision_preflight.get("imageRefs")))


def enforce(vision_preflight):
    """按预检结果阻断；只在明确声明 vision=no 且命中看图任务时触发。"""
    if isinstance(vision_preflight, dict) and vision_preflight.get("blocked"):
        raise VisionError(vision_preflight.get("message") or NEEDS_VISION_MESSAGE,
                          code=vision_preflight.get("code") or "NEEDS_VISION")