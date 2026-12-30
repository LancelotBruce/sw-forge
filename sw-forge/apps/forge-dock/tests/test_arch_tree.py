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

from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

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

    # 频次热力在架构视图的适用面：只有 op 叶与工具叶吃调用次数（usagestats 记的是 op 名），
    # COM 名字 / 模块文件 / 契约段必须标 heat=False，既不涂色也不进分母。
    kinds = {}
    for pkg in data["packages"]:
        for lf in leaves_of(pkg):
            kinds.setdefault(lf["kind"], set()).add(bool(lf.get("heat")))
    check(kinds.get("com") == {False}, "COM 叶不该参与热力：%s" % kinds.get("com"))
    check(kinds.get("module") == {False}, "模块叶不该参与热力：%s" % kinds.get("module"))
    check(kinds.get("segment") == {False}, "契约段不该参与热力：%s" % kinds.get("segment"))
    check(kinds.get("op") == {True}, "op 叶应参与热力：%s" % kinds.get("op"))
    check(kinds.get("tool") == {True}, "工具叶应参与热力：%s" % kinds.get("tool"))

    tool_leaf_h = next(lf for pkg in data["packages"] for lf in leaves_of(pkg) if lf["kind"] == "tool")
    check("ops" in tool_leaf_h, "工具叶应带 ops 清单（热力按全部 op 求和的口径）")
    # 当前契约里 107 个工具都是一个工具对 1 个 op，多 op 求和是预留口径；这里用合成叶验证逻辑。
    fake_leaf = {"name": "fake_tool", "ops": ["op_a", "op_b", "op_c"]}
    got = skilltree.usage_for_leaf({"op_a": {"count": 2, "last": ""},
                                    "op_b": {"count": 3, "last": "2026-12-31 01:00"},
                                    "op_c": {"count": 5, "last": ""}}, fake_leaf)
    check((got or {}).get("count") == 10, "工具叶频次应按全部 op 求和：实际 %s" % got)
    check((got or {}).get("last") == "2026-12-31 01:00", "求和时应取最近的 last：%s" % got)
    single_op = str((tool_leaf_h.get("ops") or [""])[0]).lower()
    if single_op:
        got1 = skilltree.usage_for_leaf({single_op: {"count": 7, "last": ""}}, tool_leaf_h)
        check((got1 or {}).get("count") == 7, "单 op 工具叶的频次应等于该 op：%s" % got1)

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
    check(total_l0 == 0, "L0 全是 COM 名字，热力分母必须为 0，实际 %d" % total_l0)

    canvas = skilltree.SkillTreeCanvas()
    canvas.resize(1280, 900)
    canvas.set_data(data)
    canvas.relayout(force=True)
    height = canvas.height()
    check(height > 1000, "画布高度异常（%d），布局没排出来" % height)
    pix = QPixmap(1280, 900)
    pix.fill()
    try:
        canvas.render(pix)
    except Exception as exc:  # noqa: BLE001
        FAILS.append("离屏绘制抛异常：%s" % exc)

    # 横向铺开：叶不换行、画布按内容变宽（外层滚动区据此出横向拖动条），高度相应变矮。
    wide = skilltree.SkillTreeCanvas()
    wide.resize(1280, 900)
    wide.set_data(data)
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
    print("[PASS] 六层 %s · 节点 %d · SH 业务 %d/%d · 覆盖门 0/0/0 · 画布高 %d px" % (
        " → ".join(keys), total, business, sh_map.BUSINESS_BASELINE, height))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
