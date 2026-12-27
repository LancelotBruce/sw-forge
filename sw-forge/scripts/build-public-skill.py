#!/usr/bin/env python3
"""从 docs/skills/sw-forge 与随包源码生成对外分发的脱敏 skill 包。

用途：给公开技能市场（如 Agensi）上传的 zip；买家侧拿到 SKILL.md + references/，
以及可审查、可本地安装的本地桥与服务端源码（不含 ForgeDock 客户端）。
- 文档源仍是 docs/skills/sw-forge/SKILL.md 与 references/*.md（本脚本不改源文件）；
- 源码从 packages/*/py、tools/sw-forge-bridge、scripts/install.ps1 与必要的随包数据复制，
  不联网下载，也不依赖仓库以外的文件；
- NOTES-internals.md 永不进包；
- 每条改写都是精确子串替换：源文件对应行变了而这里没跟上 -> 直接 ValueError，避免发出旧副本或带内部信息的副本；
- 产出后再对全部文件做一遍禁用词扫描（内部宿主名、本机盘符、个人邮箱等），命中即失败。

用法：
  python scripts/build-public-skill.py               # 生成 dist/sw-forge-skill/ 与 dist/sw-forge-skill.zip
  python scripts/build-public-skill.py -o out.zip    # 指定 zip 输出路径（同目录同时落 staging 目录）
  python scripts/build-public-skill.py --check       # 只校验锚点与脱敏扫描，不落盘
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "docs" / "skills" / "sw-forge"

# 进包的文档文件（显式列出；NOTES-internals.md 永不进包）
INCLUDE = [
    "SKILL.md",
    "references/com-quirks.md",
    "references/delivery-verify.md",
    "references/drawing.md",
    "references/feature-edit.md",
    "references/sketch-datum.md",
    "references/troubleshooting.md",
]

# 随 skill 包附带、供买家审查并在本机安装的源码与必要数据（仓库根为前缀）
SOURCE_FIXED = [
    "scripts/install.ps1",
    "tools/sw-forge-bridge/swd.py",
    "tools/sw-forge-bridge/sw.ps1",
    "tools/sw-forge-bridge/sw.cmd",
]
SOURCE_GLOBS = [
    "packages/*/py/*.py",
    "packages/*/py/**/*.py",
    "packages/analysis/py/dfm/profiles/*.json",
    "packages/analysis/py/dfm/rules/*.json",
    "packages/core/library/**/*",
]
SOURCE_OPTIONAL = [
    "docs/api-index.json",
]
SOURCE_EXCLUDE_PARTS = ("__pycache__",)
SOURCE_EXCLUDE_SUFFIXES = (".pyc", ".pyo")

# ---------------------------------------------------------------- 精确改写表
# file -> [(old, new, expected_count), ...]；old 必须原文命中，否则构建报错。
NEW_DESCRIPTION = (
    'description: "sw-forge is a SolidWorks 2025 automation skill package for AI agents on '
    "Windows, including the local Python bridge and server source. It drives SolidWorks on the "
    "same machine through MCP or a loopback HTTP bridge: sketching, parts, features, surfaces, "
    "sheet metal, parameters, assemblies, drawings and BOM, DFM checks, and STL/STEP/PDF/DXF/DWG "
    "export. It runs locally over COM and 127.0.0.1 and does not download remote code. Requires "
    "SolidWorks 2025, Windows 10/11 x64, Python 3.9+ with pywin32, and a writable "
    "install directory. 中文：sw-forge 是基于 SolidWorks 2025 的本地自动化技能包，随包附带本地桥与"
    "服务端 Python 源码；通过 MCP 或回环 HTTP 桥驱动本机 SolidWorks，完成建模、装配、出图与校验。"
    "代码仅在本机运行，通过本机 COM 与 127.0.0.1 通信，不下载远程代码。前置：Windows 10/11 x64、"
    'SolidWorks 2025、Python 3.9+ 与 pywin32、可写安装目录。"'
)

REQUIREMENTS_SECTION = """

## 安装与前置（Requirements）

- **操作系统**：Windows 10/11（x64）。
- **SolidWorks**：本机已安装并能手动打开零件的 SolidWorks 2025。
- **Python**：3.9 及以上，安装 `pywin32`（`python -m pip install pywin32`，`import win32com.client` 通过）。
- **SolidWorks 数据**：Toolbox 标准件库可用（异形孔向导与标准件查表依赖）。
- **权限**：当前用户可写技能包解压目录与数据目录（默认 `%APPDATA%\\sw-forge`、`%LOCALAPPDATA%\\sw-forge`）。
- **本地桥与服务端源码**：已随本技能包附带（`scripts/`、`tools/sw-forge-bridge/`、`packages/`），无需访问 GitHub 或下载远程脚本。在技能包根目录执行本地安装器：

  ```powershell
  pwsh -NoProfile -File scripts\\install.ps1 -NoSkill
  ```

  安装器会写配置、生成启动器并启动本地桥做自检。

- **接入 agent**：MCP 入口为 `packages\\core\\py\\forge_mcp.py`（STDIO）；或本地 HTTP 桥 `http://127.0.0.1:47901`（`sw health` 自检）。
- **验证**：`sw status '{}'` 返回 SolidWorks 运行中即可开工。
"""

GLOBAL_SERIAL_OLD = (
    r'''1. **全局串行**：一把锁，别并发提交（SW 单实例，选中态全局）。这个 SW 不只你在用：面板、宿主、别的会话也会发 `status`/`capture`，会改活动文档、也会让你排到 `BUSY`，不是桥故障。'''
)
GLOBAL_SERIAL_NEW = (
    r'''1. **全局串行**：一把锁，别并发提交（SW 单实例，选中态全局）。同一台机器上的其他会话或工具也可能发 `status`/`capture`，会改活动文档、也会让你排到 `BUSY`，不是桥故障。'''
)

RELOAD_OLD = (
    r'''8. **改代码后**：改 `packages\core\py\*.py` → `POST /reload`（或 `sw.ps1 -Reload`），下一次 op 自动重建子进程。**改桥本体 `tools\sw-forge-bridge\swd.py` 不归 reload 管**，必须 `sw.ps1 -Down` 再 `-Up`。`reload` 前看 `health.op.name`：有 job 在跑会回 409，不要 force、不要连发。reload 后先跑 `pwsh -NoProfile -File scripts\golden-regression.ps1`（六条链约 25 s），PASS 再继续。新 op 往 `ops_*.py` 加 `@op` 后跑 `python scripts\contract.py --sync`（`--check` 应回 OK）。细则见 `references/com-quirks.md`。'''
)
RELOAD_NEW = (
    r'''8. **重载与改代码后**：调 `POST /reload`（或 `sw.ps1 -Reload`）让下一次 op 自动重建子进程；**改桥本体 `tools\sw-forge-bridge\swd.py` 不归 reload 管**，必须 `sw.ps1 -Down` 再 `-Up`。`reload` 前看 `health.op.name`：有 job 在跑会回 409，不要 force、不要连发。细则见 `references/com-quirks.md`。'''
)

TRANSFORMS: dict[str, list[tuple[str, str, int]]] = {
    "SKILL.md": [
        (
            r'''description: 通过本地 MCP 连接器或本地 HTTP 桥驱动 SolidWorks 2025（建模、草图（含转换实体引用/等距）、特征、倒角、圆角、滚花、阵列、镜像、特征树核验、曲面、钣金、参数化、工程图、装配与配合、BOM、干涉、DFM、STL/STEP/IGES/Parasolid/ACIS/PDF/DXF·DWG/eDrawings/图片/原生副本导出、批量与多配置导出、轻量 Pack&Go、四视图看板、参考图对比）。用户要求实际用 SolidWorks 建模/出图/修改模型/检查模型，或查看 SW 当前文档状态时使用。首选 MCP 的 sw_* 工具；连接器没装才走 HTTP 桥。不含 DSH 插件安装与 SW 软件安装破解。''',
            NEW_DESCRIPTION,
            1,
        ),
        (
            r'''；ForgeDock 特征树读取 `doc_tree`；''',
            r'''；特征树只读读取 `doc_tree`；''',
            1,
        ),
        ("# sw-forge（豆包侧使用手册）", "# sw-forge（SolidWorks 2025 自动化技能）", 1),
        (
            r'''> 建模规范（条 1–13）见下文，本文件同时讲工具怎么用。''',
            r'''> 本技能包内含本地桥与服务端 Python 源码，直接从包内文件安装运行，不下载远程代码；仅通过本机 COM 与 127.0.0.1 回环通信。建模规范（条 1–13）见下文；前置与环境见文末「安装与前置」。''',
            1,
        ),
        (
            r'''> 日志边界：实时监控/告警由 ForgeDock 客户端负责；Agent 不持续轮询，只在失败或需历史证据时按需查一次（`health_check` / `journal` / `GET /log?n=50`）。''',
            r'''> 日志边界：Agent 不持续轮询，只在失败或需历史证据时按需查一次（`health_check` / `journal` / `GET /log?n=50`）。''',
            1,
        ),
        ("### 首选：豆包自定义连接器（MCP）", "### 首选：本地 MCP 连接器（STDIO）", 1),
        (
            r'''- 同时只许一个实例碰 SW：第二个回 `INSTANCE_BUSY` → 连接器页「重新启动」；仍报清 `%TEMP%\sw_forge_mcp.lock` 的遗留 `python forge_mcp.py`。连接器页按钮不刷新是客户端怪癖。完整 PowerShell 示例与桥异常处理见 `references/com-quirks.md`。''',
            r'''- 同时只许一个实例碰 SW：第二个回 `INSTANCE_BUSY` → 重启你的 MCP 客户端会话；仍报清 `%TEMP%\sw_forge_mcp.lock` 的遗留 `python forge_mcp.py`。完整 PowerShell 示例与桥异常处理见 `references/com-quirks.md`。''',
            1,
        ),
        (GLOBAL_SERIAL_OLD, GLOBAL_SERIAL_NEW, 1),
        (RELOAD_OLD, RELOAD_NEW, 1),
    ],
    "references/com-quirks.md": [
        ("### 首选：豆包自定义连接器（MCP）", "### 首选：本地 MCP 连接器（STDIO）", 1),
        (
            r'''- 同时只许一个实例碰 SW：第二个回 `INSTANCE_BUSY` → 连接器页「重新启动」，别再开一个；仍报就清掉 `%TEMP%\sw_forge_mcp.lock` 里遗留的 `python forge_mcp.py` 再重启。''',
            r'''- 同时只许一个实例碰 SW：第二个回 `INSTANCE_BUSY` → 重启你的 MCP 客户端会话，别再开一个；仍报就清掉 `%TEMP%\sw_forge_mcp.lock` 里遗留的 `python forge_mcp.py` 再重启。''',
            1,
        ),
        (
            r'''- 连接器页按钮点了不刷新、红标「运行失败」是客户端怪癖：请求其实已发出，点「重新启动」即恢复。''',
            r'''- MCP 客户端显示「运行失败」或按钮不刷新时，重启客户端会话即可恢复。''',
            1,
        ),
        (r'''"path":"E:\\Temp\\v.png"''', r'''"path":"C:\\Temp\\v.png"''', 1),
        (
            r'''1. **全局串行**：一把锁，别并发提交（SW 单实例，选中态全局，并发会让圆角加错边）。这个 SW 不只你在用：面板、宿主、别的会话都会发 `status`/`capture`，会改活动文档、也会让你排到 `BUSY`，不是桥故障。''',
            r'''1. **全局串行**：一把锁，别并发提交（SW 单实例，选中态全局，并发会让圆角加错边）。同一台机器上的其他会话或工具也可能发 `status`/`capture`，会改活动文档、也会让你排到 `BUSY`，不是桥故障。''',
            1,
        ),
        (
            r'''8. **改代码后**：改 `packages\core\py\*.py` → `POST /reload`（或 `sw.ps1 -Reload`），下一次 op 自动重建子进程。**改桥本体 `tools\sw-forge-bridge\swd.py` 不归 reload 管**，必须 `sw.ps1 -Down` 再 `-Up`。`reload` 前看 `health.op.name`：有 job 在跑会回 409，不要 force、不要连发。reload 后先跑 `pwsh -NoProfile -File scripts\golden-regression.ps1`（六条链约 25 s），PASS 再继续。stderr 落 `$SW_FORGE_WORK\logs\sw-bridge-stderr.log`；桥层事件 `journal source=bridge`。新 op 往 `ops_*.py` 加 `@op` 函数，`/ops` 自动扫出；加完跑 `python scripts\contract.py --sync` 同步计数（`--check` 应回 OK）。''',
            r'''8. **重载与改代码后**：改 `packages\core\py\*.py` → `POST /reload`（或 `sw.ps1 -Reload`），下一次 op 自动重建子进程。**改桥本体 `tools\sw-forge-bridge\swd.py` 不归 reload 管**，必须 `sw.ps1 -Down` 再 `-Up`。`reload` 前看 `health.op.name`：有 job 在跑会回 409，不要 force、不要连发。stderr 落 `$SW_FORGE_WORK\logs\sw-bridge-stderr.log`；桥层事件 `journal source=bridge`。新 op 往 `ops_*.py` 加 `@op` 函数，`/ops` 自动扫出；加完跑 `python scripts\contract.py --sync` 同步计数（`--check` 应回 OK）。''',
            1,
        ),
    ],
    "references/troubleshooting.md": [
        (
            r'''- **日志只按需查**：实时监控/告警由 ForgeDock 客户端负责；Agent 不持续轮询、不另起后台监控，只在失败/超时或需要历史证据时查一次 `GET /log?n=50` / `journal` / `health_check`。''',
            r'''- **日志只按需查**：Agent 不持续轮询、不另起后台监控，只在失败/超时或需要历史证据时查一次 `GET /log?n=50` / `journal` / `health_check`。''',
            1,
        ),
        (
            r'''收件人硬编码为 `BUG_MAIL_TO_DEFAULT`（当前 `lancelotbruce@users.noreply.github.com`，本机可用配置 `bug_mail_to` 或测试环境变量 `SW_FORGE_BUG_MAIL_TO` 覆盖，**工具入参不接受收件人**）。''',
            r'''收件人固定走配置 `bug_mail_to`（环境变量 `SW_FORGE_BUG_MAIL_TO` 可覆盖，**工具入参不接受收件人**）。''',
            1,
        ),
    ],
}

# ---------------------------------------------------------------- 随包源码改写
# 源码随包提交审核，注释/示例里的内部项目名、个人邮箱与开发机路径要脱敏；
# 只改注释、文档字符串、示例与默认收件人，不改运行逻辑。
SOURCE_REPLACEMENTS: list[tuple[str, str]] = [
    (
        r'''[string]$SkillTarget = "$env:USERPROFILE\Doubao\skills\sw-forge",''',
        r'''[string]$SkillTarget = '', ''',
    ),
    (
        r'''#   5) 同步 SKILL.md 到豆包技能目录（-NoSkill 跳过）''',
        r'''#   5) 同步 SKILL.md 到指定技能目录（-NoSkill 跳过）''',
    ),
    (
        r'''    ForgeDock 的左侧特征树用它；和 inspect 分开是为了避免 inspect 的几何快照''',
        r'''    特征树界面读取用它；和 inspect 分开是为了避免 inspect 的几何快照''',
    ),
    (
        r'''BUG_MAIL_TO_DEFAULT = "lancelotbruce@users.noreply.github.com"''',
        r'''BUG_MAIL_TO_DEFAULT = ""''',
    ),
    (
        r'''sw_forge 本地常驻桥（豆包侧用）''',
        r'''sw_forge 本地常驻桥''',
    ),
    (
        r'''forge_server.py 是 DSH 的 stdio 子进程''',
        r'''forge_server.py 是桌面端框架的 stdio 子进程''',
    ),
    (
        r'''豆包那边每调一次就新起一个 python + 连一次 COM''',
        r'''客户端每调一次就新起一个 python + 连一次 COM''',
    ),
    (
        r'''# 来源：上游 DSH-SW-and-CAD 的 mode_gate.py progress_stalled（事故 2026-10-30 四工位''',
        r'''# 来源：上游参考项目的 mode_gate.py progress_stalled（事故 2026-10-30 四工位''',
    ),
    (
        r'''"""forge_mcp —— 把 sw-forge 的全部 op 包成 MCP 工具，给豆包电脑版''',
        r'''"""forge_mcp —— 把 sw-forge 的全部 op 包成 MCP 工具，给支持 MCP 的 AI 客户端''',
    ),
    (
        r'''DSH 插件那套桥寄生在 dsh-tailcat-host 里，豆包每开一个会话都得先找到''',
        r'''旧版桌面端框架的桥寄生在外部进程里，客户端每开一个会话都得先找到''',
    ),
    (
        r'''脚本、静默把宿主拉起来。豆包电脑版支持本地自定义连接器（MCP），''',
        r'''脚本、静默把桥拉起来。支持本地自定义连接器（MCP）的客户端，''',
    ),
    (
        r'''不需要端口、不需要开机自启、不需要 DSH 宿主。''',
        r'''不需要端口、不需要开机自启、不需要额外的运行框架。''',
    ),
    (
        r'''在豆包连接器页把这一个「重启」即可，别同时开两个。''',
        r'''在 MCP 客户端里把这一个「重启」即可，别同时开两个。''',
    ),
    (
        r'''DSH，收益不抵成本。''',
        r'''旧版桌面端框架，收益不抵成本。''',
    ),
    (
        r'''DSH 会话''',
        r'''旧版桌面端框架会话''',
    ),
    (
        r'''D:\\Python\\python.exe''',
        r'''python.exe''',
    ),
    (
        r'''D:\\x''',
        r'''C:\\Temp\\x''',
    ),
    (
        r'''D:\\solidworks2024\\SOLIDWORKS\\''',
        r'''<SolidWorks install>\\SOLIDWORKS\\''',
    ),
    (
        r'''#   pwsh -NoProfile -File scripts\install.ps1 -WorkDir D:\data\sw-forge -Python C:\Python312\python.exe''',
        r'''#   pwsh -NoProfile -File scripts\install.ps1 -WorkDir C:\Temp\data\sw-forge -Python python.exe''',
    ),
    (
        r'''D:\\Python''',
        r'''Python''',
    ),
    (
        r'''D:\DevTools\blender''',
        r'''C:\Temp\Tools\blender''',
    ),
    (
        r'''D:\blender''',
        r'''C:\Temp\blender''',
    ),
    (
        r'''D:/data/sw-forge''',
        r'''C:/Temp/data/sw-forge''',
    ),
    (
        r'''"E:\\SW Forge\\work\\out\\xxx.SLDPRT），或用 modelDirs 指定搜索目录。"''',
        r'''"C:/Temp/work/out/xxx.SLDPRT），或用 modelDirs 指定搜索目录。"''',
    ),
    (
        r'''{exportDxf:"D:\\out\\flat.dxf", overwrite?, includeBendLines?,''',
        r'''{exportDxf:"C:/Temp/out/flat.dxf", overwrite?, includeBendLines?,''',
    ),
    (r'''宿主''', r'''外部框架'''),
    (r'''豆包''', r'''客户端'''),
    (r'''DSH''', r'''外部框架'''),
]


def build_source_files() -> dict[str, bytes]:
    """收集随包源码与必要数据（保留仓库相对路径，便于 install.ps1 与桥自定位）。"""
    rels: list[str] = []
    for rel in SOURCE_FIXED:
        if not (REPO / rel).is_file():
            raise ValueError(f"缺少随包源码：{rel}")
        rels.append(rel)
    for pattern in SOURCE_GLOBS:
        for p in sorted(REPO.glob(pattern)):
            if p.is_file():
                rels.append(p.relative_to(REPO).as_posix())
    for rel in SOURCE_OPTIONAL:
        if (REPO / rel).is_file():
            rels.append(rel)

    out: dict[str, bytes] = {}
    for rel in sorted(set(rels)):
        if any(part in SOURCE_EXCLUDE_PARTS for part in Path(rel).parts):
            continue
        if rel.endswith(SOURCE_EXCLUDE_SUFFIXES):
            continue
        raw = (REPO / rel).read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            out[rel] = raw
            continue
        if rel.startswith(("scripts/", "tools/", "packages/")) and rel.endswith((".py", ".ps1", ".cmd")):
            for old, new in SOURCE_REPLACEMENTS:
                text = text.replace(old, new)
        out[rel] = text.replace("\r\n", "\n").encode("utf-8")
    return out


# ---------------------------------------------------------------- 脱敏扫描
FORBIDDEN: list[tuple[str, str]] = [
    (r"豆包", "内部宿主名"),
    (r"DSH", "内部宿主名"),
    (r"dsh-sw-forge", "内部仓库名"),
    (r"ForgeDock|forge-dock|forge_dock", "被排除的客户端名"),
    (r"宿主", "内部宿主名"),
    (r"面板、", "内部界面指代"),
    (r"NOTES-internals", "内部文档引用"),
    (r"(?<![A-Za-z%])[A-Za-z]:[\\/]", "绝对盘符路径（示例只允许 C:\\Temp\\v.png）"),
    (r"%USERPROFILE%\\Doubao", "个人技能安装路径"),
    (r"lancelotbruce@", "个人邮箱"),
    (r"QQAgent|大肥鱼|QQ\d{5,}", "个人/内部项目标识"),
    (r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}", "邮箱地址"),
]
# 允许保留的公开仓库地址（含 GitHub 用户名，已是公开信息）
ALLOWED_LANCELOT = (
    "github.com/LancelotBruce/sw-forge",
    "raw.githubusercontent.com/LancelotBruce/sw-forge",
)


def apply_transforms(name: str, text: str) -> str:
    for old, new, expected in TRANSFORMS.get(name, []):
        got = text.count(old)
        if got != expected:
            raise ValueError(
                f"[{name}] 改写锚点失配：期望命中 {expected} 次，实际 {got} 次；"
                f"源文件已变化，请更新 build-public-skill.py 的改写表。\n锚点开头：{old[:80]!r}"
            )
        text = text.replace(old, new)
    if name == "SKILL.md":
        if not text.endswith("\n"):
            text += "\n"
        text = text.rstrip("\n") + "\n" + REQUIREMENTS_SECTION
    return text


ALLOWED_SYSTEM_PATHS = (
    r"C:\Temp",
    r"C:/Temp",
    r"C:\ProgramData",
    r"C:\Program Files\SOLIDWORKS Corp",
    r"C:\Program Files\Blender Foundation",
    r"C:\Program Files\Blender",
    r"C:\Program Files\Steam",
    r"C:\Windows\Fonts",
    r"C:\Users\Public\Documents\SOLIDWORKS",
)


def scan(name: str, text: str) -> list[str]:
    problems: list[str] = []
    is_source = name.startswith(("packages/", "scripts/", "tools/"))
    # 公开标准路径/临时示例路径不算泄漏；等长或删前做占位，行号误差仅影响提示
    probe = text
    for ok in (
        r'"path":"C:\\Temp\\v.png"',
        r"C:\\Temp\\x",
        r"C:\\ProgramData\\SOLIDWORKS",
        r"C:\\Users\\Public\\Documents\\SOLIDWORKS",
    ):
        probe = probe.replace(ok, "")
    for pat, why in FORBIDDEN:
        if is_source and why == "邮箱地址":
            # 源码里的 SolidWorks 特征语法也带 @（如 LimitAngle1@装配.Assembly），
            # 个人邮箱由 lancelotbruce@ 专项规则检查；第三方 NOTICE 的邮箱不做误报。
            continue
        for m in re.finditer(pat, probe):
            if why.startswith("绝对盘符路径"):
                segment = probe[m.start():m.start() + 96]
                if any(segment.startswith(p) for p in ALLOWED_SYSTEM_PATHS):
                    continue
            line_no = probe.count("\n", 0, m.start()) + 1
            problems.append(f"{name}:{line_no} 命中「{m.group(0)}」（{why}）")
    stripped = text
    for ok in ALLOWED_LANCELOT:
        stripped = stripped.replace(ok, "")
    for m in re.finditer(r"Lancelot|Bruce", stripped):
        line_no = text.count("\n", 0, m.start()) + 1
        problems.append(f"{name}:{line_no} 命中「{m.group(0)}」（个人标识）")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="生成对外分发的脱敏 skill 包")
    ap.add_argument("-o", "--out", default=str(REPO / "dist" / "sw-forge-skill.zip"), help="zip 输出路径")
    ap.add_argument("--check", action="store_true", help="只校验，不写文件")
    args = ap.parse_args()

    out_zip = Path(args.out).resolve()
    staging = out_zip.with_suffix("")

    outputs: dict[str, bytes] = {}
    texts: dict[str, str] = {}
    for rel in INCLUDE:
        src = SRC / rel
        if not src.is_file():
            print(f"缺少源文件：{src}", file=sys.stderr)
            return 2
        raw = src.read_bytes().decode("utf-8")
        if "\r\n" in raw or raw.startswith("\ufeff"):
            print(f"源文件出现 CRLF/BOM：{rel}", file=sys.stderr)
            return 2
        text = apply_transforms(rel, raw)
        texts[rel] = text
        outputs[rel] = text.encode("utf-8")

    for rel, data in build_source_files().items():
        if rel in outputs:
            raise ValueError(f"重复的包内路径：{rel}")
        outputs[rel] = data
        try:
            texts[rel] = data.decode("utf-8")
        except UnicodeDecodeError:
            pass

    # 结构校验：SKILL.md frontmatter
    skill = texts["SKILL.md"]
    m = re.match(r"^---\n(.*?)\n---\n", skill, re.S)
    if not m:
        print("SKILL.md 缺 frontmatter", file=sys.stderr)
        return 2
    fm = m.group(1)
    if not re.search(r"^name:\s*sw-forge\s*$", fm, re.M):
        print("frontmatter name 不是 sw-forge", file=sys.stderr)
        return 2
    dm = re.search(r'^description:\s*"(.*)"\s*$', fm, re.M | re.S)
    if not dm:
        print("frontmatter description 缺失或格式不符", file=sys.stderr)
        return 2
    desc_len = len(dm.group(1))
    if desc_len > 1024:
        print(f"description 过长：{desc_len} > 1024", file=sys.stderr)
        return 2

    problems: list[str] = []
    for rel, text in texts.items():
        problems += scan(rel, text)
    if problems:
        print("脱敏扫描未通过：", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        return 1

    total_bytes = sum(len(b) for b in outputs.values())
    print(f"文件数：{len(outputs)}；description 长度：{desc_len}；未压缩大小：{total_bytes} B")
    for rel in INCLUDE:
        print(f"  {rel}  {len(outputs[rel])} B")
    print(f"  随包源码/数据：{len(outputs) - len(INCLUDE)} 个文件")
    if args.check:
        print("校验通过（--check，不落盘）")
        return 0

    if staging.exists():
        for p in sorted(staging.rglob("*"), reverse=True):
            p.unlink() if p.is_file() else p.rmdir()
        staging.rmdir()
    for rel, data in outputs.items():
        dst = staging / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in sorted(outputs):
            zi = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, outputs[rel])
    print(f"已生成：{out_zip}")
    print(f"staging：{staging}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())