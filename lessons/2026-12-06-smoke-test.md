# 2026-12-06 链路冒烟

0.1.0 定稿时的一次性记录。以后遇到同类问题先翻这里。

## 环境事实（这次量到的，不是猜的）

| 项 | 值 |
| --- | --- |
| `py -3` | **3.12.10**（不是 3.13，之前记错过） |
| pywin32 | 已装，可用 |
| SOLIDWORKS | 2024，`C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe`，版本 32.0.1.0004 |
| 安装位置 | 非标准路径，不在 Program Files |
| 本次状态 | **未运行**（用户手动关的） |

## 坑一：SW 没开时 COM 报的错很误导

```
com_error: (-2147221021, '操作无法使用', None, None)
```

`-2147221021` = `MK_E_UNAVAILABLE`。字面意思是"对象不可用"，看着像权限问题或者注册表坏了，实际就是**进程没起来**。

不用去查 DCOM 配置、不用改注册表、不用重装。开 SolidWorks 就行。

所以 `sw_com.connect()` 把这个错误翻译成一句人话再抛：

> SW_NOT_RUNNING：SolidWorks 没有运行（或与本次会话不在同一用户/完整性级别）。请先手动打开 SOLIDWORKS 2024 并打开一个零件，再重试。

`forge_server` 再把它拆成 `code: SW_NOT_RUNNING` + `message: 一句话`，模型看到的是后半句，不会去乱试。

## 坑二：`SW_EXE` 默认值是错的

`sw_com.py` 里写的是 `C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\sldworks.exe`，这台机器上根本没这个路径。

不能改 `sw_com.py`（它是从 dsh-sw-drawing 原样取过来的，改了以后两边就对不上了）。改成在 `forge_server.py` **import 之前**兜底：

```python
os.environ.setdefault("SW_EXE", r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe")
import sw_com
```

顺序不能反——`sw_com` 在模块级读这个环境变量，import 完再设就没用了。

## 坑三：stdout 一旦被 print 污染，Node 那边直接崩

`bridge.js` 按行读，读到非 JSON 就记一条 warning 然后跳过。这个容错是必要的，但只能当保险，不能当常态——真出了脏行，那一条请求就永远等不到回包，最后超时。

规矩：`forge_server.py` 里**任何**调试输出走 `log()`（stderr），`print()` 只许出现在没有的地方。

## 验证了什么

- 8 个 JS 文件 `node --check` 全过
- `forge_server.py` 和 `sw_com.py` 都能 `py_compile`
- `status` 单进程往返：返回 `bridge: ok`，`sw: 未连接`，notes 里是翻译过的中文原因
- `inspect` 在 SW 未开时：`code: SW_NOT_RUNNING`，不是 `PY_ERROR`，也不是栈回溯

## 还没验证

`build` / `inspect` / `save` / `export` / `view` 五个 op 的**实际 COM 调用**一次都没真跑过。等 SW 开着的时候按这个顺序来：

1. `new` → 看能不能建出零件
2. `build` 一块 60×40×8 → 体积应为 19,200 mm³
3. `inspect` → 核体积、包围盒
4. `save` → 看落盘大小
5. `export` STL → 看文件头是不是 `solid`
6. `view` → 看图对不对

第 2 步的体积是关键校准点：19,200 对得上，说明坐标约定（Y 向上、top 面是 y=0）没搞反。