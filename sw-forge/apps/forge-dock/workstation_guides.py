# -*- coding: utf-8 -*-
"""工作站安装教程加载器（供 ForgeDock「Agent 切换」页展示）。"""
from __future__ import annotations

from pathlib import Path

# 顺序即下拉框顺序；新增工作站时在这里登记即可。
# 文档文件名为 <repo>/docs/workstation-guides/<filename>。
GUIDE_SPECS = (
    {"id": "doubao", "label": "豆包", "filename": "doubao.md"},
    {"id": "workbuddy", "label": "WorkBuddy", "filename": "workbuddy.md"},
)

KNOWN_LABELS = {
    "codex": "Codex",
    "cursor": "Cursor",
    "claude": "Claude",
    "dsh": "DSH",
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