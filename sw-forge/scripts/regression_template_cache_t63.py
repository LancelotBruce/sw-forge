# -*- coding: utf-8 -*-
"""T63 离线回归：原生模板缓存内核（纯离线，零 COM）。

覆盖：
  参数指纹/单位归一/默认值/版本与语言分键；miss→put→hit；manifest 与文件哈希
  篡改/缺文件/缺 manifest/清单损坏/版本变化均 miss；原子写入失败清理与同键替换；
  LRU（maxEntries + maxBytes）；依赖集合校验；复制命中产物校验；
  非法 family/文件名拒绝；统一回包字段。

运行：
  python scripts/regression_template_cache_t63.py
"""

import copy
import json
import math
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import template_cache as tc  # noqa: E402


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, (bytes, bytearray)) else "w"
    with open(path, mode) as fh:
        fh.write(data)
    return path


def _params():
    return {
        "diameter": {"value": 1.0, "unit": "in"},
        "length": {"value": 100.0, "unit": "mm"},
        "angle": {"value": math.pi, "unit": "rad"},
        "steps": [{"d": 20, "len": 30}, {"d": 12, "len": 15}],
        "name": "shaft-A",
    }


def _unit_fields():
    return {"diameter": "length", "length": "length", "angle": "angle"}


def test_params_fingerprint_units_defaults_and_versions():
    p1 = _params()
    p2 = {
        "name": "shaft-A",
        "steps": [{"len": 30, "d": 20}, {"len": 15, "d": 12}],
        "angle": 180.0,
        "length": 1.0,  # 1m -> 1000mm，不等同于 100mm，另测
        "diameter": 25.4,
    }
    # 先把 p2 length 改回 100mm 做等价验证
    p2["length"] = 100
    h1 = tc.params_hash(p1, defaults={"thread": None}, unit_fields=_unit_fields())
    h2 = tc.params_hash(p2, defaults={"thread": None}, unit_fields=_unit_fields())
    assert h1 == h2, (h1, h2)

    # 1 m == 1000 mm；0.5 rad == 28.647889757 deg（9 位归一）
    a = tc.params_hash({"length": {"value": 1, "unit": "m"},
                        "angle": {"value": 0.5, "unit": "rad"}},
                       unit_fields={"length": "length", "angle": "angle"})
    b = tc.params_hash({"length": 1000, "angle": 0.5 * 180.0 / math.pi},
                       unit_fields={"length": "length", "angle": "angle"})
    assert a == b

    # 默认值补齐：缺省字段与显式默认等价
    assert tc.params_hash({"a": 1}, defaults={"a": 9, "b": 2}) == \
        tc.params_hash({"a": 1, "b": 2}, defaults={"a": 9, "b": 2})
    # -0.0 与 0 等价
    assert tc.params_hash({"x": -0.0}) == tc.params_hash({"x": 0})

    # 不同参数/族/生成器/SW 版本/语言 -> 不同 key
    base = tc.cache_key("stepped_shaft", p1, "g1", "SW2025 SP5.0",
                        language="zh", defaults={"thread": None},
                        unit_fields=_unit_fields())[0]
    keys = {
        base,
        tc.cache_key("stepped_shaft", {"diameter": 30}, "g1", "SW2025 SP5.0")[0],
        tc.cache_key("flange", p1, "g1", "SW2025 SP5.0", defaults={"thread": None},
                     unit_fields=_unit_fields())[0],
        tc.cache_key("stepped_shaft", p1, "g2", "SW2025 SP5.0", defaults={"thread": None},
                     unit_fields=_unit_fields())[0],
        tc.cache_key("stepped_shaft", p1, "g1", "SW2024 SP5.0", defaults={"thread": None},
                     unit_fields=_unit_fields())[0],
        tc.cache_key("stepped_shaft", p1, "g1", "SW2025 SP5.0", language="en",
                     defaults={"thread": None}, unit_fields=_unit_fields())[0],
    }
    assert len(keys) == 6, keys

    # 非法参数/单位/族
    for bad in (
        lambda: tc.normalize_params([], {}),
        lambda: tc.normalize_params({"x": float("nan")}),
        lambda: tc.cache_key("bad family!", {}, "g1", "SW2025"),
        lambda: tc.cache_key("f", {}, "", "SW2025"),
        lambda: tc.normalize_params({"x": {"value": 2, "unit": "furlong"}},
                                    unit_fields={"x": "length"}),
    ):
        try:
            bad()
            raise AssertionError("should raise TemplateCacheError")
        except tc.TemplateCacheError:
            pass


def test_miss_put_hit_and_copy():
    with tempfile.TemporaryDirectory() as td:
        root = os.path.join(td, "cache")
        out = os.path.join(td, "out")
        src = _write(os.path.join(td, "src", "model.SLDPRT"), b"NATIVE-TEMPLATE-BYTES" * 100)
        cache = tc.TemplateCache(root, clock=lambda: 1000.0)
        miss = cache.lookup("stepped_shaft", {"diameter": 20}, "g1", "SW2025", language="zh")
        assert miss["cacheHit"] is False and miss["fallbackReason"] == "slot_missing"
        assert miss["cacheKey"] and "fallbackReason" in miss

        put = cache.put(
            "stepped_shaft", {"diameter": 20}, {"model.SLDPRT": src},
            "g1", "SW2025", language="zh",
            metrics={"volumeMm3": 1234.5, "bboxMm": [30, 30, 100], "bodyCount": 1},
            dependencies=["L1.SLDPRT"])
        assert put["ok"] is True
        assert os.path.isfile(os.path.join(put["slot"], "manifest.json"))
        manifest = put["manifest"]
        assert manifest["schema"] == tc.SCHEMA
        assert manifest["key"] == put["key"]
        assert manifest["metrics"]["volumeMm3"] == 1234.5
        assert manifest["files"][0]["sha256"]

        hit = cache.lookup("stepped_shaft", {"diameter": 20}, "g1", "SW2025", language="zh")
        assert hit["cacheHit"] is True, hit
        assert hit["cacheKey"] == put["key"]
        assert "fallbackReason" not in hit
        assert hit["metrics"]["bodyCount"] == 1
        assert hit["manifest"]["dependencies"] == ["L1.SLDPRT"]

        # 命中复制：依赖集合不一致必须失败且不留文件
        bad = cache.copy_hit(hit, os.path.join(out, "bad"), actual_dependencies=["L2.SLDPRT"])
        assert bad["ok"] is False and bad["code"] == "DEPENDENCY_MISMATCH"
        assert bad["fallbackReason"] == "dependency_mismatch"
        assert not os.path.exists(os.path.join(out, "bad", "model.SLDPRT"))

        # 依赖一致复制成功且哈希一致
        ok = cache.copy_hit(hit, os.path.join(out, "good"), actual_dependencies=["L1.SLDPRT"])
        assert ok["ok"] is True, ok
        copied = os.path.join(out, "good", "model.SLDPRT")
        assert os.path.isfile(copied)
        assert tc._sha256_file(copied) == manifest["files"][0]["sha256"]

        # verify_dependencies 缺失/多余均失败
        assert tc.verify_dependencies(manifest, ["L1.SLDPRT"])["ok"] is True
        assert tc.verify_dependencies(manifest, [])["missing"] == ["L1.SLDPRT"]
        assert tc.verify_dependencies(manifest, ["L1.SLDPRT", "X.SLDPRT"])["extra"] == ["X.SLDPRT"]
        assert hit["cacheHit"] is True


def test_tamper_manifest_and_version_miss():
    with tempfile.TemporaryDirectory() as td:
        root = os.path.join(td, "cache")
        src = _write(os.path.join(td, "src", "model.SLDPRT"), b"A" * 500)
        cache = tc.TemplateCache(root)
        put = cache.put("family_a", {"d": 10}, {"model.SLDPRT": src}, "g1", "SW2025")
        key = put["key"]
        slot = put["slot"]

        # 篡改文件内容 -> file_hash_mismatch（size 不变也会被 hash 抓到）
        with open(os.path.join(slot, "model.SLDPRT"), "wb") as fh:
            fh.write(b"B" * 500)
        out = cache.lookup("family_a", {"d": 10}, "g1", "SW2025")
        assert out["cacheHit"] is False and out["fallbackReason"] == "file_hash_mismatch", out

        # 恢复文件但改 size -> file_size_mismatch
        with open(os.path.join(slot, "model.SLDPRT"), "wb") as fh:
            fh.write(b"A" * 499)
        out = cache.lookup("family_a", {"d": 10}, "g1", "SW2025")
        assert out["fallbackReason"] == "file_size_mismatch", out

        # 恢复文件但删除 -> file_missing
        os.remove(os.path.join(slot, "model.SLDPRT"))
        out = cache.lookup("family_a", {"d": 10}, "g1", "SW2025")
        assert out["fallbackReason"] == "file_missing", out

        # 重新建槽；损坏 manifest -> manifest_corrupt
        cache.remove_slot("family_a", key)
        put = cache.put("family_a", {"d": 10}, {"model.SLDPRT": src}, "g1", "SW2025")
        with open(os.path.join(put["slot"], "manifest.json"), "w", encoding="utf-8") as fh:
            fh.write("{not-json")
        out = cache.lookup("family_a", {"d": 10}, "g1", "SW2025")
        assert out["fallbackReason"] == "manifest_corrupt", out

        # 删除 manifest -> manifest_missing
        os.remove(os.path.join(put["slot"], "manifest.json"))
        out = cache.lookup("family_a", {"d": 10}, "g1", "SW2025")
        assert out["fallbackReason"] == "manifest_missing", out

        # manifest key 被改 -> manifest_key_mismatch
        cache.remove_slot("family_a", key)
        put = cache.put("family_a", {"d": 10}, {"model.SLDPRT": src}, "g1", "SW2025")
        mpath = os.path.join(put["slot"], "manifest.json")
        manifest = json.load(open(mpath, "r", encoding="utf-8"))
        manifest["key"] = "0" * 64
        json.dump(manifest, open(mpath, "w", encoding="utf-8"))
        out = cache.lookup("family_a", {"d": 10}, "g1", "SW2025")
        assert out["fallbackReason"] == "manifest_key_mismatch", out

        # manifest totalBytes 与实际不符 -> manifest_corrupt
        cache.remove_slot("family_a", key)
        put = cache.put("family_a", {"d": 10}, {"model.SLDPRT": src}, "g1", "SW2025")
        mpath = os.path.join(put["slot"], "manifest.json")
        manifest = json.load(open(mpath, "r", encoding="utf-8"))
        manifest["totalBytes"] = 99999
        json.dump(manifest, open(mpath, "w", encoding="utf-8"))
        out = cache.lookup("family_a", {"d": 10}, "g1", "SW2025")
        assert out["fallbackReason"] == "manifest_corrupt", out

        # 生成器版本/SW 版本/语言变化 -> 新 key，未命中
        assert cache.lookup("family_a", {"d": 10}, "g2", "SW2025")["cacheHit"] is False
        assert cache.lookup("family_a", {"d": 10}, "g1", "SW2026")["cacheHit"] is False
        assert cache.lookup("family_a", {"d": 10}, "g1", "SW2025", language="en")["cacheHit"] is False


def test_atomic_put_failure_cleanup_and_replace():
    with tempfile.TemporaryDirectory() as td:
        root = os.path.join(td, "cache")
        src = _write(os.path.join(td, "src", "model.SLDPRT"), b"v1" * 300)
        src2 = _write(os.path.join(td, "src", "model2.SLDPRT"), b"v2" * 400)
        cache = tc.TemplateCache(root)
        # 源文件缺失：失败且不留半成品/临时目录
        try:
            cache.put("fam", {"d": 1}, {"model.SLDPRT": os.path.join(td, "nope.SLDPRT")},
                      "g1", "SW2025")
            raise AssertionError("should fail")
        except tc.TemplateCacheError as exc:
            assert exc.code == "SOURCE_MISSING"
        tmp_root = os.path.join(root, ".tmp", "fam")
        assert not os.path.isdir(tmp_root) or not os.listdir(tmp_root), os.listdir(tmp_root) if os.path.isdir(tmp_root) else None
        assert not os.path.exists(os.path.join(root, "fam"))

        # 非法文件名（路径穿越）：失败且无残留
        try:
            cache.put("fam", {"d": 1}, {"../evil.SLDPRT": src}, "g1", "SW2025")
            raise AssertionError("should fail")
        except tc.TemplateCacheError as exc:
            assert exc.code == "BAD_FILE_NAME"
        assert not os.path.exists(os.path.join(root, "fam"))

        # 同键替换：新文件生效，旧备份/临时目录不残留
        p1 = cache.put("fam", {"d": 1}, {"model.SLDPRT": src}, "g1", "SW2025")
        p2 = cache.put("fam", {"d": 1}, {"model.SLDPRT": src2}, "g1", "SW2025")
        assert p1["key"] == p2["key"]
        hit = cache.lookup("fam", {"d": 1}, "g1", "SW2025")
        assert hit["cacheHit"] is True
        assert hit["manifest"]["files"][0]["size"] == os.path.getsize(src2)
        leftovers = [n for n in os.listdir(os.path.dirname(p2["slot"])) if ".old-" in n]
        assert leftovers == [], leftovers
        assert not os.listdir(tmp_root)


def test_lru_max_entries_and_max_bytes():
    with tempfile.TemporaryDirectory() as td:
        root = os.path.join(td, "cache")
        now = {"t": 100.0}
        cache = tc.TemplateCache(root, max_entries=2, max_bytes=10 * 1024 * 1024,
                                 clock=lambda: now["t"])
        src = _write(os.path.join(td, "src", "model.SLDPRT"), b"X" * 200)
        pA = cache.put("fam", {"id": "A"}, {"model.SLDPRT": src}, "g1", "SW2025")
        now["t"] = 200.0
        pB = cache.put("fam", {"id": "B"}, {"model.SLDPRT": src}, "g1", "SW2025")
        now["t"] = 300.0
        # 访问 A，更新 A 的 lastAccessAt=300
        assert cache.lookup("fam", {"id": "A"}, "g1", "SW2025")["cacheHit"] is True
        now["t"] = 400.0
        pC = cache.put("fam", {"id": "C"}, {"model.SLDPRT": src}, "g1", "SW2025")
        assert len(pC["evicted"]) == 1, pC["evicted"]
        assert pC["evicted"][0]["key"] == pB["key"], pC["evicted"]
        assert cache.lookup("fam", {"id": "A"}, "g1", "SW2025")["cacheHit"] is True
        assert cache.lookup("fam", {"id": "B"}, "g1", "SW2025")["cacheHit"] is False
        assert cache.lookup("fam", {"id": "C"}, "g1", "SW2025")["cacheHit"] is True
        assert cache.stats()["entries"] == 2

        # 字节上限：把上限压到当前总字节少 1，明确淘汰最久未访问的
        st = cache.stats()
        oldest = sorted(st["slots"], key=lambda s: (s["lastAccessAt"], s["slot"]))[0]
        cache.max_bytes = st["totalBytes"] - 1
        evicted = cache.evict_lru()
        assert len(evicted) >= 1
        assert evicted[0]["key"] == oldest["key"]
        assert cache.stats()["totalBytes"] <= cache.max_bytes


def test_result_fields_and_invalid_lookup():
    out = tc.cache_result(False, "k", "file_hash_mismatch", extraField=1)
    assert out == {"cacheHit": False, "cacheKey": "k",
                   "fallbackReason": "file_hash_mismatch", "extraField": 1}
    assert tc.cache_result(True, "k") == {"cacheHit": True, "cacheKey": "k"}
    with tempfile.TemporaryDirectory() as td:
        cache = tc.TemplateCache(td)
        try:
            cache.lookup("../escape", {}, "g1", "SW2025")
            raise AssertionError("should fail")
        except tc.TemplateCacheError as exc:
            assert exc.code == "BAD_FAMILY"


def main():
    tests = [
        test_params_fingerprint_units_defaults_and_versions,
        test_miss_put_hit_and_copy,
        test_tamper_manifest_and_version_miss,
        test_atomic_put_failure_cleanup_and_replace,
        test_lru_max_entries_and_max_bytes,
        test_result_fields_and_invalid_lookup,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("T63 template cache regression PASS (%d cases)" % len(tests))


if __name__ == "__main__":
    main()
