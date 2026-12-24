# 豆包工作站安装教程

> 适用：豆包桌面端 + SW Forge（含 ForgeDock 可选辅助端）。
> 状态：已完成（2026-12-24）。
> 目标：豆包连接器里有可用的 `SW Forge` MCP，技能选择里能看到 `sw-forge`。

## 零、先分清两件事

| 项目 | 位置 / 形态 | 作用 |
| --- | --- | --- |
| MCP 连接器 | 豆包 `设置 → 连接器 → 新建自定义连接器`，名称 `SW Forge` | 给豆包提供 `sw_search_tools`、`sw_describe_tool`、`sw_call_tool` 等工具 |
| 个人技能 | `%USERPROFILE%\Doubao\skills\sw-forge\SKILL.md` 及 `references\` | 告诉豆包怎么选工具、怎么建模、有哪些坑 |

两项都装好，最后重启豆包一次。

## 前置条件

1. Windows，SolidWorks 2024 已安装并能手动打开零件。
2. Python 3.9+，并安装 `pywin32`：
   ```powershell
   python -m pip install pywin32
   python -c "import win32com.client; print('ok')"
   ```
3. 可选：Node.js（仅安装 JS 工具包时需要）。
4. 如使用 ForgeDock：已能启动 ForgeDock，并安装 `PySide6-Essentials`。

---

## 路线一：直接下载工具包安装（不使用 Dock）

适合：只需要建模工具，不需要 Dock 的日志监控、更新检查、Agent 切换。

### 1. 一键安装工具包

在 PowerShell 运行：

```powershell
irm https://raw.githubusercontent.com/LancelotBruce/sw-forge/main/install.ps1 | iex
```

安装器会自动完成：

- 下载最新 Release 的 `sw-forge-bundle.zip`
- 解压到 `%LOCALAPPDATA%\sw-forge\app`
- 写入 `%APPDATA%\sw-forge\config.json`
- 生成 `%LOCALAPPDATA%\sw-forge\bin\sw.cmd` 和 `sw-forge-mcp.cmd`
- 自动把 `sw-forge` 同步到 `%USERPROFILE%\Doubao\skills\sw-forge`
- 启动本地桥并做 `/health` 自检

> 一键安装默认已经同步个人技能，不需要再手动运行 `install-skill.ps1`。

### 2. 在豆包配置 MCP 连接器

打开豆包：`设置 → 连接器 → 新建自定义连接器`。

填写：

- 名称：`SW Forge`
- 类型：`stdio`
- 命令：`%LOCALAPPDATA%\sw-forge\bin\sw-forge-mcp.cmd`

或者填写 Python 直连方式：

```text
命令：D:\Python\python.exe
参数：%LOCALAPPDATA%\sw-forge\app\sw-forge\packages\core\py\forge_mcp.py
环境变量：SW_FORGE_LOG_QUIET=1
```

保存并启用，确认连接器详情里能看到：

```text
sw_search_tools
sw_describe_tool
sw_call_tool
```

### 3. 重启豆包

完全退出豆包再打开，新开一个对话检查：

- `连接器` 中 `SW Forge` 已启用；
- `技能` 中能看到 `sw-forge`。

---

## 路线二：用 ForgeDock 下载安装

适合：希望用 ForgeDock 管理仓库内容、日志监控、Agent 接入检查与切换。

### 1. 在 ForgeDock 下载仓库内容

打开 ForgeDock：

1. 进入 `开始` 页；
2. 选择仓库下载路径；
3. 点击 `下载仓库内容`。

ForgeDock 会下载 `main` 分支源码 ZIP，并自动解压成：

```text
<下载路径>\sw-forge
```

> 注意：Dock 下载的是源码目录，不是 Release 安装包；下载完成后仍需要配置本地环境和豆包接入。

### 2. 完成本地工具包配置

在 PowerShell 运行一次仓库内置安装器：

```powershell
pwsh -NoProfile -File "<下载路径>\sw-forge\scripts\install.ps1"
```

它负责写配置、生成启动器、启动桥自检，并自动同步个人技能。

也可以使用 Dock 的接入管理入口：

- `设置与关于 → Agent 接入（MCP / Skill）`
- 点击 `复制 MCP 配置`
- 点击 `同步技能到豆包目录`

### 3. 在豆包填入 MCP 配置

把 Dock 复制的 MCP JSON 配置填入豆包自定义连接器，确保脚本路径指向刚下载的：

```text
<下载路径>\sw-forge\packages\core\py\forge_mcp.py
```

保存、启用，确认 3 个 `sw_*` 入口工具可见。

### 4. 确认个人技能已同步

检查目录：

```text
C:\Users\<当前用户>\Doubao\skills\sw-forge\
```

应包含：

```text
SKILL.md
references\
```

如果缺失，在 PowerShell 运行：

```powershell
pwsh -NoProfile -File "<下载路径>\sw-forge\scripts\install-skill.ps1"
```

### 5. 重启豆包

完全退出豆包再打开，新对话检查连接器和技能。

---

## 路线三：工具包 + ForgeDock 同时安装

适合：既要完整建模工具，也要 Dock 的日志、更新、接入探测与 Agent 切换。

**核心原则：只保留一份 SW Forge 主目录。**

推荐做法：

1. 先按路线一运行官方一键安装，得到可用的工具包；
2. 在工具包目录或独立目录启动 ForgeDock；
3. 如果 ForgeDock 就在工具包的 `sw-forge\apps\forge-dock` 内，直接启动它，不要再点击 `下载仓库内容` 下载第二份；
4. 如果 ForgeDock 是单独安装的，让 Dock 的仓库路径 / MCP 配置指向同一份工具包目录；
5. 豆包侧只配置一个有效的 `SW Forge` 连接器，个人技能目录只保留一份 `sw-forge`。

如果以 Dock 下载为主路线：

1. `开始 → 下载仓库内容` 得到 `<下载路径>\sw-forge`；
2. 运行 `<下载路径>\sw-forge\scripts\install.ps1`；
3. 在 Dock `设置与关于 → Agent 接入` 复制 MCP 配置、同步技能；
4. 豆包配置连接器；
5. 最后重启豆包一次。

不要同时保留两份指向不同路径的 MCP 配置，也不要在豆包里同时保留旧的 `SolidWorks` 连接器和新的 `SW Forge` 连接器。

---

## 最终验收清单

- [ ] 豆包连接器 `SW Forge` 已启用，能看到 `sw_search_tools` / `sw_describe_tool` / `sw_call_tool`；
- [ ] `%USERPROFILE%\Doubao\skills\sw-forge\SKILL.md` 存在；
- [ ] `%USERPROFILE%\Doubao\skills\sw-forge\references\` 下有 7 个参考文件；
- [ ] 重新开会话后，输入框下方 `技能` 能看到 `sw-forge`；
- [ ] 如使用 ForgeDock：`开始` 页的状态正常，`Agent 切换` 页能识别豆包已连接并占用；
- [ ] 新对话里让豆包调用一次 SW Forge 工具，返回连接状态正常。

## 常见问题

### 1. MCP 能看到，但技能选择里看不到 `sw-forge`

说明只配置了连接器，个人技能没有安装或没有重启豆包。

处理：

```powershell
pwsh -NoProfile -File "<工具包路径>\sw-forge\scripts\install-skill.ps1"
```

然后完全退出豆包并重开，新开会话查看。

### 2. 连接器列表里有一个旧的 `SolidWorks` 显示“运行失败”

通常是早期留下的重复连接器，或者它的旧路径已经失效。

处理：停用或删除旧的 `SolidWorks` 连接器，只保留 `SW Forge`。不要点旧连接器的“重新启动”，避免拉起重复进程。

### 3. ForgeDock 显示本地桥「离线」

本地桥是独立的 `swd.py` HTTP 服务，Dock 只监听状态。处理方式：

- 在 ForgeDock 侧栏底部或「开始」页点击 `一键启动本地桥`；
- 或手动执行：`pwsh -NoProfile -File "<工具包路径>\sw-forge\tools\sw-forge-bridge\sw.ps1" up`；
- 健康检查：`sw.ps1 health` 返回 `daemon=up` 即已在线；`child=down` 表示 SolidWorks 子进程尚未启动，正常。

### 4. 豆包连接器显示“运行失败”

检查：

1. `D:\Python\python.exe` 是否存在；
2. `forge_mcp.py` 路径是否是最新工具包目录；
3. ForgeDock 的 `Agent 切换` 页是否显示已有占用者；
4. 在豆包连接器详情页点“重新启动”后再看工具是否出现。

### 5. 想确认到底是谁占用了 SW Forge

打开 ForgeDock 的 `Agent 切换` 页：

- `当前占用` 显示当前 primary Agent；
- 表格里能看到 Agent、MCP PID、占用状态、探针来源；
- 可在目标 Agent 已连接待命时切换占用权。