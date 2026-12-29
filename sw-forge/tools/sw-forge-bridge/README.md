# sw-forge-bridge · 本地常驻桥

给豆包侧用的本地 HTTP 桥：把 `forge_server.py` 这个 stdio 子进程养在内存里，
每次调用从「新起 python + 连 COM ≈ 1.2 s」降到「10 ms 级转发」。

```
HTTP(127.0.0.1)  ──▶  swd.py（常驻，纯标准库）  ──stdin/stdout JSON 行──▶  forge_server.py  ──COM──▶  SOLIDWORKS
```

桥本身不碰 COM，也不依赖里面的业务代码；它只认「一行 JSON 进、一行 JSON 出」和 op 名字。
所以 `sw-forge` 的包怎么演进，桥一般不用跟着改。

## 文件

| 文件 | 作用 |
|---|---|
| `swd.py` | 常驻进程本体（Python 3.9+，**零第三方依赖**） |
| `sw.ps1` | 命令行入口：`sw health / ops / up / down / reload / log / job / jobs`，以及 `sw <op> '<json>'`。**UTF-8 带 BOM**（Windows PowerShell 5.1 用 ANSI 解无 BOM 的中文会直接解析失败） |
| `sw.cmd` | 路径调用用的包装：有 `pwsh` 用 7，没有回落 `powershell.exe`（新装 Win10/11 默认没 PowerShell 7） |
| `.bridge-port` | 运行时生成，记录本次实际端口；**不入库** |

## 部署检查单（换一台电脑就照这条走）

1. **SOLIDWORKS** 2024 或 2025，装完能手动打开零件。（COM 走的是本机已装的实例）
2. **Python 3.9+**，并且用它装 pywin32：
   ```
   python -m pip install pywin32
   ```
   验证：`python -c "import win32com.client; print('ok')"` 要打印 `ok`。
3. **把本目录放在包里的固定位置**：默认按「`swd.py` 所在目录往上找 `packages/core/py/forge_server.py`」定位包，
   所以推荐布局就是 `sw-forge/tools/sw-forge-bridge/`。
4. 起桥并自检：
   ```
   sw.cmd up
   sw.cmd health
   ```
   `health.data.paths` 里七个值逐个对一遍：`pyDir` / `childScript` / `opDirs` / `logFile` / `portFile` / `python` / `pythonVersion`。
   `child` 显示 `down` 是正常的——子进程由第一次 op 调用按需拉起。
5. 冒烟：`sw.cmd status '{}'`，`data.sw` 应为「运行中」。

## 环境变量（都可省）

| 变量 | 默认 | 说明 |
|---|---|---|
| `SW_FORGE_PYTHON` | 自动探测 | 指定 `python.exe`，跳过 `py -3` → `python` → `python3` 探测链 |
| `SW_FORGE_PY_DIR` | 按脚本位置推算 | `packages/core/py` 的位置 |
| `SW_BRIDGE_PORT` | 47901，占用则往后让 9 个 | 设了它就只认这一个，绑不上直接报错 |
| `SW_BRIDGE_LOG` | `<sw 上级>/work/logs/`，否则 `%LOCALAPPDATA%\sw-forge\logs\` | 子进程 stderr 落盘 |
| `SW_BRIDGE_EVENT_DIR` | 与 `SW_BRIDGE_LOG` 同目录 | 桥层事件流水 `bridge-events-YYYYMMDD.jsonl`（只留 30 天） |
| `SW_BRIDGE_TIMEOUT` | 900 | 单个 op 的总超时（秒） |
| `SW_BRIDGE_NO_PROGRESS_SEC` | 180 | 看门狗默认阈值：多久没任何输出算「活着但没进展」（`inspect` 单独 300，见下） |
| `SW_BRIDGE_WINDOW_SEC` | 25 | 窗口秒数：op 超过它就先回 `jobId`（命令行默认 `-Window 0` = 老的全阻塞行为） |
| `SW_FORGE_OP_PATH` | 自动扫 `packages/*/py` | 额外 op 目录，`;` 分隔 |

## HTTP 接口

- `GET /health` → 子进程状态 + `op` 进展块 + `jobs` 活动位 + `lease` 预约视图 + 顶层 `pendingCount`/`busyCount` + `paths` 自检段
- `GET /ops` → 扫 `ops_*.py` 得到的 op 名单（不需要子进程）
- `GET /log?n=60` → 子进程 stderr 尾巴
- `GET /events?tail=40&kind=busy,reload&day=YYYYMMDD` → 桥层事件流水（提交/结束/BUSY/pending/stalled/reload/子进程启停与退出/守护进程异常）；同一份也落盘 `logs/bridge-events-YYYYMMDD.jsonl`，重启不丢。工具侧 `sw_forge_log source=bridge` 读的就是它
- `POST /op` `{"op":"..","args":{..},"timeout":900,"window":25,"leaseToken":".."}` → 见下「窗口化」；lease 有效且未带匹配 token 时回 `BUSY`（`lease:true`/`leaseHolder`），不派发
- `POST /lease` `{"holder":"golden-regression","ttlSec":300,"waitSec":120}` → 空闲时拿短时独占预约，回 `{ok:true,data:{token,ttlSec,reused}}`；已有 job/别人 lease 时最多等 `waitSec` 再回 `BUSY`
- `POST /lease/release` `{"token":".."}` → 释放预约（仅持有者 token 有效），过期自动失效；`/health.lease` 只读不露 token
- `GET /job?jobId=&wait=秒` → 单个 job：`running|done`（`wait>0` 先等最多 N 秒，done 时带 `result`）
- `GET /jobs` → 最近 job 列表
- `POST /reload` → 杀子进程，下次请求自动重启（改 py 后必用）。**有 op 在跑时返回 409**，确实要中断才加 `{"force":true}`

## 窗口化（长等待不再占住请求）

三条语义（参数被冻结时改超时是静默失败，只能给等待设窗口；
窗口到点必须返回**成功**回执，抛错等于换个方式把对话打断）：

| 情形 | 返回 | 子进程 |
|---|---|---|
| 窗口内跑完 | 原样 op 结果 + `jobId` + `secs` | 不动 |
| 窗口到点没跑完 | `{ok:true, pending:true, jobId, op, elapsedSec, windowSec, hint}` | **继续跑，不杀** |
| 已有 op 在跑 | `{ok:false, code:"BUSY", busy:true, jobId, op, elapsedSec, hint}`，**不排队不阻塞** | 不动 |

`pending` 不是失败：别重发同一条 op，用 `sw job <jobId> -JobWait 120` 取结果。
job 注册表是纯内存（TTL 30 分钟、上限 40 条），桥一重启就全部作废——这是刻意的，不做持久化。

**怎么证明窗口化真的生效过**：`/health` 的 `jobs.counters` 有三个只增不减的计数
（`submit` 收到几次 `/op`、`pending` 真回了几次异步回执、`busy` 真拒了几次），外加 `since` 清零时刻。
只看 `/jobs` 是不够的——它只能证明「后台有 job 在跑」，证明不了调用方当时收到的是 `pending` 还是直接结果。
daemon 重启计数清零，与 job 注册表同生命周期。
`/health` 顶层另有同源的 `pendingCount` / `busyCount` 两个数，读起来不用再进 `jobs.counters`。

**掉线错误带 `retryable`（R5）**：`CHILD_DEAD`（op 跑到一半子进程退了）回包带 `"retryable": true` 和一句 `retry_hint`——下一个请求会自动重拉子进程，SW 里的文档和实体不丢，原样重发即可。`SW_NOT_RUNNING`（SW 没开/掉了）由 `forge_server.py` 同样打 `retryable`+`retry_hint`：把 SW 重新打开后原样重发，不用重启桥。`TIMEOUT` 不带这个标（那是真超时，按预算证据判）。

## 排障顺序（第三方机器上按这个查）

1. `sw up` 报「没找到 Python 3.9+」/「缺 pywin32」→ 按提示装，或用 `SW_FORGE_PYTHON` 指过去。
2. `sw up` 报「桥启动超时」→ 手动跑 `python swd.py`，stderr 第一行就是真因（最常见是 `pyDir` 找错）。
3. `health` 通但 `status` 报 `SW_NOT_RUNNING` → 先手动开 SOLIDWORKS 打开一个零件，桥不负责拉 SW。
4. 端口：默认 47901 起往后让 10 个，实际端口看 `.bridge-port`。**不要**用「端口通不通」判断桥在不在，
   必须看 `/health` 回话——Windows 上 `SO_REUSEADDR` 会让第二个进程「绑定成功但收不到请求」，
   本桥已用 `SO_EXCLUSIVEADDRUSE` 独占绑定避免这一点。

## 看门狗（progress_stalled）

`/health` 的 `op` 块：`progress_age_sec`（多久没任何输出）、`progress_stalled`（超过阈值）、
`signalCount`（本次 op 收到几行输出）、`hint`（人话建议）。
它**只报告，不干预**：不 kill、不重启、不拒绝下一个请求。长装配误杀一次比多等十分钟贵得多。

阈值**按 op 分级**：默认 180 秒，`inspect` 单独 300 秒。依据是 2026-12-16 的 126 分钟生产实测
（720 采样 / 569 job）：`inspect` 正常工作时 `progress_age_sec` 会涨到 260 秒，两个被判 stalled 的
`inspect`（266.6s / 214.8s）最后都是 `done + ok`。180 秒在 `inspect` 上属于必然误报，不是偶发。
这条实测也是「看门狗只能告警、不能升级成自动杀」的依据。
