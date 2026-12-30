# -*- coding: utf-8 -*-
"""T65 离线回归：稳定契约名与中文展示名分层（纯离线，零 COM）。

覆盖：
  映射加载与中文解析；en 原样回退且不算缺映射；缺失映射/未知语言/非法 kind/
  非法或非 ASCII 契约键均回退英文并带明确 note；映射文件缺失/损坏/schema 不符/
  结构非法均不抛异常；annotate_record 只加 displayName、不改原记录；
  zh/en 切换下文件名、manifest 键、选择器、几何、体积、sha256 与契约指纹完全一致；
  批量 annotate_records 不修改输入；映射 JSON 为 UTF-8 无 BOM。

运行：
  python scripts/regression_display_names_t65.py
"""

import copy
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "packages", "core", "py")
if CORE not in sys.path:
    sys.path.insert(0, CORE)

import display_names as dn  # noqa: E402


def _write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def test_catalog_load_and_entries():
    status = dn.load_catalog()
    assert status["ok"] is True, status
    assert status["schemaVersion"] == dn.SCHEMA_VERSION
    assert status["errorCode"] is None
    catalog = status["catalog"]
    kinds = catalog["kinds"]
    assert kinds["feature"]["Extrude"] == "拉伸"
    assert kinds["feature"]["Fillet"] == "圆角"
    assert kinds["op"]["feat_fillet"] == "圆角"
    assert kinds["op"]["verify_delivery"] == "交付核验"
    assert kinds["tool"]["sw_forge_build"] == "建模构建"
    # 映射键全部是稳定 ASCII，标签可以是中文
    for kind, mapping in kinds.items():
        assert dn.is_contract_identifier(kind)
        for key, label in mapping.items():
            assert dn.is_contract_identifier(key), (kind, key)
            assert isinstance(label, str) and label


def test_zh_en_resolution_keeps_contract_key():
    zh = dn.resolve_display_name("Extrude", kind="feature", language="zh-CN")
    assert zh["key"] == "Extrude"
    assert zh["displayName"] == "拉伸"
    assert zh["language"] == "zh"
    assert zh["matched"] is True and zh["fallback"] is False
    assert zh["fallbackReason"] is None and zh["note"] is None

    en = dn.resolve_display_name("Extrude", kind="feature", language="en_US")
    assert en["key"] == "Extrude"
    assert en["displayName"] == "Extrude"
    assert en["language"] == "en"
    assert en["matched"] is True and en["fallback"] is False
    assert en["fallbackReason"] is None


def test_missing_mapping_and_invalid_inputs_fallback_with_note():
    miss = dn.resolve_display_name("UnknownFeature", kind="feature", language="zh")
    assert miss["displayName"] == "UnknownFeature"
    assert miss["fallback"] is True and miss["matched"] is False
    assert miss["fallbackReason"] == "missing_mapping"
    assert "UnknownFeature" in miss["note"]

    miss_kind = dn.resolve_display_name("Extrude", kind="facet", language="zh")
    assert miss_kind["displayName"] == "Extrude"
    assert miss_kind["fallbackReason"] == "missing_mapping"

    bad_lang = dn.resolve_display_name("Extrude", kind="feature", language="fr")
    assert bad_lang["displayName"] == "Extrude"
    assert bad_lang["fallbackReason"] == "unsupported_language"
    assert bad_lang["note"]

    empty_key = dn.resolve_display_name("", kind="feature", language="zh")
    assert empty_key["displayName"] == ""
    assert empty_key["fallbackReason"] == "invalid_contract_key"

    cn_key = dn.resolve_display_name("阶梯轴", kind="feature", language="zh")
    assert cn_key["displayName"] == "阶梯轴"
    assert cn_key["fallbackReason"] == "non_ascii_contract_key"
    assert "ASCII" in cn_key["note"]

    bad_kind = dn.resolve_display_name("Extrude", kind="特征", language="zh")
    assert bad_kind["displayName"] == "Extrude"
    assert bad_kind["fallbackReason"] == "invalid_kind"


def test_catalog_file_errors_are_fallbacks_not_exceptions():
    with tempfile.TemporaryDirectory(prefix="sw_forge_t65_") as tmp:
        missing = os.path.join(tmp, "not-found.json")
        res = dn.resolve_display_name("Extrude", kind="feature", language="zh",
                                      catalog_path=missing)
        assert res["displayName"] == "Extrude"
        assert res["fallbackReason"] == "catalog_missing"
        assert res["note"]

        corrupt = _write_text(os.path.join(tmp, "corrupt.json"), "{bad json")
        res = dn.resolve_display_name("Extrude", kind="feature", language="zh",
                                      catalog_path=corrupt)
        assert res["displayName"] == "Extrude"
        assert res["fallbackReason"] == "catalog_corrupt"

        wrong_schema = _write_text(
            os.path.join(tmp, "schema.json"),
            json.dumps({"schemaVersion": "other", "kinds": {}}, ensure_ascii=False),
        )
        res = dn.resolve_display_name("Extrude", kind="feature", language="zh",
                                      catalog_path=wrong_schema)
        assert res["fallbackReason"] == "catalog_schema_mismatch"

        bad_kinds = _write_text(
            os.path.join(tmp, "kinds.json"),
            json.dumps({"schemaVersion": dn.SCHEMA_VERSION, "kinds": []},
                       ensure_ascii=False),
        )
        res = dn.resolve_display_name("Extrude", kind="feature", language="zh",
                                      catalog_path=bad_kinds)
        assert res["fallbackReason"] == "catalog_corrupt"

        cn_key = _write_text(
            os.path.join(tmp, "cnkey.json"),
            json.dumps({"schemaVersion": dn.SCHEMA_VERSION,
                        "kinds": {"feature": {"阶梯轴": "轴"}}}, ensure_ascii=False),
        )
        res = dn.resolve_display_name("Extrude", kind="feature", language="zh",
                                      catalog_path=cn_key)
        assert res["fallbackReason"] == "catalog_corrupt"

        empty_label = _write_text(
            os.path.join(tmp, "empty_label.json"),
            json.dumps({"schemaVersion": dn.SCHEMA_VERSION,
                        "kinds": {"feature": {"Extrude": ""}}}, ensure_ascii=False),
        )
        res = dn.resolve_display_name("Extrude", kind="feature", language="zh",
                                      catalog_path=empty_label)
        assert res["fallbackReason"] == "catalog_corrupt"


def test_annotate_record_only_adds_display_name():
    original = {
        "name": "feat_fillet",
        "path": "out/gear_v1.SLDPRT",
        "sha256": "abc123",
        "manifest": {"files": [{"name": "gear.SLDPRT", "size": 10}]},
        "selectors": ["Extrude1", "Cut2"],
        "geometry": {"volumeMm3": 1234.5, "bboxMm": [10, 20, 30]},
    }
    snapshot = copy.deepcopy(original)
    zh = dn.annotate_record(original, key_field="name", kind="op", language="zh")
    assert original == snapshot, "annotate_record 不得修改入参"
    assert zh["displayName"] == "圆角"
    assert zh["name"] == "feat_fillet"
    assert zh["path"] == original["path"]
    assert zh["sha256"] == original["sha256"]
    assert zh["manifest"] == original["manifest"]
    assert zh["selectors"] == original["selectors"]
    assert zh["geometry"] == original["geometry"]
    stripped = dict(zh)
    stripped.pop("displayName")
    assert stripped == original

    # 已有 displayName 只更新展示字段，不影响其他字段
    existing = dict(original, displayName="旧标签")
    zh2 = dn.annotate_record(existing, key_field="name", kind="op", language="zh")
    assert zh2["displayName"] == "圆角"
    assert existing["displayName"] == "旧标签"


def test_language_switch_invariance_and_fingerprint():
    payload = {
        "name": "feat_fillet",
        "path": "E:/out/feat_fillet.SLDPRT",
        "manifest": {
            "keys": ["schemaVersion", "family", "paramsHash"],
            "files": [{"name": "feat_fillet.SLDPRT", "sha256": "deadbeef", "size": 42}],
        },
        "selectors": ["Extrude1", "Cut2"],
        "geometry": {"volumeMm3": 12345.678, "bboxMm": [40.0, 20.0, 120.0]},
        "sha256": "deadbeef",
    }
    zh = dn.annotate_record(payload, key_field="name", kind="op", language="zh")
    en = dn.annotate_record(payload, key_field="name", kind="op", language="en")
    assert zh["displayName"] == "圆角"
    assert en["displayName"] == "feat_fillet"
    zh_contract = copy.deepcopy(zh)
    en_contract = copy.deepcopy(en)
    zh_contract.pop("displayName")
    en_contract.pop("displayName")
    assert zh_contract == en_contract == payload
    assert zh["path"] == en["path"]
    assert zh["manifest"] == en["manifest"]
    assert zh["manifest"]["keys"] == ["schemaVersion", "family", "paramsHash"]
    assert zh["selectors"] == en["selectors"]
    assert zh["geometry"] == en["geometry"]
    assert zh["sha256"] == en["sha256"] == "deadbeef"

    fp_zh = dn.contract_fingerprint(zh)
    fp_en = dn.contract_fingerprint(en)
    fp_plain = dn.contract_fingerprint(payload)
    assert fp_zh == fp_en == fp_plain

    changed = copy.deepcopy(payload)
    changed["geometry"]["volumeMm3"] = 12345.679
    assert dn.contract_fingerprint(changed) != fp_plain

    nested = {"items": [{"displayName": "拉伸", "name": "Extrude"}]}
    assert dn.contract_fingerprint(nested) == dn.contract_fingerprint(
        {"items": [{"name": "Extrude"}]}
    )


def test_annotate_records_batch_and_fallback():
    records = [
        {"name": "Extrude", "path": "a.SLDPRT"},
        {"name": "UnknownFeature", "path": "b.SLDPRT"},
    ]
    snapshot = copy.deepcopy(records)
    out = dn.annotate_records(records, key_field="name", kind="feature", language="zh")
    assert records == snapshot
    assert out[0]["displayName"] == "拉伸"
    assert out[1]["displayName"] == "UnknownFeature"
    assert out[1]["path"] == "b.SLDPRT"
    fallback = dn.resolve_display_name("UnknownFeature", kind="feature", language="zh")
    assert fallback["fallback"] is True and fallback["note"]


def test_catalog_json_is_utf8_no_bom():
    path = dn.default_catalog_path()
    with open(path, "rb") as fh:
        raw = fh.read()
    assert not raw.startswith(b"\xef\xbb\xbf"), "display_names.json 必须 UTF-8 无 BOM"
    data = json.loads(raw.decode("utf-8"))
    assert data["schemaVersion"] == dn.SCHEMA_VERSION
    assert dn.is_contract_identifier("display_names")


def main():
    tests = [
        test_catalog_load_and_entries,
        test_zh_en_resolution_keeps_contract_key,
        test_missing_mapping_and_invalid_inputs_fallback_with_note,
        test_catalog_file_errors_are_fallbacks_not_exceptions,
        test_annotate_record_only_adds_display_name,
        test_language_switch_invariance_and_fingerprint,
        test_annotate_records_batch_and_fallback,
        test_catalog_json_is_utf8_no_bom,
    ]
    failed = 0
    for test in tests:
        try:
            test()
            print("PASS", test.__name__)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("FAIL", test.__name__, type(exc).__name__, exc)
    if failed:
        print("T65 display names regression FAIL (%d/%d failed)" % (failed, len(tests)))
        return 1
    print("T65 display names regression PASS (%d cases)" % len(tests))
    return 0


if __name__ == "__main__":
    sys.exit(main())
