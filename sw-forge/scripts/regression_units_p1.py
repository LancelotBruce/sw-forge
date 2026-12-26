# -*- coding: utf-8 -*-
"""P1 文档单位与摘要回归：离线参数校验 + 实机草稿零件读写/持久化 + status/inspect/file_index 边界。

用法（需要 SolidWorks 2025 已启动；只动草稿零件，不碰用户文档）：
    D:\\Python\\python.exe scripts\\regression_units_p1.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import doc_guard  # noqa: E402
import ops_document  # noqa: E402
import ops_files  # noqa: E402
import sw_com  # noqa: E402

PASS = 0


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def ok(name):
    global PASS
    PASS += 1
    print("  PASS", name)


def expect_error(fn, prefix):
    try:
        fn()
    except sw_com.SwError as exc:
        expect(str(exc).startswith(prefix), "错误码不符，期望 %s，实际 %s" % (prefix, exc))
    else:
        raise AssertionError("应抛 %s，实际没报错" % prefix)


def main():
    print("== 离线：单位映射与参数校验 ==")
    expect(sw_com.SW_LENGTH_UNIT_NAMES[0] == "mm" and sw_com.SW_LENGTH_UNIT_NAMES[10] == "uin",
           "线性单位枚举映射不完整")
    expect(sw_com.SW_ANGLE_UNIT_NAMES == {0: "deg", 1: "deg_min", 2: "deg_min_sec", 3: "rad"},
           "角度单位枚举映射不符")
    ok("单位枚举映射完整")

    s = sw_com.parse_units_args({})
    expect(s is None, "空参数应返回 None（只读）")
    expect_error(lambda: sw_com.parse_units_args({"linear": "厘米"}), "BAD_REQUEST")
    s = sw_com.parse_units_args({"linear": "um", "angular": "rad", "decimals": "3",
                                 "angularDecimals": 4, "linearFormat": "fraction",
                                 "fractionDenominator": "16", "roundToFraction": "true"})
    expect(s == {"linearUnitId": 8, "angularUnitId": 3, "linearDecimals": 3,
                 "angularDecimals": 4, "linearFormatId": 2, "fractionDenominator": 16,
                 "roundToFraction": True}, "参数解析结果不符：%r" % (s,))
    for bad in ({"linear": "furlong"}, {"angular": "turns"}, {"decimals": 99},
                {"angularDecimals": -1}, {"fractionDenominator": 0},
                {"roundToFraction": "maybe"}, {"linear": True}):
        expect_error(lambda b=bad: sw_com.parse_units_args(b), "BAD_REQUEST")
    ok("单位别名/范围/非法值校验")

    expect(doc_guard.is_write("units", None) is True, "无 args 时应保守判写")
    expect(doc_guard.is_write("units", {}) is False, "无 setter 应为只读")
    expect(doc_guard.is_write("units", {"doc": "x"}) is False, "只有 doc 应为只读")
    for key in ("linear", "angular", "decimals", "angularDecimals", "linearFormat",
                "fractionDenominator", "roundToFraction"):
        expect(doc_guard.is_write("units", {"doc": "x", key: "1"}) is True,
               "%s 应判为写 op" % key)
    ok("doc_guard 读写判定")

    print("== 离线：file_index 边界（cad_docs 替代口径）==")
    sandbox = tempfile.mkdtemp(prefix="sw_forge_units_")
    sample = os.path.join(sandbox, "示例.SLDPRT")
    with open(sample, "wb") as fh:
        fh.write(b"x")
    fi = ops_files.file_index({"action": "list", "root": sandbox, "limit": 5})
    expect(fi.get("ok") is True and fi.get("metadataScope") == "filesystem",
           "file_index 缺 metadataScope=filesystem")
    expect("cad_docs" in (fi.get("metadataBoundary") or "") and "status" in (fi.get("metadataBoundary") or ""),
           "file_index 边界说明未覆盖 cad_docs/status/inspect/units")
    ok("file_index 元数据边界")

    print("== 实机：草稿零件 units 读写与持久化 ==")
    sw = sw_com.connect()
    active_before = sw_com.doc_title(sw.ActiveDoc) if sw.ActiveDoc else ""
    scratch_title = ""
    target = os.path.join(sandbox, "测试_单位回归_01.SLDPRT")
    try:
        with sw_com.scratch_part(sw) as doc:
            scratch_title = sw_com.doc_title(doc)
            r0 = ops_document.units({})
            expect(r0["ok"] and r0["readOnly"] and r0["changed"] is False, "默认只读调用异常")
            expect(r0["units"]["linearUnit"] == "mm" and r0["units"]["angularUnit"] == "deg",
                   "模板默认单位不是 mm/deg：%r" % (r0["units"],))
            ok("units 只读默认文档")

            r1 = ops_document.units({"doc": scratch_title, "linear": "cm", "angular": "rad",
                                     "decimals": 3, "angularDecimals": 4})
            expect(r1["changed"] is True and r1["dirty"] is True and r1["needsSave"] is True,
                   "写单位后未置脏：%r" % (r1,))
            expect(r1["after"]["linearUnit"] == "cm" and r1["after"]["linearDecimals"] == 3,
                   "线性单位/小数位回读不符：%r" % (r1["after"],))
            expect(r1["after"]["angularUnit"] == "rad" and r1["after"]["angularDecimals"] == 4,
                   "角度单位/小数位回读不符：%r" % (r1["after"],))
            expect(r1["after"]["linearRaw"] == [1, 1, 8, 3, 0] and r1["after"]["angularRaw"] == [3, 1, 1, 4, 0],
                   "原始元组不符：%r / %r" % (r1["after"]["linearRaw"], r1["after"]["angularRaw"]))
            ok("units 写 cm/rad + 小数位并回读")

            r2 = ops_document.units({"doc": scratch_title})
            expect(r2["readOnly"] is True and r2["after"]["linearUnit"] == "cm"
                   and r2["after"]["angularUnit"] == "rad", "只读回读与写入不一致")
            ok("units 只读回读")

            r3 = ops_document.units({"doc": scratch_title, "linear": "in", "linearFormat": "fraction",
                                     "fractionDenominator": 16, "decimals": 3, "roundToFraction": True})
            expect(r3["changed"] is True and r3["after"]["linearUnit"] == "in"
                   and r3["after"]["linearFormat"] == "fraction"
                   and r3["after"]["fractionDenominator"] == 16
                   and r3["after"]["roundToFraction"] is True, "分数格式回读不符：%r" % (r3["after"],))
            ok("units 分数显示/分母/舍入")

            r4 = ops_document.units({"doc": scratch_title, "linear": "um"})
            expect(r4["after"]["linearUnit"] == "micron" and r4["after"]["angularUnit"] == "rad"
                   and r4["after"]["linearFormat"] == "fraction", "线性别名/保留其他字段异常")
            r5 = ops_document.units({"doc": scratch_title, "decimals": 1})
            expect(r5["after"]["linearDecimals"] == 1 and r5["after"]["linearUnit"] == "micron",
                   "只改小数位不应改单位")
            r6 = ops_document.units({"doc": scratch_title, "decimals": 1})
            expect(r6["changed"] is False and r6["needsSave"] is False, "重复同值应无变化")
            ok("units 别名/局部字段/幂等")

            for bad in ({"linear": "furlong"}, {"decimals": 99}, {"angular": "turns"}):
                payload = {"doc": scratch_title}
                payload.update(bad)
                expect_error(lambda p=payload: ops_document.units(p), "BAD_REQUEST")
            expect(sw_com.read_units(doc)["linearUnit"] == "micron", "非法参数不应改动文档")
            ok("units 非法参数拒绝且无副作用")

            ins = ops_document.inspect({"doc": scratch_title, "features": False, "diag": "off"})
            expect(ins.get("units", {}).get("linearUnit") == "micron", "inspect 缺 units 摘要")
            expect(ins.get("configuration") == "默认" and ins.get("configurations") == ["默认"],
                   "inspect 缺配置摘要：%r" % (ins.get("configuration"),))
            expect("material" in ins and "dirty" in ins and "updateStamp" in ins
                   and "fileMtime" in ins and "fileSize" in ins, "inspect 更新/材质摘要缺字段")
            ok("inspect 摘要字段")

            # 落盘：先另存，再从干净文档改单位 → dirty=true → save_in_place → 重开验证持久化
            saved = sw_com.save_as(doc, target)
            expect(saved.get("ok") is True, "另存失败：%r" % (saved,))
            r7 = ops_document.units({"doc": target, "linear": "ft", "angular": "deg_min",
                         "linearFormat": "decimal", "decimals": 2, "angularDecimals": 1})
            expect(r7["changed"] is True and r7["dirty"] is True, "已存盘文档改单位后未置脏")
            saved2 = sw_com.save_in_place(doc)
            expect(saved2.get("ok") is True, "单位改动后原地保存失败：%r" % (saved2,))
            expect(sw_com.is_dirty(doc) is False, "保存后脏标记未清")
            ok("units 修改置脏并保存")

        # 重开确认持久化（草稿上下文已关闭该件）
        doc2, err, warn = sw_com.open_document_by_path(sw, target, sw_com.SW_DOC_PART, 1)
        expect(doc2 is not None, "重开测试件失败：%r %r" % (err, warn))
        try:
            u = sw_com.read_units(doc2)
            expect(u["linearUnit"] == "ft" and u["angularUnit"] == "deg_min"
                   and u["linearDecimals"] == 2 and u["angularDecimals"] == 1,
                   "重开后单位未持久化：%r" % (u,))
            ok("units 保存后重开持久化")
        finally:
            sw_com.close_document(sw, doc2, discard=True)

        print("== 实机：status/census 摘要 ==")
        st = ops_document.status({})
        expect(st.get("bridge") == "ok", "status 顶层 bridge 异常")
        if st.get("document"):
            d = st["document"]
            for key in ("units", "material", "configuration", "path", "updateStamp",
                        "dirty", "fileMtime", "fileSize"):
                expect(key in d, "status.document 缺 %s" % key)
            ok("status 当前文档摘要")
        docs = st.get("documents") or []
        expect(all("units" in x and "material" in x and "configuration" in x for x in docs) if docs
               else True, "status.documents 摘要缺字段")
        ok("status 文档清单摘要")
    finally:
        try:
            time.sleep(0.5)
        except Exception:
            pass
        try:
            if os.path.exists(target):
                os.remove(target)
        except OSError:
            pass
        try:
            active_now = sw_com.doc_title(sw.ActiveDoc) if sw.ActiveDoc else ""
            print("active doc: before=%r after=%r" % (active_before, active_now))
        except Exception:
            pass
        try:
            os.rmdir(sandbox)
        except OSError:
            pass

    print("ALL PASS (%d)" % PASS)


if __name__ == "__main__":
    main()