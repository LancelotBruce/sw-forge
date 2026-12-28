# 2026-12-07 文档生命周期闭环

`sw_forge_close` 与归属簿落地时的一次性记录。以后碰"关文档 / 内存回收 / 判定脏标记"先翻这里。
同版本的"先保存再关闭"也记在这份里——它是同一个坑的第二层。

## 起因

`assets/plans/sw-forge-文档生命周期-分析.md` 的结论：工具链里**根本没有"关文档"这个动作**。
一次建模 = 一个文档，`save` 只起名不释放，文档只增不减。真机上 10 分钟能堆出 12 个实体文档，
一个零件约 1.6 GB。

## 环境事实（这次量到的，不是猜的）

| 项 | 值 |
| --- | --- |
| SW | 2024，`C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe`，32.0.1.0004 |
| 单文档内存 | 约 1.6 GB（`PrivateUsage`） |
| 单次 close 耗时 | **292 ~ 356 ms** |
| 一次回收 | **235 MB**（3102 → 2867 MB） |
| 内存回落延迟 | **1~2 秒**，代码里固定 `sleep 1.5` 再读 |

## 坑一：`IModelDoc2.Close()` 会打死 SLDWORKS

不是"不太稳"，是**进程直接没了**。所有 forge 工具一起废，而且崩的时候没有异常回传——
看起来像桥挂了。只能用 `ISldWorks.CloseDoc(title)`。

## 坑二：`CloseDoc` 的标题必须现读

`SaveAs` 之后文档标题会变。拿旧标题调 `CloseDoc` 是**静默空操作**：

- 不抛异常
- 不返回 False
- 文档还在原位

最难查的那种失败——返回码一切正常，内存没降。所以 `close_document()` 里先
`doc_title(doc)` 现读，再 `sw.CloseDoc(刚读到的标题)`。

## 坑三：`swDoNotPromptSaveDoc` 在本机 SW2024 不存在

设计稿原打算"临时开个开关就不弹框"，这条路是死的。逐项扫过：

- `swUserPreferenceToggle_e` — 771 项
- `swUserPreferenceIntegerValue_e` — 611 项
- `swUserPreferenceDoubleValue_e` — 217 项
- 四个 tlb（`swconst` / `sldworks` / `swcommands` / `swpublished`）里搜 `DoNotPrompt` / `NoPrompt`，
  只命中三项无关项：`swExtRefNoPromptOrSave=15`、`swCollabTopDocsNoPromptOrSave=227`、
  `swSketchPromptToCloseSketch=96`

改走 `SetSaveFlag()` 清脏标记。实测在空壳与实体件上**都不弹框**——`dsh-sw-drawing` 的
`_close_quietly` 早就这么干了，这次是拿到反证。

**但最后又把它推翻了**：清脏标记能腾内存，代价是把没存的活丢掉。用户一句话点破——
「肯定要自动保存的。保存了再关。人的建模思路也是这样的」。现在的正解是
`Save2(0)` 存盘 → 回读确认 `GetSaveFlag()` 转 `False` → `CloseDoc`。
`SetSaveFlag()` 只在显式 `save:false`（明确丢弃）时用。

顺带挖出一个真 bug：**`Save2` 返回的是错误码不是布尔，`0` 才是成功**。
`bool(doc.Save2(0))` 在成功时得到 `False`，于是每次原地保存都误报失败。两道校验才稳：
先看 rc == 0，再回读脏标记。

## 坑四：`GetSaveFlag` 不能当"空壳"判据

| 文档状态 | `GetSaveFlag()` |
| --- | --- |
| 空壳（新建未动） | `False` |
| 有实体未保存 | `True` |
| 已保存 | `False` |
| 已保存后又改 | `True` |

所以它只能当"**有改动**"用，不能当"空壳"。0.3.0 草稿里把"`GetSaveFlag() == True`"写成
关闭的准入条件，等于把 close 写成了死门——空壳永远不满足。这条在落地时纠正了：
**归属判定为主**（本桥建的），`GetSaveFlag` 只作回读信息。

## 归属簿为什么是必需的

没有它，任何自动关闭都可能踩用户数据。实现要点：

- 键：有路径用 `normcase(abspath)`，无路径用 `untitled:<标题>`
- `SaveAs` 之后键**要从 `untitled:` 迁到路径**，否则原条目变孤儿、新路径不被认
- `_own_refresh()` 负责对账 + 迁移 + 划掉已消失的
- 只记本桥 `new` / `open` / `save` / `build` 过的；用户手开的一律不进

`_reclaim()` 只在守卫触线时被调，只收认得的且**未落盘**的。落盘的不碰。
**上线前补了一条**：收之前先把有内容的存下来（`_auto_save_untitled`），存不上就不关——
守卫回收不能把刚 build 完还没落盘的实体件悄悄扔掉。

## 验证方式（可复现）

把 JSON 请求逐行喂给 `py -3 forge_server.py`，九步：

1. `new` → 零件7
2. `build`（front 矩形 40×30，extrude 10，**不传 sketch**）→ 体积
   `11999.999999999998 mm³`、表面积 `3799.9999999999995 mm²`、bbox `[-20,-15,0]→[20,15,10]`
3. `status` → docCount 3、mine 1、memoryMb 2894，零件7 标 `mine:true, op:"build"`
4. `save` → 67846 bytes
5. `status` → 标题变 `lifecycle-test.SLDPRT`、`mine:true, op:"save"`（**归属键迁移成功**）
6. `close {"all":true}` → remaining `["零件1","close-saved-dirty2.SLDPRT"]`，内存 3102 → 2867 MB
7. `status` → docCount 2、mine 0

先存后关的三条（`trash/closetest.jsonl`）：

8. 已命名 + dirty：`close` → `saved:true`、原路径、dirty 转 `False`，内存 2654 → 2492 MB
9. 未命名 + dirty：`new` → `build` → `close {outDir}` → 落盘 `零件8-….SLDPRT` **68353 B**，回收 51 MB

`save:false` 的反向验证也要跑：out 目录文件数必须 **1 → 1 不增**，否则"不写入"这条没验到。

守卫回收（`trash/reclaimtest.jsonl`）：连建两个实体件后第 3 次 `new` 被拒
`DOC_BUDGET_REPEAT_NEW`，日志 `先存了 2 个`，文件 67951 B / 67305 B 落在 `reclaimed/`。

负向验证同样重要：归属簿为空的进程里，`close` 不带参数返回"没有需要关的文档"，
**没有去碰那两个 `mine:false` 的文档**。归属闸生效。
（附带发现：另起一个 Python 进程去关上一个进程建的文档，必然 `NOT_MINE`——
归属簿是进程内存态，这是刻意的安全边界，不是 bug。）

## 教训

**"不敢做"的理由要回读。** 0.2.0 的 `forge_server.py` 里写着"空壳的 `GetSaveFlag` 是 True、
`CloseDoc` 会弹框挂住进程"——两条都不对：空壳是 `False`，且清脏标记后不弹框。
一个没验过的顾虑被写进注释，然后当成设计前提用了两个版本。

**判定条件要能构造出真值。** "三条同时满足"看着严谨，但要检查每一条在目标场景里
能不能为真——不能为真的条件不是收紧，是把路封死。

**破坏性动作的边界靠记账，不靠猜。** `@dshworks` 敢自动关，不是因为它更激进，
是因为它记了谁开的、谁改的。归属簿是这套工具里第一个"有状态的安全边界"。

**"清干净再关"和"存好再关"是两回事。** 前者保证不弹框，后者保证不丢东西。
只解决前者，等于把丢数据的风险换成了静默——查都查不出来。默认行为要按用户的
真实工作方式来定：改完就存，存了才关。

**返回值类型必须查文档。** `Save2` 返回错码不是布尔，`0` 才是成功。
把它当布尔用，成功被读成失败，而且只在"成功"这条路上出错——测试走失败分支时永远发现不了。
