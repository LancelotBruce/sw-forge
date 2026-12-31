# Codex 工作站安装教程（sw-forge）

> 适用：Codex 桌面端 + SW Forge（ForgeDock 可选辅助端）。
> 工作站版本：Codex 26.1218.14179.0。
> 状态：已完成。
> 目标：Codex 的 `.codex\config.toml` 里有可用的 `sw_forge` MCP，能看到 `sw_search_tools` / `sw_describe_tool` / `sw_call_tool`；技能目录里能看到 `sw-forge`。

## 零、先分清两件事

| 项目 | 位置 / 形态 | 作用 |
| --- | --- | --- |
| MCP 连接器 | `C:\Users\<用户>\.codex\config.toml` 的 `[mcp_servers.sw_forge]` | 给 Codex 提供 `sw_search_tools`、`sw_describe_tool`、`sw_call_tool` 等工具 |
| 个人技能 | `C:\Users\<用户>\.codex\skills\sw-forge\SKILL.md` 及 `references\` | 告诉 Codex 怎么选工具、怎么建模、有哪些坑 |

两项都装好，最后重启 Codex 一次。

## 前置条件

1. Windows，SolidWorks 已安装并能手动打开零件。
2. Python 3.9+，并安装 `pywin32`：
   ```powershell
   python -m pip install pywin32
   python -c "import win32com.client; print('ok')"
   ```
3. 已有 SW Forge 工具包主目录（下面记作 `<工具包主目录>`），例如 `D:\Forge Dock\sw-forge`。

---

## 路线一：已下载工具包，直接接入（推荐）

适合：工具包已在本地（比如用 ForgeDock 下载过，或已解压 Release 包），只需给 Codex 配好 MCP 和技能。

### 1. 同步个人技能

技能源在工具包内 `docs\skills\sw-forge`，用官方脚本同步到 Codex 技能目录：

```powershell
pwsh -NoProfile -File "<工具包主目录>\sw-forge\scripts\install-skill.ps1" `
  -Target "$env:USERPROFILE\.codex\skills\sw-forge"
```

也可以手工复制：把 `docs\skills\sw-forge\SKILL.md` 与 `references\` 整目录拷到 `C:\Users\<用户>\.codex\skills\sw-forge\`。

核对目标目录：

```text
C:\Users\<用户>\.codex\skills\sw-forge\
  SKILL.md
  references\
```

### 2. 配置 MCP 连接器

编辑 `C:\Users\<用户>\.codex\config.toml`，在文件末尾追加（或核对已有 `[mcp_servers.sw_forge]`）：

```toml
[mcp_servers.sw_forge]
command = '<Python路径>\python.exe'
args = ['<工具包主目录>\sw-forge\packages\core\py\forge_mcp.py']
cwd = '<工具包主目录>\sw-forge'
startup_timeout_sec = 120

[mcp_servers.sw_forge.env]
SW_FORGE_LOG_QUIET = "1"
```

把 `<Python路径>`、`<工具包主目录>` 换成实际目录。保存后重启 Codex，确认连接器详情里能看到三个 `sw_*` 工具。

### 3. 重启 Codex

完全退出 Codex 再打开，新开一个会话检查连接器与技能。

---

## 路线二：用 ForgeDock 下载并接入

适合：希望用 ForgeDock 管理仓库内容、日志监控、更新检查与 Agent 切换。

### 1. 在 ForgeDock 下载仓库内容

进入 ForgeDock 的 `开始` 页，选择下载路径并点击 `下载仓库内容`，得到：

```text
<下载路径>\sw-forge
```

注意：Dock 下载的是源码目录，不是 Release 安装包；下载后仍需配置本地环境与 Codex 接入。

### 2. 完成本地工具包配置

在 PowerShell 运行仓库内置安装器：

```powershell
pwsh -NoProfile -File "<下载路径>\sw-forge\scripts\install.ps1"
```

它负责写配置、生成启动器、启动桥自检，并默认同步豆包技能目录；若要同步到 Codex，追加 `-SkillTarget`：

```powershell
pwsh -NoProfile -File "<下载路径>\sw-forge\scripts\install.ps1" `
  -SkillTarget "$env:USERPROFILE\.codex\skills\sw-forge"
```

也可用 Dock 的接入入口：`设置与关于 → Agent 接入（MCP / Skill）`，复制 MCP 配置、并把技能同步到 Codex 目录。

### 3. 在 Codex 填入 MCP 配置

把 Dock 复制的 MCP 配置按路线一的 TOML 格式填入 `.codex\config.toml`，确保脚本路径指向刚下载的：

```text
<下载路径>\sw-forge\packages\core\py\forge_mcp.py
```

保存、启用，确认三个 `sw_*` 入口工具可见。

### 4. 确认个人技能已同步

检查 `C:\Users\<用户>\.codex\skills\sw-forge\` 是否含 `SKILL.md` 与 `references\`；缺失则运行：

```powershell
pwsh -NoProfile -File "<下载路径>\sw-forge\scripts\install-skill.ps1" `
  -Target "$env:USERPROFILE\.codex\skills\sw-forge"
```

### 5. 重启 Codex

完全退出再打开，新会话检查连接器和技能。

---

## 路线三：工具包 + ForgeDock 同时安装

适合：既要完整建模工具，也要 Dock 的日志、更新、接入探测与 Agent 切换。

**核心原则：只保留一份 SW Forge 主目录。**

推荐做法：

1. 先按路线一或路线二得到一份可用的工具包；
2. 若 ForgeDock 就在工具包的 `sw-forge\apps\forge-dock` 内，直接启动它，不要再下载第二份；
3. 若 ForgeDock 单独安装，让 Dock 的仓库路径 / MCP 配置指向同一份工具包目录；
4. Codex 侧只配置一个有效的 `sw_forge` 连接器，技能目录只保留一份 `sw-forge`。

---

## 最终验收清单

- [ ] `.codex\config.toml` 的 `[mcp_servers.sw_forge]` 已启用，能看到 `sw_search_tools` / `sw_describe_tool` / `sw_call_tool`；
- [ ] `C:\Users\<用户>\.codex\skills\sw-forge\SKILL.md` 存在，`references\` 完整；
- [ ] 新开会话后技能列表能看到 `sw-forge`；
- [ ] 如使用 ForgeDock：`开始` 页状态正常，`Agent 切换` 页能识别 Codex 已连接并占用；
- [ ] 新对话里让 Codex 调用一次 `sw_status`，返回 SW 运行中且版本允许。

## 常见问题

### 1. MCP 能看到，但技能选择里看不到 `sw-forge`

说明只配了连接器，个人技能没装或没重启。运行上面的 `install-skill.ps1 -Target ...`，完全退出 Codex 再打开，新开会话查看。

### 2. 连接器列表里有一个旧的 `SolidWorks` 显示“运行失败”

通常是早期重复连接器或旧路径失效。停用或删除旧的，只保留 `sw_forge`，不要点旧连接器的“重新启动”。

### 3. ForgeDock 显示本地桥「离线」

本地桥是独立的 `swd.py` HTTP 服务，Dock 只监听状态。在 Dock 点 `一键启动本地桥`，或运行：

```powershell
pwsh -NoProfile -File "<工具包主目录>\sw-forge\tools\sw-forge-bridge\sw.ps1" up
```

健康检查：`sw.ps1 health` 返回 `daemon=up` 即在线。

### 4. Codex 连接器显示“运行失败”

检查：

1. `python.exe` 是否存在；
2. `forge_mcp.py` 路径是否指向当前工具包目录；
3. ForgeDock 的 `Agent 切换` 页是否显示已有占用者；
4. 在 Codex 侧重启该连接器后再看工具是否出现。

### 5. 想确认到底是谁占用了 SW Forge

打开 ForgeDock 的 `Agent 切换` 页：`当前占用` 显示 primary Agent，表格能看到 Agent、MCP PID、占用状态与探针来源；可在目标 Agent 已连接待命时切换占用权。

### 6. 不要同时保留两份工具包配置

同一宿主只留一个有效的 `sw_forge` 连接器；不要同时保留旧的 `%LOCALAPPDATA%\sw-forge` 副本指向不同路径。
