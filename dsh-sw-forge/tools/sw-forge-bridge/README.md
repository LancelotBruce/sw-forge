# sw-forge-bridge · 本地常驻桥

给 DSH / 豆包侧用的 HTTP 桥：把 `forge_server.py` 这个 stdio 子进程养在内存里，
每次调用从「新起 python + 连 COM ≈ 1.2 s」降到「10 ms 级转发」。

```
HTTP(127.0.0.1)  ──▶  swd.py（常驻，纯标准库）  ──stdin/stdout JSON 行──▶  forge_server.py  ──COM──▶  SOLIDWORKS
```

桥本身不碰 COM，也不依赖里面的业务代码；它只认「一行 JSON 进、一行 JSON 出」和 op 名字。
所以 `dsh-sw-forge` 的包怎么演进，桥一般不用跟着改。

## 文件

| 文件 | 作用 |
|---|---|
| `swd.py` | 常驻进程本体（Python 3.9+，**零第三方依赖**） |
| `sw.ps1` | 命令行入口：`sw health / ops / up / down / reload / log`，以及 `sw <op> '<json>'` |
| `sw.cmd` | 双击/路径调用用的包装（转 `pwsh -File sw.ps1`） |
| `.bridge-port` | 运行时生成，记录本次实际端口；**不入库** |

## 部署检查单（换一台电脑就照这条走）

1. **SOLIDWORKS** 2024 或 2025，装完能手动打开零件。（COM 走的是本机已装的实例）
2. **Python 3.9+**，并且用它装 pywin32：
   ```
   python -m pip install pywin32
   ```
   验证：`python -c "import win32com.client; print('ok')"` 要打印 `ok`。
3. **把本目录放在包里的固定位置**：默认按「`swd.py` 所在目录往上找 `packages/core/py/forge_server.py`」定位包，
   所以推荐布局就是 `dsh-sw-forge/tools/sw-forge-bridge/`。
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
| `SW_BRIDGE_LOG` | `<sw 上级>/work/logs/`，否则 `%LOCALAPPDATA%\dsh-sw-forge\logs\` | 子进程 stderr 落盘 |
| `SW_BRIDGE_TIMEOUT` | 900 | 单个 op 的总超时（秒） |
| `SW_BRIDGE_NO_PROGRESS_SEC` | 180 | 看门狗阈值：多久没任何输出算「活着但没进展」 |
| `SW_FORGE_OP_PATH` | 自动扫 `packages/*/py` | 额外 op 目录，`;` 分隔 |

## HTTP 接口

- `GET /health` → 子进程状态 + `op` 进展块 + `paths` 自检段
- `GET /ops` → 扫 `ops_*.py` 得到的 op 名单（不需要子进程）
- `GET /log?n=60` → 子进程 stderr 尾巴
- `POST /op` `{"op":"..","args":{..},"timeout":900}`
- `POST /reload` → 杀子进程，下次请求自动重启（改 py 后必用）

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
