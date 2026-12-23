# ForgeDock · 锻坞（MVP）

SW Forge 的桌面控制台 / 启动器，当前为初版 MVP。

## 启动

```powershell
# 直接启动（保留控制台日志）
D:\Python\python.exe D:\DSH-MODELING\repo\sw-forge\apps\forge-dock\main.py

# 桌面快捷方式启动（无黑框，走 pythonw）
# 已创建：E:\Desktop\ForgeDock.lnk
```

依赖：`PySide6-Essentials>=6.8`（已装在本机 `D:\Python`）：

```powershell
D:\Python\python.exe -m pip install -r requirements.txt
```

## 当前功能

- **概览**：桥在线/离线、SolidWorks 进程、Agent 技能安装状态、Bug 报告数、最近失败 op、实时日志流
- **快捷操作**：启动/重载/停止桥、`selftest`、`health_check`、`recover dry_run`、启动 SolidWorks、同步技能、复制 MCP 配置
- **操作台**：从 `contract.json` 读取全部 op，搜索、填 JSON 参数、执行并查看返回；常用模板
- **日志监控**：每 1 秒增量读取 `bridge-events-*.jsonl`、`run-*.jsonl`、`sw-bridge-stderr.log`、`forge_mcp.log`；按来源/级别筛选、搜索、查看原始行、复制、用选中日志预填 Bug 报告；新产生的错误/警告触发托盘通知，同一错误 60 秒内去重
- **Bug 上报**：表单生成 `report.md/json`、`bundle.zip`、`bug_report.eml`（走 `bug_report` op；桥离线时直接调 `ops_bug.py` 子进程兜底），历史报告查看与打开
- **设置与关于**：路径/配置展示、MCP/skill 管理、版本信息、GitHub Releases 更新检查与发布页下载入口
- **托盘**：关闭窗口收到托盘，右键可显示 / 重载桥 / 查看日志与告警 / 生成 Bug 报告 / 退出；有未读告警时侧栏导航与托盘提示显示数量

## 边界

- 不直接调用 SolidWorks COM，全部经 `swd.py` HTTP 桥
- 日志监控只读本地日志文件：不写日志、不自动重启桥/重载/操作 SolidWorks；告警只提示，处置动作仍由用户点击
- 日志监控只覆盖 SW Forge 自身日志与 `forge_mcp.log`；不读取豆包宿主/其他应用日志
- 不内嵌 AI 对话（仅 MCP / skill 接入入口）
- 更新源固定为仓库 GitHub Releases（`LancelotBruce/sw-forge`）：检查更新只读取最新 Release 标签，下载按钮打开 Release 页面，不在程序内覆盖安装
- 不自动发送邮件，只生成 `.eml` 草稿；收件人固定走 `bug_report` 配置/常量

## 自检

```powershell
D:\Python\python.exe main.py --selftest
```