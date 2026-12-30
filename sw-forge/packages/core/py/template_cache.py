# -*- coding: utf-8 -*-
"""T63 原生模板缓存内核（纯离线，零 COM）。

对应优化项 T63：把“稳定重复的零件族”从每次逐特征 COM 重建，
改为按参数指纹复用原生模板文件。本模块先落可复用的缓存内核：

  - 参数指纹：单位归一（长度 mm / 角度 deg）、默认值补齐、键排序、
    数字规范化 + schemaVersion/family/生成器版本/SW 版本/语言 一起哈希；
  - 槽位布局：<root>/<family>/<key>/manifest.json + 模板文件；
  - 写入：临时目录写完、逐文件 SHA-256 校验后再原子换入；失败清理临时目录；
  - 命中：manifest/版本/文件 size/sha256 逐项只读核验，任一异常返回 miss
    且带明确 fallbackReason；校验通过才更新槽位访问时间（供 LRU）；
  - 容量：maxBytes + maxEntries 上限，按最近访问时间淘汰；
  - 装配模板：校验依赖集合完全一致，复制到新输出目录后核对文件哈希；
  - 结果字段：cacheHit/key/fallbackReason 的统一结构，方便 op 层透传。

边界：参考仓库 solidworks-reducer-plugin 无 LICENSE，本模块独立实现，
不复制其代码、模板资产或词典；真实 COM 生成/重指链路由后续窄族 op 接入。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import shutil
import time
import uuid

SCHEMA = "sw-forge.native-template-cache.v1"
KEY_SCHEMA_VERSION = "t63.v1"
DEFAULT_MAX_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_ENTRIES = 200

_FAMILY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

_LENGTH_TO_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "inch": 25.4, "ft": 304.8}
_ANGLE_TO_DEG = {"deg": 1.0, "degree": 1.0, "degrees": 1.0,
                 "rad": 180.0 / math.pi, "radian": 180.0 / math.pi,
                 "radians": 180.0 / math.pi}


class TemplateCacheError(ValueError):
    """缓存参数/路径非法。"""

    def __init__(self, code, message):
        super().__init__("%s：%s" % (code, message))
        self.code = code


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm_number(value):
    """数字规范化：-0.0→0，整数值浮点→int，其他保留 9 位小数。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TemplateCacheError("BAD_PARAM", "参数包含 NaN/Inf：%r" % (value,))
        if value == 0:
            return 0
        if value.is_integer():
            return int(value)
        rounded = round(value, 9)
        if rounded == 0:
            return 0
        if rounded.is_integer():
            return int(rounded)
        return rounded
    return value


def _canonical(value):
    if isinstance(value, dict):
        return {str(k): _canonical(value[k]) for k in sorted(value, key=lambda x: str(x))}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    return _norm_number(value)


def _deep_merge_defaults(defaults, params):
    if not isinstance(defaults, dict):
        return params
    if not isinstance(params, dict):
        return copy.deepcopy(params)
    out = copy.deepcopy(params)
    for key, default in defaults.items():
        if key not in out:
            out[key] = copy.deepcopy(default)
        elif isinstance(default, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge_defaults(default, out[key])
    return out


def _convert_unit_value(value, kind):
    """把 {value, unit} 或普通数值折算为 mm / deg。普通数值按已是标准单位处理。"""
    table = _LENGTH_TO_MM if kind == "length" else _ANGLE_TO_DEG
    if isinstance(value, dict) and "value" in value:
        raw = value.get("value")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise TemplateCacheError("BAD_PARAM", "单位参数 value 必须是数字：%r" % (value,))
        unit = str(value.get("unit") or "").strip().lower()
        if unit not in table:
            raise TemplateCacheError("BAD_UNIT", "不支持的单位 %r（%s 只接受 %s）"
                                     % (unit, kind, "/".join(sorted(table))))
        return float(raw) * table[unit]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TemplateCacheError("BAD_PARAM", "单位字段必须是数字或 {value,unit}：%r" % (value,))
    return float(value)


def normalize_params(params, defaults=None, unit_fields=None):
    """参数规范化：默认值补齐、单位归一、键排序、数字规范化。

    unit_fields: {"diameter": "length", "angle": "angle"}；字段值可为数字
    （按 mm/deg 视作标准单位）或 {"value": 25.4, "unit": "in"}。
    """
    if not isinstance(params, dict):
        raise TemplateCacheError("BAD_PARAM", "params 必须是对象")
    merged = _deep_merge_defaults(defaults or {}, params)
    if unit_fields:
        if not isinstance(unit_fields, dict):
            raise TemplateCacheError("BAD_PARAM", "unit_fields 必须是对象")
        def walk(obj, prefix=""):
            if not isinstance(obj, dict):
                return obj
            out = {}
            for key, value in obj.items():
                full = "%s.%s" % (prefix, key) if prefix else str(key)
                kind = unit_fields.get(full)
                if kind is None and prefix == "":
                    kind = unit_fields.get(key)
                if kind in ("length", "angle"):
                    out[key] = _norm_number(_convert_unit_value(value, kind))
                elif isinstance(value, dict) and "value" in value and "unit" in value:
                    # 未声明字段也接受显式单位对象，按 unit 后缀判断
                    unit = str(value.get("unit") or "").strip().lower()
                    if unit in _LENGTH_TO_MM:
                        out[key] = _norm_number(_convert_unit_value(value, "length"))
                    elif unit in _ANGLE_TO_DEG:
                        out[key] = _norm_number(_convert_unit_value(value, "angle"))
                    else:
                        out[key] = walk(value, full) if isinstance(value, dict) else value
                elif isinstance(value, dict):
                    out[key] = walk(value, full)
                else:
                    out[key] = value
            return out
        merged = walk(merged)
    return _canonical(merged)


def canonical_json(value):
    return json.dumps(_canonical(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def params_hash(params, defaults=None, unit_fields=None):
    norm = normalize_params(params, defaults=defaults, unit_fields=unit_fields)
    return _sha256_bytes(canonical_json(norm).encode("utf-8"))


def _validate_family(family):
    text = str(family or "").strip()
    if not _FAMILY_RE.match(text):
        raise TemplateCacheError("BAD_FAMILY", "family 只允许字母数字和 _.-，长度 1–64：%r" % (family,))
    return text


def _validate_name(name):
    text = str(name or "").strip()
    if not _SAFE_NAME_RE.match(text) or text in (".", ".."):
        raise TemplateCacheError("BAD_FILE_NAME", "模板文件名不合法：%r" % (name,))
    return text


def cache_key(family, params, generator_version, sw_version, language="zh",
              schema_version=KEY_SCHEMA_VERSION, defaults=None, unit_fields=None,
              extra=None):
    """缓存键：schemaVersion + family + 参数指纹 + 生成器/SW 版本 + 语言。"""
    family = _validate_family(family)
    gv = str(generator_version or "").strip()
    sw = str(sw_version or "").strip()
    if not gv or not sw:
        raise TemplateCacheError("BAD_VERSION", "generator_version 和 sw_version 不能为空")
    norm = normalize_params(params, defaults=defaults, unit_fields=unit_fields)
    payload = {
        "schemaVersion": str(schema_version or KEY_SCHEMA_VERSION),
        "family": family,
        "params": norm,
        "paramsHash": _sha256_bytes(canonical_json(norm).encode("utf-8")),
        "generatorVersion": gv,
        "swVersion": sw,
        "language": str(language or "zh").strip().lower() or "zh",
    }
    if extra is not None:
        payload["extra"] = _canonical(extra)
    key = _sha256_bytes(canonical_json(payload).encode("utf-8"))
    return key, payload


def make_manifest(key, family, files, generator_version, sw_version, language="zh",
                  schema_version=KEY_SCHEMA_VERSION, metrics=None, dependencies=None,
                  createdAt=None, params=None):
    """构造 manifest；files 为 [{name, sha256, size}]。"""
    norm_files = []
    seen = set()
    for item in files or []:
        name = _validate_name(item.get("name"))
        if name in seen:
            raise TemplateCacheError("DUPLICATE_FILE", "manifest 文件名重复：%s" % name)
        seen.add(name)
        norm_files.append({
            "name": name,
            "sha256": str(item.get("sha256") or ""),
            "size": int(item.get("size") or 0),
        })
    if not norm_files:
        raise TemplateCacheError("EMPTY_TEMPLATE", "模板至少需要一个文件")
    return {
        "schema": SCHEMA,
        "key": str(key),
        "family": _validate_family(family),
        "schemaVersion": str(schema_version or KEY_SCHEMA_VERSION),
        "generatorVersion": str(generator_version),
        "swVersion": str(sw_version),
        "language": str(language or "zh").strip().lower() or "zh",
        "createdAt": float(createdAt if createdAt is not None else time.time()),
        "files": norm_files,
        "totalBytes": sum(f["size"] for f in norm_files),
        "dependencies": sorted({_validate_name(x) for x in (dependencies or [])}),
        "metrics": _canonical(metrics or {}),
        "paramsHash": params_hash(params or {}) if params is not None else None,
    }


def verify_manifest(manifest, directory):
    """只读核验 manifest 与目录内文件；返回 {ok, reason, details}。"""
    if not isinstance(manifest, dict):
        return {"ok": False, "reason": "manifest_corrupt", "details": {"error": "not object"}}
    if manifest.get("schema") != SCHEMA:
        return {"ok": False, "reason": "manifest_schema_mismatch",
                "details": {"schema": manifest.get("schema")}}
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        return {"ok": False, "reason": "manifest_corrupt", "details": {"error": "files missing"}}
    missing, size_bad, hash_bad = [], [], []
    for item in files:
        if not isinstance(item, dict):
            return {"ok": False, "reason": "manifest_corrupt", "details": {"error": "file row invalid"}}
        try:
            name = _validate_name(item.get("name"))
        except TemplateCacheError:
            return {"ok": False, "reason": "manifest_corrupt", "details": {"error": "unsafe name"}}
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            missing.append(name)
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            missing.append(name)
            continue
        if size != int(item.get("size") or 0):
            size_bad.append({"name": name, "expected": item.get("size"), "actual": size})
        try:
            sha = _sha256_file(path)
        except OSError as exc:
            missing.append(name)
            continue
        if sha != str(item.get("sha256") or ""):
            hash_bad.append({"name": name, "expected": item.get("sha256"), "actual": sha})
    if missing:
        return {"ok": False, "reason": "file_missing", "details": {"missing": missing}}
    if size_bad:
        return {"ok": False, "reason": "file_size_mismatch", "details": {"files": size_bad}}
    if hash_bad:
        return {"ok": False, "reason": "file_hash_mismatch", "details": {"files": hash_bad}}
    total = sum(int(f.get("size") or 0) for f in files)
    if int(manifest.get("totalBytes") or 0) != total:
        return {"ok": False, "reason": "manifest_corrupt",
                "details": {"error": "totalBytes mismatch", "recorded": manifest.get("totalBytes"),
                            "actual": total}}
    return {"ok": True, "reason": "ok", "details": {"files": len(files), "totalBytes": total}}


def verify_dependencies(manifest, actual_dependencies):
    """总装模板依赖集合必须与清单完全一致（缺失/多余都判失败）。"""
    expected = set((manifest or {}).get("dependencies") or [])
    actual = set(str(x) for x in (actual_dependencies or []))
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    return {"ok": not missing and not extra, "missing": missing, "extra": extra,
            "expected": sorted(expected), "actual": sorted(actual)}


def cache_result(cache_hit, key=None, fallback_reason=None, **extra):
    """统一回包字段：cacheHit / cacheKey / fallbackReason。"""
    out = {"cacheHit": bool(cache_hit), "cacheKey": key}
    if not cache_hit:
        out["fallbackReason"] = fallback_reason or "miss"
    elif fallback_reason:
        out["fallbackReason"] = fallback_reason
    out.update(extra)
    return out


class TemplateCache:
    """文件系统模板缓存；root 默认由调用方传入（离线测试用临时目录）。"""

    def __init__(self, root, max_bytes=DEFAULT_MAX_BYTES, max_entries=DEFAULT_MAX_ENTRIES,
                 clock=None, lock_timeout=2.0):
        self.root = os.path.abspath(str(root))
        self.max_bytes = int(max_bytes)
        self.max_entries = int(max_entries)
        self.clock = clock or time.time
        self.lock_timeout = float(lock_timeout)
        os.makedirs(self.root, exist_ok=True)

    # ---------- 路径与锁
    def slot_dir(self, family, key):
        return os.path.join(self.root, _validate_family(family), str(key))

    def _tmp_root(self, family):
        return os.path.join(self.root, ".tmp", _validate_family(family))

    def _lock_path(self, family, key):
        return os.path.join(self.root, ".locks", "%s__%s.lock" % (_validate_family(family), key))

    def _acquire_lock(self, family, key):
        path = self._lock_path(family, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        deadline = time.time() + self.lock_timeout
        while True:
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.close(fd)
                return path
            except FileExistsError:
                if time.time() >= deadline:
                    raise TemplateCacheError("SLOT_BUSY", "缓存槽正被其他写入占用：%s" % path)
                time.sleep(0.02)

    @staticmethod
    def _release_lock(path):
        try:
            os.remove(path)
        except OSError:
            pass

    # ---------- 查询
    def lookup(self, family, params, generator_version, sw_version, language="zh",
               schema_version=KEY_SCHEMA_VERSION, defaults=None, unit_fields=None,
               extra=None):
        family = _validate_family(family)
        key, payload = cache_key(
            family, params, generator_version, sw_version, language=language,
            schema_version=schema_version, defaults=defaults, unit_fields=unit_fields,
            extra=extra)
        slot = self.slot_dir(family, key)
        if not os.path.isdir(slot):
            return cache_result(False, key, "slot_missing", slot=slot, family=family)
        manifest_path = os.path.join(slot, "manifest.json")
        try:
            with open(manifest_path, "r", encoding="utf-8") as fh:
                manifest = json.load(fh)
        except FileNotFoundError:
            return cache_result(False, key, "manifest_missing", slot=slot, family=family)
        except Exception as exc:  # noqa: BLE001
            return cache_result(False, key, "manifest_corrupt", slot=slot, family=family,
                                detail=str(exc))
        if not isinstance(manifest, dict):
            return cache_result(False, key, "manifest_corrupt", slot=slot, family=family)
        if manifest.get("key") != key or manifest.get("family") != family:
            return cache_result(False, key, "manifest_key_mismatch", slot=slot, family=family)
        if manifest.get("schemaVersion") != payload["schemaVersion"]:
            return cache_result(False, key, "schema_version_mismatch", slot=slot, family=family)
        if manifest.get("generatorVersion") != payload["generatorVersion"]:
            return cache_result(False, key, "generator_version_mismatch", slot=slot, family=family)
        if manifest.get("swVersion") != payload["swVersion"]:
            return cache_result(False, key, "sw_version_mismatch", slot=slot, family=family)
        if manifest.get("language") != payload["language"]:
            return cache_result(False, key, "language_mismatch", slot=slot, family=family)
        check = verify_manifest(manifest, slot)
        if not check["ok"]:
            return cache_result(False, key, check["reason"], slot=slot, family=family,
                                detail=check.get("details"))
        try:
            now = float(self.clock())
            os.utime(slot, (now, now))
        except OSError:
            pass
        return cache_result(True, key, None, slot=slot, family=family,
                            manifest=manifest, metrics=manifest.get("metrics") or {})

    def verify_slot(self, family, key):
        """只读核验已有槽位（不看 params）；用于诊断/测试。"""
        slot = self.slot_dir(family, key)
        try:
            with open(os.path.join(slot, "manifest.json"), "r", encoding="utf-8") as fh:
                manifest = json.load(fh)
        except FileNotFoundError:
            return {"ok": False, "reason": "manifest_missing"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": "manifest_corrupt", "detail": str(exc)}
        if manifest.get("key") != key or manifest.get("family") != family:
            return {"ok": False, "reason": "manifest_key_mismatch"}
        check = verify_manifest(manifest, slot)
        if not check["ok"]:
            return check
        return {"ok": True, "reason": "ok", "manifest": manifest}

    # ---------- 写入
    def put(self, family, params, files, generator_version, sw_version,
            language="zh", schema_version=KEY_SCHEMA_VERSION, defaults=None,
            unit_fields=None, extra=None, metrics=None, dependencies=None):
        """把源文件写入缓存槽：临时目录 → 校验 → 原子换入 → LRU。

        files: {name: source_path} 或 [{name, path}]。
        """
        family = _validate_family(family)
        key, payload = cache_key(
            family, params, generator_version, sw_version, language=language,
            schema_version=schema_version, defaults=defaults, unit_fields=unit_fields,
            extra=extra)
        if isinstance(files, dict):
            items = [{"name": k, "path": v} for k, v in files.items()]
        elif isinstance(files, list):
            items = list(files)
        else:
            raise TemplateCacheError("BAD_FILES", "files 必须是 {name: path} 或列表")
        if not items:
            raise TemplateCacheError("EMPTY_TEMPLATE", "模板至少需要一个文件")
        tmp_root = self._tmp_root(family)
        os.makedirs(tmp_root, exist_ok=True)
        tmp_dir = os.path.join(tmp_root, "%s-%s" % (key[:12], uuid.uuid4().hex))
        os.makedirs(tmp_dir, exist_ok=False)
        lock = None
        slot = self.slot_dir(family, key)
        try:
            lock = self._acquire_lock(family, key)
            rows = []
            for item in items:
                name = _validate_name(item.get("name"))
                src = item.get("path")
                if not src or not os.path.isfile(src):
                    raise TemplateCacheError("SOURCE_MISSING", "模板源文件不存在：%s" % (src,))
                dst = os.path.join(tmp_dir, name)
                shutil.copy2(src, dst)
                rows.append({
                    "name": name,
                    "sha256": _sha256_file(dst),
                    "size": os.path.getsize(dst),
                })
            manifest = make_manifest(
                key, family, rows, generator_version, sw_version, language=language,
                schema_version=schema_version, metrics=metrics, dependencies=dependencies,
                createdAt=self.clock(), params=payload["params"])
            check = verify_manifest(manifest, tmp_dir)
            if not check["ok"]:
                raise TemplateCacheError("TEMPLATE_VERIFY_FAILED",
                                         "写入前模板校验失败：%s" % check["reason"])
            manifest_path = os.path.join(tmp_dir, "manifest.json")
            tmp_manifest = manifest_path + ".tmp"
            with open(tmp_manifest, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(manifest, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.write("\n")
            os.replace(tmp_manifest, manifest_path)
            self._swap_in(tmp_dir, slot)
            try:
                now = float(self.clock())
                os.utime(slot, (now, now))
            except OSError:
                pass
            tmp_dir = None  # 已换入，不再清理
            evicted = self.evict_lru(protect=(slot,))
            return {
                "ok": True, "key": key, "slot": slot, "family": family,
                "manifest": manifest, "evicted": evicted,
            }
        finally:
            if lock:
                self._release_lock(lock)
            if tmp_dir and os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)

    def _swap_in(self, tmp_dir, slot):
        """目录换入；已有旧槽先挪到备份，失败时尽量恢复旧槽。"""
        parent = os.path.dirname(slot)
        os.makedirs(parent, exist_ok=True)
        backup = None
        if os.path.exists(slot):
            backup = slot + ".old-" + uuid.uuid4().hex
            os.replace(slot, backup)
        try:
            os.replace(tmp_dir, slot)
        except Exception:
            if backup and os.path.exists(backup) and not os.path.exists(slot):
                try:
                    os.replace(backup, slot)
                except OSError:
                    pass
            raise
        if backup and os.path.exists(backup):
            shutil.rmtree(backup, ignore_errors=True)

    def remove_slot(self, family, key):
        slot = self.slot_dir(family, key)
        if os.path.isdir(slot):
            shutil.rmtree(slot, ignore_errors=True)
            return True
        return False

    # ---------- 容量与 LRU
    def _iter_slots(self):
        if not os.path.isdir(self.root):
            return
        for family in sorted(os.listdir(self.root)):
            if family.startswith("."):
                continue
            fam_dir = os.path.join(self.root, family)
            if not os.path.isdir(fam_dir):
                continue
            for key in sorted(os.listdir(fam_dir)):
                slot = os.path.join(fam_dir, key)
                if os.path.isdir(slot) and os.path.isfile(os.path.join(slot, "manifest.json")):
                    yield family, key, slot

    def _slot_stats(self, family, key, slot):
        total = 0
        entries = 0
        for name in os.listdir(slot):
            path = os.path.join(slot, name)
            if os.path.isfile(path):
                entries += 1
                try:
                    total += os.path.getsize(path)
                except OSError:
                    pass
        try:
            last = os.path.getmtime(slot)
        except OSError:
            last = 0.0
        return {"family": family, "key": key, "slot": slot,
                "bytes": total, "files": entries, "lastAccessAt": last}

    def stats(self):
        slots = [self._slot_stats(f, k, s) for f, k, s in self._iter_slots()]
        return {
            "root": self.root,
            "entries": len(slots),
            "totalBytes": sum(s["bytes"] for s in slots),
            "maxBytes": self.max_bytes,
            "maxEntries": self.max_entries,
            "slots": slots,
        }

    def evict_lru(self, protect=None):
        protect = set(protect or [])
        all_slots = [self._slot_stats(f, k, p) for f, k, p in self._iter_slots()]
        evictable = [s for s in all_slots if s["slot"] not in protect]
        evictable.sort(key=lambda s: (s["lastAccessAt"], s["slot"]))
        cur_bytes = sum(s["bytes"] for s in all_slots)
        cur_count = len(all_slots)
        evicted = []
        for item in evictable:
            if cur_bytes <= self.max_bytes and cur_count <= self.max_entries:
                break
            if os.path.isdir(item["slot"]):
                shutil.rmtree(item["slot"], ignore_errors=True)
                evicted.append({"family": item["family"], "key": item["key"],
                                "bytes": item["bytes"], "slot": item["slot"]})
                cur_bytes -= item["bytes"]
                cur_count -= 1
        return evicted

    # ---------- 复制到输出目录
    def copy_hit(self, hit, dest_dir, actual_dependencies=None):
        """把命中的模板复制到本次输出目录；失败清理本次已复制文件。

        若 manifest 声明 dependencies，必须提供 actual_dependencies 且集合一致。
        """
        if not isinstance(hit, dict) or not (hit.get("cacheHit") or hit.get("hit")):
            return {"ok": False, "code": "NOT_A_HIT",
                    "fallbackReason": (hit or {}).get("fallbackReason", "miss")}
        manifest = hit.get("manifest") or {}
        slot = hit.get("slot")
        if not slot or not os.path.isdir(slot):
            return {"ok": False, "code": "SLOT_MISSING", "fallbackReason": "file_missing"}
        deps = manifest.get("dependencies") or []
        if deps:
            dep_check = verify_dependencies(manifest, actual_dependencies)
            if not dep_check["ok"]:
                return {"ok": False, "code": "DEPENDENCY_MISMATCH",
                        "fallbackReason": "dependency_mismatch", "dependencies": dep_check}
        os.makedirs(dest_dir, exist_ok=True)
        copied = []
        try:
            for item in manifest.get("files") or []:
                name = _validate_name(item.get("name"))
                src = os.path.join(slot, name)
                dst = os.path.join(dest_dir, name)
                shutil.copy2(src, dst)
                if os.path.getsize(dst) != int(item.get("size") or 0) or \
                        _sha256_file(dst) != str(item.get("sha256") or ""):
                    raise TemplateCacheError("COPY_VERIFY_FAILED",
                                             "复制后文件校验失败：%s" % name)
                copied.append({"name": name, "path": dst, "sha256": item.get("sha256"),
                               "size": item.get("size")})
            return {"ok": True, "files": copied, "manifest": manifest}
        except Exception as exc:  # noqa: BLE001
            for row in copied:
                try:
                    if os.path.isfile(row["path"]):
                        os.remove(row["path"])
                except OSError:
                    pass
            return {"ok": False, "code": getattr(exc, "code", "COPY_FAILED"),
                    "fallbackReason": "copy_failed", "detail": str(exc)}
