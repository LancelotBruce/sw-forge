# -*- coding: utf-8 -*-
"""discovery 调用风险分类离线回归（不连 SolidWorks）。

覆盖：
  - doc_guard.is_write 的窄集合语义保持不变（工程图/文件输出仍不触发文档守卫）；
  - 新增 doc_guard.risk 统一风险分类：export / drawing_* / dwg_* / bom / view /
    capture 标 write，drawing_check / drawing_review / drawing_pick / dwg_read_bom
    等纯读 op 仍标 read；
  - forge_mcp._entry_meta / _catalog / _search_catalog(risk=read) 不再把写文件、
    改图纸、建文档的 op 当只读返回。

    python scripts/regression_discovery_risk.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import doc_guard  # noqa: E402
import forge_mcp  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


WRITE_OPS = [
    "export", "bom",
    "drawing", "drawing_annotate", "drawing_dimension", "drawing_dimensions",
    "drawing_export", "drawing_section", "drawing_title", "drawing_tolerance",
    "drawing_roughness", "drawing_datum",
    "dwg_bom", "dwg_detail_view", "dwg_sheet",
    "view", "capture",
]
READ_OPS = [
    "drawing_check", "drawing_review", "drawing_pick", "dwg_read_bom",
    "gb_lookup", "inspect", "get_props", "status",
]


def main():
    # 离线直接 import forge_mcp 不会走 main()，这里显式加载 op 表。
    forge_mcp.OPS, _sources = forge_mcp.fs.load_ops()
    expect(len(forge_mcp.OPS) >= 100, f"op 加载不完整: {len(forge_mcp.OPS)}")

    # 旧 is_write 不改：它仍只服务文档身份守卫的窄集合。
    expect(doc_guard.is_write("export") is False, "is_write(export) 被意外扩宽")
    expect(doc_guard.is_write("drawing") is False, "is_write(drawing) 被意外扩宽")
    expect(doc_guard.is_write("bom") is False, "is_write(bom) 被意外扩宽")
    expect(doc_guard.is_write("build") is True, "is_write(build) 应保持 True")

    for name in WRITE_OPS:
        expect(doc_guard.risk(name) == "write", f"risk({name}) != write")
        expect(forge_mcp._entry_meta(name, "op")["risk"] == "write",
               f"_entry_meta({name}) != write")
    for name in READ_OPS:
        expect(doc_guard.risk(name) == "read", f"risk({name}) != read")
        expect(forge_mcp._entry_meta(name, "op")["risk"] == "read",
               f"_entry_meta({name}) != read")
    # 其余已登记写 op 继续按 is_write 判 write。
    for name in ("build", "sketch", "feat_fillet", "save", "units"):
        expect(doc_guard.risk(name) == "write", f"risk({name}) != write")
    expect(doc_guard.risk("units", {}) == "read", "units 无 setter 仍应只读")
    expect(doc_guard.risk("units", {"linear": "mm"}) == "write", "units setter 应写")

    catalog = {e["name"]: e for e in forge_mcp._catalog() if e["kind"] == "op"}
    for name in WRITE_OPS:
        if name not in catalog:
            # 本机离线缺 pythoncom 时 ops_assembly（含 bom）会被 fs.load_ops 跳过；
            # 风险函数本身已在上面单独验证。
            expect(name == "bom", f"op {name} 不在 discovery 目录")
            continue
        expect(catalog[name]["risk"] == "write", f"catalog[{name}].risk != write")
    for name in READ_OPS:
        if name in catalog:
            expect(catalog[name]["risk"] == "read", f"catalog[{name}].risk != read")

    results, _total = forge_mcp._search_catalog("export", limit=30, risk="read")
    expect(all(r["risk"] == "read" for r in results), results)
    expect("export" not in {r["name"] for r in results},
           "risk=read 搜索 export 仍返回 export op")

    results, _total = forge_mcp._search_catalog("drawing", limit=40, risk="read")
    expect(all(r["risk"] == "read" for r in results), results)
    names = {r["name"] for r in results}
    expect(not (names & set(WRITE_OPS)), f"risk=read 混入写 op: {names & set(WRITE_OPS)}")
    expect("drawing_check" in names or "drawing_review" in names,
           f"纯读 drawing op 未返回: {names}")

    results, _total = forge_mcp._search_catalog("bom", limit=20, risk="read")
    names = {r["name"] for r in results}
    expect("bom" not in names and "dwg_bom" not in names, f"risk=read 返回写 op: {names}")
    expect(all(r["risk"] == "read" for r in results), results)

    print("PASS regression_discovery_risk (17 write ops / 8 read ops / catalog/search)")


if __name__ == "__main__":
    main()