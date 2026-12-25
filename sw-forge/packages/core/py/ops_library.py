# -*- coding: utf-8 -*-
"""
library_part —— D9 本地标准件实体库（99 规格 / 14 族，ISO/DIN 常用件）。

随包附带 catalog.json + parts/<specId>/{fit,visual}/model.{step,stl} + part.json：
  - op="list"   按 family/package/query/lod 检索规格，返回 id 列表与族系统计
  - op="get"    取单个规格的参数、datums、bbox/体积、fit/visual 两档 LOD 文件路径与哈希
  - op="import" 把选定 LOD 的 STEP/STL 复制到工作目录（默认 $SW_FORGE_WORK/library_imports），
                复制前校验 SHA-256，返回绝对路径与 libraryRef；不连接 SolidWorks、不占实机窗口。

口径：
  - fit 是装配/契约 LOD（简化实体，无螺旋螺纹/滚珠）；visual 仅作显示，可能 alias-fit。
  - 资产来源 dsh-cad-harness（Apache-2.0，许可见 library/licenses/）；尺寸为标称表，
    不是合规认证证书。
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

OPS = {}
_CATALOG_CACHE = {"catalog_path": None, "catalog_mtime": None, "catalog": None,
                  "part_cache": {}}
_MAX_LIMIT = 100
_DEFAULT_LIMIT = 30


def op(func):
    OPS[func.__name__] = func
    return func


def _bad(message):
    import sw_com
    raise sw_com.SwError("BAD_REQUEST：" + message)


def library_dir() -> str:
    override = os.environ.get("SW_FORGE_LIBRARY_DIR", "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(os.path.expandvars(override)))
    return str(Path(__file__).resolve().parents[1] / "library")


def _catalog():
    root = library_dir()
    path = os.path.join(root, "catalog.json")
    if not os.path.isfile(path):
        _bad("标准件库缺少 catalog.json：%s（可设 SW_FORGE_LIBRARY_DIR 指向库目录）" % path)
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError as exc:
        _bad("无法读取标准件库 catalog.json：%s" % exc)
    if (_CATALOG_CACHE["catalog"] is not None
            and _CATALOG_CACHE["catalog_path"] == path
            and _CATALOG_CACHE["catalog_mtime"] == mtime):
        return _CATALOG_CACHE["catalog"]
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        _bad("catalog.json 解析失败：%s" % exc)
    if not isinstance(data, dict) or not isinstance(data.get("specs"), list):
        _bad("catalog.json 结构异常：缺少 specs 数组")
    _CATALOG_CACHE["catalog_path"] = path
    _CATALOG_CACHE["catalog_mtime"] = mtime
    _CATALOG_CACHE["catalog"] = data
    _CATALOG_CACHE["part_cache"] = {}
    return data


def _part_json(spec_id: str) -> dict:
    cache = _CATALOG_CACHE["part_cache"]
    if spec_id in cache:
        return cache[spec_id]
    path = os.path.join(library_dir(), "parts", spec_id, "part.json")
    data = {}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    cache[spec_id] = data
    return data


def _family_info(catalog: dict, family: str) -> dict:
    families = catalog.get("families") or {}
    info = families.get(family) if isinstance(families, dict) else None
    return info if isinstance(info, dict) else {}


def _spec_lookup(catalog: dict, spec_id: str) -> dict:
    raw = str(spec_id or "").strip()
    if not raw:
        _bad('specId 必填，例如 "iso4762.M5x16"；先用 op:"list" 查可用规格')
    specs = catalog["specs"]
    for spec in specs:
        if spec.get("id") == raw:
            return spec
    lowered = raw.lower()
    for spec in specs:
        if str(spec.get("id", "")).lower() == lowered:
            return spec
    ids = [str(s.get("id")) for s in specs if s.get("id")]
    close = difflib.get_close_matches(raw, ids, n=5, cutoff=0.4)
    hint = "；相近规格：%s" % ", ".join(close) if close else ""
    _bad('未知 specId "%s"%s。先用 op:"list" 或 query 检索。' % (raw, hint))


def _safe_library_path(rel: str) -> str:
    root = Path(library_dir()).resolve()
    candidate = (root / str(rel)).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        _bad("标准件库路径越界：%s" % rel)
    return str(candidate)


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _limit(args: dict) -> int:
    raw = args.get("limit")
    if raw in (None, ""):
        return _DEFAULT_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        _bad("limit 必须是 1..%d 的整数（收到 %r）" % (_MAX_LIMIT, raw))
    if value < 1:
        _bad("limit 必须 >= 1（收到 %r）" % raw)
    return min(value, _MAX_LIMIT)


def _lod_available(spec: dict, lod: str) -> bool:
    entry = (spec.get("lod") or {}).get(lod)
    return isinstance(entry, dict) and entry.get("status") == "generated" and isinstance(entry.get("model"), dict)


def _list_specs(catalog: dict, args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    family_filter = str(args.get("family") or "").strip().lower()
    package_filter = str(args.get("package") or "").strip().lower()
    lod_filter = str(args.get("lod") or "").strip().lower()
    if lod_filter and lod_filter not in ("fit", "visual"):
        _bad('lod 只能是 "fit" 或 "visual"（收到 %r）' % args.get("lod"))
    limit = _limit(args)

    tokens = [t for t in query.lower().split() if t]
    rows = []
    matched_families = {}
    for spec in catalog["specs"]:
        if family_filter and str(spec.get("family", "")).lower() != family_filter:
            continue
        if package_filter and str(spec.get("package", "")).lower() != package_filter:
            continue
        lods = [lod for lod in ("fit", "visual") if _lod_available(spec, lod)]
        if lod_filter and lod_filter not in lods:
            continue
        family = str(spec.get("family", ""))
        finfo = _family_info(catalog, family)
        parts = [
            spec.get("id", ""), spec.get("spec", ""), spec.get("standard", ""),
            family, finfo.get("name", ""), finfo.get("standard", ""), finfo.get("category", ""),
        ]
        parts.extend(spec.get("tags") or [])
        params = spec.get("params") or {}
        if isinstance(params, dict):
            for k, v in params.items():
                parts.append(str(k))
                parts.append(str(v))
        hay = " ".join(str(x) for x in parts if x != "").lower()
        compact = re.sub(r"\s+", "", hay)
        if tokens and not all((t in hay or t in compact) for t in tokens):
            continue
        rows.append({
            "id": spec.get("id"),
            "spec": spec.get("spec"),
            "standard": spec.get("standard"),
            "family": family,
            "familyName": finfo.get("name", ""),
            "package": spec.get("package"),
            "lods": lods,
            "datums": list(spec.get("datums") or []),
            "params": params,
            "tags": list(spec.get("tags") or []),
        })
        matched_families[family] = matched_families.get(family, 0) + 1

    rows.sort(key=lambda r: (str(r.get("family") or ""), str(r.get("spec") or ""), str(r.get("id") or "")))
    shown = rows[:limit]
    families = [
        {
            "id": fid,
            "name": _family_info(catalog, fid).get("name", ""),
            "count": count,
        }
        for fid, count in matched_families.items()
    ]
    families.sort(key=lambda f: (-f["count"], f["id"]))
    out = {
        "op": "list",
        "catalogVersion": catalog.get("catalogVersion"),
        "total": len(catalog["specs"]),
        "matched": len(rows),
        "shown": len(shown),
        "families": families,
        "specs": shown,
    }
    if len(rows) > len(shown):
        out["note"] = "还有 %d 条未显示；用 family/query 缩小范围或提高 limit（最大 %d）" % (
            len(rows) - len(shown), _MAX_LIMIT)
    return out


def _lod_view(library_root: str, spec: dict, part: dict, lod: str) -> dict | None:
    entry = (spec.get("lod") or {}).get(lod)
    if not isinstance(entry, dict):
        return None
    model = entry.get("model") if isinstance(entry.get("model"), dict) else {}
    pj_lod = part.get(lod) if isinstance(part.get(lod), dict) else {}
    if not model:
        # 回退使用 part.json 的路径与哈希（catalog 与 part.json 同源，正常不会走到）。
        model = {
            "step": pj_lod.get("step"),
            "stl": pj_lod.get("stl"),
            "stepSha256": pj_lod.get("stepSha256"),
            "stlSha256": pj_lod.get("stlSha256"),
        }
    view = {
        "role": entry.get("role") or lod,
        "status": entry.get("status"),
    }
    mode = entry.get("mode") or pj_lod.get("mode")
    if mode:
        view["mode"] = mode
    for fmt in ("step", "stl"):
        rel = model.get(fmt)
        sha = model.get("%sSha256" % fmt) or model.get("%s_sha256" % fmt)
        if rel:
            abs_path = _safe_library_path(rel)
            exists = os.path.isfile(abs_path)
            view["%sPath" % fmt] = abs_path
            view["%sRel" % fmt] = rel
            view["%sExists" % fmt] = exists
            if exists:
                view["%sSizeBytes" % fmt] = int(os.path.getsize(abs_path))
            if sha:
                view["%sSha256" % fmt] = sha
    triangles = entry.get("triangles") or pj_lod.get("triangles")
    if triangles is not None:
        view["triangles"] = triangles
    bbox = pj_lod.get("bboxMm")
    if bbox:
        view["bboxMm"] = bbox
    return view


def _spec_detail(catalog: dict, spec: dict) -> dict:
    library_root = library_dir()
    part = _part_json(str(spec.get("id")))
    family = str(spec.get("family", ""))
    finfo = _family_info(catalog, family)
    detail = {
        "op": "get",
        "catalogVersion": catalog.get("catalogVersion"),
        "specId": spec.get("id"),
        "spec": spec.get("spec"),
        "family": family,
        "familyName": finfo.get("name", ""),
        "standard": spec.get("standard") or finfo.get("standard", ""),
        "package": spec.get("package"),
        "status": spec.get("status"),
        "source": spec.get("source"),
        "params": spec.get("params") or {},
        "tags": list(spec.get("tags") or []),
        "compatibleWith": list(spec.get("compatibleWith") or []),
        "datums": part.get("datums") or {},
        "datumsNamed": list(spec.get("datums") or (part.get("datums") or {}).keys()),
        "bboxMm": part.get("bboxMm"),
        "volumeMm3": part.get("volumeMm3"),
        "dimensionSource": part.get("dimensionSource"),
        "generatedAt": part.get("generatedAt") or catalog.get("generatedAt"),
        "lods": {},
    }
    part_json_path = os.path.join(library_root, "parts", str(spec.get("id")), "part.json")
    detail["partJsonPath"] = part_json_path if os.path.isfile(part_json_path) else None
    for lod in ("fit", "visual"):
        view = _lod_view(library_root, spec, part, lod)
        if view is not None:
            detail["lods"][lod] = view
    return detail


def _get_spec(catalog: dict, args: dict) -> dict:
    spec_id = args.get("specId")
    spec = _spec_lookup(catalog, spec_id)
    return _spec_detail(catalog, spec)


def _safe_part_stem(value, fallback: str) -> str:
    text = str(value or "").strip()
    lowered = text.lower()
    for ext in (".step", ".stp", ".stl"):
        if lowered.endswith(ext):
            text = text[: -len(ext)]
            break
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" .")
    return text or fallback


def _import_spec(catalog: dict, args: dict) -> dict:
    spec_id = args.get("specId")
    spec = _spec_lookup(catalog, spec_id)
    lod = str(args.get("lod") or "fit").strip().lower()
    if lod not in ("fit", "visual"):
        _bad('lod 只能是 "fit" 或 "visual"（收到 %r）' % args.get("lod"))
    fmt = str(args.get("format") or "step").strip().lower().lstrip(".")
    if fmt == "stp":
        fmt = "step"
    if fmt not in ("step", "stl"):
        _bad('format 只能是 "step" 或 "stl"（收到 %r）' % args.get("format"))

    detail = _spec_detail(catalog, spec)
    lod_view = detail.get("lods", {}).get(lod)
    if not lod_view:
        _bad('规格 %s 没有 "%s" LOD' % (detail["specId"], lod))
    path_key = "%sPath" % fmt
    src = lod_view.get(path_key)
    if not src or not os.path.isfile(src):
        _bad("标准件文件缺失：%s %s（%s）" % (detail["specId"], lod, path_key))
    expected = lod_view.get("%sSha256" % fmt)
    actual = _sha256_file(src)
    if expected and actual.lower() != str(expected).lower():
        _bad("标准件 SHA-256 校验失败（%s %s %s）：目录记录 %s，文件实际 %s；拒绝复制未校验字节"
             % (detail["specId"], lod, fmt, expected, actual))

    fallback = "%s_%s" % (detail["specId"], lod)
    stem = _safe_part_stem(args.get("part"), fallback)
    raw_out = args.get("outDir")
    if raw_out not in (None, ""):
        if not isinstance(raw_out, str):
            _bad("outDir 必须是目录路径")
        out_dir = os.path.abspath(os.path.expanduser(os.path.expandvars(raw_out.strip().strip('"'))))
    else:
        try:
            import paths
            out_dir = os.path.join(paths.work_dir(), "library_imports")
        except Exception:
            out_dir = os.path.join(os.getcwd(), "library_imports")
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception as exc:
        _bad("无法创建输出目录 %s：%s" % (out_dir, exc))

    filename = "%s.%s" % (stem, "step" if fmt == "step" else "stl")
    target = os.path.abspath(os.path.join(out_dir, filename))
    reused = False
    if os.path.isfile(target):
        try:
            if _sha256_file(target).lower() == actual.lower():
                reused = True
        except Exception:
            reused = False
    if not reused:
        tmp = target + ".tmp"
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, target)
        except Exception as exc:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            _bad("复制标准件失败（%s → %s）：%s" % (src, target, exc))

    size = int(os.path.getsize(target))
    library_ref = {
        "specId": detail["specId"],
        "lod": lod,
        "format": fmt,
        "catalogVersion": catalog.get("catalogVersion"),
        "package": detail.get("package"),
        "family": detail.get("family"),
        "sha256": actual,
    }
    return {
        "op": "import",
        "catalogVersion": catalog.get("catalogVersion"),
        "specId": detail["specId"],
        "family": detail.get("family"),
        "familyName": detail.get("familyName"),
        "standard": detail.get("standard"),
        "lod": lod,
        "format": fmt,
        "mode": lod_view.get("mode"),
        "path": target,
        "fileName": filename,
        "sizeBytes": size,
        "sha256": actual,
        "verified": True,
        "reused": reused,
        "bboxMm": detail.get("bboxMm"),
        "volumeMm3": detail.get("volumeMm3"),
        "datums": detail.get("datums"),
        "params": detail.get("params"),
        "libraryRef": library_ref,
        "note": "离线复制并校验 SHA-256；STEP 可交给 sw_forge_open / sw_forge_assembly 导入，"
                "STL 可直接喂 sw_forge_measure_mesh 或 mesh_import。未连接 SolidWorks。",
    }


@op
def library_part(args: dict) -> dict:
    """本地标准件实体库（99 规格/14 族）：op=list 检索、op=get 看规格与双 LOD 路径、op=import 校验 SHA-256 后复制 STEP/STL 到工作目录；离线不连 SolidWorks。"""
    if not isinstance(args, dict):
        _bad("参数必须是对象")
    sub = str(args.get("op") or args.get("action") or "").strip().lower()
    if sub not in ("list", "get", "import"):
        _bad('op 必填，可选 "list" | "get" | "import"（收到 %r）' % args.get("op"))
    catalog = _catalog()
    if sub == "list":
        return _list_specs(catalog, args)
    if sub == "get":
        return _get_spec(catalog, args)
    return _import_spec(catalog, args)