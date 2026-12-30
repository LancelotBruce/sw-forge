# WorkBuddy 工作站安装教程

> 适用：WorkBuddy 桌面端 + SW Forge（含 ForgeDock 可选辅助端）。
> 状态：已完成（2026-12-31，本机 5.13.2 实测）。
> 目标：WorkBuddy 的「MCP 服务管理」里有已启用的 `sw-forge`，能看到 `sw_search_tools` / `sw_describe_tool` / `sw_call_tool`；技能列表里能看到 `sw-forge`；ForgeDock 开始页「Agent 接入」显示 `WorkBuddy 占用中 · MCP PID …`，且「Agent 切换」页能识别 WorkBuddy 的 MCP 进程 PID。

## 零、先分清两件事

| 项目 | 位置 / 形态 | 作用 |
| --- | --- | --- |
| MCP 连接器 | WorkBuddy `MCP 服务管理` 中的 `sw-forge`（配置文件 `%USERPROFILE%\.workbuddy\mcp.json`） | 给 WorkBuddy 提供 `sw_search_tools`、`sw_describe_tool`、`sw_call_tool` 等工具 |
| 个人技能 | `%USERPROFILE%\.workbuddy\skills\sw-forge\SKILL.md` 及 `references\` | 告诉 WorkBuddy 怎么选工具、怎么建模、有哪些坑 |

两项都装好后，在 WorkBuddy 的「MCP 服务管理」里打开 `sw-forge` 的启用开关，确认 3/3 个工具已启用，再重启 WorkBuddy 一次让工具进入会话。

## 前置条件（本机实测，版本以本机为准）

| 项目 | 实测值 |
| --- | --- |
| 操作系统 / 宿主 | Windows，WorkBuddy 5.13.2（主进程 `WorkBuddy-app.exe`） |
| SolidWorks | SolidWorks 2025，Revision `33.5.0`，`SldWorks.Application.33` |
| Python | `D:\Python\python.exe` 3.12.10（64 位），已装 `pywin32`（`import win32com.client` 通过） |
| 工具包主目录 | `D:\Forge Dock\sw-forge`（v0.2.6-beta.1） |
| 运行时数据根 | `E:\SW Forge\work`（由 `%APPDATA%\sw-forge\config.json` 的 `work` 字段指定） |
| 本地桥 | `D:\Forge Dock\sw-forge\tools\sw-forge-bridge\swd.py`，监听 `127.0.0.1:47901` |
| 可选 Dock | `D:\Forge Dock\sw-forge\apps\forge-dock\main.py`（ForgeDock 0.1.3） |

> 项目目录 `E:\SW Forge` 与安装目录 `D:\Forge Dock` 是两份独立 Git 克隆，同一 origin，历史各自走；**不要互相覆盖、不要跨目录搬文件**。本机当前生效的桥、MCP 脚本与 ForgeDock 均来自 `D:\Forge Dock\sw-forge`；教程源文件以仓库 `E:\SW Forge\repo\sw-forge\docs\workstation-guides\workbuddy.md` 为准，改完需同步到安装目录。

---

## 路线一：本机已落地配置（推荐，直接复用）

### 1. 同步个人技能

技能源为工具包内的 `docs\skills\sw-forge`，用官方脚本同步到 WorkBuddy 技能目录：

```powershell
pwsh -NoProfile -File "D:\Forge Dock\sw-forge\scripts\install-skill.ps1" `
  -Target "$env:USERPROFILE\.workbuddy\skills\sw-forge"
```

本机已验证结果（2026-12-29）：`SKILL.md` + 11 个 `references` 共 255112 字节，与源目录 SHA-256 一致。

也可在 ForgeDock `设置与关于 → Agent 接入（MCP / Skill）` 点「同步技能到全部宿主」，依次写入豆包与 WorkBuddy 两个技能目录。

检查目录：

```text
C:\Users\<当前用户>\.workbuddy\skills\sw-forge\
  SKILL.md
  references\
```

### 2. 配置 MCP 连接器

编辑 `%USERPROFILE%\.workbuddy\mcp.json`，在 `mcpServers` 下加入 `sw-forge`：

```json
{
  "mcpServers": {
    "sw-forge": {
      "command": "D:\\Python\\python.exe",
      "args": [
        "D:\\Forge Dock\\sw-forge\\packages\\core\\py\\forge_mcp.py"
      ],
      "env": {
        "SW_FORGE_HOME": "D:\\Forge Dock\\sw-forge",
        "SW_FORGE_WORK": "E:\\SW Forge\\work",
        "SW_FORGE_PYTHON": "D:\\Python\\python.exe",
        "SW_FORGE_AGENT": "workbuddy"
      }
    }
  }
}
```

字段说明：

| 字段 | 作用 |
| --- | --- |
| `command` / `args` | stdio 方式启动 `forge_mcp.py`，由它持有 SW Forge 单实例锁并桥接本地桥 |
| `SW_FORGE_HOME` | 指向唯一的工具包主目录，避免误读旧副本 |
| `SW_FORGE_WORK` | 运行时数据根；心跳 `agents\pid-*.json`、日志、开工卡都落在这里 |
| `SW_FORGE_PYTHON` | 指定带 `pywin32` 的解释器，避免 WorkBuddy 自带 Python 缺 COM 依赖 |
| `SW_FORGE_AGENT` | 显式声明 Agent 身份为 `workbuddy`，让心跳与 ForgeDock 探针稳定识别；不设时靠父进程链 `WorkBuddy-app.exe` 自动推断 |

### 3. 在「MCP 服务管理」启用 sw-forge

写好 `mcp.json` 后不会自动进入会话，需要在 WorkBuddy 的 **MCP 服务管理** 面板打开启用开关：

1. 打开「MCP 服务管理」面板（弹窗标题为「MCP 服务管理 / 安装 MCP 服务，为 AI 扩展更多工具能力」，右上角有 `+ 添加 MCP` 与 `MCP Hub` 入口，上方有「搜索 MCP」搜索框）。
2. 在 **我的 MCP(N)** 列表中找到 `sw-forge`。若列表里没有，点 `+ 添加 MCP` 按上面的 `mcp.json` 配置添加，或确认 `mcp.json` 已保存后重启 WorkBuddy。
3. 把 `sw-forge` 右侧的开关拨到 **绿色（启用）**，右上角计数同步变为「N 启用」。这个开关就是 WorkBuddy 的信任/启用动作，宿主会据此拉起 `forge_mcp.py` 子进程。
4. 启用成功的判据：`sw-forge` 名称后出现 **绿色圆点**，下方显示 **`3/3 个工具已启用`**，并列出 `sw_search_tools`、`sw_describe_tool`、`sw_call_tool` 三个工具标签。
5. 条目右侧的刷新图标可重新拉取工具列表，垃圾桶图标用于删除该服务；工具未列出时先点刷新图标重试。
6. 完全退出 WorkBuddy 再打开，新开会话即可在工具列表中看到 3 个 `sw_*` 入口。

> WorkBuddy 的信任/启用动作就是「MCP 服务管理」中的这个开关，判据是绿色圆点与 `3/3 个工具已启用`，与其他宿主的「连接器 Trust」流程不同；旧版「设置 → 连接器 → 自定义连接器」的描述已过时，以本步为准。

### 4. 启动本地桥（若未在线）

ForgeDock `开始` 页或侧栏底部点 `一键启动本地桥`，或运行：

```powershell
& "D:\Forge Dock\sw-forge\tools\sw-forge-bridge\sw.ps1" -Up
& "D:\Forge Dock\sw-forge\tools\sw-forge-bridge\sw.ps1" -Health
```

`health` 返回 `daemon=up` 即在线；`child=down` 表示 SolidWorks 子进程尚未拉起，首次 op 会按需启动，属正常。

---

## 路线二：从零安装工具包后接入 WorkBuddy

适合新机器或重装。

### 1. 安装工具包

```powershell
irm https://raw.githubusercontent.com/LancelotBruce/sw-forge/main/install.ps1 | iex
```

或从源码安装：

```powershell
pwsh -NoProfile -File "<工具包路径>\sw-forge\scripts\install.ps1"
```

安装器会写 `%APPDATA%\sw-forge\config.json`、生成启动器、启动本地桥并同步豆包技能。**WorkBuddy 技能不会自动同步**，继续第 2 步。

### 2. 同步技能到 WorkBuddy

```powershell
pwsh -NoProfile -File "<工具包路径>\sw-forge\scripts\install-skill.ps1" `
  -Target "$env:USERPROFILE\.workbuddy\skills\sw-forge"
```

或重启 ForgeDock 后在 `设置与关于 → Agent 接入` 点「同步技能到全部宿主」。

### 3. 复制 MCP 配置

在 ForgeDock `设置与关于 → Agent 接入（MCP / Skill）` 点 `复制 MCP 配置`，把 JSON 合并进 `%USERPROFILE%\.workbuddy\mcp.json`。该 JSON 会带上 `SW_FORGE_HOME` / `SW_FORGE_WORK` / `SW_FORGE_PYTHON`，检测到当前占用 Agent 时还会写 `SW_FORGE_AGENT`；合并后请人工核对路径与本机唯一工具包目录、Python 解释器一致，缺 `SW_FORGE_AGENT` 时手补 `"workbuddy"`。

### 4. 在「MCP 服务管理」启用并重启

按路线一第 3 步打开「MCP 服务管理」，把 `sw-forge` 右侧开关拨为绿色，确认绿色圆点与 `3/3 个工具已启用`；然后完全退出 WorkBuddy 再打开，新开会话检查。

---

## ForgeDock 如何显示 WorkBuddy（开始页 / Agent 切换页）

WorkBuddy 的 MCP 连接器启动 `forge_mcp.py` 后（PID 即 `mcp.json` 中 `forge_mcp.py` 子进程的 PID，不是 `WorkBuddy-app.exe` 的 PID），探针链路如下：

1. **心跳写入**：`packages\core\py\forge_mcp.py` 的 `_detect_agent()` 先读 `SW_FORGE_AGENT`，再沿父进程链匹配 `WorkBuddy-app.exe`；`_write_presence()` 写 `<work>\agents\pid-<MCP_PID>.json`，内含 `agent: "workbuddy"`、`agentLabel: "WorkBuddy"`、`pid`、`role`、`updatedAt`。
2. **单实例锁**：primary 进程把自身 PID 写入 `%TEMP%\sw_forge_mcp.lock`；primary 释放或退出后，待命 MCP 自动接管。
3. **Dock 读取**：`apps\forge-dock\backend.py` 的 `agent_snapshot()` 合并进程扫描（`forge_mcp.py` 命令行）、心跳文件与锁 PID，按 Agent 分组；`main.py` 的 `_apply_state()` 把这份快照同时交给开始页「Agent 接入」卡、开始页状态条与「Agent 切换」页表格。
4. **页面显示**：
   - 开始页「Agent 接入」卡：占用中显示 `已接入 / WorkBuddy 占用中 · MCP PID <PID> · 技能 2/2`；待命显示 `待命`；仅配置过显示 `未连接`；宿主在线未接 MCP 显示 `待接入`。开始页每 5 s 刷新一次快照。
   - 「Agent 切换」页表格：`WorkBuddy | <MCP_PID> | 占用中/待命 | 注册心跳 + 进程扫描`，并提供「切换给 WorkBuddy」「关闭连接」按钮；「关闭连接」只终止该 Agent 的 `forge_mcp.py` 进程，不影响 WorkBuddy 主程序。

识别代码分布在三处（v0.2.6-beta.1 已补齐）：

| 文件 | 位置 | 改动 |
| --- | --- | --- |
| `packages/core/py/forge_mcp.py` | `_normalize_agent()` | 匹配 `workbuddy` → `("workbuddy", "WorkBuddy")` |
| `apps/forge-dock/backend.py` | `_AGENT_ORDER` / `_AGENT_LABELS` | 登记 `workbuddy` 与显示名 `WorkBuddy` |
| `apps/forge-dock/backend.py` | `_infer_agent_from_chain()` | 父进程链中匹配 `workbuddy` 进程名 |

修改 Python 后需重启 ForgeDock 才能看到新识别结果（Dock 启动时加载后端模块）。

---

## 最终验收清单

- [ ] `C:\Users\<当前用户>\.workbuddy\skills\sw-forge\SKILL.md` 存在，`references\` 完整；
- [ ] `%USERPROFILE%\.workbuddy\mcp.json` 的 `sw-forge` 路径全部存在且 `D:\Python\python.exe` 可 `import win32com.client`；
- [ ] 「MCP 服务管理」中 `sw-forge` 开关为绿色，名称旁有绿色圆点，显示 `3/3 个工具已启用` 并列出 `sw_search_tools` / `sw_describe_tool` / `sw_call_tool`；
- [ ] 新开会话后输入框下方技能列表能看到 `sw-forge`；
- [ ] `E:\SW Forge\work\agents\pid-<MCP_PID>.json` 中 `"agent": "workbuddy"`；
- [ ] ForgeDock「Agent 切换」页表格出现 `WorkBuddy` 行，MCP 进程 PID 与心跳 PID 一致；
- [ ] ForgeDock 开始页「Agent 接入」卡显示 `已接入` 且文案为 `WorkBuddy 占用中 · MCP PID <PID>`；「设置与关于 → Agent 接入」显示 `已安装 2/2`（豆包、WorkBuddy）；
- [ ] 让 WorkBuddy 调用一次 `sw_status`，返回 SW 运行中且版本允许。

## 常见问题

### 1. MCP 能看到，但技能选择里看不到 `sw-forge`

只配了连接器，技能未同步或未重启。运行上面的 `install-skill.ps1 -Target ...`，完全退出 WorkBuddy 再打开。注意 ForgeDock 旧版「同步技能到豆包目录」只写豆包目录，不会写 `.workbuddy\skills`；更新到「同步技能到全部宿主」或手工用脚本指定 `-Target`。

### 2. 「MCP 服务管理」里 `sw-forge` 没有 `3/3 个工具已启用`

1. 确认 `sw-forge` 右侧开关为绿色；若为灰色，点开关启用，右上角「N 启用」计数应增加。
2. 点条目右侧的刷新图标重新拉取工具列表；若工具标签仍为空，检查 `mcp.json` 是合法 JSON、`command` 与 `args` 路径存在、`D:\Python\python.exe` 可 `import win32com.client`。
3. 完全退出 WorkBuddy 再打开，新开会话检查 3 个 `sw_*` 工具是否出现。

### 3. ForgeDock 显示本地桥「离线」

本地桥是独立 `swd.py` HTTP 服务，Dock 只监听状态。在 Dock 点击 `一键启动本地桥`，或运行 `sw.ps1 -Up`；`sw.ps1 -Health` 返回 `daemon=up` 即在线。

### 4. 开始页仍显示「待接入 / 未接入」或没出现 WorkBuddy

1. 先看「Agent 切换」页是否有 `WorkBuddy` 行：没有则按下面第 5 条排查 MCP 进程；
2. 有行但开始页不变：确认 ForgeDock 是 2026-12-31 之后的版本（开始页卡片改为读取实时快照并每 5 s 刷新），旧版只看豆包技能目录；
3. 设置页「Agent 接入」应显示 `已安装 2/2`；若只有 1/2，点「同步技能到全部宿主」。

### 5. Agent 切换页没有 WorkBuddy 行或 PID 显示「—」

按顺序检查：

1. 「MCP 服务管理」中 `sw-forge` 开关是否为绿色（已启用）、是否显示 `3/3 个工具已启用`，并确认 WorkBuddy 已拉起 `forge_mcp.py` 子进程（看 `E:\SW Forge\work\agents\pid-*.json` 与 `%TEMP%\sw_forge_mcp.lock`）；
2. 心跳文件里的 `"agent"` 是否为 `workbuddy`；若显示 `unknown`，在 `mcp.json` 的 `env` 中补 `"SW_FORGE_AGENT": "workbuddy"`；
3. ForgeDock 是否用的是已包含 `workbuddy` 识别的 `backend.py`（改完需重启 Dock）；
4. 确认 `SW_FORGE_WORK` 与 `%APPDATA%\sw-forge\config.json` 的 `work` 指向同一目录（本机均为 `E:\SW Forge\work`），否则 Dock 读不到心跳；
5. 不要手工在命令行直接常驻 `python forge_mcp.py`：它的 stdio 一关闭会在约 3 s 内自行退出，属正常设计，应由 WorkBuddy 宿主拉起。

### 6. 与豆包同时接入时谁占用

SW Forge 同一时刻只有一个 primary（单实例锁 `%TEMP%\sw_forge_mcp.lock`），先拿到锁的进程占用，其他宿主进程为待命（secondary）。开始页显示占用中的宿主与 PID；需要换手时到「Agent 切换」页先点「断开连接」释放占用，再点「切换给某某」。注意「关闭连接」会终止该宿主的 `forge_mcp.py`，对应会话内 `sw_*` 工具立即失效，需重新开关该宿主的 `sw-forge` 开关或新开会话。

### 7. 排障要看的日志与证据

| 文件 | 内容 |
| --- | --- |
| `E:\SW Forge\work\logs\forge_mcp.log` | MCP 进程启动、成锁、心跳、工具调用 |
| `E:\SW Forge\work\logs\run-*.jsonl` | 桥与 op 流水 |
| `E:\SW Forge\work\agents\pid-<PID>.json` | 当前在活的 MCP 心跳（agent / role / updatedAt） |
| `E:\SW Forge\work\agents\configured-workbuddy.json` | WorkBuddy 曾成功占用的配置历史 |
| `E:\SW Forge\work\agents\last-agent.json` | 上次连接的 Agent（用于「恢复默认」） |
| `%TEMP%\sw_forge_mcp.lock` | 当前 primary 的 PID |

### 8. 不要同时保留两份工具包配置

同一宿主只留一个有效的 `sw-forge` 连接器；旧 `%LOCALAPPDATA%\sw-forge`、`%LOCALAPPDATA%\sw-forge-2025` 副本不作为当前工作根，不要在 MCP 里指向它们。
