# -*- coding: utf-8 -*-
"""领域不变量（契约第三段的第二半）——先落"能被离线证伪"的几条，不写口号。

约定
----
- 每条只写：``id`` / ``domain`` / ``statement``（可验收的一句话）/ ``checker``（判在哪）。
- ``checker`` 的实现留在 ``scripts/contract.py``：不变量表负责"要有哪些约束"，
  判定逻辑跟其他门放一起，避免两处口径。
- **判不过就是门禁失败**（进 problems、退出码 1），不是打个标记就完事。

已登记的五条
------------
INV-01  六类边界必须为 0；GW 越层（2）与 GW→SH（14）单独走棘轮。
INV-02  每个 op 必须且只能归属一个能力域。
INV-03  白名单每条必须写清暂留原因或归位路线（≥12 字），否则不算登记。
INV-04  新增 op 必须带语义条目，已登记条目只许增不许减。
INV-05  语义条目里的参数/回包字段名必须在实现里存在（挡"文档写了不存在的参数"）。
INV-06  每个 SH 模块必须登记分类（通用/业务/数据/包初始化），业务件只许减少。
"""

SCHEMA_VERSION = "sw-forge.domain-invariants/1"

INVARIANTS = (
    {
        "id": "INV-01",
        "domain": "分层边界",
        "statement": "六类边界必须为 0：L2→COM / SH→COM / SH→L2 / L1底座→业务SH / L1域实现→业务SH / L2同层；GW 越层与 GW→SH 走棘轮",
        "checker": "boundaryZero",
    },
    {
        "id": "INV-02",
        "domain": "能力域",
        "statement": "每个 op 必须且只能归属一个能力域（漏归与重复归属都算红）",
        "checker": "domainUniqueness",
    },
    {
        "id": "INV-03",
        "domain": "分层边界",
        "statement": "白名单每条必须写清暂留原因或归位路线（≥12 字），随手加一行不算登记",
        "checker": "whitelistReason",
    },
    {
        "id": "INV-04",
        "domain": "op 语义",
        "statement": "新增 op 必须带语义条目；已登记条目只许增不许减",
        "checker": "opSemanticsFresh",
    },
    {
        "id": "INV-05",
        "domain": "op 语义",
        "statement": "语义条目里的参数与回包字段名必须在实现里出现过（防改名漂移）",
        "checker": "opSemanticsLiterals",
    },
    {
        "id": "INV-06",
        "domain": "共享层定性",
        "statement": "每个 SH 模块必须登记分类；业务件只许减少，不许借共享层藏业务",
        "checker": "shLayerRegistered",
    },
)
