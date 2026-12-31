# -*- coding: utf-8 -*-
"""ForgeDock 已优化指纹扫描（Dock 项目只读工具）回归。"""
from __future__ import annotations

import ast
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APPS = ROOT / "apps" / "forge-dock"
if str(APPS) not in sys.path:
    sys.path.insert(0, str(APPS))

import slim_marks  # noqa: E402

FAILS: list[str] = []


def check(cond, msg):
    if not cond:
        FAILS.append(msg)


def fp_of(src: str, func_name: str) -> str:
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return slim_marks.function_fingerprint(node)
    raise AssertionError("missing function %s" % func_name)


def with_marker(body_src: str, func_name: str, marker: str = "# 2027-01-01 已进行优化 fp=00000000") -> str:
    fp = fp_of(body_src, func_name)
    return body_src.rstrip("\n") + "\n    " + marker.replace("00000000", fp) + "\n\n"


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="slim-marks-test-") as tmp:
        p = Path(tmp) / "sample.py"
        valid = "def ok():\n    return 1\n"
        p.write_text(
            with_marker(valid, "ok")
            + "def mismatch():\n    return 2\n    # 2027-01-01 已进行优化 fp=deadbeef\n"
            + "def not_end():\n    return 3\n    # 2027-01-01 已进行优化 fp=00000000\n    return 4\n"
            + "def bad():\n    return 5\n    # 2027-01-01 已进行优化\n",
            encoding="utf-8",
        )
        text = p.read_text(encoding="utf-8")
        text = text.replace(
            "def not_end():\n    return 3\n    # 2027-01-01 已进行优化 fp=00000000\n    return 4\n",
            "def not_end():\n    return 3\n    " + "# 2027-01-01 已进行优化 fp=" + fp_of(
                "def not_end():\n    return 3\n", "not_end") + "\n    return 4\n",
        )
        p.write_text(text, encoding="utf-8")
        marks = slim_marks.scan_file(p)
        check(marks.get("ok") == "2027-01-01", "正常末尾标记未识别：%s" % marks)
        check(set(marks) == {"ok"}, "失效标记不应出现在 scan_file：%s" % marks)
        detail = slim_marks._inspect_file(p)
        reasons = {row["function"]: row["reason"] for row in detail["invalid"]}
        check(reasons.get("mismatch") == "fingerprint_mismatch", "指纹不匹配原因不对：%s" % reasons)
        check(reasons.get("not_end") == "not_at_end", "非末尾标记原因不对：%s" % reasons)
        check(reasons.get("bad") == "bad_marker", "缺 fp 原因不对：%s" % reasons)

        # 入口 + 委托模块指纹：模块改动/缺失都必须让金框失效，且缓存不能返回旧结果。
        helper = Path(tmp) / "helper_impl.py"
        helper_src = "def run(args):\n    return args\n"
        helper.write_text(helper_src, encoding="utf-8")
        impl_fp = slim_marks.module_fingerprint(ast.parse(helper_src))
        wrapped = Path(tmp) / "wrapped_impl.py"
        wrapped_src = "import helper_impl\n\ndef wrapped(args):\n    return helper_impl.run(args)\n"
        marker = "# 2027-01-01 已进行优化 fp=00000000 impl=helper_impl.py=%s" % impl_fp
        wrapped.write_text(with_marker(wrapped_src, "wrapped", marker), encoding="utf-8")
        detail_impl = slim_marks._inspect_file(wrapped, repo_root=tmp)
        check("wrapped" in detail_impl.get("optimized", {}), "合法委托模块指纹未通过：%s" % detail_impl)
        row = detail_impl.get("optimized", {}).get("wrapped", {})
        check((row.get("impl") or [{}])[0].get("path") == "helper_impl.py", "未记录 impl 信息：%s" % row)

        helper.write_text("def run(args):\n    return 100000\n", encoding="utf-8")
        detail_changed = slim_marks._inspect_file(wrapped, repo_root=tmp)
        bad_rows = {r["function"]: r for r in detail_changed.get("invalid", [])}
        check(bad_rows.get("wrapped", {}).get("reason") == "impl_mismatch",
              "委托模块改动未判 impl_mismatch：%s" % detail_changed)
        check("wrapped" not in slim_marks.scan_file(wrapped, repo_root=tmp),
              "委托模块改动后仍显示已优化")

        missing_marker = marker.replace("impl=helper_impl.py=", "impl=missing_impl.py=")
        wrapped.write_text(with_marker(wrapped_src, "wrapped", missing_marker), encoding="utf-8")
        detail_missing = slim_marks._inspect_file(wrapped, repo_root=tmp)
        bad_rows = {r["function"]: r for r in detail_missing.get("invalid", [])}
        check(bad_rows.get("wrapped", {}).get("reason") == "impl_missing",
              "委托模块缺失未判 impl_missing：%s" % detail_missing)

        bad_marker = marker.replace("impl=helper_impl.py=%s" % impl_fp, "impl=bad-token")
        wrapped.write_text(with_marker(wrapped_src, "wrapped", bad_marker), encoding="utf-8")
        detail_bad = slim_marks._inspect_file(wrapped, repo_root=tmp)
        bad_rows = {r["function"]: r for r in detail_bad.get("invalid", [])}
        check(bad_rows.get("wrapped", {}).get("reason") == "bad_marker",
              "非法 impl 标记未判 bad_marker：%s" % detail_bad)

        # 依赖指纹 + 静态注入检测：父文件 helper 改动必须让 deps 失效；
        # wrapper 引用不存在的父绑定、漏注入、impl 引用未定义全局名都判 dependency_error。
        dep_impl = Path(tmp) / "dep_impl.py"
        dep_impl_src = "def run(args, *, dep):\n    return dep(args)\n"
        dep_impl.write_text(dep_impl_src, encoding="utf-8")
        dep_impl_fp = slim_marks.module_fingerprint(ast.parse(dep_impl_src))
        dep_parent = Path(tmp) / "dep_parent.py"
        parent_src = (
            "import dep_impl\n\n"
            "def _dep(args):\n    return 7\n\n"
            "def dep_wrapped(args):\n    return dep_impl.run(args, dep=_dep)\n"
        )
        base_marker = "# 2027-01-01 已进行优化 fp=00000000 impl=dep_impl.py=%s" % dep_impl_fp
        dep_parent.write_text(with_marker(parent_src, "dep_wrapped", base_marker), encoding="utf-8")
        d1 = slim_marks._inspect_file(dep_parent, repo_root=tmp)
        bad1 = {r["function"]: r for r in d1.get("invalid", [])}
        check(bad1.get("dep_wrapped", {}).get("reason") == "deps_missing",
              "缺 deps 指纹未判 deps_missing：%s" % d1)
        actual_deps = bad1.get("dep_wrapped", {}).get("actualDeps", "")
        check(bool(actual_deps), "deps_missing 未给出 actualDeps：%s" % d1)
        full_marker = base_marker + " deps=" + actual_deps
        dep_parent.write_text(with_marker(parent_src, "dep_wrapped", full_marker), encoding="utf-8")
        d2 = slim_marks._inspect_file(dep_parent, repo_root=tmp)
        opt2 = d2.get("optimized", {}).get("dep_wrapped")
        check(opt2 is not None and opt2.get("deps") == actual_deps and opt2.get("injections") == 1,
              "合法 deps 指纹未通过：%s" % d2)

        parent_changed = parent_src.replace("return 7", "return 8")
        dep_parent.write_text(with_marker(parent_changed, "dep_wrapped", full_marker), encoding="utf-8")
        d3 = slim_marks._inspect_file(dep_parent, repo_root=tmp)
        bad3 = {r["function"]: r for r in d3.get("invalid", [])}
        check(bad3.get("dep_wrapped", {}).get("reason") == "deps_mismatch",
              "父文件 helper 改动未判 deps_mismatch：%s" % d3)

        parent_missing = parent_src.replace("def _dep(args):", "def _other(args):")
        dep_parent.write_text(with_marker(parent_missing, "dep_wrapped", base_marker), encoding="utf-8")
        d4 = slim_marks._inspect_file(dep_parent, repo_root=tmp)
        bad4 = {r["function"]: r for r in d4.get("invalid", [])}
        errs4 = [e.get("reason") for e in bad4.get("dep_wrapped", {}).get("dependencyErrors", [])]
        check(bad4.get("dep_wrapped", {}).get("reason") == "dependency_error"
              and "unresolved_wrapper_dependency" in errs4,
              "wrapper 依赖无法解析未判 dependency_error：%s" % d4)

        parent_omitted = parent_src.replace("dep_impl.run(args, dep=_dep)", "dep_impl.run(args)")
        dep_parent.write_text(with_marker(parent_omitted, "dep_wrapped", base_marker), encoding="utf-8")
        d5 = slim_marks._inspect_file(dep_parent, repo_root=tmp)
        bad5 = {r["function"]: r for r in d5.get("invalid", [])}
        errs5 = [e.get("reason") for e in bad5.get("dep_wrapped", {}).get("dependencyErrors", [])]
        check(bad5.get("dep_wrapped", {}).get("reason") == "dependency_error"
              and "missing_injection" in errs5,
              "wrapper 漏注入未判 dependency_error：%s" % d5)

        bad_impl_src = "def run(args, *, dep):\n    return dep(args) + missing_global\n"
        dep_impl.write_text(bad_impl_src, encoding="utf-8")
        bad_impl_fp = slim_marks.module_fingerprint(ast.parse(bad_impl_src))
        bad_impl_marker = "# 2027-01-01 已进行优化 fp=00000000 impl=dep_impl.py=%s" % bad_impl_fp
        dep_parent.write_text(with_marker(parent_src, "dep_wrapped", bad_impl_marker), encoding="utf-8")
        d6 = slim_marks._inspect_file(dep_parent, repo_root=tmp)
        bad6 = {r["function"]: r for r in d6.get("invalid", [])}
        errs6 = [e.get("reason") for e in bad6.get("dep_wrapped", {}).get("dependencyErrors", [])]
        check(bad6.get("dep_wrapped", {}).get("reason") == "dependency_error"
              and "impl_global_missing" in errs6,
              "impl 引用未定义全局名未判 dependency_error：%s" % d6)

    live = slim_marks.dev_optimized(ROOT)
    check(live.get("ok"), "dev_optimized 实际仓库扫描失败：%s" % live.get("error"))
    rows = {row["function"]: row for row in live.get("optimized") or []}
    names = set(rows)
    check("inspect" in names, "未识别到 inspect 优化标记：%s" % sorted(names))
    check("save" in names, "未识别到 save 优化标记：%s" % sorted(names))
    check("feat_pattern" in names, "未识别到 feat_pattern 优化标记：%s" % sorted(names))
    check("feat_delete" in names, "未识别到 feat_delete 优化标记：%s" % sorted(names))
    check("drawing_dimension" in names, "未识别到 drawing_dimension 优化标记：%s" % sorted(names))
    check((rows.get("feat_pattern", {}).get("impl") or [{}])[0].get("path")
          == "packages/feature/py/pattern_impl.py", "feat_pattern 未带委托模块指纹：%s" % rows.get("feat_pattern"))
    check((rows.get("feat_delete", {}).get("impl") or [{}])[0].get("path")
          == "packages/feature/py/delete_impl.py", "feat_delete 未带委托模块指纹：%s" % rows.get("feat_delete"))
    check(bool(rows.get("view", {}).get("deps")), "view 未带 deps 指纹：%s" % rows.get("view"))
    check(live.get("owner") == "forge-dock", "归属应为 forge-dock：%s" % live.get("owner"))
    check(not live.get("invalid"), "实际仓库存在失效标记：%s" % live.get("invalid"))
    dep_live = slim_marks.check_dependencies(ROOT)
    check(dep_live.get("ok") and dep_live.get("failed") == 0,
          "实际仓库依赖静态检测未通过：%s" % dep_live)

    if FAILS:
        for msg in FAILS:
            print("FAIL:", msg)
        return 1
    print("PASS slim_marks: 4 条边界 + 4 条委托指纹边界 + 6 条依赖指纹/注入边界 + 实际仓库 %d 个已优化"
          % len(live.get("optimized") or []))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
