# -*- coding: utf-8 -*-
"""file_folder（D6 本地文件夹组织）离线回归：真实目录增删改查 + 校验 + 边界。

用法（不需要 SolidWorks，不连接 COM）：
    D:\\Python\\python.exe scripts\\regression_file_folder_d6.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import ops_files  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expect_error(fn, prefix):
    try:
        fn()
    except sw_com.SwError as exc:
        expect(str(exc).startswith(prefix), f"错误码不符，期望 {prefix}，实际 {exc}")
    else:
        raise AssertionError(f"应抛 {prefix}，实际没报错")


def write(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def main():
    sandbox = tempfile.mkdtemp(prefix="sw_forge_folder_")
    root = os.path.join(sandbox, "work")
    os.makedirs(root, exist_ok=True)
    try:
        # create：多级真实目录 + 已存在幂等 + dryRun
        dry = ops_files.file_folder({"action": "create", "root": root, "path": "设计/零件", "dryRun": True})
        expect(dry["created"] is False and dry["dryRun"] is True, "create dryRun 应只预检")
        expect(not os.path.exists(os.path.join(root, "设计", "零件")), "create dryRun 不应建目录")
        res = ops_files.file_folder({"action": "create", "root": root, "path": "设计\\零件"})
        expect(res["created"] is True and res["path"] == "设计/零件", f"create 异常：{res}")
        expect(os.path.isdir(os.path.join(root, "设计", "零件")), "create 未落真实目录")
        again = ops_files.file_folder({"action": "create", "root": root, "path": "设计/零件"})
        expect(again["created"] is False and again["existed"] is True, f"重复 create 应为已存在：{again}")

        # 路径安全
        expect_error(lambda: ops_files.file_folder({"action": "create", "root": root, "path": "../逃逸"}), "BAD_REQUEST")
        expect_error(lambda: ops_files.file_folder({"action": "create", "root": root, "path": "C:/逃逸"}), "BAD_REQUEST")
        expect_error(lambda: ops_files.file_folder({"action": "create", "root": root, "path": "设计/非法*名"}), "BAD_REQUEST")
        expect_error(lambda: ops_files.file_folder({"action": "list", "root": root, "badKey": 1}), "BAD_REQUEST")

        # 放样文件：默认只统计 CAD 后缀
        write(os.path.join(root, "散件.SLDPRT"), b"root-part")
        write(os.path.join(root, "设计", "a.step"), b"step-a")
        write(os.path.join(root, "设计", "零件", "b.sldprt"), b"part-b")
        write(os.path.join(root, "设计", "零件", "ignore.txt"), b"txt")
        listed = ops_files.file_folder({"action": "list", "root": root})
        by_path = {row["path"]: row for row in listed["folders"]}
        expect(listed["folderCount"] == 2 and not listed["truncated"], f"list 文件夹计数异常：{listed}")
        expect(by_path["设计"]["directFiles"] == 1 and by_path["设计"]["totalFiles"] == 2,
               f"设计 计数异常：{by_path}")
        expect(by_path["设计/零件"]["directFiles"] == 1 and by_path["设计/零件"]["totalFiles"] == 1,
               f"设计/零件 计数异常：{by_path}")
        expect(listed["rootRow"]["directFiles"] == 1 and listed["totalFiles"] == 3,
               f"根目录计数异常：{listed}")
        all_ext = ops_files.file_folder({"action": "list", "root": root, "extensions": ["*"]})
        expect(all_ext["totalFiles"] == 4, f"extensions=* 应统计 txt：{all_ext['totalFiles']}")
        scoped = ops_files.file_folder({"action": "list", "root": root, "path": "设计"})
        expect(scoped["totalFiles"] == 2 and scoped["folderCount"] == 1
               and scoped["folders"][0]["path"] == "零件",
               f"list path 子目录计数异常：{scoped}")

        # rename：真实目录移动、文件内容不变、目标已存在/父目录缺失/移入自身拒绝
        rdry = ops_files.file_folder({"action": "rename", "root": root, "path": "设计/零件", "to": "设计/组件", "dryRun": True})
        expect(rdry["renamed"] is False and os.path.isdir(os.path.join(root, "设计", "零件")), "rename dryRun 不应动目录")
        rres = ops_files.file_folder({"action": "rename", "root": root, "path": "设计/零件", "to": "设计/组件"})
        expect(rres["renamed"] is True, f"rename 失败：{rres}")
        expect(not os.path.exists(os.path.join(root, "设计", "零件")), "rename 后旧目录仍存在")
        bpath = os.path.join(root, "设计", "组件", "b.sldprt")
        expect(open(bpath, "rb").read() == b"part-b", "rename 不应改动目录内文件内容")
        expect_error(lambda: ops_files.file_folder({"action": "rename", "root": root, "path": "设计/组件", "to": "设计"}),
                     "DIR_EXISTS")
        expect_error(lambda: ops_files.file_folder({"action": "rename", "root": root, "path": "设计/组件", "to": "新父/组件"}),
                     "DIR_NOT_FOUND")
        expect_error(lambda: ops_files.file_folder({"action": "rename", "root": root, "path": "设计", "to": "设计/子/深"}),
                     "BAD_REQUEST")
        expect_error(lambda: ops_files.file_folder({"action": "rename", "root": root, "path": "不存在", "to": "x"}),
                     "DIR_NOT_FOUND")

        # delete：非空拒绝并列出内容；空目录可删；dryRun 不动
        expect_error(lambda: ops_files.file_folder({"action": "delete", "root": root, "path": "设计/组件"}),
                     "DIR_NOT_EMPTY")
        ops_files.file_folder({"action": "create", "root": root, "path": "空/待删"})
        d_dry = ops_files.file_folder({"action": "delete", "root": root, "path": "空/待删", "dryRun": True})
        expect(d_dry["deleted"] is False and os.path.isdir(os.path.join(root, "空", "待删")), "delete dryRun 不应删除")
        d_res = ops_files.file_folder({"action": "delete", "root": root, "path": "空/待删"})
        expect(d_res["deleted"] is True and not os.path.exists(os.path.join(root, "空", "待删")), f"delete 失败：{d_res}")
        expect(os.path.isdir(os.path.join(root, "空")), "delete 不应连带删父目录")
        expect_error(lambda: ops_files.file_folder({"action": "delete", "root": root, "path": ""}), "BAD_REQUEST")
        expect_error(lambda: ops_files.file_folder({"action": "list", "root": root, "path": "不存在"}), "DIR_NOT_FOUND")
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)

    print("PASS: file_folder D6 离线回归（create/list/rename/delete/路径安全/计数）")


if __name__ == "__main__":
    main()