# sw-forge-param

SolidWorks 参数与配置工具包（Node 工具 + Python 桥 op）。系列里的第四包。

五个工具，改的是**已经存在的模型**：同一张图改尺寸出系列件、切配置对比方案、交付前自查。

| 工具 | 用途 |
| --- | --- |
| `sw_param_list` | 列尺寸（名字/值/所属特征）、配置名、方程式 |
| `sw_param_set` | 按名字批量改尺寸；逐配置写入并回读，失败整批回滚，回包含 `perConfig` 明细 |
| `sw_param_config` | 列配置 / 切配置 / 新建配置 |
| `sw_param_equation` | 方程式的列 / 加 / 删 |
| `sw_param_check` | 重建 + 欠定义草图 + 特征统计 |

---

## 依赖

必须先装并启用 `sw-forge`（核心包）。

```powershell
# 在宿主工程目录里（<本仓库路径> 换成本机克隆路径）
npm install <本仓库路径>\sw-forge\packages\core
npm install <本仓库路径>\sw-forge\packages\param
```

---

## 用法

尺寸名必须从 `sw_param_list` 拿，不要自己拼——形如 `D1@Sketch1`、`D2@Extrude1`。

```jsonc
sw_param_list({})

sw_param_set({
  "values": [
    { "name": "D1@Sketch1", "value": 80 },
    { "name": "D1@Extrude1", "value": 12 }
  ],
  "scope": "current"          // current / all / 具体配置名
})

sw_param_check({})            // 交付前自查
```

---

## 三个写死的数字

`swSetValueInConfiguration_e` 的实测值，**不是从 0 开始的连续值**：

| 常量 | 值 |
| --- | --- |
| `swSetValue_InThisConfiguration` | **1** |
| `swSetValue_InAllConfigurations` | **2** |
| `swSetValue_InSpecificConfigurations` | **3** |

常识会以为"当前配置"是 0（那是 `UseCurrentSetting`）。改错范围会把整个系列的配置一起改掉，
而且 SW 不会报错。

同理 `swConstrainedStatus_e` 里欠定义是 **2**、完全定义是 **3**。

---

## 改完为什么还要回读

`SetSystemValue3` 返回成功，不代表值真生效了——配置范围写错、尺寸被子配置锁定，都可能"成功但没变"。
所以 `sw_param_set` 每改一个都立刻读回来跟目标比，对不上直接报：

```
D1@Sketch1: 失败 写进去 80，读回来 60，对不上
```

多配置（`scope=all` 或指定配置名）时不能只读活动配置的值：SW2024 SP0.1 上 `SET_ALL_CONFIGS=2`
写非活动配置可能读回 0。现在每个配置单独 `SET_SPECIFIC_CONFIG=3` 写、立刻用
`GetSystemValue2(配置名)` 回读，必要时整批按各配置旧值回滚；回包看 `perConfig`、
`rolledBack`、`rollbackFailed`。

这是唯一能证明改成功的证据。

---

## 状态

0.1.0 的五个工具**全部未在真机 SolidWorks 上跑过**。

已知限制：只列"显示尺寸"；不能改尺寸的驱动关系；欠定义判断依赖 `IFeature.GetSpecificFeature2()`，某些版本上草图特征走的不是这条路会静默跳过。

详细取舍见 `CHANGELOG.md`。