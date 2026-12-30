# -*- coding: utf-8 -*-
"""P4 导出扩展：单文件格式白名单、多配置 / 批量导出、轻量 Pack&Go。

设计约束：
  · 只接受已验证的 SolidWorks SaveAs 扩展名；OBJ/3MF/BREP/SVG
    没有原生 SaveAs 证据，明确 BAD_REQUEST，不靠“改扩展名”假成功。
  · 旧的 STL / STEP / PDF 单文件导出在没有新参数时仍走原来的 SaveAs 选项(1)，
    新格式与批量/Pack&Go 才使用 Silent|SaveCopy(3)，避免改变源文档路径。
  · 批量导出逐个输出记录成功/失败，单个失败不拖垮全部；覆盖仍走 sw_com.save_as
    的原子备份回滚，不采用先 os.remove 后保存的写法。
  · Pack&Go 原生优先（IModelDocExtension.GetPackAndGo + SavePackAndGo），原生
    不可用或漏包时退到 GetDependencies2 依赖暂存，并明确
    标记 backend=staged_dependencies / manualReviewRequired，绝不冒充原生。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import sw_com
from doc_helpers import _file_locked, _receipt

# SolidWorks 原生 SaveAs 支持的导出扩展名口径。
SUPPORTED_EXPORT_EXTENSIONS = (
    ".step", ".stp", ".igs", ".iges", ".x_t", ".x_b", ".sat", ".stl",
    ".pdf", ".dxf", ".dwg", ".eprt", ".easm", ".edrw",
    ".jpg", ".jpeg", ".png", ".tif", ".tiff",
    ".sldprt", ".sldasm", ".slddrw",
)

# 旧版 export 已验证过的三种格式；无新参数时保留原 SaveAs 行为（Options=1）。
LEGACY_SINGLE_EXTENSIONS = (".stl", ".step", ".pdf")

STL_QUALITY_PREF_ID = 78  # swUserPreferenceIntegerValue_e.swSTLQuality
STL_QUALITY_MAP = {"coarse": 1, "fine": 0}
SW_SAVE_SILENT = 1
SW_SAVE_COPY = 2
SW_EXPORT_PDF_DATA = 1
SW_EXPORT_ALL_SHEETS = 1
SW_EXPORT_CURRENT_SHEET = 2
SW_DOC_TYPES = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}
MODEL_DOC_EXTENSIONS = (".sldprt", ".sldasm")

PACK_AND_GO_MANIFEST = "pack-and-go-manifest.json"


def _fallback_unsupported_hint(ext: str) -> str:
    return (
        "BAD_REQUEST：不支持的导出格式 %s。SolidWorks 原生 SaveAs 支持：%s"
        "（按节点验证过的 SolidWorks 原生导出能力）；"
        "OBJ/3MF/BREP/SVG 没有原生 SaveAs 证据，未做假支持，请改用 STL/STEP 等格式。"
        % (ext or "(空)", " ".join(SUPPORTED_EXPORT_EXTENSIONS))
    )


def normalize_export_extension(value) -> str:
    """规范化并校验导出扩展名；不支持时抛 BAD_REQUEST。"""
    raw = str(value or "").strip().strip('"').lower()
    if not raw:
        raise sw_com.SwError("BAD_REQUEST：缺少导出格式（扩展名）")
    aliases = {
        "parasolid": ".x_t", "xt": ".x_t", "x_t": ".x_t",
        "xb": ".x_b", "x_b": ".x_b",
        "acis": ".sat", "sat": ".sat",
        "jpeg": ".jpeg", "tiff": ".tiff",
    }
    if raw in aliases:
        ext = aliases[raw]
    else:
        ext = raw if raw.startswith(".") else "." + raw
    if ext not in SUPPORTED_EXPORT_EXTENSIONS:
        raise sw_com.SwError(_fallback_unsupported_hint(ext))
    return ext


def format_name(ext: str) -> str:
    return str(ext or "").lower().lstrip(".")


def parse_stl_quality(args: dict) -> str | None:
    raw = args.get("quality")
    if raw is None:
        raw = args.get("stl_quality")
    if raw is None or raw == "":
        return None
    text = str(raw).strip().lower()
    if text not in STL_QUALITY_MAP:
        raise sw_com.SwError(
            "BAD_REQUEST：quality（或 stl_quality）只支持 coarse / fine，收到 %r" % raw)
    return text


def parse_pdf_sheets(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise sw_com.SwError("BAD_REQUEST：sheets 只支持 all / active（或 current）")
    text = str(value).strip().lower()
    if text == "all":
        return "all"
    if text in ("active", "current"):
        return "active"
    raise sw_com.SwError(
        "BAD_REQUEST：sheets 只支持 all / active（或 current），收到 %r" % value)


def validate_single_options(ext: str, quality: str | None, sheets: str | None) -> None:
    if quality is not None and ext != ".stl":
        raise sw_com.SwError("BAD_REQUEST：quality（STL 精度）只适用于 .stl 导出")
    if sheets is not None and ext != ".pdf":
        raise sw_com.SwError("BAD_REQUEST：sheets 只适用于 .pdf 导出")


def _as_bool(value, default: bool = False, label: str = "") -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise sw_com.SwError("BAD_REQUEST：%s 必须是布尔值（true/false）" % (label or "参数"))


def _want_hash(args: dict):
    value = args.get("hash")
    if value is None:
        return None
    return _as_bool(value, label="hash")


def detect_mode(args: dict) -> str:
    raw = str(args.get("mode") or "").strip().lower()
    if raw in ("", "single"):
        if (args.get("sources") is not None or args.get("formats") is not None
                or (args.get("output_dir") and not args.get("path"))):
            return "batch"
        return "single"
    if raw in ("batch", "bulk"):
        return "batch"
    if raw in ("pack_and_go", "packgo", "pack", "pack_and_go_dir"):
        return "pack_and_go"
    raise sw_com.SwError(
        "BAD_REQUEST：mode 只支持 single / batch / pack_and_go，收到 %r" % args.get("mode"))


def _file_signature(path: str):
    try:
        if not os.path.isfile(path):
            return None
        st = os.stat(path)
        return (int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return None


def _per_component_stl_snapshot(target: str) -> dict[str, tuple[int, int]]:
    """记录目标同目录下 SolidWorks 装配体分件 STL 的写前签名。

    实测 SW2025 对装配体 SaveAs(*.stl) 不会生成请求的单文件路径，而是按组件
    写出 `<stem> - <组件名>-<实例>.STL`（带世界位姿）。只跟踪同前缀文件，
    避免把目录里无关 STL 算成本轮产物。
    """
    parent = os.path.dirname(target) or "."
    stem = os.path.splitext(os.path.basename(target))[0]
    prefix = (stem + " - ").casefold()
    out: dict[str, tuple[int, int]] = {}
    try:
        names = os.listdir(parent)
    except OSError:
        return out
    for name in names:
        if not name.casefold().startswith(prefix):
            continue
        if os.path.splitext(name)[1].lower() != ".stl":
            continue
        path = os.path.abspath(os.path.join(parent, name))
        sig = _file_signature(path)
        if sig is not None:
            out[path] = sig
    return out


def _collect_per_component_stl_files(target: str, before: dict[str, tuple[int, int]],
                                     want_hash=None) -> list[dict[str, Any]]:
    after = _per_component_stl_snapshot(target)
    files = []
    for path in sorted(after):
        sig = after[path]
        if before.get(path) == sig:
            continue
        if int(sig[0]) <= 0:
            continue
        receipt = _receipt(path, want_hash)
        files.append({
            "path": path,
            "bytes": int(sig[0]),
            "size_bytes": int(sig[0]),
            "sha256": receipt.get("sha256"),
            "receipt": receipt,
            "produced_this_run": True,
        })
    return files


def _abs(path: str) -> str:
    return os.path.abspath(os.path.expanduser(str(path)))


def _ensure_target_ready(doc, target: str, *, overwrite: bool,
                         source_path: str = "") -> None:
    if source_path:
        try:
            if os.path.normcase(_abs(target)) == os.path.normcase(_abs(source_path)):
                raise sw_com.SwError(
                    "BAD_REQUEST：输出路径不能与源文件相同 %s（请换 output_dir 或文件名）" % target)
        except sw_com.SwError:
            raise
        except Exception:
            pass
    if os.path.isdir(target):
        raise sw_com.SwError("BAD_REQUEST：导出目标是一个目录，必须给文件路径 %s" % target)
    parent = os.path.dirname(target)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            raise sw_com.SwError("PATH_ERROR：目标目录建不出来 %s（%s）" % (parent, exc))
    if os.path.exists(target):
        if not overwrite:
            raise sw_com.SwError(
                "FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % target)
        mine = ""
        try:
            mine = _abs(sw_com.doc_path(doc) or "") if doc is not None else ""
        except Exception:
            mine = ""
        if (not mine or os.path.normcase(target) != os.path.normcase(mine)) and _file_locked(target):
            raise sw_com.SwError(
                "FILE_LOCKED：目标 %s 正被别的进程占用（常见是 SW/预览器打开过、句柄没释放）。"
                "换文件名，或先关掉占用它的程序" % target)


def build_pdf_export_data(sw, doc, sheets: str | None):
    """工程图 PDF 的 ExportData；未传 sheets 返回 None，保持旧默认行为。"""
    if sheets is None:
        return None
    if sw_com._doc_type(doc) != sw_com.SW_DOC_DRAWING:
        raise sw_com.SwError("BAD_REQUEST：sheets 仅适用于工程图 PDF")
    try:
        data = sw.GetExportFileData(SW_EXPORT_PDF_DATA)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EXPORT_FAILED：读取 PDF ExportData 失败（%s: %s）"
                             % (type(exc).__name__, exc))
    if data is None:
        raise sw_com.SwError("EXPORT_FAILED：SolidWorks 没有返回 PDF ExportData")
    code = SW_EXPORT_ALL_SHEETS if sheets == "all" else SW_EXPORT_CURRENT_SHEET
    try:
        res = data.SetSheets(code, None)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError("EXPORT_FAILED：设置 PDF 图纸范围失败（%s: %s）"
                             % (type(exc).__name__, exc))
    if res is False:
        raise sw_com.SwError("EXPORT_FAILED：设置 PDF 图纸范围被 SolidWorks 拒绝")
    return data


def _read_stl_quality(doc):
    try:
        return int(doc.GetUserPreferenceIntegerValue(STL_QUALITY_PREF_ID))
    except Exception:  # noqa: BLE001
        return None


def _write_stl_quality(doc, value: int) -> None:
    try:
        doc.SetUserPreferenceIntegerValue(STL_QUALITY_PREF_ID, int(value))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "EXPORT_FAILED：设置 STL 精度失败（%s: %s）" % (type(exc).__name__, exc))


def _restore_stl_quality(doc, old) -> None:
    if old is None:
        return
    try:
        doc.SetUserPreferenceIntegerValue(STL_QUALITY_PREF_ID, int(old))
    except Exception:  # noqa: BLE001
        pass


def _save_export_file(sw, doc, target: str, *, overwrite: bool,
                      source_path: str = "", quality: str | None = None,
                      sheets: str | None = None, options: int = SW_SAVE_SILENT,
                      want_hash=None) -> dict[str, Any]:
    """执行一次导出；失败抛 SwError，成功返回 save_as 结果 + receipt。"""
    ext = normalize_export_extension(os.path.splitext(target)[1])
    if quality is not None and ext != ".stl":
        quality = None
    if sheets is not None and ext != ".pdf":
        sheets = None
    _ensure_target_ready(doc, target, overwrite=overwrite, source_path=source_path)
    export_data = build_pdf_export_data(sw, doc, sheets) if ext == ".pdf" else None
    old_quality = None
    if ext == ".stl" and quality is not None:
        old_quality = _read_stl_quality(doc)
        _write_stl_quality(doc, STL_QUALITY_MAP[quality])
    pc_before = _per_component_stl_snapshot(target) if ext == ".stl" else {}
    try:
        result = sw_com.save_as(
            doc, target, backup=True, options=options, export_data=export_data)
    finally:
        _restore_stl_quality(doc, old_quality)
    pc_files = (_collect_per_component_stl_files(target, pc_before, want_hash)
                if ext == ".stl" else [])
    if pc_files and not os.path.isfile(target):
        total = sum(int(item.get("bytes") or 0) for item in pc_files)
        receipt = {
            "kind": "per_component",
            "fileCount": len(pc_files),
            "combinedBytes": total,
            "files": [
                {
                    "path": item["path"],
                    "bytes": item["bytes"],
                    "sha256": item.get("sha256"),
                    "receipt": item.get("receipt"),
                }
                for item in pc_files
            ],
        }
        out = dict(result)
        out.update({
            "ok": True,
            "path": target,
            "requestedPath": target,
            "pathGenerated": False,
            "perComponent": True,
            "outputMode": "perComponent",
            "bytes": total,
            "files": pc_files,
            "receipts": [item.get("receipt") for item in pc_files],
            "receipt": receipt,
        })
        if not result.get("ok"):
            # 2026-12-31（FloW 战报）：装配按组件导出 STL 时，SW 的 SaveAs 可能一边
            # 返回 ok=False（单文件目标本来就不该生成），一边已经把分件 STL 全部写出。
            # 顶层成功判定以「本轮实际新增的 per-component 文件」为准；SW 原始失败只作
            # 诊断留档，不再用同名 swResult.ok=False 把整个成功回包自相矛盾。
            out["rawSwResult"] = {
                "ok": False,
                "errors": result.get("errors"),
                "warnings": result.get("warnings"),
                "error": result.get("error") or "",
            }
            out["saveModeNote"] = (
                "SolidWorks 单文件目标返回失败，但本轮已生成 %d 个分件 STL；"
                "顶层 ok=true 以实际落盘文件为准，原始失败见 rawSwResult"
                % len(pc_files)
            )
        if result.get("warnings"):
            out["warnings"] = result.get("warnings")
        if quality is not None:
            out["stlQuality"] = quality
        if sheets is not None:
            out["sheets"] = sheets
        return out
    if not result.get("ok"):
        detail = result.get("error") or ""
        if os.path.exists(target) and not detail:
            detail = "；目标已存在且可能仍被 SW 占用（关闭过的文档句柄不会立刻释放），重启 SW 或换新文件名再存"
        raise sw_com.SwError(
            "EXPORT_FAILED：导出失败 %s（错误 %s / 警告 %s）%s"
            % (target, result.get("errors"), result.get("warnings"),
               ("；" + detail) if detail else ""))
    if not os.path.isfile(target):
        raise sw_com.SwError("EXPORT_FAILED：SolidWorks 返回成功但目标文件不存在 %s" % target)
    out = dict(result)
    try:
        out["bytes"] = int(os.path.getsize(target))
    except OSError:
        out["bytes"] = int(result.get("bytes") or 0)
    out["path"] = target
    out["receipt"] = _receipt(target, want_hash)
    if quality is not None:
        out["stlQuality"] = quality
    if sheets is not None:
        out["sheets"] = sheets
    return out


def export_single_doc(sw, doc, path: str, ext: str, *, overwrite: bool = False,
                      quality: str | None = None, sheets: str | None = None,
                      want_hash=None) -> dict[str, Any]:
    """单文件导出：旧格式无新参数保留原 SaveAs Options=1 行为。"""
    validate_single_options(ext, quality, sheets)
    legacy = ext in LEGACY_SINGLE_EXTENSIONS and quality is None and sheets is None
    options = SW_SAVE_SILENT if legacy else (SW_SAVE_SILENT | SW_SAVE_COPY)
    result = _save_export_file(
        sw, doc, path, overwrite=overwrite, quality=quality, sheets=sheets,
        options=options, want_hash=want_hash)
    out = {
        "ok": True,
        "path": path,
        "bytes": result["bytes"],
        "format": format_name(ext),
        "receipt": result["receipt"],
    }
    if result.get("perComponent"):
        out.update({
            "requestedPath": result.get("requestedPath", path),
            "pathGenerated": bool(result.get("pathGenerated", False)),
            "perComponent": True,
            "outputMode": "perComponent",
            "files": result.get("files") or [],
            "receipts": result.get("receipts") or [],
        })
        if result.get("rawSwResult"):
            out["rawSwResult"] = result["rawSwResult"]
        if result.get("saveModeNote"):
            out["saveModeNote"] = result["saveModeNote"]
        if result.get("warnings"):
            out["warnings"] = result["warnings"]
    if quality is not None:
        out["quality"] = quality
    if sheets is not None:
        out["sheets"] = sheets
    return out


# ---------------------------------------------------------------- 批量导出

def parse_configuration_request(value):
    if value is None or value == "" or value is False:
        return None
    if value is True:
        return "all"
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "all" or text == "*":
            return "all"
        names = [part.strip() for part in value.split(",") if part.strip()]
        if not names:
            raise sw_com.SwError("BAD_REQUEST：configurations 没有给出配置名")
        return list(dict.fromkeys(names))
    if isinstance(value, (list, tuple)):
        names = []
        for item in value:
            text = str(item or "").strip()
            if not text:
                continue
            if text.lower() == "all":
                return "all"
            if text not in names:
                names.append(text)
        if not names:
            raise sw_com.SwError("BAD_REQUEST：configurations 数组为空")
        return names
    raise sw_com.SwError(
        "BAD_REQUEST：configurations 只支持 true / \"all\" / 配置名数组，收到 %r" % value)


def _resolve_configs(doc, request):
    if request is None:
        return None
    available = list(sw_com.doc_configs(doc) or [])
    if not available:
        raise sw_com.SwError("BAD_REQUEST：该文档没有可枚举的配置（工程图不支持按模型配置导出）")
    if request == "all":
        return available
    missing = [name for name in request if name not in available]
    if missing:
        raise sw_com.SwError(
            "BAD_REQUEST：没有配置 %s（现有：%s）"
            % (", ".join(missing), ", ".join(available)))
    return list(request)


def _switch_config(doc, name: str) -> None:
    try:
        ok = bool(sw_com._value(doc, "ShowConfiguration2", name))
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "CONFIG_FAILED：切到配置 %s 失败（%s: %s）" % (name, type(exc).__name__, exc))
    if not ok:
        try:
            active = sw_com.doc_config(doc)
        except Exception:
            active = ""
        if str(active) != str(name):
            raise sw_com.SwError(
                "CONFIG_FAILED：切到配置 %s 失败（当前仍是 %s）" % (name, active or "未知"))


def sanitize_config_filename(name: str) -> str:
    text = str(name or "").strip()
    bad = '<>:"/\\|?*'
    cleaned = "".join("_" if (ch in bad or ord(ch) < 32) else ch for ch in text)
    cleaned = cleaned.strip(" .")
    if not cleaned:
        cleaned = "config"
    return cleaned[:120]


def _dedupe_extensions(values) -> list[str]:
    if isinstance(values, str):
        values = [part.strip() for part in values.split(",") if part.strip()]
    if not isinstance(values, (list, tuple)) or not values:
        raise sw_com.SwError("BAD_REQUEST：formats 必须是非空数组（如 [\"step\",\"igs\"]）")
    if len(values) > 20:
        raise sw_com.SwError("BAD_REQUEST：formats 一次最多 20 种")
    out = []
    for item in values:
        ext = normalize_export_extension(item)
        if ext not in out:
            out.append(ext)
    return out


def _parse_sources(values) -> list[str]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)) or not values:
        raise sw_com.SwError("BAD_REQUEST：批量导出需要 sources 数组（源文件路径）")
    if len(values) > 200:
        raise sw_com.SwError("BAD_REQUEST：sources 一次最多 200 个文件")
    out = []
    for item in values:
        text = str(item or "").strip()
        if not text:
            raise sw_com.SwError("BAD_REQUEST：sources 中存在空路径")
        out.append(_abs(text))
    return out


def _find_open_doc(sw, source: str):
    existing = None
    try:
        existing = sw.GetOpenDocumentByName(source)
    except Exception:  # noqa: BLE001
        existing = None
    if existing is not None:
        return existing
    # 有些 COM 绑定下 GetOpenDocumentByName 大小写/路径归一化不稳，遍历兜底，
    # 避免把用户本来已打开的文档误记成本轮新开并关掉。
    try:
        docs = sw_com.open_documents(sw) or []
    except Exception:  # noqa: BLE001
        docs = []
    want = os.path.normcase(_abs(source))
    for doc in docs:
        try:
            if os.path.normcase(_abs(sw_com.doc_path(doc) or "")) == want:
                return doc
        except Exception:  # noqa: BLE001
            continue
    return None


def _open_for_batch(sw, source: str):
    """返回 (doc, was_open, opened_error)。"""
    existing = _find_open_doc(sw, source) if os.path.isfile(source) else None
    if existing is not None:
        return existing, True, None
    if not os.path.isfile(source):
        return None, False, "FILE_NOT_FOUND：源文件不存在 %s" % source
    ext = os.path.splitext(source)[1].lower()
    doc_type = SW_DOC_TYPES.get(ext)
    if doc_type is None:
        return None, False, "BAD_REQUEST：批量导出只支持 .sldprt / .sldasm / .slddrw，收到 %s" % ext
    try:
        doc, errs, warns = sw_com.open_document_by_path(sw, source, doc_type, 1)
    except Exception as exc:  # noqa: BLE001
        return None, False, "OPEN_FAILED：打开 %s 异常（%s: %s）" % (source, type(exc).__name__, exc)
    if doc is None:
        return None, False, "OPEN_FAILED：SW 打不开 %s（错误码 %s，警告码 %s）" % (source, errs, warns)
    return doc, False, None


def _restore_active_doc(sw, orig_path: str, orig_title: str) -> None:
    if not orig_path and not orig_title:
        return
    try:
        active = sw.ActiveDoc
        if active is not None and (not orig_path or os.path.normcase(_abs(sw_com.doc_path(active) or "")) == os.path.normcase(orig_path)):
            return
    except Exception:
        pass
    try:
        sw_com.focus_doc(sw, orig_path or orig_title)
    except Exception:
        pass


def batch_export(args: dict, connect) -> dict[str, Any]:
    sources = _parse_sources(args.get("sources"))
    formats = _dedupe_extensions(args.get("formats") if args.get("formats") is not None else ["step"])
    output_dir_raw = args.get("output_dir")
    if output_dir_raw in (None, ""):
        raise sw_com.SwError("BAD_REQUEST：批量导出必须给 output_dir")
    output_dir = _abs(output_dir_raw)
    if os.path.isfile(output_dir):
        raise sw_com.SwError("BAD_REQUEST：output_dir 是一个文件，不是目录 %s" % output_dir)
    overwrite = _as_bool(args.get("overwrite"), False, "overwrite")
    close_documents = _as_bool(args.get("close_documents"), True, "close_documents")
    quality = parse_stl_quality(args)
    sheets = parse_pdf_sheets(args.get("sheets"))
    want_hash = _want_hash(args)
    config_request = parse_configuration_request(args.get("configurations"))
    try:
        os.makedirs(output_dir, exist_ok=True)
    except OSError as exc:
        raise sw_com.SwError("PATH_ERROR：output_dir 建不出来 %s（%s）" % (output_dir, exc))

    sw = connect(args)
    try:
        orig_active = sw.ActiveDoc
        orig_path = ""
        orig_title = ""
        if orig_active is not None:
            orig_title = sw_com.doc_title(orig_active) or ""
            active_raw = sw_com.doc_path(orig_active) or ""
            orig_path = _abs(active_raw) if active_raw else ""
    except Exception:
        orig_path, orig_title = "", ""

    claimed_outputs: set[str] = set()
    documents: list[dict[str, Any]] = []
    for source in sources:
        doc_entry: dict[str, Any] = {
            "source": source, "success": False, "was_open": False,
            "outputs": [], "error": None,
        }
        doc = None
        opened_here = False
        try:
            doc, was_open, err = _open_for_batch(sw, source)
            doc_entry["was_open"] = bool(was_open)
            if err:
                doc_entry["error"] = err
                continue
            opened_here = not was_open
            try:
                sw_com.focus_doc(sw, source)
            except Exception as exc:  # noqa: BLE001
                doc_entry["error"] = "ACTIVATE_FAILED：激活 %s 失败（%s）" % (source, exc)
                continue
            try:
                doc_type = sw_com._doc_type(doc)
            except Exception:
                doc_type = 0
            try:
                configs = _resolve_configs(doc, config_request)
            except sw_com.SwError as exc:
                doc_entry["error"] = str(exc)
                continue
            if configs is not None and doc_type == sw_com.SW_DOC_DRAWING:
                doc_entry["error"] = "BAD_REQUEST：工程图不支持按模型配置导出"
                continue

            try:
                orig_cfg = sw_com.doc_config(doc)
            except Exception:
                orig_cfg = ""
            cfg_values = configs if configs is not None else [None]
            stem = os.path.splitext(os.path.basename(source))[0]

            for cfg in cfg_values:
                if cfg is not None:
                    try:
                        _switch_config(doc, cfg)
                    except sw_com.SwError as exc:
                        doc_entry["outputs"].append({
                            "configuration": cfg, "success": False, "error": str(exc),
                        })
                        continue
                for ext in formats:
                    if cfg is not None:
                        target_name = "%s__%s%s" % (stem, sanitize_config_filename(cfg), ext)
                    else:
                        target_name = "%s%s" % (stem, ext)
                    target = os.path.join(output_dir, target_name)
                    out_entry: dict[str, Any] = {
                        "format": format_name(ext), "path": target, "success": False,
                    }
                    if cfg is not None:
                        out_entry["configuration"] = cfg
                    out_key = os.path.normcase(_abs(target))
                    if out_key in claimed_outputs:
                        out_entry["error"] = "DUPLICATE_OUTPUT：多个源/配置映射到同一输出 %s，已阻止覆盖" % target
                        doc_entry["outputs"].append(out_entry)
                        continue
                    claimed_outputs.add(out_key)
                    before = _file_signature(target)
                    try:
                        result = _save_export_file(
                            sw, doc, target, overwrite=overwrite, source_path=source,
                            quality=quality if ext == ".stl" else None,
                            sheets=sheets if ext == ".pdf" else None,
                            options=SW_SAVE_SILENT | SW_SAVE_COPY, want_hash=want_hash)
                        after = _file_signature(target)
                        produced = after is not None and after != before
                        if result.get("perComponent"):
                            files = result.get("files") or []
                            out_entry.update({
                                "api_success": True,
                                "exists": bool(files),
                                "bytes": result.get("bytes", 0),
                                "size_bytes": sum(int(f.get("bytes") or 0) for f in files),
                                "produced_this_run": bool(files),
                                "success": bool(files),
                                "perComponent": True,
                                "outputMode": "perComponent",
                                "pathGenerated": False,
                                "files": files,
                                "receipts": result.get("receipts") or [],
                                "receipt": result.get("receipt"),
                            })
                            if not files:
                                out_entry["error"] = "EXPORT_NOT_PRODUCED：SolidWorks 按组件导出，但未检测到本轮新分件 STL"
                        else:
                            out_entry.update({
                                "api_success": True,
                                "exists": after is not None,
                                "bytes": result.get("bytes", 0),
                                "size_bytes": after[0] if after else 0,
                                "produced_this_run": bool(produced),
                                "success": bool(produced),
                                "receipt": result.get("receipt"),
                            })
                            if not produced:
                                out_entry["error"] = "EXPORT_NOT_PRODUCED：SolidWorks 返回成功，但未检测到本轮新产物"
                    except sw_com.SwError as exc:
                        out_entry["error"] = str(exc)
                    except Exception as exc:  # noqa: BLE001
                        out_entry["error"] = "EXPORT_FAILED：%s: %s" % (type(exc).__name__, exc)
                    doc_entry["outputs"].append(out_entry)

            if configs is not None and orig_cfg:
                try:
                    if sw_com.doc_config(doc) != orig_cfg:
                        _switch_config(doc, orig_cfg)
                except Exception as exc:  # noqa: BLE001
                    doc_entry["configRestoreError"] = str(exc)
        finally:
            if doc is not None and opened_here and close_documents:
                try:
                    close_res = sw_com.close_document(sw, doc, discard=True)
                    doc_entry["closed"] = bool(close_res.get("closed"))
                    if not close_res.get("closed") and close_res.get("error"):
                        doc_entry["closeError"] = close_res.get("error")
                except Exception as exc:  # noqa: BLE001
                    doc_entry["closeError"] = "%s: %s" % (type(exc).__name__, exc)
            elif doc is not None and opened_here:
                doc_entry["left_open"] = True
            outs = doc_entry.get("outputs") or []
            doc_entry["success"] = bool(outs) and all(o.get("success") for o in outs) and not doc_entry.get("error")
            documents.append(doc_entry)

    _restore_active_doc(sw, orig_path, orig_title)
    total_outputs = sum(len(d.get("outputs") or []) for d in documents)
    succeeded = sum(1 for d in documents for o in (d.get("outputs") or []) if o.get("success"))
    return {
        "ok": bool(documents) and all(d.get("success") for d in documents),
        "mode": "batch",
        "output_dir": output_dir,
        "formats": [format_name(e) for e in formats],
        "configurations": config_request,
        "close_documents": close_documents,
        "documents": documents,
        "summary": {
            "documents": len(documents),
            "outputs": total_outputs,
            "succeeded": succeeded,
            "failed": total_outputs - succeeded,
        },
    }


# ---------------------------------------------------------------- Pack&Go

def _coerce_dispatch(value):
    if value is None:
        return None
    if hasattr(value, "SetSaveToName") or hasattr(value, "_oleobj_"):
        return value
    return sw_com.com_coerce_dispatch(value)


def _get_pack_and_go(extension):
    """取 IPackAndGo：pywin32 正常返回，必要时按 byref Dispatch 兜底。"""
    errors = []
    try:
        member = getattr(extension, "GetPackAndGo")
        package = member() if callable(member) else member
        if package is not None:
            return package
    except Exception as exc:  # noqa: BLE001
        errors.append("direct: %s" % exc)
    try:
        ole = getattr(extension, "_oleobj_", None)
        if ole is not None:
            dispid = ole.GetIDsOfNames("GetPackAndGo")
            output = sw_com.com_byref_dispatch()
            try:
                ole.Invoke(
                    dispid, 0,
                    sw_com.COM_DISPATCH_METHOD | sw_com.COM_DISPATCH_PROPERTYGET,
                    1, output)
                package = _coerce_dispatch(output.value)
                if package is not None:
                    return package
            except Exception as exc:  # noqa: BLE001
                errors.append("byref-out: %s" % exc)
            try:
                result = sw_com.com_invoke_types(ole, dispid)
                package = _coerce_dispatch(result)
                if package is not None:
                    return package
            except Exception as exc:  # noqa: BLE001
                errors.append("invoketypes: %s" % exc)
    except Exception as exc:  # noqa: BLE001
        errors.append("ole: %s" % exc)
    try:
        dyn = sw_com.com_dumb_dispatch(getattr(extension, "_oleobj_", extension), sw_com.PROGID)
        package = dyn.GetPackAndGo()
        if package is not None:
            return package
    except Exception as exc:  # noqa: BLE001
        errors.append("dumbdispatch: %s" % exc)
    raise RuntimeError("SolidWorks 未返回 IPackAndGo 对象（%s）" % ("; ".join(errors) or "未返回对象"))


def _status_codes(value) -> list[int]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [int(item) for item in value]
    try:
        return [int(item) for item in value]
    except (TypeError, ValueError):
        return [int(value)]


def _collect_new_outputs(target: str, existing_files: dict[str, Any], want_hash=None) -> list[dict[str, Any]]:
    outputs = []
    root = Path(target)
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        text = str(path.resolve())
        after = _file_signature(text)
        before = existing_files.get(text)
        if after is not None and after != before:
            receipt = _receipt(text, want_hash)
            outputs.append({
                "path": text,
                "bytes": after[0],
                "size_bytes": after[0],
                "sha256": receipt.get("sha256"),
                "receipt": receipt,
                "produced_this_run": True,
            })
    return outputs


def _native_pack_and_go(sw, doc, target: str, opts: dict) -> dict[str, Any]:
    try:
        extension = doc.Extension
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("取 IModelDocExtension 失败（%s）" % exc)
    package = _get_pack_and_go(extension)
    for attr, key in (
        ("IncludeDrawings", "include_drawings"),
        ("IncludeSimulationResults", "include_simulation_results"),
        ("IncludeToolboxComponents", "include_toolbox_components"),
        ("IncludeSuppressed", "include_suppressed"),
        ("FlattenToSingleFolder", "flatten"),
    ):
        try:
            setattr(package, attr, bool(opts.get(key)))
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("设置 IPackAndGo.%s 失败（%s）" % (attr, exc))
    document_count = 0
    try:
        document_count = int(package.GetDocumentNamesCount())
    except Exception:  # noqa: BLE001
        pass
    try:
        accepted = package.SetSaveToName(True, target + os.sep)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("IPackAndGo.SetSaveToName 异常（%s）" % exc)
    if accepted is False:
        raise RuntimeError("IPackAndGo.SetSaveToName 拒绝目标目录")
    try:
        raw = extension.SavePackAndGo(package)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("SavePackAndGo 异常（%s）" % exc)
    return {
        "backend": "native",
        "document_count": document_count,
        "status_codes": _status_codes(raw),
    }


def _dependency_paths(doc, source_path: str) -> list[str]:
    raw = []
    try:
        raw = sw_com._value(doc, "GetDependencies2", False, True, False) or []
    except Exception:  # noqa: BLE001
        raw = []
    if isinstance(raw, str):
        raw = [raw]
    source_key = os.path.normcase(_abs(source_path))
    found = []
    seen = set()
    for item in list(raw):
        text = str(item or "").strip().strip('"')
        if not text:
            continue
        low = text.lower()
        if not (low.endswith(".sldprt") or low.endswith(".sldasm") or low.endswith(".slddrw")):
            continue
        if not (os.path.isabs(text) or ("\\" in text or "/" in text)):
            continue
        path = _abs(text)
        key = os.path.normcase(path)
        if key == source_key or key in seen:
            continue
        seen.add(key)
        found.append(path)
    return found


def _associated_drawings(source_path: str, dependencies: list[str]) -> list[str]:
    found = []
    seen = set()
    for raw_path in [source_path] + list(dependencies):
        try:
            model_path = Path(_abs(raw_path))
        except Exception:
            continue
        if model_path.suffix.lower() not in MODEL_DOC_EXTENSIONS or not model_path.parent.is_dir():
            continue
        try:
            matches = [
                cand for cand in model_path.parent.iterdir()
                if cand.is_file() and cand.stem.casefold() == model_path.stem.casefold()
                and cand.suffix.casefold() == ".slddrw"
            ]
        except OSError:
            matches = []
        for cand in matches:
            key = str(cand.resolve()).casefold()
            if key not in seen:
                seen.add(key)
                found.append(str(cand.resolve()))
    return found


def _is_toolbox_path(path: str) -> bool:
    normalised = str(path or "").replace("/", "\\").casefold()
    return ("\\toolbox\\" in normalised or "\\solidworks data\\" in normalised
            or "\\browser\\" in normalised)


def _component_states(doc) -> dict[str, list[dict[str, bool]]]:
    states: dict[str, list[dict[str, bool]]] = {}
    try:
        comps = sw_com._value(doc, "GetComponents", False) or []
    except Exception:  # noqa: BLE001
        comps = []
    for comp in list(comps):
        try:
            path = str(sw_com._value(comp, "GetPathName") or "").strip()
        except Exception:  # noqa: BLE001
            path = ""
        if not path:
            continue
        try:
            suppressed = bool(sw_com._value(comp, "IsSuppressed"))
        except Exception:
            try:
                suppressed = int(sw_com._value(comp, "GetSuppression")) == 0
            except Exception:
                suppressed = False
        key = os.path.normcase(_abs(path))
        states.setdefault(key, []).append({
            "suppressed": suppressed,
            "toolbox": _is_toolbox_path(path),
        })
    return states


def _required_dependencies(doc, source_path: str, opts: dict) -> list[str]:
    deps = _dependency_paths(doc, source_path)
    states = _component_states(doc)
    out = []
    seen = {os.path.normcase(_abs(source_path))}
    for path in deps:
        key = os.path.normcase(_abs(path))
        recs = states.get(key) or []
        if recs:
            if not opts.get("include_suppressed") and all(r["suppressed"] for r in recs):
                continue
            if not opts.get("include_toolbox_components") and all(r["toolbox"] for r in recs):
                continue
        elif not opts.get("include_toolbox_components") and _is_toolbox_path(path):
            continue
        if key not in seen:
            seen.add(key)
            out.append(path)
    if opts.get("include_drawings"):
        for path in _associated_drawings(source_path, deps):
            key = os.path.normcase(_abs(path))
            if key not in seen:
                seen.add(key)
                out.append(path)
    return out


def _staged_destination(source: Path, all_sources: list[Path], target: Path, flatten: bool) -> Path:
    if flatten:
        rel = Path(source.name)
    else:
        try:
            common = Path(os.path.commonpath([str(p.parent) for p in all_sources]))
            rel = source.resolve().relative_to(common.resolve())
        except (OSError, ValueError):
            rel = (Path("external")
                   / hashlib.sha256(str(source.resolve()).encode("utf-8")).hexdigest()[:12]
                   / source.name)
    dest = (target / rel).resolve()
    try:
        dest.relative_to(target.resolve())
    except ValueError as exc:
        raise RuntimeError("Pack and Go 暂存路径越界: %s" % dest) from exc
    return dest


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _stage_dependencies(doc, source_path: str, target: str, existing_files: dict[str, Any],
                        opts: dict, want_hash=None) -> dict[str, Any]:
    deps = _required_dependencies(doc, source_path, opts)
    raw_paths = [_abs(source_path)] + deps
    sources: list[Path] = []
    seen = set()
    for raw in raw_paths:
        p = Path(_abs(raw))
        key = str(p.resolve()).casefold()
        if key in seen:
            continue
        seen.add(key)
        if not p.is_file():
            raise RuntimeError("Pack and Go 依赖文件不存在: %s" % p)
        sources.append(p)
    target_root = Path(target).resolve()
    destinations: dict[str, tuple[Path, Path]] = {}
    for p in sources:
        dest = _staged_destination(p, sources, target_root, bool(opts.get("flatten")))
        key = str(dest).casefold()
        prev = destinations.get(key)
        if prev is not None and prev[0].resolve() != p.resolve():
            raise RuntimeError("Pack and Go 暂存文件重名冲突: %s" % dest.name)
        destinations[key] = (dest, p)
        if dest.resolve() == p.resolve():
            raise RuntimeError("Pack and Go 暂存目标不能覆盖源文件: %s" % p)

    files_meta = []
    copied_paths = []
    for key, (dest, src) in destinations.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(dest))
        sig = _file_signature(str(dest))
        if sig is None or sig[0] <= 0:
            raise RuntimeError("Pack and Go 暂存文件为空: %s" % dest)
        receipt = _receipt(str(dest), want_hash)
        copied_paths.append(str(dest))
        files_meta.append({
            "source": str(src),
            "path": str(dest),
            "bytes": sig[0],
            "size_bytes": sig[0],
            "sha256": receipt.get("sha256"),
            "receipt": receipt,
        })

    manifest_path = str(target_root / PACK_AND_GO_MANIFEST)
    if os.path.exists(manifest_path) and not opts.get("overwrite"):
        raise FileExistsError("Pack and Go 暂存清单已存在: %s" % manifest_path)
    manifest = {
        "schemaVersion": "1.0",
        "backend": "staged_dependencies",
        "nativeFormat": "SolidWorks",
        "source": _abs(source_path),
        "dependencies": deps,
        "files": files_meta,
        "options": {
            "include_drawings": bool(opts.get("include_drawings")),
            "include_simulation_results": bool(opts.get("include_simulation_results")),
            "include_toolbox_components": bool(opts.get("include_toolbox_components")),
            "include_suppressed": bool(opts.get("include_suppressed")),
            "flatten": bool(opts.get("flatten")),
        },
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "limitations": [
            "这是基于 SolidWorks GetDependencies2 的本地暂存包，不是原生 IPackAndGo 清单",
            "外部引用、Toolbox、配置和工程图仍需人工在 SolidWorks 中复核",
            "依赖暂存不收集仿真结果（include_simulation_results 仅原生 Pack and Go 生效）",
        ],
    }
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    manifest_receipt = _receipt(manifest_path, want_hash)
    outputs = []
    for item in files_meta:
        after = _file_signature(item["path"])
        before = existing_files.get(os.path.normcase(item["path"])) or existing_files.get(item["path"])
        outputs.append({
            "path": item["path"],
            "bytes": item["bytes"],
            "size_bytes": item["bytes"],
            "sha256": item["sha256"],
            "receipt": item["receipt"],
            "produced_this_run": bool(after is not None and after != before),
        })
    m_sig = _file_signature(manifest_path)
    m_before = existing_files.get(os.path.normcase(manifest_path)) or existing_files.get(manifest_path)
    outputs.append({
        "path": manifest_path,
        "bytes": m_sig[0] if m_sig else 0,
        "size_bytes": m_sig[0] if m_sig else 0,
        "sha256": manifest_receipt.get("sha256"),
        "receipt": manifest_receipt,
        "produced_this_run": bool(m_sig is not None and m_sig != m_before),
        "kind": "manifest",
    })
    return {
        "backend": "staged_dependencies",
        "dependencies": deps,
        "outputs": outputs,
        "manifest": manifest_path,
        "copied_count": len(copied_paths),
    }


def pack_and_go(sw, doc, output_dir: str, *, overwrite: bool = False,
                include_drawings: bool = True, include_simulation_results: bool = False,
                include_toolbox_components: bool = True, include_suppressed: bool = False,
                flatten: bool = False, fallback_policy: str = "stage_dependencies",
                want_hash=None) -> dict[str, Any]:
    if fallback_policy not in ("stage_dependencies", "blocked"):
        raise sw_com.SwError(
            "BAD_REQUEST：fallback_policy 只支持 stage_dependencies / blocked，收到 %r" % fallback_policy)
    raw_source = sw_com.doc_path(doc) or ""
    source_path = _abs(raw_source) if raw_source else ""
    if not source_path or not os.path.isfile(source_path):
        raise sw_com.SwError(
            "MODEL_NOT_SAVED：当前文档必须先保存到磁盘，才能执行 Pack and Go")
    target = _abs(output_dir)
    if os.path.isfile(target):
        raise sw_com.SwError("BAD_REQUEST：output_dir 是一个文件，不是目录 %s" % target)
    non_empty = False
    if os.path.isdir(target):
        try:
            with os.scandir(target) as it:
                non_empty = next(it, None) is not None
        except OSError as exc:
            raise sw_com.SwError("PATH_ERROR：读不了目标目录 %s（%s）" % (target, exc))
    if non_empty and not overwrite:
        raise sw_com.SwError(
            "FILE_EXISTS：Pack and Go 目标目录非空 %s（要覆盖请传 overwrite=true）" % target)
    try:
        os.makedirs(target, exist_ok=True)
    except OSError as exc:
        raise sw_com.SwError("PATH_ERROR：output_dir 建不出来 %s（%s）" % (target, exc))
    existing_files: dict[str, Any] = {}
    for p in Path(target).rglob("*"):
        if p.is_file():
            txt = str(p.resolve())
            existing_files[txt] = _file_signature(txt)
            existing_files[os.path.normcase(txt)] = existing_files[txt]
    opts = {
        "include_drawings": bool(include_drawings),
        "include_simulation_results": bool(include_simulation_results),
        "include_toolbox_components": bool(include_toolbox_components),
        "include_suppressed": bool(include_suppressed),
        "flatten": bool(flatten),
        "overwrite": bool(overwrite),
    }
    native_error = None
    try:
        native = _native_pack_and_go(sw, doc, target, opts)
        outputs = _collect_new_outputs(target, existing_files, want_hash=want_hash)
        codes = native.get("status_codes") or []
        if codes and all(code == 0 for code in codes) and outputs:
            return {
                "ok": True,
                "mode": "pack_and_go",
                "backend": "native",
                "output_dir": target,
                "outputs": outputs,
                "producedCount": len(outputs),
                "document_count": native.get("document_count", 0),
                "status_codes": codes,
                "manualReviewRequired": True,
                "limitations": ["Pack and Go 产物仍需人工抽查外部引用、Toolbox 和工程图"],
            }
        if not codes:
            native_error = "SavePackAndGo 未返回状态码"
        elif not all(code == 0 for code in codes):
            native_error = "SavePackAndGo 状态码非零: %s" % codes
        else:
            native_error = "SavePackAndGo 返回成功但未检测到新产物"
    except Exception as exc:  # noqa: BLE001
        native_error = "%s: %s" % (type(exc).__name__, exc)

    if fallback_policy == "blocked":
        raise sw_com.SwError(
            "PACK_AND_GO_FAILED：原生 Pack and Go 失败（%s）；fallback_policy=blocked 不降级"
            % native_error)
    try:
        staged = _stage_dependencies(doc, source_path, target, existing_files, opts, want_hash=want_hash)
    except Exception as exc:  # noqa: BLE001
        raise sw_com.SwError(
            "PACK_AND_GO_FAILED：原生 Pack and Go 失败（%s），依赖暂存也失败（%s）"
            % (native_error, exc))
    return {
        "ok": True,
        "mode": "pack_and_go",
        "backend": "staged_dependencies",
        "output_dir": target,
        "outputs": staged["outputs"],
        "producedCount": len(staged["outputs"]),
        "copiedCount": staged.get("copied_count", 0),
        "dependencies": staged.get("dependencies", []),
        "manifest": staged.get("manifest"),
        "fallbackReason": native_error,
        "manualReviewRequired": True,
        "warnings": [
            "原生 Pack and Go 不可用或不完整，已改用 GetDependencies2 生成依赖暂存包；"
            "这不是原生 Pack and Go，需人工复核外部引用/Toolbox/工程图"
        ],
        "limitations": [
            "暂存包只复制 SolidWorks 报告的源文件与依赖，不修改 CAD 文件内容",
            "仍需在 SolidWorks 中人工复核外部引用、Toolbox、配置和工程图",
            "依赖暂存不收集仿真结果（include_simulation_results 仅原生 Pack and Go 生效）",
        ],
    }


def pack_and_go_op(args: dict, connect, target_doc) -> dict[str, Any]:
    output_dir_raw = args.get("output_dir")
    if output_dir_raw in (None, ""):
        raise sw_com.SwError("BAD_REQUEST：pack_and_go 必须给 output_dir")
    output_dir = _abs(output_dir_raw)
    overwrite = _as_bool(args.get("overwrite"), False, "overwrite")
    include_drawings = _as_bool(args.get("include_drawings"), True, "include_drawings")
    include_simulation_results = _as_bool(
        args.get("include_simulation_results"), False, "include_simulation_results")
    include_toolbox_components = _as_bool(
        args.get("include_toolbox_components"), True, "include_toolbox_components")
    include_suppressed = _as_bool(args.get("include_suppressed"), False, "include_suppressed")
    flatten = _as_bool(args.get("flatten"), False, "flatten")
    policy_raw = args.get("fallback_policy")
    fallback_policy = str(policy_raw or "stage_dependencies").strip().lower()
    if fallback_policy not in ("stage_dependencies", "blocked"):
        raise sw_com.SwError(
            "BAD_REQUEST：fallback_policy 只支持 stage_dependencies / blocked，收到 %r" % policy_raw)
    want_hash = _want_hash(args)
    sw = connect(args)
    doc = target_doc(sw, args)
    return pack_and_go(
        sw, doc, output_dir, overwrite=overwrite,
        include_drawings=include_drawings,
        include_simulation_results=include_simulation_results,
        include_toolbox_components=include_toolbox_components,
        include_suppressed=include_suppressed,
        flatten=flatten, fallback_policy=fallback_policy, want_hash=want_hash)