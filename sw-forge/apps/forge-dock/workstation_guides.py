# -*- coding: utf-8 -*-
"""工作站安装教程加载器（供 ForgeDock「Agent 切换」页展示）。"""
from __future__ import annotations

from pathlib import Path

# 顺序即下拉框顺序；新增工作站时在这里登记即可。
# 文档文件名为 <repo>/docs/workstation-guides/<filename>。
GUIDE_SPECS = (
    {"id": "doubao", "label": "豆包", "filename": "doubao.md"},
    {"id": "workbuddy", "label": "WorkBuddy", "filename": "workbuddy.md"},
    {"id": "codex", "label": "Codex", "filename": "codex.md"},
)

KNOWN_LABELS = {
    "codex": "Codex",
    "cursor": "Cursor",
    "claude": "Claude",
    "workbuddy": "WorkBuddy",
    "doubao": "豆包",
}


def guide_dirs() -> list[Path]:
    """教程目录候选，按优先级去重。"""
    dirs: list[Path] = []
    try:
        import backend  # 延迟导入，避免与 main 的初始化顺序耦合

        home = (backend.settings() or {}).get("home")
        if home:
            dirs.append(Path(str(home)) / "docs" / "workstation-guides")
        dirs.append(Path(backend.REPO_ROOT) / "docs" / "workstation-guides")
    except Exception:  # noqa: BLE001
        pass
    here = Path(__file__).resolve()
    # apps/forge-dock/workstation_guides.py -> sw-forge/
    dirs.append(here.parents[2] / "docs" / "workstation-guides")

    result: list[Path] = []
    seen: set[str] = set()
    for d in dirs:
        key = str(d).lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(d)
    return result


def _find_guide_file(filename: str) -> Path | None:
    for root in guide_dirs():
        path = root / filename
        if path.is_file():
            return path
    return None


def _all_specs() -> list[dict]:
    specs = [dict(s) for s in GUIDE_SPECS]
    seen = {str(s["id"]).lower() for s in specs}
    for root in guide_dirs():
        if not root.is_dir():
            continue
        for path in sorted(root.glob("*.md")):
            if path.name.lower() == "readme.md":
                continue
            station_id = path.stem
            if station_id.lower() in seen:
                continue
            seen.add(station_id.lower())
            label = KNOWN_LABELS.get(station_id.lower(), station_id.replace("-", " ").title())
            specs.append({"id": station_id, "label": label, "filename": path.name})
    return specs


def list_guides() -> list[dict]:
    items: list[dict] = []
    for spec in _all_specs():
        path = _find_guide_file(spec["filename"])
        items.append({
            "id": spec["id"],
            "label": spec["label"],
            "filename": spec["filename"],
            "available": bool(path),
            "path": path,
            "status": "已完成" if path else "待补充",
            "combo_text": "%s（%s）" % (spec["label"], "已完成" if path else "待补充"),
        })
    return items


def load_guide(station_id: str) -> dict:
    spec = next((s for s in _all_specs() if s["id"] == station_id), None)
    if spec is None:
        return {
            "id": station_id, "label": station_id, "filename": "",
            "available": False, "path": None, "status": "未登记",
            "markdown": "# %s\n\n未登记该工作站教程。" % station_id,
        }
    path = _find_guide_file(spec["filename"])
    if path is None:
        markdown = (
            "# %s 工作站安装教程\n\n"
            "该工作站的教程尚未整理。\n\n"
            "把教程写入 `docs/workstation-guides/%s` 后，重新打开本页面即可自动显示，无需修改 Dock 代码。\n"
        ) % (spec["label"], spec["filename"])
        return {
            "id": spec["id"], "label": spec["label"], "filename": spec["filename"],
            "available": False, "path": None, "status": "待补充", "markdown": markdown,
        }
    try:
        markdown = path.read_text(encoding="utf-8-sig")
    except Exception as exc:  # noqa: BLE001
        markdown = "# %s 工作站安装教程\n\n读取教程失败：%s" % (spec["label"], exc)
    return {
        "id": spec["id"], "label": spec["label"], "filename": spec["filename"],
        "available": True, "path": path, "status": "已完成", "markdown": markdown,
    }


_DEPLOY_PLANS = {
    "codex": {
        "mcp": (
            "# Codex · MCP 连接器（写入 .codex\\config.toml）\n"
            "[mcp_servers.sw_forge]\n"
            "command = '<Python路径>\\python.exe'\n"
            "args = ['<工具包主目录>\\sw-forge\\packages\\core\\py\\forge_mcp.py']\n"
            "cwd = '<工具包主目录>\\sw-forge'\n"
            "startup_timeout_sec = 120\n"
            "[mcp_servers.sw_forge.env]\n"
            "SW_FORGE_LOG_QUIET = \"1\"\n"
        ),
        "skill": (
            "# Codex · 同步技能\n"
            "pwsh -NoProfile -File \"<工具包主目录>\\sw-forge\\scripts\\install-skill.ps1\" `\n"
            "  -Target \"$env:USERPROFILE\\.codex\\skills\\sw-forge\"\n"
        ),
        "checklist": (
            "# Codex · 验收清单\n"
            "- .codex\\config.toml 有 sw_forge，能看到 sw_search_tools/sw_describe_tool/sw_call_tool\n"
            "- .codex\\skills\\sw-forge\\SKILL.md 存在，references\\ 完整\n"
            "- 重启 Codex 后技能列表能看到 sw-forge\n"
            "- 新对话调用一次 sw_status 返回 SW 运行中\n"
        ),
    },
    "doubao": {
        "mcp": (
            "# 豆包 · MCP 连接器（设置 → 连接器 → 新建自定义）\n"
            "命令：python.exe\n"
            "参数：%LOCALAPPDATA%\\sw-forge\\app\\sw-forge\\packages\\core\\py\\forge_mcp.py\n"
            "环境变量：SW_FORGE_LOG_QUIET=1\n"
        ),
        "skill": (
            "# 豆包 · 同步技能\n"
            "pwsh -NoProfile -File \"%LOCALAPPDATA%\\sw-forge\\app\\sw-forge\\scripts\\install-skill.ps1\"\n"
        ),
        "checklist": (
            "# 豆包 · 验收清单\n"
            "- 连接器 SW Forge 已启用，能看到 3 个 sw_* 工具\n"
            "- %USERPROFILE%\\Doubao\\skills\\sw-forge\\SKILL.md 存在\n"
            "- 重启豆包后技能列表能看到 sw-forge\n"
        ),
    },
    "workbuddy": {
        "mcp": (
            "# WorkBuddy · MCP 连接器（%USERPROFILE%\\.workbuddy\\mcp.json）\n"
            "\"command\": \"<Python路径>\\python.exe\",\n"
            "\"args\": [\"<工具包主目录>\\sw-forge\\packages\\core\\py\\forge_mcp.py\"],\n"
            "\"env\": {\"SW_FORGE_AGENT\": \"workbuddy\"}\n"
        ),
        "skill": (
            "# WorkBuddy · 同步技能\n"
            "pwsh -NoProfile -File \"<工具包主目录>\\sw-forge\\scripts\\install-skill.ps1\" `\n"
            "  -Target \"$env:USERPROFILE\\.workbuddy\\skills\\sw-forge\"\n"
        ),
        "checklist": (
            "# WorkBuddy · 验收清单\n"
            "- mcp.json 的 sw-forge 已启用，能看到 3 个 sw_* 工具\n"
            "- .workbuddy\\skills\\sw-forge\\SKILL.md 存在\n"
            "- 新会话技能列表能看到 sw-forge\n"
        ),
    },
}


def deployment_plan(station_id: str) -> dict:
    """一键复制部署方案：因输入字数限制拆成 3 段（mcp/skill/checklist）+ 全部。"""
    key = str(station_id or "").lower()
    plan = dict(_DEPLOY_PLANS.get(key) or {})
    if not plan:
        name = key or station_id or "工作站"
        plan = {
            "mcp": "# %s · 把 MCP 配置填入宿主连接器\n命令：python.exe\n参数：<工具包主目录>\\sw-forge\\packages\\core\\py\\forge_mcp.py\n" % name,
            "skill": "# %s · 同步技能\npwsh -NoProfile -File \"<工具包主目录>\\sw-forge\\scripts\\install-skill.ps1\" -Target \"<技能目录>\\sw-forge\"\n" % name,
            "checklist": "# %s · 验收\n- 连接器能看到 sw_search_tools/sw_describe_tool/sw_call_tool\n- 技能目录有 SKILL.md 与 references\\\n- 重启宿主后技能列表能看到 sw-forge\n" % name,
        }
    plan["all"] = "".join(str(plan.get(k, "")) for k in ("mcp", "skill", "checklist"))
    return plan
