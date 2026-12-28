# -*- coding: utf-8 -*-
"""
参数与配置：列尺寸、批量改尺寸、配置管理、方程式、设计自查。

────────────────────────────────────────────────────────────
两个容易踩死的点
────────────────────────────────────────────────────────────

1) 单位链：Node 侧 mm → 这里转米 → SW 的 SystemValue 是米。
   漏转一次就是 1000 倍的错误，而且模型看起来"只是小了一点点"。
   所以 set 之后必须回读，本文件的做法是写完立刻读回来跟目标值比。

2) 配置范围用的是 swSetValueInConfiguration_e，值是反直觉的：
       swSetValue_InThisConfiguration      = 1
       swSetValue_InAllConfigurations      = 2
       swSetValue_InSpecificConfigurations = 3
   （不是从 0 开始的连续值，0 是 UseCurrentSetting）。
   改错范围会把整个系列的配置一起改掉，所以这里显式写死这几个数，不做加减推算。

状态：0.1.0 未实机验证。
"""

import os

import sw_com
import sketch_gate
from sw_forge_runtime import _sw, _target_doc, _need, log

# swSetValueInConfiguration_e
SET_THIS = 1
SET_ALL = 2
SET_SPECIFIC = 3

# swConstrainedStatus_e
CONSTRAINED_NAMES = {
    1: "未知",
    2: "欠定义",
    3: "完全定义",
    4: "过定义",
    5: "无解",
    6: "无效解",
    7: "自动求解关闭",
}
UNDER_CONSTRAINED = 2


# ------------------------------------------------------------ 辅助

def _features(doc):
    """按特征树顺序吐 IFeature。FirstFeature / GetNextFeature 是唯一可靠的全量遍历。

    本机 pywin32 把 SW 的很多零参方法暴露成属性（GetCount、EditRebuild3、
    GetConfigurationNames 等都是），所以统一用 sw_com._value 按类型名判断。
    """
    feat = sw_com._value(doc, "FirstFeature")
    guard = 0
    while feat is not None and guard < 2000:
        yield feat
        guard += 1
        feat = sw_com._value(feat, "GetNextFeature")


def _feature_name(feat):
    try:
        return str(feat.Name or "")
    except Exception:  # noqa: BLE001
        return ""


SKETCH_KIND = "ProfileFeature"
PROBE_MAX_INDEX = 30
PROBE_MISS_LIMIT = 3


def _feature_kind(feat):
    try:
        return str(sw_com._value(feat, "GetTypeName2") or "")
    except Exception:  # noqa: BLE001
        return ""


def _base_key(name):
    """D1@草图1@零件.Part → D1@草图1。去重用：显示尺寸链给的是 FullName，
    探测用的是不带零件后缀的短名，不归一化就会把同一尺寸列两遍。"""
    parts = str(name or "").split("@")
    return "@".join(parts[:2]) if len(parts) >= 2 else str(name or "")


def _probe_sketch_dims(doc, fname, seen, out, limit, value_cfg="", active_cfg=""):
    """草图草绘尺寸只认 doc.Parameter("D{n}@{草图名}")。

    2026-12-09 实机结论：IFeature.GetFirstDisplayDimension 对草图特征返回空，
    草图里的驱动尺寸（D1@草图1 这类）一个都列不出来 —— 于是"改外形长宽"整条路
    断在枚举这一步（仪表盒底壳考题的验收 5/6 就是这么挂的）。
    这里按 D1..D30 探测，连续 3 个探不到就停，避免无谓的 COM 往返。
    value_cfg 非空时读指定配置（装配组件引用的配置可能不是文档活动配置）。
    """
    miss = 0
    for index in range(1, PROBE_MAX_INDEX + 1):
        if len(out) >= limit:
            return
        name = "D%d@%s" % (index, fname)
        if name in seen or _base_key(name) in seen:
            continue
        try:
            dim = doc.Parameter(name)
        except Exception:  # noqa: BLE001
            dim = None
        if dim is None:
            miss += 1
            if miss >= PROBE_MISS_LIMIT:
                return
            continue
        miss = 0
        full = name
        try:
            full = str(dim.FullName or name)
        except Exception:  # noqa: BLE001
            pass
        seen.add(full)
        seen.add(name)
        try:
            if value_cfg:
                value_mm = sw_com.read_dim_config_si(dim, value_cfg, active_cfg) * 1000.0
            else:
                value_mm = float(dim.SystemValue) * 1000.0
        except Exception:  # noqa: BLE001
            value_mm = float("nan")
        out.append({"name": full, "valueMm": value_mm, "feature": fname, "source": "sketch"})


def _collect_dimensions(doc, limit, value_cfg="", active_cfg=""):
    """遍历特征 → 显示尺寸 → IDimension，草图特征再补一轮 Parameter 探测。

    拿的是 FullName，可以直接喂 doc.Parameter / SetSystemValue3。
    2026-12-09 修：只走显示尺寸链会漏掉草绘尺寸（轮廓长宽就在里面），
    所以 ProfileFeature 额外探测 D1..Dn@{草图名}，按 FullName 去重，
    source 标 feature / sketch 以示来源。
    遍历显示尺寸走 iter_display_dimensions（GetNextDisplayDimension 链）；
    老路径 GetNext3 在 SW2024 上会断在第一个尺寸。
    """
    out = []
    seen = set()
    for feat in _features(doc):
        if len(out) >= limit:
            break
        fname = _feature_name(feat)
        try:
            display_dims = list(sw_com.iter_display_dimensions(feat, limit=max(1, limit - len(out))))
        except Exception:  # noqa: BLE001
            display_dims = []
        for dd in display_dims:
            if len(out) >= limit:
                break
            try:
                dim = sw_com._value(dd, "GetDimension2", 0)
            except Exception:  # noqa: BLE001
                dim = None
            if dim is not None:
                try:
                    name = str(dim.FullName)
                except Exception:  # noqa: BLE001
                    name = ""
                if name and name not in seen:
                    try:
                        seen.add(name)
                        seen.add(_base_key(name))
                        if value_cfg:
                            value_mm = sw_com.read_dim_config_si(dim, value_cfg, active_cfg) * 1000.0
                        else:
                            value_mm = float(dim.SystemValue) * 1000.0
                        out.append({
                            "name": name,
                            "valueMm": value_mm,
                            "feature": fname,
                            "source": "feature",
                        })
                    except Exception as exc:  # noqa: BLE001
                        log("读尺寸失败（%s）: %s" % (fname, exc))
        if _feature_kind(feat) == SKETCH_KIND:
            _probe_sketch_dims(doc, fname, seen, out, limit, value_cfg, active_cfg)
    return out


def _equations(doc):
    out = []
    try:
        mgr = sw_com._value(doc, "GetEquationMgr")
    except Exception as exc:  # noqa: BLE001
        return out, "取方程式管理器失败: %s" % exc
    if mgr is None:
        return out, None
    try:
        count = int(sw_com._value(mgr, "GetCount"))
    except Exception as exc:  # noqa: BLE001
        return out, "读方程式条数失败: %s" % exc
    for index in range(count):
        try:
            out.append({"index": index, "text": str(sw_com._value(mgr, "Equation", index))})
        except Exception:  # noqa: BLE001
            try:
                out.append({"index": index, "text": str(mgr.get_Equation(index))})
            except Exception:  # noqa: BLE001
                out.append({"index": index, "text": "(读不出来)"})
    return out, None


def _configurations(doc):
    names = []
    try:
        raw = sw_com._value(doc, "GetConfigurationNames")
        names = [str(n) for n in raw] if raw else []
    except Exception as exc:  # noqa: BLE001
        log("GetConfigurationNames 失败: %s" % exc)
    active = ""
    try:
        active = str(sw_com._value(sw_com._value(doc, "GetActiveConfiguration"), "Name") or "")
    except Exception:  # noqa: BLE001
        pass
    return names, active


def _rebuild_errors(doc):
    try:
        return int(doc.Extension.GetWhatsWrongCount())
    except Exception:  # noqa: BLE001
        return None


def _component_raw(comp, getter):
    try:
        value = sw_com._value(comp, getter)
        return str(value) if value not in (None, "") else ""
    except Exception:  # noqa: BLE001
        return ""


def _component_name(comp):
    for getter in ("Name2", "Name"):
        name = _component_raw(comp, getter)
        if name:
            return name
    return "(无名)"


def _component_path(comp):
    return _component_raw(comp, "GetPathName")


def _component_configuration(comp):
    return _component_raw(comp, "ReferencedConfiguration")


def _components(assembly, top_only=True):
    try:
        raw = assembly.GetComponents(bool(top_only))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "COM_ERROR：取装配组件列表失败（%s: %s）" % (type(exc).__name__, exc)
        )
    return list(raw) if raw else []


def _path_key(text):
    raw = str(text or "").strip()
    if not raw:
        return ""
    try:
        return os.path.normcase(os.path.abspath(raw)).casefold()
    except Exception:  # noqa: BLE001
        return raw.casefold()


def _component_score(comp, key):
    """给组件匹配打分：精确 Name2 > Name/路径 > basename > 去后缀 > 短名 > 零件名前缀。

    同分命中多个时由调用方按歧义拒绝，不能像旧 helper 那样取第一个——
    参数读写改错组件的代价太高。
    """
    needle = str(key or "").strip().casefold()
    if not needle:
        return 0
    name2 = _component_raw(comp, "Name2").casefold()
    name = _component_raw(comp, "Name").casefold()
    path = _component_path(comp)
    base = os.path.basename(path).casefold() if path else ""
    base_noext = os.path.splitext(base)[0]
    scores = []
    if name2 == needle:
        scores.append(100)
    if name == needle:
        scores.append(95)
    if name2:
        short = name2.split("@", 1)[0]
        if short == needle:
            scores.append(85)
        prefix = name2.split("-", 1)[0]
        if prefix == needle:
            scores.append(60)
    if path:
        if os.path.isabs(str(key)) and _path_key(path) == _path_key(key):
            scores.append(90)
        if base == needle:
            scores.append(80)
        if base_noext == needle:
            scores.append(75)
    return max(scores) if scores else 0


def _match_components(comps, key):
    scored = []
    for comp in comps:
        score = _component_score(comp, key)
        if score > 0:
            scored.append((score, comp))
    if not scored:
        return []
    best = max(score for score, _ in scored)
    hits = []
    seen = set()
    for score, comp in scored:
        if score != best:
            continue
        sig = (_component_name(comp), _component_path(comp))
        if sig in seen:
            continue
        seen.add(sig)
        hits.append(comp)
    return hits


def _find_component(assembly, key):
    top = _components(assembly, top_only=True)
    hits = _match_components(top, key)
    if not hits:
        # 顶层没有命中时，再查 GetComponents(False) 的扁平清单（含子装配内组件）
        try:
            all_comps = _components(assembly, top_only=False)
        except Exception:  # noqa: BLE001
            all_comps = []
        if all_comps:
            hits = _match_components(all_comps, key)
    if not hits:
        available = "、".join(_component_name(c) for c in top[:20]) or "无"
        raise sw_com.SwError(
            "BAD_REQUEST：找不到组件 %s（当前顶层组件：%s）" % (key, available)
        )
    if len(hits) > 1:
        cands = "；".join(
            "%s（%s）" % (_component_name(c), _component_path(c) or "无路径")
            for c in hits
        )
        raise sw_com.SwError(
            "COMPONENT_AMBIGUOUS：component=%s 匹配到多个组件：%s；"
            "请改用 Name2 全名或完整路径" % (key, cands)
        )
    return hits[0]


def _component_model(comp, label):
    suppressed = False
    try:
        suppressed = bool(sw_com._value(comp, "IsSuppressed"))
    except Exception:  # noqa: BLE001
        suppressed = False
    if suppressed:
        raise sw_com.SwError(
            "COMPONENT_SUPPRESSED：组件 %s 已压缩，无法读写尺寸；先在装配体解除压缩"
            % label
        )
    try:
        model = sw_com._value(comp, "GetModelDoc2")
    except Exception:  # noqa: BLE001
        model = None
    if model is None:
        # 轻化/未完全解析的组件先尝试解析（2=完全解析，3=解析）
        for state in (2, 3):
            try:
                sw_com._value(comp, "SetSuppression2", state)
            except Exception:  # noqa: BLE001
                continue
            try:
                model = sw_com._value(comp, "GetModelDoc2")
            except Exception:  # noqa: BLE001
                model = None
            if model is not None:
                break
    if model is None:
        raise sw_com.SwError(
            "COMPONENT_NOT_RESOLVED：组件 %s 的零件文档未加载（可能是轻化、压缩或虚拟件），"
            "先在装配体里解除轻化/压缩再试" % label
        )
    kind = sw_com._doc_type(model)
    if kind == sw_com.SW_DOC_ASSEMBLY:
        raise sw_com.SwError(
            "WRONG_COMPONENT：组件 %s 是子装配体，不能直接读写尺寸；请指定其下零件"
            % label
        )
    if kind != sw_com.SW_DOC_PART:
        raise sw_com.SwError(
            "WRONG_DOC_TYPE：组件 %s 对应的文档不是零件（类型 %s）" % (label, kind or "未知")
        )
    return model


def _target_context(sw, args):
    """解析目标：不带 component 沿用单文档路径；带 component 先找装配组件再取零件文档。"""
    raw = args.get("component")
    if raw is None:
        key = ""
    elif not isinstance(raw, str):
        raise sw_com.SwError("BAD_REQUEST：component 只接受一个组件名字符串")
    else:
        key = raw.strip()
    base = _target_doc(sw, args)
    if not key:
        return {
            "doc": base,
            "title": sw_com.doc_title(base),
            "component": None,
            "assembly": None,
            "restore": None,
        }
    kind = sw_com._doc_type(base)
    if kind != sw_com.SW_DOC_ASSEMBLY:
        raise sw_com.SwError(
            "WRONG_DOC_TYPE：带 component 时 doc/当前活动文档必须是装配体（当前是 %s）；"
            "请把 doc 写成装配体文件名" % sw_com.DOC_TYPE_NAMES.get(kind, "未知(%s)" % kind)
        )
    comp = _find_component(base, key)
    model = _component_model(comp, key)
    comp_path = _component_path(comp)
    title = sw_com.doc_title(model) or os.path.basename(comp_path)
    return {
        "doc": model,
        "title": title,
        "component": {
            "name": _component_name(comp),
            "path": comp_path,
            "configuration": _component_configuration(comp),
        },
        "assembly": {
            "title": sw_com.doc_title(base),
            "path": sw_com.doc_path(base) or "",
        },
        "restore": base,
    }


def _context_meta(ctx, doc):
    out = {
        "doc": ctx.get("title") or sw_com.doc_title(doc),
        "docPath": sw_com.doc_path(doc) or "",
    }
    if ctx.get("component") is not None:
        out["component"] = dict(ctx["component"])
        out["assembly"] = dict(ctx["assembly"])
    return out


def _target_configuration(component, configs, active):
    """组件模式下默认配置跟组件引用配置走；引用配置缺失时退回文档活动配置。"""
    ref = str((component or {}).get("configuration") or "").strip()
    if not ref:
        return active
    if configs and ref not in configs:
        raise sw_com.SwError(
            "BAD_REQUEST：组件 %s 引用的配置 %s 不在目标零件配置里（现有：%s）"
            % ((component or {}).get("name") or "", ref, ", ".join(configs) or "无")
        )
    return ref


def _bool_flag(value, name, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n", ""):
        return False
    raise sw_com.SwError("BAD_REQUEST：%s 必须是布尔值（true/false）" % name)


def _check_save_request(doc):
    path = sw_com.doc_path(doc) or ""
    if not path:
        raise sw_com.SwError(
            "SAVE_AS_REQUIRED：目标文档还没有保存路径（新建或虚拟件），不能 save=true；"
            "先另存为再调用，或去掉 save"
        )
    try:
        read_only = bool(sw_com.is_read_only(doc))
    except Exception:  # noqa: BLE001
        read_only = False
    if read_only:
        raise sw_com.SwError(
            "READ_ONLY_DOC：目标文档是只读打开的，不能保存；请关闭后以可写方式重开"
        )
    return path


def _save_target(doc):
    path = sw_com.doc_path(doc) or ""
    info = {"requested": True, "ok": False, "path": path, "error": None}
    try:
        result = sw_com.save_in_place(doc)
    except Exception as exc:  # noqa: BLE001
        info["error"] = "%s: %s" % (type(exc).__name__, exc)
        return info
    if not isinstance(result, dict):
        info["error"] = "save_in_place 返回异常类型 %s" % type(result).__name__
        return info
    if result.get("ms") is not None:
        info["ms"] = result.get("ms")
    if result.get("ok"):
        info["ok"] = True
        try:
            info["bytes"] = os.path.getsize(path)
        except Exception:  # noqa: BLE001
            info["bytes"] = None
    else:
        info["error"] = str(result.get("error") or "Save2 返回失败")
    return info


def _resolve_scope(scope, configurations, active="", default_config=""):
    """把 scope 变成 (回包用标签, 目标配置名列表)。"""
    raw = str(scope or "current").strip()
    if raw in ("", "current"):
        current = default_config or active
        targets = [current] if current else [""]
        label = "current"
    elif raw == "all":
        targets = list(configurations) if configurations else [active or ""]
        label = "all"
    else:
        if raw not in configurations:
            raise sw_com.SwError(
                "BAD_REQUEST：scope=%s 既不是 current/all，也不是已有配置（现有：%s）"
                % (raw, ", ".join(configurations) or "无")
            )
        targets = [raw]
        label = raw
    unique = []
    for cfg in targets:
        if cfg not in unique:
            unique.append(cfg)
    return label, unique


def _tol_mm(target_mm):
    return max(1e-4, abs(target_mm) * 1e-6)


# ------------------------------------------------------------ 五个操作

def param_list(args):
    sw = _sw(args)
    ctx = _target_context(sw, args)
    doc = ctx["doc"]
    restore = ctx.get("restore")
    try:
        return _param_list_target(sw, ctx, args, doc)
    finally:
        if restore is not None:
            try:
                sw_com._activate_doc(restore, ctx["assembly"]["title"])
            except Exception as exc:  # noqa: BLE001
                log("还原活动装配体失败: %s" % exc)


def _param_list_target(sw, ctx, args, doc):
    limit = int(args.get("limit") or 200)
    title = ctx.get("title") or sw_com.doc_title(doc)
    stem = os.path.splitext(title)[0]
    sw_com._activate_doc(doc, title)  # 显示尺寸链只认活动文档，先拉回前台
    configs, active = _configurations(doc)
    component = ctx.get("component")
    value_cfg = ""
    if component is not None:
        value_cfg = _target_configuration(component, configs, active)
    equations, eq_error = _equations(doc)
    dims = _collect_dimensions(doc, limit, value_cfg=value_cfg, active_cfg=active)
    data = {
        "ok": True,
        "doc": title,
        "docPath": sw_com.doc_path(doc) or "",
        "docActive": sw_com.doc_title(sw_com._value(sw, "ActiveDoc")) == title,
        "configurations": configs,
        "activeConfiguration": active,
        "equations": equations,
        "dimensions": sw_com._own_dims(doc, dims, stem),
    }
    if component is not None:
        data["component"] = dict(component)
        data["assembly"] = dict(ctx["assembly"])
        data["configuration"] = value_cfg
    if eq_error:
        data["error"] = eq_error
    return data


def param_set(args):
    """批量改尺寸：逐配置写入、立即按配置回读，失败时整批回滚。

    SW2024 SP0.1 上 SET_ALL_CONFIGS=2 写非活动配置会读回 0（Q9/Q13 实测），
    所以 scope=all / 指定配置时一律逐配置走 SET_SPECIFIC_CONFIG=3，
    并用 GetSystemValue2(配置名) 回读；活动配置的 SystemValue 不能代表别的配置。
    带 component 时 doc 是装配体：解析组件→目标零件文档，默认配置取组件引用配置，
    save=true 改完并校验成功后原地保存目标零件（不保存装配体）。
    """
    sw = _sw(args)
    ctx = _target_context(sw, args)
    doc = ctx["doc"]
    restore = ctx.get("restore")
    try:
        return _param_set_target(args, ctx, doc)
    finally:
        if restore is not None:
            try:
                sw_com._activate_doc(restore, ctx["assembly"]["title"])
            except Exception as exc:  # noqa: BLE001
                log("还原活动装配体失败: %s" % exc)


def _param_set_target(args, ctx, doc):
    values = args.get("values") or []
    if not values:
        raise sw_com.SwError("BAD_REQUEST：values 不能为空")

    configs, active = _configurations(doc)
    component = ctx.get("component")
    default_config = active
    if component is not None:
        default_config = _target_configuration(component, configs, active)
    scope_label, target_configs = _resolve_scope(
        args.get("scope"), configs, active, default_config)
    save_requested = _bool_flag(args.get("save"), "save", False)
    if save_requested:
        _check_save_request(doc)

    title = ctx.get("title") or sw_com.doc_title(doc)
    stem = os.path.splitext(title)[0]
    sw_com._activate_doc(doc, title)  # 别在"活动文档是别人"的时候改尺寸

    touches_active = (
        not active
        or active in target_configs
    )
    box_before = sw_com.part_box_mm(doc) if touches_active else None

    results = [None] * len(values)
    prepared = []
    for idx, item in enumerate(values):
        name = str(item.get("name") or "").strip()
        res = {
            "name": name,
            "ok": False,
            "beforeMm": None,
            "afterMm": None,
            "targetMm": None,
            "error": None,
        }
        try:
            target_mm = float(item.get("value"))
        except Exception:  # noqa: BLE001
            res["error"] = "value 不是数字"
            results[idx] = res
            continue
        res["targetMm"] = target_mm
        if not name:
            res["error"] = "缺 name"
            results[idx] = res
            continue
        # 尺寸名后缀写着零件名：@别的零件 一律不写（2026-12-09 实测撞过一次跨文档写入）
        owner = name.rsplit("@", 1)[-1] if "@" in name else ""
        if (owner.endswith(".Part") or owner.endswith(".SLDPRT")) and owner.split(".")[0] != stem:
            res["error"] = "这个尺寸属于别的文档（%s），拒绝跨文档写入" % owner
            results[idx] = res
            continue

        try:
            dim = doc.Parameter(name)
        except Exception as exc:  # noqa: BLE001
            res["error"] = "取尺寸失败: %s" % exc
            results[idx] = res
            continue
        if dim is None:
            res["error"] = "没有这个尺寸，先用 sw_param_list 查名字"
            results[idx] = res
            continue

        before_by_cfg = {}
        read_error = None
        for cfg in target_configs:
            try:
                before_si = sw_com.read_dim_config_si(dim, cfg, active)
                before_by_cfg[cfg] = {
                    "si": before_si,
                    "mm": before_si * 1000.0,
                }
            except Exception as exc:  # noqa: BLE001
                read_error = "读配置 %s 旧值失败: %s" % (cfg or active or "活动配置", exc)
                break
        if read_error:
            res["error"] = read_error
            results[idx] = res
            continue

        primary_cfg = active if active in before_by_cfg else target_configs[0]
        res["beforeMm"] = before_by_cfg[primary_cfg]["mm"]
        res["perConfig"] = [{
            "config": cfg or active or "",
            "beforeMm": before_by_cfg[cfg]["mm"],
            "targetMm": target_mm,
            "afterMm": None,
            "ok": False,
            "error": "未写入",
        } for cfg in target_configs]
        results[idx] = res
        prepared.append({
            "idx": idx,
            "result": res,
            "dim": dim,
            "target_mm": target_mm,
            "target_si": target_mm / 1000.0,
            "before_by_cfg": before_by_cfg,
            "primary_cfg": primary_cfg,
        })

    failure = None
    written = []
    for entry in prepared:
        res = entry["result"]
        per_cfg = res["perConfig"]
        written.append(entry)  # 先记再写：写一半失败也要按旧值恢复整项
        for j, cfg in enumerate(target_configs):
            p = per_cfg[j]
            try:
                sw_com.write_dim_config_si(entry["dim"], entry["target_si"], cfg)
            except Exception as exc:  # noqa: BLE001
                p["error"] = "写入失败: %s" % exc
                failure = {
                    "entry": entry,
                    "name": res["name"],
                    "config": cfg or active or "",
                    "error": p["error"],
                }
                break
            try:
                after_si = sw_com.read_dim_config_si(entry["dim"], cfg, active)
                after_mm = after_si * 1000.0
            except Exception as exc:  # noqa: BLE001
                p["error"] = "写后回读失败: %s" % exc
                failure = {
                    "entry": entry,
                    "name": res["name"],
                    "config": cfg or active or "",
                    "error": p["error"],
                }
                break
            p["afterMm"] = after_mm
            cfg_ok = abs(after_mm - entry["target_mm"]) <= _tol_mm(entry["target_mm"])
            p["ok"] = cfg_ok
            if not cfg_ok:
                p["error"] = "写进去 %s，读回来 %s，对不上" % (
                    entry["target_mm"], after_mm)
                failure = {
                    "entry": entry,
                    "name": res["name"],
                    "config": cfg or active or "",
                    "error": p["error"],
                }
                break
            p["error"] = None
        if failure:
            for p in per_cfg:
                if p["afterMm"] is None and p["error"] == "未写入":
                    p["error"] = "未写入：本次写入已中止"
            for later in prepared:
                if later["idx"] > entry["idx"]:
                    later["result"]["error"] = "未执行：本次批量写入已因前序失败回滚"
                    for p in later["result"].get("perConfig") or []:
                        if p.get("error") == "未写入":
                            p["error"] = "未执行"
            break

    if failure is None:
        try:
            sw_com._value(doc, "EditRebuild3")
        except Exception as exc:  # noqa: BLE001
            failure = {
                "entry": None,
                "name": "",
                "config": "",
                "error": "EditRebuild3 失败: %s" % exc,
                "stage": "rebuild",
            }

    if failure is None:
        # 重建后再逐配置复核一次，避免方程式/重建把某一配置的值改掉
        for entry in prepared:
            res = entry["result"]
            for j, cfg in enumerate(target_configs):
                p = res["perConfig"][j]
                try:
                    after_si = sw_com.read_dim_config_si(entry["dim"], cfg, active)
                    after_mm = after_si * 1000.0
                except Exception as exc:  # noqa: BLE001
                    p["ok"] = False
                    p["error"] = "重建后回读失败: %s" % exc
                    failure = {
                        "entry": entry,
                        "name": res["name"],
                        "config": cfg or active or "",
                        "error": p["error"],
                    }
                    break
                p["afterMm"] = after_mm
                cfg_ok = abs(after_mm - entry["target_mm"]) <= _tol_mm(entry["target_mm"])
                p["ok"] = cfg_ok
                p["error"] = None if cfg_ok else "写进去 %s，重建后读回 %s，对不上" % (
                    entry["target_mm"], after_mm)
                if not cfg_ok:
                    failure = {
                        "entry": entry,
                        "name": res["name"],
                        "config": cfg or active or "",
                        "error": p["error"],
                    }
                    break
            if failure:
                break

    save_info = None
    if failure is None and save_requested:
        # 写入+重建+复核都通过后再落盘；保存失败按同一套回滚恢复内存值
        save_info = _save_target(doc)
        if not save_info.get("ok"):
            failure = {
                "entry": None,
                "name": "",
                "config": "",
                "error": "保存目标文档失败: %s" % save_info.get("error"),
                "stage": "save",
            }

    if failure is not None:
        rollback_failed = []
        for entry in written:
            for cfg in target_configs:
                old = entry["before_by_cfg"][cfg]
                try:
                    sw_com.write_dim_config_si(entry["dim"], old["si"], cfg)
                except Exception as exc:  # noqa: BLE001
                    rollback_failed.append({
                        "name": entry["result"]["name"],
                        "config": cfg or active or "",
                        "stage": "write",
                        "error": str(exc),
                    })
        try:
            sw_com._value(doc, "EditRebuild3")
        except Exception as exc:  # noqa: BLE001
            rollback_failed.append({
                "name": "",
                "config": "",
                "stage": "rebuild",
                "error": str(exc),
            })
        for entry in written:
            res = entry["result"]
            restore_ok = True
            for j, cfg in enumerate(target_configs):
                p = res["perConfig"][j]
                old = entry["before_by_cfg"][cfg]
                try:
                    now_si = sw_com.read_dim_config_si(entry["dim"], cfg, active)
                    now_mm = now_si * 1000.0
                    cfg_restored = abs(now_mm - old["mm"]) <= _tol_mm(old["mm"])
                    p["restoredMm"] = now_mm
                    p["restoreOk"] = cfg_restored
                    if not cfg_restored:
                        restore_ok = False
                        rollback_failed.append({
                            "name": res["name"],
                            "config": cfg or active or "",
                            "stage": "verify",
                            "error": "回滚后读回 %s，旧值 %s" % (now_mm, old["mm"]),
                        })
                except Exception as exc:  # noqa: BLE001
                    p["restoredMm"] = None
                    p["restoreOk"] = False
                    restore_ok = False
                    rollback_failed.append({
                        "name": res["name"],
                        "config": cfg or active or "",
                        "stage": "verify",
                        "error": "回滚后回读失败: %s" % exc,
                    })
            res["ok"] = False
            res["rolledBack"] = restore_ok
            primary_idx = target_configs.index(entry["primary_cfg"])
            restored = res["perConfig"][primary_idx].get("restoredMm")
            if restored is not None:
                res["afterMm"] = restored
            if entry is failure.get("entry"):
                res["error"] = "写入失败（配置 %s）：%s；%s" % (
                    failure["config"],
                    failure["error"],
                    "已回滚" if restore_ok else "回滚未完全成功，请检查模型",
                )
            elif failure.get("entry") is None:
                label = "保存" if failure.get("stage") == "save" else "重建"
                if restore_ok:
                    res["error"] = "已回滚（%s失败：%s）" % (label, failure["error"])
                else:
                    res["error"] = "回滚未完全成功（%s失败：%s），请检查模型" % (
                        label, failure["error"])
            else:
                res["error"] = "已回滚（因 %s[%s] 失败：%s）" % (
                    failure["name"], failure["config"], failure["error"])
        rolled_back = len(rollback_failed) == 0
        box_after = sw_com.part_box_mm(doc) if touches_active else None
        data = {
            "ok": False,
            "changed": 0,
            "scope": scope_label,
            "activeConfiguration": active or None,
            "configsAffected": [c for c in target_configs if c],
            "touchesActive": touches_active,
            "results": results,
            "rolledBack": rolled_back,
            "rollbackFailed": rollback_failed,
            "failure": {
                "name": failure["name"],
                "config": failure["config"],
                "error": failure["error"],
            },
            "stage": failure.get("stage") or "write",
            "rebuildErrors": _rebuild_errors(doc),
            "boxBeforeMm": (box_before or {}).get("size_mm"),
            "boxAfterMm": (box_after or {}).get("size_mm"),
        }
        data.update(_context_meta(ctx, doc))
        if save_info is not None:
            data["save"] = save_info
        return data

    changed = 0
    for entry in prepared:
        res = entry["result"]
        primary_idx = target_configs.index(entry["primary_cfg"])
        res["ok"] = True
        res["error"] = None
        res["beforeMm"] = entry["before_by_cfg"][entry["primary_cfg"]]["mm"]
        res["afterMm"] = res["perConfig"][primary_idx]["afterMm"]
        changed += 1

    box_after = sw_com.part_box_mm(doc) if touches_active else None

    data = {
        "ok": True,
        "changed": changed,
        "scope": scope_label,
        "activeConfiguration": active or None,
        "configsAffected": [c for c in target_configs if c],
        "touchesActive": touches_active,
        "results": results,
        "rebuildErrors": _rebuild_errors(doc),
        "boxBeforeMm": (box_before or {}).get("size_mm"),
        "boxAfterMm": (box_after or {}).get("size_mm"),
    }
    data.update(_context_meta(ctx, doc))
    if save_info is not None:
        data["save"] = save_info
    return data


def param_config(args):
    sw = _sw(args)
    doc = _target_doc(sw, args)
    action = str(_need(args, "action")).strip().lower()
    configs, active = _configurations(doc)

    if action == "list":
        return {"ok": True, "action": "list", "configurations": configs, "active": active}

    name = str(args.get("name") or "").strip()
    if not name:
        raise sw_com.SwError("BAD_REQUEST：%s 必须给 name" % action)

    if action == "activate":
        if name not in configs:
            raise sw_com.SwError(
                "BAD_REQUEST：没有配置 %s（现有：%s）" % (name, ", ".join(configs) or "无")
            )
        ok = bool(sw_com._value(doc, "ShowConfiguration2", name))
        if not ok:
            # ShowConfiguration2 返回 False 有两种情况：配置不存在，或它已经是当前配置
            # （本机 pywin32 上后者也会返回 False）。回读活动配置区分这两种。
            active = sw_com._value(sw_com._value(doc, "GetActiveConfiguration"), "Name")
            if str(active or "") != name:
                raise sw_com.SwError("CONFIG_FAILED：切到 %s 失败（当前仍是 %s）" % (name, active))
        _, now = _configurations(doc)
        return {"ok": True, "action": "activate", "active": now}

    if action == "add":
        if name in configs:
            raise sw_com.SwError("BAD_REQUEST：配置 %s 已经存在" % name)
        doc.AddConfiguration3(name, str(args.get("comment") or ""), "", 0)
        configs, active = _configurations(doc)
        if name not in configs:
            raise sw_com.SwError("CONFIG_FAILED：新建 %s 没生效" % name)
        return {"ok": True, "action": "add", "active": active, "configurations": configs}

    raise sw_com.SwError("BAD_REQUEST：action 只支持 list / activate / add，收到 %s" % action)


def param_equation(args):
    sw = _sw(args)
    doc = _target_doc(sw, args)
    action = str(_need(args, "action")).strip().lower()

    if action == "list":
        equations, error = _equations(doc)
        data = {"ok": True, "action": "list", "equations": equations}
        if error:
            data["message"] = error
        return data

    mgr = sw_com._value(doc, "GetEquationMgr")
    if mgr is None:
        raise sw_com.SwError("NO_EQUATION_MGR：这个文档没有方程式管理器")

    if action == "add":
        equation = str(args.get("equation") or "").strip()
        if not equation:
            raise sw_com.SwError("BAD_REQUEST：add 必须给 equation")
        # Add2(Index, Equation, Solve)：Index 传 -1 表示追加到末尾
        code = mgr.Add2(-1, equation, True)
        if int(code) < 0:
            raise sw_com.SwError("EQUATION_FAILED：方程式被拒（返回 %s），检查语法" % code)
        sw_com._value(mgr, "EvaluateAll")
        return {"ok": True, "action": "add", "message": "已追加方程式: %s" % equation}

    if action == "delete":
        index = args.get("index")
        if index is None:
            raise sw_com.SwError("BAD_REQUEST：delete 必须给 index")
        count = int(sw_com._value(mgr, "GetCount"))
        index = int(index)
        if index < 0 or index >= count:
            raise sw_com.SwError("BAD_REQUEST：index %s 超出范围（0~%s）" % (index, count - 1))
        mgr.Delete(index)
        sw_com._value(mgr, "EvaluateAll")
        return {"ok": True, "action": "delete", "message": "已删除第 %s 条方程式" % index}

    raise sw_com.SwError("BAD_REQUEST：action 只支持 list / add / delete，收到 %s" % action)


def param_check(args):
    """交付前自查：重建 + 欠定义草图 + 特征统计。"""
    sw = _sw(args)
    doc = _target_doc(sw, args)

    try:
        sw_com._value(doc, "EditRebuild3")
    except Exception as exc:  # noqa: BLE001
        log("EditRebuild3 失败: %s" % exc)

    feature_count = 0
    under = []
    for feat in _features(doc):
        feature_count += 1
        try:
            if str(feat.GetTypeName2()) != "Sketch":
                continue
        except Exception:  # noqa: BLE001
            continue
        name = _feature_name(feat)
        try:
            sketch = sw_com._value(feat, "GetSpecificFeature2")
            status = int(sw_com._value(sketch, "GetConstrainedStatus"))
        except Exception as exc:  # noqa: BLE001
            log("读草图 %s 约束状态失败: %s" % (name, exc))
            continue
        if status == UNDER_CONSTRAINED:
            under.append(name)

    data = {
        "ok": True,
        "doc": sw_com.doc_title(doc),
        "featureCount": feature_count,
        "rebuildErrors": _rebuild_errors(doc),
        "underDefined": under,
    }
    # T19 切片 A（2026-12-29）：草图门禁三判据（完全定义 / 无 Fix / 有驱动尺寸）。
    # 自查 op 默认 warn——只报不阻断，存量件照样出结论；sketchGate=false 可跳过。
    try:
        gate_mode = sketch_gate.normalize_mode(args.get("sketchGate"), default="warn")
    except ValueError as exc:  # noqa: BLE001
        raise sw_com.SwError("BAD_REQUEST：%s" % exc)
    if gate_mode != "off":
        try:
            health = sw_com.sketch_health(doc)
            data["sketchHealth"] = health
            data["sketchGate"] = sketch_gate.evaluate(health.get("sketches"), gate_mode)
        except Exception as exc:  # noqa: BLE001
            log("sketch_health/sketch_gate 失败: %s" % exc)
            data["sketchGate"] = {"mode": gate_mode, "status": "error", "fail": False,
                                  "error": "%s: %s" % (type(exc).__name__, exc)}
    if data["rebuildErrors"] is None:
        data["notes"] = "重建错误数读不出来（API 返回空），重建本身已执行一次"
    return data


OPS = {
    "param_list": param_list,
    "param_set": param_set,
    "param_config": param_config,
    "param_equation": param_equation,
    "param_check": param_check,
}