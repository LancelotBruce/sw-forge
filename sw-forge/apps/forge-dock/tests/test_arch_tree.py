# -*- coding: utf-8 -*-
"""ForgeDock「架构分层视图」回归：六层树必须由现场扫仓库得出，且与契约对得上。

守这几条：
  1. 六层齐全且顺序固定 L0 → L1 → SH → L2 → L3 → L4；
  2. 每个叶节点字段齐（画布/搜索/详情都按这套字段取值，缺一个就白屏或 KeyError）；
  3. L2 的 op 叶 ≡ contract.json 的 ops（不重不漏），L4 的工具叶 ≡ tools；
  4. SH 业务件数 = 登记表 business 数且不超 BUSINESS_BASELINE；
  5. 画布能离屏画出来（layout 高度 > 0，paint 不抛异常）。
不连 SolidWorks，默认 offscreen。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[3]
APPS = ROOT / "apps" / "forge-dock"
if str(APPS) not in sys.path:
    sys.path.insert(0, str(APPS))

from PySide6.QtGui import QPixmap, QImage, QPainter, QColor, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402
from PySide6.QtCore import Qt, QPoint, QPointF  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

import skilltree  # noqa: E402

APP = QApplication.instance() or QApplication([])

FAILS: list[str] = []


def check(cond, msg):
    if not cond:
        FAILS.append(msg)


def leaves_of(pkg):
    return [lf for b in pkg["branches"] for lf in b["leaves"]]


def main() -> int:
    repo = ROOT
    data = skilltree.load_arch_data(repo)
    keys = [p["key"] for p in data["packages"]]
    check(keys == ["L0", "L1", "SH", "L2", "L3", "L4"], "层顺序不对：%s" % keys)
    check(data.get("mode") == "arch", "mode 不是 arch")
    total = data["counts"]["leaves"]
    check(total >= 300, "节点太少（%d），像是没扫到仓库" % total)

    need = ("name", "op", "registered", "level", "status", "tag", "package", "doc", "branch", "kind")
    bad = []
    for pkg in data["packages"]:
        for leaf in leaves_of(pkg):
            missing = [k for k in need if k not in leaf]
            if missing:
                bad.append("%s 缺 %s" % (leaf.get("name"), ",".join(missing)))
            if leaf.get("status") not in skilltree.LEAF_STYLES:
                bad.append("%s 状态 %r 没有样式" % (leaf.get("name"), leaf.get("status")))
    check(not bad, "叶节点字段/样式问题：%s" % "; ".join(bad[:5]))

    contract = json.loads((repo / "contract.json").read_text(encoding="utf-8-sig"))
    op_names = [o["name"] for o in contract["ops"]]
    tool_names = [t["name"] for t in contract["tools"]]

    l2 = next(p for p in data["packages"] if p["key"] == "L2")
    l2_leaves = [lf["name"] for lf in leaves_of(l2)]
    check(sorted(l2_leaves) == sorted(op_names),
          "L2 op 叶与 contract ops 不一致：多 %s / 少 %s" % (
              sorted(set(l2_leaves) - set(op_names))[:5], sorted(set(op_names) - set(l2_leaves))[:5]))

    l4 = next(p for p in data["packages"] if p["key"] == "L4")
    l4_tools = [lf["name"] for lf in leaves_of(l4) if lf["kind"] == "tool"
                and lf["name"] in set(tool_names)]
    check(sorted(l4_tools) == sorted(tool_names), "L4 工具叶与 contract tools 不一致")

    sh = next(p for p in data["packages"] if p["key"] == "SH")
    sh_map = skilltree._load_py(repo / "packages" / "core" / "py" / "sh_layer_map.py", "arch_test_shmap")
    business = sum(1 for v in sh_map.SH_MODULES.values() if v.get("category") == "business")
    sh_business = sum(1 for lf in leaves_of(sh)
                      if lf["branch"].startswith("业务件"))
    check(sh_business == business, "SH 业务件叶 %d ≠ 登记表 %d" % (sh_business, business))
    check(business <= sh_map.BUSINESS_BASELINE, "业务件 %d 超上限 %d" % (business, sh_map.BUSINESS_BASELINE))
    check(len(leaves_of(sh)) == len(sh_map.SH_MODULES), "SH 叶数 ≠ 登记表条数")

    # 跨层边（详情条第二行）：口径必须和契约边界段一致——按文件归层、同一套 COM 名单与
    # 业务 SH 清单，减去 scripts/data/layer_boundary_baseline.json 里登记的例外。
    by_name = {lf["name"]: lf for pkg in data["packages"] for lf in leaves_of(pkg)}
    l1_leaf = by_name.get("sw_sketch")
    check(l1_leaf is not None and l1_leaf["kind"] == "module", "找不到 L1 模块叶 sw_sketch")
    if l1_leaf:
        info = skilltree.layer_edges_of(repo, l1_leaf)
        check(info.get("ok"), "sw_sketch 算不出跨层边：%s" % info.get("reason"))
        check(info.get("file") == "packages/core/py/sw_sketch.py", "sw_sketch 源文件不对：%s" % info.get("file"))
        check(info.get("layer") == "L1", "sw_sketch 归层不是 L1：%s" % info.get("layer"))
        check(int((info.get("out") or {}).get("COM") or 0) > 0, "sw_sketch 应直接 import COM")
        out = info.get("out") or {}
        check(int(out.get("SH") or 0) >= 2, "sw_sketch 应至少依赖 2 个 SH 通用件：%s" % out)
        check(int(out.get("同层") or 0) >= 1, "sw_sketch 应至少依赖 1 个同层模块：%s" % out)
        check(int(out.get("L2") or 0) == 0, "L1 不该依赖 L2：%s" % out)
        check(int(out.get("GW") or 0) == 0, "L1 不该依赖 GW：%s" % out)

    op_leaf = by_name.get("sketch_face")
    check(op_leaf is not None and op_leaf["kind"] != "tool", "找不到 L2 op 叶 sketch_face")
    if op_leaf:
        info = skilltree.layer_edges_of(repo, op_leaf)
        check(info.get("ok") and str(info.get("file", "")).startswith("packages/")
              and info.get("layer") == "L2",
              "op 叶没解析到 ops_*.py：%s" % info.get("file"))

    tool_leaf = next((lf for lf in leaves_of(l4) if lf["kind"] == "tool"), None)
    if tool_leaf:
        info = skilltree.layer_edges_of(repo, tool_leaf)
        check(not info.get("ok") and "JS" in str(info.get("reason")),
              "工具叶应说明跨层边不适用，实际：%s" % info)
    com_leaf = next((lf for lf in leaves_of(data["packages"][0]) if lf["kind"] == "com"), None)
    if com_leaf:
        info = skilltree.layer_edges_of(repo, com_leaf)
        check(not info.get("ok"), "COM 叶不该算出 Python 出边")

    # 登记例外必须真被减掉：sw_drawing_anno 的白名单条目不能被算成越层。
    anno = by_name.get("sw_drawing_anno")
    if anno:
        info = skilltree.layer_edges_of(repo, anno)
        cats = info.get("cats") or {}
        opened = info.get("catsOpen") or {}
        check(int(cats.get("l1DomainBusinessSh") or 0) > 0, "sw_drawing_anno 应命中 l1DomainBusinessSh")
        check(int(opened.get("l1DomainBusinessSh") or 0) == 0,
              "白名单没减掉：未登记 %s" % opened.get("l1DomainBusinessSh"))

    # 映射覆盖门：分组表（COM_GROUPS / L1_BRANCHES / PACKAGES）必须覆盖现场扫出的全部对象，
    # 未登记的不能静默消失——要么进「未登记」分支，要么在这里报错。
    issues = data.get("archIssues") or []
    check(not issues, "映射覆盖缺口：%s" % "；".join(issues))
    cov = data.get("coverage") or {}
    check(int(cov.get("l0Others") or 0) == 0, "L0 有未登记 COM 名字：%s" % cov)
    check(int(cov.get("l1Unmapped") or 0) == 0, "L1 有未归类模块：%s" % cov)
    check(int(cov.get("l4UnknownPkgs") or 0) == 0, "L4 有未知工具包：%s" % cov)

    # 反向成立：叶数 = 现场对象数，不许虚增，也不许漏。
    l0_names = [lf["name"] for lf in leaves_of(data["packages"][0])]
    l1_src = "".join(p.read_text(encoding="utf-8", errors="replace")
                     for p in sorted((repo / "packages" / "core" / "py").glob("sw_*.py")))
    ghost = [n for n in l0_names if n not in l1_src]
    check(not ghost, "L0 有代码里根本不出现的名字（虚增）：%s" % ghost[:5])
    l1_files = {p.stem for p in (repo / "packages" / "core" / "py").glob("sw_*.py")}
    l1_leaves = {lf["name"] for lf in leaves_of(next(p for p in data["packages"] if p["key"] == "L1"))}
    check(l1_leaves == l1_files, "L1 叶与 packages/core/py/sw_*.py 不一致：多 %s / 少 %s" % (
        sorted(l1_leaves - l1_files)[:5], sorted(l1_files - l1_leaves)[:5]))

    # 数字来源门：层徽标上的读数必须是现场数出来的，不是文案里写死的。
    by_key = {p["key"]: p for p in data["packages"]}

    def nums(text):
        return [int(x.replace(",", "")) for x in re.findall(r"[\d,]+", str(text or ""))]

    for key in ("L0", "L1", "SH", "L2"):
        pkg = by_key[key]
        got = nums(pkg["meta"])
        check(bool(got) and got[0] == len(leaves_of(pkg)),
              "%s 徽标首数 %s ≠ 叶数 %d" % (key, got, len(leaves_of(pkg))))
    l2_meta = nums(by_key["L2"]["meta"])
    check(len(l2_meta) > 1 and l2_meta[1] == len(by_key["L2"]["branches"]),
          "L2 能力域数 %s ≠ 分支数 %d" % (l2_meta, len(by_key["L2"]["branches"])))
    mcp_count = len(contract.get("mcpTools") or [])
    l4_meta = nums(by_key["L4"]["meta"])
    check(l4_meta[:2] == [len(tool_names), mcp_count],
          "L4 徽标 %s ≠ 工具 %d + MCP %d" % (l4_meta, len(tool_names), mcp_count))
    mcp_br = next((b for b in by_key["L4"]["branches"] if b["name"] == "MCP 发现入口"), None)
    check(mcp_br is not None and str(mcp_count) in mcp_br["desc"],
          "MCP 分支说明里的工具数没跟真实 MCP 数走：%s" % (mcp_br or {}).get("desc"))

    # 数字来源声明必须落地：哪些现扫、哪些读契约快照，以及快照新不新鲜。
    snap = data.get("contractSnapshot") or {}
    check(snap.get("file") == "contract.json", "缺契约快照声明")
    check(isinstance(snap.get("stale"), bool) and "diskSegments" in snap and "segCounts" in snap,
          "契约快照字段不全：%s" % snap)
    src = data.get("numberSources") or {}
    check(bool(src.get("live")) and isinstance(src.get("snapshot"), list), "numberSources 字段不全")

    # 频次热力从 L4 工具一路归因到前几层：op/tool 叶、L1/SH 模块、L3 网关文件、
    # L0 COM 名字都有频次语义；契约段、离线替身和 L4 旁路模块仍标 heat=False。
    kinds = {}
    for pkg in data["packages"]:
        for lf in leaves_of(pkg):
            kinds.setdefault(lf["kind"], set()).add(bool(lf.get("heat")))
    check(kinds.get("com") == {True}, "COM 叶应参与调用链归因热力：%s" % kinds.get("com"))
    check(kinds.get("segment") == {False}, "契约段不该参与热力：%s" % kinds.get("segment"))
    check(kinds.get("op") == {True}, "op 叶应参与热力：%s" % kinds.get("op"))
    check(kinds.get("tool") == {True}, "工具叶应参与热力：%s" % kinds.get("tool"))
    for pkg in data["packages"]:
        for lf in leaves_of(pkg):
            if lf.get("kind") != "module":
                continue
            should_heat = (lf.get("package") in ("L1", "SH")
                           or (lf.get("package") == "L3"
                               and lf.get("name") in ("forge_server.py", "forge_mcp.py")))
            check(bool(lf.get("heat")) == should_heat,
                  "模块叶 %s 热力适用面不对：heat=%r" % (lf.get("name"), lf.get("heat")))
    by_name = {lf["name"]: lf for pkg in data["packages"] for lf in leaves_of(pkg)}
    check("heatOps" in (by_name.get("sw_com") or {}),
          "L1 模块叶应带 heatOps 归因清单")
    check("heatOps" in (by_name.get("win32com") or {}),
          "L0 COM 叶应带 heatOps 归因清单")
    canonical_tools = set()
    for op_name in op_names:
        values = (by_name.get(op_name) or {}).get("heatOps") or []
        check(len(values) == 1, "op 叶 %s 应归因到规范工具名：%s" % (op_name, values))
        canonical_tools.update(values)
    check("sw_forge_sketch_face" in canonical_tools,
          "sketch_face 应映射到规范工具名 sw_forge_sketch_face")
    check(set(by_name["forge_server.py"].get("heatOps") or []) == canonical_tools,
          "L3 forge_server.py 应归因全部规范工具")
    check(set(by_name["forge_mcp.py"].get("heatOps") or []) == canonical_tools,
          "L3 forge_mcp.py 应归因全部规范工具")
    check(set(by_name["sw_call_tool"].get("heatOps") or []) == canonical_tools,
          "L4 sw_call_tool 应归因全部规范工具的成功调用")
    check("sw_forge_sketch_face" in (by_name.get("sw_com") or {}).get("heatOps", []),
          "sketch_face 应沿调用链归因到 sw_com")
    chain_row = skilltree.usage_for_leaf({"sw_forge_sketch_face": {"count": 5, "last": "2026-12-31 01:00"}},
                                         by_name["sw_com"])
    check((chain_row or {}).get("count") == 5,
          "前几层模块应按归因工具汇总次数：实际 %s" % chain_row)
    blocked_row = skilltree.usage_for_leaf({"sw_com": {"count": 9, "last": ""}},
                                           {"name": "sw_com", "kind": "module", "heatOps": []})
    check(blocked_row is None, "空 heatOps 不应回退到同名 op：%s" % blocked_row)

    tool_leaf_h = next(lf for pkg in data["packages"] for lf in leaves_of(pkg) if lf["kind"] == "tool")
    check("ops" in tool_leaf_h, "工具叶应带 ops 清单（热力按全部 op 求和的口径）")
    # 当前契约里 107 个工具都是一个工具对 1 个 op，多 op 求和是预留口径；这里用合成叶验证逻辑。
    fake_leaf = {"name": "fake_tool", "ops": ["op_a", "op_b", "op_c"]}
    got = skilltree.usage_for_leaf({"op_a": {"count": 2, "last": ""},
                                    "op_b": {"count": 3, "last": "2026-12-31 01:00"},
                                    "op_c": {"count": 5, "last": ""}}, fake_leaf)
    check((got or {}).get("count") == 10, "工具叶频次应按全部 op 求和：实际 %s" % got)
    check((got or {}).get("last") == "2026-12-31 01:00", "求和时应取最近的 last：%s" % got)
    single_tool = str((tool_leaf_h.get("heatOps") or [""])[0]).lower()
    if single_tool:
        got1 = skilltree.usage_for_leaf({single_tool: {"count": 7, "last": ""}}, tool_leaf_h)
        check((got1 or {}).get("count") == 7, "单 op 工具叶的频次应等于该规范工具：%s" % got1)

    canvas_h = skilltree.SkillTreeCanvas()
    canvas_h.resize(1280, 900)
    canvas_h.set_data(data)
    canvas_h.set_heatmap(True)
    pkg_l2 = by_key["L2"]
    all_l2 = [lf for b in pkg_l2["branches"] for lf in b["leaves"]]
    used_l2, total_l2, _sum_l2 = canvas_h._usage_summary(all_l2)
    check(total_l2 == sum(1 for lf in all_l2 if lf.get("heat")),
          "热力分母把无频次叶也算进去了：%s/%s" % (total_l2, len(all_l2)))
    _, total_l0, _ = canvas_h._usage_summary([lf for b in data["packages"][0]["branches"] for lf in b["leaves"]])
    check(total_l0 == sum(1 for lf in by_name.values() if lf.get("kind") == "com" and lf.get("heat")) > 0,
          "L0 COM 名字应参与调用链归因，热力分母=%d" % total_l0)

    # 导图式布局：架构视图层节点 L0 → L1 → SH → L2 → L3 → L4 从左到右依次排开；
    # 层默认收纳（只留层节点，层名 + 规模）；点层节点向右长出分组列，点分组再向右长出叶列。
    canvas = skilltree.SkillTreeCanvas()
    canvas.resize(1280, 900)
    canvas.set_data(data)
    canvas.relayout(force=True)
    check(canvas._layout.get("mode") == "columns", "架构视图应走列式布局：%s"
          % canvas._layout.get("mode"))
    cols = canvas._layout.get("columns") or []
    check([c["pkg"]["key"] for c in cols] == keys, "列顺序不对：%s" % [c["pkg"]["key"] for c in cols])
    xs = [c["rect"].left() for c in cols]
    ys_layer = [c["rect"].top() for c in cols]
    check(all(abs(x - xs[0]) < 1 for x in xs), "未展开的层节点应左对齐：%s" % xs)
    check(all(ys_layer[i] < ys_layer[i + 1] for i in range(len(ys_layer) - 1)),
          "层节点没有在左侧从上到下排列：%s" % ys_layer)
    head_h = skilltree.SkillTreeCanvas.COL_HEAD_H
    check(all(c["collapsed"] for c in cols), "进架构视图时层应默认收纳")
    check(all(not c["branches"] for c in cols), "收纳态不该排分支")
    check(not canvas._leaf_rects, "收纳态不该有叶矩形：%d" % len(canvas._leaf_rects))
    check(all(abs(c["rect"].height() - head_h) < 1 for c in cols),
          "收纳柱高度应等于层头高度：%s" % [round(c["rect"].height(), 1) for c in cols])
    check(canvas.minimumWidth() == 0, "全收纳时宽度不超视口，不该抬 minimumWidth：%d"
          % canvas.minimumWidth())
    check(canvas.height() < 800, "全收纳时画布不该很高：%d" % canvas.height())
    check(canvas.height() <= 540, "全收纳六层应在典型视口高度内完整显示：%d" % canvas.height())
    collapsed_w = canvas.content_width()
    check(collapsed_w <= 1280 + 2, "全收纳时内容宽应压进视口：%d" % collapsed_w)

    # 展开一层（L2）：层节点向右长出分组列；分组默认收着，只有 chip、不排叶。
    canvas._collapsed.discard("L2")
    canvas.relayout(force=True)
    cols2 = {c["pkg"]["key"]: c for c in canvas._layout["columns"]}
    check(bool(cols2["L2"]["branches"]), "展开后 L2 应排出分组列")
    check(not any(b["leaves"] for b in cols2["L2"]["branches"]), "分组默认收纳，不该直接排叶")
    chip = cols2["L2"]["branches"][0]["chip"]
    check(chip.left() > cols2["L2"]["rect"].right() + 8, "分组节点应排在层节点右侧")
    check(abs(cols2["L2"]["rect"].height() - head_h) < 1, "层节点尺寸不该因展开而变化")
    chips_bottom = max(b["chip"].bottom() for b in cols2["L2"]["branches"])
    check(abs(cols2["L3"]["rect"].left() - cols2["L2"]["rect"].left()) < 1,
          "展开 L2 后，下一层仍应与左侧层对齐")
    check(all(abs(cols2[k]["rect"].top() - ys_layer[i]) < 1 for i, k in enumerate(keys)),
          "展开 L2 后左侧层链应原地不动：%s vs %s"
          % ([round(c["rect"].top(), 1) for c in cols2.values()], ys_layer))
    check(cols2["L2"]["branches"][0]["chip"].top() >= cols2["L2"]["rect"].top(),
          "右侧分组列应独立排在层节点右侧，不推动左侧层节点")
    layer_w = canvas.content_width()
    check(layer_w > collapsed_w, "展开一层后内容应变宽：%d → %d" % (collapsed_w, layer_w))
    if layer_w > 1280 + 1:
        check(canvas.minimumWidth() >= layer_w, "内容超视口时 minimumWidth 要跟上：%s vs %d"
              % (canvas.minimumWidth(), layer_w))
    else:
        check(canvas.minimumWidth() == 0, "未超视口时不该抬 minimumWidth：%d" % canvas.minimumWidth())

    # 二级展开：点开一个分组才长叶列，同层其他分组不动；叶排在 chip 右侧。
    gkey = cols2["L2"]["branches"][0]["groupKey"]
    canvas._expanded_groups.add(gkey)
    canvas.relayout(force=True)
    cols2b = {c["pkg"]["key"]: c for c in canvas._layout["columns"]}
    g0 = cols2b["L2"]["branches"][0]
    check(bool(g0["leaves"]), "展开分组后该组应长出叶列")
    check(len(g0["leaves"]) == g0["total"], "展开分组后叶数不对：%d / %d"
          % (len(g0["leaves"]), g0["total"]))
    check(not any(b["leaves"] for b in cols2b["L2"]["branches"][1:]), "同层其他分组不该跟着展开")
    first_leaf = g0["leaves"][0][1]
    check(first_leaf.left() > g0["chip"].right() + 8, "叶应排在分组节点右侧")
    # 悬停/选中叶只重绘叶矩形时，不能因为按分组宽度判定可见性而整块跳过，否则叶会“隐身”。
    probe = QImage(max(10, int(canvas.width())), max(10, int(canvas.height())), QImage.Format_ARGB32)
    probe.fill(QColor("#0B1220"))
    pprobe = QPainter(probe)
    partial_clip = first_leaf.adjusted(-2, -2, 2, 2)
    pprobe.setClipRect(partial_clip.toAlignedRect())
    canvas._paint_columns(pprobe, partial_clip)
    pprobe.end()
    px = QColor(probe.pixel(int(first_leaf.left() + 30), int(first_leaf.center().y())))
    check(px != QColor("#0B1220"), "叶局部重绘被跳过（点开/悬停后叶隐身）")
    max_leaf_bottom = max(r.bottom() for _lf, r in g0["leaves"])
    check(abs(cols2b["L3"]["rect"].top() - ys_layer[4]) < 1,
          "长出叶列后左侧下一层必须原地不动：%s vs %.1f"
          % (round(cols2b["L3"]["rect"].top(), 1), ys_layer[4]))
    check(abs(cols2b["L3"]["rect"].left() - cols2b["L2"]["rect"].left()) < 1,
          "长出叶列后左侧层节点仍应左对齐")
    check(canvas.height() > 400, "长叶列后画布应变高：%d" % canvas.height())
    # 展开的细分分组默认按 2 或 3 列网格铺开，同一组叶块要一屏放得下，不叠在一起。
    check(g0.get("leafCols") in (2, 3), "展开分组叶未分 2/3 列：%s" % g0.get("leafCols"))
    check(g0.get("leafRows", 0) * g0.get("leafCols", 0) >= len(g0["leaves"]),
          "叶网格行列容量不足：%s×%s < %d" % (g0.get("leafRows"), g0.get("leafCols"), len(g0["leaves"])))
    leaf_xs = sorted({round(r.left(), 1) for _lf, r in g0["leaves"]})
    leaf_ys = sorted({round(r.top(), 1) for _lf, r in g0["leaves"]})
    check(len(leaf_xs) == g0.get("leafCols") and len(leaf_ys) == g0.get("leafRows"),
          "叶列数/行数与网格不一致：x=%s y=%s" % (leaf_xs, leaf_ys))
    check(len({(round(r.left(), 1), round(r.top(), 1)) for _lf, r in g0["leaves"]})
          == len(g0["leaves"]), "同组叶矩形发生重叠")
    block_h = max(r.bottom() for _lf, r in g0["leaves"]) - g0["chip"].top()
    check(block_h <= 900 - 24, "展开后的叶块超出一屏高度：%.1f px" % block_h)
    canvas._expanded_groups.clear()
    canvas.relayout(force=True)
    check(not any(b["leaves"] for c in canvas._layout["columns"] for b in c["branches"]),
          "收回去后不该还有叶")

    # 点开分组：左侧层节点保持不动；右侧最小幅度平移，不清空上方已有内容。
    canvas._collapsed.discard("L2")
    canvas._expanded_groups.clear()
    canvas._pan_request = None
    canvas._right_pan_y = 0.0
    canvas.relayout(force=True)
    chip_click = next(c for c in canvas._layout["columns"] if c["pkg"]["key"] == "L2")["branches"][0]["chip"]
    click_key = next(c for c in canvas._layout["columns"] if c["pkg"]["key"] == "L2")["branches"][0]["groupKey"]
    QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, chip_click.center().toPoint())
    cols_after = {c["pkg"]["key"]: c for c in canvas._layout["columns"]}
    clicked_branch = next(b for b in cols_after["L2"]["branches"]
                          if b.get("groupKey") == click_key)
    check(bool(clicked_branch["leaves"]), "点开分组后未长出叶列")
    check(abs(cols_after["L2"]["rect"].top() - ys_layer[3]) < 1.0,
          "右侧平移时左侧层节点必须原地不动：%.1f vs %.1f"
          % (cols_after["L2"]["rect"].top(), ys_layer[3]))
    canvas._expanded_groups.clear()
    canvas._pan_request = None
    canvas._right_pan_y = 0.0
    canvas._collapsed.discard("L2")
    canvas.relayout(force=True)

    # 复现“点开下面的发现上面的没了”：小视口展开 L4 后点最底部 MCP 发现入口，
    # 右侧平移后上方“核心基础”等分组仍应留在视口内，左侧层链原地不动。
    host = QWidget()
    host.resize(1280, 520)
    small = skilltree.SkillTreeCanvas(host)
    small.resize(1280, 520)
    small.set_data(data)
    small.relayout(force=True)
    small_left = [round(c["rect"].top(), 1) for c in small._layout["columns"]]
    l4_rect = next(c["rect"] for c in small._layout["columns"] if c["pkg"]["key"] == "L4")
    QTest.mouseClick(small, Qt.LeftButton, Qt.NoModifier, l4_rect.center().toPoint())
    col_l4 = next(c for c in small._layout["columns"] if c["pkg"]["key"] == "L4")
    mcp = next(b for b in col_l4["branches"] if b["branch"] == "MCP 发现入口")
    QTest.mouseClick(small, Qt.LeftButton, Qt.NoModifier, mcp["chip"].center().toPoint())
    col_l4 = next(c for c in small._layout["columns"] if c["pkg"]["key"] == "L4")
    mcp_after = next(b for b in col_l4["branches"] if b["branch"] == "MCP 发现入口")
    core_after = next(b for b in col_l4["branches"] if b["branch"] == "核心基础")
    check(bool(mcp_after["leaves"]), "MCP 发现入口未展开")
    check(core_after["chip"].top() >= 0 and core_after["chip"].bottom() <= 520,
          "点开底部分组后上方分组被顶没：核心基础 top=%.1f bottom=%.1f"
          % (core_after["chip"].top(), core_after["chip"].bottom()))
    check(mcp_after["chip"].top() >= 0 and max(r.bottom() for _lf, r in mcp_after["leaves"]) <= 520,
          "点开的分组/叶未完整进入视口：chip=%.1f leaf_bottom=%.1f"
          % (mcp_after["chip"].top(), max(r.bottom() for _lf, r in mcp_after["leaves"])))
    check([round(c["rect"].top(), 1) for c in small._layout["columns"]] == small_left,
          "小视口右侧平移时左侧层链动了")
    # 右侧内容高于视口时，滚轮只滚右侧子树，能把上方被顶出的内容滚回来，左侧仍不动。
    small._pan_request = None
    small._right_pan_y = small._pan_range[0]
    small.relayout(force=True)
    pan_low = small._right_pan_y
    ev = QWheelEvent(QPointF(400, 200), QPointF(400, 200), QPoint(0, 0), QPoint(0, 120),
                     Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    small.wheelEvent(ev)
    check(small._right_pan_y > pan_low,
          "滚轮向上未把右侧子树滚回：%.1f → %.1f" % (pan_low, small._right_pan_y))
    check([round(c["rect"].top(), 1) for c in small._layout["columns"]] == small_left,
          "右侧滚轮滚动时左侧层链动了")

    # 再展开一列（SH）并重新打开 L2 首组：两层子树都在右侧，画布高度继续增加，左侧层仍对齐
    height_before_sh = canvas.height()
    l2_gkey = next(c for c in canvas._layout["columns"] if c["pkg"]["key"] == "L2"
                   and c["branches"])["branches"][0]["groupKey"]
    canvas._expanded_groups.add(l2_gkey)
    canvas._collapsed.discard("SH")
    canvas.relayout(force=True)
    two_w = canvas.content_width()
    check(two_w >= layer_w, "两层展开后内容宽不该回退：%d → %d" % (layer_w, two_w))
    check(canvas.height() <= 540, "右侧展开不应把画布撑高：%d → %d"
          % (height_before_sh, canvas.height()))
    cols2 = {c["pkg"]["key"]: c for c in canvas._layout["columns"]}
    check(all(abs(cols2[k]["rect"].top() - ys_layer[i]) < 1 for i, k in enumerate(keys)),
          "展开两层后左侧层链仍应原地不动：%s vs %s"
          % ([round(cols2[k]["rect"].top(), 1) for k in keys], ys_layer))
    l2_first = cols2["L2"]["branches"][0]
    check(len({round(r.left(), 1) for _lf, r in l2_first["leaves"]}) in (2, 3),
          "展开两层后 L2 首组仍应为 2/3 列：%s"
          % {round(r.left(), 1) for _lf, r in l2_first["leaves"]})

    # 展开全部：六层都长出来，画布往右加宽、往下加深，离屏绘制不抛异常。
    canvas.set_collapsed_all(False)
    cols3 = canvas._layout["columns"]
    check(all(c["branches"] for c in cols3), "展开全部后每层都该有分组")
    check(all(b["leaves"] for c in cols3 for b in c["branches"]), "展开全部后每组都该有叶")
    bad_grid = []
    for c in cols3:
        for b in c["branches"]:
            n_leaf = len(b["leaves"])
            if not (b.get("leafCols") in (2, 3) or (n_leaf == 1 and b.get("leafCols") == 1)):
                bad_grid.append("%s/%s leafCols=%s n=%d" % (
                    c["pkg"]["key"], b["branch"], b.get("leafCols"), n_leaf))
            elif max(r.bottom() for _lf, r in b["leaves"]) - b["chip"].top() > 900 - 24:
                bad_grid.append("%s/%s 叶块超一屏" % (c["pkg"]["key"], b["branch"]))
    check(not bad_grid, "全展开时存在非 2/3 列或超一屏分组：%s" % bad_grid[:4])
    check(canvas.height() <= 540, "全展开画布高度也应保持固定，右侧独立滚动：%d" % canvas.height())
    pan_lo, pan_hi = canvas._layout.get("rightPanRange") or (0, 0)
    check(pan_lo < pan_hi, "全展开时右侧子树应具备独立滚动范围：%s" % (canvas._layout.get("rightPanRange"),))
    full_h = canvas.height()
    full_w = canvas.content_width()
    pix = QPixmap(1280, 900)
    pix.fill()
    try:
        canvas.render(pix)
    except Exception as exc:  # noqa: BLE001
        FAILS.append("导图离屏绘制抛异常：%s" % exc)
    canvas.set_collapsed_all(True)
    check(all(c["collapsed"] for c in canvas._layout["columns"]), "折叠全部没生效")
    check(not canvas._expanded_groups, "折叠全部时分组也要收回去")
    check(canvas.height() < 800, "折叠全部后应回到左侧一列层节点：%d" % canvas.height())

    # 点层节点的热区必须是层节点本身（点击=在收纳/展开间切换）
    hit = next((h for h in canvas._hits if h[0] == "pkg" and h[1] == "L0"), None)
    check(hit is not None and abs(hit[2].height() - head_h) < 1, "层节点热区不对：%s" % (hit,))

    # 横向铺开：叶不换行、画布按内容变宽（外层滚动区据此出横向拖动条），高度相应变矮。
    # 列式布局是架构视图专用的，这个开关只管能力包视图，所以用能力包数据验证。
    cap = skilltree.load_tree_data(repo / "contract.json", repo / "package.json")
    base = skilltree.SkillTreeCanvas()
    base.resize(1280, 900)
    base.set_data(cap)
    base.relayout(force=True)
    height = base.height()
    check(height > 1000, "能力包视图画布高度异常（%d），布局没排出来" % height)
    wide = skilltree.SkillTreeCanvas()
    wide.resize(1280, 900)
    wide.set_data(cap)
    wide.set_wide(True)
    wide.relayout(force=True)
    cw = wide.content_width()
    check(cw > 1280, "横向铺开后内容宽度应超过视口：%d" % cw)
    check(wide.minimumWidth() >= int(cw), "minimumWidth 没跟上内容宽度：%s vs %d"
          % (wide.minimumWidth(), cw))
    check(wide.height() <= height, "横向铺开后高度不该变高：%d vs %d" % (wide.height(), height))
    # 同一分支的叶必须排在一行（换行模式才会分行）
    first_pkg = wide._layout["packages"][0]
    if first_pkg["branches"]:
        ys = {round(lr.center().y(), 1) for _lf, lr in first_pkg["branches"][0]["leaves"]}
        check(len(ys) == 1, "横向铺开后同一分组仍有换行：y=%s" % sorted(ys)[:4])
    wide.set_wide(False)
    check(wide.minimumWidth() == 0, "关掉横向铺开后 minimumWidth 应归零：%s" % wide.minimumWidth())
    # 单独跑画布时窗口不会自动缩回视口宽（真实是 QScrollArea 的 widgetResizable 缩回去），这里手动复位再比。
    wide.resize(1280, 900)
    wide.relayout(force=True)
    check(abs(wide.height() - height) <= 2, "关掉横向铺开后应回到换行布局的等高：%d vs %d"
          % (wide.height(), height))

    if FAILS:
        for f in FAILS:
            print("[FAIL]", f)
        return 1
    print("[PASS] 六层 %s · 节点 %d · SH 业务 %d/%d · 覆盖门 0/0/0 · 导图 %d 层（全收纳 %d px / "
          "全展开 %d×%d px）· 能力包画布高 %d px" % (
              " → ".join(keys), total, business, sh_map.BUSINESS_BASELINE,
              len(cols), collapsed_w, full_w, full_h, height))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
