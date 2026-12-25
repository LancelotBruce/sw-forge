# -*- coding: utf-8 -*-
"""view 未传 path 时默认输出路径与扩展名错误回归（不连 SolidWorks）。

    D:\\Python\\python.exe scripts\\regression_view_default_path.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = str(ROOT / "packages/core/py")
if p not in sys.path:
    sys.path.insert(0, p)

import forge_server  # noqa: E402,F401  # 安装 sw_forge_runtime 别名
import shot  # noqa: E402
import sw_com  # noqa: E402


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def main():
    old_shots_dir = shot.shots_dir
    with tempfile.TemporaryDirectory() as tmp:
        shot.shots_dir = lambda: tmp
        try:
            out, fmt = shot._resolve_out_path("")
            expect(fmt == "png", "空 path 应默认 png")
            expect(os.path.dirname(out) == tmp, "空 path 应落到 shots 目录，实际 %r" % out)
            expect(os.path.basename(out).startswith("look-"), "默认文件名应以 look- 开头")
            expect(out.endswith(".png"), "默认文件应以 .png 结尾")

            out2, fmt2 = shot._resolve_out_path("   ")
            expect(out2.startswith(tmp), "空白 path 也应按未给 path 自动落盘")
            expect(fmt2 == "png", "空白 path 默认 png")

            out3, fmt3 = shot._resolve_out_path(os.path.join(tmp, "x.jpg"))
            expect(fmt3 == "jpg" and out3.endswith("x.jpg"), "jpg 路径应保持原样")

            try:
                shot._resolve_out_path(os.path.join(tmp, "x.bmp"))
            except sw_com.SwError as exc:
                expect("BAD_REQUEST" in str(exc), "不支持的扩展名应报 BAD_REQUEST")
                expect("path=" in str(exc), "报错应带实际路径，方便排查")
            else:
                raise AssertionError("不支持的扩展名应报错")
        finally:
            shot.shots_dir = old_shots_dir
    print("PASS regression_view_default_path: view 空 path 默认落盘 / 扩展名校验")


if __name__ == "__main__":
    main()